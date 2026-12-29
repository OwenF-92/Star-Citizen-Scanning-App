"""Everything the Scanning MFD shows besides cargo: ship details and passengers."""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field, replace
from functools import lru_cache

from rapidfuzz import fuzz, process

from .config import BASE_DIR
from .matcher import Detection, fold

log = logging.getLogger(__name__)

_INDEX = r"[\[\](){}|\dLIliJj]"    # how OCR sees "[1]"
_PASSENGER = re.compile(
    rf"(?:PASSENGER{_INDEX}{{3,4}}\s*[:;.]?|\b[A-Z]*[GB]?ER{_INDEX}{{2,5}}\s*[:;])\s*(.+)")
_DECEASED = re.compile(r"\s*\W?[IL|]?\s*D[EF]C[EF]AS[EF]D\s*[\W\dA-Z]?\s*$")
_DECIMAL = re.compile(r"([\dOSGILB]{2,})[.,][\dOSGILB]")
# Signatures have one decimal. "100.00%" also turns up in that row, and is not one.
_SIGNATURE = re.compile(r"([\dOSGILB]{2,})[.,][\dOSGILB](?![\dOSGILB%])")
_LOOKS_LIKE_LETTER = str.maketrans("45680", "ASGBO")
_LOOKS_LIKE_DIGIT = str.maketrans("OSGILB", "056118")
_INFO_LABELS = ("OWNER", "SIGNATURE", "MASS", "MODE", "FACTION")
_PART_LABELS = ("COOLER", "MISSILE", "POWERPLANT", "QUANTUMDRIVE", "RADAR", "SELFDESTRUCT",
                "SHIELD", "WEAPONGUN", "WEAPONATTACHMENT", "TURRET", "MISSILELAUNCHER")
_ROLES = ("EXPEDITION", "EXPLORATION", "PATHFINDER", "TOURING", "STARTER", "RACING", "INTERCEPTOR",
          "LIGHT FIGHTER", "MEDIUM FIGHTER", "HEAVY FIGHTER", "STEALTH FIGHTER", "SNUB FIGHTER",
          "LIGHT FREIGHT", "MEDIUM FREIGHT", "HEAVY FREIGHT", "STEALTH BOMBER", "HEAVY BOMBER",
          "GUNSHIP", "DROPSHIP", "MINING", "SALVAGE", "MEDICAL", "REFUELLING", "TRANSPORT")
_BUTTONS = ("INFO", "PARTS", "CARGO", "QTM", "RADR", "PROX", "HIT", "MISL", "SCANNING",
            "INFO PARTS CARGO", "POWER", "ENGINE", "DOOR", "LOCK", "LIGHTS", "QUANTUM")


@dataclass(frozen=True)
class ShipInfo:
    name: str = ""
    role: str = ""                      # e.g. "LIGHT FIGHTER"
    faction: str = ""
    owner: str = ""
    signature: tuple[int, ...] = ()     # in the order the MFD shows them
    mass: int = 0
    mode: str = ""                      # flight mode, e.g. "SCM"
    no_owner: bool = False              # the list was readable and had no owner

    def same_ship(self, other: "ShipInfo") -> bool:
        if (self.owner and other.no_owner) or (self.no_owner and other.owner):
            return False
        return all(not a or not b or fuzz.ratio(a, b) >= 80
                   for a, b in ((self.name, other.name), (self.owner, other.owner)))

    @property
    def is_turret(self) -> bool:
        """Defence turrets say TURRET, and belong to SECURITY."""
        return (any(fuzz.ratio(word, "TURRET") >= 80 for word in f"{self.role} {self.name}".split())
                or any(fuzz.ratio(text, "SECURITY") >= 75 for text in (self.owner, self.faction)))

    @property
    def has_owner(self) -> bool:
        """A person: not a blank, and not the ship's own faction."""
        nobody = ("UNKNOWN", "NONE", "N/A", self.faction)
        return bool(self.owner) and all(fuzz.ratio(self.owner, word) < 80 for word in nobody)


@dataclass(frozen=True)
class Report:
    """What the overlay should show."""
    cargo: list[Detection] = field(default_factory=list)
    people: tuple[str, ...] = ()
    ship: ShipInfo | None = None
    note: str = ""
    hidden: int = 0                     # rows of the list not seen yet
    status: str = ""                    # set when this is kept from an earlier moment


