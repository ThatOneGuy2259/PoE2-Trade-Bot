"""Per-item analysis of hourly bars: the numbers the portal shows and the alerts that fire.

Pure functions over a list of Bars. Two alert families:

  price   "rise"/"drop"    volume-weighted price of the last 2 hours (or, for liquid items,
                           the last hour alone) against the item's own 24-hour VWAP
  supply  "squeeze"/"glut" units on offer vs their own 24h median while price has not
                           moved yet — the early-warning family

Why it is built this way (measured by replay.py over real feed history, Dec 2026):

  * One hour of exchange VWAP is noisy: a quiet item wanders 10-30% hour to hour. A plain
    percentage threshold either spams or misses, so each item's move is also compared with
    that item's own 72h history of the same statistic (`z` robust sigmas).
  * Volume-weighting matters. Comparing hourly prices by median let thin hours fake moves;
    a 2h VWAP against the 24h VWAP kept ~80% of its move over the following 6 hours on
    liquid items, the best of the variants tried.
  * Market depth is what separates real moves from noise, far more than move size does.
    Moves on the deepest ~15% of items kept ~88% of their size over the next 6 hours and
    4% reverted; on thin items most reverted. Severity is therefore the item's depth rank
    within its league (rank_liquidity), not how dramatic the percentage looks.
  * Supply is a weak lead at best: its edge showed up under one measurement and vanished
    under another. It is reported as context, never as a reason to ping anyone.
"""
from __future__ import annotations
import math
from dataclasses import dataclass, field
from statistics import median
from .feed import HOUR
from .pricing import Bar


@dataclass(frozen=True)
class SignalConfig:
    z: float = 3.5                # robust sigmas a move must clear
    floor: float = 0.12           # and the minimum fractional move
    sigma_floor: float = 0.03     # stops a dead-flat series from becoming hypersensitive
    lookback_h: int = 72          # history used to scale each item's normal noise
    min_history: int = 24         # scored hours needed before an item may fire
    liq_high_top: float = 0.15    # deepest share of a league's items -> "high"
    liq_med_top: float = 0.45     # next share -> "med"; the rest are "low"
    liq_min_vol: float = 2.0      # below this median hourly divine value: always "low"
    liq_high_min_vol: float = 100.0   # "high" also needs this much, so a small league's
                                      # best markets are not mistaken for deep ones
    min_coverage: int = 18        # hours with trades in the last 24 to count as liquid
    squeeze: float = 0.3          # offered units <= this x their 24h median
    glut: float = 3.0             # offered units >= this x their 24h median
    rearm: float = 1.0            # refire same direction only after this x threshold more
    rearm_h: int = 24
    supply_rearm_h: int = 12


WINDOW_H = 200                    # hours of history analyze() looks at (covers "7d ago")


@dataclass
class ItemView:
    item: str
    hour: int                     # hour of the newest priced bar
    age_h: int                    # hours between that bar and "now"
    quote: int                    # index into pricing.CORE of the series' quote currency
    price: float                  # newest hour's VWAP, divine
    ref: float | None             # VWAP of the 24h before the last 2 hours
    chg_2h: float | None          # fraction: last-2h VWAP vs `ref` (the alert statistic)
    chg_1h: float | None          # fraction: newest hour vs `ref`
    chg_day: float | None         # fraction: last 24h VWAP vs the 24h before it
    chg_week: float | None        # fraction: last 24h VWAP vs the same 24h a week earlier
    sig_2h: float                 # robust sigma of each statistic's own history (log units)
    sig_1h: float
    n_hist: int
    vol: float                    # divine value traded in the newest hour (quote market)
    vol_med: float                # median hourly value over the prior 24h
    coverage: int                 # hours with trades in the last 24
    vol_x: float | None           # vol / vol_med, corrected for market-wide activity
    ask: float
    ask_x: float | None           # offered units / their 24h median
    bid: float
    liq: str = "low"              # "high" | "med" | "low", set by rank_liquidity()
    spark: list[float | None] = field(default_factory=list)   # last 48 hourly prices


def primary_quote(bars: list[Bar], hour: int) -> int:
    """The core currency this item traded most value against over the trailing 24h."""
    tot = [0.0, 0.0, 0.0]
    for b in bars:
        if hour - 24 * HOUR < b.hour <= hour:
            for i in range(3):
                tot[i] += b.pv[i]
    if not any(tot):
        for b in bars:
            for i in range(3):
                tot[i] += b.pv[i]
    return max(range(3), key=lambda i: tot[i])


