# Hardening Batch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship spec items 1–14: three verified bugs (league desync, unbounded alert_log, Epoch freeze), SQLite performance pragmas, five quick wins, store-backed instant `/filter-price`, persisted WFS with unit-consistent Top-K, poll bookkeeping order, sounds split into `/filter-sounds`, and a DEPLOY.md refresh.

**Architecture:** No new modules. Store gains migrations (obs.base_type, alert_log.wfs, alert_log index, index drop) + two accessors; scheduler/normalize thread base_type and fix league/bookkeeping; detector sorts by WFS; arb job hard-fails on missing Epoch and carries a display-name map; dashboard renders names/⚠/wfs; pricing gains a store-backed path; bot.py adjusts command surface.

**Tech Stack:** Python 3.11, discord.py 2.x, aiosqlite, pytest (`asyncio_mode = "auto"`).

**Spec:** `docs/superpowers/specs/2026-07-08-hardening-batch-design.md` (items referenced by number below).

## Global Constraints

- Every schema change works on BOTH fresh DBs (`_SCHEMA`) and existing DBs (`_migrate`, idempotent — the detector_state/alert_log ADD COLUMN pattern already in store.py).
- No live-network tests. Existing fake patterns reused.
- Behavior changes limited to spec items: Top-K ordering switches to WFS (item 11, deliberate); meme filter commands stop attaching the sounds zip (item 14, deliberate). Everything else is invariant-preserving.
- Run tests `.venv/bin/python -m pytest <path> -v`; full suite green at every task boundary. Commits end with the repo's `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>` trailer.

---

### Task 1: Store — pragmas, indexes, columns, accessors (items 2, 4, 6, 10, 11)

**Files:**
- Modify: `poe2bot/store.py`
- Test: `tests/test_store.py` (append)

