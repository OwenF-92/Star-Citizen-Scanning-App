"""Commodity prices from the public UEX API, cached on disk and in memory."""
from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

import requests

from . import __version__
from .config import CACHE_PATH, COMMODITIES_PATH, TERMINALS_PATH, write_json

log = logging.getLogger(__name__)

_TIMEOUT = (10, 60)
_KEEP_LOCATIONS = 3
_CACHE_VERSION = 2
_TERMINALS_MAX_AGE_S = 24 * 3600
_TERMINAL_FIELDS = ("id", "name", "star_system_name", "is_available_live")


@dataclass(frozen=True)
class SellOffer:
    price: float        # aUEC per SCU
    terminal: str
    system: str = ""
    reported: float = 0.0   # when a player last reported it

    @property
    def location(self) -> str:
        if self.system and self.system not in self.terminal:
            return f"{self.terminal} ({self.system})"
        return self.terminal

    @property
    def age(self) -> str:
        """A warning for old prices, or nothing."""
        months = (time.time() - self.reported) / (30.4 * 24 * 3600) if self.reported else 0
        return f"price {months:.0f} months old" if months >= 2 else ""


@dataclass(frozen=True)
class Commodity:
    name: str
    illegal: bool = False
    offers: tuple[SellOffer, ...] = ()   # best price first


@dataclass(frozen=True)
class PriceBook:
    """Immutable, so the threads can share it and swap in a new one safely."""
    commodities: dict[str, Commodity] = field(default_factory=dict)
    fetched_at: float = 0.0

    def get(self, name: str) -> Commodity:
        return self.commodities.get(name) or Commodity(name)

    @property
    def has_prices(self) -> bool:
        return self.fetched_at > 0

    @property
    def age_minutes(self) -> float:
        return (time.time() - self.fetched_at) / 60


@dataclass(frozen=True)
class HighValueRule:
    """Decides which cargo is worth blinking for."""
    per_scu: float = 10_000
    total: float = 100_000
    always: frozenset[str] = frozenset()    # names in lower case

    def matches(self, commodity: Commodity, scu: float | None) -> bool:
        if commodity.name.casefold() in self.always:
            return True
        if not commodity.offers:
            return False
        price = commodity.offers[0].price
        return price >= self.per_scu or price * (scu or 0) >= self.total


