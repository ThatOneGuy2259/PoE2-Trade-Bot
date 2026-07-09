"""Persistent dashboard: four pinned, edited-in-place section messages.

Renderers here are pure (data in, content string out). Anchor management and payload
dispatch live in the classes below (Tasks 3-4 append them).
"""
from __future__ import annotations
import discord
import time

SECTIONS = ("drops", "increases", "arb", "status")
_PRICE_TITLES = {"drops": "📉 Drops", "increases": "📈 Increases"}
_MAX_ROWS = 20


def fmt_fills(n: int) -> str:
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    return f"{n/1000:.1f}k" if n >= 1000 else str(n)


_RESET = "\x1b[0m"


def _ansi(code: str, s: str) -> str:
    return f"\x1b[{code}m{s}{_RESET}"


def _age(now_ts: int, src_ts: int) -> str:
    d = max(0, int(now_ts) - int(src_ts))
    if d < 60:
        return "now"
    if d < 3600:
        return f"{d // 60}m"
    if d < 86400:
        return f"{d // 3600}h"
    return f"{d // 86400}d"


def _fit(s: str | None, width: int) -> str:
    s = s or ""
    return s[:width - 1] + "…" if len(s) > width else s.ljust(width)


def render_price_section(rows: list[dict], kind: str, now_ts: int, window_h: int,
                         overflow: int = 0, mode: str = "chaos") -> str:
    unit = "ex" if mode == "exalt" else "c"
    move_color = "32" if kind == "increases" else "31"

    def price(r):
        p = r["price_exalt"] if mode == "exalt" else r["price_chaos"]
        return "?" if p is None else f"{p:.4g}{unit}"

    def move(r):
        p = r["pct_move"]
        text = f"{p:+.1%}" if p is not None else "?%"
        if r.get("cls") == "DEMAND_COLLAPSE":
            text += "v"
        return text

    def line(r):
        name = _fit(r["name"] or r["item_id"], 17)
        mv = _ansi(move_color, f"{move(r):>8}")
        wfs = f"{r['wfs']:4.1f}" if r.get("wfs") else "    "
        flag = " " + _ansi("33", "!") if r.get("liq_tier") == 0 else ""
        return f"{name} {mv} {price(r):>7} {wfs} {_age(now_ts, r['src_ts']):>4}{flag}"

    header = _ansi("30", f"{'ITEM':<17} {'MOVE':>8} {'PRICE':>7} {'WFS':>4} {'AGE':>4}")
    shown = rows[:_MAX_ROWS]

    def compose(k: int) -> str:
        used = shown[:k]
        body = [line(r) for r in used]
        more = len(rows) - k
        if not body:
            body = [_ansi("30", f"nothing in the last {window_h}h")]
        elif more:
            body.append(_ansi("30", f"+{more} more in window"))
        legend = []
        if any(r.get("liq_tier") == 0 for r in used):
            legend.append("! thin market")
        if any(r.get("cls") == "DEMAND_COLLAPSE" for r in used):
            legend.append("v volume dry-up")
        foot = " · ".join(legend + [f"last {window_h}h", f"updated <t:{now_ts}:R>"])
        if overflow:
            foot += f" · {overflow} suppressed by top-K cap"
        return "\n".join([f"## {_PRICE_TITLES[kind]}", "```ansi", header, *body,
                          "```", f"-# {foot}"])

    k = len(shown)
    text = compose(k)
    while len(text) > 1900 and k > 0:          # content cap 2000; never slice mid-escape
        k -= 1
        text = compose(k)
    return text


def render_arb_section(routes, anchor_dev: float, league: str, scanned_ts: int,
                       new_keys: set, names=None) -> str:
    names = names or {}

    def n(c):
        return names.get(c, c)

    body = []
    for r in routes[:5]:
        path = " → ".join([n(r.legs[0].frm)] + [n(l.to) for l in r.legs])
        tag = "  " + _ansi("1;32", "NEW") if r.key in new_keys else ""
        body.append(f"{_ansi('1;32', f'{r.profit_pct:+.1f}%')}  {path}{tag}")
        body.append(_ansi("30", "        " + " · ".join(
            f"@{l.rate:.4g} {fmt_fills(l.fills)} fills" for l in r.legs)))
    if not body:
        body = [_ansi("30", f"no routes ≥ gate · noise ±{anchor_dev:.1f}%")]
    foot = (f"league {league} · noise ±{anchor_dev:.1f}% · scanned <t:{scanned_ts}:R> · "
            f"estimates from executed rates — you must post & get filled; "
            f"gold fee not included")

    def compose(b):
        return "\n".join(["## 💱 Arbitrage", "```ansi", *b, "```", f"-# {foot}"])

    text = compose(body)
    while len(text) > 1900 and len(body) > 2:   # drop whole routes (2 lines), never mid-escape
        body = body[:-2]
        text = compose(body)
    return text


