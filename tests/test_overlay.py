import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from sc_overlay.matcher import Detection
from sc_overlay.overlay import Overlay
from sc_overlay.prices import Commodity, PriceBook, SellOffer

app = QApplication.instance() or QApplication([])


def test_box_grows_and_shrinks_with_results():
    overlay = Overlay(10, 10, 0.8, True, 1)
    closed = overlay.height()
    book = PriceBook({"Gold": Commodity("Gold", False, (SellOffer(7000, "TDD Area 18"),))}, 1)
    overlay.set_scanning(True)
    overlay.set_results([Detection("Gold", 8, 100)], book)
    one = overlay.height()
    overlay.set_results([Detection("Gold", 8, 100), Detection("Maze", 2, 100)], book)
    assert closed < one < overlay.height()
    overlay.set_scanning(False)
    assert overlay.height() == closed


def test_click_through_returns_after_moving():
    overlay = Overlay(10, 10, 0.8, True, 1)
    flag = Qt.WindowType.WindowTransparentForInput
    assert overlay.windowFlags() & flag
    overlay.set_moving(True)
    assert not overlay.windowFlags() & flag
    overlay.set_moving(False)
    assert overlay.windowFlags() & flag


def test_hidden_when_off_if_configured():
    overlay = Overlay(10, 10, 0.8, False, 1)
    assert not overlay.isVisible()
    overlay.set_scanning(True)
    assert overlay.isVisible()
