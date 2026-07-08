# Dashboard Messages Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace append-only alert messages with four pinned, silently-edited dashboard messages (Drops, Increases, Arbitrage, Status) in the alert channel.

**Architecture:** `poe2bot/dashboard.py` holds pure embed renderers plus a `Dashboard` anchor manager (per-section `(channel, message)` persisted in settings; edit-in-place with recreate-on-loss, serialized by a lock) and a `Dispatcher` that replaces `build_notifier`'s payload routing. `alert_log` gains render columns (existing `_migrate` ADD COLUMN pattern) so the rolling window is a SQL query and survives restarts. The arb job reports every completed scan; the damping policy's output becomes a 🆕 marker instead of a visibility gate.

**Tech Stack:** Python 3.11, discord.py 2.x, aiosqlite, APScheduler, pytest (`asyncio_mode = "auto"`).

**Spec:** `docs/superpowers/specs/2026-07-08-dashboard-messages-design.md` (execute on a branch stacked on `exchange-premium-alerts`).

## Global Constraints

- Fully silent: the bot NEVER posts standalone alert messages once this lands — every payload routes to one of the four section embeds. No pings.
- Sections and titles exactly: `📉 Drops`, `📈 Increases`, `💱 Arbitrage`, `🩺 Status`. Four separate messages, one embed each.
- Price sections: fired events in the last `dash_window_hours` (default 6, valid 1–48), newest first, max 20 rows then `+N more in window`; row format `**{name}**  {pct:+.1f}% · {price_chaos:.4g}c · <t:{ts}:R>`; empty state `nothing in the last {H}h`. Drops = cls CRASH + DEMAND_COLLAPSE; Increases = cls JUMP.
- Arbitrage section shows ALL currently-gated routes (top 5) every completed scan, `🆕` on routes the damping policy emitted; empty state `no routes ≥ gate · model noise ±{dev:.1f}% · scanned <t:{ts}:R>`.
- All timestamps as Discord `<t:unix:R>`.
- Anchors: settings keys `dash_msg_<section>` storing `"{channel_id}:{message_id}"`; edit if anchor valid for the current alert channel, else send fresh + best-effort pin (Forbidden tolerated) + store. One `asyncio.Lock` serializes all updates.
- No alert channel configured → dispatcher no-ops (today's behavior).
- Run tests with `.venv/bin/python -m pytest <path> -v`. Commits end with the repo's `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>` trailer.

---

### Task 1: Store — alert_log render columns + window query

**Files:**
- Modify: `poe2bot/store.py` (`_SCHEMA` alert_log, `_migrate`, `record_alert`, new accessor)
- Test: `tests/test_store.py` (append)

**Interfaces:**
- Consumes: existing `Store`, `AlertEvent` (has `name`, `pct_move`, `price_chaos`, `price_exalt`, `liq_tier`).
- Produces (Tasks 2/4 rely on): `async Store.recent_fired_alerts(cls_in: tuple[str, ...], since_ts: int) -> list[dict]` — dicts with keys `item_id, name, cls, direction, pct_move, price_chaos, price_exalt, liq_tier, src_ts`, ordered `src_ts` DESC. `record_alert` persists the new fields.

- [ ] **Step 1: Write the failing tests**

```python
# append to tests/test_store.py (reuse its existing Store-opening fixtures/style;
# if it opens stores via a helper, follow that pattern)
from poe2bot.models import AlertEvent, LiquidityTier


def _evt(name="Divine Orb", cls="CRASH", pct=-8.2):
    return AlertEvent(item_id=name.lower().replace(" ", "-"), name=name, cls=cls,
                      direction="down" if pct < 0 else "up", magnitude=0.1,
                      pct_move=pct, baseline=1.0, current=0.9, severity=2.0,
                      liq_tier=LiquidityTier.HIGH, trade_id=None, wfs=1.0,
                      price_exalt=340.0, price_div=0.5, price_chaos=41.2)


async def test_recent_fired_alerts_window_filter_and_order(tmp_path):
    store = await Store.open(str(tmp_path / "t.db"))
    await store.record_alert(_evt("Old Crash"), True, None, src_ts=1000)
    await store.record_alert(_evt("New Crash"), True, None, src_ts=5000)
    await store.record_alert(_evt("Jumpy", cls="JUMP", pct=9.0), True, None, src_ts=5000)
    await store.record_alert(_evt("Suppressed"), False, "cooldown", src_ts=5000)
    rows = await store.recent_fired_alerts(("CRASH", "DEMAND_COLLAPSE"), since_ts=2000)
    assert [r["name"] for r in rows] == ["New Crash"]
    assert rows[0]["pct_move"] == -8.2 and rows[0]["price_chaos"] == 41.2
    both = await store.recent_fired_alerts(("CRASH",), since_ts=0)
    assert [r["name"] for r in both] == ["New Crash", "Old Crash"]   # DESC
    await store.close()


async def test_alert_log_migration_adds_render_columns(tmp_path):
    import aiosqlite
    path = str(tmp_path / "old.db")
    async with aiosqlite.connect(path) as db:   # pre-existing DB without new columns
        await db.execute(
            "CREATE TABLE alert_log (alert_id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "item_id TEXT, src_ts INTEGER, cls TEXT, direction TEXT, magnitude REAL,"
            "baseline REAL, current REAL, severity REAL, fired INTEGER,"
            "suppressed_reason TEXT)")
        await db.commit()
    store = await Store.open(path)              # must migrate, not crash
    await store.record_alert(_evt(), True, None, src_ts=10)
    rows = await store.recent_fired_alerts(("CRASH",), since_ts=0)
    assert rows[0]["name"] == "Divine Orb"
    await store.close()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_store.py -v -k "recent_fired or migration_adds_render"`
Expected: FAIL — `AttributeError: 'Store' object has no attribute 'recent_fired_alerts'`

- [ ] **Step 3: Implement**

In `_SCHEMA`, extend the `alert_log` CREATE with the new columns (fresh DBs):

```sql
CREATE TABLE IF NOT EXISTS alert_log (
  alert_id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT, src_ts INTEGER, cls TEXT,
  direction TEXT, magnitude REAL, baseline REAL, current REAL, severity REAL,
  fired INTEGER, suppressed_reason TEXT,
  name TEXT, pct_move REAL, price_chaos REAL, price_exalt REAL, liq_tier INTEGER);
```

In `_migrate`, mirror the detector_state loop for alert_log:

```python
    cur = await db.execute("PRAGMA table_info(alert_log)")
    cols = {r["name"] for r in await cur.fetchall()}
    for col, typ in (("name", "TEXT"), ("pct_move", "REAL"), ("price_chaos", "REAL"),
                     ("price_exalt", "REAL"), ("liq_tier", "INTEGER")):
        if col not in cols:
            await db.execute(f"ALTER TABLE alert_log ADD COLUMN {col} {typ}")
```

`record_alert` — extend INSERT:

```python
    async def record_alert(self, event: AlertEvent, fired: bool,
                           suppressed_reason: str | None, src_ts: int) -> None:
        await self._db.execute(
            "INSERT INTO alert_log(item_id,src_ts,cls,direction,magnitude,baseline,current,"
            "severity,fired,suppressed_reason,name,pct_move,price_chaos,price_exalt,liq_tier)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (event.item_id, src_ts, event.cls, event.direction, event.magnitude,
             event.baseline, event.current, event.severity, int(fired), suppressed_reason,
             event.name, event.pct_move, event.price_chaos, event.price_exalt,
             int(event.liq_tier)))
        await self._db.commit()
```

New accessor (near `record_alert`):

```python
    async def recent_fired_alerts(self, cls_in: tuple[str, ...], since_ts: int) -> list[dict]:
        """Fired alerts for the dashboard's rolling window, newest first."""
        marks = ",".join("?" * len(cls_in))
        cur = await self._db.execute(
            f"SELECT item_id,name,cls,direction,pct_move,price_chaos,price_exalt,"
            f"liq_tier,src_ts FROM alert_log WHERE fired=1 AND src_ts>=? "
            f"AND cls IN ({marks}) ORDER BY src_ts DESC",
            (since_ts, *cls_in))
        return [dict(r) for r in await cur.fetchall()]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_store.py -v`
Expected: all PASS (existing store tests included)

- [ ] **Step 5: Commit**

```bash
git add poe2bot/store.py tests/test_store.py
git commit -m "feat: alert_log render columns and dashboard window query"
```

---

### Task 2: dashboard.py — pure section renderers

**Files:**
- Create: `poe2bot/dashboard.py`
- Test: `tests/test_dashboard_render.py`

**Interfaces:**
- Consumes: `Route`/`Leg` from `poe2bot.arbitrage.engine`; `_fmt_fills` behavior re-implemented locally as `fmt_fills` (public here).
- Produces (Tasks 3–5 rely on):
  - `SECTIONS = ("drops", "increases", "arb", "status")`
  - `render_price_section(rows: list[dict], kind: str, now_ts: int, window_h: int, overflow: int = 0) -> discord.Embed` — `kind` in `("drops", "increases")`.
  - `render_arb_section(routes, anchor_dev: float, league: str, scanned_ts: int, new_keys: set) -> discord.Embed`
  - `render_status(s: dict) -> discord.Embed` — keys: `last_poll_ts, fired, league, breaker, arb_failures, last_health (tuple[int, str] | None), window_h, pin_warning (bool)`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_dashboard_render.py
from poe2bot.arbitrage.engine import Leg, Route
from poe2bot.dashboard import render_arb_section, render_price_section, render_status


def _row(name, pct, ts, cls="CRASH"):
    return {"item_id": name.lower(), "name": name, "cls": cls, "direction": "down",
            "pct_move": pct, "price_chaos": 41.2, "price_exalt": 340.0,
            "liq_tier": 2, "src_ts": ts}


def test_price_section_rows_order_age_and_title():
    e = render_price_section([_row("Divine Orb", -8.2, 5000), _row("Chaos Orb", -3.1, 4000)],
                             "drops", now_ts=6000, window_h=6)
    assert e.title == "📉 Drops"
    body = e.description
    assert body.index("Divine Orb") < body.index("Chaos Orb")     # newest first
    assert "-8.2%" in body and "41.2c" in body and "<t:5000:R>" in body
    ex = render_price_section([_row("Divine Orb", -8.2, 5000)], "drops",
                              now_ts=6000, window_h=6, mode="exalt")
    assert "340ex" in ex.description                              # display-mode aware


def test_price_section_caps_at_20_with_more_line_and_overflow_footer():
    rows = [_row(f"Item{i:02d}", -1.0 - i, 9000 - i) for i in range(25)]
    e = render_price_section(rows, "drops", now_ts=9000, window_h=6, overflow=7)
    assert e.description.count("\n") <= 21
    assert "+5 more in window" in e.description
    assert "7 suppressed by top-K cap <t:9000:R>" in (e.footer.text or "")
    assert len(e.description) <= 4096                             # discord desc cap


def test_price_section_empty_state():
    e = render_price_section([], "increases", now_ts=1, window_h=6)
    assert e.title == "📈 Increases"
    assert "nothing in the last 6h" in e.description


def _route(name, pct):
    return Route(legs=(Leg("divine", name, 0.03, 2000), Leg(name, "chaos", 250.0, 1500),
                       Leg("chaos", "divine", 0.00013, 90000)), profit_pct=pct)


def test_arb_section_routes_new_marker_and_scanned():
    r1, r2 = _route("omen-a", 40.0), _route("omen-b", 30.0)
    e = render_arb_section([r1, r2], anchor_dev=7.7, league="L", scanned_ts=777,
                           new_keys={r1.key})
    assert e.title == "💱 Arbitrage"
    assert e.description.index("omen-a") < e.description.index("omen-b")
    assert e.description.count("🆕") == 1
    assert "<t:777:R>" in e.description
    assert "±7.7%" in (e.footer.text or "")


def test_arb_section_empty_state():
    e = render_arb_section([], anchor_dev=12.3, league="L", scanned_ts=42, new_keys=set())
    assert "no routes ≥ gate" in e.description
    assert "±12.3%" in e.description and "<t:42:R>" in e.description


def test_status_section_fields():
    e = render_status({"last_poll_ts": 100, "fired": 3, "league": "L", "breaker": "closed",
                       "arb_failures": 0, "last_health": (90, "source_down"),
                       "window_h": 6, "pin_warning": True})
    body = e.description
    assert e.title == "🩺 Status"
    assert "<t:100:R>" in body and "L" in body and "source_down" in body
    assert "pin" in body.lower()                                   # missing-perms note
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_render.py -v`
Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: Implement**

```python
# poe2bot/dashboard.py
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
```

Note: the footer duplicates the arb caveat copy from `to_arb_embed` — that function
stays (used by `/arb-now`), this section renderer is the dashboard variant.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_dashboard_render.py -v`
Expected: 6 PASS

- [ ] **Step 5: Commit**

```bash
git add poe2bot/dashboard.py tests/test_dashboard_render.py
git commit -m "feat: dashboard section renderers"
```

---

### Task 3: Dashboard anchor manager

**Files:**
- Modify: `poe2bot/dashboard.py` (append)
- Test: `tests/test_dashboard_anchors.py`

**Interfaces:**
- Consumes: renderers (none directly); `store.get_setting/set_setting`; a bot-like object with `get_channel(id)`; channel-like with `send(embed=)`, `fetch_message(id)`; message-like with `edit(embed=)`, `pin()`, `delete()`, `unpin()`.
- Produces (Tasks 4–5 rely on):
  - `class Dashboard: __init__(self, bot, store, fallback_channel_id: int | None)`
  - `async update(section: str, embed) -> None` — resolve channel (setting `alert_channel_id` else fallback); no channel → no-op. Anchor stored as `dash_msg_<section>` = `"{ch_id}:{msg_id}"`; edit when anchor's channel matches, else create (send → best-effort pin → store). Lock-serialized. `pin_warning: bool` attribute set True when a pin fails with Forbidden.
  - `async move_to(channel_id: int) -> None` — best-effort unpin+delete old anchors, clear stored anchors (fresh ones are created on next `update`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_dashboard_anchors.py
import asyncio
import discord
import pytest
from types import SimpleNamespace
from poe2bot.dashboard import Dashboard


def _nf():
    return discord.NotFound(SimpleNamespace(status=404, reason="nf"), "missing")


class FakeMsg:
    def __init__(self, mid, channel):
        self.id, self.channel = mid, channel
        self.edits, self.pinned, self.deleted = [], False, False
    async def edit(self, *, embed): self.edits.append(embed)
    async def pin(self):
        if self.channel.forbid_pin:
            raise discord.Forbidden(SimpleNamespace(status=403, reason="f"), "no")
        self.pinned = True
    async def unpin(self): self.pinned = False
    async def delete(self): self.deleted = True


class FakeChannel:
    def __init__(self, cid, forbid_pin=False):
        self.id, self.forbid_pin = cid, forbid_pin
        self.sent, self._msgs, self._next = [], {}, 1
    async def send(self, *, embed):
        m = FakeMsg(self._next, self); self._next += 1
        self._msgs[m.id] = m; self.sent.append(m)
        return m
    async def fetch_message(self, mid):
        if mid not in self._msgs: raise _nf()
        return self._msgs[mid]


class FakeBot:
    def __init__(self, channels): self._ch = channels
    def get_channel(self, cid): return self._ch.get(cid)


class FakeStore:
    def __init__(self, settings=None): self._s = dict(settings or {})
    async def get_setting(self, k): return self._s.get(k)
    async def set_setting(self, k, v): self._s[k] = v


EMBED = discord.Embed(title="x")


async def test_creates_pins_and_stores_anchor_then_edits():
    ch = FakeChannel(10)
    d = Dashboard(FakeBot({10: ch}), FakeStore({"alert_channel_id": "10"}), None)
    await d.update("drops", EMBED)
    assert len(ch.sent) == 1 and ch.sent[0].pinned
    await d.update("drops", EMBED)
    assert len(ch.sent) == 1 and len(ch.sent[0].edits) == 1      # edited, not reposted


async def test_recreates_when_message_deleted():
    ch = FakeChannel(10)
    store = FakeStore({"alert_channel_id": "10", "dash_msg_drops": "10:999"})  # gone
    d = Dashboard(FakeBot({10: ch}), store, None)
    await d.update("drops", EMBED)
    assert len(ch.sent) == 1
    assert store._s["dash_msg_drops"] == "10:1"


async def test_recreates_on_channel_change():
    old, new = FakeChannel(10), FakeChannel(20)
    store = FakeStore({"alert_channel_id": "20", "dash_msg_drops": "10:1"})
    d = Dashboard(FakeBot({10: old, 20: new}), store, None)
    await d.update("drops", EMBED)
    assert len(new.sent) == 1 and store._s["dash_msg_drops"] == "20:1"


async def test_pin_forbidden_sets_warning_but_works():
    ch = FakeChannel(10, forbid_pin=True)
    d = Dashboard(FakeBot({10: ch}), FakeStore({"alert_channel_id": "10"}), None)
    await d.update("drops", EMBED)
    assert len(ch.sent) == 1 and d.pin_warning


async def test_no_channel_is_noop():
    d = Dashboard(FakeBot({}), FakeStore(), None)
    await d.update("drops", EMBED)                                # no raise, no-op


async def test_concurrent_updates_create_single_anchor():
    ch = FakeChannel(10)
    d = Dashboard(FakeBot({10: ch}), FakeStore({"alert_channel_id": "10"}), None)
    await asyncio.gather(*(d.update("drops", EMBED) for _ in range(5)))
    assert len(ch.sent) == 1 and len(ch.sent[0].edits) == 4       # lock serialized


async def test_move_to_cleans_old_anchors():
    old = FakeChannel(10)
    m = await old.send(embed=EMBED)
    store = FakeStore({"alert_channel_id": "10", "dash_msg_drops": f"10:{m.id}"})
    d = Dashboard(FakeBot({10: old}), store, None)
    await d.move_to(20)
    assert m.deleted and store._s.get("dash_msg_drops") in (None, "")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_anchors.py -v`
Expected: FAIL — `ImportError: cannot import name 'Dashboard'`

- [ ] **Step 3: Implement** (append to `poe2bot/dashboard.py`)

```python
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
```

(`discord.NotFound` subclasses `discord.HTTPException`, so `move_to`'s except covers it.)

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_dashboard_anchors.py -v`
Expected: 7 PASS

- [ ] **Step 5: Commit**

```bash
git add poe2bot/dashboard.py tests/test_dashboard_anchors.py
git commit -m "feat: dashboard anchor manager"
```

---

### Task 4: Dispatcher + arb payload change

**Files:**
- Modify: `poe2bot/dashboard.py` (append `Dispatcher`)
- Modify: `poe2bot/arbitrage/job.py` (`run_arb_scan` reports every completed scan; payload carries all routes + new keys)
- Test: `tests/test_dashboard_dispatch.py`, `tests/test_arbitrage_job.py` (adjust two tests)

**Interfaces:**
- Consumes: Tasks 1–3; `AlertPolicy` (unchanged); `run_arb_scan` signature unchanged.
- Produces (Task 5 relies on):
  - `class Dispatcher: __init__(self, dashboard: Dashboard, store)` with `async handle(payload: dict) -> None` — the `notify` replacement — and `async refresh_status(**overrides) -> None`.
  - Payload routing: `digest` → re-render that kind's price section from `store.recent_fired_alerts` (window from `dash_window_hours` setting, default 6; `time.time` injected as `now_fn` for testability); `overflow` → re-render BOTH price sections passing `overflow=n` (cleared on next digest); `arb` → `render_arb_section` (payload now `{"routes", "new_keys", "anchor_dev", "league", "epoch_ts"}`); `health` → store `last_health` setting `"{ts}:{msg}"` + `refresh_status()`; `status` → `refresh_status(**payload["status"])`.
  - `run_arb_scan` change: on every COMPLETED scan (not epoch-skipped, not forced) send the arb payload with ALL gated routes and `new_keys = {r.key for r in policy_output}`; still returns `(routes, anchor_dev, league)` where `routes` is now the full gated list.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_dashboard_dispatch.py
from poe2bot.dashboard import Dispatcher


class FakeDash:
    def __init__(self): self.updates = []
    pin_warning = False
    async def update(self, section, embed): self.updates.append((section, embed))


class FakeStore:
    def __init__(self, settings=None, alerts=None):
        self._s = dict(settings or {}); self._alerts = alerts or []
    async def get_setting(self, k): return self._s.get(k)
    async def set_setting(self, k, v): self._s[k] = v
    async def get_active_league(self): return self._s.get("league")
    async def recent_fired_alerts(self, cls_in, since_ts):
        return [a for a in self._alerts if a["cls"] in cls_in and a["src_ts"] >= since_ts]


ROW = {"item_id": "d", "name": "Divine Orb", "cls": "CRASH", "direction": "down",
       "pct_move": -8.0, "price_chaos": 41.0, "price_exalt": 340.0,
       "liq_tier": 2, "src_ts": 900}


async def test_digest_renders_window_section():
    dash = FakeDash()
    disp = Dispatcher(dash, FakeStore(alerts=[ROW]), now_fn=lambda: 1000)
    await disp.handle({"digest": [], "kind": "drops", "mode": "exalt"})
    assert dash.updates and dash.updates[0][0] == "drops"
    assert "Divine Orb" in dash.updates[0][1].description


async def test_jumps_kind_maps_to_increases_section():
    dash = FakeDash()
    disp = Dispatcher(dash, FakeStore(), now_fn=lambda: 1000)
    await disp.handle({"digest": [], "kind": "jumps", "mode": "exalt"})
    assert dash.updates[0][0] == "increases"


async def test_overflow_rerenders_both_price_sections_with_footer():
    dash = FakeDash()
    disp = Dispatcher(dash, FakeStore(alerts=[ROW]), now_fn=lambda: 1000)
    await disp.handle({"overflow": 4})
    sections = {s for s, _ in dash.updates}
    assert sections == {"drops", "increases"}
    assert any("4 suppressed" in (e.footer.text or "") for _, e in dash.updates)


async def test_arb_payload_renders_arb_section():
    dash = FakeDash()
    disp = Dispatcher(dash, FakeStore(), now_fn=lambda: 1000)
    await disp.handle({"arb": {"routes": [], "new_keys": set(), "anchor_dev": 9.9,
                               "league": "L", "epoch_ts": 500}})
    assert dash.updates[0][0] == "arb"
    assert "±9.9%" in dash.updates[0][1].description


async def test_health_stores_and_refreshes_status():
    dash = FakeDash()
    store = FakeStore({"league": "L"})
    disp = Dispatcher(dash, store, now_fn=lambda: 1000)
    await disp.handle({"health": "source_down"})
    assert store._s["last_health"].endswith(":source_down")
    assert dash.updates[-1][0] == "status"
    assert "source_down" in dash.updates[-1][1].description


async def test_status_payload_refreshes_with_overrides():
    dash = FakeDash()
    disp = Dispatcher(dash, FakeStore({"league": "L"}), now_fn=lambda: 1000)
    await disp.handle({"status": {"last_poll_ts": 999, "fired": 2}})
    assert dash.updates[0][0] == "status"
    assert "<t:999:R>" in dash.updates[0][1].description
```

Adjust `tests/test_arbitrage_job.py` — two behavior changes:

```python
# REPLACE test_run_arb_scan_alerts_after_persistence_and_dedups_epoch with:
async def test_run_arb_scan_reports_every_completed_scan_with_new_keys():
    sent = []
    async def notify(payload): sent.append(payload)
    store = FakeStore({"arb_min_fills": "100", "arb_min_notional_ex": "100"})
    scout, policy = FakeScout(), AlertPolicy()
    routes, dev, league = await run_arb_scan(store, scout, policy, notify)
    assert routes and sent, "completed scan always reports"       # epoch 1000, no NEW yet
    assert sent[0]["arb"]["new_keys"] == set()                    # persistence holds
    sent.clear()
    await run_arb_scan(store, scout, policy, notify)              # same epoch: skipped
    assert sent == []
    scout.epoch = 2000
    await run_arb_scan(store, scout, policy, notify)
    assert sent and sent[0]["arb"]["new_keys"]                    # 2nd epoch: marked new
    assert sent[0]["arb"]["routes"]                               # full gated list
```

`test_run_arb_scan_force_reports_without_alerting_or_mutating` must be REWRITTEN —
its final `assert sent == []` breaks under always-report. New version (forced run
sends nothing AND leaves policy untouched, proven by the follow-up scan's new_keys):

```python
async def test_run_arb_scan_force_reports_without_alerting_or_mutating():
    sent = []
    async def notify(payload): sent.append(payload)
    store = FakeStore({"arb_min_fills": "100", "arb_min_notional_ex": "100"})
    scout, policy = FakeScout(), AlertPolicy()
    routes, dev, league = await run_arb_scan(store, scout, policy, notify, force=True)
    assert routes and sent == []                    # forced: reports, never notifies
    await run_arb_scan(store, scout, policy, notify)
    assert sent and sent[0]["arb"]["new_keys"] == set()   # policy saw epoch 1000 as ITS first
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_dispatch.py tests/test_arbitrage_job.py -v`
Expected: dispatch tests FAIL with ImportError; the replaced arb test FAILS (old payload shape).

- [ ] **Step 3: Implement**

Append to `poe2bot/dashboard.py`:

```python
import time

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
                self._arb_scanned_ts, set(a.get("new_keys") or ())))
        elif "health" in payload:
            await self._store.set_setting("last_health",
                                          f"{int(self._now())}:{payload['health']}")
            await self.refresh_status()
        elif "status" in payload:
            await self.refresh_status(**payload["status"])
