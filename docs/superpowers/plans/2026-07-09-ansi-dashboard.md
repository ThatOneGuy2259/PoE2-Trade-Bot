# ANSI Dashboard Restyle Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the four pinned dashboard embeds with plain messages: `##` markdown header + ANSI color-coded monospace table + `-#` subtext footer (Status section stays markdown with live timestamps).

**Architecture:** All renderers in `poe2bot/dashboard.py` flip from returning `discord.Embed` to returning `str` message content. `Dashboard.update` sends/edits `content=` and passes `embed=None` on edit so the first post-deploy update strips the old embeds in place (pins and anchors survive). `/arb-now` reuses `render_arb_section`, and `to_arb_embed` in `arbitrage/job.py` is deleted. Dispatcher, payload shapes, store, scheduler: untouched.

**Tech Stack:** Python 3.11, discord.py 2.7 (only `Message.edit(content=…, embed=None)` semantics matter), pytest + pytest-asyncio (asyncio_mode=auto — async tests need no decorator).

**Spec:** `docs/superpowers/specs/2026-07-09-ansi-dashboard-design.md`

## Global Constraints

- Plain message content caps at **2000 chars** and ANSI escape sequences count toward it. Renderers budget to ≤ **1900**.
- ANSI colors render on Discord desktop/web only; mobile shows plain monospace. Accepted trade-off — never "fix" this by removing ANSI.
- Discord `<t:…:R>` timestamps do NOT render inside code blocks. Live timestamps go only in the `-#` footer or Status lines; in-table ages are static strings.
- ANSI palette (Discord's supported SGR codes): `31` red, `32` green, `30` dim gray, `33` yellow, `1;32` bold green, reset `\x1b[0m`.
- Existing behavior that must survive: NULL-tolerant rows (pre-migration alert_log), `pct_move` is a FRACTION (render `:+.1%`), `_MAX_ROWS = 20`, top-5 arb routes, pretty-names fallback to ApiId.
- Run tests with `.venv/bin/python -m pytest` from the repo root (or plain `pytest` if the venv is active). Full suite currently: 272 passed.
- Commit messages end with `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>`.

---

### Task 1: ANSI string helpers

**Files:**
- Modify: `poe2bot/dashboard.py` (insert after the `fmt_fills` function, ~line 18)
- Test: `tests/test_dashboard_render.py` (append at end)

**Interfaces:**
- Produces: `_ansi(code: str, s: str) -> str`, `_age(now_ts: int, src_ts: int) -> str`, `_fit(s: str | None, width: int) -> str` — module-level functions in `poe2bot.dashboard`, consumed by Tasks 2–3.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_dashboard_render.py`:

```python
from poe2bot.dashboard import _age, _ansi, _fit


def test_ansi_wraps_with_escape_and_reset():
    assert _ansi("31", "-38.2%") == "\x1b[31m-38.2%\x1b[0m"


def test_age_buckets():
    assert _age(1000, 990) == "now"          # < 60s
    assert _age(1000, 1100) == "now"         # clock skew clamps to 0
    assert _age(4000, 1000) == "50m"
    assert _age(10000, 1000) == "2h"
    assert _age(200_000, 1000) == "2d"


def test_fit_pads_and_truncates():
    assert _fit("Divine Orb", 12) == "Divine Orb  "
    assert _fit("Greater Essence of the Infinite", 12) == "Greater Ess…"
    assert len(_fit("Greater Essence of the Infinite", 12)) == 12
    assert _fit(None, 4) == "    "
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_render.py -q -k "ansi or age or fit"`
Expected: FAIL — `ImportError: cannot import name '_age'`

- [ ] **Step 3: Implement the helpers**

In `poe2bot/dashboard.py`, insert after `fmt_fills`:

```python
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_dashboard_render.py -q`
Expected: all pass (old tests untouched, new ones green)

- [ ] **Step 5: Commit**

```bash
git add poe2bot/dashboard.py tests/test_dashboard_render.py
git commit -m "feat: ANSI string helpers for dashboard tables

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 2: Price sections become ANSI tables

**Files:**
- Modify: `poe2bot/dashboard.py` — replace `render_price_section` entirely (currently ~lines 21–51)
- Modify: `tests/test_dashboard_render.py` — replace all `render_price_section` tests
- Modify: `tests/test_dashboard_dispatch.py` — string assertions (lines 7, 30, 46)
- Modify: `tests/test_alerts.py:80` — same `.footer.text` → string fix

**Interfaces:**
- Consumes: `_ansi`, `_age`, `_fit` from Task 1; existing `_PRICE_TITLES`, `_MAX_ROWS`.
- Produces: `render_price_section(rows: list[dict], kind: str, now_ts: int, window_h: int, overflow: int = 0, mode: str = "chaos") -> str` — SAME signature, return type is now `str`. Task 4's `Dashboard.update` treats it as message content.

**Transitional note:** after this task `Dispatcher._render_price` passes a `str` into `Dashboard.update(section, embed)`, which still forwards it as `embed=`. Unit tests stay green (fakes don't type-check); the real bot would break if run mid-branch — that's resolved in Task 4 and is why the branch only deploys after Task 5.

- [ ] **Step 1: Replace the price-section tests**

In `tests/test_dashboard_render.py`, delete these tests: `test_price_section_rows_order_age_and_title`, `test_price_section_caps_at_20_with_more_line_and_overflow_footer`, `test_price_section_empty_state`, `test_price_section_null_row_from_pre_dashboard_schema_renders_without_raising`, `test_price_section_demand_collapse_marks_vol_crash_does_not`, `test_price_row_low_liq_marker_and_wfs`, `test_price_section_pct_move_is_fraction_not_prescaled`. Keep `_row` as-is. Add in their place:

```python
def test_price_section_is_content_with_header_table_and_live_footer():
    t = render_price_section([_row("Divine Orb", -0.082, 5000), _row("Chaos Orb", -0.031, 4000)],
                             "drops", now_ts=6000, window_h=6)
    assert isinstance(t, str) and t.startswith("## 📉 Drops\n```ansi\n")
    assert t.index("Divine Orb") < t.index("Chaos Orb")            # newest first
    assert _ansi("31", "   -8.2%") in t                            # red move, right-aligned to 8
    assert "41.2c" in t
    assert "<t:5000:R>" not in t                                   # no timestamps inside block
    assert "-# " in t and "updated <t:6000:R>" in t                # live footer outside block
    assert t.count("```") == 2
    ex = render_price_section([_row("Divine Orb", -0.082, 5000)], "drops",
                              now_ts=6000, window_h=6, mode="exalt")
    assert "340ex" in ex                                           # display-mode aware


def test_price_section_increases_are_green():
    t = render_price_section([_row("Divine Orb", 0.09, 5000, cls="JUMP")],
                             "increases", now_ts=6000, window_h=6)
    assert t.startswith("## 📈 Increases")
    assert _ansi("32", "   +9.0%") in t


def test_price_section_age_column_is_static():
    t = render_price_section([_row("Divine Orb", -0.082, 5000)], "drops",
                             now_ts=6000 + 7200, window_h=6)
    assert "2h" in t


def test_price_section_caps_at_20_with_more_line_and_overflow_footer():
    rows = [_row(f"Item{i:02d}", -(1.0 + i) / 100, 9000 - i) for i in range(25)]
    t = render_price_section(rows, "drops", now_ts=9000, window_h=6, overflow=7)
    assert "+5 more in window" in t
    assert "7 suppressed by top-K cap" in t.split("-# ")[1]        # footer, outside block
    assert len(t) <= 1900


def test_price_section_row_budget_drops_rows_under_char_cap(monkeypatch):
    import poe2bot.dashboard as dash
    monkeypatch.setattr(dash, "_MAX_ROWS", 60)
    rows = [_row(f"Very Long Item Name {i:02d}", -0.10 - i / 1000, 9000 - i)
            for i in range(60)]
    t = dash.render_price_section(rows, "drops", now_ts=9000, window_h=6)
    assert len(t) <= 1900
    assert "more in window" in t                                   # dropped rows accounted for


def test_price_section_empty_state():
    t = render_price_section([], "increases", now_ts=1, window_h=6)
    assert t.startswith("## 📈 Increases")
    assert "nothing in the last 6h" in t


def test_price_section_null_row_from_pre_dashboard_schema_renders_without_raising():
    row = {"item_id": "some-item-id", "name": None, "cls": "CRASH", "direction": None,
           "pct_move": None, "price_chaos": None, "price_exalt": None,
           "liq_tier": None, "src_ts": 1234}
    t = render_price_section([row], "drops", now_ts=2000, window_h=6)
    assert "some-item-id" in t and "?%" in t


def test_price_section_demand_collapse_marks_v_with_legend_crash_does_not():
    vol_row = _row("Divine Orb", -0.60, 5000, cls="DEMAND_COLLAPSE")
    crash_row = _row("Chaos Orb", -0.60, 4000, cls="CRASH")
    t = render_price_section([vol_row, crash_row], "drops", now_ts=6000, window_h=6)
    assert "-60.0%v" in t and "v volume dry-up" in t.split("-# ")[1]
    crash_line = next(l for l in t.split("\n") if "Chaos Orb" in l)
    assert "-60.0%v" not in crash_line
    t2 = render_price_section([crash_row], "drops", now_ts=6000, window_h=6)
    assert "volume dry-up" not in t2                               # legend only when used


def test_price_row_thin_market_flag_and_wfs_column():
    row = dict(_row("Divine Orb", -0.082, 5000), liq_tier=0, wfs=2.3)
    t = render_price_section([row], "drops", now_ts=6000, window_h=6)
    assert _ansi("33", "!") in t and " 2.3" in t
    assert "! thin market" in t.split("-# ")[1]
    row2 = dict(_row("Divine Orb", -0.082, 5000), liq_tier=2, wfs=None)
    t2 = render_price_section([row2], "drops", now_ts=6000, window_h=6)
    assert _ansi("33", "!") not in t2 and "thin market" not in t2 and "2.3" not in t2


def test_price_section_pct_move_is_fraction_not_prescaled():
    t = render_price_section([_row("Divine Orb", -0.40, 5000)], "drops",
                             now_ts=6000, window_h=6)
    assert "-40.0%" in t
```

Note the import at the top of the file must NOT import `discord` for these — the module keeps its existing `from poe2bot.dashboard import render_arb_section, render_price_section, render_status` line, plus the Task 1 helper import.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_render.py -q`
Expected: new price tests FAIL (renderer still returns an Embed — `AttributeError`/assert failures); arb/status tests still pass.

- [ ] **Step 3: Replace `render_price_section`**

Replace the entire function in `poe2bot/dashboard.py` with:

```python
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
```

Do NOT remove the `import discord` at the top of dashboard.py yet — `render_arb_section`/`render_status` still use it until Task 3.

- [ ] **Step 4: Fix `tests/test_dashboard_dispatch.py` assertions**

Three edits (renderer output is now a str):

```python
    async def update(self, section, content): self.updates.append((section, content))
```

```python
    assert "Divine Orb" in dash.updates[0][1]
```

```python
    assert any("4 suppressed" in c for _, c in dash.updates)
```

(in `FakeDash`, `test_digest_renders_window_section`, and `test_overflow_rerenders_both_price_sections_with_footer` respectively — the overflow one loses its `.footer.text` access.)

Fourth edit, in `tests/test_alerts.py` — `test_notifier_routes_digests_and_overflow` (line 80) drives the real `Dispatcher` into `render_price_section` and asserts on `.footer.text`. Replace:

```python
    assert any("3 suppressed" in (e.footer.text or "") for _, e in overflow_updates)
```

with:

```python
    assert any("3 suppressed" in c for _, c in overflow_updates)
```

(Line 89's `"```" in up.description` in that file is `to_digest_embed` from `alerts.py` — untouched, leave it.)

- [ ] **Step 5: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_dashboard_render.py tests/test_dashboard_dispatch.py -q`
Expected: PASS. Then the full suite: `.venv/bin/python -m pytest -q` — expected all green.

- [ ] **Step 6: Commit**

```bash
git add poe2bot/dashboard.py tests/test_dashboard_render.py tests/test_dashboard_dispatch.py tests/test_alerts.py
git commit -m "feat: price sections render as ANSI tables in plain content

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 3: Arbitrage and Status sections become content strings

**Files:**
- Modify: `poe2bot/dashboard.py` — replace `render_arb_section` and `render_status`; update module docstring; KEEP `import discord` (the `Dashboard` class needs its exception types)
- Modify: `tests/test_dashboard_render.py` — replace arb/status tests
- Modify: `tests/test_dashboard_dispatch.py` — remaining `.description` assertions (lines 55, 65, 73)

**Interfaces:**
- Consumes: `_ansi`, `fmt_fills` from dashboard.py.
- Produces: `render_arb_section(routes, anchor_dev: float, league: str, scanned_ts: int, new_keys: set, names: dict | None = None) -> str` and `render_status(s: dict) -> str` — SAME signatures, `str` returns. Task 5 imports `render_arb_section` into bot.py.

- [ ] **Step 1: Replace the arb/status tests**

In `tests/test_dashboard_render.py`, delete `test_arb_section_routes_new_marker_and_scanned`, `test_arb_section_empty_state`, `test_status_section_fields`, `test_arb_section_pretty_names`. Keep `_route`. Add:

```python
def test_arb_section_routes_profit_new_tag_and_live_scanned_footer():
    r1, r2 = _route("omen-a", 40.0), _route("omen-b", 30.0)
    t = render_arb_section([r1, r2], anchor_dev=7.7, league="L", scanned_ts=777,
                           new_keys={r1.key})
    assert t.startswith("## 💱 Arbitrage\n```ansi\n")
    assert t.index("omen-a") < t.index("omen-b")
    assert t.count(_ansi("1;32", "NEW")) == 1
    assert _ansi("1;32", "+40.0%") in t
    assert "fills" in t
    foot = t.split("-# ")[1]
    assert "±7.7%" in foot and "<t:777:R>" in foot and "gold fee" in foot and "league L" in foot
    assert "<t:777:R>" not in t.split("```")[1]            # not inside the code block


def test_arb_section_empty_state():
    t = render_arb_section([], anchor_dev=12.3, league="L", scanned_ts=42, new_keys=set())
    assert "no routes ≥ gate" in t and "±12.3%" in t and "<t:42:R>" in t


def test_arb_section_caps_at_five_routes():
    t = render_arb_section([_route(f"omen-{i}", 50.0 - i) for i in range(9)],
                           anchor_dev=1.0, league="L", scanned_ts=1, new_keys=set())
    assert "+46.0%" in t          # 5th-best present
    assert "+45.0%" not in t      # 6th-best absent
    assert len(t) <= 1900


def test_arb_section_pretty_names():
    r = _route("omen-a", 40.0)
    t = render_arb_section([r], 7.7, "L", 777, set(),
                           names={"omen-a": "Omen of Alpha", "divine": "Divine Orb"})
    assert "Omen of Alpha" in t and "Divine Orb" in t


def test_status_section_is_markdown_with_live_timestamps():
    t = render_status({"last_poll_ts": 100, "fired": 3, "league": "L", "breaker": "closed",
                       "arb_failures": 0, "last_health": (90, "source_down"),
                       "window_h": 6, "pin_warning": True})
    assert isinstance(t, str) and t.startswith("## 🩺 Status")
    assert "```" not in t                                   # no code block: timestamps stay live
    assert "<t:100:R>" in t and "L" in t and "source_down" in t
    assert "pin" in t.lower()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_render.py -q`
Expected: new arb/status tests FAIL (still Embeds).

- [ ] **Step 3: Replace the renderers and drop the discord import**

Replace both functions in `poe2bot/dashboard.py`:

```python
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
```

Then delete the now-unused `import discord` at the top of `poe2bot/dashboard.py` — the `Dashboard` class still catches `discord.NotFound`/`discord.Forbidden`/`discord.HTTPException`, so KEEP the import if Task 4 hasn't run yet. Check: the class DOES use those exceptions — **keep `import discord`** (module-level docstring's "Embed out" wording should be updated to "content string out").

- [ ] **Step 4: Fix remaining `tests/test_dashboard_dispatch.py` assertions**

```python
    assert "±9.9%" in dash.updates[0][1]
```

```python
    assert "source_down" in dash.updates[-1][1]
```

```python
    assert "<t:999:R>" in dash.updates[0][1]
```

(in `test_arb_payload_renders_arb_section`, `test_health_stores_and_refreshes_status`, `test_status_payload_refreshes_with_overrides`.)

- [ ] **Step 5: Run tests**

Run: `.venv/bin/python -m pytest tests/test_dashboard_render.py tests/test_dashboard_dispatch.py -q` then `.venv/bin/python -m pytest -q`
Expected: dashboard tests PASS; the FULL suite has exactly one class of failure allowed at this boundary: NONE — `test_arbitrage_job.py`'s embed tests import `to_arb_embed` from job.py which is untouched until Task 5, so the full suite must be green.

- [ ] **Step 6: Commit**

```bash
git add poe2bot/dashboard.py tests/test_dashboard_render.py tests/test_dashboard_dispatch.py
git commit -m "feat: arb and status sections render as message content

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 4: Dashboard sends content and strips legacy embeds

**Files:**
- Modify: `poe2bot/dashboard.py` — `Dashboard.update` (~lines 120–143)
- Modify: `tests/test_dashboard_anchors.py` — fakes + assertions

**Interfaces:**
- Consumes: renderer `str` outputs from Tasks 2–3.
- Produces: `Dashboard.update(section: str, content: str) -> None` — edits with `content=content, embed=None`; sends with `content=content`. Dispatcher call sites need no change (positional pass-through).

- [ ] **Step 1: Update the anchor-test fakes and add the migration test**

In `tests/test_dashboard_anchors.py`:

Replace `FakeMsg.edit` and `FakeChannel.send`:

```python
    async def edit(self, *, content, embed=...): self.edits.append((content, embed))
```

```python
    async def send(self, *, content):
        m = FakeMsg(self._next, self); self._next += 1
        self._msgs[m.id] = m; self.sent.append(m)
        return m
```

Replace the module constant and every use:

```python
CONTENT = "## 📉 Drops\n```ansi\nx\n```"
```

(swap `EMBED` → `CONTENT` in all seven tests, including `old.send(embed=EMBED)` → `old.send(content=CONTENT)` in `test_move_to_cleans_old_anchors`.)

Add:

```python
async def test_edit_passes_embed_none_to_strip_legacy_dashboard_embeds():
    ch = FakeChannel(10)
    d = Dashboard(FakeBot({10: ch}), FakeStore({"alert_channel_id": "10"}), None)
    await d.update("drops", CONTENT)
    await d.update("drops", CONTENT)
    assert ch.sent[0].edits == [(CONTENT, None)]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_anchors.py -q`
Expected: FAIL — `Dashboard.update` still calls `send(embed=…)` / `edit(embed=…)` and the fakes now require `content`.

- [ ] **Step 3: Flip `Dashboard.update` to content**

In `poe2bot/dashboard.py`, change the signature and the two calls:

```python
    async def update(self, section: str, content: str) -> None:
```

```python
                        await msg.edit(content=content, embed=None)
```

```python
            msg = await channel.send(content=content)
```

(`embed=None` on edit is the deploy migration: the first update after this ships strips each pinned message's old embed in place — same anchors, same pins, no repost.)

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest tests/test_dashboard_anchors.py -q` then `.venv/bin/python -m pytest -q`
Expected: PASS, full suite green.

- [ ] **Step 5: Commit**

```bash
git add poe2bot/dashboard.py tests/test_dashboard_anchors.py
git commit -m "feat: dashboard anchors carry plain content, edits strip legacy embeds

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 5: /arb-now reuses the renderer; delete to_arb_embed; docs + verification

**Files:**
- Modify: `poe2bot/bot.py` (import at line 22; followup at ~line 704)
- Modify: `poe2bot/arbitrage/job.py` (delete `to_arb_embed`, `_fmt_fills`, `import discord`; docstring)
- Modify: `tests/test_arbitrage_job.py`
- Modify: `DEPLOY.md` (§6 step 4)

**Interfaces:**
- Consumes: `render_arb_section` from Task 3.
- Produces: nothing new — `to_arb_embed` ceases to exist anywhere.

- [ ] **Step 1: Update the arb-job tests first**

In `tests/test_arbitrage_job.py`:

Line 3 import — drop `to_arb_embed`:

```python
from poe2bot.arbitrage.job import DEFAULTS, ArbScanError, load_engine_config, run_arb_scan
```

Delete `test_embed_shows_routes_noise_and_caveats` and `test_embed_caps_at_five_routes` entirely (their coverage moved to `test_dashboard_render.py` in Task 3: `test_arb_section_routes_profit_new_tag_and_live_scanned_footer` asserts the gold-fee caveat and noise; `test_arb_section_caps_at_five_routes` asserts the cap).

Rename and rewrite `test_payload_carries_names_and_embed_uses_them` (keep its body up to the `names` assertion, replace the embed check):

```python
async def test_payload_carries_names_and_renderer_uses_them():
    sent = []
    async def notify(p): sent.append(p)

    store = FakeStore({"arb_min_fills": "100", "arb_min_notional_ex": "100"})
    store.names = {"omen": "Omen of Testing"}          # FakeStore gains item_names
    await run_arb_scan(store, FakeScout(), AlertPolicy(), notify)
    names = sent[0]["arb"]["names"]
    assert names["omen"] == "Omen of Testing"
    from poe2bot.dashboard import render_arb_section
    t = render_arb_section(sent[0]["arb"]["routes"], 1.0, "L", 5, set(), names=names)
    assert "Omen of Testing" in t and "omen →" not in t
```

(The original also defined an unused `_no_notify` inner — drop it.)

- [ ] **Step 2: Run to verify current state fails**

Run: `.venv/bin/python -m pytest tests/test_arbitrage_job.py -q`
Expected: PASS actually — these edits are compatible with job.py both before and after the deletion. That's fine; the failing signal for this task is Step 4's grep.

- [ ] **Step 3: Delete the embed path from job.py and switch bot.py**

`poe2bot/arbitrage/job.py`:
- Delete the `to_arb_embed` function and the `_fmt_fills` helper.
- Delete `import discord`.
- Docstring line 1 becomes: `"""Scheduled premium scan: fetch snapshot -> engine -> policy -> dashboard payload."""`

`poe2bot/bot.py`:
- Line 22 becomes: `from .arbitrage.job import ArbScanError, DEFAULTS as ARB_DEFAULTS`
- Add to the dashboard import area (there is no existing dashboard import; add after line 22): `from .dashboard import render_arb_section`
- The `/arb-now` followup (~line 704) becomes:

```python
        await interaction.followup.send(render_arb_section(
            routes, anchor_dev, league, int(time.time()), set(), names=names))
```

(`time` is already imported in bot.py. `new_keys=set()`: a manual scan tags nothing NEW — the damping policy wasn't consulted. Renderer self-caps under 2000 chars.)

- [ ] **Step 4: Verify the symbol is gone and suite is green**

Run: `grep -rn "to_arb_embed" poe2bot tests` — expected: no matches.
Run: `.venv/bin/python -m pytest -q` — expected: all green (count will be a few below/above 272 net of added/deleted tests; zero failures is the bar).

- [ ] **Step 5: DEPLOY.md note**

In §6 step 4 (the `/dashboard` bullet), append one sentence after "it never posts new standalone alert messages.":

```
Dashboard sections render as monospace ANSI tables — the red/green coloring
shows on Discord desktop and web; mobile shows the same table uncolored.
```

- [ ] **Step 6: Offline visual smoke**

Write `/private/tmp/claude-502/-Users-mccann-development-PoE2-Trade-Bot/f56630f7-3638-4ee8-898a-b8ae2b7d7afc/scratchpad/smoke_ansi.py`:

```python
import re, time
from poe2bot.dashboard import render_arb_section, render_price_section, render_status
from poe2bot.arbitrage.engine import Leg, Route

now = int(time.time())
rows = [
    {"item_id": "divine", "name": "Divine Orb", "cls": "CRASH", "pct_move": -0.382,
     "price_chaos": 341.0, "price_exalt": 340.0, "liq_tier": 0, "src_ts": now - 7200,
     "wfs": 6.1, "direction": "down"},
    {"item_id": "omen", "name": "Omen of Erasure", "cls": "DEMAND_COLLAPSE",
     "pct_move": -0.249, "price_chaos": 18.0, "price_exalt": 0.07, "liq_tier": 2,
     "src_ts": now - 18000, "wfs": 3.2, "direction": "down"},
    {"item_id": "old", "name": None, "cls": "CRASH", "pct_move": None,
     "price_chaos": None, "price_exalt": None, "liq_tier": None, "src_ts": now - 3600,
     "wfs": None, "direction": None},
]
route = Route(legs=(Leg("divine", "omen", 0.021, 4100), Leg("omen", "chaos", 61.2, 2300),
                    Leg("chaos", "divine", 0.00013, 90000)), profit_pct=31.4)
outs = [
    render_price_section(rows, "drops", now, 6, overflow=2),
    render_price_section([dict(r, pct_move=0.1, cls="JUMP") for r in rows[:1]],
                         "increases", now, 6),
    render_arb_section([route], 2.0, "Rise of the Abyssal", now, {route.key},
                       names={"divine": "Divine", "omen": "Omen of Erasure", "chaos": "Chaos"}),
    render_status({"last_poll_ts": now - 240, "fired": 3, "league": "Rise of the Abyssal",
                   "breaker": "ok", "arb_failures": 0, "window_h": 6,
                   "pin_warning": False, "arb_scanned_ts": now - 700, "last_health": None}),
]
for t in outs:
    assert len(t) <= 2000, f"content over cap: {len(t)}"
    assert len(re.findall(r"\x1b\[(?!0m)[0-9;]+m", t)) == t.count("\x1b[0m"), "unbalanced ANSI"
    print(t, "\n" + "=" * 60)
```

Run: `.venv/bin/python /private/tmp/claude-502/-Users-mccann-development-PoE2-Trade-Bot/f56630f7-3638-4ee8-898a-b8ae2b7d7afc/scratchpad/smoke_ansi.py`
Expected: four sections print with visible red/green/gray coloring in the terminal (the terminal interprets the same SGR codes Discord does), every open code has a matching reset, all under 2000 chars. Eyeball the column alignment on the drops table.

- [ ] **Step 7: Commit**

```bash
git add poe2bot/bot.py poe2bot/arbitrage/job.py tests/test_arbitrage_job.py DEPLOY.md
git commit -m "feat: /arb-now reuses ANSI arb renderer, retire to_arb_embed

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```
