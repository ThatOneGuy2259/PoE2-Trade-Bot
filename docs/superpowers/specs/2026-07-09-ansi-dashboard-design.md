# ANSI Dashboard Restyle — Design

**Date:** 2026-07-09
**Status:** Draft (user picked style D — ANSI color tables — from four mocked options;
decisions: Status section stays markdown text with live timestamps; tables live in
plain content messages, not embeds)

## Problem

The four pinned dashboard messages render every alert as one crammed embed line
(`**Divine Orb**  -38.2% · 341c ⚠ · wfs 6.1 · <t:…:R>`). The user dislikes the look.
Chosen fix: monospace ANSI code blocks — real red/green numbers, hard column
alignment — with a markdown header above and a small `-#` subtext footer below,
sent as plain message content instead of embeds.

## Known trade-offs (accepted by user)

- ANSI colors render on Discord desktop/web only; mobile shows plain white
  monospace — alignment survives, color does not.
- Discord timestamps (`<t:…:R>`) do not render inside code blocks. Per-row ages
  become static strings ("2h") computed at render time; every section keeps a
  **live** `updated <t:…:R>` timestamp in the subtext footer *outside* the block,
  and the Status section keeps all its live timestamps (a stale "last poll" is the
  primary health alarm).
- Plain message content caps at 2000 chars (embeds allowed 4096) and ANSI escape
  sequences count toward it. Renderers must budget rows against the cap.

## What changes

All in `poe2bot/dashboard.py` plus the two call sites (`bot.py` `/arb-now`,
tests). The Dispatcher, payload shapes, store, and scheduler are untouched.

### 1. Renderers return `str`, not `discord.Embed`

`render_price_section`, `render_arb_section`, `render_status` all return plain
message content — pure string functions, no discord objects (simpler tests).
(`import discord` stays in dashboard.py: the `Dashboard` class still catches
`discord.NotFound`/`Forbidden`/`HTTPException`.)

Shared helpers in dashboard.py:

- `_ansi(code: str, s: str) -> str` — wraps `s` in `\x1b[<code>m … \x1b[0m`.
  Palette: `31` red (drops), `32` green (gains/profit), `30` dim gray
  (headers/detail), `33` yellow (⚠ replacement `!`), `1` bold.
- `_age(now_ts, src_ts) -> str` — compact static age: `<60s → "now"`, `"45m"`,
  `"2h"`, `"3d"`.
- `_fit(name: str, width: int) -> str` — pad/truncate with `…`.

### 2. Price sections (📉 Drops / 📈 Increases)

````
## 📉 Drops
```ansi
ITEM              MOVE    PRICE  WFS  AGE
Divine Orb       -38.2%    341c  6.1   2h !
Omen of Erasure  -24.9%v    18c  3.2   5h
```
-# ! thin market · v volume dry-up · last 6h · updated <t:…:R>
````

- Columns: ITEM (17, `_fit`), MOVE (7, right-aligned, red in drops / green in
  increases, `v` suffix for DEMAND_COLLAPSE), PRICE (7, right-aligned, `?` when
  NULL — keep the existing NULL-tolerant behavior), WFS (4, blank when falsy),
  AGE (4), `!` flag (yellow) when `liq_tier == 0`.
- Header row dim gray. Empty window renders the header line plus a gray
  `nothing in the last {window_h}h` row.
- `+N more in window` (gray, inside the block) when rows exceed the cap;
  overflow ("N suppressed by top-K cap") moves to the subtext footer.
- **Row budget:** build lines, then drop trailing rows (incrementing the
  `+N more` count) until total content ≤ 1900 chars — never slice mid-escape.
  `_MAX_ROWS = 20` stays as the outer bound.
- `mode` ("chaos"/"exalt") keeps working: PRICE column unit follows it.

### 3. Arbitrage section

Fixed columns don't fit multi-hop paths; per-route two-line layout inside one
ANSI block:

````
## 💱 Arbitrage
```ansi
+31.4%  Divine → Omen of Erasure → Chaos   NEW
        @0.021 4.1k fills · @61.2 2.3k fills
```
-# league Rise of the Abyssal · noise ±2.0% · scanned <t:…:R> · executed-rate estimates — you must post & get filled; gold fee excluded
````

- Profit green bold; path white (pretty `names` map as today, ApiId fallback);
  leg detail line dim gray; `NEW` tag green (replaces 🆕 — emoji render fine in
  code blocks but colors don't apply to them; a colored tag reads better).
- Top 5 routes as today. No-routes case: single gray line
  `no routes ≥ gate · noise ±X.X%` inside the block.
- The former embed-footer disclaimer moves into the `-#` subtext line.
- `scanned <t:…:R>` lives in the subtext (stays live).

### 4. Status section

Markdown only, no code block: `## 🩺 Status` followed by the existing lines
unchanged (live `<t:…:R>` timestamps intact), rendered as message content.
The pin/health warnings keep their current wording.

### 5. Dashboard + call sites

- `Dashboard.update(section, content: str)` — `msg.edit(content=content,
  embed=None)` and `channel.send(content=content)`. Passing `embed=None` on
  edit is the migration path: the first post-deploy update strips each pinned
  message's old embed in place — no anchor churn, pins survive.
- `/arb-now` reply reuses `render_arb_section` output as its reply content;
  `to_arb_embed` in bot.py is deleted (single rendering path).
- `/dashboard` command unchanged (it just triggers `refresh_all`).

## Testing

Existing renderer/Dashboard/Dispatcher tests convert from embed assertions to
string assertions (mostly simpler). New coverage: `_age` boundaries, `_fit`
truncation, ANSI wrapping, the 1900-char row budget (long synthetic names ×
many rows), NULL price/pct rows, DEMAND_COLLAPSE `v` suffix, empty-window and
no-routes cases, `edit(content=…, embed=None)` migration call, `/arb-now`
content reply. Offline dashboard smoke re-run at the end; suite green at every
task boundary.

## Out of scope

Status-as-ANSI, embeds, Components V2 (documented as the runner-up option),
any Dispatcher/store/scheduler change, `/topmovers` and other command embeds.
