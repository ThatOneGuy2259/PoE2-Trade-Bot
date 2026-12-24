"""Builders shared by the market-core tests."""
from poe2bot.market.feed import HOUR, Market
from poe2bot.market.pricing import CHAOS, DIV, EX, Bar

LEAGUE = "Test League"
ITEM = "Metadata/Items/Currency/CurrencyTestItem"
T0 = 1_800_000_000 // HOUR * HOUR


def mk(a, b, va, vb, sa=100, sb=100, league=LEAGUE) -> Market:
    """A market where `va` units of a traded for `vb` units of b."""
    return Market(league=league, a=a, b=b, volume={a: va, b: vb},
                  stock_lo={a: sa, b: sb}, stock_hi={a: sa, b: sb})


def core_markets(ex_per_div=300, chaos_per_div=25) -> list[Market]:
    return [mk(DIV, EX, 1000, 1000 * ex_per_div),
            mk(DIV, CHAOS, 1000, 1000 * chaos_per_div),
            mk(EX, CHAOS, 1000 * ex_per_div, 1000 * chaos_per_div)]


def bar(hour_index: int, price: float, vol: float = 500.0, ask: float = 100.0,
        quote: int = 0, item: str = ITEM) -> Bar:
    px, pv = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
    px[quote], pv[quote] = price, vol
    return Bar(item=item, hour=T0 + hour_index * HOUR, px=tuple(px), pv=tuple(pv),
               units=int(vol / price), ask=ask, bid=50.0)


def raw_market(league, a, b, va, vb, stock=100) -> dict:
    """One entry of the feed's `markets` array, as GGG serves it."""
    return {"league": league, "market_id": f"{a}|{b}", "market_pair": [a, b],
            "volume_traded": {a: va, b: vb},
            "lowest_stock": {a: stock, b: stock}, "highest_stock": {a: stock, b: stock},
            "lowest_ratio": {a: 1, b: 1}, "highest_ratio": {a: 1, b: 1}}


# ---- snapshot-level builders for the Discord and loot-filter tests ----
BIG = "Big League"


def item_row(item, name, *, price=2.0, liq="high", cday=0.0, c2h=0.0, cweek=0.0, age=0,
             vol_med=500.0, cat="Currency", icon=None) -> dict:
    return {"id": item, "name": name, "icon": icon, "cat": cat, "price": price,
            "quote": "div", "age": age, "c2h": c2h, "cday": cday, "cweek": cweek,
            "vol": vol_med, "vol_med": vol_med, "volx": 1.0, "ask": 100.0, "askx": 1.0,
            "bid": 50.0, "liq": liq, "spark": []}


def signal(name, pct, *, hour=T0, sev=3, family="price", price=2.0, vol_x=1.0, again=False,
           icon=None) -> dict:
    return {"item": f"Metadata/Items/Currency/{name.replace(' ', '')}", "name": name,
            "icon": icon, "hour": hour, "price": price, "ref": price / (1 + pct),
            "quote": "div", "vol": 500.0, "vol_x": vol_x, "ask_x": 1.0,
            "liq": {3: "high", 2: "med", 1: "low"}[sev], "family": family,
            "kind": "rise" if pct > 0 else "drop", "dir": "up" if pct > 0 else "down",
            "window": "2h", "pct": pct, "score": 2.0, "again": again, "sev": sev}


def route(mid_name="Orb of Annulment", profit=16.0, streak=3) -> dict:
    mid = f"Metadata/Items/Currency/{mid_name.replace(' ', '')}"
    path = [DIV, EX, mid, DIV]
    rates = [300.0, 0.009, (1 + profit / 100) / (300.0 * 0.009)]
    return {"key": mid, "path": path, "names": ["Divine Orb", "Exalted Orb", mid_name,
                                                 "Divine Orb"],
            "icons": [None] * 4, "profit_pct": profit, "cap_div": 900.0,
            "pool_div": 900.0 * profit / (100 + profit), "streak": streak, "noise_pct": 0.1,
            "legs": [{"frm": a, "to": b, "rate": r, "value": 1000.0, "stock": 100.0}
                     for a, b, r in zip(path, path[1:], rates)]}


def make_snapshot(*, hour=T0, league=BIG, items=(), signals=(), routes=()) -> dict:
    return {"league": league, "hour": hour, "generated_at": hour + HOUR + 5,
            "rates": {"ex_per_div": 300.0, "chaos_per_div": 25.0,
                      "ex_per_div_day_ago": 290.0, "chaos_per_div_day_ago": 26.0},
            "items": sorted(items, key=lambda r: r["vol_med"], reverse=True),
            "signals": list(signals), "arb": {"noise_pct": 0.1, "routes": list(routes)}}


class FakeService:
    """The read side of MarketService, backed by one hand-built snapshot."""
    def __init__(self, snap: dict | None):
        self.snap = snap
        hour = snap["hour"] if snap else 0
        self.status = {"state": "live", "detail": "", "last_hour": hour,
                       "next_at": hour + 2 * HOUR + 2, "progress": None}

    def leagues(self):
        return [{"name": self.snap["league"], "items": len(self.snap["items"])}] \
            if self.snap else []

    def snapshot(self, league=None):
        if self.snap and league in (None, self.snap["league"]):
            return self.snap
        return None

    def item_row(self, league, item):
        return next((r for r in self.snap["items"] if r["id"] == item), None)

    def item_detail(self, league, item):
        return {"signals": [s for s in self.snap["signals"] if s["item"] == item]}
