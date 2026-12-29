import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from sc_overlay.manifest import Report, ShipInfo
from sc_overlay.matcher import Detection
from sc_overlay.overlay import Overlay
from sc_overlay.prices import Commodity, PriceBook, SellOffer

app = QApplication.instance() or QApplication([])


def test_box_grows_and_shrinks_with_results():
    overlay = Overlay(10, 10, 0.8, True, 1)
    closed = overlay.height()
    book = PriceBook({"Gold": Commodity("Gold", False, (SellOffer(7000, "TDD Area 18"),))}, 1)
    overlay.set_scanning(True)
    overlay.set_results(Report([Detection("Gold", 8, 100)]), book)
    one = overlay.height()
    overlay.set_results(Report([Detection("Gold", 8, 100), Detection("Maze", 2, 100)]), book)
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


def test_shows_total_for_the_amount():
    from sc_overlay.overlay import _worth
    offer = SellOffer(1900, "TDD Area 18")
    assert _worth(offer, 1) == "1,900 aUEC"
    assert _worth(offer, 12) == "22,800 aUEC"
    assert _worth(offer, None) == "1,900 aUEC per SCU"
    assert _worth(None, 5) == "—"


def test_skull_only_on_illegal_cargo():
    from PyQt6.QtWidgets import QLabel
    overlay = Overlay(10, 10, 0.8, True, 1)
    book = PriceBook({"Gold": Commodity("Gold"), "Maze": Commodity("Maze", True)}, 1)
    overlay.set_scanning(True)

    def skulls(*names):
        overlay.set_results(Report([Detection(n, 1, 100) for n in names]), book)
        return len([w for w in overlay.findChildren(QLabel, "skull") if not w.isHidden()
                    and overlay._results_layout.indexOf(w.parentWidget()) >= 0])

    assert skulls("Gold") == 0
    assert skulls("Gold", "Maze") == 1


def test_high_value_rule():
    from sc_overlay.prices import HighValueRule
    rule = HighValueRule(always=frozenset({"stims"}))

    def blinks(name, price, scu):
        offers = (SellOffer(price, "A"),) if price else ()
        return rule.matches(Commodity(name, False, offers), scu)

    assert blinks("Elespo", 15000, 1) and blinks("Elespo", 15000, None)
    assert not blinks("Waste", 400, 1) and not blinks("Waste", 400, None)
    assert blinks("Waste", 400, 300)
    assert blinks("Stims", 0, 1) and not blinks("SLAM", 0, 50)


def test_blink_runs_only_when_needed():
    overlay = Overlay(10, 10, 0.8, True, 1)
    book = PriceBook({"Elespo": Commodity("Elespo", False, (SellOffer(15000, "A"),)),
                      "Waste": Commodity("Waste", False, (SellOffer(400, "A"),))}, 1)
    overlay.set_scanning(True)
    overlay.set_results(Report([Detection("Waste", 1, 100)]), book)
    assert not overlay._blink_timer.isActive()
    overlay.set_results(Report([Detection("Waste", 1, 100), Detection("Elespo", 2, 100)]), book)
    assert overlay._blink_timer.isActive() and len(overlay._blinking) == 1
    overlay.set_scanning(False)
    assert not overlay._blink_timer.isActive()
    overlay._blink()


def test_ship_and_passengers_are_shown():
    from PyQt6.QtWidgets import QLabel
    overlay = Overlay(10, 10, 0.8, True, 1)
    overlay.set_scanning(True)
    ship = ShipInfo("DRAKE CUTTER RAMBLER", "EXPEDITION", "", "SOMEONE", (1712, 5983, 5330), 89890)
    overlay.set_results(Report([], ("A B", "C D"), ship, "No cargo listed"), PriceBook())
    texts = [label.text() for label in overlay._results.findChildren(QLabel)]
    for text in ("DRAKE CUTTER RAMBLER", "SOMEONE", "1.7K  ·  6.0K  ·  5.3K", "89.9K T",
                 "2 PASSENGERS ON BOARD", "A B", "No cargo listed"):
        assert text in texts


def test_owner_flashes():
    overlay = Overlay(10, 10, 0.8, True, 1)
    overlay.set_scanning(True)
    for owner, flashes in (("SOMEONE", 1), ("UNKNOWN", 0), ("", 0)):
        overlay.set_results(Report(ship=ShipInfo("DRAKE CUTTER", owner=owner)), PriceBook())
        assert len(overlay._blinking) == flashes
        assert overlay._blink_timer.isActive() == bool(flashes)


def test_small_and_unlisted_goods():
    from PyQt6.QtWidgets import QLabel
    overlay = Overlay(10, 10, 0.8, True, 1)
    overlay.set_scanning(True)
    overlay.set_results(Report([Detection("Medgel", 0.003, 0)]), PriceBook(fetched_at=1))
    texts = [label.text() for label in overlay._results.findChildren(QLabel)]
    assert "Medgel  ·  3 mSCU" in texts and "not a commodity" in texts


def test_vehicles_deceased_and_hidden_rows():
    from PyQt6.QtWidgets import QLabel
    overlay = Overlay(10, 10, 0.8, True, 1)
    overlay.set_scanning(True)
    people = ("ARGO ATLS GEO (DECEASED)", "LENNARD FRANCISCO")
    overlay.set_results(Report([Detection("Gold", 1, 100)], people, hidden=2), PriceBook(fetched_at=1))
    texts = [label.text() for label in overlay._results.findChildren(QLabel)]
    for text in ("1 PASSENGER ON BOARD", "1 VEHICLE ON BOARD", "ARGO ATLS GEO (DECEASED)", "no price",
                 "2 more on the list: scroll the MFD down"):
        assert text in texts
