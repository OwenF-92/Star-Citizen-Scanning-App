"""Follows the Scanning MFD when the cockpit sways.

The capture box is a fixed place on the monitor, but the MFD moves a little in
turns and under G-force. This looks for the dark blue screen near the box and
cuts out only the part that holds the text, without the buttons around it.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

SEARCH = 0.14               # how far around the box to look, as a part of screen height
_SHAPE = 0.613              # height / width of the screen
_BACKGROUND = (60, 12, 16)  # its dark blue (B, G, R)


def whole_view(monitor: dict) -> dict:
    """Where MFDs can be: everything but the top third of the monitor."""
    skip = monitor["height"] // 3
    return {"left": monitor["left"], "top": monitor["top"] + skip,
            "width": monitor["width"], "height": monitor["height"] - skip}


def search_area(box: dict, monitor: dict) -> dict:
    """The box with some room around it, kept within the monitor."""
    margin = round(SEARCH * monitor["height"])
    left = max(monitor["left"], box["left"] - margin)
    top = max(monitor["top"], box["top"] - margin)
    right = min(monitor["left"] + monitor["width"], box["left"] + box["width"] + margin)
    bottom = min(monitor["top"] + monitor["height"], box["top"] + box["height"] + margin)
    return {"left": left, "top": top, "width": right - left, "height": bottom - top}


@dataclass(frozen=True)
class Screen:
    """One MFD screen, in pixels of the picture it was found in."""
    left: int
    top: int
    width: int
    height: int

    def near(self, other: "Screen", distance: float) -> bool:
        return (abs(self.left - other.left) <= distance and abs(self.top - other.top) <= distance
                and abs(self.width - other.width) <= 0.1 * other.width)

    def steadied(self, width: int) -> "Screen":
        """The same screen at a width measured before, if nearly equal. Without
        this, a pixel of difference looks like changed text."""
        if abs(self.width - width) > 10:
            return self
        height = round(width * _SHAPE)
        return Screen(self.left + (self.width - width) // 2,
                      self.top + self.height - height, width, height)

    def _point(self, across: float, down: float) -> tuple[int, int]:
        return round(self.left + across * self.width), round(self.top + down * self.height)

    def text_area(self, bgr: np.ndarray) -> np.ndarray | None:
        """The part below the tabs and above the page button. It is tilted, so
        the corners outside it are filled with the screen's own dark blue."""
        return self._cut(bgr, (0.17, 0.305), (0.671, 0.842))

    def page_button(self, bgr: np.ndarray) -> np.ndarray | None:
        """The button at the bottom with the page name, e.g. SCANNING."""
        return self._cut(bgr, (0.66, 0.83), (0.90, 1.04))

    def _cut(self, bgr: np.ndarray, upper: tuple, lower: tuple) -> np.ndarray | None:
        corners = np.array([self._point(0.03, upper[0]), self._point(0.93, upper[1]),
                            self._point(0.93, lower[1]), self._point(0.03, lower[0])], np.int32)
        mask = np.zeros(bgr.shape[:2], np.uint8)
        cv2.fillPoly(mask, [corners], 255)
        clean = np.where(mask[..., None] > 0, bgr, np.uint8(_BACKGROUND))
        x, y, w, h = cv2.boundingRect(corners)
        cut = clean[max(0, y):max(0, y + h), max(0, x):max(0, x + w)]
        if cut.shape[0] <= 40 or cut.shape[1] <= 80:
            return None
        # The screen and its buttons are blue, and all text is cyan or pink.
        # Without blue, the text stands out, even when LAMP tints everything.
        cut = cut.copy()
        cut[:, :, 0] = 0
        return cut


# Ways to pick out the dark blue, tried in turn: highest blue, highest green,
# how much bluer than green, and the size of clean-up. The first suits normal
# light. With light amplification (LAMP) on, the whole cockpit turns blue, and
# the others cut the screen loose from the frame around it.
VARIANTS = ((175, 60, 30, 0), (175, 60, 30, 15), (215, 100, 45, 15), (175, 60, 30, 25))


def find_screens(bgr: np.ndarray, monitor_height: int, variant: int = 0) -> list[Screen]:
    """All MFD screens in the picture, from left to right."""
    max_blue, max_green, bluer, cut = VARIANTS[variant]
    small = cv2.resize(bgr, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    blue, green, red = (small[:, :, i].astype(np.int16) for i in range(3))
    mask = ((blue > 35) & (blue < max_blue) & (green < max_green) & (red < 75)
            & (blue - green > bluer) & (blue - red > 25)).astype(np.uint8)
    # Close the holes left by text, and cut off thin strips of cockpit frame.
    steps = (((cv2.MORPH_CLOSE, 9), (cv2.MORPH_OPEN, cut)) if cut
             else ((cv2.MORPH_OPEN, 3), (cv2.MORPH_CLOSE, 13)))
    for step, size in steps:
        mask = cv2.morphologyEx(mask, step, np.ones((size, size), np.uint8))
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    screens = []
    for i in range(1, count):
        left, top, width, height = (2 * int(v) for v in stats[i][:4])
        filled = 4 * int(stats[i][4]) / (width * height)
        # Another size or shape: scenery, or a ship with different MFDs.
        if 0.2 < width / monitor_height < 0.7 and 1.45 < width / height < 2.0 and filled > 0.45:
            # The bright tabs can hide the top edge, so measure up from the bottom.
            full = round(width * _SHAPE)
            screens.append(Screen(left, top + height - full, width, full))
    return sorted(screens, key=lambda s: s.left)