```

`poe2bot/arbitrage/job.py` — replace the tail of `run_arb_scan` (from `to_alert = policy.update(...)`):

```python
    to_alert = policy.update(epoch, routes)
    await notify({"arb": {"routes": routes, "new_keys": {r.key for r in to_alert},
                          "anchor_dev": anchor_dev, "league": league,
                          "epoch_ts": epoch}})
    return routes, anchor_dev, league
```

(Docstring: scheduled runs now report every completed scan; the policy output only
feeds the 🆕 marker.)

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_dashboard_dispatch.py tests/test_arbitrage_job.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add poe2bot/dashboard.py poe2bot/arbitrage/job.py tests/test_dashboard_dispatch.py tests/test_arbitrage_job.py
git commit -m "feat: dashboard dispatcher; arb reports every completed scan"
```

---

### Task 5: wiring, commands, README, smoke

**Files:**
- Modify: `poe2bot/main.py` (Dashboard + Dispatcher replace `build_notifier`; status refresh after polls/arb)
- Modify: `poe2bot/bot.py` (`/dashboard` command; `/setchannel` re-anchors; `build_bot` gains `dashboard=None`)
- Modify: `README.md`
- Test: `tests/test_bot_commands.py` (append validator test); full suite

**Interfaces:**
- Consumes: everything above.
- Produces: `/dashboard [window_hours]`; silent-dashboard runtime.

