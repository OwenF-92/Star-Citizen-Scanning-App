"""Image clean-up and local OCR."""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class OcrLine:
    text: str
    left: float
    center_y: float     # with the tilt of the MFD removed
    height: float


def preprocess(bgr: np.ndarray, upscale: float = 2.0, threshold_mode: str = "none") -> np.ndarray:
    """Grayscale, upscale and boost the contrast of a glowing-text crop."""
    # The brightest channel keeps orange, blue and red text equally bright.
    # A normal grayscale conversion makes blue and red text nearly vanish.
    gray = bgr[:, :, :3].max(axis=2)
    if upscale != 1:
        gray = cv2.resize(gray, None, fx=upscale, fy=upscale, interpolation=cv2.INTER_CUBIC)

    # Stretch contrast, ignoring the extreme 1% at each end.
    low, high = np.percentile(gray, (1, 99))
    if high - low > 10:
        gray = np.clip((gray.astype(np.float32) - low) * (255.0 / (high - low)), 0, 255)
        gray = gray.astype(np.uint8)

    if threshold_mode == "otsu":
        _, gray = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    elif threshold_mode == "adaptive":
        gray = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                     cv2.THRESH_BINARY, 41, -12)
    return gray


class OcrEngine:
    """RapidOCR on the CPU.

    One thread uses the least CPU in total. It also keeps all the work on the
    low-priority scanner thread, so the game always comes first.
    """

    def __init__(self, threads: int = 1) -> None:
        cv2.setNumThreads(threads)
        from rapidocr_onnxruntime import RapidOCR  # slow import, so done on first use

        # The crop is already upscaled, so text detection needs no further
        # enlarging (the library default is 736). This saves about 20% CPU.
        self._ocr = RapidOCR(intra_op_num_threads=threads, inter_op_num_threads=1,
                             det_limit_side_len=480)

    def read_word(self, image: np.ndarray) -> str:
        """Read one small crop that holds a single word (much faster than read)."""
        result, _ = self._ocr(image, use_det=False, use_cls=False, use_rec=True)
        return str(result[0][0]) if result else ""

    def read(self, image: np.ndarray) -> list[OcrLine]:
        # MFD text is upright, so the text-direction classifier is skipped.
        result, _ = self._ocr(image, use_cls=False)
        boxes = [np.asarray(box, np.float32) for box, _, _ in result or []]
        slope = _text_slope(boxes)
        lines = []
        for box, (_, text, _score) in zip(boxes, result or []):
            center_x, center_y = box.mean(axis=0)
            lines.append(OcrLine(text=str(text), left=float(box[:, 0].min()),
                                 center_y=float(center_y - slope * center_x),
                                 height=float(np.linalg.norm(box[3] - box[0]))))
        return lines


def _text_slope(boxes: list[np.ndarray]) -> float:
    """How far text drops per pixel to the right, because many MFDs are tilted.

    Without this, an amount at the end of a row lands on the row below.
    """
    slopes, widths = [], []
    for top_left, top_right, bottom_right, bottom_left in boxes:
        across = (top_right + bottom_right - top_left - bottom_left) / 2
        if across[0] > 2 * np.linalg.norm(bottom_left - top_left):   # long enough to judge
            slopes.append(across[1] / across[0])
            widths.append(across[0])
    if not slopes:
        return 0.0
    order = np.argsort(slopes)
    middle = np.searchsorted(np.cumsum(np.array(widths)[order]), sum(widths) / 2)
    return float(slopes[order[middle]])     # median, where wide boxes count more
