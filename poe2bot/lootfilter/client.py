from __future__ import annotations
from dataclasses import dataclass
import aiohttp

# Undocumented endpoint backing pathofexile2.com's public filter pages (verified
# 2026-07-04). Serves any PUBLIC filter anonymously; may change without notice.
BASE = "https://pathofexile2.com/internal-api/item-filters"
DEFAULT_FILTER_ID = "YP1pMltR"   # fubgun's Uber-Strict Filter (NeverSink-based)


class FilterFetchError(Exception):
    """User-presentable fetch failure."""


@dataclass
class PublicFilter:
    id: str
    name: str
    owner: str
    version: str
    last_updated: str
    text: str


class PoeFilterClient:
    def __init__(self, session: aiohttp.ClientSession, ua: str):
        self._session = session
        self._ua = ua

    async def get_filter(self, filter_id: str) -> PublicFilter:
        url = f"{BASE}/{filter_id}"
        try:
            async with self._session.get(
                    url, headers={"User-Agent": self._ua, "Accept": "application/json"}) as r:
                r.raise_for_status()
                data = await r.json()
        except aiohttp.ClientResponseError as e:
            raise FilterFetchError(
                f"GGG endpoint returned {e.status} — wrong id, or filter no longer public?") from e
        except aiohttp.ClientError as e:
            raise FilterFetchError(f"couldn't reach pathofexile2.com ({e})") from e
        if not isinstance(data, dict) or not data.get("filter"):
            raise FilterFetchError("response had no filter text — endpoint may have changed")
        return PublicFilter(
            id=data.get("id", filter_id),
            name=data.get("filter_name", filter_id),
            owner=data.get("owner", "?"),
            version=data.get("version", "?"),
            last_updated=data.get("lastUpdated", "?"),
            text=data["filter"],
        )
