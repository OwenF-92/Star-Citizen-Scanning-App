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
from rapidfuzz import fuzz

from .banner import DONE, BannerDetector, RisingEdge, banner_region, mode_regions, monitor_for
from .change import ChangeDetector
from .config import Config
from .manifest import NumberVote, Report, ShipInfo, parse_people, parse_ship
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
                 on_results: Callable[[int, Report], None],
                 on_error: Callable[[str], None],
                 on_snapshot: Callable[[str], None],
                 on_auto_switch: Callable[[int, bool], None] = lambda session, on: None,
                 game_active: Callable[[], bool] = lambda: True) -> None:
        super().__init__(name="scanner", daemon=True)
        self.matcher = matcher              # replaced as a whole when names change
        self._config = config
        self._on_results = on_results
        self._on_error = on_error
        self._on_snapshot = on_snapshot
        self._on_auto_switch = on_auto_switch
        self._game_active = game_active
        self._banner: BannerDetector | None = None
        self._progress_edge = RisingEdge()
        self._done_edge = RisingEdge()
        self._mode_edge = RisingEdge(4)
        self._mode_checked_at = float("-inf")
        self._progress: int | None = None   # what the HUD shows now
        self._banner_checked_at = float("-inf")
        self._scanned_at = self._progress_seen_at = float("-inf")
        self._scan_finished = False         # the game said SCANNED for this session
        self._session = 0                   # goes up on every start, to drop late results
        self._active = False
        self._watching = True               # see set_active
        self._stopping = False
        self._snapshot_dir: Path | None = None
        self._wake = threading.Event()
        self._tracker = ResultTracker(config.hold_results_s)
        self._changes = ChangeDetector()
        self._ocr: OcrEngine | None = None
        self._start_session()

    # -- called from the UI thread -------------------------------------------
    def set_active(self, active: bool, watch: bool = True) -> int:
        """Start or stop. With watch=True, keep an eye on the MFD after stopping,
        and ask to be switched on when it shows a different ship or cargo."""
        if active and not self._active:
            self._session += 1
        if self._active and not active:
            self._mode_edge.already_seen()  # scan mode is still on screen for a moment
        self._watching = watch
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
            self._banner = BannerDetector(self._ocr.read_word)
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
                if not self._config.capture_region:
                    self._wake.wait()
                    continue
                self._guard(lambda: self._check_hud(screen))
                if not self._active:
                    if self._watching and self._config.watch_mfd and self._game_active():
                        self._guard(lambda: self._scan(screen, self._session))
                    # While off, only take a glance now and then, or do nothing at all.
                    glancing = (self._config.watch_mfd or self._config.detect_scanned
                                or self._config.detect_scan_mode)
                    self._wake.wait(self._config.banner_interval_s if glancing else None)
                    continue
                session = self._session
                if session != last_session:
                    last_session = session
                    self._start_session()
                    # Switched on by SCANNED itself, or by hand (then not finished yet).
                    self._scan_finished = time.monotonic() - self._scanned_at < 3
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
        self._last_sent: Report | None = None
        self._people: tuple[str, ...] = ()
        self._ship: ShipInfo | None = None
        self._numbers = NumberVote()
        self._second_size = 3.0
        self._ship_seen_at = self._list_seen_at = float("-inf")
        self._unsettled = False
        self._cargo_seen_at = time.monotonic()
        self._known: set[str] = set()       # cargo already on the MFD
        self._empty_reads = 0
        self._info_tab = False

    def _scan(self, screen, session: int) -> None:
        """Look at the MFD, but run OCR only when there is a reason to."""
        frame = self._grab(screen)
        detail = self._changes.detail(frame)
        now = time.monotonic()
        age = now - self._last_read_at
        if self._active:
            shortest, longest = self._config.scan_interval_s, self._config.max_result_age_s
        else:
            shortest, longest = self._config.watch_interval_s, float("inf")
        if age >= shortest and (self._unsettled or age >= longest
                                or self._changes.changed(detail)):
            _, lines = self._read(frame)
            self._understand(lines, now, lambda size: self._ocr.read(preprocess(frame, size)))
            self._last_read_at = now
            self._changes.accept(detail)

        self._auto_switch(session, now)
        cargo = self._tracker.update(self._last_read, now)
        # A row that was there a moment ago is missing: read again soon.
        self._unsettled = len(cargo) > len(self._last_read) or self._empty_reads == 1
        report = Report(cargo, self._people, self._ship, "" if cargo else self._explain_empty())
        if report != self._last_sent and self._active and session == self._session:
            self._last_sent = report
            self._on_results(session, report)

    def _understand(self, lines, now: float, read_again: Callable = lambda size: []) -> None:
        """Work out which MFD tab is open and update what it shows.

        The tab that was open just before is kept for a while, so ship details
        and cargo can be seen together.
        """
        rows = group_rows(lines)
        ship = parse_ship(rows)
        self._info_tab = ship is not None
        keep = self._config.keep_other_tab_s
        if ship:
            if self._ship and self._ship.same_ship(ship):
                ship = self._ship.updated_by(ship)
            else:
                self._numbers = NumberVote()
                if self._ship:
                    self._forget_list()     # another ship: its cargo is not known yet
            self._numbers.add(parse_ship(rows), self._config.upscale)
            if self._active and not self._numbers.complete:  # another look, at a different size each time
                self._second_size = 3.0 if self._second_size == 1.5 else 1.5
                self._numbers.add(parse_ship(group_rows(read_again(self._second_size))),
                                  self._second_size)
            self._ship, self._ship_seen_at = self._numbers.apply(ship), now
            if now - self._list_seen_at > keep:
                self._forget_list()
            self._empty_reads = 0
            return

        cargo, people = self.matcher.parse(lines), parse_people(rows)
        self._empty_reads = 0 if cargo or people else self._empty_reads + 1
        before = {d.name for d in self._last_read} | set(self._people)
        after = {d.name for d in cargo} | set(people)
        if now - self._ship_seen_at > keep or (before and after and not before & after):
            self._ship = None               # too old, or a different ship's list
        self._last_read = cargo
        if people or self._empty_reads != 1:    # one empty read may be a misread
            self._people = people
        if after:
            self._list_seen_at = now

    def _forget_list(self) -> None:
        self._last_read, self._people = [], ()
        self._tracker.reset()

    def _explain_empty(self) -> str:
        """What to tell the player while there is no cargo to show."""
        if self._info_tab:
            return "Open the CARGO tab to see cargo"
        if self._progress is not None and self._progress < DONE:
            return f"Scanning… {self._progress}%"
        if self._people:
            return "No cargo listed"
        if self._scan_finished and self._empty_reads >= 2:
            return "Scanned: no cargo listed"
        return "No cargo recognised yet"

    def _check_hud(self, screen) -> None:
        now = time.monotonic()
        if now - self._banner_checked_at < self._config.banner_interval_s * 0.9:
            return
        self._banner_checked_at = now
        if not self._game_active():
            return
        monitor = monitor_for(self._config.capture_region, screen.monitors[1:])
        height = monitor["height"]

        def grab(region: dict) -> np.ndarray:
            return np.asarray(screen.grab(region))[:, :, :3]

        if self._config.detect_scanned:
            self._hud_shows(self._banner.look(grab(banner_region(monitor)), height))
        if self._config.detect_scan_mode and not self._active and now - self._mode_checked_at >= 0.9:
            self._mode_checked_at = now
            angle, signal = map(grab, mode_regions(monitor))
            if self._mode_edge.update(self._banner.scan_mode(angle, signal, height)):
                log.info("Scan mode seen")
                self._on_auto_switch(self._session, True)

    def _hud_shows(self, state: int | None) -> None:
        """React to the HUD. Whatever V said, a scan means the scanner is needed."""
        self._progress = state
        started = self._progress_edge.update(state is not None and state < DONE)
        finished = self._done_edge.update(state == DONE)
        if state is not None:
            self._cargo_seen_at = time.monotonic()      # busy, so no idle switch-off
        if not (started or finished):
            if state is not None and state < DONE:
                self._progress_seen_at = time.monotonic()
            return
        log.info("HUD shows %s", "SCANNED" if finished else f"scanning at {state}%")
        now = time.monotonic()
        if finished and now - self._progress_seen_at < 3:
            self._last_read_at = float("-inf")      # same ship: keep it, but read at once
            self._changes.reset()
        else:
            self._start_session()   # forget the previous ship and read at once
        self._scan_finished = finished
        if finished:
            self._scanned_at = now
        else:
            self._progress_seen_at = now
        if not self._active:
            self._on_auto_switch(self._session, True)

    def _auto_switch(self, session: int, now: float) -> None:
        """Correct the on/off state from what the MFD actually shows."""
        shown = {det.name.upper() for det in self._last_read} | set(self._people)
        if self._info_tab and self._ship:
            shown.add(self._ship.owner or self._ship.name)
        if self._active:
            if shown:
                self._known |= shown
                self._cargo_seen_at = now
            elif self._empty_reads >= 2:
                self._known = set()
            if now - self._cargo_seen_at >= self._config.idle_off_s:
                self._on_auto_switch(session, False)
            return
        # While off: is anything there that was not there before? Compared
        # loosely, as the same name can come out a little different.
        new = {name for name in shown
               if not any(fuzz.ratio(name, old) >= 75 for old in self._known)}
        if new:
            self._known |= new
            log.info("Something new on the MFD")
            self._on_auto_switch(session, True)
        elif self._empty_reads >= 2:            # two in a row, as one may be a misread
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
        report += [f"Passenger: {name}" for name in parse_people(group_rows(lines))]
        report += [str(parse_ship(group_rows(lines)))]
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
