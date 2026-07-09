"""Scheduled premium scan: fetch snapshot -> engine -> policy -> alert embed."""
from __future__ import annotations
import logging
import discord
from .engine import EngineConfig, build_market, find_routes
from .policy import AlertPolicy

log = logging.getLogger("poe2bot.arbitrage")

DEFAULTS = {
    "arb_interval_min": 60,
    "arb_min_profit_pct": 25.0,
    "arb_min_fills": 1000,
    "arb_min_notional_ex": 1000.0,
    "arb_min_value_ex": 0.5,
}


async def load_engine_config(store) -> EngineConfig:
    async def _get(key, cast, default):
        raw = await store.get_setting(key)
        return cast(raw) if raw is not None else default
    return EngineConfig(
        min_profit_pct=await _get("arb_min_profit_pct", float, DEFAULTS["arb_min_profit_pct"]),
        min_fills=await _get("arb_min_fills", int, DEFAULTS["arb_min_fills"]),
        min_notional_ex=await _get("arb_min_notional_ex", float, DEFAULTS["arb_min_notional_ex"]),
        min_value_ex=await _get("arb_min_value_ex", float, DEFAULTS["arb_min_value_ex"]),
    )


def _fmt_fills(n: int) -> str:
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    return f"{n/1000:.1f}k" if n >= 1000 else str(n)


def to_arb_embed(routes, anchor_dev: float, league: str, names: dict | None = None) -> discord.Embed:
    e = discord.Embed(title=f"💱 Exchange premiums — {league}")
    lines = []
    for r in routes[:5]:
        path = " → ".join([(names or {}).get(r.legs[0].frm, r.legs[0].frm)] +
                          [(names or {}).get(l.to, l.to) for l in r.legs])
        lines.append(f"**{path}  {r.profit_pct:+.1f}%**")
        lines.append("  " + " · ".join(
            f"{l.frm}→{l.to} @{l.rate:.4g} ({_fmt_fills(l.fills)} fills)" for l in r.legs))
    e.description = "\n".join(lines) or "(no routes)"
    e.set_footer(text=(f"model noise this hour: ±{anchor_dev:.1f}% · estimates from last "
                       f"hour's executed rates — you must post & get filled; gold fee not included"))
    return e


class ArbScanError(Exception):
    """User-presentable scan failure (e.g. no league resolvable)."""


async def run_arb_scan(store, scout, policy: AlertPolicy, notify, *,
                       force: bool = False):
    """One scan. Scheduled runs (force=False) go through the damping policy and
    notify on every completed scan; /arb-now (force=True) reports the current gated
    routes without touching policy state or the alert channel. Returns (routes, anchor_dev_pct, league)."""
    league = await store.get_active_league() or await scout.get_current_league()
    if not league:
        raise ArbScanError("no league resolved — set one with /setleague")
    snap = await scout.get_exchange_snapshot(league)
    epoch = int(snap.get("Epoch") or 0)
    if epoch <= 0:
        raise ArbScanError("exchange snapshot has no Epoch — poe2scout API change?")
    # Same snapshot as last cycle -> nothing can change; skip BEFORE the ~2.6 MB
    # pairs fetch (spec: "skip the cycle entirely"). Policy re-checks as defense.
    if not force and epoch == policy.last_epoch:
        return [], 0.0, league
    pairs = await scout.get_exchange_pairs(league)
    cfg = await load_engine_config(store)
    routes, anchor_dev = find_routes(build_market(pairs), cfg)
    if force:
        return routes, anchor_dev, league
    try:
        names = await store.item_names(league)
    except Exception as e:
        log.warning("item_names failed: %s", e)
        names = {}
    to_alert = policy.update(epoch, routes)
    await notify({"arb": {"routes": routes, "new_keys": {r.key for r in to_alert},
                          "anchor_dev": anchor_dev, "league": league,
                          "epoch_ts": epoch, "names": names}})
    return routes, anchor_dev, league
