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


import asyncio
import logging

log = logging.getLogger("poe2bot.dashboard")


class Dashboard:
    """Owns the four anchor messages: edit in place, recreate on loss."""

    def __init__(self, bot, store, fallback_channel_id: int | None):
        # bot may be None at construction (main.py builds Dashboard before the bot);
        # attach_bot() MUST be called before any update — synchronously, no await
        # between build_bot returning and attach_bot.
        self._bot, self._store, self._fallback = bot, store, fallback_channel_id
        self._lock = asyncio.Lock()
        self.pin_warning = False

    def attach_bot(self, bot) -> None:
        self._bot = bot

    async def _channel(self):
        v = await self._store.get_setting("alert_channel_id")
        cid = int(v) if v else self._fallback
        return self._bot.get_channel(cid) if cid else None

    async def update(self, section: str, embed) -> None:
        async with self._lock:
            channel = await self._channel()
            if channel is None:
                return
            key = f"dash_msg_{section}"
            anchor = await self._store.get_setting(key)
            if anchor:
                ch_id, _, msg_id = anchor.partition(":")
                if int(ch_id) == channel.id:
                    try:
                        msg = await channel.fetch_message(int(msg_id))
                        await msg.edit(embed=embed)
                        return
                    except discord.NotFound:
                        pass                      # deleted -> recreate below
            msg = await channel.send(embed=embed)
            try:
                await msg.pin()
                self.pin_warning = False          # clears once pinning works again
            except discord.Forbidden:
                self.pin_warning = True
                log.warning("can't pin dashboard message in #%s", channel.id)
            await self._store.set_setting(key, f"{channel.id}:{msg.id}")

    async def move_to(self, channel_id: int) -> None:
        """Best-effort cleanup of old anchors; new ones appear on next update."""
        async with self._lock:
            for section in SECTIONS:
                key = f"dash_msg_{section}"
                anchor = await self._store.get_setting(key)
                if not anchor:
                    continue
                ch_id, _, msg_id = anchor.partition(":")
                ch = self._bot.get_channel(int(ch_id))
                if ch is not None:
                    try:
                        msg = await ch.fetch_message(int(msg_id))
                        await msg.unpin()
                        await msg.delete()
                    except discord.HTTPException:
                        pass
                await self._store.set_setting(key, "")