class ShipVote:
    """Combines several readings of one ship, as OCR sometimes gets a letter or
    digit of the small print wrong.

    Words: the most common reading wins. Numbers: shown only once two readings
    agree. Reading the same still picture at the same size repeats the same
    mistake, so for numbers such repeats count only once.
    """

    def __init__(self) -> None:
        self._words = {name: Counter() for name in ("name", "role", "faction", "owner", "mode")}
        self._numbers: list[list[tuple[float, int]]] = [[], [], [], []]    # signature x3, mass
        self._no_owner = Counter()

    def add(self, ship: ShipInfo | None, size: float) -> None:
        if not ship:
            return
        for name, votes in self._words.items():
            if getattr(ship, name):
                votes[getattr(ship, name)] += 1
        if ship.owner or ship.no_owner:
            self._no_owner[ship.no_owner] += 1
        for slot, value in zip(self._numbers, (*ship.signature, 0, 0, 0)[:3] + (ship.mass,)):
            if value and (size, value) not in slot:
                slot.append((size, value))
                del slot[:-10]

    def result(self) -> ShipInfo:
        *signature, mass = map(self._agreed, self._numbers)
        if 0 in signature:
            signature = signature[:signature.index(0)]
        words = {name: max(votes, key=lambda w: (votes[w], len(w)), default="")
                 for name, votes in self._words.items()}
        return ShipInfo(**words, signature=tuple(signature), mass=mass,
                        no_owner=self._no_owner[True] > self._no_owner[False])

    @property
    def complete(self) -> bool:
        return all(map(self._agreed, self._numbers))

    @staticmethod
    def _agreed(readings: list[tuple[float, int]]) -> int:
        values = [value for _, value in readings]

        def support(value: int) -> int:
            return sum(abs(value - other) <= 0.005 * value for other in values)
        best = max(values, key=support, default=0)
        return best if best and support(best) >= 2 else 0


def parse_people(rows: list[str]) -> tuple[str, ...]:
    """Names from rows like 'PASSENGER[1]: LENNARD FRANCISCO'."""
    names = []
    for row in rows:
        match = _PASSENGER.search(row.upper())
        if match:
            name = re.sub(r"\s*[\"“”]([^\"“”]+)[\"“”]\s*", r' "\1" ', match[1])
            name, dead = _DECEASED.subn("", name)
            vehicle = _find_ship(name)
            name = vehicle[0] if vehicle else " ".join(name.split())
            names.append(name + (" (DECEASED)" if dead else ""))
    return tuple(names)


def is_vehicle(name: str) -> bool:
    """The game also lists vehicles in the hold as passengers, e.g. ARGO ATLS GEO."""
    return _find_ship(name.replace(" (DECEASED)", "")) is not None


def is_parts_tab(rows: list[str]) -> bool:
    """True for the PARTS tab, which lists components such as 'COOLER: ...'."""
    return sum(_label(row, _PART_LABELS) is not None for row in rows) >= 1


def parse_ship(rows: list[str]) -> ShipInfo | None:
    """Details from the INFO tab, or None if that tab is not open."""
    found: dict[str, str] = {}
    headings: list[str] = []
    for row in (r.upper().strip(" .·:;") for r in rows):
        labelled = _label(row, _INFO_LABELS)
        if labelled:
            found.setdefault(*labelled)
        elif not found and sum(ch.isalpha() for ch in row) >= 3 and not _is_button(row):
            headings.append(row)
    if not found:
        return None
    name, role, faction = _read_headings(headings)
    signature_text = found.get("SIGNATURE", "")
    # The game sometimes leaves a part's name in this row; then it is no signature.
    signature = () if re.search(r"[A-Z]{5,}|/", signature_text) else tuple(
        _number(n) for n in _SIGNATURE.findall(signature_text))[:3]
    mass = _DECIMAL.search(found.get("MASS", "").replace(" ", ""))
    # A letter O between digits is a zero, as in ELIZABETH2O20.
    owner = re.sub(r"(?<=\d)O(?=\d)", "0", found.get("OWNER", "").strip())
    return ShipInfo(name, role, _known(found.get("FACTION", faction)), owner, signature,
                    _number(mass[1]) if mass else 0, _clean_mode(found.get("MODE", "")),
                    no_owner=bool(name) and "SIGNATURE" in found and not owner)


