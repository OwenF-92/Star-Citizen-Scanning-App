"""Turns OCR lines into commodities and quantities."""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Iterable

from rapidfuzz import fuzz, process

from .ocr import OcrLine

# Characters OCR mixes up are folded together, in both the names and the text.
_FOLD = str.maketrans({"0": "o", "1": "l", "i": "l", "|": "l", "5": "s", "8": "b"})

# "32 SCU", "32SCU", "1,200 SCU", "12/96 SCU" (12 is used), "50 cSCU"
_SCU = re.compile(
    r"(?<![\d.,/])(\d[\dOo,]*(?:\.\d+)?)(?:\s*/\s*\d[\dOo,.]*)?\s*([cmuµμ]?)[S5]CU(?![A-Za-z])",
    re.IGNORECASE)
_BARE_NUMBER = re.compile(r"[xX]?(\d[\d,]*(?:\.\d+)?)[xX]?")
_UNIT_FACTOR = {"": 1.0, "c": 1e-2, "m": 1e-3, "u": 1e-6, "µ": 1e-6, "μ": 1e-6}
_MAX_WORDS = 5


@dataclass(frozen=True)
class Detection:
    name: str
    scu: float | None   # None when no quantity could be read
    score: float


def fold(text: str) -> str:
    """Comparison key: lowercase, no spaces or punctuation, look-alikes merged."""
    folded = text.lower().translate(_FOLD)
    return "".join(ch for ch in folded if ch.isalnum())


def _to_number(text: str) -> float:
    return float(text.replace(",", "").replace("O", "0").replace("o", "0"))


class CommodityMatcher:
    def __init__(self, names: Iterable[str], threshold: int = 82,
                 aliases: dict[str, str] | None = None) -> None:
        self._threshold = threshold
        self._by_key: dict[str, str] = {}
        for name in names:
            self._by_key.setdefault(fold(name), name)
        for alias, name in (aliases or {}).items():
            self._by_key[fold(str(alias))] = str(name)
        self._by_key.pop("", None)
        self._keys = list(self._by_key)

    def parse(self, lines: list[OcrLine]) -> list[Detection]:
        """Find every commodity; repeated entries are added together."""
        found: dict[str, Detection] = {}
        for row in group_rows(lines):
            for det in self.parse_row(row):
                old = found.get(det.name)
                if old:
                    amounts = [d.scu for d in (old, det) if d.scu is not None]
                    det = replace(det, scu=sum(amounts) if amounts else None,
                                  score=max(old.score, det.score))
                found[det.name] = det
        return list(found.values())

    def parse_row(self, text: str) -> list[Detection]:
        tokens = _tokenize(text)
        matches = self._find_names(tokens)
        used = {i for start, end, _, _ in matches for i in range(start, end)}

        # Prefer amounts marked "SCU"; otherwise accept one plain number per row.
        amounts = {i: t for i, t in enumerate(tokens) if isinstance(t, float)}
        if not amounts:
            plain = {i: _BARE_NUMBER.fullmatch(t) for i, t in enumerate(tokens) if i not in used}
            plain = {i: _to_number(m[1]) for i, m in plain.items() if m}
            amounts = plain if len(plain) == 1 else {}

        results = []
        for n, (start, end, name, score) in enumerate(matches):
            next_start = matches[n + 1][0] if n + 1 < len(matches) else len(tokens)
            prev_end = matches[n - 1][1] if n else 0
            after = [i for i in amounts if end <= i < next_start]
            before = [i for i in amounts if prev_end <= i < start]
            # "Gold 32 SCU" is the normal order; "32 SCU Gold" also works.
            index = after[0] if after else before[-1] if before else None
            scu = amounts.pop(index) if index is not None else None
            results.append(Detection(name, scu, score))
        return results

    def _find_names(self, tokens: list) -> list[tuple[int, int, str, float]]:
        """Best non-overlapping (start, end, name, score) matches, left to right."""
        candidates = []
        for start in range(len(tokens)):
            for end in range(start + 1, min(start + _MAX_WORDS, len(tokens)) + 1):
                words = tokens[start:end]
                if isinstance(words[-1], float):
                    break  # an amount always separates two names
                if not any(ch.isalpha() for w in words for ch in w):
                    continue
                key = fold("".join(words))
                hit = process.extractOne(key, self._keys, scorer=fuzz.ratio, score_cutoff=60)
                if not hit or hit[1] < self._required_score(hit[0]):
                    continue
                total = len(key) + len(hit[0])
                same = total * hit[1] / 100
                # Matching letters minus wrong ones: favours "Quantainium (Raw)"
                # over "Quantainium", but not extra unrelated words.
                rank = same - (total - same)
                candidates.append((rank, start, end, self._by_key[hit[0]], hit[1]))

        chosen: list[tuple[int, int, str, float]] = []
        for _, start, end, name, score in sorted(candidates, key=lambda c: (-c[0], c[1])):
            if all(end <= s or start >= e for s, e, _, _ in chosen):
                chosen.append((start, end, name, score))
        return sorted(chosen)

    def _required_score(self, key: str) -> float:
        """Short names need a closer match, or 'Told' would become 'Gold'."""
        if len(key) <= 4:
            return 100
        if len(key) == 5:
            return max(self._threshold, 88)
        if len(key) <= 7:
            return max(self._threshold, 85)
        return self._threshold


def _tokenize(text: str) -> list:
    """Split into words (str) and SCU amounts (float)."""
    tokens: list = []
    pos = 0
    for m in _SCU.finditer(text):
        tokens += _words(text[pos:m.start()])
        tokens.append(_to_number(m[1]) * _UNIT_FACTOR[m[2].lower()])
        pos = m.end()
    return tokens + _words(text[pos:])


def _words(text: str) -> list[str]:
    return [w for w in text.split() if fold(w)]


def group_rows(lines: list[OcrLine]) -> list[str]:
    """Join OCR boxes that sit side by side, e.g. a name and its amount."""
    rows: list[list[OcrLine]] = []
    for line in sorted(lines, key=lambda item: item.center_y):
        if rows:
            anchor = rows[-1][0]
            if abs(line.center_y - anchor.center_y) < 0.5 * min(line.height, anchor.height):
                rows[-1].append(line)
                continue
        rows.append([line])
    return [" ".join(item.text for item in sorted(row, key=lambda i: i.left)) for row in rows]
