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
    s = scanner_module.Scanner(Config(), MATCHER, lambda _, r: sent.append([d.name for d in r.cargo]),
                               lambda e: None, lambda t: None)
    s._session, s._active = 1, True
    s._ocr = type('Ocr', (), {'read': lambda _, im: []})()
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
    ("CARGO[1]: UNKNOWN THING 2.00 SCU PITAMBU + 6", [("Unknown Thing", 2)]),
])
def test_only_labelled_rows_count(row, expected):
    lines = [OcrLine(row, 0, 0, 20)]
    assert [(d.name, d.scu) for d in MATCHER.parse(lines)] == expected


def test_self_correction(monkeypatch):
    clock, text, events = [100.0], [[]], []
    monkeypatch.setattr(scanner_module.time, "monotonic", lambda: clock[0])
    s = scanner_module.Scanner(Config(), MATCHER, lambda *_: None, lambda e: None,
                               lambda t: None, lambda _, on: events.append(on))
    s._ocr = type('Ocr', (), {'read': lambda _, im: []})()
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
    run(12)
    text[0] = CARGO
    run(6)
    assert events == [True]
    # No cargo for two minutes: switch off.
    events.clear()
    s.set_active(True)
    s._start_session()
    s._keeper = scanner_module.FindKeeper(15)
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
            "commodities": [{"name": "Gold", "is_illegal": 0}, {"name": "Tin (Ore)", "is_illegal": 0}],
            "commodities_raw_prices_all": [{"commodity_name": "Tin (Ore)", "id_terminal": 1,
                                            "terminal_name": "Pyro Gateway (Stanton)", "price_sell": 1200}],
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

    assert book.get("Tin (Ore)").offers[0].location == "Pyro Gateway (Stanton)"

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


def test_banner_edge_fires_once_per_scan():
    from sc_overlay.banner import RisingEdge
    edge = RisingEdge()
    seen = [edge.update(v) for v in (0, 1, 1, 0, 1, 0, 0, 0, 1)]
    assert [bool(s) for s in seen] == [False, True, False, False, False, False, False, False, True]


def test_banner_region_is_centred_on_the_right_monitor():
    from sc_overlay.banner import banner_region, monitor_for
    screens = [{"left": 0, "top": 0, "width": 1920, "height": 1080},
               {"left": 1920, "top": 0, "width": 3440, "height": 1440}]
    monitor = monitor_for({"left": 4000, "top": 900, "width": 400, "height": 200}, screens)
    assert monitor is screens[1]
    r = banner_region(monitor)
    assert r["left"] + r["width"] / 2 == 1920 + 1720
    assert r["top"] < 1440 * 0.55 < r["top"] + r["height"]


