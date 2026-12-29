"""Image clean-up and local OCR."""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class OcrLine:
    text: str
    left: float
    center_y: float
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

    def read(self, image: np.ndarray) -> list[OcrLine]:
        # MFD text is upright, so the text-direction classifier is skipped.
        result, _ = self._ocr(image, use_cls=False)
        lines = []
        for box, text, _score in result or []:
            xs, ys = [p[0] for p in box], [p[1] for p in box]
            lines.append(OcrLine(text=str(text), left=float(min(xs)),
                                 center_y=float(sum(ys) / len(ys)),
                                 height=float(max(ys) - min(ys))))
        return lines