def render_status(s: dict) -> str:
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
    return "\n".join(["## 🩺 Status", *lines])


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

    async def update(self, section: str, content: str) -> None:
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
                        await msg.edit(content=content, embed=None)
                        return
                    except discord.NotFound:
                        pass                      # deleted -> recreate below
            msg = await channel.send(content=content)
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


_KIND_TO_SECTION = {"drops": "drops", "crashes": "drops", "jumps": "increases"}
_SECTION_CLS = {"drops": ("CRASH", "DEMAND_COLLAPSE"), "increases": ("JUMP",)}


class Dispatcher:
    """notify() replacement: routes scheduler/arb payloads onto dashboard sections."""

    def __init__(self, dashboard: Dashboard, store, now_fn=time.time):
        self._dash, self._store, self._now = dashboard, store, now_fn
        self._mode = "exalt"            # last digest's display mode; sticky
        self._arb_scanned_ts: int | None = None

    async def move_to(self, channel_id: int) -> None:
        await self._dash.move_to(channel_id)

    async def _window_h(self) -> int:
        v = await self._store.get_setting("dash_window_hours")
        return int(v) if v else 6

    async def _render_price(self, section: str, overflow: int = 0) -> None:
        now = int(self._now())
        window_h = await self._window_h()
        rows = await self._store.recent_fired_alerts(
            _SECTION_CLS[section], since_ts=now - window_h * 3600)
        await self._dash.update(section, render_price_section(
            rows, section, now_ts=now, window_h=window_h, overflow=overflow,
            mode=self._mode))

    async def refresh_all(self) -> None:
        await self._render_price("drops")
        await self._render_price("increases")
        await self.refresh_status()
        # arb section refreshes on its next scan; render a placeholder only if absent
        if not await self._store.get_setting("dash_msg_arb"):
            await self._dash.update("arb", render_arb_section(
                [], 0.0, await self._store.get_active_league() or "?",
                int(self._now()), set()))

    async def refresh_status(self, **overrides) -> None:
        now = int(self._now())
        last_health = None
        raw = await self._store.get_setting("last_health")
        if raw:
            ts, _, msg = raw.partition(":")
            if int(ts) >= now - 86400:              # spec: last 24h only
                last_health = (int(ts), msg)
        # default last_poll_ts from the persisted poll timestamp so an arb-triggered
        # refresh can't mask a dead poll pipeline (a stale value IS the alarm)
        stored_poll = await self._store.get_setting("last_poll_ts")
        s = {"last_poll_ts": int(stored_poll) if stored_poll else 0, "fired": None,
             "league": await self._store.get_active_league() or "?",
             "breaker": "ok", "arb_failures": 0,
             "arb_scanned_ts": self._arb_scanned_ts,
             "last_health": last_health, "window_h": await self._window_h(),
             "pin_warning": self._dash.pin_warning}
        s.update(overrides)
        await self._dash.update("status", render_status(s))

    async def handle(self, payload) -> None:
        if not isinstance(payload, dict):                          # legacy single event
            kind = "jumps" if getattr(payload, "cls", "") == "JUMP" else "drops"
            payload = {"digest": [payload], "kind": kind}
        if "digest" in payload:
            self._mode = payload.get("mode", self._mode)
            await self._render_price(_KIND_TO_SECTION.get(payload.get("kind"), "drops"))
        elif "overflow" in payload:
            for section in ("drops", "increases"):
                await self._render_price(section, overflow=int(payload["overflow"]))
        elif "arb" in payload:
            a = payload["arb"]
            self._arb_scanned_ts = a.get("epoch_ts") or int(self._now())
            await self._dash.update("arb", render_arb_section(
                a["routes"], a["anchor_dev"], a["league"],
                self._arb_scanned_ts, set(a.get("new_keys") or ()), names=a.get("names")))
        elif "health" in payload:
            await self._store.set_setting("last_health",
                                          f"{int(self._now())}:{payload['health']}")
            await self.refresh_status()
        elif "status" in payload:
            await self.refresh_status(**payload["status"])
