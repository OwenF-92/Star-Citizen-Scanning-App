"""Turns OCR lines into commodities and quantities."""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Iterable

from rapidfuzz import fuzz, process

from .ocr import OcrLine

# Characters OCR mixes up are folded together, in both the names and the text.
_FOLD = str.maketrans({"0": "o", "1": "l", "i": "l", "|": "l", "5": "s", "8": "b"})

# The MFD shows rows like "CARGO[1]: DISTILLED SPIRITS 1.00 SCU".
# The bracketed index comes back as "CARGOLII:", "CARGOI11:" and so on.
# The index must be there: the "CARGO" tab above the list has none.
_PREFIX = re.compile(r"\b[CG]AR[CG][O0Q]\s?[\[\](){}|】\dLIliJj]{1,6}\s*[:;.]?"
                     r"|\b[CG][A4][RB][CGB0O68][\[\](){}|】\dLIliJjO0QDC]{1,7}\s*[:;]", re.IGNORECASE)

# In this font, digits are often read as letters: 0 as O, 1 as I or l, 5 as S,
# and 6 as B or G.
_D = r"[\dOoIl|SBG]"
_AMOUNT = (rf"((?:\d|(?<![A-Za-z0-9])[OIl|]){_D}*(?:,{_D}{{3}})*)"   # whole part
           rf"(?:\s?[.,]\s?({_D}{{1,3}}))?")                 # decimals
_SCU = re.compile(rf"(?<![\d.,]){_AMOUNT}\s*([cmuµμ]?)[S5][CG]U(?![A-Za-z])", re.IGNORECASE)
# "1 00 SCU": the dot was read as a space.
_SPLIT_DECIMALS = re.compile(rf"(?<![A-Za-z\d.,])({_D}+)\s({_D}{{2}})(?=\s*[S5][CG]U)", re.IGNORECASE)
# Without "SCU" (cut off by the capture box), only trust numbers with decimals.
_BARE_NUMBER = re.compile(rf"(\d{_D}*)[.,]({_D}{{2}})")
_UNIT_FACTOR = {"": 1.0, "c": 1e-2, "m": 1e-3, "u": 1e-6, "µ": 1e-6, "μ": 1e-6}
_MAX_WORDS = 5


@dataclass(frozen=True)
class Detection:
    name: str
    scu: float | None   # None when no quantity could be read
    score: float        # 0 for goods that are not in the commodity list


def fold(text: str) -> str:
    """Comparison key: lowercase, no spaces or punctuation, look-alikes merged."""
    folded = text.lower().translate(_FOLD)
    return "".join(ch for ch in folded if ch.isalnum())


def _digits(text: str) -> str:
    return text.translate(str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1",
                                         "i": "1", "L": "1", "|": "1", ",": None,
                                         "S": "5", "s": "5", "B": "6", "b": "6", "G": "6", "g": "6"}))


def _to_number(whole: str, decimals: str | None) -> float:
    if decimals is None and "," not in whole and len(whole) >= 3:
        # The MFD always shows two decimals, and OCR sometimes loses the small
        # dot: "100 SCU" on screen is really "1.00 SCU".
        whole, decimals = whole[:-2], whole[-2:]
    return float(f"{_digits(whole)}.{_digits(decimals or '0')}")


class CommodityMatcher:
    def __init__(self, names: Iterable[str], threshold: int = 82,
                 aliases: dict[str, str] | None = None, require_label: bool = True) -> None:
        self._threshold = threshold
        self._require_label = require_label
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
            for det in self._parse_labelled(row) if self._require_label else self.parse_row(row):
                old = found.get(det.name)
                if old:
                    amounts = [d.scu for d in (old, det) if d.scu is not None]
                    det = replace(det, scu=sum(amounts) if amounts else None,
                                  score=max(old.score, det.score))
                found[det.name] = det
        return list(found.values())

    def _parse_labelled(self, row: str) -> list[Detection]:
        """Only read what follows a "CARGO[n]:" label, up to its amount.

        This ignores the names the HUD floats over loot on the ground, such as
        "DECARI POD + 1", even when they drift across the MFD.
        """
        labels = list(_PREFIX.finditer(row))
        ends = [m.start() for m in labels[1:]] + [len(row)]
        found = []
        for label, end in zip(labels, ends):
            entry = _join_decimals(row[label.end():end])
            amount = _SCU.search(entry)
            known = self.parse_row(entry[:amount.end()] if amount else entry)[:1]
            if not known and amount:
                # Not a UEX commodity (such as medgel), but it is on board.
                name = " ".join(re.sub(r"[^\w' -]", " ", entry[:amount.start()]).split())
                if sum(ch.isalpha() for ch in name) >= 3:
                    scu = _to_number(amount[1], amount[2]) * _UNIT_FACTOR[amount[3].lower()]
                    known = [Detection(name.title(), scu, 0)]
            found += known
        return found

    def parse_row(self, text: str) -> list[Detection]:
        tokens = _tokenize(text)
        matches = self._find_names(tokens)
        used = {i for start, end, _, _ in matches for i in range(start, end)}

        # Prefer amounts marked "SCU"; otherwise accept one number with decimals.
        amounts = {i: t for i, t in enumerate(tokens) if isinstance(t, float)}
        if not amounts:
            plain = {i: _BARE_NUMBER.fullmatch(t) for i, t in enumerate(tokens) if i not in used}
            plain = {i: _to_number(m[1], m[2]) for i, m in plain.items() if m}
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


def cargo_numbers(rows: list[str]) -> set[int]:
    """The n of every "CARGO[n]:" label. Gaps mean that part of the list is not
    on the screen."""
    numbers = set()
    for row in rows:
        for label in _PREFIX.finditer(row):
            inside = re.search(r"[\[\](){}|IlLi1】]\s*(\d{1,2})\s*[\[\](){}|IlLiJj1】]\s*[:;.]?\s*$", label[0])
            if inside:
                numbers.add(int(inside[1]))
    return numbers


def _join_decimals(text: str) -> str:
    return _SPLIT_DECIMALS.sub(r"\1.\2", text)


def _tokenize(text: str) -> list:
    """Split into words (str) and SCU amounts (float)."""
    text = _join_decimals(_PREFIX.sub(" ", text))
    tokens: list = []
    pos = 0
    for m in _SCU.finditer(text):
        tokens += _words(text[pos:m.start()])
        tokens.append(_to_number(m[1], m[2]) * _UNIT_FACTOR[m[3].lower()])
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
