"""Item names, icons and categories for the ids that appear in the exchange feed.

The feed identifies items by game metadata path ("Metadata/Items/Currency/CurrencyModValues")
and carries no display names. poe2scout publishes the mapping, so it is fetched from there:
about 18 small requests, once a day, spaced out. Prices never come from poe2scout.

If poe2scout is down the catalog keeps whatever it last stored, and unknown ids fall back
to a readable version of the metadata path, so the rest of the system is unaffected.
"""
from __future__ import annotations
import asyncio
import logging
import re
import time
from urllib.parse import quote
import aiohttp
from .pricing import CHAOS, DIV, EX
from .store import MarketStore

log = logging.getLogger("poe2bot.market.catalog")
SCOUT = "https://api.poe2scout.com/poe2"
REFRESH_S = 86400
_BUILTIN = {DIV: "Divine Orb", EX: "Exalted Orb", CHAOS: "Chaos Orb"}


def fallback_name(item: str) -> str:
    """'Metadata/Items/Currency/CurrencyUpgradeToMagic3' -> 'Upgrade To Magic 3'."""
    tail = item.rsplit("/", 1)[-1]
    tail = re.sub(r"^Currency(?=[A-Z])", "", tail)
    return re.sub(r"(?<=[a-z])(?=[A-Z0-9])|(?<=[0-9])(?=[A-Z])", " ", tail)


class Catalog:
    def __init__(self, store: MarketStore, session: aiohttp.ClientSession | None = None,
                 user_agent: str = "poe2bot", delay_s: float = 0.5):
        self._store = store
        self._session = session
        self._ua = user_agent
        self._delay = delay_s
        self._rows: dict[str, dict] = store.load_catalog()

    def __len__(self) -> int:
        return len(self._rows)

    def name(self, item: str) -> str:
        row = self._rows.get(item)
        return row["name"] if row else _BUILTIN.get(item) or fallback_name(item)

    def icon(self, item: str) -> str | None:
        row = self._rows.get(item)
        return row["icon"] if row else None

    def category(self, item: str) -> str:
        row = self._rows.get(item)
        return (row["category"] if row else None) or "Other"

    def stale(self, now: float | None = None) -> bool:
        last = float(self._store.get_meta("catalog_refreshed_at") or 0)
        return not self._rows or (now or time.time()) - last >= REFRESH_S

    async def _get(self, url: str):
        await asyncio.sleep(self._delay)
        headers = {"User-Agent": self._ua, "Accept": "application/json"}
        async with self._session.get(url, headers=headers,
                                     timeout=aiohttp.ClientTimeout(total=30)) as r:
            r.raise_for_status()
            return await r.json()

    async def refresh(self) -> int:
        """Re-read the mapping from poe2scout. Returns how many items it now knows;
        on any failure logs and keeps the stored catalog."""
        if self._session is None:
            return len(self._rows)
        try:
            leagues = await self._get(f"{SCOUT}/Leagues")
            league = next((x["Value"] for x in leagues if x.get("IsCurrent")),
                          leagues[0]["Value"])
            base = f"{SCOUT}/Leagues/{quote(league, safe='')}"
            cats = (await self._get(f"{base}/Items/Categories")).get("CurrencyCategories", [])
            rows: list[dict] = []
            for cat in cats:
                page, pages = 1, 1
                while page <= pages:
                    data = await self._get(
                        f"{base}/Currencies/ByCategory?Category={quote(cat['ApiId'], safe='')}"
                        f"&PerPage=250&Page={page}")
                    pages = int(data.get("Pages") or 1)
                    page += 1
                    for it in data.get("Items", []):
                        if it.get("BaseItemTypeId") and it.get("Text"):
                            rows.append({"item": it["BaseItemTypeId"], "name": it["Text"],
                                         "icon": it.get("IconUrl"),
                                         "category": cat.get("Label") or cat["ApiId"],
                                         "api_id": it.get("ApiId")})
        except Exception as e:      # network, HTTP status, or a changed payload shape
            log.warning("catalog refresh failed, keeping %d stored names: %s",
                        len(self._rows), e)
            return len(self._rows)
        if rows:
            self._store.save_catalog(rows)
            self._store.set_meta("catalog_refreshed_at", str(int(time.time())))
            self._rows = self._store.load_catalog()
        log.info("catalog refreshed: %d items", len(self._rows))
        return len(self._rows)