def _robust_sigma(xs: list[float], floor: float) -> float:
    if len(xs) < 8:
        return max(floor, 0.15)        # barely-known item: assume it is noisy
    m = median(xs)
    return max(floor, 1.4826 * median(abs(x - m) for x in xs))


def _pct(d: float | None) -> float | None:
    return None if d is None else math.exp(d) - 1.0


def analyze(bars: list[Bar], hour: int, cfg: SignalConfig = SignalConfig(),
            activity: float = 1.0) -> ItemView | None:
    """Summarise one item as of `hour`. `bars` is oldest-first and may extend past `hour`
    (later bars are ignored). None when the item has no priced bar in the last 24h.

    `activity` is this hour's market-wide traded value relative to normal; dividing by it
    keeps a server-restart hour from reading as every item's volume collapsing."""
    n = WINDOW_H
    start = hour - (n - 1) * HOUR
    bars = [b for b in bars if start <= b.hour <= hour]
    if not bars:
        return None
    q = primary_quote(bars, hour)
    val = [0.0] * n               # divine value traded per hour on the quote market
    qty = [0.0] * n               # item units traded per hour on the quote market
    ask: list[float | None] = [None] * n
    for b in bars:
        i = (b.hour - start) // HOUR
        ask[i] = b.ask
        if b.px[q] > 0:
            val[i], qty[i] = b.pv[q], b.pv[q] / b.px[q]
    last = n - 1
    while last >= n - 24 and qty[last] <= 0:
        last -= 1
    if last < n - 24:
        return None
    cum_v, cum_q = [0.0], [0.0]
    for i in range(n):
        cum_v.append(cum_v[-1] + val[i])
        cum_q.append(cum_q[-1] + qty[i])

    def vwap(i0: int, i1: int) -> float | None:           # inclusive hour indexes
        i0 = max(i0, 0)
        if i1 < i0:
            return None
        units = cum_q[i1 + 1] - cum_q[i0]
        return (cum_v[i1 + 1] - cum_v[i0]) / units if units > 0 else None

    def stats(i: int) -> tuple[float | None, float | None, float | None]:
        """(ref, 2h log move, 1h log move) at hour index i; needs a trade in that hour."""
        if i < 26 or qty[i] <= 0:
            return None, None, None
        ref = vwap(i - 25, i - 2)
        if not ref:
            return None, None, None
        return ref, math.log(vwap(i - 1, i) / ref), math.log(val[i] / qty[i] / ref)

    ref, d2, d1 = stats(last)
    hist2, hist1 = [], []
    for i in range(max(26, last - cfg.lookback_h), last):
        _, a, b = stats(i)
        if a is not None:
            hist2.append(a)
            hist1.append(b)

    def ratio(a: float | None, b: float | None) -> float | None:
        return math.log(a / b) if a and b else None

    day = vwap(last - 23, last)
    d_day = ratio(day, vwap(last - 47, last - 24))
    d_week = ratio(day, vwap(last - 191, last - 168))

    day_idx = range(max(0, last - 24), last)
    coverage = sum(1 for i in day_idx if qty[i] > 0) + 1
    vol_med = median(val[i] for i in day_idx) if len(day_idx) else 0.0
    asks = [ask[i] for i in day_idx if ask[i] is not None]
    ask_med = median(asks) if len(asks) >= 6 else 0.0
    cur = next(b for b in reversed(bars) if b.hour == start + last * HOUR)
    return ItemView(
        item=cur.item, hour=cur.hour, age_h=n - 1 - last, quote=q,
        price=val[last] / qty[last], ref=ref, chg_2h=_pct(d2), chg_1h=_pct(d1),
        chg_day=_pct(d_day), chg_week=_pct(d_week),
        sig_2h=_robust_sigma(hist2, cfg.sigma_floor),
        sig_1h=_robust_sigma(hist1, cfg.sigma_floor), n_hist=len(hist2),
        vol=val[last], vol_med=vol_med, coverage=coverage,
        vol_x=(val[last] / vol_med / max(activity, 0.05)) if vol_med > 0 else None,
        ask=cur.ask, ask_x=(cur.ask / ask_med) if ask_med > 0 else None, bid=cur.bid,
        spark=[(val[i] / qty[i]) if qty[i] > 0 else None for i in range(n - 48, n)])