def test_banner_detector():
    from sc_overlay.banner import BannerDetector
    words = []
    detector = BannerDetector(lambda image: words.append(1) or "MODERATE")
    scene = np.full((137, 260, 3), 60, np.uint8)
    assert detector.look(scene, 1440) is None and not words      # nothing there: no OCR
    height, width = detector._template.shape
    scene[60:60 + height, 90:90 + width] += (detector._template // 2)[..., None]
    assert detector.look(scene, 1440) == 100


@pytest.mark.parametrize("text, expected", [
    ("88%", 88), ("88%/", 88), ("5%", 5), ("1O%", 10), ("100%", 99), ("SCANNED", 100),
    ("SCANNFD", 100), ("SCANNING", None), ("STRONG", None), ("104.1m", None), ("", None),
])
def test_reads_the_text_over_the_bar(text, expected):
    from sc_overlay.banner import BannerDetector
    scene = np.full((137, 260, 3), 60, np.uint8)
    scene[80:85, 90:170] = (255, 255, 0)        # the cyan bar, centred
    assert BannerDetector(lambda _: text).look(scene, 1440) == expected


INFO_ROWS = ["INFO PARTS CARGO", "DRAKE CUTTER RAMBLER", "EXPEDITION", "DRAKE CUTTER RAMBLER",
             "UNKNOWAN", "OWNER:PICKLERSWIFT", "SIGNATURE: 1712.4 W S963.0 4 5330.0", ". MASS: 89690.851"]


def test_ship_info():
    from sc_overlay.manifest import parse_ship, short_number
    ship = parse_ship(INFO_ROWS)
    assert (ship.name, ship.role, ship.owner) == ("DRAKE CUTTER RAMBLER", "EXPEDITION", "PICKLERSWIFT")
    assert [short_number(n) for n in ship.signature] == ["1.7K", "6.0K", "5.3K"]
    assert short_number(ship.mass) == "89.7K"
    assert parse_ship(["CARGO[1]: DISTILLED SPIRITS 1.00 SCU"]) is None


@pytest.mark.parametrize("row, name", [
    ("PASSENGERIII:LENNARD FRANCISCO", "LENNARD FRANCISCO"),
    ('PASSENGERI2I:KATASHI "HIGHBALL"REININGE', 'KATASHI "HIGHBALL" REININGE'),
    ('PASSENGERI2IKATASHI "HIGHBALL"REININGE', 'KATASHI "HIGHBALL" REININGE'),
    ("SENGERLII:LENNARD FRANCISCO", "LENNARD FRANCISCO"),
    ("PASSENGER[1]: ISAAC_01", "ISAAC_01"),
    ("OWNER:PICKLERSWIFT", None), ("CARGO[1]: COPPER 1.00 SCU", None),
])
def test_passengers(row, name):
    from sc_overlay.manifest import parse_people
    assert parse_people([row]) == ((name,) if name else ())


def test_tabs_are_combined_but_ships_are_not():
    s = scanner_module.Scanner(Config(), MATCHER, lambda *_: None, lambda e: None, lambda t: None)

    def read(now, *rows):
        s._understand([OcrLine(r, 0, i * 40, 20) for i, r in enumerate(rows)], now)
        return (s._ship.owner if s._ship else None, s._people, [d.name for d in s._last_read])

    listing = ("CARGO[1]: GOLD 1.00 SCU", "PASSENGER[1]: LENNARD FRANCISCO")
    crew = ("LENNARD FRANCISCO",)
    assert read(0, *INFO_ROWS) == ("PICKLERSWIFT", (), [])
    assert read(5, *listing) == ("PICKLERSWIFT", crew, ["Gold"])
    assert read(10, *INFO_ROWS) == ("PICKLERSWIFT", crew, ["Gold"])
    assert read(12, "MISC FREELANCER DUR", "OWNER: SOMEONE_ELSE") == ("SOMEONE_ELSE", (), [])
    assert read(14, *listing) == ("SOMEONE_ELSE", crew, ["Gold"])
    assert read(16, "CARGO[1]: WASTE 1.00 SCU") == (None, (), ["Waste"])    # a different list
    read(20, *INFO_ROWS)
    assert read(60, "CARGO[1]: WASTE 1.00 SCU")[0] is None                  # too long ago


def test_scanned_switches_on_and_reports_an_empty_ship(monkeypatch):
    clock, sent, events = [100.0], [], []
    monkeypatch.setattr(scanner_module.time, "monotonic", lambda: clock[0])
    s = scanner_module.Scanner(Config(track_mfd=False), MATCHER, lambda _, r: sent.append((len(r.cargo), r.note)),
                               lambda e: None, lambda t: None, lambda _, on: events.append(on))
    s._grab = lambda _: mfd([])
    s._read = lambda _: (None, [])
    s._hud_shows(40)
    s._hud_shows(100)
    assert events == [True, True]
    s.set_active(True)
    s._start_session()
    s._scan_finished = True
    for _ in range(12):
        s._scan(None, s._session)
        clock[0] += 0.25
    assert sent == [(0, "No cargo recognised yet"), (0, "Scanned: no cargo listed")]


def test_progress_is_shown_while_scanning(monkeypatch):
    sent = []
    s = scanner_module.Scanner(Config(), MATCHER, lambda _, r: sent.append(r.note),
                               lambda e: None, lambda t: None)
    s._grab = lambda _: mfd([])
    s._read = lambda _: (None, [])
    s.set_active(True)
    for state in (30, 30, 88):
        s._hud_shows(state)
        s._scan(None, s._session)
    assert sent == ["Scanning… 30%", "Scanning… 88%"]


def test_ship_vote():
    from sc_overlay.manifest import ShipInfo, ShipVote
    vote = ShipVote()
    vote.add(ShipInfo("DRAKE CUTTER", owner="ELIZABETH2D20", signature=(1712, 4963), mass=89890), 2)
    vote.add(ShipInfo("DRAKE CUTTER", owner="ELIZABETH2020", signature=(1712, 4963), mass=89890), 2)
    assert vote.result().signature == () and not vote.complete     # the same still picture
    vote.add(ShipInfo("DRAKE CUTTER", owner="ELIZABETH2020", signature=(1712, 5983, 5330)), 1.5)
    assert vote.result().signature == (1712,)
    vote.add(ShipInfo("DRAKE CUTTER", signature=(1712, 5963, 5320), mass=89690), 3)
    assert vote.complete and vote.result().owner == "ELIZABETH2020"
    assert [round(n, -2) for n in vote.result().signature] == [1700, 6000, 5300]


@pytest.mark.parametrize("owner, expected", [("PICKLERSWIFT", True), ("", False),
                                             ("UNKNOWN", False), ("UNKNOWAN", False), ("NONE", False)])
def test_has_owner(owner, expected):
    from sc_overlay.manifest import ShipInfo
    assert ShipInfo("X", owner=owner).has_owner is expected


@pytest.mark.parametrize("text, expected", [
    ("90°STRONG", True), ("90 STRONG ", True), (" sTrRonG ", True), ("8  MODERATE -", True),
    ("45° WEAK", True), ("WEAK", True), ("5°", True), ("9M0DERATE", True),
    ("", False), ("CRHODPALS", False), ("-35", False), ("90", False), ("-45°", False), ("SCRAP", False),
])
def test_scan_mode_words(text, expected):
    from sc_overlay.banner import BannerDetector
    blank = np.zeros((37, 60, 3), np.uint8)
    assert BannerDetector(lambda _: text).scan_mode(blank, blank, 1440) is expected


def test_same_owner_read_differently_does_not_switch_on():
    events = []
    s = scanner_module.Scanner(Config(), MATCHER, lambda *_: None, lambda e: None, lambda t: None,
                               lambda _, on: events.append(on))

    def read(*rows):
        s._understand([OcrLine(r, 0, i * 40, 20) for i, r in enumerate(rows)], 0)
        s._auto_switch(1, scanner_module.time.monotonic())

    s.set_active(True)
    s._start_session()
    read(*INFO_ROWS)
    s.set_active(False)
    read("ORAKE CUTTER RAMBLER", "OWNER: PICKLERSWFT")
    assert events == []
    read("MISC FREELANCER", "OWNER: SOMEONE_ELSE")
    assert events == [True]


def test_ship_without_an_owner_is_another_ship():
    from sc_overlay.manifest import parse_ship
    rows = ["DRAKE CUTTER RAMBLER", "EXPEDITION", "DRAKE CUTTER RAMBLER", "UNKNOWN",
            "SIGNATURE: 1712.4 W 5983.0 5330.0", "MASS: 89890.85 T", "MODE:SCM MOO"]
    ship, owned = parse_ship(rows), parse_ship(INFO_ROWS)
    assert ship.no_owner and ship.mode == "SCM" and not owned.no_owner
    assert not owned.same_ship(ship) and not ship.same_ship(owned)
    assert not parse_ship(["OWNER: X", "MASS: 1.0"]).no_owner
    assert not parse_ship(["MASS: 89890.85 T", "MODE: SCM MODE"]).no_owner   # scrolled down


# What OCR really read from the MFD in the game
REAL_INFO = [
    (["KE CORSAIR", "EXPEOITION", "DRAKE CORSAIR", "UNKNOWN",
      "SIGNATURE: CN/2/C DAYBREAK X2 2082,3", "MASS: 472038.94T", ": MODE: OUANTUM"],
     dict(name="DRAKE CORSAIR", role="EXPEDITION", signature=(), mass=472038, mode="QUANTUM", no_owner=True)),
    (["MEDIUM FREIGHT", "CRUSADER MERCURY", "STARRUNNER", "UNKNOWN",
      "SIENATURE: H 17608.0 4 0.0 4 0.0", "MASS:724438.69T", "MODE: SCM MODE"],
     dict(name="CRUSADER MERCURY STAR RUNNER", role="MEDIUM FREIGHT", signature=(17608,), mode="SCM")),
    (["STEALTH FIGHTER", "ANVINLF7C-S HORNET", "HOST MK II", "UNKNOWN",
      "SIGHATURE: W 5788.8 4$ 0.0 4> 0.0", "M46S:71199.10T", "MODE: SCM MODE"],
     dict(name="ANVIL F7C-S HORNET GHOST MK II", role="STEALTH FIGHTER", signature=(5788,), mass=71199)),
    (["LIGHT FIGHTER", "ANVINL ARROW", "UNKHOWN", "OWNER:ELIZABETH2020",
      "SIGMATURE: CIR21 RATTLER MISSIE X6 4270,S", ":MASS: 34536.00 LT"],
     dict(name="ANVIL ARROW", role="LIGHT FIGHTER", owner="ELIZABETH2020", signature=(), mass=34536)),
    (["AURORA MK I CL", "LIGHT FREIGHT", "RSI AURDRA MKICL", "UNKNOWN", "SIGNATURE: 3150.0 5400.0", "MASS: 29000.0"],
     dict(name="RSI AURORA MK I CL", role="LIGHT FREIGHT")),
    (["OTM", "INFO PARTS CARGO", "MEDIUM FREIGHT", "CRUSADER MERCURY", "STAR RUNNER", "UNKNOWN", "MASS: 724438.69 T"],
     dict(name="CRUSADER MERCURY STAR RUNNER", role="MEDIUM FREIGHT")),
    (["SENTRY", "OVERSEER ORBITAL", "OWMER: SECURITY", "FACTION: SECURITY"],
     dict(owner="SECURITY", is_turret=True)),
    (["TURRET", "BROAD & RABIEE", "OVERSEER ORBITAL", "SENTRY", "SECURITY", "OWMER: SEURITY",
      "FACTION: SECURITY", "SIGNATURE: 1516172.38 5291.6 1427.9"], dict(is_turret=True)),
    (["LIGHT FIGHTER", "ANVIL ARROW", "UNKNOWN", "MASS: 34536.00"], dict(is_turret=False)),
]


@pytest.mark.parametrize("rows, expected", REAL_INFO)
def test_real_info_tabs(rows, expected):
    from sc_overlay.manifest import parse_ship
    ship = parse_ship(rows)
    assert {key: getattr(ship, key) for key in expected} == expected


@pytest.mark.parametrize("text", ["UNKNOWN", "UNKNG", "UNKHOWN", "UNKNOAN", "UNIKNOWN"])
def test_misread_unknown_is_not_a_faction(text):
    from sc_overlay.manifest import parse_ship
    assert parse_ship(["LIGHT FIGHTER", "ANVIL ARROW", text, "MASS: 34536.00"]).faction == ""


def test_percentages_are_not_signatures():
    from sc_overlay.manifest import parse_ship
    ship = parse_ship(["ARGO RAFT", "MEDIUM FREIGHT", "ARGO RAFT", "UNKNOWN",
                       "SIGNATURE: 100.00% H 24850.5 4 0.0", "MASS: 619872.00 T"])
    assert (ship.name, ship.role, ship.signature) == ("ARGO RAFT", "MEDIUM FREIGHT", (24850,))


def test_parts_tab():
    from sc_overlay.manifest import is_parts_tab, parse_ship
    rows = ["COOLER: MIL/3/A BLIZZARD", "SHELO:CN/2/D RPEL", "WEAPONGUN: MBA CANNON X2"]
    assert is_parts_tab(rows) and parse_ship(rows) is None
    assert not is_parts_tab(["CARGO[1]: GOLD 1.00 SCU"]) and not is_parts_tab(INFO_ROWS)


@pytest.mark.parametrize("row", ["CARGO[1]: MEDGEL 3.00 MSCU", "CAR0011: MEDGEL 3.00 MSCU",
                                 "CARB011:MEDGEL3.00 MSCU IR-9955-W1"])
def test_goods_outside_the_commodity_list(row):
    assert [(d.name, round(d.scu, 6)) for d in MATCHER.parse([OcrLine(row, 0, 0, 20)])] == [("Medgel", 0.003)]


def test_unknown_goods_are_not_listed_twice():
    t = ResultTracker(4)
    t.update([Detection("Medgel", 0.003, 0)], 0)
    assert [d.name for d in t.update([Detection("Meogel", 0.003, 0)], 1)] == ["Medgel"]


def test_panel_is_followed():
    from sc_overlay.panel import find_screens
    def cockpit(dx, dy):
        image = np.full((590, 830, 3), (90, 110, 120), np.uint8)
        outline = np.array([[60, 0], [470, 45], [536, 210], [480, 329], [70, 270], [0, 150]]) + (150 + dx, 130 + dy)
        cv2.fillPoly(image, [outline], (60, 12, 16))
        cv2.putText(image, "GOLD", (260 + dx, 270 + dy), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 0), 2)
        cv2.putText(image, "POWER", (700 + dx, 200 + dy), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        return image
    def text(image):
        found, = find_screens(image, 1440)
        return found.text_area(image)

    still, swayed = text(cockpit(0, 0)), text(cockpit(-90, 60))
    assert still.shape == swayed.shape and np.abs(still.astype(int) - swayed).mean() < 2
    assert still[:, :, 2].max() < 200                       # the white button is gone
    assert find_screens(np.full((590, 830, 3), 100, np.uint8), 1440) == []


def test_turrets_are_never_shown():
    s = scanner_module.Scanner(Config(), MATCHER, lambda *_: None, lambda e: None, lambda t: None)

    def read(*rows):
        s._understand([OcrLine(r, 0, i * 40, 20) for i, r in enumerate(rows)], 0)

    read(*INFO_ROWS)
    assert s._ship
    read("TURRET", "BROAD & RABIEE", "OVERSEER ORBITAL", "SENTRY", "SECURITY", "OWNER: SECURITY")
    assert s._ship is None and not s._info_tab and s._last_read == []
    assert s._explain_empty() == " "


def test_reads_only_the_scanning_mfd(monkeypatch):
    """A whole screen full of text, no capture box, and a second MFD."""
    s = scanner_module.Scanner(Config(), MATCHER, lambda *_: None, lambda e: None, lambda t: None)
    outline = np.array([[60, 0], [470, 45], [536, 210], [480, 329], [70, 270], [0, 150]])
    picture = np.full((1440, 3440, 3), (90, 110, 120), np.uint8)
    for left in (850, 2052):
        cv2.fillPoly(picture, [outline + (left, 907)], (60, 12, 16))
    cv2.putText(picture, "OWNER: JUNK", (300, 800), cv2.FONT_HERSHEY_SIMPLEX, 2, (255, 255, 255), 3)

    class FakeScreen:
        monitors = [None, {"left": 0, "top": 0, "width": 3440, "height": 1440}]

        def grab(self, a):
            return picture[a["top"]:a["top"] + a["height"], a["left"]:a["left"] + a["width"]]

    asked = []                          # the right-hand MFD is asked first
    s._ocr = type("Ocr", (), {"read": lambda _, im: asked.append(1) or [OcrLine("SCANNING", 0, 0, 20)]})()
    first = s._grab(FakeScreen())
    assert abs(s._mfd_at["left"] - 2052) <= 4 and first.max() < 200
    assert all(np.array_equal(first, s._grab(FakeScreen())) for _ in range(5))  # steady
    assert len(asked) == 1
    s._ocr = type("Ocr", (), {"read": lambda _, im: []})()
    picture[:] = 100                    # looking away
    assert s._grab(FakeScreen()).max() == 0


def test_mfd_is_kept_when_glare_hides_its_edges():
    s = scanner_module.Scanner(Config(), MATCHER, lambda *_: None, lambda e: None, lambda t: None)
    s._ocr = type("Ocr", (), {"read": lambda _, im: [OcrLine("SCANNING", 0, 0, 20)]})()
    picture = np.full((1440, 3440, 3), (90, 110, 120), np.uint8)
    outline = np.array([[60, 0], [470, 45], [536, 210], [480, 329], [70, 270], [0, 150]])
    cv2.fillPoly(picture, [outline + (2052, 907)], (60, 12, 16))

    class FakeScreen:
        monitors = [None, {"left": 0, "top": 0, "width": 3440, "height": 1440}]

        def grab(self, a):
            return picture[a["top"]:a["top"] + a["height"], a["left"]:a["left"] + a["width"]]

    s._grab(FakeScreen())
    place = dict(s._mfd_at)
    picture[:] = (255, 200, 0)
    s._grab(FakeScreen())
    assert s._mfd_at == place and not s._blind


# The MOLE's cargo list, as OCR read it at two sizes
MOLE = ["PASSENGERLIJ:ARGOATLS GEO (DECEASEDJ", "CARG0I21:0URATITE(RAW)9.79SCU", "CARGOI51:TIN(ORE)4.03SCU",
        "CARGOI11:LARANITE(RAW) 4.03SCU", "CARGOI8J:INERT MATERIALS 2.65SCU",
        "CARGOI4】:SILICON(RAW) 1.BB SCU", "CARG0I71:TUNGSTEN(0RE) 31.93CSCU",
        "CARG0I91:ALUMINUM(ORE)2S.98 CSCU"]
MOLE_AGAIN = ["PASSENGERIIJ:ARGO ATLS GEO IDECEASEDJ"] + [
    r.replace("2.65SCU", "2.B5 SCU").replace("1.BB SCU", "1.BBSCU") for r in MOLE[1:]]
MOLE_CARGO = [("Ouratite (Raw)", 9.79), ("Tin (Ore)", 4.03), ("Laranite (Raw)", 4.03), ("Inert Materials", 2.65),
              ("Silicon (Raw)", 1.66), ("Tungsten (Ore)", 0.3193), ("Aluminum (Ore)", 0.2598)]


def as_lines(rows):
    return [OcrLine(r, 0, i * 40, 20) for i, r in enumerate(rows)]


@pytest.mark.parametrize("rows", [MOLE, MOLE_AGAIN])
def test_long_ore_list(rows):
    from sc_overlay.manifest import is_vehicle, parse_people
    from sc_overlay.matcher import cargo_numbers
    assert [(d.name, round(d.scu, 4)) for d in MATCHER.parse(as_lines(rows))] == MOLE_CARGO
    assert cargo_numbers(rows) == {1, 2, 4, 5, 7, 8, 9}
    vehicle, = parse_people(rows)
    assert vehicle.endswith(" GEO (DECEASED)") and is_vehicle(vehicle)
    assert not is_vehicle("LENNARD FRANCISCO")


def test_scrolled_list_is_put_together():
    cargo = scanner_module.CargoList()

    def show(*rows):
        found = [Detection(name, scu, 100) for _, name, scu in rows]
        cargo.update(found, {n for n, _, _ in rows})
        return [(d.name, d.scu) for d in cargo.rows()], cargo.hidden

    top, bottom = [(1, "Gold", 1), (4, "Tin", 2)], [(4, "Tin", 2), (2, "Iron", 3), (3, "Waste", 4)]
    show(*top)
    assert show(*top) == ([("Gold", 1), ("Tin", 2)], 2)
    assert show(*bottom) == ([("Gold", 1), ("Tin", 2), ("Iron", 3), ("Waste", 4)], 0)
    assert show((1, "Neon", 5)) == ([("Neon", 5)], 0)               # another ship
    show((1, "Neon", 5)), show((1, "Neon", 5))
    assert show((1, "Neon", 6)) == ([("Neon", 5)], 0)               # one odd reading


def test_old_prices_are_marked():
    import time
    day = 24 * 3600
    assert prices.SellOffer(1, "A", "", time.time() - 220 * day).age == "price 7 months old"
    assert prices.SellOffer(1, "A", "", time.time() - 20 * day).age == ""
    assert prices.SellOffer(1, "A").age == ""


def test_a_find_stays_up():
    from sc_overlay.manifest import Report, ShipInfo
    keeper = scanner_module.FindKeeper(15)
    gold, waste = Detection("Gold", 5, 100), Detection("Waste", 1, 100)
    raft, arrow = ShipInfo("ARGO RAFT", owner="A"), ShipInfo("ANVIL ARROW", owner="B")
    blank = Report(note="No cargo recognised yet")

    def show(now, live, scanned=False):
        shown = keeper.update(live, scanned, now)
        return [d.name for d in shown.cargo], shown.ship and shown.ship.name, shown.status

    assert show(0, blank) == ([], None, "")
    assert show(1, Report([gold], ship=raft)) == (["Gold"], "ARGO RAFT", "")
    # Turning away: it stays for as long as it takes.
    assert show(5, blank) == (["Gold"], "ARGO RAFT", "Kept from your last scan")
    assert show(500, blank)[0] == ["Gold"]
    # A random empty object, for a few seconds, twice.
    for start in (600, 620):
        for t in range(10):
            assert show(start + t, blank, True) == (["Gold"], "ARGO RAFT", "Latest scan: no cargo listed")
        assert show(start + 14, blank)[0] == ["Gold"]
    # Back on the same ship, on its INFO tab.
    assert show(700, Report(ship=raft)) == (["Gold"], "ARGO RAFT", "")
    # Another ship on INFO replaces it, but only after 15 seconds.
    assert show(800, Report(ship=arrow)) == (["Gold"], "ARGO RAFT", "New target: ANVIL ARROW")
    assert show(814, Report(ship=arrow))[0] == ["Gold"]
    assert show(815, Report(ship=arrow)) == ([], "ANVIL ARROW", "")
    # Other cargo shows at once, and without the previous ship's name.
    show(900, Report([gold], ship=raft))
    assert show(901, Report([waste])) == (["Waste"], None, "")
    # An empty ship that stays scanned for 15 seconds replaces it too.
    assert show(910, blank, True)[0] == ["Waste"]
    assert show(925, blank, True)[0] == []


def test_no_idle_switch_off_while_showing_a_find(monkeypatch):
    clock, text, events, sent = [100.0], [CARGO], [], []
    monkeypatch.setattr(scanner_module.time, "monotonic", lambda: clock[0])
    s = scanner_module.Scanner(Config(), MATCHER, lambda _, r: sent.append(r), lambda e: None,
                               lambda t: None, lambda _, on: events.append(on))
    s._ocr = type("Ocr", (), {"read": lambda _, im: []})()
    s._grab = lambda _: mfd(text[0])
    s._read = lambda _: (None, as_lines(text[0]))
    s.set_active(True)
    s._start_session()
    for rows, seconds in ((CARGO, 5), ([], 400)):
        text[0] = rows
        for _ in range(int(seconds / 0.5)):
            s._scan(None, s._session)
            clock[0] += 0.5
    assert events == [] and len(sent[-1].cargo) == 3
    assert sent[-1].status == "Kept from your last scan"
    # Nothing went missing on the way, not even for a moment.
    assert all(len(r.cargo) == 3 for r in sent)
