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
from .manifest import Report, ShipInfo, ShipVote, is_parts_tab, parse_people, parse_ship
from .matcher import CommodityMatcher, Detection, cargo_numbers, group_rows
from .ocr import OcrEngine, preprocess
from .panel import VARIANTS, Screen, find_screens, search_area, whole_view

log = logging.getLogger(__name__)


_NOTHING = np.zeros((200, 480, 3), np.uint8)     # read when there is no MFD in view


class ResultTracker:
    """Keeps rows for a few seconds so one bad OCR frame does not make them flicker."""

    def __init__(self, hold_s: float) -> None:
        self._hold_s = hold_s
        self._seen: dict[str, tuple[Detection, float]] = {}

    def reset(self) -> None:
        self._seen.clear()

    def _seen_as(self, name: str) -> str:
        """Goods without a known name can be spelled differently on each read."""
        return next((old for old, (det, _) in self._seen.items()
                     if not det.score and fuzz.ratio(old, name) >= 75), name)

    def update(self, detections: list[Detection], now: float) -> list[Detection]:
        for det in detections:
            if not det.score:
                det = replace(det, name=self._seen_as(det.name))
            old = self._seen.get(det.name)
            if det.scu is None and old and now - old[1] <= self._hold_s:
                det = replace(det, scu=old[0].scu)
            self._seen[det.name] = (det, now)
        self._seen = {k: v for k, v in self._seen.items() if now - v[1] <= self._hold_s}
        return [det for det, _ in self._seen.values()]


class CargoList:
    """The whole cargo list, put together from what is visible of it.

    A long list has to be scrolled on the MFD. Rows that scrolled away are kept
    as long as the visible part still belongs to the same list. Amounts are the
    most common of the last few readings.
    """

    def __init__(self) -> None:
        self._rows: dict[str, tuple[Detection, list[float], int]] = {}
        self._numbers: set[int] = set()

    def update(self, visible: list[Detection], numbers: set[int]) -> None:
        names = {self._same_row(d).name for d in visible}
        if self._rows and names and not names & self._rows.keys():
            self.__init__()                 # another list
        self._numbers |= numbers
        everything_visible = numbers and max(self._numbers) == len(numbers)
        for name in list(self._rows):
            # Gone, or a name that was misread once.
            if name not in names and (everything_visible or self._rows[name][2] < 2):
                del self._rows[name]
        for det in map(self._same_row, visible):
            _, amounts, seen = self._rows.get(det.name, (det, [], 0))
            if det.scu is not None:
                amounts = (amounts + [det.scu])[-5:]
            self._rows[det.name] = (det, amounts, seen + 1)

    def _same_row(self, det: Detection) -> Detection:
        """Goods without a known name can be spelled differently on each read."""
        if det.score:
            return det
        return next((replace(det, name=old) for old in self._rows
                     if fuzz.ratio(old, det.name) >= 75), det)

    def rows(self) -> list[Detection]:
        return [replace(det, scu=max(reversed(amounts), key=amounts.count, default=None))
                for det, amounts, _ in self._rows.values()]

    def is_new(self, visible: list[Detection]) -> bool:
        """True if a row is new, or its amount could not be read yet."""
        return any(d.name not in self._rows or not self._rows[d.name][1] for d in visible)

    @property
    def hidden(self) -> int:
        """How many rows have not been on the screen yet."""
        return max(self._numbers, default=0) - len(self._numbers)