- [ ] **Step 1: Write the failing validator test**

```python
# append to tests/test_bot_commands.py
from poe2bot.bot import _valid_window_hours


def test_window_hours_range():
    assert _valid_window_hours(1) and _valid_window_hours(6) and _valid_window_hours(48)
    assert not _valid_window_hours(0) and not _valid_window_hours(49)
```

Run: `.venv/bin/python -m pytest tests/test_bot_commands.py -v -k window` → FAIL (ImportError).

- [ ] **Step 2: Implement bot.py**

Module level: `def _valid_window_hours(v: int) -> bool: return 1 <= v <= 48`

`build_bot` signature gains `dashboard=None` (after `scheduler=None`). Commands:

```python
    @bot.tree.command(name="dashboard",
                      description="Refresh the dashboard, or set its rolling window")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(window_hours="Price sections show alerts from the last N hours (1–48)")
    async def dashboard_cmd(interaction: discord.Interaction,
                            window_hours: int | None = None):
        if dashboard is None:
            await interaction.response.send_message(
                "⚠️ Dashboard isn't wired in this process.", ephemeral=True)
            return
        if window_hours is not None and not _valid_window_hours(window_hours):
            await interaction.response.send_message(
                "⚠️ window_hours must be 1–48.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        if window_hours is not None:
            await store.set_setting("dash_window_hours", str(window_hours))
        await dashboard.refresh_all()
        await interaction.followup.send(
            f"✅ Dashboard refreshed"
            + (f" · window set to {window_hours}h" if window_hours is not None else ""),
            ephemeral=True)
```