def rank_liquidity(views: list[ItemView], cfg: SignalConfig = SignalConfig()) -> None:
    """Set each view's `liq` from its depth rank among the league's steadily-traded items.
    Relative on purpose: absolute volumes differ 10x between leagues and across a league's
    life, but "one of the deepest markets here" means the same thing everywhere."""
    steady = sorted((v for v in views
                     if v.coverage >= cfg.min_coverage and v.vol_med >= cfg.liq_min_vol),
                    key=lambda v: v.vol_med, reverse=True)
    for v in views:
        v.liq = "low"
    for rank, v in enumerate(steady):
        share = rank / max(len(views), 1)
        if share < cfg.liq_high_top and v.vol_med >= cfg.liq_high_min_vol:
            v.liq = "high"
        elif share < cfg.liq_med_top:
            v.liq = "med"


SEVERITY = {"high": 3, "med": 2, "low": 1}


def detect(v: ItemView, last: dict[str, dict], cfg: SignalConfig = SignalConfig()) -> list[dict]:
    """Signals for one item this hour. `last` maps family -> the item's previous signal of
    that family (or is empty); it drives re-arming so a move alerts once, then again only
    if it keeps going."""
    if v.age_h != 0:
        return []                  # no trade this hour: nothing new to say
    out: list[dict] = []
    base = {"item": v.item, "hour": v.hour, "price": v.price, "ref": v.ref,
            "quote": v.quote, "vol": v.vol, "vol_x": v.vol_x, "ask_x": v.ask_x,
            "liq": v.liq}

    best = None                    # (score, window, log move, threshold)
    if v.n_hist >= cfg.min_history:
        windows = [("2h", v.chg_2h, v.sig_2h)]
        if v.liq != "low":         # one hour alone is only trustworthy on a busy market
            windows.append(("1h", v.chg_1h, v.sig_1h))
        for window, chg, sigma in windows:
            if chg is None:
                continue
            d = math.log1p(chg)
            thr = max(math.log1p(cfg.floor), cfg.z * sigma)
            if abs(d) >= thr and (best is None or abs(d) / thr > best[0]):
                best = (abs(d) / thr, window, d, thr)
    if best is not None:
        score, window, d, thr = best
        direction = "up" if d > 0 else "down"
        prev = last.get("price")
        repeat = bool(prev and prev["dir"] == direction
                      and v.hour - prev["hour"] < cfg.rearm_h * HOUR)
        # A repeat must have travelled further the same way, not merely still be displaced.
        further = math.log(v.price / prev["price"]) * (1 if d > 0 else -1) if repeat else 0.0
        if not (repeat and further < cfg.rearm * thr):
            out.append({**base, "family": "price",
                        "kind": "rise" if direction == "up" else "drop",
                        "dir": direction, "window": window, "pct": math.exp(d) - 1.0,
                        "score": score, "again": repeat, "sev": SEVERITY[v.liq]})

    if not out and v.liq != "low" and v.ask_x is not None:
        kind = ("squeeze" if v.ask_x <= cfg.squeeze else
                "glut" if v.ask_x >= cfg.glut else None)
        prev = last.get("supply")
        fresh = not (prev and prev["kind"] == kind
                     and v.hour - prev["hour"] < cfg.supply_rearm_h * HOUR)
        if kind and fresh:
            out.append({**base, "family": "supply", "kind": kind,
                        "dir": "up" if kind == "squeeze" else "down", "window": "1h",
                        "pct": v.chg_2h or 0.0,
                        "score": (1 / max(v.ask_x, 1e-6)) if kind == "squeeze" else v.ask_x,
                        "sev": 1, "again": False})
    return out


def market_activity(bars_by_item: dict[str, list[Bar]], hour: int) -> float:
    """This hour's total traded value relative to the median of the prior 24 hours."""
    totals: dict[int, float] = {}
    for bars in bars_by_item.values():
        for b in bars:
            if hour - 24 * HOUR <= b.hour <= hour:
                totals[b.hour] = totals.get(b.hour, 0.0) + b.vol
    prior = [v for h, v in totals.items() if h < hour]
    if len(prior) < 6 or hour not in totals:
        return 1.0
    return totals[hour] / max(median(prior), 1e-9)
