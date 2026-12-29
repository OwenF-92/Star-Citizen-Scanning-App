"""Reads the scan progress the game shows mid-screen: a percentage, then SCANNED."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from rapidfuzz import fuzz

DONE = 100

_TEMPLATE_PATH = Path(__file__).with_name("scanned.png")    # taken at 1440p
_TEMPLATE_HEIGHT = 1440
_SCALES = (0.8, 0.9, 1.0, 1.12, 1.25)   # HUD size differs a little between ships
_MAYBE = 0.42       # worth a quick OCR check
_CERTAIN = 0.80     # other HUD text and scenery never got above 0.57
_KERNEL = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))


def banner_region(monitor: dict) -> dict:
    """The middle of the HUD. Based on height, so it also fits ultrawide screens."""
    height = monitor["height"]
    half_width = round(0.09 * height)
    return {"left": monitor["left"] + monitor["width"] // 2 - half_width,
            "top": monitor["top"] + round(0.505 * height),
            "width": 2 * half_width, "height": round(0.095 * height)}


def mode_regions(monitor: dict) -> list[dict]:
    """The scan angle ("90°") and signal strength ("STRONG") beside the crosshair.

    The game shows them for as long as scan mode is on.
    """
    height, middle = monitor["height"], monitor["left"] + monitor["width"] // 2
    return [{"left": middle + round((offset - half) * height),
             "top": monitor["top"] + round(0.500 * height),
             "width": round(2 * half * height), "height": round(0.026 * height)}
            for offset, half in ((-0.101, 0.022), (0.102, 0.045))]


def monitor_for(region: dict, monitors: list[dict]) -> dict:
    """The monitor that holds the middle of the capture box."""
    x, y = region["left"] + region["width"] / 2, region["top"] + region["height"] / 2
    for m in monitors:
        if 0 <= x - m["left"] < m["width"] and 0 <= y - m["top"] < m["height"]:
            return m
    return monitors[0]


class BannerDetector:
    """Reads the scan state: how far along it is, or that it is finished.

    Cheap shape and colour checks come first. OCR of one word runs only when
    they find something.
    """

    def __init__(self, read_word: Callable[[np.ndarray], str]) -> None:
        self._read_word = read_word
        self._template = cv2.imdecode(np.frombuffer(_TEMPLATE_PATH.read_bytes(), np.uint8),
                                      cv2.IMREAD_GRAYSCALE)

    def scan_mode(self, angle: np.ndarray, signal: np.ndarray, screen_height: int) -> bool:
        """True if the scan angle or the signal strength can be read."""
        size = 2 * _TEMPLATE_HEIGHT / screen_height
        both = cv2.resize(np.hstack([angle, signal]), None, fx=size, fy=size,
                          interpolation=cv2.INTER_CUBIC)
        text = self._read_word(both).upper()    # one OCR call for the two of them
        if re.search(r"(?<![\d-])\d{1,2}\s*[°º]", text):
            return True
        letters = "".join(ch for ch in text.replace("0", "O") if ch.isalpha())
        return any(fuzz.partial_ratio(word, letters) >= limit and len(letters) >= len(word) - 1
                   for word, limit in (("STRONG", 80), ("MODERATE", 80), ("WEAK", 100)))

    def look(self, bgr: np.ndarray, screen_height: int) -> int | None:
        """100 for SCANNED, 0 to 99 while scanning, None if neither is shown."""
        size = screen_height / _TEMPLATE_HEIGHT
        score, spot = self._find_word_shape(bgr, size)
        if score >= _CERTAIN:
            return DONE
        bar = _find_bar(bgr, size)
        if bar is not None:
            middle, top = bar
            half = round(48 * size)
            crop = bgr[max(0, top - round(24 * size)):max(0, top - round(2 * size)),
                       max(0, middle - half):middle + half]
            state = self._understand(crop)
            if state is not None:
                return state
        if score >= _MAYBE:
            x, y, width, height = spot
            crop = bgr[max(0, y - 5):y + height + 3, max(0, x - 10):x + width + 10]
            return DONE if self._understand(crop) == DONE else None
        return None

    def _find_word_shape(self, bgr: np.ndarray, size: float):
        white = _white_text(bgr)
        best, spot = 0.0, None
        for scale in _SCALES:
            template = cv2.resize(self._template, None, fx=scale * size, fy=scale * size,
                                  interpolation=cv2.INTER_AREA)
            height, width = template.shape
            if height > white.shape[0] or width > white.shape[1]:
                continue
            _, score, _, (x, y) = cv2.minMaxLoc(
                cv2.matchTemplate(white, template, cv2.TM_CCOEFF_NORMED))
            if score > best:
                best, spot = score, (x, y, width, height)
        return best, spot

    def _understand(self, crop: np.ndarray) -> int | None:
        if crop.size == 0:
            return None
        text = self._read_word(cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC))
        text = text.upper().replace("O", "0")
        percent = re.search(r"(?<!\d)(\d{1,3})\s*%", text)
        if percent and int(percent[1]) <= 100:
            return min(int(percent[1]), 99)      # only the word SCANNED means finished
        word = "".join(ch for ch in text if ch.isalnum())
        return DONE if fuzz.ratio(word, "SCANNED") >= 80 else None   # "SCANNING": 67


def _find_bar(bgr: np.ndarray, size: float) -> tuple[int, int] | None:
    """(middle x, top y) of the cyan progress bar, which grows from the centre."""
    cyan = cv2.inRange(bgr, (200, 200, 0), (255, 255, 150))
    count, _, stats, centres = cv2.connectedComponentsWithStats(cyan)
    for i in range(1, count):
        _, top, width, height, _ = stats[i]
        if (12 * size <= width <= 130 * size and 2 * size <= height <= 9 * size
                and width >= 3 * height
                and abs(centres[i][0] - bgr.shape[1] / 2) <= 12 * size):
            return round(centres[i][0]), int(top)
    return None


def _white_text(bgr: np.ndarray) -> np.ndarray:
    """Small, bright, colourless shapes; large bright areas such as sky are removed."""
    darkest = cv2.min(cv2.min(bgr[:, :, 0], bgr[:, :, 1]), bgr[:, :, 2])
    return cv2.morphologyEx(darkest, cv2.MORPH_TOPHAT, _KERNEL)


class RisingEdge:
    """True once each time the banner appears; short dropouts don't count as gone."""

    def __init__(self, misses_until_gone: int = 3) -> None:
        self._limit = misses_until_gone
        self._misses = misses_until_gone

    def update(self, visible: bool) -> bool:
        appeared = visible and self._misses >= self._limit
        self._misses = 0 if visible else self._misses + 1
        return appeared

    def already_seen(self) -> None:
        """Do not fire for what is on screen right now."""
        self._misses = 0
