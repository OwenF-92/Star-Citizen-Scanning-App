"""Commodity prices from the public UEX API, cached on disk and in memory."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import requests

from . import __version__
from .config import CACHE_PATH, COMMODITIES_PATH, write_json

log = logging.getLogger(__name__)

_TIMEOUT = (10, 60)
_KEEP_LOCATIONS = 3


@dataclass(frozen=True)
class SellOffer:
    price: float        # aUEC per SCU
    terminal: str
    system: str = ""

    @property
    def location(self) -> str:
        return f"{self.terminal} ({self.system})" if self.system else self.terminal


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
        return PriceBook(commodities, float(raw["fetched_at"]))
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.warning("Ignoring unreadable price cache: %s", exc)
    return PriceBook()


def save_cache(book: PriceBook, path: Path = CACHE_PATH) -> None:
    write_json(path, {"fetched_at": book.fetched_at,
                      "commodities": [asdict(c) for c in book.commodities.values()]})


def fetch(base_urls: list[str], star_systems: list[str] | None = None) -> PriceBook:
    """Download all prices in three requests. Tries each host in turn."""
    error: Exception | None = None
    for base in base_urls:
        try:
            with requests.Session() as session:
                session.headers["User-Agent"] = f"sc-cargo-overlay/{__version__}"
                # commodities_prices needs a filter per call; the _all version
                # returns every commodity at every terminal in one request.
                prices = _get(session, base, "commodities_prices_all")
                commodities = _get(session, base, "commodities")
                try:
                    terminals = _get(session, base, "terminals")
                except (requests.RequestException, ValueError) as exc:
                    if star_systems:
                        raise   # the filter cannot work without terminal data
                    log.warning("No terminal details (%s); star systems not shown", exc)
                    terminals = []
            return build_book(prices, commodities, terminals, star_systems)
        except (requests.RequestException, ValueError) as exc:
            log.warning("UEX request to %s failed: %s", base, exc)
            error = exc
    raise RuntimeError(f"UEX API unavailable: {error}")


def _get(session: requests.Session, base: str, resource: str) -> list[dict]:
    response = session.get(f"{base.rstrip('/')}/{resource}", timeout=_TIMEOUT)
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
            by_terminal[terminal] = (graded, SellOffer(price, terminal, system))

    book = {}
    for name, by_terminal in offers.items():
        best = sorted(by_terminal.values(), key=lambda o: (o[0], -o[1].price))
        book[name] = Commodity(name, illegal.get(name, False),
                               tuple(o for _, o in best[:_KEEP_LOCATIONS]))
    if not any(c.offers for c in book.values()):
        raise ValueError("no sell prices in the answer")
    return PriceBook(book, time.time())