`setchannel_cmd` — after `set_alert_channel_logic`, re-anchor:

```python
    async def setchannel_cmd(interaction: discord.Interaction):
        # re-anchoring makes ~12 REST calls — ack first (3s limit), then follow up
        await interaction.response.defer()
        msg = await set_alert_channel_logic(store, interaction.channel_id)
        if dashboard is not None:
            await dashboard.move_to(interaction.channel_id)   # Dispatcher.move_to delegate
            await dashboard.refresh_all()
        await interaction.followup.send(msg)
```

`Dashboard.refresh_all` is new — add to `poe2bot/dashboard.py` `Dispatcher`? No: it
needs the render pipeline, so it lives on **Dispatcher** but the command receives the
dispatcher. Resolution: the `dashboard=` param passed to `build_bot` IS the
`Dispatcher`, which gains:

```python
    async def refresh_all(self) -> None:
        await self._render_price("drops")
        await self._render_price("increases")
        await self.refresh_status()
        # arb section refreshes on its next scan; render a placeholder only if absent
        if not await self._store.get_setting("dash_msg_arb"):
            await self._dash.update("arb", render_arb_section(
                [], 0.0, await self._store.get_active_league() or "?",
                int(self._now()), set()))
```

(Add `refresh_all` in this task with a dispatch test: calling it updates drops,
increases, status, and arb-placeholder when no arb anchor exists.)

