"""Cross-pair premium detection over poe2scout exchange snapshots.

Pure module: raw SnapshotPairs JSON in, gated routes out. Executed rate A->B in a
pair is VolumeTraded_B / VolumeTraded_A (validated against league exchange rates);
RelativePrice is never used. Detected routes are gross-margin ESTIMATES from
hour-averaged fills, not risk-free arbitrage — calibration and honest framing live
in the spec (docs/superpowers/specs/2026-07-08-exchange-premium-alerts-design.md).
"""
from __future__ import annotations
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Market:
    # key: frozenset({a, b}) -> {a: units_traded, b: units_traded}
    _vol: dict = field(default_factory=dict)
    # currency -> reference price in exalted (ValueTraded/VolumeTraded, first seen)
    _ref: dict = field(default_factory=dict)
    _adj: dict = field(default_factory=dict)

    def rate(self, frm: str, to: str) -> float | None:
        v = self._vol.get(frozenset((frm, to)))
        return (v[to] / v[frm]) if v else None

    def min_fills(self, frm: str, to: str) -> int | None:
        v = self._vol.get(frozenset((frm, to)))
        return min(v.values()) if v else None

    def min_notional_ex(self, frm: str, to: str) -> float | None:
        v = self._vol.get(frozenset((frm, to)))
        if not v:
            return None
        return min(units * self._ref.get(c, 0.0) for c, units in v.items())

    def ref(self, currency: str) -> float:
        return self._ref.get(currency, 0.0)

    def adjacent(self, currency: str) -> set[str]:
        return self._adj.get(currency, set())


def build_market(raw_pairs: list[dict]) -> Market:
    vol: dict = {}
    ref: dict = {}
    adj: dict = {}
    for p in raw_pairs:
        a, da = p["CurrencyOne"]["ApiId"], p["CurrencyOneData"]
        b, db = p["CurrencyTwo"]["ApiId"], p["CurrencyTwoData"]
        va, vb = int(da["VolumeTraded"]), int(db["VolumeTraded"])
        if va <= 0 or vb <= 0:
            continue
        vol[frozenset((a, b))] = {a: va, b: vb}
        ref.setdefault(a, float(da["ValueTraded"]) / va)
        ref.setdefault(b, float(db["ValueTraded"]) / vb)
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    return Market(_vol=vol, _ref=ref, _adj=adj)


ANCHORS = ("divine", "chaos", "exalted")


@dataclass(frozen=True)
class EngineConfig:
    min_profit_pct: float = 25.0
    min_fills: int = 1000
    min_notional_ex: float = 1000.0
    min_value_ex: float = 0.5


@dataclass(frozen=True)
class Leg:
    frm: str
    to: str
    rate: float
    fills: int


@dataclass(frozen=True)
class Route:
    legs: tuple[Leg, ...]
    profit_pct: float

    @property
    def key(self) -> frozenset[str]:
        """Non-anchor currencies — dedupe/re-alert identity."""
        return frozenset(c for l in self.legs for c in (l.frm, l.to)) - set(ANCHORS)


def anchor_deviation_pct(market: Market) -> float:
    """|div->ex->chaos->div − 1| in % — the model's own measurement error this hour.

    The three most liquid currencies cannot present a real premium; any deviation
    here is direction-mix noise baked into averaged fill ratios."""
    prod = 1.0
    for frm, to in (("divine", "exalted"), ("exalted", "chaos"), ("chaos", "divine")):
        r = market.rate(frm, to)
        if r is None:
            return 0.0
        prod *= r
    return abs(prod - 1.0) * 100.0


def _leg(market: Market, frm: str, to: str, cfg: EngineConfig) -> Leg | None:
    rate = market.rate(frm, to)
    fills = market.min_fills(frm, to)
    notional = market.min_notional_ex(frm, to)
    if rate is None or fills < cfg.min_fills or notional < cfg.min_notional_ex:
        return None
    return Leg(frm=frm, to=to, rate=rate, fills=fills)


def find_routes(market: Market, cfg: EngineConfig) -> tuple[list[Route], float]:
    anchor_dev = anchor_deviation_pct(market)
    floor = max(cfg.min_profit_pct, 2.0 * anchor_dev)
    best: dict[frozenset, Route] = {}
    # No triangle-level dedupe here: the two orientations of a triangle have
    # near-reciprocal products (only one can profit), so both must be evaluated;
    # best-per-key below absorbs duplicates. (A `seen` set keyed on the undirected
    # triangle made route survival depend on set-iteration order — real bug.)
    for a in ANCHORS:
        for b in market.adjacent(a):
            for c in market.adjacent(b) & market.adjacent(a):
                if b == a or c == a or c == b:
                    continue
                non_anchor = {b, c} - set(ANCHORS)
                if not non_anchor:
                    continue                     # all-anchor: baseline only, never alerts
                if any(market.ref(x) < cfg.min_value_ex for x in non_anchor):
                    continue
                legs = (_leg(market, a, b, cfg), _leg(market, b, c, cfg),
                        _leg(market, c, a, cfg))
                if any(l is None for l in legs):
                    continue
                profit = (legs[0].rate * legs[1].rate * legs[2].rate - 1.0) * 100.0
                if profit < floor:
                    continue
                route = Route(legs=legs, profit_pct=profit)
                cur = best.get(route.key)
                if cur is None or route.profit_pct > cur.profit_pct:
                    best[route.key] = route
    return sorted(best.values(), key=lambda r: r.profit_pct, reverse=True), anchor_dev
