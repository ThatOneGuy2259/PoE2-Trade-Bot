import sqlite3
import pytest
from poe2bot.market.store import MarketStore
from poe2bot.prefs import DEFAULT_PING_PCT, Prefs, migrate_legacy


@pytest.fixture
def store(tmp_path):
    s = MarketStore(str(tmp_path / "m.db"))
    yield s
    s.close()


def test_defaults_and_round_trip(store):
    p = Prefs(store)
    assert p.channel_id is None and p.league is None and p.ping_role_id is None
    assert p.ping_pct == DEFAULT_PING_PCT and p.last_posted_hour == 0
    assert p.summary_anchor is None and p.feed_stale_since == 0 and p.legacy_messages == []
    p.channel_id, p.league, p.ping_role_id, p.ping_pct = 5, "L", 7, 40.0
    p.last_posted_hour, p.summary_anchor, p.feed_stale_since = 3600, (5, 99), 123
    again = Prefs(store)
    assert (again.channel_id, again.league, again.ping_role_id, again.ping_pct) == (5, "L", 7, 40.0)
    assert again.last_posted_hour == 3600 and again.summary_anchor == (5, 99)
    assert again.feed_stale_since == 123
    again.ping_role_id, again.summary_anchor, again.feed_stale_since = None, None, 0
    assert p.ping_role_id is None and p.summary_anchor is None and p.feed_stale_since == 0


def _old_db(path, rows):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    db.executemany("INSERT INTO settings VALUES (?,?)", rows)
    db.commit()
    db.close()


def test_migration_carries_channel_and_old_dashboard_messages(store, tmp_path):
    old = str(tmp_path / "old.db")
    _old_db(old, [("alert_channel_id", "777"), ("league", "Whatever"),
                  ("dash_msg_jumps", "777:1001"), ("dash_msg_status", "777:1002"),
                  ("dash_msg_broken", "nonsense")])
    p = Prefs(store)
    migrate_legacy(p, old, env_channel_id=42)
    assert p.channel_id == 777                         # the live setting beats the env default
    assert sorted(p.legacy_messages) == [(777, 1001), (777, 1002)]
    p.channel_id = 5                                   # a later /setup must not be undone
    migrate_legacy(p, old, env_channel_id=42)
    assert p.channel_id == 5


def test_migration_without_old_db_uses_env_default(store, tmp_path):
    p = Prefs(store)
    migrate_legacy(p, str(tmp_path / "missing.db"), env_channel_id=42)
    assert p.channel_id == 42 and p.legacy_messages == []


def test_migration_tolerates_a_database_without_settings(store, tmp_path):
    bad = str(tmp_path / "bad.db")
    sqlite3.connect(bad).close()
    p = Prefs(store)
    migrate_legacy(p, bad, env_channel_id=None)
    assert p.channel_id is None