```python
# append to tests/test_dashboard_dispatch.py
async def test_refresh_all_updates_price_status_and_arb_placeholder():
    dash = FakeDash()
    disp = Dispatcher(dash, FakeStore({"league": "L"}), now_fn=lambda: 1000)
    await disp.refresh_all()
    assert {s for s, _ in dash.updates} == {"drops", "increases", "status", "arb"}
```

- [ ] **Step 3: Wire main.py**

Replace `build_notifier` usage (keep the function deleted or unused — DELETE it and its
imports of `to_embed/to_digest_embed/overflow_line/to_arb_embed` if now unused;
`to_arb_embed` stays imported in bot.py for `/arb-now`):

```python
    from .dashboard import Dashboard, Dispatcher   # top-level imports

    # in amain, before build_bot:
    dash = Dashboard(None, store, settings.alert_channel_id)   # bot set just after
    dispatcher = Dispatcher(dash, store)
    notify = dispatcher.handle

    bot = build_bot(store, league_service, item_service, settings, run_poll,
                    filter_client=filter_client, scout_client=client,
                    arb_now=lambda: run_arb(force=True), scheduler=scheduler,
                    dashboard=dispatcher)
    dash.attach_bot(bot)   # synchronously, immediately after build_bot — no await between
```

(`notify` is now assigned BEFORE build_bot — the `run_poll` closure still resolves it
at call time; nothing else changes. Delete the old `notify = build_notifier(...)` line.)

