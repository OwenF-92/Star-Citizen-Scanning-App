"""Connects hotkeys, scanner, prices, overlay and tray icon."""
from __future__ import annotations

import logging
import sys
import threading
import time
from logging.handlers import RotatingFileHandler

from PyQt6.QtCore import QLockFile, QObject, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QDesktopServices, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from . import prices as uex
from .calibration import Calibrator
from .config import BASE_DIR, DEBUG_DIR, LOG_PATH, Config
from .hotkeys import HotkeyListener, foreground_window_title
from .manifest import Report
from .matcher import CommodityMatcher
from .overlay import Overlay
from .scanner import Scanner

log = logging.getLogger(__name__)

_NEEDS_BOX = "No capture box yet. Press Ctrl+Shift+C."


class App(QObject):
    # Other threads only emit these; Qt then runs the slots on the UI thread.
    toggle_requested = pyqtSignal()
    force_off_requested = pyqtSignal()
    calibrate_requested = pyqtSignal()
    results_ready = pyqtSignal(int, object)
    error_raised = pyqtSignal(str)
    auto_switched = pyqtSignal(int, bool)
    snapshot_done = pyqtSignal(str)
    prices_ready = pyqtSignal(object)
    prices_failed = pyqtSignal(str)

    def __init__(self, config: Config) -> None:
        super().__init__()
        self.config = config
        self.is_scanning = False
        self._session = 0
        self._fetching = False
        self._book = uex.load_cache()

        self.overlay = Overlay(config.overlay_x, config.overlay_y, config.overlay_opacity,
                               config.show_indicator_when_off, config.locations_shown,
                               uex.HighValueRule(config.high_value_per_scu, config.high_value_total,
                                                 frozenset(str(n).casefold()
                                                           for n in config.always_blink)),
                               config.overlay_width, config.overlay_font_scale,
                               config.blink_owner)
        self.overlay.moved.connect(self._save_overlay_position)
        self.calibrator = Calibrator()
        self.calibrator.finished.connect(self._calibrated)
        self.scanner = Scanner(config, self._make_matcher(), self.results_ready.emit,
                               self.error_raised.emit, self.snapshot_done.emit,
                               self.auto_switched.emit, self._game_is_active)
        self.hotkeys = HotkeyListener(config.toggle_key, self.toggle_requested.emit,
                                      self.force_off_requested.emit,
                                      self.calibrate_requested.emit, self._game_is_active)

        self.toggle_requested.connect(self.toggle)
        self.force_off_requested.connect(lambda: self.set_scanning(False, watch=False))
        self.calibrate_requested.connect(self.calibrate)
        self.results_ready.connect(self._show_results)
        self.auto_switched.connect(self._auto_switch)
        self.error_raised.connect(self.overlay.set_message)
        self.snapshot_done.connect(lambda text: self.tray.showMessage("Cargo overlay", text))
        self.prices_ready.connect(self._prices_loaded)
        self.prices_failed.connect(self._prices_failed)

        self._build_tray()
        self._price_timer = QTimer(self)
        self._price_timer.timeout.connect(self.refresh_prices)

    def start(self) -> None:
        self.scanner.start()
        self.hotkeys.start()
        self.overlay.set_message(self._box_message())
        if self._book.age_minutes >= self.config.price_refresh_minutes:
            self.refresh_prices()
        self._price_timer.start(self.config.price_refresh_minutes * 60_000)

    def stop(self) -> None:
        self.hotkeys.stop()
        self.scanner.shutdown()
        self.scanner.join(timeout=3)

    # -- scanning ----------------------------------------------------------------
    def toggle(self) -> None:
        self.set_scanning(not self.is_scanning)

    def _auto_switch(self, session: int, scanning: bool) -> None:
        if session == self._session and scanning != self.is_scanning:
            log.info("Scanner switched %s by itself", "on" if scanning else "off")
            self.set_scanning(scanning)

    def set_scanning(self, scanning: bool, watch: bool = True) -> None:
        if scanning and self.calibrator.running:
            return
        self.is_scanning = scanning
        self._session = self.scanner.set_active(scanning, watch)
        self.overlay.set_message(self._box_message())
        self.overlay.set_scanning(scanning)
        self._toggle_action.setChecked(scanning)

    def _box_message(self) -> str:
        """A capture box is only needed when the app may not find the MFD itself."""
        return "" if self.config.capture_region or self.config.track_mfd else _NEEDS_BOX

    def _show_results(self, session: int, report: Report) -> None:
        if self.is_scanning and session == self._session:
            self.overlay.set_message("")
            self.overlay.set_results(report, self._book)

    def _game_is_active(self) -> bool:
        """False while another window (browser, Discord) is in front."""
        if not self.config.only_when_game_focused or sys.platform != "win32":
            return True
        title = foreground_window_title()
        return title.strip().casefold() == self.config.game_window_title.strip().casefold()

    def _make_matcher(self) -> CommodityMatcher:
        names = list(self._book.commodities) + uex.local_names()
        return CommodityMatcher(names, self.config.match_threshold, self.config.aliases,
                                self.config.require_cargo_label)

    # -- calibration and overlay position ------------------------------------------
    def calibrate(self) -> None:
        if self.calibrator.running:
            return
        self.set_scanning(False)
        self.overlay.hide()
        # Give Windows a moment to redraw without the overlay before the screenshot.
        QTimer.singleShot(150, self._start_calibrator)

    def _start_calibrator(self) -> None:
        try:
            self.calibrator.start()
        except Exception as exc:
            log.exception("Calibration failed")
            self.overlay.set_message(f"Calibration failed: {exc}")

    def _calibrated(self, region: dict | None) -> None:
        if region:
            self.config.capture_region = region
            self._save_config()
            log.info("Capture box set to %s", region)
        self.set_scanning(False)    # also shows the overlay again

    def _save_overlay_position(self, x: int, y: int) -> None:
        self.config.overlay_x, self.config.overlay_y = x, y
        self._save_config()

    def _save_config(self) -> None:
        try:
            self.config.save()
        except OSError as exc:
            log.error("Cannot save config.json: %s", exc)
            self.overlay.set_message(f"Cannot save config.json: {exc}")

    # -- prices ----------------------------------------------------------------------
    def refresh_prices(self) -> None:
        if self._fetching:
            return
        self._fetching = True
        self._set_price_status("Prices: downloading…")
        threading.Thread(target=self._fetch_prices, name="prices", daemon=True).start()

    def _fetch_prices(self) -> None:
        try:
            book = uex.fetch(self.config.api_base_urls, self.config.star_systems)
        except Exception as exc:
            log.exception("Price download failed")
            self.prices_failed.emit(str(exc))
            return
        try:
            uex.save_cache(book)
        except OSError as exc:
            log.warning("Cannot save the price cache: %s", exc)
        self.prices_ready.emit(book)

    def _prices_loaded(self, book: uex.PriceBook) -> None:
        self._fetching = False
        self._book = book
        self.scanner.matcher = self._make_matcher()
        self._set_price_status()

    def _prices_failed(self, reason: str) -> None:
        self._fetching = False
        self._set_price_status()
        if not self._book.has_prices:
            self.overlay.set_message("Could not download UEX prices. See overlay.log.")
        self.tray.showMessage("Cargo overlay", f"Price update failed. {reason}")

    def _set_price_status(self, text: str | None = None) -> None:
        if text is None:
            when = time.strftime("%d %b %H:%M", time.localtime(self._book.fetched_at))
            text = f"Prices from {when}" if self._book.has_prices else "Prices: not loaded"
        self._price_status.setText(text)

    # -- tray --------------------------------------------------------------------------
    def _build_tray(self) -> None:
        self._menu = QMenu()
        key = self.config.toggle_key.upper()

        def add(text: str, slot, checkable: bool = False) -> QAction:
            action = self._menu.addAction(text)
            action.setCheckable(checkable)
            action.triggered.connect(slot)
            return action

        self._price_status = self._menu.addAction("")
        self._price_status.setEnabled(False)
        self._set_price_status()
        self._menu.addSeparator()
        self._toggle_action = add(f"Scanner on\t{key}", self.set_scanning, True)
        add("Calibrate capture box\tCtrl+Shift+C", self.calibrate)
        add("Move overlay (untick to lock)", self.overlay.set_moving, True)
        self._menu.addSeparator()
        add("Refresh prices now", self.refresh_prices)
        add("Save debug snapshot", lambda: self.scanner.request_snapshot(DEBUG_DIR))
        add("Open app folder",
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(BASE_DIR))))
        self._menu.addSeparator()
        add("Quit", QApplication.quit)

        self.tray = QSystemTrayIcon(_tray_icon(), self)
        self.tray.setToolTip("Star Citizen cargo overlay")
        self.tray.setContextMenu(self._menu)
        self.tray.show()


def _tray_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(8, 12, 18))
    painter.setPen(QPen(QColor("#4fd1e8"), 5))
    painter.drawRoundedRect(6, 6, 52, 52, 10, 10)
    painter.drawLine(16, 32, 48, 32)
    painter.end()
    return QIcon(pixmap)


def main() -> int:
    handler = RotatingFileHandler(LOG_PATH, maxBytes=500_000, backupCount=1, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler],
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    # Under pythonw there is no console, so send unexpected errors to the log.
    sys.excepthook = lambda *exc: log.critical("Unexpected error", exc_info=exc)

    qt = QApplication(sys.argv)     # sets DPI awareness, so create it before using mss
    qt.setQuitOnLastWindowClosed(False)

    lock = QLockFile(str(BASE_DIR / "overlay.lock"))
    if not lock.tryLock(100):
        QMessageBox.information(None, "Cargo overlay",
                                "The overlay is already running. Look for its tray icon.")
        return 0

    app = App(Config.load())
    app.start()
    try:
        return qt.exec()
    finally:
        app.stop()