class FindKeeper:
    """Keeps the last cargo or passengers on the overlay.

    The MFD goes blank when you turn away, and the game also scans things with
    nothing on them. Neither may wipe a find. It is replaced by:
    - other cargo or passengers, at once;
    - a target without any, once that has been in view for a while.
    """

    def __init__(self, wait_s: float) -> None:
        self._wait_s = wait_s
        self._find: Report | None = None
        self._other_since: float | None = None      # when an emptier target came into view
        self._other_seen_at = 0.0

    @property
    def holding(self) -> bool:
        return self._find is not None

    def update(self, live: Report, scanned: bool, now: float) -> Report:
        """What to show, given what the MFD shows. scanned: the HUD says SCANNED."""
        if live.cargo or live.people:
            if live.ship is None and self._find and self._same_list(live):
                live = replace(live, ship=self._find.ship)
            self._find, self._other_since = live, None
            return live
        if self._find is None:
            return live

        known = self._find.ship
        other_ship = live.ship is not None and not (known and known.same_ship(live.ship))
        if live.ship and not other_ship:
            return replace(self._find, ship=live.ship, status="")   # its INFO tab
        if other_ship or (scanned and live.ship is None):
            if self._other_since is None:
                self._other_since = now
            self._other_seen_at = now
            if now - self._other_since >= self._wait_s:
                self._find = self._other_since = None
                return live
        elif now - self._other_seen_at > 3:         # shorter gaps are misreads
            self._other_since = None

        if other_ship:
            status = f"New target: {live.ship.name or 'unknown'}"
        elif live.note.startswith("Scanning"):
            status = live.note
        elif scanned:
            status = "Latest scan: no cargo listed"
        else:
            status = "Kept from your last scan"
        return replace(self._find, status=status)

    def _same_list(self, live: Report) -> bool:
        def names(report: Report) -> set[str]:
            return {d.name for d in report.cargo} | set(report.people)
        return bool(names(live) & names(self._find))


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
        self._keeper = FindKeeper(config.keep_cargo_s)
        self._mfd_at: dict | None = None    # where the MFD was last seen
        self._mfd_known = False
        self._blind = False                 # no MFD in view
        self._variant = 0
        self._failed_searches = 0
        self._button_checked_at = float("-inf")
        self._button_seen = False
        self._next_search_at = float("-inf")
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
                if not self._config.capture_region and not self._config.track_mfd:
                    self._wake.wait()
                    continue
                if not self._game_active():     # never read other windows
                    self._wake.wait(1.0)
                    continue
                self._guard(lambda: self._check_hud(screen))
                if not self._active:
                    if self._watching and self._config.watch_mfd:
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
                    self._keeper = FindKeeper(self._config.keep_cargo_s)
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
        """The text area of the Scanning MFD, and nothing else on the screen.

        The MFD is found by its colour and shape, and then followed. Only for a
        ship with a different kind of MFD is the capture box read as it is.
        """
        box = self._config.capture_region
        if not self._config.track_mfd:
            return np.asarray(screen.grab(dict(box)))[:, :, :3]
        now = time.monotonic()
        self._blind = True
        if not self._mfd_at and now < self._next_search_at:
            return _NOTHING
        monitor = self._monitor(screen)
        area = search_area(self._mfd_at, monitor) if self._mfd_at else whole_view(monitor)
        wide = np.asarray(screen.grab(area))[:, :, :3]
        if self._mfd_at:
            last = Screen(self._mfd_at["left"] - area["left"], self._mfd_at["top"] - area["top"],
                          self._mfd_at["width"], self._mfd_at["height"])
            found = self._follow(last, wide, monitor["height"], now)
        else:
            found = self._search(wide, monitor["height"])
        text = found.text_area(wide) if found else None
        if text is not None:
            self._mfd_at = {"left": area["left"] + found.left, "top": area["top"] + found.top,
                            "width": found.width, "height": found.height}
            self._mfd_known, self._blind, self._failed_searches = True, False, 0
            return text
        if self._mfd_at:                    # lost it: look everywhere, at once
            self._mfd_at = None
            return _NOTHING
        # Look less and less often while no MFD shows the SCANNING page.
        self._failed_searches += 1
        self._next_search_at = now + min(1.5 * self._failed_searches, 6.0)
        # A box drawn around one MFD is fine to read. A huge one is not.
        if box and not self._mfd_known and box["width"] < 0.6 * monitor["height"]:
            self._blind = False
            return np.asarray(screen.grab(dict(box)))[:, :, :3]
        return _NOTHING

    def _follow(self, last: Screen, picture: np.ndarray, height: int, now: float) -> Screen | None:
        """Where the MFD is now, given where it just was."""
        order = [self._variant] + [v for v in range(len(VARIANTS)) if v != self._variant]
        for variant in order:
            for screen in find_screens(picture, height, variant):
                if not screen.near(last, 0.13 * height):
                    continue
                self._variant = variant
                screen = screen.steadied(last.width)
                # The edges are only found to within a few pixels. Stay put for
                # tiny moves, or a still picture would seem to change.
                return last if screen.near(last, 6) and screen.width == last.width else screen
        # Glare can hide its edges. If the page button is still there, so is the MFD.
        if now - self._button_checked_at >= 1.0:
            self._button_checked_at = now
            self._button_seen = self._shows_scanning(last, picture)
        return last if self._button_seen else None

    def _search(self, picture: np.ndarray, height: int) -> Screen | None:
        """Find the MFD that is on its SCANNING page."""
        tried: list[Screen] = []
        for variant in range(len(VARIANTS)):
            for screen in reversed(find_screens(picture, height, variant)):
                if any(screen.near(other, 12) for other in tried):
                    continue
                tried.append(screen)
                if self._shows_scanning(screen, picture):
                    self._variant = variant
                    return screen
        return None

    def _shows_scanning(self, screen: Screen, picture: np.ndarray) -> bool:
        button = screen.page_button(picture)
        return button is not None and any(
            fuzz.partial_ratio("SCANNING", line.text.upper()) >= 75 and len(line.text) >= 6
            for line in self._ocr.read(preprocess(button)))

    def _monitor(self, screen) -> dict:
        """The monitor with the capture box, or else the main one."""
        monitors = screen.monitors[1:]
        if self._config.capture_region:
            return monitor_for(self._config.capture_region, monitors)
        return next((m for m in monitors if m.get("is_primary")), monitors[0])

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
        self._cargo = CargoList()
        self._ship: ShipInfo | None = None
        self._vote = ShipVote()
        self._extra_looks = 0
        self._second_size = 3.0
        self._ship_seen_at = self._list_seen_at = float("-inf")
        self._unsettled = False
        self._cargo_seen_at = time.monotonic()
        self._known: set[str] = set()       # cargo already on the MFD
        self._empty_reads = 0
        self._info_tab = self._parts_tab = self._turret = False

    def _scan(self, screen, session: int) -> None:
        """Look at the MFD, but run OCR only when there is a reason to."""
        frame = self._grab(screen)
        # The MFD may be a few pixels larger or smaller each time: compare at one size.
        detail = self._changes.detail(cv2.resize(frame, (480, 240)))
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
        if self._empty_reads:
            cargo = []                      # gone from the MFD; the keeper remembers it whole
        report = Report(cargo, () if self._empty_reads else self._people, self._ship, "" if cargo else self._explain_empty(),
                        self._cargo.hidden if cargo else 0)
        if self._active:
            scanned = self._progress == DONE and not self._turret
            report = self._keeper.update(report, scanned, now)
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
        if ship and ship.is_turret:         # not a target: show nothing for it
            self._ship, self._info_tab, self._parts_tab = None, False, False
            self._forget_list()
            self._empty_reads, self._turret = 2, True
            return
        self._turret = False
        self._info_tab, self._parts_tab = ship is not None, False
        keep = self._config.keep_other_tab_s
        if ship:
            if not (self._ship and self._ship.same_ship(ship)):
                self._vote, self._extra_looks = ShipVote(), 0
                if self._ship:
                    self._forget_list()     # another ship: its cargo is not known yet
            self._vote.add(ship, self._config.upscale)
            if self._active and not self._vote.complete and self._extra_looks < 4:
                self._extra_looks += 1      # look again, at another size
                self._second_size = 3.0 if self._second_size == 1.5 else 1.5
                self._vote.add(parse_ship(group_rows(read_again(self._second_size))),
                               self._second_size)
            self._ship, self._ship_seen_at = self._vote.result(), now
            if now - self._list_seen_at > keep:
                self._forget_list()
            self._empty_reads = 0
            return

        self._parts_tab = is_parts_tab(rows)
        if self._parts_tab:                 # says nothing about cargo: keep what we have
            self._empty_reads = 0
            if now - self._ship_seen_at > keep:
                self._ship = None
            if now - self._list_seen_at > keep:
                self._forget_list()
            return

        cargo, people = self.matcher.parse(lines), parse_people(rows)
        self._empty_reads = 0 if cargo or people else self._empty_reads + 1
        before = {d.name for d in self._last_read} | set(self._people)
        after = {d.name for d in cargo} | set(people)
        if now - self._ship_seen_at > keep or (before and after and not before & after):
            self._ship = None               # too old, or a different ship's list
        if cargo:
            new = self._cargo.is_new(cargo)
            self._cargo.update(cargo, cargo_numbers(rows))
            if new and self._active:        # look again at another size, to be sure
                again = read_again(1.5)
                if again:
                    self._cargo.update(self.matcher.parse(again), cargo_numbers(group_rows(again)))
        elif self._empty_reads != 1:        # one empty read may be a misread
            self._cargo = CargoList()
        self._last_read = self._cargo.rows() if cargo else []
        if people or self._empty_reads != 1:    # one empty read may be a misread
            self._people = people
        if after:
            self._list_seen_at = now

    def _forget_list(self) -> None:
        self._last_read, self._people = [], ()
        self._cargo = CargoList()
        self._tracker.reset()

    def _explain_empty(self) -> str:
        """What to tell the player while there is no cargo to show."""
        if self._turret:
            return " "                      # nothing at all
        if self._info_tab or self._parts_tab:
            return "Open the CARGO tab to see cargo"
        if self._progress is not None and self._progress < DONE:
            return f"Scanning… {self._progress}%"
        if self._blind:
            return "Open the SCANNING page on an MFD"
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
        monitor = self._monitor(screen)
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
            if shown or self._parts_tab:
                self._known |= shown
                self._cargo_seen_at = now
            elif self._empty_reads >= 2:
                self._known = set()
            if (now - self._cargo_seen_at >= self._config.idle_off_s
                    and not self._keeper.holding):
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
        if not self._config.capture_region and not self._config.track_mfd:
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