**Interfaces:**
- Consumes: existing Store/`_migrate`.
- Produces (later tasks rely on): `Observation.base_type` persisted via `insert_observation`; `record_alert` persists `event.wfs`; `recent_fired_alerts` rows gain `wfs` and `base_type` is NOT part of that query; `async item_names(league_id: str) -> dict[str, str]` (latest name per item_id — reuse `list_items`'s grouped-latest query shape); `async latest_prices(league_id: str) -> list[dict]` rows `{item_id, name, base_type, category, is_currency_pair, price_exalt, src_ts}` — one row per item at its max src_ts.

- [ ] **Step 1: Write the failing tests**

```python
# append to tests/test_store.py
async def test_wal_mode_and_no_redundant_obs_index(tmp_path):
    store = await Store.open(str(tmp_path / "t.db"))
    cur = await store._db.execute("PRAGMA journal_mode")
    assert (await cur.fetchone())[0].lower() == "wal"
    cur = await store._db.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='obs'")
    names = {r[0] for r in await cur.fetchall()}
    assert "ix_obs_item_ts" not in names
    cur = await store._db.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='alert_log'")
    assert "ix_alert_log_fired_ts" in {r[0] for r in await cur.fetchall()}
    await store.close()


async def test_migrate_drops_old_obs_index_and_adds_alert_index(tmp_path):
    import aiosqlite
    path = str(tmp_path / "old.db")
    async with aiosqlite.connect(path) as db:
        await db.execute("CREATE TABLE obs (item_id TEXT, src_ts INTEGER, name TEXT,"
                         " PRIMARY KEY (item_id, src_ts))")
        await db.execute("CREATE INDEX ix_obs_item_ts ON obs(item_id, src_ts)")
        await db.execute(
            "CREATE TABLE alert_log (alert_id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "item_id TEXT, src_ts INTEGER, cls TEXT, direction TEXT, magnitude REAL,"
            "baseline REAL, current REAL, severity REAL, fired INTEGER,"
            "suppressed_reason TEXT)")
        await db.commit()
    store = await Store.open(path)   # migrates: drop old index, add new, add columns
    cur = await store._db.execute("SELECT name FROM sqlite_master WHERE type='index'")
    names = {r[0] for r in await cur.fetchall()}
    assert "ix_obs_item_ts" not in names and "ix_alert_log_fired_ts" in names
    await store.record_alert(_evt(), True, None, src_ts=10)   # wfs column exists
    await store.close()


async def test_prune_trims_alert_log(tmp_path):
    store = await Store.open(str(tmp_path / "t.db"))
    await store.record_alert(_evt("Old"), True, None, src_ts=100)
    await store.record_alert(_evt("New"), True, None, src_ts=15 * 86400)
    await store.prune(now_ts=15 * 86400, raw_keep_days=14)
    rows = await store.recent_fired_alerts(("CRASH",), since_ts=0)
    assert [r["name"] for r in rows] == ["New"]
    await store.close()


async def test_record_alert_persists_wfs(tmp_path):
    store = await Store.open(str(tmp_path / "t.db"))
    await store.record_alert(_evt(), True, None, src_ts=10)
    rows = await store.recent_fired_alerts(("CRASH",), since_ts=0)
    assert rows[0]["wfs"] == 1.0                       # _evt uses wfs=1.0
    await store.close()


def _bt_obs(item_id="divine", name="Divine Orb", ts=100, base_type=None, price=340.0,
            category="currency", is_pair=True):
    # NOTE: tests/test_store.py already defines `_obs` (different signature) —
    # this helper MUST keep the distinct name or it shadows it and breaks
    # test_insert_dedup / test_windows_ordered.
    from poe2bot.models import Observation, LiquidityTier
    return Observation(item_id=item_id, league_id="L", src_ts=ts, wall_ts=ts,
                       name=name, category=category, is_currency_pair=is_pair,
                       log_price=1.0, price_exalt=price, volume=None, vol_daily=None,
                       stock=None, doi=None, liq_tier=LiquidityTier.HIGH,
                       trade_id=None, valid=True, base_type=base_type)


async def test_obs_base_type_roundtrip_and_latest_prices(tmp_path):
    store = await Store.open(str(tmp_path / "t.db"))
    await store.insert_observation(_bt_obs(ts=100, price=300.0))
    await store.insert_observation(_bt_obs(ts=200, price=340.0))       # newer wins
    await store.insert_observation(_bt_obs(item_id="unique-22", name="Headhunter",
                                           ts=200, base_type="Heavy Belt", price=7000.0,
                                           category="accessory", is_pair=False))
    rows = await store.latest_prices("L")
    by_id = {r["item_id"]: r for r in rows}
    assert by_id["divine"]["price_exalt"] == 340.0 and by_id["divine"]["src_ts"] == 200
    assert by_id["unique-22"]["base_type"] == "Heavy Belt"
    names = await store.item_names("L")
    assert names["divine"] == "Divine Orb"
    await store.close()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_store.py -v -k "wal or migrate_drops or prune_trims or persists_wfs or base_type_roundtrip"`
Expected: FAIL (missing pragma/index/columns/accessors).

- [ ] **Step 3: Implement in `poe2bot/store.py`**

`_SCHEMA` changes: add `base_type TEXT` to the `obs` column list (after `gap INTEGER`);
REMOVE the `CREATE INDEX IF NOT EXISTS ix_obs_item_ts ...` line; add `wfs REAL` to
alert_log's column list; add
`CREATE INDEX IF NOT EXISTS ix_alert_log_fired_ts ON alert_log(fired, src_ts);`.

`Store.open` (after connect/row_factory, before schema exec):

```python
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA synchronous=NORMAL")
```

`_migrate` additions (append inside the function):

```python
    await db.execute("DROP INDEX IF EXISTS ix_obs_item_ts")   # redundant with obs PK
    cur = await db.execute("PRAGMA table_info(obs)")
    if "base_type" not in {r["name"] for r in await cur.fetchall()}:
        await db.execute("ALTER TABLE obs ADD COLUMN base_type TEXT")
    cur = await db.execute("PRAGMA table_info(alert_log)")
    if "wfs" not in {r["name"] for r in await cur.fetchall()}:
        await db.execute("ALTER TABLE alert_log ADD COLUMN wfs REAL")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS ix_alert_log_fired_ts ON alert_log(fired, src_ts)")
```

`insert_observation`: add `base_type` to the column list and `obs.base_type` to the
params (17 → 18 placeholders). `record_alert`: add `wfs` column + `event.wfs` param.
`recent_fired_alerts`: add `wfs` to the SELECT list. `prune`: add
`await self._db.execute("DELETE FROM alert_log WHERE src_ts < ?", (cutoff,))` before
the commit. New accessors near `list_items` (mirror its grouped-latest query):

```python
    async def item_names(self, league_id: str) -> dict[str, str]:
        """Latest display name per item_id — e.g. arb ApiId -> poe2scout Text."""
        cur = await self._db.execute(
            "SELECT item_id, name, MAX(src_ts) FROM obs WHERE league_id=? GROUP BY item_id",
            (league_id,))
        return {r["item_id"]: r["name"] for r in await cur.fetchall() if r["name"]}

    async def latest_prices(self, league_id: str) -> list[dict]:
        """Latest observation per item (valid rows only) for store-backed pricing."""
        cur = await self._db.execute(
            "SELECT item_id, name, base_type, category, is_currency_pair, price_exalt,"
            " MAX(src_ts) AS src_ts FROM obs WHERE league_id=? AND valid=1"
            " GROUP BY item_id", (league_id,))
        return [dict(r) for r in await cur.fetchall()]
```

Also update `tests/test_store.py`'s existing `_evt` helper only if it lacks `wfs`
(it sets `wfs=1.0` already — verify, don't duplicate).

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_store.py -v` then full suite `-q`.
Expected: all PASS (Observation gains `base_type` in Task 2 — for THIS task the
`_obs` helper needs it, so do the one-line models.py change here if the test
can't import otherwise: add `base_type: str | None = None` as the LAST field of
`Observation` in `poe2bot/models.py`. That is part of this task.)

- [ ] **Step 5: Commit**

```bash
git add poe2bot/store.py poe2bot/models.py tests/test_store.py
git commit -m "feat: store hardening — WAL, indexes, base_type, wfs, accessors"
```

---

### Task 2: Scheduler — league fix, bookkeeping order, base_type capture (items 1, 12, 10-data)

**Files:**
- Modify: `poe2bot/scheduler.py`, `poe2bot/sources/normalize.py`
- Test: `tests/test_scheduler.py`, `tests/test_normalize.py` (append)

**Interfaces:**
- Consumes: Task 1's `Observation.base_type`.
- Produces: every successful poll unconditionally upserts+activates the polled league; `last_poll_ts`/`breaker.record_success()` run BEFORE notifies; notify wrapped so Discord errors are logged, not raised; `normalize_uniques` writes `base_type=it.get("Type")`.

- [ ] **Step 1: Write the failing tests**

```python
# append to tests/test_normalize.py (reuse its fixture style)
def test_normalize_uniques_captures_base_type():
    raw = {"Items": [{"UniqueItemId": 22, "Name": "Headhunter", "Type": "Heavy Belt",
                      "Text": "Headhunter Heavy Belt", "CurrentPrice": 7000.0}]}
    out = normalize_uniques(raw, "L", Anchor(divine_exalt=600.0, chaos_divine=25.0),
                            100, "accessory")
    assert out[0].base_type == "Heavy Belt"


def test_normalize_currency_leaves_base_type_none():
    raw = {"Items": [{"ApiId": "divine", "Text": "Divine Orb", "CurrentPrice": 600.0}]}
    out = normalize_currency(raw, "L", Anchor(divine_exalt=600.0, chaos_divine=25.0), 100)
    assert out[0].base_type is None
```

```python
# append to tests/test_scheduler.py (it uses a REAL Store + stub clients; reuse
# _StubClient and the fixture payload pattern already in the file)
import math
from poe2bot.models import Observation, LiquidityTier


async def test_poll_reactivates_league_even_when_known(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    # L_old is currently active; L2 is already known (started != 0) but inactive —
    # the pre-fix code would never re-activate it.
    await s.upsert_league("L_old", "L_old", "L_old", 500, 250.0, 1.0)
    await s.set_active_league("L_old")
    await s.upsert_league("L2", "L2", "L2", 600, 250.0, 1.0)
    await s.set_setting("league", "L2")
    raw = json.loads((FIX / "poe2scout_currency.json").read_text())
    async def notify(ev): pass
    await poll_once(s, _StubClient(raw, divine=250.0), DetectConfig(),
                    now_ts=1_000_000, breaker=CircuitBreaker(), notify=notify)
    assert await s.get_active_league() == "L2"
    await s.close()


def _sched_obs(item, price, ts):
    return Observation(item_id=item, league_id="L", src_ts=ts, wall_ts=ts,
                       name=item, category="currency", is_currency_pair=True,
                       log_price=math.log(price), price_exalt=price, volume=90000.0,
                       vol_daily=90000.0, stock=None, doi=None,
                       liq_tier=LiquidityTier.HIGH, trade_id=None, valid=True)


async def test_notify_failure_does_not_mask_bookkeeping(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    await s.set_setting("league", "L")
    # Warm detector state so this poll's +90% move fast-path fires a digest.
    for k in range(20):
        await s.insert_observation(_sched_obs("divine", 100.0, 1000 + k))
    await s.update_detector_state("divine", mu_frozen=math.log(100.0), n_obs=20)
    payload = {"Items": [{"ApiId": "divine", "Text": "Divine Orb",
                          "CurrentPrice": 190.0, "CurrentQuantity": 500,
                          "PriceLogs": [{"Quantity": 90000}]}]}
    async def notify(ev): raise RuntimeError("discord down")
    cb = CircuitBreaker()
    n = await poll_once(s, _StubClient(payload, divine=250.0), DetectConfig(),
                        now_ts=1_000_000, breaker=cb, notify=notify)
    # notify blew up on the digest, but: no raise, bookkeeping done, breaker healthy
    assert n >= 1                                       # the jump fired
    assert await s.get_setting("last_poll_ts") == "1000000"
    assert cb.is_open is False
    await s.close()
```

(If the +90% jump is gated by a default threshold/min-price in `DetectConfig`,
adjust `CurrentPrice`/seed values until `n >= 1` under the PRE-fix code with a
non-raising notify — the test's point is the raising notify, so first verify the
fire happens, then flip notify to raise.)

- [ ] **Step 2: Run to verify failures** — league test fails (active league not
switched when `started != 0`); notify test fails (exception propagates / bookkeeping
skipped).

- [ ] **Step 3: Implement**

`poe2bot/scheduler.py` league block — replace the `if started == 0:` gate so the
upsert+activate happens EVERY successful poll (idempotent), while the bootstrap
timestamp is still only set once:

```python
    started = await store.get_league_started_at(league)
    if started == 0:
        # bootstrap once (persisted) so the early-league mute has a real anchor;
        # poe2scout exposes no real league start date, so first-poll time is the proxy
        started = now_ts
    # Re-assert every poll: rollovers and /setleague changes must always converge the
    # active league onto whatever we actually poll (idempotent upsert).
    await store.upsert_league(league, league, league, started, anchor.divine_exalt,
                              anchor.chaos_divine)
    await store.set_active_league(league)
```

Tail reorder — bookkeeping first, notifies guarded:

```python
    await store.set_setting("last_poll_ts", str(now_ts))
    breaker.record_success()
    try:
        if ups:
            await notify({"digest": ups, "kind": "jumps", "mode": mode})
        if downs:
            await notify({"digest": downs, "kind": "drops", "mode": mode})
        if overflow > 0:
            await notify({"overflow": overflow})
    except Exception as e:   # Discord hiccup must not read as a source outage
        log.warning("dashboard notify failed: %s", e)
    return len(kept)
```

(Check scheduler.py has a module `log`; add `log = logging.getLogger("poe2bot.scheduler")`
if absent.) `poe2bot/sources/normalize.py`: `normalize_uniques`'s Observation gains
`base_type=it.get("Type")`; `normalize_currency` unchanged (field defaults None).

- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests/test_scheduler.py tests/test_normalize.py -v` then `-q`. All PASS.

- [ ] **Step 5: Commit** — `git commit -m "fix: league reactivation every poll; bookkeeping before notify; capture unique base types"` (with the three files).

---

### Task 3: Detector — WFS Top-K ordering (item 11)

**Files:**
- Modify: `poe2bot/detector/engine.py` (the two sorts at ~lines 274/279)
- Test: `tests/test_engine.py` or `tests/test_gating.py` (append where the Top-K tests live — read both first)

**Interfaces:** none new — `AlertEvent.wfs` already computed upstream of both sorts.

- [ ] **Step 1: Failing test** (append to `tests/test_engine.py`; reuse its
`_seed_flat`/`_cur`/`_cfg` helpers and `detect()`-level pattern from
`test_fast_path_fires_immediately_and_topk_caps`):

```python
async def test_topk_ranks_by_wfs_not_raw_severity(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    cfg = _cfg(top_k=1)
    # cheapvol: bigger log-move (higher raw severity) on a cheap, thin item -> low WFS
    # bigval:   smaller log-move on an expensive, deep item -> high WFS
    await _seed_flat(s, "cheapvol", base_ts=100, price=3.0, vol=1500.0)
    await _seed_flat(s, "bigval", base_ts=100, price=200.0, vol=90000.0)
    obss = [_cur(5.7, 1500.0, src_ts=100_000, item="cheapvol"),    # +90% log-move
            _cur(300.0, 90000.0, src_ts=100_001, item="bigval")]   # +41% log-move
    kept, overflow = await detect(s, obss, Anchor(250.0, 1.0), league_started_at=0,
                                  now_ts=100_010, cfg=cfg)
    assert len(kept) == 1 and overflow == 1            # BOTH fired; cap chose one
    assert kept[0].item_id == "bigval"                 # WFS ordering, not raw severity
```

(Prices/volumes chosen so both clear the fast-path threshold and any min-price
floor; if a default gate suppresses one under the PRE-fix code, tune the numbers
until `overflow == 1` holds — that assertion is the guard against a vacuous pass.)
Also update the existing ordering assertion `kept[0].severity >= kept[1].severity`
in `test_fast_path_fires_immediately_and_topk_caps` (tests/test_engine.py:153) to
compare `wfs` instead (there it coincides with severity ordering — safe swap).

- [ ] **Step 2: Verify fail** (`cheapvol` kept under severity ordering).

- [ ] **Step 3: Implement** — change both sort keys:
`evs.sort(key=lambda e: e.wfs, reverse=True)` and
`kept.sort(key=lambda e: e.wfs, reverse=True)`; update the line-270 comment to say
WFS (unit-consistent across price/demand classes — fixes the PHASE2-FOLLOWUPS
"Top-K severity mixes units" item; note that in the comment).

- [ ] **Step 4: Run** detector tests + full suite. Some existing tests may assert
severity ordering — update ONLY ordering expectations, never gate/cap semantics.

- [ ] **Step 5: Commit** — `git commit -m "fix: rank Top-K by WFS, not unit-mixed severity"`.

---

### Task 4: Arb — Epoch hard-fail, courtesy delay, name map in payload (items 3, 8, 6)

**Files:**
- Modify: `poe2bot/arbitrage/job.py`, `poe2bot/sources/poe2scout.py`
- Test: `tests/test_arbitrage_job.py`, `tests/test_poe2scout.py` (append)

**Interfaces:**
- Consumes: `store.item_names` (Task 1).
- Produces (Task 5 relies on): arb payload gains `"names": dict[str, str]`;
  `to_arb_embed(routes, anchor_dev, league, names=None)` renders
  `names.get(apiid, apiid)` in path strings; `run_arb_scan` raises `ArbScanError`
  when the snapshot lacks a positive `Epoch`.

- [ ] **Step 1: Failing tests**

```python
# append to tests/test_arbitrage_job.py
async def test_missing_epoch_raises_arb_scan_error():
    class NoEpochScout(FakeScout):
        async def get_exchange_snapshot(self, league): return {}
    with pytest.raises(ArbScanError, match="Epoch"):
        await run_arb_scan(FakeStore({"arb_min_fills": "100",
                                      "arb_min_notional_ex": "100"}),
                           NoEpochScout(), AlertPolicy(), _no_notify)

async def test_payload_carries_names_and_embed_uses_them():
    sent = []
    async def notify(p): sent.append(p)
    store = FakeStore({"arb_min_fills": "100", "arb_min_notional_ex": "100"})
    store.names = {"omen": "Omen of Testing"}          # FakeStore gains item_names
    await run_arb_scan(store, FakeScout(), AlertPolicy(), notify)
    names = sent[0]["arb"]["names"]
    assert names["omen"] == "Omen of Testing"
    e = to_arb_embed(sent[0]["arb"]["routes"], 1.0, "L", names=names)
    assert "Omen of Testing" in e.description and "omen →" not in e.description
```

(Adapt: add `async def item_names(self, league): return getattr(self, "names", {})`
to the file's FakeStore; `_no_notify` = trivial async fn; imports for `pytest`,
`ArbScanError` may already exist — check.)

```python
# append to tests/test_poe2scout.py — courtesy delay on exchange endpoints
async def test_exchange_endpoints_apply_request_delay(monkeypatch):
    sleeps = []
    async def fake_sleep(s): sleeps.append(s)
    monkeypatch.setattr("poe2bot.sources.poe2scout.asyncio.sleep", fake_sleep)
    client = Poe2ScoutClient(_FakeSession({"Epoch": 1}), ua="t", req_delay_s=0.4)
    await client.get_exchange_snapshot("L")
    client2 = Poe2ScoutClient(_FakeSession([]), ua="t", req_delay_s=0.4)
    await client2.get_exchange_pairs("L")
    assert sleeps == [0.4, 0.4]
```

(poe2scout.py already imports asyncio — verify; add if not.)

- [ ] **Step 2: Verify failures.**

- [ ] **Step 3: Implement**

`poe2scout.py`: both exchange methods start with `await asyncio.sleep(self._req_delay_s)`.
`job.py` in `run_arb_scan` after fetching the snapshot:

```python
    epoch = int(snap.get("Epoch") or 0)
    if epoch <= 0:
        raise ArbScanError("exchange snapshot has no Epoch — poe2scout API change?")
```

(Existing early-skip stays, now unreachable-by-zero.) After computing routes, build
the name map once and include it in the payload:

```python
    names = await store.item_names(league)
    ...
    await notify({"arb": {"routes": routes, "new_keys": {r.key for r in to_alert},
                          "anchor_dev": anchor_dev, "league": league,
                          "epoch_ts": epoch, "names": names}})
```

`run_arb_scan` keeps its 3-tuple return (existing callers). `to_arb_embed` gains
`names: dict | None = None`: the path line maps every currency through
`(names or {}).get(c, c)`; the per-leg detail line keeps raw ApiIds (pretty header,
exact detail). For `/arb-now`'s pretty names, `arb_now_cmd` in bot.py fetches
`names = await store.item_names(await store.get_active_league() or league)` before
building the embed — do that small bot.py edit in THIS task (it's part of item 6's
surface), guarded with `try/except Exception: names = {}` so a names failure never
breaks the command.

- [ ] **Step 4: Run** arb + poe2scout suites, then `-q`. All PASS (existing
`to_arb_embed` tests pass names=None → unchanged output).

- [ ] **Step 5: Commit** — `git commit -m "fix: arb epoch guard, exchange courtesy delay, display names"`.

---

### Task 5: Dashboard renderers — names, ⚠ low-liq, wfs (items 6, 7, 11)

**Files:**
- Modify: `poe2bot/dashboard.py`
- Test: `tests/test_dashboard_render.py`, `tests/test_dashboard_dispatch.py` (append)

**Interfaces:**
- Consumes: arb payload `names` (Task 4); row dicts now carry `wfs` (Task 1).
- Produces: `render_arb_section(..., names=None)` pretty path line;
  `render_price_section` appends ` ⚠` after the price segment when `liq_tier == 0`
  and `· wfs {v:.1f}` when `wfs` is not None; `Dispatcher.handle` arb branch passes
  `a.get("names")`.

- [ ] **Step 1: Failing tests**

```python
# append to tests/test_dashboard_render.py
def test_price_row_low_liq_marker_and_wfs():
    row = dict(_row("Divine Orb", -8.2, 5000), liq_tier=0, wfs=2.3)
    e = render_price_section([row], "drops", now_ts=6000, window_h=6)
    assert "⚠" in e.description and "wfs 2.3" in e.description
    row2 = dict(_row("Divine Orb", -8.2, 5000), liq_tier=2, wfs=None)
    e2 = render_price_section([row2], "drops", now_ts=6000, window_h=6)
    assert "⚠" not in e2.description and "wfs" not in e2.description


def test_arb_section_pretty_names():
    r = _route("omen-a", 40.0)
    e = render_arb_section([r], 7.7, "L", 777, set(),
                           names={"omen-a": "Omen of Alpha", "divine": "Divine Orb"})
    assert "Omen of Alpha" in e.description and "Divine Orb" in e.description
```

```python
# append to tests/test_dashboard_dispatch.py
async def test_arb_payload_names_reach_renderer():
    dash = FakeDash()
    disp = Dispatcher(dash, FakeStore(), now_fn=lambda: 1000)
    await disp.handle({"arb": {"routes": [], "new_keys": set(), "anchor_dev": 1.0,
                               "league": "L", "epoch_ts": 5, "names": {"x": "X"}}})
    # empty routes -> names unused, but the call must not raise; routes case covered
    # by the renderer test. Assert section updated:
    assert dash.updates[0][0] == "arb"
```

(Existing `_row` fixture lacks `wfs` — extend `_row` to include `"wfs": None` so old
tests stay valid, and the dispatch FakeStore's ROW likewise.)

- [ ] **Step 2: Verify failures.**

- [ ] **Step 3: Implement** — `render_price_section` row builder: after the price
segment append `" ⚠"` when `r.get("liq_tier") == 0`; append `f" · wfs {r['wfs']:.1f}"`
when `r.get("wfs")` is truthy (demand events persist wfs=0.0 — meaningless, skip it;
the Step-1 test's `wfs=None` row already covers the absent case). `render_arb_section(routes, anchor_dev, league,
scanned_ts, new_keys, names=None)`: path built from `n(c) = (names or {}).get(c, c)`;
per-leg detail line keeps raw ids. `Dispatcher.handle` arb branch passes
`names=a.get("names")`.

- [ ] **Step 4: Run** both dashboard suites + `-q`. PASS.

- [ ] **Step 5: Commit** — `git commit -m "feat: dashboard pretty names, low-liq marker, wfs display"`.

---

### Task 6: Store-backed filter pricing + fresh flag (item 10)

**Files:**
- Modify: `poe2bot/lootfilter/pricing.py`, `poe2bot/bot.py` (`_price_filter_core` + the two price commands)
- Test: `tests/test_lootfilter_pricing.py`, `tests/test_bot_commands.py` (append)

**Interfaces:**
- Consumes: `store.latest_prices`, `store.get_active_league`; league table rates via `store.get_league_meta`-equivalent — the league row holds `divine_exalt`, `chaos_divine`: add nothing new, read via a small store helper below.
- Produces: `async priced_items_from_store(store) -> tuple[str, list[PricedItem], int]` (same shape as `fetch_priced_items`; third element = count of families with zero rows: 0, 1, or 2); `_price_filter_core(..., fresh: bool)`; commands gain `fresh: bool = False`.

- [ ] **Step 1: Failing tests**

```python
# append to tests/test_lootfilter_pricing.py
from poe2bot.lootfilter.pricing import priced_items_from_store


class FakeStore2:
    def __init__(self, league="L", rates=(600.0, 25.0), rows=()):
        self._league, self._rates, self._rows = league, rates, list(rows)
    async def get_active_league(self): return self._league
    async def get_league_rates(self, league_id):
        return self._rates if league_id == self._league else None
    async def latest_prices(self, league_id): return self._rows


def _row(item_id, name, price, base_type=None, cat="currency", pair=True):
    return {"item_id": item_id, "name": name, "base_type": base_type,
            "category": cat, "is_currency_pair": pair, "price_exalt": price,
            "src_ts": 100}


async def test_store_pricing_currency_and_unique_max_per_base():
    rows = [_row("divine", "Divine Orb", 600.0),
            _row("unique-1", "Headhunter", 7000.0, base_type="Heavy Belt",
                 cat="accessory", pair=False),
            _row("unique-2", "Junk Belt", 4.0, base_type="Heavy Belt",
                 cat="accessory", pair=False)]
    league, items, missing = await priced_items_from_store(FakeStore2(rows=rows))
    by = {i.basetype: i for i in items}
    assert by["Divine Orb"].chaos == pytest.approx(600.0 * 25.0 / 600.0)
    assert by["Heavy Belt"].via == "Headhunter" and missing == 0


async def test_store_pricing_uniques_absent_counts_missing():
    league, items, missing = await priced_items_from_store(
        FakeStore2(rows=[_row("divine", "Divine Orb", 600.0)]))
    assert missing == 1                     # uniques family had no rows
    assert items and items[0].family == "currency"


async def test_store_pricing_no_data_raises():
    with pytest.raises(PriceFetchError):
        await priced_items_from_store(FakeStore2(rows=[]))


async def test_store_pricing_skips_unsafe_names():
    rows = [_row("bad", 'Bad "Name"', 600.0), _row("divine", "Divine Orb", 600.0)]
    _, items, _ = await priced_items_from_store(FakeStore2(rows=rows))
    assert [i.basetype for i in items] == ["Divine Orb"]
```

- [ ] **Step 2: Verify failures.**

- [ ] **Step 3: Implement**

New small store helper (in store.py — one-liner alongside `get_league_meta`-style
readers; this task may modify store.py for it):

```python
    async def get_league_rates(self, league_id: str) -> tuple[float, float] | None:
        cur = await self._db.execute(
            "SELECT divine_exalt, chaos_divine FROM league WHERE league_id=?", (league_id,))
        r = await cur.fetchone()
        return (r["divine_exalt"], r["chaos_divine"]) if r and r["divine_exalt"] else None
```

`pricing.py`:

```python
async def priced_items_from_store(store) -> tuple[str, list[PricedItem], int]:
    """Instant pricing from the bot's own latest observations (<= one poll stale)."""
    league = await store.get_active_league()
    if not league:
        raise PriceFetchError("no league resolved — set one with /setleague")
    rates = await store.get_league_rates(league)
    if not rates:
        raise PriceFetchError(f"no exchange rates stored for {league!r} — run /pollnow first")
    divine_exalt, chaos_divine = rates
    chaos_per_exalt = chaos_divine / divine_exalt
    rows = await store.latest_prices(league)
    if not rows:
        raise PriceFetchError(f"no price data stored for {league!r} — run /pollnow first")
    best: dict[str, PricedItem] = {}
    have_currency = have_uniques = False
    for r in rows:
        price = r["price_exalt"]
        if r["is_currency_pair"]:
            base, via, family = r["name"], None, "currency"
            have_currency = True
        else:
            base, via, family = r["base_type"], r["name"], "uniques"
            if base:
                have_uniques = True
        if not base or price is None or price <= 0:
            continue
        if '"' in base or not base.isprintable():
            log.warning("skipping item with unsafe name: %r", base)
            continue
        item = PricedItem(basetype=base, chaos=float(price) * chaos_per_exalt,
                          family=family, via=via)
        cur = best.get(base)
        if cur is None or item.chaos > cur.chaos:
            best[base] = item
    if not best:
        raise PriceFetchError(f"no usable price rows for {league!r}")
    missing = int(not have_currency) + int(not have_uniques)
    return league, list(best.values()), missing
```

`bot.py` `_price_filter_core` gains `fresh: bool` param; the price acquisition becomes:

```python
        try:
            if fresh:
                league, items, failed = await fetch_priced_items(scout_client, store)
            else:
                league, items, failed = await priced_items_from_store(store)
        except PriceFetchError as e:
            ...unchanged handling...
```

Both commands gain `fresh: bool = False` (`@app_commands.describe(fresh="Force a live
price sweep (~15s) instead of the bot's ≤30-min-old data")`) and pass it through.
`to_price_embed`'s `failed_categories` note is reused: when the store path reports
`missing > 0`, pass it so the embed shows "prices unavailable for N categories"
(close enough semantics; no new embed field). Import `priced_items_from_store` in
bot.py.

- [ ] **Step 4: Run** pricing + bot suites, then `-q`. PASS.

- [ ] **Step 5: Commit** — `git commit -m "feat: instant store-backed filter pricing with fresh flag"`.

---

### Task 7: Command surface — /arb-now gate, delete /sethealthchannel, sounds split (items 5, 9, 14)

**Files:**
- Modify: `poe2bot/bot.py`
- Test: `tests/test_bot_commands.py` (append/update)

**Interfaces:** `/filter-sounds` new command; meme commands attach only the `.filter`.

- [ ] **Step 1: Failing tests**

```python
# append to tests/test_bot_commands.py
def test_sethealthchannel_gone_and_filter_sounds_present():
    import poe2bot.bot as botmod
    assert not hasattr(botmod, "set_health_channel_logic")
    src = open(botmod.__file__).read()
    assert "sethealthchannel" not in src
    assert 'name="filter-sounds"' in src
    assert "filter-sounds" in src


def test_arb_now_has_permission_gate():
    src = open(__import__("poe2bot.bot", fromlist=["bot"]).__file__).read()
    arb_now_block = src[src.index('name="arb-now"'):src.index("async def arb_now_cmd")]
    assert "default_permissions" in arb_now_block
```

Add the item-14 behavior guard in the same style (all three old attach sites must
die — including the PriceFetchError fallback path at bot.py:594, easy to miss):

```python
def test_meme_commands_no_longer_attach_sounds():
    src = open(__import__("poe2bot.bot", fromlist=["bot"]).__file__).read()
    assert src.count("sounds_zip_bytes(") == 1        # only inside filter_sounds_cmd
    assert "run /filter-sounds" in src                # the 🔊 hint line exists
```

(Source-text assertions are blunt but honest here — command decorators aren't
introspectable without a gateway. Keep them.) REQUIRED existing-test updates, exact:
in `tests/test_bot_commands.py` remove `set_health_channel_logic` from the module
import at line ~6 and DELETE `test_set_health_channel_persists` (lines ~26–30) —
otherwise the whole module fails collection. `test_status_shows_channel` survives
(asserts only "Alert channel"). `resolve_channel_id` stays (alert channel still
uses it).

- [ ] **Step 2: Verify failures.**

- [ ] **Step 3: Implement**

- `/arb-now`: add `@app_commands.default_permissions(manage_guild=True)`.
- Delete `sethealthchannel_cmd`, `set_health_channel_logic`; in `status_text` remove
  the health-channel line; in main.py remove the now-unused
  `settings.health_channel_id` plumbing ONLY if nothing else reads it (grep;
  `config.py` may keep parsing the env harmlessly — leave config parsing, remove use).
- Sounds split: in `filter_fub_meme_cmd` and `_price_filter_core`, drop the
  `sounds_zip_bytes()` file attachment; append to the embed description (or send
  content line): `🔊 sounds are a one-time install — run /filter-sounds to get them`
  (only for the meme variants). New command:

```python
    @bot.tree.command(name="filter-sounds",
                      description="Get the Goat sounds mp3 pack (one-time install)")
    async def filter_sounds_cmd(interaction: discord.Interaction):
        try:
            data = sounds_zip_bytes()
        except OSError as e:
            log.warning("/filter-sounds assets unavailable: %s", e)
            await interaction.response.send_message(
                "⚠️ Sound assets are missing on the bot host.", ephemeral=True)
            return
        await interaction.response.send_message(
            "Unzip into `Documents/My Games/Path of Exile 2/` — one-time install; "
            "filter updates never change the sounds.",
            file=discord.File(io.BytesIO(data), filename=SOUNDS_ZIP_NAME))
```

- [ ] **Step 4: Run** bot suite + `-q`. PASS.

- [ ] **Step 5: Commit** — `git commit -m "feat: /filter-sounds split, /arb-now gate, drop dead /sethealthchannel"`.

---

### Task 8: Docs + final verification (item 13)

**Files:**
- Modify: `DEPLOY.md`, `README.md`
- No new tests; full suite + smokes.

- [ ] **Step 1: DEPLOY.md** — update the "Verify in Discord" section to the full
current command list (`/setchannel /setleague /pollnow /status /price /leagues
/categories /threshold /pricebreakpoint /topmovers /dashboard /arb-now /arb-config
/filter-fub-meme /filter-price-meme /filter-price /filter-sounds` — CROSS-CHECK
against `grep 'tree.command(name=' poe2bot/bot.py` and use exactly what exists);
describe the four-message pinned dashboard (first-run `/dashboard` tip; edits in
place; stale Status timestamp = alarm); add `DEAD_MAN_URL` to the env table; remove
`/sethealthchannel` references; add a backup note that the DB now runs WAL mode —
back up all three files (`poe2bot.db`, `-wal`, `-shm`) or run
`sqlite3 poe2bot.db "PRAGMA wal_checkpoint(TRUNCATE)"` first. README: drop `/sethealthchannel` if mentioned;
mention `/filter-sounds`.

- [ ] **Step 2: Full suite** — `.venv/bin/python -m pytest -q` all PASS.

- [ ] **Step 3: Offline dashboard smoke** — re-run the dashboard plan's Task 5 Step 6
script; expect 4 messages / 4 pins / edits-only on second refresh.

- [ ] **Step 4: Live pricing sanity (one fetch)** — run the arb smoke from the arb
plan (Task 6 Step 6) to confirm the exchange endpoints still work with the courtesy
delay + Epoch guard in place; expect a route list and noise floor printed.

- [ ] **Step 5: Commit** — `git commit -m "docs: DEPLOY refresh for dashboard-era commands"`.
