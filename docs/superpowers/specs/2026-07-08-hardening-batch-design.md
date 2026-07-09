# Hardening Batch + Fast Filter Pricing + Sounds Split — Design

**Date:** 2026-07-08
**Status:** Approved (user greenlit items 1–13 from the three-lens review, added item 14;
decisions: delete /sethealthchannel; store-backed prices with fresh flag)
**Execution note:** unattended run — plan requires independent review before execution.

## Items

### Bugs (from robustness review, all verified against code)

1. **League-rollover desync.** `scheduler.py` activates a league only when
   `get_league_started_at() == 0`; `/setleague` writes only the `league` setting.
   Result: `active_league` can stay stuck on an old league, silently steering the
   arb scanner (`arbitrage/job.py` league resolution) and dashboard labels.
   Fix: make the poll's league upsert+activate unconditional and idempotent every
   successful poll (same values → no-op UPDATE).

2. **`alert_log` unbounded + unindexed.** Rows written for fired AND suppressed
   alerts every poll; `prune()` covers only `obs`; `recent_fired_alerts` full-scans
   with a temp b-tree sort up to 4×/poll (EXPLAIN-verified). Fix: index
   `(fired, src_ts)` (in `_SCHEMA` + `CREATE INDEX IF NOT EXISTS` covers existing
   DBs) and extend `prune()` to delete alert_log rows older than the same
   `raw_keep_days` cutoff.

3. **Missing-Epoch silent freeze.** `arbitrage/job.py`: `snap.get("Epoch", 0)` —
   if poe2scout drops the field, every scan epoch-skips forever (0 == 0) with no
   error, and `arb_failures` resets each cycle. Fix: missing/zero Epoch raises
   `ArbScanError("exchange snapshot has no Epoch — poe2scout API change?")` so it
   becomes a counted failure surfacing on the Status section.

### Performance (measured by the perf review)

4. **SQLite pragmas + redundant index.** `Store.open` gains
   `PRAGMA journal_mode=WAL` and `PRAGMA synchronous=NORMAL` (~20× cheaper commits,
   measured; no semantic change). Drop `ix_obs_item_ts` — EXPLAIN-verified 100%
   redundant with the `(item_id, src_ts)` primary key's autoindex: remove from
   `_SCHEMA` and `DROP INDEX IF EXISTS` in `_migrate` for existing DBs.

### Quick wins

5. **`/arb-now` gains `@app_commands.default_permissions(manage_guild=True)`** —
   the only command missing it.

6. **Pretty currency names in arb output.** Names come from the bot's own `obs`
   table (poe2scout `Text`), NOT the pairs payload (has no Text — verified).
   New `Store.item_names(league_id) -> dict[item_id, name]`; the arb job passes the
   map through the payload; `render_arb_section` and `to_arb_embed` display
   `names.get(api_id, api_id)`. Missing names fall back to ApiId (e.g. before the
   first poll).

7. **Low-liquidity marker on dashboard price rows.** `liq_tier` is already in the
   row dicts; render ` ⚠` after the price segment when `liq_tier == 0` (LOW),
   matching the old digest's low-confidence convention.

8. **Courtesy delay on exchange fetches.** `get_exchange_snapshot` and
   `get_exchange_pairs` gain the same `await asyncio.sleep(self._req_delay_s)`
   prefix as `_paginate_by_category`.

9. **Delete `/sethealthchannel`** (user decision). Remove the command, the
   `set_health_channel_logic` function, the `health_channel_id` line from
   `/status`'s `status_text`, the `HEALTH_CHANNEL_ID` fallback resolution in
   config/settings if now unused, and DEPLOY.md/README references. Health lives in
   the 🩺 Status dashboard section only.

### Functional upgrades

10. **`/filter-price` + `/filter-price-meme` store-backed pricing with `fresh` flag**
    (user decision). Default: prices from the bot's latest observations (≤ one poll
    interval stale) — command becomes near-instant with zero API load. Optional
    `fresh: bool = False` command arg forces the existing live sweep.
    - New `pricing.priced_items_from_store(store) -> tuple[str, list[PricedItem], int]`
      (same return shape; third element = 0 failed categories, or a count of
      families that had no data).
    - Currency-family: `obs.name` == BaseType exactly — direct.
    - **Uniques gap:** `obs` does not store the base type (`Type`); `normalize_uniques`
      discards it. Fix: nullable `obs.base_type TEXT` column (`_SCHEMA` +
      `_migrate` ADD COLUMN), `normalize_uniques` writes `it.get("Type")`,
      `Observation` gains `base_type: str | None = None`. Store-backed uniques
      pricing uses rows where `base_type` is present (max chaos per base, `via` =
      unique name as today); until one post-deploy poll has run, uniques may be
      absent from store-backed results — acceptable (currency dominates the un-hide
      list; `fresh:true` covers the gap; embed notes "uniques pending first poll"
      only when zero uniques rows exist).
    - Chaos conversion from the league table's stored `divine_exalt` /
      `chaos_divine` (written every poll) — no meta fetch.
    - League: active league; store path errors with the `/setleague` hint when no
      data exists.

11. **Persist + use WFS.** `alert_log` gains nullable `wfs REAL` (migration);
    `record_alert` writes `event.wfs`; `recent_fired_alerts` returns it; dashboard
    price rows append `· wfs {v:.1f}` when present. Detector's cross-class Top-K
    ordering switches its sort key from raw `severity` (documented unit-mixing bug
    in PHASE2-FOLLOWUPS.md) to `wfs` — behavior change: Top-K selection/ordering
    becomes unit-consistent across price and demand events.

12. **Poll bookkeeping before notify.** In `poll_once`, move
    `set_setting("last_poll_ts", ...)` and `breaker.record_success()` ahead of the
    digest/overflow notify calls, and wrap the notify calls in try/except-log — a
    Discord hiccup must not masquerade as a source outage.

13. **DEPLOY.md refresh.** Current command list (all 14 commands), dashboard
    behavior (four pinned edited-in-place messages; first-run `/dashboard` tip),
    `DEAD_MAN_URL` in the env table, remove `/sethealthchannel`.

14. **Sounds split (new user requirement).** `/filter-fub-meme` and
    `/filter-price-meme` attach ONLY the `.filter` file; their reply text/embed adds
    a line: `🔊 sounds are a one-time install — run /filter-sounds to get them`.
    New `/filter-sounds` command (no args, no permissions gate) replies with the
    `GoatSounds-mp3s.zip` attachment and the install path note
    (`Documents/My Games/Path of Exile 2/`). `/filter-price` (no sounds) unchanged.

## Testing

Every item lands with tests in the existing suites' style: store migrations against
pre-existing-schema temp DBs (items 2, 4, 10, 11); scheduler league/bookkeeping via
its existing fakes (1, 12); ArbScanError on missing Epoch (3); renderer marker/name
tests (6, 7, 11); pricing-from-store unit tests incl. uniques-absent fallback and
fresh-flag routing (10); command surface checks (5, 9, 14). Full suite green at every
task boundary; offline dashboard smoke re-run at the end.

## Out of scope (explicitly)

Parallel poll fetches, detect() single-transaction batching (durability trade-off),
StockValue capacity estimates, auto-regen reminders, per-guild min_chaos default,
trade-site deep links.
