import pytest
from poe2bot.store import Store
from poe2bot.models import Observation, LiquidityTier, AlertEvent

def _obs(item_id="divine", src_ts=100, price=1.0, vol=500.0, league="L"):
    return Observation(item_id=item_id, league_id=league, src_ts=src_ts, wall_ts=src_ts,
                       name="Divine Orb", category="currency", is_currency_pair=True,
                       log_price=0.0, price_exalt=price, volume=vol, vol_daily=None,
                       stock=10.0, doi=0.02, liq_tier=LiquidityTier.MED, trade_id="t", valid=True)

async def test_open_and_settings(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    await s.set_setting("league", "Rise of the Abyssal")
    assert await s.get_setting("league") == "Rise of the Abyssal"
    assert await s.get_setting("missing") is None
    await s.close()

async def test_league_started_at(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    assert await s.get_league_started_at("L") == 0          # unknown -> 0
    await s.upsert_league("L", "L", "L", 1700000000, 250.0, 1.0)
    await s.set_active_league("L")
    assert await s.get_league_started_at("L") == 1700000000
    await s.close()

async def test_insert_dedup(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    assert await s.insert_observation(_obs(src_ts=100)) is True
    assert await s.insert_observation(_obs(src_ts=100)) is False  # same (item, ts)
    assert await s.insert_observation(_obs(src_ts=200)) is True
    await s.close()

async def test_windows_ordered(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    for ts, p, v in [(100, 1.0, 500.0), (200, 1.1, 480.0), (300, 1.2, 200.0)]:
        import math
        o = _obs(src_ts=ts, price=p, vol=v)
        o = Observation(**{**o.__dict__, "log_price": math.log(p)})
        await s.insert_observation(o)
    prices = await s.price_log_window("divine", since_ts=150)
    vols = await s.volume_window("divine", since_ts=150)
    assert len(prices) == 2 and prices[0] < prices[1]
    assert vols == [480.0, 200.0]
    await s.close()

async def test_detector_state_roundtrip(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    st = await s.get_detector_state("divine")
    assert st["n_obs"] == 0 and st["mu_frozen"] is None
    await s.update_detector_state("divine", mu_frozen=0.5, n_obs=3, last_fire_dn_ts=999)
    st = await s.get_detector_state("divine")
    assert st["mu_frozen"] == 0.5 and st["n_obs"] == 3 and st["last_fire_dn_ts"] == 999
    await s.close()


async def test_migration_adds_cusum_columns_to_existing_db(tmp_path):
    import aiosqlite
    p = str(tmp_path / "old.db")
    # an OLD-schema detector_state (no cusum columns) with a populated row
    db = await aiosqlite.connect(p)
    await db.execute(
        "CREATE TABLE detector_state (item_id TEXT PRIMARY KEY, mu_frozen REAL, "
        "n_obs INTEGER DEFAULT 0, last_fire_up_ts INTEGER DEFAULT 0, "
        "last_fire_dn_ts INTEGER DEFAULT 0, recovery_count INTEGER DEFAULT 0)")
    await db.execute("INSERT INTO detector_state(item_id, mu_frozen) VALUES('x', 1.5)")
    await db.commit()
    await db.close()
    # Store.open runs the migration: columns added, existing rows backfilled to 0, data preserved
    s = await Store.open(p)
    st = await s.get_detector_state("x")
    assert st["mu_frozen"] == 1.5 and st["cusum_pos"] == 0.0 and st["cusum_neg"] == 0.0
    await s.update_detector_state("x", cusum_pos=3.3, cusum_neg=-2.0)   # new columns are writable
    st2 = await s.get_detector_state("x")
    assert st2["cusum_pos"] == 3.3 and st2["cusum_neg"] == -2.0
    await s.close()


async def test_open_is_idempotent_re_migration(tmp_path):
    # opening an already-migrated DB again must not error (columns already present)
    p = str(tmp_path / "n.db")
    s = await Store.open(p); await s.close()
    s2 = await Store.open(p)                                  # second open re-runs _migrate harmlessly
    assert (await s2.get_detector_state("nope"))["cusum_pos"] == 0.0
    await s2.close()


def _evt(name="Divine Orb", cls="CRASH", pct=-0.082):   # pct_move is a FRACTION
    return AlertEvent(item_id=name.lower().replace(" ", "-"), name=name, cls=cls,
                      direction="down" if pct < 0 else "up", magnitude=0.1,
                      pct_move=pct, baseline=1.0, current=0.9, severity=2.0,
                      liq_tier=LiquidityTier.HIGH, trade_id=None, wfs=1.0,
                      price_exalt=340.0, price_div=0.5, price_chaos=41.2)


async def test_recent_fired_alerts_window_filter_and_order(tmp_path):
    store = await Store.open(str(tmp_path / "t.db"))
    await store.record_alert(_evt("Old Crash"), True, None, src_ts=1000)
    await store.record_alert(_evt("New Crash"), True, None, src_ts=5000)
    await store.record_alert(_evt("Jumpy", cls="JUMP", pct=0.09), True, None, src_ts=5000)
    await store.record_alert(_evt("Suppressed"), False, "cooldown", src_ts=5000)
    rows = await store.recent_fired_alerts(("CRASH", "DEMAND_COLLAPSE"), since_ts=2000)
    assert [r["name"] for r in rows] == ["New Crash"]
    assert rows[0]["pct_move"] == -0.082 and rows[0]["price_chaos"] == 41.2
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