def local_names(path: Path = COMMODITIES_PATH) -> list[str]:
    try:
        return [str(n) for n in json.loads(path.read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError) as exc:
        log.error("Cannot read %s: %s", path.name, exc)
        return []


def load_cache(path: Path = CACHE_PATH) -> PriceBook:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        commodities = {
            c["name"]: Commodity(c["name"], bool(c["illegal"]),
                                 tuple(SellOffer(**o) for o in c["offers"]))
            for c in raw["commodities"]
        }
        # Caches from before raw ore prices still work, but are replaced at once.
        current = raw.get("version") == _CACHE_VERSION
        return PriceBook(commodities, float(raw["fetched_at"]) if current else 1.0)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.warning("Ignoring unreadable price cache: %s", exc)
    return PriceBook()


def save_cache(book: PriceBook, path: Path = CACHE_PATH) -> None:
    write_json(path, {"version": _CACHE_VERSION, "fetched_at": book.fetched_at,
                      "commodities": [asdict(c) for c in book.commodities.values()]})


def fetch(base_urls: list[str], star_systems: list[str] | None = None,
          terminals_path: Path = TERMINALS_PATH) -> PriceBook:
    """Download all prices. Tries each host in turn."""
    error: Exception | None = None
    for base in base_urls:
        started = time.monotonic()
        try:
            book = _fetch_from(base, star_systems, terminals_path)
            log.info("Prices downloaded from %s in %.1f s", base, time.monotonic() - started)
            return book
        except (requests.RequestException, ValueError) as exc:
            log.warning("UEX request to %s failed after %.1f s: %s",
                        base, time.monotonic() - started, exc)
            error = exc
    raise RuntimeError(f"UEX API unavailable: {error}")


def _fetch_from(base: str, star_systems: list[str] | None, terminals_path: Path) -> PriceBook:
    saved, fresh = _load_terminals(terminals_path)
    with ThreadPoolExecutor(max_workers=4) as pool:     # all requests at the same time
        # commodities_prices needs a filter per call; the _all version returns
        # every commodity at every terminal in one request.
        prices = pool.submit(_get, base, "commodities_prices_all")
        raw = pool.submit(_get, base, "commodities_raw_prices_all")     # ore, unrefined
        commodities = pool.submit(_get, base, "commodities")
        terminals = None if fresh else pool.submit(_get, base, "terminals")

    if terminals:
        try:
            saved = [{k: t.get(k) for k in _TERMINAL_FIELDS} for t in terminals.result()]
            write_json(terminals_path, {"fetched_at": time.time(), "terminals": saved})
        except (requests.RequestException, ValueError, OSError) as exc:
            if star_systems and not saved:
                raise ValueError(f"no terminal details for the star_systems filter: {exc}")
            log.warning("Terminal details not updated: %s", exc)
    rows = prices.result()
    try:
        rows = rows + raw.result()
    except (requests.RequestException, ValueError) as exc:
        log.warning("No raw ore prices: %s", exc)
    return build_book(rows, commodities.result(), saved, star_systems)


def _load_terminals(path: Path) -> tuple[list[dict], bool]:
    """Saved terminals, and whether they are recent. They only change with game
    patches, but they are almost half of the full download."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        terminals = [dict(t) for t in raw["terminals"]]
        return terminals, 0 <= time.time() - float(raw["fetched_at"]) < _TERMINALS_MAX_AGE_S
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.warning("Ignoring unreadable terminal cache: %s", exc)
    return [], False


def _get(base: str, resource: str) -> list[dict]:
    response = requests.get(f"{base.rstrip('/')}/{resource}", timeout=_TIMEOUT,
                            headers={"User-Agent": f"sc-cargo-overlay/{__version__}"})
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict) or body.get("status") != "ok" \
            or not isinstance(body.get("data"), list) or not body["data"]:
        raise ValueError(f"unexpected answer for {resource}")
    return body["data"]


def build_book(prices: list[dict], commodities: list[dict], terminals: list[dict],
               star_systems: list[str] | None = None) -> PriceBook:
    wanted = {str(s).casefold() for s in star_systems or []}
    terminal_by_id = {t.get("id"): t for t in terminals}
    illegal = {c["name"]: bool(c.get("is_illegal")) for c in commodities if c.get("name")}

    # commodity -> terminal -> (is a quality-graded price, offer)
    offers: dict[str, dict[str, tuple[bool, SellOffer]]] = {name: {} for name in illegal}
    for row in prices:
        name, price = row.get("commodity_name"), float(row.get("price_sell") or 0)
        if not name or price <= 0:
            continue
        info = terminal_by_id.get(row.get("id_terminal"), {})
        if info.get("is_available_live") == 0:
            continue
        system = info.get("star_system_name") or ""
        if wanted and system.casefold() not in wanted:
            continue
        terminal = row.get("terminal_name") or info.get("name") or "Unknown terminal"
        graded = bool(row.get("quality"))
        by_terminal = offers.setdefault(name, {})
        old = by_terminal.get(terminal)
        # Scanned cargo has no visible quality, so ungraded prices come first.
        if old is None or (graded, -price) < (old[0], -old[1].price):
            by_terminal[terminal] = (graded, SellOffer(
                price, terminal, system, float(row.get("date_modified") or 0)))

    book = {}
    for name, by_terminal in offers.items():
        best = sorted(by_terminal.values(), key=lambda o: (o[0], -o[1].price))
        book[name] = Commodity(name, illegal.get(name, False),
                               tuple(o for _, o in best[:_KEEP_LOCATIONS]))
    if not any(c.offers for c in book.values()):
        raise ValueError("no sell prices in the answer")
    return PriceBook(book, time.time())
