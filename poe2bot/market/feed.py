"""Client for GGG's public Currency Exchange history feed.

    GET https://web.poecdn.com/api/currency-exchange/poe2/<hour>

Documented at pathofexile.com/developer/docs/reference ("Currency Exchange — Public API"):
no OAuth, served from the CDN, one immutable JSON file per completed hour covering every
league. `<hour>` is a unix timestamp truncated to the hour; the file for hour H (trades in
[H, H+3600)) appears within about a second of H+3600 and carries next_change_id == H+3600.
Asking for an hour that is not finished yet answers 404 with next_change_id == <hour>.

There is no way to see the current hour, so one request per hour is all this source can
ever need — that is the whole rate-limit story.
"""
from __future__ import annotations
from dataclasses import dataclass
import aiohttp

BASE_URL = "https://web.poecdn.com/api/currency-exchange/poe2"
HOUR = 3600
FIRST_HOUR = 1733515200          # start of the feed's history (2024-12-06 20:00 UTC)


@dataclass(frozen=True)
class Market:
    """One currency pair's activity in one league for one hour.

    `volume`, `stock_lo` and `stock_hi` are keyed by item id. volume[x] is how many units
    of x changed hands; stock is how many units of x sat on offer in this market (lowest
    and highest seen during the hour)."""
    league: str
    a: str
    b: str
    volume: dict[str, int]
    stock_lo: dict[str, int]
    stock_hi: dict[str, int]

    @property
    def traded(self) -> bool:
        return self.volume.get(self.a, 0) > 0 and self.volume.get(self.b, 0) > 0

    def other(self, item: str) -> str:
        return self.b if item == self.a else self.a

    def rate(self, frm: str) -> float:
        """Units of the other side received per unit of `frm`, at the hour's VWAP."""
        return self.volume[self.other(frm)] / self.volume[frm]

    def stock(self, item: str) -> float:
        return (self.stock_lo.get(item, 0) + self.stock_hi.get(item, 0)) / 2.0


def hour_floor(ts: float) -> int:
    return int(ts) // HOUR * HOUR


def parse_digest(payload: dict) -> dict[str, list[Market]]:
    """Group the raw `markets` array by league. Malformed rows are skipped, not fatal."""
    out: dict[str, list[Market]] = {}
    for m in payload.get("markets") or []:
        try:
            a, b = m["market_pair"]
            mk = Market(league=m["league"], a=a, b=b,
                        volume={k: int(v) for k, v in m["volume_traded"].items()},
                        stock_lo={k: int(v) for k, v in m["lowest_stock"].items()},
                        stock_hi={k: int(v) for k, v in m["highest_stock"].items()})
        except (KeyError, TypeError, ValueError):
            continue
        out.setdefault(mk.league, []).append(mk)
    return out


class FeedError(Exception):
    pass


class ExchangeFeed:
    def __init__(self, session: aiohttp.ClientSession, user_agent: str,
                 base_url: str = BASE_URL):
        self._session = session
        self._ua = user_agent
        self._base = base_url.rstrip("/")

    async def fetch_hour(self, hour: int) -> dict[str, list[Market]] | None:
        """Markets by league for the completed hour `hour`, or None if GGG has not
        published it yet. Raises FeedError on anything else."""
        url = f"{self._base}/{int(hour)}"
        headers = {"User-Agent": self._ua, "Accept": "application/json"}
        try:
            async with self._session.get(
                    url, headers=headers,
                    timeout=aiohttp.ClientTimeout(total=60)) as r:
                if r.status == 404:
                    return None
                if r.status != 200:
                    raise FeedError(f"exchange feed HTTP {r.status}")
                payload = await r.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as e:
            raise FeedError(f"exchange feed fetch failed: {e}") from e
        if int(payload.get("next_change_id") or 0) <= int(hour):
            return None
        return parse_digest(payload)
