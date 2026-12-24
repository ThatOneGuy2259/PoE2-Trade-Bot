"""Replay the alert rules over stored history and report how they would have behaved.

    python -m poe2bot.market.replay [--db market.db] [--league NAME] [--hours 144]

For each signal kind and severity it prints how many fired per day and, for the following
6 hours, how much of the move was kept ("retention": 1.0 = the new level held, 0 = it
fully reverted). Use it before changing any threshold in SignalConfig.
"""
from __future__ import annotations
import argparse
import math
import os
from collections import defaultdict
from statistics import median
from .feed import HOUR
from .signals import SignalConfig, analyze, detect, market_activity, rank_liquidity
from .store import MarketStore


def replay(bars: dict, hours: range, cfg: SignalConfig) -> list[dict]:
    last: dict[str, dict] = defaultdict(dict)
    out = []
    for h in hours:
        act = market_activity(bars, h)
        views = [v for v in (analyze(bs, h, cfg, act) for bs in bars.values()) if v]
        rank_liquidity(views, cfg)
        for v in views:
            for s in detect(v, last[v.item], cfg):
                last[v.item][s["family"]] = s
                out.append(s)
    return out


def forward(bars: dict, s: dict, hours: int = 6) -> float | None:
    """Median price over the next `hours` on the signal's quote market."""
    xs = [b.px[s["quote"]] for b in bars[s["item"]]
          if s["hour"] < b.hour <= s["hour"] + hours * HOUR and b.px[s["quote"]] > 0]
    return median(xs) if len(xs) >= 3 else None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=os.environ.get("MARKET_DB_PATH", "./market.db"))
    ap.add_argument("--league")
    ap.add_argument("--hours", type=int, default=144)
    args = ap.parse_args()
    store = MarketStore(args.db)
    all_bars = store.load_bars(0)
    store.close()
    if not all_bars:
        raise SystemExit("no bars stored yet — run the portal once to backfill")
    league = args.league or max(all_bars, key=lambda lg: len(all_bars[lg]))
    bars = all_bars[league]
    newest = max(b.hour for bs in bars.values() for b in bs)
    hours = range(newest - (args.hours - 1) * HOUR, newest - 5 * HOUR, HOUR)
    sigs = replay(bars, hours, SignalConfig())
    days = len(hours) / 24
    print(f"{league}: {len(hours)} hours replayed, {len(sigs)} signals "
          f"({len(sigs) / days:.0f}/day)\n")
    print(f"{'kind':8} {'sev':>3} {'n':>5} {'/day':>6}  {'kept':>5}  {'held>half':>9}  "
          f"{'fwd move':>8}")
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for s in sigs:
        groups[(s["kind"], s["sev"])].append(s)
    for (kind, sev), group in sorted(groups.items()):
        kept, fwd_moves = [], []
        for s in group:
            f = forward(bars, s)
            if f is None:
                continue
            fwd_moves.append(math.log(f / s["price"]))
            if s["family"] == "price" and s["ref"]:
                kept.append(max(-1.0, min(2.0, math.log(f / s["ref"]) / math.log1p(s["pct"]))))
        k = f"{median(kept):5.2f}  {sum(x > 0.5 for x in kept) / len(kept):9.0%}" \
            if kept else f"{'':5}  {'':9}"
        fm = f"{median(fwd_moves):+8.1%}" if fwd_moves else ""
        print(f"{kind:8} {sev:>3} {len(group):>5} {len(group) / days:>6.1f}  {k}  {fm}")


if __name__ == "__main__":
    main()
