"""Triangular arbitrage scan over one league-hour of exchange markets.

A route starts and ends in a core currency (divine, exalted, chaos) and passes through at
least one other item: div -> item -> chaos -> div. Each leg's rate is that market's VWAP
for the hour, so a route's "profit" is how far three executed averages disagreed — an
estimate of an edge that existed last hour, not a quote you can hit. Routes are therefore
gated on real traded value per leg, ranked by the profit that flow could have carried
(thin markets show enormous percentages on a few careless fills), and stamped with a streak (consecutive hours the same
route has qualified): a gap that persists for hours is structural and worth acting on, a
one-hour gap is usually averaging noise.

`noise_pct` is the round trip div -> ex -> chaos -> div. Those three markets are far too
busy to hold a real edge, so whatever that loop shows is the method's own error this
hour; routes must beat a multiple of it.
"""
from __future__ import annotations
from dataclasses import dataclass
from .feed import Market
from .pricing import CORE, DIV, EX, CHAOS, Rates


@dataclass(frozen=True)
class ArbConfig:
    min_profit_pct: float = 10.0
    min_leg_div: float = 25.0      # divine value traded on every leg this hour
    min_leg_units: int = 10        # units traded on each side of every leg
    noise_mult: float = 2.0
    max_routes: int = 30


def find_routes(markets: list[Market], rates: Rates, ref_price: dict[str, float],
                cfg: ArbConfig = ArbConfig()) -> tuple[list[dict], float]:
    """(routes best-first, noise_pct). `ref_price` is divine per unit for non-core items
    (used only to value item-vs-item legs)."""
    value = {DIV: 1.0, EX: rates.value_div(EX), CHAOS: rates.value_div(CHAOS), **{
        k: v for k, v in ref_price.items() if k not in CORE}}
    book: dict[frozenset, Market] = {}
    adj: dict[str, set[str]] = {}
    for m in markets:
        if not m.traded or min(m.volume[m.a], m.volume[m.b]) < cfg.min_leg_units:
            continue
        book[frozenset((m.a, m.b))] = m
        adj.setdefault(m.a, set()).add(m.b)
        adj.setdefault(m.b, set()).add(m.a)

    def leg(frm: str, to: str) -> dict | None:
        m = book.get(frozenset((frm, to)))
        if m is None:
            return None
        # value the leg by whichever side has a known divine price (prefer a core side)
        side = frm if frm in CORE else to if to in CORE else frm
        v = m.volume[side] * value.get(side, 0.0)
        if v < cfg.min_leg_div:
            return None
        return {"frm": frm, "to": to, "rate": m.rate(frm), "value": v,
                "stock": m.stock(to)}

    noise = 0.0
    loop = [leg(DIV, EX), leg(EX, CHAOS), leg(CHAOS, DIV)]
    if all(loop):
        noise = abs(loop[0]["rate"] * loop[1]["rate"] * loop[2]["rate"] - 1.0) * 100.0
    floor = max(cfg.min_profit_pct, cfg.noise_mult * noise)

    best: dict[str, dict] = {}
    for a in CORE:
        for b in adj.get(a, ()):
            for c in adj.get(b, set()) & adj.get(a, set()):
                if c == a or c == b:
                    continue
                mids = sorted({b, c} - set(CORE))
                if not mids:
                    continue                       # all-core loop is the noise gauge
                legs = [leg(a, b), leg(b, c), leg(c, a)]
                if not all(legs):
                    continue
                profit = (legs[0]["rate"] * legs[1]["rate"] * legs[2]["rate"] - 1.0) * 100.0
                if profit < floor:
                    continue
                key = "|".join(mids)
                if key not in best or profit > best[key]["profit_pct"]:
                    cap = min(l["value"] for l in legs)
                    best[key] = {"key": key, "path": [a, b, c, a], "legs": legs,
                                 "profit_pct": profit, "cap_div": cap,
                                 # divine/hour if you had been every fill on the thinnest
                                 # leg: an upper bound, and the fairest way to rank a
                                 # huge edge on a trickle against a small edge on a river
                                 "pool_div": cap * profit / (100.0 + profit)}
    ranked = sorted(best.values(), key=lambda r: r["pool_div"], reverse=True)
    return ranked[:cfg.max_routes], noise


def with_streaks(routes: list[dict], previous: list[dict]) -> list[dict]:
    """Stamp each route with how many consecutive hours its key has qualified."""
    prev = {r["key"]: r.get("streak", 1) for r in previous}
    return [{**r, "streak": prev.get(r["key"], 0) + 1} for r in routes]