The status refresh lives INSIDE `run_poll` so all three poll paths (scheduled job,
on_ready startup poll, `/pollnow`) are covered by one mechanism:

```python
    async def run_poll() -> int:
        async with poll_lock:
            n = await poll_once(store, client, cfg, int(time.time()), breaker, notify)
        await dispatcher.refresh_status(
            fired=n, last_poll_ts=int(time.time()),
            breaker=("open" if breaker.is_open else "ok"), arb_failures=arb_failures)
        return n
```

(`CircuitBreaker.is_open` is the existing public property — `poe2bot/health.py:12`.
`arb_failures` must therefore be declared before `run_poll`; `poll_job` shrinks to
`await run_poll()` + dead-man ping. Also persist the poll ts if scheduler.py doesn't
already: it does — `set_setting("last_poll_ts", ...)` at scheduler.py:114.)

`arb_job` additionally refreshes Status after each run (spec: Status updates on every
poll AND every arb scan), keeping its existing health-notify failure path:

```python
    async def arb_job():
        nonlocal arb_failures
        try:
            await run_arb()
            arb_failures = 0
        except Exception as e:
            arb_failures += 1
            log.warning("arb scan failed (%d consecutive): %s", arb_failures, e)
            if arb_failures % 3 == 0:
                await notify({"health": f"arb scan failing ({arb_failures} consecutive): {e}"})
        await dispatcher.refresh_status(breaker=("open" if breaker.is_open else "ok"),
                                        arb_failures=arb_failures)
```

