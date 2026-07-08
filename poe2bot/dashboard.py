"""Persistent dashboard: four pinned, edited-in-place section embeds.

Renderers here are pure (data in, Embed out). Anchor management and payload
dispatch live in the classes below (Tasks 3-4 append them).
"""
from __future__ import annotations
import discord

SECTIONS = ("drops", "increases", "arb", "status")
_PRICE_TITLES = {"drops": "📉 Drops", "increases": "📈 Increases"}
_MAX_ROWS = 20


def fmt_fills(n: int) -> str:
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    return f"{n/1000:.1f}k" if n >= 1000 else str(n)


def render_price_section(rows: list[dict], kind: str, now_ts: int, window_h: int,
                         overflow: int = 0, mode: str = "chaos") -> discord.Embed:
    def price(r):
        return (f"{r['price_exalt']:.4g}ex" if mode == "exalt"
                else f"{r['price_chaos']:.4g}c")
    lines = [f"**{r['name']}**  {r['pct_move']:+.1f}% · {price(r)} · "
             f"<t:{r['src_ts']}:R>" for r in rows[:_MAX_ROWS]]
    if len(rows) > _MAX_ROWS:
        lines.append(f"+{len(rows) - _MAX_ROWS} more in window")
    e = discord.Embed(title=_PRICE_TITLES[kind],
                      description="\n".join(lines) or f"nothing in the last {window_h}h")
    footer = f"last {window_h}h · updated <t:{now_ts}:R>"
    if overflow:
        footer = f"{overflow} suppressed by top-K cap <t:{now_ts}:R> · " + footer
    e.set_footer(text=footer)
    return e


def render_arb_section(routes, anchor_dev: float, league: str, scanned_ts: int,
                       new_keys: set) -> discord.Embed:
    lines = []
    for r in routes[:5]:
        path = " → ".join([r.legs[0].frm] + [l.to for l in r.legs])
        mark = "🆕 " if r.key in new_keys else ""
        lines.append(f"{mark}**{path}  {r.profit_pct:+.1f}%**")
        lines.append("  " + " · ".join(
            f"{l.frm}→{l.to} @{l.rate:.4g} ({fmt_fills(l.fills)} fills)" for l in r.legs))
    if not lines:
        lines = [f"no routes ≥ gate · model noise ±{anchor_dev:.1f}% · scanned <t:{scanned_ts}:R>"]
    else:
        lines.append(f"scanned <t:{scanned_ts}:R>")
    e = discord.Embed(title="💱 Arbitrage", description="\n".join(lines)[:4096])
    e.set_footer(text=(f"league {league} · model noise ±{anchor_dev:.1f}% · estimates from "
                       f"executed rates — you must post & get filled; gold fee not included"))
    return e


def render_status(s: dict) -> discord.Embed:
    fired = f" · {s['fired']} alert(s) fired" if s.get("fired") is not None else ""
    lines = [
        f"last poll <t:{s['last_poll_ts']}:R>{fired}",
        f"league **{s['league']}** · breaker {s['breaker']} · "
        f"arb failures {s['arb_failures']}",
        f"dashboard window {s['window_h']}h",
    ]
    if s.get("arb_scanned_ts"):
        lines.insert(1, f"arb scanned <t:{s['arb_scanned_ts']}:R>")
    if s.get("last_health"):
        ts, msg = s["last_health"]
        lines.append(f"⚠️ last health event <t:{ts}:R>: {msg}")
    if s.get("pin_warning"):
        lines.append("📌 couldn't pin dashboard messages (need Manage Messages)")
    e = discord.Embed(title="🩺 Status", description="\n".join(lines))
    return e
