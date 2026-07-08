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
