"""Fetch poe2scout prices across the category registry and express them in chaos.

I/O layer for the price-unhide feature: everything text-pure lives in unhide.py.
"""
from __future__ import annotations
import logging
from dataclasses import dataclass
from ..categories import CATEGORIES

log = logging.getLogger("poe2bot.lootfilter.pricing")


class PriceFetchError(Exception):
    """User-presentable price-fetch failure."""


@dataclass(frozen=True)
class PricedItem:
    basetype: str
    chaos: float
    family: str            # "currency" | "uniques"
    via: str | None = None  # unique name when family == "uniques"


async def fetch_priced_items(scout, store) -> tuple[str, list[PricedItem], int]:
    """(league_name, deduped priced items, failed_category_count).

    Currency items key on Text (== in-game BaseType); uniques key on Type (base),
    priced as the max across uniques sharing the base, with the winning unique's
    Name kept as `via`. Names containing '"' or non-printable/newline chars would break
    filter syntax — skipped.
    """
    league = await store.get_active_league() or await scout.get_current_league()
    if not league:
        raise PriceFetchError("couldn't resolve a league to price against")
    meta = await scout.get_league_meta(league)
    if not meta or not meta.get("DivinePrice") or not meta.get("ChaosDivinePrice"):
        raise PriceFetchError(f"no exchange rates for league {league!r}")
    chaos_per_exalt = float(meta["ChaosDivinePrice"]) / float(meta["DivinePrice"])

    best: dict[str, PricedItem] = {}
    failed = 0
    for api_id, _label, family in CATEGORIES:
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
            if '"' in base or not base.isprintable():
                log.warning("skipping item with quote or non-printable char in name: %r", base)
                continue
            item = PricedItem(basetype=base, chaos=float(price) * chaos_per_exalt,
                              family=family, via=via)
            cur = best.get(base)
            if cur is None or item.chaos > cur.chaos:
                best[base] = item
    if failed == len(CATEGORIES):
        raise PriceFetchError("poe2scout returned no price data (all categories failed)")
    return league, list(best.values()), failed


async def priced_items_from_store(store) -> tuple[str, list[PricedItem], int]:
    """Instant pricing from the bot's own latest observations (<= one poll stale)."""
    league = await store.get_active_league()
    if not league:
        raise PriceFetchError("no league resolved — set one with /setleague")
    rates = await store.get_league_rates(league)
    if not rates:
        raise PriceFetchError(f"no exchange rates stored for {league!r} — run /pollnow first")
    divine_exalt, chaos_divine = rates
    chaos_per_exalt = chaos_divine / divine_exalt
    rows = await store.latest_prices(league)
    if not rows:
        raise PriceFetchError(f"no price data stored for {league!r} — run /pollnow first")
    best: dict[str, PricedItem] = {}
    have_currency = have_uniques = False
    for r in rows:
        price = r["price_exalt"]
        if r["is_currency_pair"]:
            base, via, family = r["name"], None, "currency"
            have_currency = True
        else:
            base, via, family = r["base_type"], r["name"], "uniques"
            if base:
                have_uniques = True
        if not base or price is None or price <= 0:
            continue
        if '"' in base or not base.isprintable():
            log.warning("skipping item with unsafe name: %r", base)
            continue
        item = PricedItem(basetype=base, chaos=float(price) * chaos_per_exalt,
                          family=family, via=via)
        cur = best.get(base)
        if cur is None or item.chaos > cur.chaos:
            best[base] = item
    if not best:
        raise PriceFetchError(f"no usable price rows for {league!r}")
    missing = int(not have_currency) + int(not have_uniques)
    return league, list(best.values()), missing
