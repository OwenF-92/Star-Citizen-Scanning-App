"""Which tab the Scanning MFD is on, and the passengers on its CARGO tab."""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

from rapidfuzz import fuzz, process

from .config import BASE_DIR
from .matcher import Detection, fold

log = logging.getLogger(__name__)

_INDEX = r"[\[\](){}|\dLIliJj]"    # how OCR sees "[1]"
_PASSENGER = re.compile(
    rf"(?:PASSENGER{_INDEX}{{3,4}}\s*[:;.]?|\b[A-Z]*[GB]?ER{_INDEX}{{2,5}}\s*[:;])\s*(.+)")
_DECEASED = re.compile(r"\s*\W?[IL|]?\s*D[EF]C[EF]AS[EF]D\s*[\W\dA-Z]?\s*$")
_LOOKS_LIKE_LETTER = str.maketrans("45680", "ASGBO")
_INFO_LABELS = ("OWNER", "SIGNATURE", "MASS", "MODE", "FACTION")
_PART_LABELS = ("COOLER", "MISSILE", "POWERPLANT", "QUANTUMDRIVE", "RADAR", "SELFDESTRUCT",
                "SHIELD", "WEAPONGUN", "WEAPONATTACHMENT", "TURRET", "MISSILELAUNCHER")


@dataclass(frozen=True)
class Report:
    """What the overlay should show."""
    cargo: list[Detection] = field(default_factory=list)
    people: tuple[str, ...] = ()
    note: str = ""
    hidden: int = 0                     # rows of the list not seen yet
    status: str = ""                    # set when this is kept from an earlier moment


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


def other_tab(rows: list[str]) -> str:
    """"info" or "parts" if that tab is open instead of CARGO, "turret" for the
    INFO tab of a defence turret, otherwise nothing."""
    values = [value for row in rows if (value := _value(row, _INFO_LABELS)) is not None]
    if values:
        words = " ".join(rows).upper().split()
        is_turret = (any(fuzz.ratio(word, "TURRET") >= 80 for word in words)
                     or any(fuzz.ratio(value.strip(), "SECURITY") >= 75 for value in values))
        return "turret" if is_turret else "info"
    return "parts" if any(_value(row, _PART_LABELS) is not None for row in rows) else ""


# -- helpers -----------------------------------------------------------------------
def _value(row: str, labels: tuple[str, ...]) -> str | None:
    """The text after one of these labels, allowing for OCR mistakes."""
    match = re.match(r"\W*([\w ]{3,20}?)\s*[:;]\s*(.*)", row.upper())
    if match:
        word = match[1].replace(" ", "").translate(_LOOKS_LIKE_LETTER)
        return match[2] if process.extractOne(word, labels, scorer=fuzz.ratio,
                                              score_cutoff=70) else None
    first, _, rest = row.upper().strip().partition(" ")     # the colon was missed
    return rest if first in labels and rest else None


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
