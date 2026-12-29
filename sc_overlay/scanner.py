"""Background capture + OCR loop. Sleeps completely while scanning is off."""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Callable

import cv2
import mss
import numpy as np

from .change import ChangeDetector
from .config import Config
from .matcher import CommodityMatcher, Detection, group_rows
from .ocr import OcrEngine, preprocess

log = logging.getLogger(__name__)


class ResultTracker:
    """Keeps rows for a few seconds so one bad OCR frame does not make them flicker."""

    def __init__(self, hold_s: float) -> None:
        self._hold_s = hold_s
        self._seen: dict[str, tuple[Detection, float]] = {}

    def reset(self) -> None:
        self._seen.clear()

    def update(self, detections: list[Detection], now: float) -> list[Detection]:
        for det in detections:
            old = self._seen.get(det.name)
            if det.scu is None and old and now - old[1] <= self._hold_s:
                det = replace(det, scu=old[0].scu)
            self._seen[det.name] = (det, now)
        self._seen = {k: v for k, v in self._seen.items() if now - v[1] <= self._hold_s}
        return [det for det, _ in self._seen.values()]


class Scanner(threading.Thread):
    """Results and errors are delivered through callbacks on this thread."""

    def __init__(self, config: Config, matcher: CommodityMatcher,
                 on_results: Callable[[int, list[Detection]], None],
                 on_error: Callable[[str], None],
                 on_snapshot: Callable[[str], None],
                 on_auto_switch: Callable[[int, bool], None] = lambda session, on: None) -> None:
        super().__init__(name="scanner", daemon=True)
        self.matcher = matcher              # replaced as a whole when names change
        self._config = config
        self._on_results = on_results
        self._on_error = on_error
        self._on_snapshot = on_snapshot
        self._on_auto_switch = on_auto_switch
        self._session = 0                   # goes up on every start, to drop late results
        self._active = False
        self._watch_until = float("-inf")   # see set_active
        self._stopping = False
        self._snapshot_dir: Path | None = None
        self._wake = threading.Event()
        self._tracker = ResultTracker(config.hold_results_s)
        self._changes = ChangeDetector()
        self._ocr: OcrEngine | None = None
        self._start_session()

    # -- called from the UI thread -------------------------------------------
    def set_active(self, active: bool, watch: bool = False) -> int:
        """Start or stop. With watch=True, keep looking quietly for a short time
        after stopping, and ask to be switched on if new cargo shows up. That
        corrects the case where V got out of step with the game's scan mode."""
        if active and not self._active:
            self._session += 1
        self._watch_until = (time.monotonic() + self._config.watch_after_off_s
                             if watch and not active else float("-inf"))
        self._active = active
        self._wake.set()
        return self._session

    def request_snapshot(self, folder: Path) -> None:
        self._snapshot_dir = folder
        self._wake.set()

    def shutdown(self) -> None:
        self._stopping = True
        self._wake.set()

    # -- scanner thread --------------------------------------------------------
    def run(self) -> None:
        _lower_thread_priority()
        try:
            self._ocr = OcrEngine(self._config.ocr_cpu_threads)
            self._ocr.read(np.zeros((64, 256), np.uint8))   # warm up
        except Exception as exc:
            log.exception("OCR engine failed to start")
            self._on_error(f"OCR failed to start: {exc}")
            return

        last_session = 0
        with mss.MSS() as screen:           # must be used on the thread that made it
            while not self._stopping:
                self._wake.clear()          # clear first, so no change is missed
                if self._snapshot_dir:
                    folder, self._snapshot_dir = self._snapshot_dir, None
                    self._guard(lambda: self._snapshot(screen, folder))
                looking = self._active or time.monotonic() < self._watch_until
                if not looking or not self._config.capture_region:
                    self._wake.wait()       # no polling: uses no CPU while off
                    continue
                session = self._session
                if session != last_session:
                    last_session = session
                    self._start_session()
                self._guard(lambda: self._scan(screen, session))
                self._wake.wait(self._config.poll_interval_s)

    def _guard(self, step: Callable[[], None]) -> None:
        try:
            step()
        except Exception as exc:
            log.exception("Scan failed")
            self._last_sent = None      # so the next good result replaces the message
            self._on_error(f"Scan failed: {exc}")

    def _grab(self, screen) -> np.ndarray:
        return np.asarray(screen.grab(dict(self._config.capture_region)))[:, :, :3]

    def _read(self, frame: np.ndarray):
        image = preprocess(frame, self._config.upscale, self._config.threshold_mode)
        return image, self._ocr.read(image)

    def _start_session(self) -> None:
        self._tracker.reset()
        self._changes.reset()
        self._last_read: list[Detection] = []
        self._last_read_at = float("-inf")
        self._last_sent: list[Detection] | None = None
        self._unsettled = False
        self._cargo_seen_at = time.monotonic()
        self._known: set[str] = set()       # cargo already on the MFD
        self._empty_reads = 0

    def _scan(self, screen, session: int) -> None:
        """Look at the MFD, but run OCR only when there is a reason to."""
        frame = self._grab(screen)
        detail = self._changes.detail(frame)
        now = time.monotonic()
        age = now - self._last_read_at
        if age >= self._config.scan_interval_s and (
                self._unsettled or age >= self._config.max_result_age_s
                or self._changes.changed(detail)):
            _, lines = self._read(frame)
            self._last_read = self.matcher.parse(lines)
            self._last_read_at = now
            self._changes.accept(detail)
            self._empty_reads = 0 if self._last_read else self._empty_reads + 1

        self._auto_switch(session, now)
        results = self._tracker.update(self._last_read, now)
        # A row that was there a moment ago is missing: read again soon.
        self._unsettled = len(results) > len(self._last_read) or self._empty_reads == 1
        if results != self._last_sent and self._active and session == self._session:
            self._last_sent = results
            self._on_results(session, results)

    def _auto_switch(self, session: int, now: float) -> None:
        """Correct the on/off state from what the MFD actually shows."""
        names = {det.name for det in self._last_read}
        if self._active:
            self._known = names or (self._known if self._empty_reads < 2 else set())
            if names:
                self._cargo_seen_at = now
            elif now - self._cargo_seen_at >= self._config.idle_off_s:
                self._on_auto_switch(session, False)
        elif names - self._known:
            self._known = names
            self._on_auto_switch(session, True)
        elif self._empty_reads >= 2:        # two in a row, as one may be a misread
            self._known = set()

    def _snapshot(self, screen, folder: Path) -> None:
        """Save what the OCR sees, for tuning the box and thresholds."""
        if not self._config.capture_region:
            self._on_snapshot("Set a capture box first (Ctrl+Shift+C)")
            return
        frame = self._grab(screen)
        image, lines = self._read(frame)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        for name, data in (("raw", frame), ("processed", image)):
            # imencode + write_bytes, because cv2.imwrite fails on non-ASCII paths.
            _, png = cv2.imencode(".png", data)
            (folder / f"{stamp}_{name}.png").write_bytes(png.tobytes())
        report = ["OCR rows:", *group_rows(lines), "", "Matches:"]
        report += [f"{d.name} | SCU: {d.scu} | score: {d.score:.0f}"
                   for d in self.matcher.parse(lines)]
        (folder / f"{stamp}_text.txt").write_text("\n".join(report), encoding="utf-8")
        self._on_snapshot("Saved to the debug folder")


def _lower_thread_priority() -> None:
    """Let the game win when the CPU is busy. Only this thread is affected, so
    the keyboard listener keeps responding quickly."""
    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentThread.restype = ctypes.c_void_p
        below_normal = -1
        kernel32.SetThreadPriority(ctypes.c_void_p(kernel32.GetCurrentThread()), below_normal)