def short_number(value: int) -> str:
    """1712 -> 1.7K, like the game's own HUD."""
    if value < 1000:
        return str(value)
    thousands = value / 1000
    return f"{thousands:.1f}K" if thousands < 100 else f"{thousands:,.0f}K"


# -- helpers -----------------------------------------------------------------------
def _label(row: str, labels: tuple[str, ...]) -> tuple[str, str] | None:
    """Split 'SIGNATURE: 1712.4' into (label, rest), allowing for OCR mistakes."""
    match = re.match(r"\W*([\w ]{3,20}?)\s*[:;]\s*(.*)", row.upper())
    if match:
        word = match[1].replace(" ", "").translate(_LOOKS_LIKE_LETTER)
        hit = process.extractOne(word, labels, scorer=fuzz.ratio, score_cutoff=70)
        return (hit[0], match[2]) if hit else None
    first, _, rest = row.upper().strip().partition(" ")     # the colon was missed
    return (first, rest) if first in labels and rest else None


def _read_headings(headings: list[str]) -> tuple[str, str, str]:
    """(name, role, faction) from the lines above the list.

    The MFD shows: a scrolling title (often cut off), the role, the full ship
    name on one or two lines, and the faction.
    """
    best = (0.0, 0, 0, "")
    for start in range(len(headings)):
        for end in range(start + 1, min(start + 3, len(headings)) + 1):
            hit = _find_ship("".join(headings[start:end]))
            if hit and hit[1] >= best[0]:       # >= takes the full name, not the title
                best = (hit[1], start, end, hit[0])
    score, start, end, name = best
    if not score:                               # not a ship we know, such as a turret
        lines = [h for h in headings if _known(h)]
        if len(lines) >= 3 and fuzz.partial_ratio(lines[0], lines[2]) >= 80:
            lines = lines[1:]
        if len(lines) < 2:
            return (lines[0] if lines else ""), "", ""
        return lines[1], lines[0], ""
    after = headings[end] if end < len(headings) else ""
    role = headings[start - 1] if start else ""
    if not role and _clean_role(after) in _ROLES:       # only the title was readable
        return name, _clean_role(after), ""
    if role and fuzz.partial_ratio(fold(role), fold(name)) >= 80:
        role = ""                               # that was the scrolling title
    return name, _clean_role(role), _known(after)


def _clean_role(role: str) -> str:
    hit = process.extractOne(role, _ROLES, scorer=fuzz.ratio, score_cutoff=80)
    return hit[0] if hit else role


def _find_ship(text: str) -> tuple[str, float] | None:
    names = _ship_names()
    hit = process.extractOne(fold(text), list(names), scorer=fuzz.ratio, score_cutoff=84)
    return (names[hit[0]], hit[1]) if hit else None


@lru_cache(maxsize=1)
def _ship_names() -> dict[str, str]:
    """Comparison key -> name as shown."""
    try:
        names = json.loads((BASE_DIR / "ships.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.error("Cannot read ships.json: %s", exc)
        return {}
    result = {}
    for name in names:
        plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().upper()
        result[fold(plain)] = plain
        if plain.startswith("C.O. "):
            full = plain.replace("C.O. ", "CONSOLIDATED OUTLAND ")
            result[fold(full)] = full
    return result


def _is_button(row: str) -> bool:
    words = row.split()
    return all(len(w) < 3 or process.extractOne(w, _BUTTONS, scorer=fuzz.ratio, score_cutoff=75)
               or w == "OTM" for w in words)


def _known(text: str) -> str:
    return "" if text.startswith("UNK") or fuzz.ratio(text, "UNKNOWN") >= 65 else text


def _clean_mode(text: str) -> str:
    """Correct small misreads of the known flight modes."""
    text = text.strip()
    if fuzz.ratio(text, "QUANTUM") >= 70:
        return "QUANTUM"
    for known in ("SCM", "NAV"):
        if fuzz.ratio(text[:3], known) >= 66:
            return known
    return text


def _number(text: str) -> int:
    digits = text.translate(_LOOKS_LIKE_DIGIT)
    return int(digits) if digits.isdigit() else 0