- [ ] **Step 4: README**

Replace the alerts sentence in the Run section: alerts now live in a four-message
pinned dashboard (Drops / Increases / Arbitrage / Status) that the bot edits in place —
set the channel with `/setchannel`, tune the rolling window with `/dashboard`.

- [ ] **Step 5: Full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all PASS. Known caller to update: `tests/test_alerts.py:68`
`test_notifier_routes_digests_and_overflow` imports `build_notifier` — REWRITE it
against `Dispatcher` (digest payload routes to the right section, overflow touches
both price sections) using the fakes from `tests/test_dashboard_dispatch.py`, then
delete `build_notifier` from main.py along with any now-unused imports
(`to_digest_embed`/`overflow_line`/`to_embed` if nothing else uses them;
`to_arb_embed` stays — `/arb-now` uses it).

- [ ] **Step 6: Smoke (offline)**

```bash
.venv/bin/python - <<'EOF'
import asyncio
from tests.test_dashboard_anchors import FakeBot, FakeChannel, FakeStore as AStore
from tests.test_dashboard_dispatch import FakeStore as DStore
from poe2bot.dashboard import Dashboard, Dispatcher

async def main():
    ch = FakeChannel(1)
    dash = Dashboard(FakeBot({1: ch}), AStore({"alert_channel_id": "1"}), None)
    disp = Dispatcher(dash, DStore({"league": "Smoke"}))
    await disp.refresh_all()
    await disp.handle({"arb": {"routes": [], "new_keys": set(), "anchor_dev": 5.0,
                               "league": "Smoke", "epoch_ts": 1}})
    print("messages:", len(ch.sent), "| pinned:", sum(m.pinned for m in ch.sent))
    await disp.refresh_all()
    print("after 2nd refresh still:", len(ch.sent), "messages (edits:",
          sum(len(m.edits) for m in ch.sent), ")")
asyncio.run(main())
EOF
```

Expected: 4 messages, 4 pinned; second refresh adds 0 messages, only edits. Real-channel
smoke happens at deploy (documented in the report as a deploy step, not a gate).

- [ ] **Step 7: Commit**

```bash
git add poe2bot/main.py poe2bot/bot.py poe2bot/dashboard.py README.md tests/
git commit -m "feat: silent dashboard replaces alert messages"
```
