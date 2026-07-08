# Dashboard Messages — Design

**Date:** 2026-07-08
**Status:** Approved (user, 2026-07-08)
**Branch note:** builds on `exchange-premium-alerts` (unmerged at time of writing) —
the Arbitrage section renders that feature's routes. Stack the implementation branch
on it.

## Goal

Replace append-only alert messages with four persistent, silently-edited dashboard
messages in the alert channel: **📉 Drops**, **📈 Increases**, **💱 Arbitrage**,
**🩺 Status**. The bot never posts new alert messages; it edits the same four
anchors in place. Nobody is pinged, ever (user-accepted trade-off: Discord edits
don't notify).

## Decisions (user-confirmed)

- Fully silent — no event pings of any kind.
- Four sections including Status (health warnings move INTO the dashboard; no stray
  messages remain).
- Price sections show a **rolling window** (default 6h, configurable 1–48h) of fired
  alerts, newest first, each row aged.
- Anchors live in the existing alert channel, pinned; `/setchannel` re-anchors.

## Message & section layout

Four separate messages (one embed each), NOT one multi-embed message: Discord caps a
single message's combined embed text at 6,000 chars; separate messages give each
section its own budget and independent edit cadence.

- **Drops:** fired `CRASH` and `DEMAND_COLLAPSE` events in the window. Row:
  `Divine Orb  −8.2% · 41.2ex · 2h ago` (name, pct move with sign, current chaos or
  exalt price per existing display mode, relative age). Newest first, max 20 rows,
  then `+N more in window`. Empty state: `nothing in the last 6h`.
- **Increases:** same for `JUMP` events.
- **Arbitrage:** the latest scan, always — top-5 routes (reuse `to_arb_embed`
  content/formatting inside the section renderer) or
  `no routes ≥ gate · model noise ±N% · scanned <t:R>`. Routes that are new since
  the previous scan (per the existing AlertPolicy output) get a `🆕` marker; the
  damping policy no longer gates *visibility* (dashboard shows all current gated
  routes), only the marker.
- **Status:** last poll time + counts (`<t:...:R>` Discord relative timestamps),
  active league, circuit-breaker state, arb-scan consecutive-failure count, last
  health warning text (if any in the last 24h), dashboard window setting. Updated
  every poll AND every arb scan — a stale timestamp is itself the alarm.

All timestamps use Discord `<t:unix:R>` so they self-age without edits.

## Data flow

`build_notifier` is replaced by a `Dashboard` dispatcher. Payload handling:

- `{"digest": events, "kind": jumps|crashes}` → events are ALREADY persisted by the
  scheduler via `store.record_alert`; the dashboard re-renders the affected section
  from the DB window query. Requires extending `alert_log` (see Schema).
- `{"overflow": n}` → folded into the just-rendered section's footer
  (`+N suppressed by top-K cap this poll`), not a separate message.
- `{"arb": {routes, anchor_dev, league}}` → render Arbitrage section. Additionally
  the arb job now ALWAYS updates the section each completed scan (including
  no-routes and epoch-skip cycles: epoch-skip updates only the `scanned` timestamp
  via Status; a full scan rewrites the section).
- `{"health": msg}` → Status section (stored as `last_health` setting with ts).
- Legacy single-event payload → treated as a 1-event digest (compat path kept).

Status is also refreshed at the end of every poll cycle regardless of alerts.

## Schema change (migration via the existing `_migrate` ADD COLUMN pattern)

`alert_log` gains nullable render columns: `name TEXT`, `pct_move REAL`,
`price_chaos REAL`, `price_exalt REAL`, `liq_tier INTEGER`. `record_alert` writes
them from `AlertEvent`. Window query:
`SELECT ... WHERE fired=1 AND src_ts >= cutoff AND cls IN (...) ORDER BY src_ts
DESC`. Pre-migration rows have NULL name → rendered as item_id (they age out of the
window within hours anyway). New `Store.recent_fired_alerts(kinds, since_ts) ->
list[Row]` accessor.

## Anchor management (`Dashboard` class)

- Settings keys `dash_msg_drops|increases|arb|status` store `"{channel_id}:{message_id}"`.
- `update(section, embed)`: resolve alert channel (live, same fallback as today) →
  if stored anchor matches the current channel, fetch + edit; on `NotFound` (deleted)
  or channel mismatch, send a fresh message, best-effort `pin()` (catch `Forbidden`
  — works unpinned; note in Status), store the new anchor.
- All updates serialized through one `asyncio.Lock` (poll job, arb job, and commands
  can't race anchor creation).
- No alert channel configured → skip silently (same as today's notifier).
- Rate limits: ≤4 edits per poll cycle — far under Discord's per-channel edit limits.

## Commands

- `/setchannel` (existing) additionally re-anchors: after storing the new channel id,
  post all four sections there fresh (and best-effort unpin+delete the old anchors).
- `/dashboard [window_hours]` (new, manage-guild): no args → force re-post/refresh
  all four anchors (recovery); with arg → validate 1–48, persist
  `dash_window_hours`, re-render price sections.

## Removed behavior

- Digest/overflow/arb/health messages as separate posts — all gone.
- `alerts.to_digest_embed` / `overflow_line` remain (renderers may reuse), but the
  notifier no longer sends them as standalone messages.

## Testing

- Renderers pure-tested: row format, window filtering + ordering, 20-row cap +
  overflow line, empty states, `<t:R>` timestamp fields, 6k-char safety.
- `Dashboard.update` with fake channel/message doubles: edit path; deleted-message
  recovery; channel-move recovery; pin Forbidden fallback; lock serialization
  (two concurrent updates, one anchor creation).
- `recent_fired_alerts` query against a temp SQLite store incl. migration from a
  pre-existing DB missing the new columns.
- Notifier-replacement integration: each payload kind routes to the right section
  with fakes.
- Live smoke: `--once`-style manual run against a test channel confirming four
  pinned messages appear and a second run edits rather than reposts.

## Open follow-ups (deferred)

- Optional event pings layered back on top (user chose fully silent for v1).
- Per-section channels.
- Pretty currency names in arb rows (inherited follow-up).
