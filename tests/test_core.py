"""Run with: python -m pytest tests"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pynput import keyboard
from PyQt6.QtCore import QRect

import cv2
import numpy as np

from sc_overlay import prices, scanner as scanner_module
from sc_overlay.calibration import to_physical
from sc_overlay.change import ChangeDetector
from sc_overlay.config import Config
from sc_overlay.hotkeys import HotkeyListener
from sc_overlay.matcher import CommodityMatcher, Detection, fold, group_rows
from sc_overlay.ocr import OcrLine
from sc_overlay.scanner import ResultTracker

NAMES = prices.local_names()
MATCHER = CommodityMatcher(NAMES)


def test_names_stay_distinct_after_folding():
    assert len({fold(n) for n in NAMES}) == len(NAMES)


def test_every_name_matches_itself():
    for name in NAMES:
        assert [(d.name, d.scu) for d in MATCHER.parse_row(f"{name.upper()} 12.00 SCU")] == [(name, 12)]


@pytest.mark.parametrize("text, expected", [
    ("Quantanlum 32 SCU", [("Quantainium", 32)]),
    ("Quantalnium (Raw) 32SCU", [("Quantainium (Raw)", 32)]),
    ("STIM5 8 5CU", [("Stims", 8)]),
    ("Stims", [("Stims", None)]),
    ("MedicalSupplies 1,200 SCU", [("Medical Supplies", 1200)]),
    ("GOLD32SCU", [("Gold", 32)]),
    ("G0LD 3O SCU", [("Gold", 30)]),
    ("Laranite 50 cSCU", [("Laranite", 0.5)]),
    ("Titanium 64.00", [("Titanium", 64)]),
    ("Titanium 64", [("Titanium", None)]),
    ("16 SCU Agricium", [("Agricium", 16)]),
    ("Gold 4 SCU Waste 9 SCU", [("Gold", 4), ("Waste", 9)]),
    ("Ship Ammunition - Size 3 4.00 SCU", [("Ship Ammunition - Size 3", 4)]),
    ("Titanium 45%", [("Titanium", None)]),
    # Real OCR readings of "CARGO[1]: DISTILLED SPIRITS 1.00 SCU"
    ("CARGOLII: DISTILLED SPIRITS 1.00SCU", [("Distilled Spirits", 1)]),
    ("CARGOI11:DISTILLEDSPIRITS 1.OOSCU", [("Distilled Spirits", 1)]),
    ("CARGOII:DISTILLED SPIRITS 1OOSCU", [("Distilled Spirits", 1)]),
    ("CARGOLI1 DISTILLED SPIRITS 1.OO SCU", [("Distilled Spirits", 1)]),
    ("CARGOI1: DISTILLED SPIRITS 1OO SCU", [("Distilled Spirits", 1)]),
    ("CARGO[12]: GOLD 16.50 SCU", [("Gold", 16.5)]),
    ("CARGO[2]: IRON 1600 SCU", [("Iron", 16)]),
    ("CARGO[2]: LARANITE 1 00 SCU", [("Laranite", 1)]),
    ("CARGO[2]: LARANITE I.OO SCU", [("Laranite", 1)]),
    ("CARGO[3]: TIN 1,250.00 SCU", [("Tin", 1250)]),
    ("Told", []), ("SHIELDS 100%", []), ("CARGO MANIFEST", []), ("CREW 4", []),
    ("TOTAL 96 SCU", []), ("HULL STATUS", []), ("DRAKE CUTLASS BLACK", []),
])
def test_parse_row(text, expected):
    assert [(d.name, d.scu) for d in MATCHER.parse_row(text)] == expected


def test_alias():
    m = CommodityMatcher(NAMES, aliases={"Quant": "Quantainium"})
    assert m.parse_row("QUANT 5 SCU")[0].name == "Quantainium"


def test_columns_join_and_duplicates_add_up():
    lines = [OcrLine("8 SCU", 300, 101, 20), OcrLine("CARGO[1]: Gold", 10, 100, 20),
             OcrLine("CARGO[2]: Gold", 10, 130, 20), OcrLine("4 SCU", 300, 131, 20)]
    assert group_rows(lines) == ["CARGO[1]: Gold 8 SCU", "CARGO[2]: Gold 4 SCU"]
    assert MATCHER.parse(lines) == [Detection("Gold", 12, 100)]


def test_tracker_holds_then_drops():
    t = ResultTracker(4)
    assert t.update([Detection("Gold", 8, 100)], 0)[0].scu == 8
    assert t.update([Detection("Gold", None, 100)], 1)[0].scu == 8
    assert len(t.update([], 4)) == 1
    assert t.update([], 6) == []


def make_listener():
    events = []
    h = HotkeyListener("v", lambda: events.append("toggle"), lambda: events.append("off"),
                       lambda: events.append("calibrate"))
    return h, events


def key(c):
    return keyboard.KeyCode(vk=ord(c.upper()), char=c)


def test_hotkeys():
    h, events = make_listener()
    for _ in range(5):
        h._press(key("v"))              # held down
    assert events == []
    h._release(key("v"))
    assert events == ["toggle"]
    events.clear()
    h._press(keyboard.Key.alt_l); h._press(key("v"))
    h._release(keyboard.Key.alt_l); h._release(key("v"))    # Alt let go first
    assert events == ["off"]
    events.clear()
    h._press(keyboard.Key.ctrl_l); h._press(keyboard.Key.shift)
    h._press(key("c")); h._press(key("c"))
    assert events == ["calibrate"]


def test_build_book():
    terminals = [{"id": 1, "star_system_name": "Stanton", "is_available_live": 1},
                 {"id": 2, "star_system_name": "Pyro", "is_available_live": 1},
                 {"id": 3, "star_system_name": "Stanton", "is_available_live": 0}]
    rows = [(1, "A", 100, 0), (2, "B", 150, 0), (3, "Gone", 900, 0), (1, "C", 500, 800), (1, "D", 0, 0)]
    rows = [{"commodity_name": "Gold", "id_terminal": i, "terminal_name": n,
             "price_sell": p, "quality": q} for i, n, p, q in rows]
    commodities = [{"name": "Gold", "is_illegal": 0}, {"name": "Maze", "is_illegal": 1}]
    book = prices.build_book(rows, commodities, terminals)
    assert [o.terminal for o in book.get("Gold").offers] == ["B", "A", "C"]
    assert book.get("Maze").illegal and not book.get("Maze").offers
    only = prices.build_book(rows, commodities, terminals, ["stanton"])
    assert only.get("Gold").offers[0].location == "A (Stanton)"


def test_cache_round_trip(tmp_path):
    book = prices.PriceBook({"Gold": prices.Commodity("Gold", False, (prices.SellOffer(5, "A"),))}, 123)
    prices.save_cache(book, tmp_path / "c.json")
    assert prices.load_cache(tmp_path / "c.json") == book
    (tmp_path / "c.json").write_text("{broken")
    assert not prices.load_cache(tmp_path / "c.json").has_prices


def test_config_survives_bad_values(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"scan_interval_s": "x", "capture_region": {"top": 1},
                                "toggle_key": "F13", "unknown": 1, "overlay_x": 5}))
    cfg = Config.load(path)
    assert (cfg.scan_interval_s, cfg.capture_region, cfg.toggle_key, cfg.overlay_x) == (1.2, None, "v", 5)
    path.write_text("{broken")
    assert Config.load(path) == Config()


def test_calibration_scaling():
    # 4K monitor at 150% scaling, to the right of a 1080p one
    monitor = {"left": 1920, "top": 0, "width": 3840, "height": 2160}
    assert to_physical(QRect(100, 200, 400, 300), (2560, 1440), monitor) == {
        "left": 2070, "top": 300, "width": 600, "height": 450}


def mfd(rows, seed=0, shift=(0, 0), light=0):
    image = np.full((200, 400), 25, np.uint8)
    for i, row in enumerate(rows):
        cv2.putText(image, row, (12 + shift[0], 40 + i * 40 + shift[1]),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, 220, 2, cv2.LINE_AA)
    image = image + np.linspace(0, light, 400)[None, :] + np.random.default_rng(seed).normal(0, 5, image.shape)
    return np.dstack([np.clip(image, 0, 255).astype(np.uint8)] * 3)


CARGO = ["CARGO[1]: Quantainium 32 SCU", "CARGO[2]: Stims 8 SCU", "CARGO[3]: Gold 64 SCU"]


def test_change_detector():
    detector = ChangeDetector()
    detail = detector.detail
    assert detector.changed(detail(mfd(CARGO)))
    detector.accept(detail(mfd(CARGO)))
    assert not detector.changed(detail(mfd(CARGO, seed=1)))
    assert not detector.changed(detail(mfd(CARGO, seed=1, light=30)))
    assert not detector.changed(detail(mfd(CARGO, seed=1, shift=(4, -3))))
    assert detector.changed(detail(mfd([CARGO[0], "CARGO[2]: Waste 8 SCU", CARGO[2]], seed=1)))
    assert detector.changed(detail(mfd([], seed=1)))


def test_ocr_runs_only_when_needed(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(scanner_module.time, "monotonic", lambda: clock[0])
    sent, reads, frame, text = [], [], [mfd(CARGO)], [CARGO]
    s = scanner_module.Scanner(Config(), MATCHER, lambda _, r: sent.append([d.name for d in r]),
                               lambda e: None, lambda t: None)
    s._session, s._active = 1, True
    s._grab = lambda _: frame[0]

    def read(_):
        reads.append(clock[0])
        return None, [OcrLine(t, 0, i * 40, 20) for i, t in enumerate(text[0])]
    s._read = read

    def run(seconds):
        for _ in range(int(seconds / 0.25)):
            s._scan(None, 1)
            clock[0] += 0.25

    run(4.5)
    assert len(reads) == 1 and len(sent) == 1       # steady picture: one read, one redraw
    text[0] = ["CARGO[1]: Waste 9 SCU"]
    frame[0] = mfd(text[0])
    run(0.25)
    assert len(reads) == 2 and "Waste" in sent[-1]  # new cargo: read at the next check
    run(8)
    assert sent[-1] == ["Waste"]                    # old rows are gone
    before = len(reads)
    run(10)
    assert len(reads) - before == 2                 # safety re-read every 5 s


def test_tilted_rows():
    def box(x, y, width):   # drops 1 pixel for every 7 to the right
        return np.float32([[x, y + x / 7], [x + width, y + (x + width) / 7],
                           [x + width, y + 20 + (x + width) / 7], [x, y + 20 + x / 7]])
    from sc_overlay.ocr import OcrEngine
    engine = OcrEngine.__new__(OcrEngine)
    engine._ocr = lambda image, use_cls: ([
        (box(0, 0, 260), "CARGO[1]: GOLD", 1), (box(300, 0, 80), "1.00 SCU", 1),
        (box(0, 34, 260), "CARGO[2]: WASTE", 1), (box(300, 34, 80), "2.00 SCU", 1)], None)
    assert [(d.name, d.scu) for d in MATCHER.parse(engine.read(None))] == [("Gold", 1), ("Waste", 2)]


@pytest.mark.parametrize("row, expected", [
    ("AMIOSHI PLAGUE + 2 DECARI POD + 1", []),
    ("PITAMBU + 6", []),
    ("INFO PARTS CARGO", []),
    ("INFO PARTS CARGO PITAMBU + 6", []),       # the tab, then a floating label
    ("PITAMBU + 6 CARGO[1]: GOLD 2.00 SCU DECARI POD + 1", [("Gold", 2)]),
    ("CARGO[1]: UNKNOWN THING 2.00 SCU PITAMBU + 6", []),
])
def test_only_labelled_rows_count(row, expected):
    lines = [OcrLine(row, 0, 0, 20)]
    assert [(d.name, d.scu) for d in MATCHER.parse(lines)] == expected


def test_self_correction(monkeypatch):
    clock, text, events = [100.0], [[]], []
    monkeypatch.setattr(scanner_module.time, "monotonic", lambda: clock[0])
    s = scanner_module.Scanner(Config(), MATCHER, lambda _, r: None, lambda e: None,
                               lambda t: None, lambda _, on: events.append(on))
    s._grab = lambda _: mfd(text[0])
    s._read = lambda _: (None, [OcrLine(t, 0, i * 40, 20) for i, t in enumerate(text[0])])

    def run(seconds):
        for _ in range(int(seconds / 0.25)):
            s._scan(None, s._session)
            clock[0] += 0.25

    # Cargo is on the MFD when V turns the scanner off: it must stay off.
    s.set_active(True)
    s._start_session()
    text[0] = CARGO
    run(5)
    s.set_active(False, watch=True)
    run(10)
    assert events == []
    # The MFD clears, then new cargo appears: V was out of step, so switch on.
    text[0] = []
    run(5)
    text[0] = CARGO
    run(2)
    assert events == [True]
    # No cargo for two minutes: switch off.
    events.clear()
    s.set_active(True)
    s._start_session()
    text[0] = []
    run(110)
    assert events == []
    run(12)
    assert events[0] is False


def test_fetch_is_parallel_and_reuses_terminals(tmp_path, monkeypatch):
    import time
    calls = []
    data = {"commodities_prices_all": [{"commodity_name": "Gold", "id_terminal": 1,
                                        "terminal_name": "TDD", "price_sell": 7000}],
            "commodities": [{"name": "Gold", "is_illegal": 0}],
            "terminals": [{"id": 1, "star_system_name": "Stanton", "is_available_live": 1}]}

    def get(base, resource):
        calls.append(resource)
        time.sleep(0.3)
        if "bad" in base:
            raise prices.requests.ConnectionError("down")
        return data[resource]
    monkeypatch.setattr(prices, "_get", get)
    path = tmp_path / "t.json"

    started = time.monotonic()
    book = prices.fetch(["good"], terminals_path=path)
    assert time.monotonic() - started < 0.6         # 0.9 s if done one by one
    assert book.get("Gold").offers[0].location == "TDD (Stanton)"

    calls.clear()
    book = prices.fetch(["bad", "good"], ["Stanton"], path)     # falls back to host two
    assert "terminals" not in calls
    assert book.get("Gold").offers[0].location == "TDD (Stanton)"


@pytest.mark.parametrize("saved, expected", [
    ({"overlay_x": 24, "overlay_y": 24}, (15, 9, 1.6)),
    ({"overlay_x": 15, "overlay_y": 53, "overlay_width": 515, "overlay_font_scale": 1.35}, (15, 9, 1.6)),
    ({"overlay_x": 700, "overlay_y": 24, "overlay_width": 515, "overlay_font_scale": 1.35}, (700, 24, 1.35)),
])
def test_old_default_layout_is_updated_but_a_chosen_one_stays(tmp_path, saved, expected):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(saved))
    cfg = Config.load(path)
    assert (cfg.overlay_x, cfg.overlay_y, cfg.overlay_font_scale) == expected
