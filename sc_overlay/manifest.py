"""Everything the Scanning MFD shows besides cargo: ship details and passengers."""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from rapidfuzz import fuzz

from .matcher import Detection

_INDEX = r"[\[\](){}|\dLIliJj]"    # how OCR sees "[1]"
_PASSENGER = re.compile(
    rf"(?:PASSENGER{_INDEX}{{3,4}}\s*[:;.]?|\b[A-Z]*[GB]?ER{_INDEX}{{2,5}}\s*[:;])\s*(.+)")
_OWNER = re.compile(r"\b[O0]WNER\s*[:;.]?\s*(.*)")
_SIGNATURE = re.compile(r"\bS[I1L]?GNATURE\s*[:;.]?\s*(.*)")
_MASS = re.compile(r"\bMASS\s*[:;.]\s*([\dOSGIL,]+)")
_MODE = re.compile(r"\bM[O0]DE\s*[:;.]\s*(.*)")
_DECIMAL = re.compile(r"([\dOSGIL]{2,})\.[\dOSGIL]")
_TABS = {"INFO", "PARTS", "CARGO", "QTM", "RADR", "PROX", "HIT", "MISL", "SCANNING"}


@dataclass(frozen=True)
class ShipInfo:
    name: str = ""
    detail: str = ""                    # the smaller lines under the name
    owner: str = ""
    signature: tuple[int, ...] = ()     # in the order the MFD shows them
    mass: int = 0
    mode: str = ""                      # flight mode, e.g. "SCM MODE"
    no_owner: bool = False              # the list was readable and had no owner

    def same_ship(self, other: "ShipInfo") -> bool:
        if (self.owner and other.no_owner) or (self.no_owner and other.owner):
            return False
        return all(not a or not b or fuzz.ratio(a, b) >= 80
                   for a, b in ((self.name, other.name), (self.owner, other.owner)))

    def updated_by(self, new: "ShipInfo") -> "ShipInfo":
        """Fill in what a newer read has, and keep what it missed."""
        def better(old: str, latest: str) -> str:
            return latest if len(latest) > len(old) else old    # OCR tends to drop letters
        return replace(new, name=better(self.name, new.name), owner=better(self.owner, new.owner),
                       detail=better(self.detail, new.detail), mode=new.mode or self.mode,
                       no_owner=self.no_owner or new.no_owner)

    @property
    def has_owner(self) -> bool:
        return bool(self.owner) and all(fuzz.ratio(self.owner, word) < 80
                                        for word in ("UNKNOWN", "NONE", "N/A"))


class NumberVote:
    """Trusts a signature or mass only when two readings agree, as OCR sometimes
    gets a digit of the small print wrong. Reading the same still picture at the
    same size repeats the same mistake, so such repeats count only once."""

    def __init__(self) -> None:
        self._readings: list[list[tuple[float, int]]] = [[], [], [], []]     # three signatures, mass

    def add(self, ship: ShipInfo | None, size: float) -> None:
        if ship:
            for slot, value in zip(self._readings, (*ship.signature, 0, 0, 0)[:3] + (ship.mass,)):
                if value and (size, value) not in slot:
                    slot.append((size, value))
                    del slot[:-10]

    def apply(self, ship: ShipInfo) -> ShipInfo:
        *signature, mass = map(self._agreed, self._readings)
        if 0 in signature:
            signature = signature[:signature.index(0)]
        return replace(ship, signature=tuple(signature), mass=mass)

    @property
    def complete(self) -> bool:
        return all(map(self._agreed, self._readings))

    @staticmethod
    def _agreed(readings: list[tuple[float, int]]) -> int:
        values = [value for _, value in readings]

        def support(value: int) -> int:
            return sum(abs(value - other) <= 0.005 * value for other in values)
        best = max(values, key=support, default=0)
        return best if best and support(best) >= 2 else 0


@dataclass(frozen=True)
class Report:
    """What the overlay should show."""
    cargo: list[Detection] = field(default_factory=list)
    people: tuple[str, ...] = ()
    ship: ShipInfo | None = None
    note: str = ""


def parse_people(rows: list[str]) -> tuple[str, ...]:
    """Names from rows like 'PASSENGER[1]: LENNARD FRANCISCO'."""
    names = []
    for row in rows:
        match = _PASSENGER.search(row.upper())
        if match:
            name = re.sub(r"\s*[\"“”]([^\"“”]+)[\"“”]\s*", r' "\1" ', match[1])
            names.append(" ".join(name.split()))
    return tuple(names)


def parse_ship(rows: list[str]) -> ShipInfo | None:
    """Details from the INFO tab, or None if that tab is not open."""
    owner, mode, signature, mass, heading, found = "", "", (), 0, [], False
    signature_row = False
    for row in (r.upper().strip(" .·") for r in rows):
        if match := _OWNER.search(row):
            owner, found = match[1].strip(), True
        elif match := _SIGNATURE.search(row):
            signature_row = True
            signature, found = tuple(_number(n) for n in _DECIMAL.findall(match[1]))[:3], True
        elif match := _MASS.search(row):
            mass, found = _number(match[1]), True
        elif match := _MODE.search(row):
            mode, found = _clean_mode(match[1]), True
        elif re.match(r"MASS\s*[:;.]", row):
            found = True
        elif not found and not set(row.split()) & _TABS and len(row) > 2:
            heading.append(row)
    if not found:
        return None
    name = heading[0] if heading else ""
    details = [h for h in heading[1:] if fuzz.ratio(h, name) < 80 and fuzz.ratio(h, "UNKNOWN") < 80]
    return ShipInfo(name, " · ".join(dict.fromkeys(details)), owner, signature, mass, mode,
                    no_owner=bool(name) and signature_row and not owner)


def _clean_mode(text: str) -> str:
    """The game has two flight modes, so small misreads can be corrected."""
    for known in ("SCM", "NAV"):
        if fuzz.ratio(text.strip()[:3], known) >= 66:
            return known
    return text.strip()


def short_number(value: int) -> str:
    """1712 -> 1.7K. Rounded, because OCR can get a single digit wrong."""
    if value < 1000:
        return str(value)
    thousands = value / 1000
    return f"{thousands:.1f}K" if thousands < 10 else f"{round(thousands, -1 if thousands >= 100 else 0):,.0f}K"


def _number(text: str) -> int:
    digits = text.translate(str.maketrans({"O": "0", "S": "5", "G": "6", "I": "1", "L": "1", ",": None}))
    return int(digits) if digits.isdigit() else 0
