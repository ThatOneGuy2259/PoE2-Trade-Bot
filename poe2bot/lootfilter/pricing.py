"""Prices for the un-hide filter commands, expressed in chaos.

Two sources, because the game has two kinds of valuable drop:
  * exchange-traded items (currency, fragments, runes, ...) come from the market core:
    instant, and the same hourly data the alerts use;
  * unique items are not traded on the exchange, so their prices come from poe2scout,
    swept on demand and cached for an hour.
`fresh=True` re-reads everything from poe2scout instead.

Everything text-pure lives in unhide.py.
"""
from __future__ import annotations
import asyncio
import logging
import time
from dataclasses import dataclass
from statistics import median
from ..categories import CATEGORIES

log = logging.getLogger("poe2bot.lootfilter.pricing")
MIN_THIN_HOURS = 3             # a thin market needs this many traded hours to be believed


class PriceFetchError(Exception):
    """User-presentable price-fetch failure."""


@dataclass(frozen=True)
class PricedItem:
    basetype: str
    chaos: float
    family: str            # "currency" | "uniques"
    via: str | None = None  # unique name when family == "uniques"


def _safe(base: str) -> bool:
    """Names containing '"' or non-printable/newline chars would break filter syntax."""
    return '"' not in base and base.isprintable()


async def fetch_priced_items(scout, league: str | None,
                             families: tuple[str, ...] = ("currency", "uniques"),
                             ) -> tuple[str, list[PricedItem], int]:
    """Live poe2scout sweep: (league_name, deduped priced items, failed_category_count).

    Currency items key on Text (== in-game BaseType); uniques key on Type (base),
    priced as the max across uniques sharing the base, with the winning unique's
    Name kept as `via`. Names containing '"' or non-printable/newline chars would break
    filter syntax — skipped.
    """
    league = league or await scout.get_current_league()
    if not league:
        raise PriceFetchError("couldn't resolve a league to price against")
    meta = await scout.get_league_meta(league)
    if not meta or not meta.get("DivinePrice") or not meta.get("ChaosDivinePrice"):
        raise PriceFetchError(f"no exchange rates for league {league!r}")
    chaos_per_exalt = float(meta["ChaosDivinePrice"]) / float(meta["DivinePrice"])

    best: dict[str, PricedItem] = {}
    failed = 0
    wanted = [c for c in CATEGORIES if c[2] in families]
    for api_id, _label, family in wanted:
        try:
            if family == "currency":
                raw = await scout.get_currency_overview(league, api_id)
            else:
                raw = await scout.get_uniques_overview(league, api_id)
        except Exception as e:
            log.warning("price fetch failed for category %s: %s", api_id, e)
            failed += 1
            continue
        for it in raw.get("Items", []):
            price = it.get("CurrentPrice")
            base = it.get("Text") if family == "currency" else it.get("Type")
            via = None if family == "currency" else it.get("Name")
            if price is None or price <= 0 or not base:
                continue
            if not _safe(base):
                log.warning("skipping item with quote or non-printable char in name: %r", base)
                continue
            item = PricedItem(basetype=base, chaos=float(price) * chaos_per_exalt,
                              family=family, via=via)
            cur = best.get(base)
            if cur is None or item.chaos > cur.chaos:
                best[base] = item
    if failed == len(wanted):
        raise PriceFetchError("poe2scout returned no price data (all categories failed)")
    return league, list(best.values()), failed


def _trusted_price(row: dict) -> float | None:
    """A divine price fit to act on. Busy markets: the current price. Thin markets: one
    careless trade can print anything (a Lesser Essence "sold" for 376 divine), so take
    the median of the hours it traded in the last two days, and skip it if those are few."""
    if row["liq"] != "low":
        return row["price"] or None
    traded = [p for p in row["spark"] if p]
    return median(traded) if len(traded) >= MIN_THIN_HOURS else None


def market_priced_items(snap: dict) -> list[PricedItem]:
    """Exchange-traded items from a MarketService snapshot. Only items the catalog knows
    by name are used: the name has to be the in-game BaseType for a filter rule to match."""
    chaos_per_div = snap["rates"]["chaos_per_div"]
    out = [PricedItem("Divine Orb", chaos_per_div, "currency")]
    for row in snap["items"]:
        base, price = row["name"], _trusted_price(row)
        if row["cat"] == "Other" or price is None or not base:
            continue
        if not _safe(base):
            log.warning("skipping item with unsafe name: %r", base)
            continue
        out.append(PricedItem(base, price * chaos_per_div, "currency"))
    return out


class FilterPrices:
    def __init__(self, scout, *, uniques_ttl_s: float = 3600.0, clock=time.time):
        self._scout, self._ttl, self._clock = scout, uniques_ttl_s, clock
        self._uniques: dict[str, tuple[float, list[PricedItem], int]] = {}
        self._lock = asyncio.Lock()

    async def _cached_uniques(self, league: str) -> tuple[list[PricedItem], int]:
        async with self._lock:                 # two commands at once share one sweep
            hit = self._uniques.get(league)
            if hit and self._clock() - hit[0] < self._ttl:
                return hit[1], hit[2]
            n_unique = sum(1 for c in CATEGORIES if c[2] == "uniques")
            try:
                _, items, failed = await fetch_priced_items(self._scout, league, ("uniques",))
            except PriceFetchError as e:
                log.warning("uniques prices unavailable: %s", e)
                return (hit[1], hit[2]) if hit else ([], n_unique)   # stale beats nothing
            self._uniques[league] = (self._clock(), items, failed)
            return items, failed

    async def get(self, snap: dict | None, *, fresh: bool = False,
                  ) -> tuple[str, list[PricedItem], int]:
        """(league, priced items, number of categories whose prices are missing)."""
        if snap is None:
            raise PriceFetchError("the market feed has no data yet, try again in a few minutes")
        league = snap["league"]
        if fresh:
            return await fetch_priced_items(self._scout, league)
        uniques, failed = await self._cached_uniques(league)
        best: dict[str, PricedItem] = {}
        for item in [*market_priced_items(snap), *uniques]:
            cur = best.get(item.basetype)
            if cur is None or item.chaos > cur.chaos:
                best[item.basetype] = item
        return league, list(best.values()), failed
