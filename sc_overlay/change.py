"""Cheap check for "has the MFD text changed?", so most frames need no OCR."""
from __future__ import annotations

import cv2
import numpy as np

# Measured on synthetic MFD frames: noise, light and shake stay below 0.26,
# one different commodity gives 0.84 or more. A single changed digit can fall
# below the threshold, so the scanner also re-reads the text every few seconds.
_THRESHOLD = 0.30
_PATCH = 7              # pixels, a little under one character
_CONTRAST_FLOOR = 1500  # stops noise in empty areas from counting as change
_MAX_SHIFT = 12         # pixels of cockpit shake that can be compensated


class ChangeDetector:
    """Compares each frame with the last one that was read by OCR."""

    def __init__(self) -> None:
        self._reference: np.ndarray | None = None

    def reset(self) -> None:
        self._reference = None

    def accept(self, detail: np.ndarray) -> None:
        """Make this frame the one to compare with."""
        self._reference = detail

    @staticmethod
    def detail(bgr: np.ndarray) -> np.ndarray:
        """Keep the sharp detail (text) and drop the background light."""
        gray = cv2.max(cv2.max(bgr[:, :, 0], bgr[:, :, 1]), bgr[:, :, 2]).astype(np.float32)
        return cv2.GaussianBlur(gray, (0, 0), 0.8) - cv2.blur(gray, (31, 31))

    def changed(self, detail: np.ndarray) -> bool:
        ref = self._reference
        if ref is None or ref.shape != detail.shape:
            return True
        if not _differs(ref, detail):
            return False
        # The picture may only have shaken. Line the frames up and look again.
        height, width = detail.shape
        # The window fades out the edges, where new picture content appears.
        window = cv2.createHanningWindow((width, height), cv2.CV_32F)
        (dx, dy), _ = cv2.phaseCorrelate(ref, detail, window)
        shift = max(abs(dx), abs(dy))
        edge = int(shift) + 2       # strip with no picture data after moving
        if shift > _MAX_SHIFT or min(height, width) <= 2 * edge + _PATCH:
            return True
        aligned = cv2.warpAffine(detail, np.float32([[1, 0, -dx], [0, 1, -dy]]), (width, height))
        return _differs(ref[edge:-edge, edge:-edge], aligned[edge:-edge, edge:-edge])


def _differs(a: np.ndarray, b: np.ndarray) -> bool:
    """Largest local difference, relative to the contrast of the text there."""
    patch = (_PATCH, _PATCH)
    difference = cv2.blur(cv2.absdiff(a, b) ** 2, patch)
    contrast = cv2.blur(a * a + b * b, patch) + _CONTRAST_FLOOR
    return float((difference / contrast).max()) > _THRESHOLD ** 2
