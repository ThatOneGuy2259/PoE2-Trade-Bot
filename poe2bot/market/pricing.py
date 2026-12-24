"""Turn one league-hour of exchange markets into one price bar per item.

Everything is priced in Divine Orbs. Exalted is the game's nominal base currency but it
drifts hard against Divine over a league, so a table measured in Exalted shows every item
"moving" whenever Exalted itself moves. Divine is the steadier yardstick; Exalted and
Chaos get their own bars so their drift is visible as what it is.

Price is the hour's VWAP (units of quote currency traded / units of item traded), kept
separately for each core currency the item trades against. The three markets for one item
routinely disagree by 10-40% (that gap is what the arbitrage scanner reports), so a price
series must stay on ONE quote currency or it jumps every time the busiest market changes.
signals.primary_quote() picks that currency; this module just records all three.

The feed's lowest/highest ratio fields are ignored: they are integer ratios of single
fills and routinely contain absurd outliers.
"""
from __future__ import annotations
from dataclasses import dataclass
from .feed import Market

DIV = "Metadata/Items/Currency/CurrencyModValues"
EX = "Metadata/Items/Currency/CurrencyAddModToRare"
CHAOS = "Metadata/Items/Currency/CurrencyRerollRare"
CORE = (DIV, EX, CHAOS)
CORE_SHORT = {DIV: "div", EX: "ex", CHAOS: "chaos"}


@dataclass(frozen=True)
class Rates:
    ex_per_div: float
    chaos_per_div: float

    def value_div(self, core: str) -> float:
        """Divine value of one unit of a core currency."""
        if core == DIV:
            return 1.0
        return 1.0 / (self.ex_per_div if core == EX else self.chaos_per_div)


@dataclass(frozen=True)
class Bar:
    """One item, one hour. `px`/`pv` are indexed like CORE (divine, exalted, chaos)."""
    item: str
    hour: int
    px: tuple[float, float, float]   # divine price via each core market (0.0 = no trades)
    pv: tuple[float, float, float]   # divine value traded on each core market
    units: int                       # units of the item traded this hour, all core markets
    ask: float                       # units of the item sitting on offer (sell-side depth)
    bid: float                       # divine value of core currency bidding for it

    @property
    def vol(self) -> float:
        return self.pv[0] + self.pv[1] + self.pv[2]


def _find(markets: list[Market], x: str, y: str) -> Market | None:
    for m in markets:
        if {m.a, m.b} == {x, y} and m.traded:
            return m
    return None


def core_rates(markets: list[Market], prev: Rates | None = None) -> Rates | None:
    """Exalted and Chaos per Divine from their direct markets this hour. A missing leg is
    bridged through the other core pair, then falls back to the previous hour's rate."""
    de, dc, ec = (_find(markets, DIV, EX), _find(markets, DIV, CHAOS),
                  _find(markets, EX, CHAOS))
    ex = de.rate(DIV) if de else None
    ch = dc.rate(DIV) if dc else None
    if ex is None and ch is not None and ec is not None:
        ex = ch * ec.rate(CHAOS)
    if ch is None and ex is not None and ec is not None:
        ch = ex * ec.rate(EX)
    if ex is None and prev is not None:
        ex = prev.ex_per_div
    if ch is None and prev is not None:
        ch = prev.chaos_per_div
    if not ex or not ch:
        return None
    return Rates(ex_per_div=ex, chaos_per_div=ch)


def build_bars(markets: list[Market], hour: int,
               prev_rates: Rates | None = None) -> tuple[Rates | None, dict[str, Bar]]:
    """(rates, {item: Bar}) for one league-hour. Items with no traded market against a
    core currency this hour get no bar. Divine itself has no bar (it is the unit)."""
    rates = core_rates(markets, prev_rates)
    if rates is None:
        return None, {}
    acc: dict[str, dict] = {}
    for m in markets:
        for item in (m.a, m.b):
            core = m.other(item)
            if item == DIV or core not in CORE:
                continue
            # A core-vs-core market (ex|chaos) is recorded once, as chaos priced in ex.
            if item in CORE and CORE.index(core) > CORE.index(item):
                continue
            cv = rates.value_div(core)
            a = acc.setdefault(item, {"px": [0.0, 0.0, 0.0], "pv": [0.0, 0.0, 0.0],
                                      "units": 0, "ask": 0.0, "bid": 0.0})
            a["ask"] += m.stock(item)
            a["bid"] += m.stock(core) * cv
            if not m.traded:
                continue
            i = CORE.index(core)
            a["px"][i] = m.rate(item) * cv
            a["pv"][i] = m.volume[core] * cv
            a["units"] += m.volume[item]
    bars = {item: Bar(item=item, hour=hour, px=tuple(a["px"]), pv=tuple(a["pv"]),
                      units=a["units"], ask=a["ask"], bid=a["bid"])
            for item, a in acc.items() if a["units"] > 0}
    return rates, bars
