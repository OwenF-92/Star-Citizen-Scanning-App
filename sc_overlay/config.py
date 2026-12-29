"""Settings, stored in config.json next to main.py."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config.json"
CACHE_PATH = BASE_DIR / "prices_cache.json"
TERMINALS_PATH = BASE_DIR / "terminals_cache.json"
COMMODITIES_PATH = BASE_DIR / "commodities.json"
DEBUG_DIR = BASE_DIR / "debug"
LOG_PATH = BASE_DIR / "overlay.log"

_OLD_LAYOUTS = {(24, 24, None, None), (15, 53, 515, 1.35)}


@dataclass
class Config:
    # MFD box in physical screen pixels: {"top", "left", "width", "height"}
    capture_region: dict | None = None

    track_mfd: bool = True      # follow the MFD when the cockpit sways

    # Hotkeys
    toggle_key: str = "v"
    only_when_game_focused: bool = True
    game_window_title: str = "Star Citizen"

    # OCR loop
    poll_interval_s: float = 0.25   # cheap "did the text change?" check
    scan_interval_s: float = 1.2    # shortest time between two OCR reads
    max_result_age_s: float = 5.0   # re-read this often even if nothing changed
    detect_scanned: bool = True     # start when the HUD says SCANNED
    detect_scan_mode: bool = True   # start when the signal strength is shown
    banner_interval_s: float = 0.5  # how often to look for it
    idle_off_s: float = 120.0       # switch off after this long without any cargo
    watch_mfd: bool = True          # start when something new shows up on the MFD
    watch_interval_s: float = 5.0   # shortest time between OCR reads while off
    keep_other_tab_s: float = 30.0  # keep showing the MFD tab you just left
    keep_cargo_s: float = 15.0      # an emptier target must stay this long to replace cargo
    hold_results_s: float = 4.0     # keep a row this long after OCR last saw it
    ocr_cpu_threads: int = 1
    upscale: float = 2.0
    threshold_mode: str = "none"    # "none", "otsu" or "adaptive"

    # Matching
    require_cargo_label: bool = True  # only read rows starting with "CARGO[n]:"
    match_threshold: int = 82       # for names of 8+ letters; shorter are stricter
    aliases: dict = field(default_factory=dict)  # {"text on MFD": "UEX name"}

    # Prices. The first host is the documented one; the second is the older one.
    api_base_urls: list = field(default_factory=lambda: [
        "https://api.uexcorp.uk/2.0",
        "https://api.uexcorp.space/2.0",
    ])
    price_refresh_minutes: int = 60
    star_systems: list = field(default_factory=list)  # e.g. ["Stanton"]; [] = all

    # High-value cargo blinks when any one of these is true
    high_value_per_scu: float = 10_000
    high_value_total: float = 100_000
    always_blink: list = field(default_factory=list)  # e.g. ["Elespo", "Atlasium"]

    blink_owner: bool = True        # flash the owner of a scanned ship

    # Overlay
    overlay_x: int = 15
    overlay_y: int = 9
    overlay_width: int = 515
    overlay_font_scale: float = 1.6
    overlay_opacity: float = 0.8
    show_indicator_when_off: bool = True
    locations_shown: int = 1        # 1 to 3 sell locations per commodity

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "Config":
        cfg = cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("top level must be an object")
        except FileNotFoundError:
            cfg.save(path)
            return cfg
        except (OSError, ValueError) as exc:
            log.error("config.json is unreadable (%s); using defaults", exc)
            try:
                os.replace(path, path.with_suffix(".broken.json"))
            except OSError:
                pass
            return cfg

        for f in fields(cls):
            if f.name in raw:
                setattr(cfg, f.name, raw[f.name])
        # Overlay settings that are still an earlier version's defaults follow the
        # new defaults. Anything the user chose is kept.
        layout = ("overlay_x", "overlay_y", "overlay_width", "overlay_font_scale")
        if tuple(raw.get(name) for name in layout) in _OLD_LAYOUTS:
            for name in layout:
                setattr(cfg, name, getattr(cls, name))
        cfg._sanitize()
        return cfg

    def save(self, path: Path = CONFIG_PATH) -> None:
        write_json(path, asdict(self))

    def _sanitize(self) -> None:
        """Replace values that would break the app with safe ones."""
        defaults = Config()

        def number(name: str, low: float, high: float, kind=float) -> None:
            try:
                value = kind(getattr(self, name))
            except (TypeError, ValueError):
                log.warning("config: bad value for %s, using default", name)
                value = getattr(defaults, name)
            setattr(self, name, min(max(value, low), high))

        number("scan_interval_s", 0.3, 60)
        number("poll_interval_s", 0.1, 10)
        number("max_result_age_s", 1, 600)
        number("banner_interval_s", 0.2, 10)
        number("idle_off_s", 10, 3600)
        number("watch_interval_s", 1, 600)
        number("keep_other_tab_s", 0, 600)
        number("keep_cargo_s", 0, 3600)
        number("hold_results_s", 0, 60)
        number("ocr_cpu_threads", 1, 16, int)
        number("upscale", 1, 4)
        number("match_threshold", 60, 100, int)
        number("price_refresh_minutes", 30, 24 * 60, int)
        number("high_value_per_scu", 0, 1e12)
        number("high_value_total", 0, 1e12)
        number("overlay_x", -100_000, 100_000, int)
        number("overlay_y", -100_000, 100_000, int)
        number("overlay_width", 250, 2000, int)
        number("overlay_font_scale", 0.7, 4)
        number("overlay_opacity", 0.2, 1)
        number("locations_shown", 1, 3, int)
        for name in ("aliases", "api_base_urls", "star_systems", "always_blink"):
            if not isinstance(getattr(self, name), type(getattr(defaults, name))):
                log.warning("config: bad value for %s, using default", name)
                setattr(self, name, getattr(defaults, name))
        key = self.toggle_key
        if not (isinstance(key, str) and len(key) == 1 and key.isascii() and key.isalnum()):
            log.warning("config: toggle_key must be one letter or digit, using 'v'")
            self.toggle_key = "v"
        if self.capture_region is not None:
            try:
                region = {k: int(self.capture_region[k])
                          for k in ("top", "left", "width", "height")}
                if region["width"] < 1 or region["height"] < 1:
                    raise ValueError("empty box")
                self.capture_region = region
            except (KeyError, TypeError, ValueError):
                log.warning("config: bad capture_region, please calibrate again")
                self.capture_region = None


def write_json(path: Path, data) -> None:
    """Write via a temporary file so a crash cannot leave a half-written one."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
