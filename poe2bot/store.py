from __future__ import annotations
import aiosqlite
from .models import Observation, AlertEvent, LiquidityTier

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS league (
  league_id TEXT PRIMARY KEY, ggg_key TEXT, display_name TEXT,
  started_at_real INTEGER, divine_exalt REAL, chaos_divine REAL, active INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS obs (
  item_id TEXT, league_id TEXT, src_ts INTEGER, wall_ts INTEGER, name TEXT, category TEXT,
  is_currency_pair INTEGER, log_price REAL, price_exalt REAL, volume REAL, vol_daily REAL,
  stock REAL, doi REAL, liq_tier INTEGER, trade_id TEXT, valid INTEGER, gap INTEGER, base_type TEXT,
  PRIMARY KEY (item_id, src_ts));
CREATE TABLE IF NOT EXISTS detector_state (
  item_id TEXT PRIMARY KEY, mu_frozen REAL, n_obs INTEGER DEFAULT 0,
  last_fire_up_ts INTEGER DEFAULT 0, last_fire_dn_ts INTEGER DEFAULT 0,
  recovery_count INTEGER DEFAULT 0, cusum_pos REAL DEFAULT 0, cusum_neg REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS alert_log (
  alert_id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT, src_ts INTEGER, cls TEXT,
  direction TEXT, magnitude REAL, baseline REAL, current REAL, severity REAL,
  fired INTEGER, suppressed_reason TEXT,
  name TEXT, pct_move REAL, price_chaos REAL, price_exalt REAL, liq_tier INTEGER, wfs REAL);
CREATE INDEX IF NOT EXISTS ix_alert_log_fired_ts ON alert_log(fired, src_ts);
"""

_STATE_DEFAULTS = {"mu_frozen": None, "n_obs": 0, "last_fire_up_ts": 0,
                   "last_fire_dn_ts": 0, "recovery_count": 0, "cusum_pos": 0.0, "cusum_neg": 0.0}


async def _migrate(db: aiosqlite.Connection) -> None:
    """Add detector_state columns missing from a pre-existing DB (CREATE TABLE IF NOT EXISTS does
    not alter an existing table). Idempotent: only adds a column when absent; ADD COLUMN ... DEFAULT
    0 backfills existing rows to 0."""
    cur = await db.execute("PRAGMA table_info(detector_state)")
    cols = {r["name"] for r in await cur.fetchall()}
    for col in ("cusum_pos", "cusum_neg"):
        if col not in cols:
            await db.execute(f"ALTER TABLE detector_state ADD COLUMN {col} REAL DEFAULT 0")

    cur = await db.execute("PRAGMA table_info(alert_log)")
    cols = {r["name"] for r in await cur.fetchall()}
    for col, typ in (("name", "TEXT"), ("pct_move", "REAL"), ("price_chaos", "REAL"),
                     ("price_exalt", "REAL"), ("liq_tier", "INTEGER")):
        if col not in cols:
            await db.execute(f"ALTER TABLE alert_log ADD COLUMN {col} {typ}")

    await db.execute("DROP INDEX IF EXISTS ix_obs_item_ts")
    cur = await db.execute("PRAGMA table_info(obs)")
    if "base_type" not in {r["name"] for r in await cur.fetchall()}:
        await db.execute("ALTER TABLE obs ADD COLUMN base_type TEXT")
    cur = await db.execute("PRAGMA table_info(alert_log)")
    if "wfs" not in {r["name"] for r in await cur.fetchall()}:
        await db.execute("ALTER TABLE alert_log ADD COLUMN wfs REAL")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS ix_alert_log_fired_ts ON alert_log(fired, src_ts)")


class Store:
    def __init__(self, db: aiosqlite.Connection):
        self._db = db

    @classmethod
    async def open(cls, path: str) -> "Store":
        db = await aiosqlite.connect(path)
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA synchronous=NORMAL")
        await db.executescript(_SCHEMA)
        await _migrate(db)
        await db.commit()
        return cls(db)

    async def close(self) -> None:
        await self._db.close()

    async def set_setting(self, key: str, value: str) -> None:
        await self._db.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        await self._db.commit()

    async def get_setting(self, key: str) -> str | None:
        cur = await self._db.execute("SELECT value FROM settings WHERE key=?", (key,))
        row = await cur.fetchone()
        return row["value"] if row else None

    async def upsert_league(self, league_id, ggg_key, display_name, started_at_real,
                            divine_exalt, chaos_divine) -> None:
        await self._db.execute(
            "INSERT INTO league(league_id,ggg_key,display_name,started_at_real,divine_exalt,chaos_divine)"
            " VALUES(?,?,?,?,?,?) ON CONFLICT(league_id) DO UPDATE SET "
            " ggg_key=excluded.ggg_key, display_name=excluded.display_name,"
            " started_at_real=excluded.started_at_real, divine_exalt=excluded.divine_exalt,"
            " chaos_divine=excluded.chaos_divine",
            (league_id, ggg_key, display_name, started_at_real, divine_exalt, chaos_divine))
        await self._db.commit()

    async def set_active_league(self, league_id: str) -> None:
        await self._db.execute("UPDATE league SET active=0")
        await self._db.execute("UPDATE league SET active=1 WHERE league_id=?", (league_id,))
        await self._db.commit()

    async def get_active_league(self) -> str | None:
        cur = await self._db.execute("SELECT league_id FROM league WHERE active=1 LIMIT 1")
        row = await cur.fetchone()
        return row["league_id"] if row else None

    async def get_league_rates(self, league_id: str) -> tuple[float, float] | None:
        cur = await self._db.execute(
            "SELECT divine_exalt, chaos_divine FROM league WHERE league_id=?", (league_id,))
        r = await cur.fetchone()
        return (r["divine_exalt"], r["chaos_divine"]) if r and r["divine_exalt"] else None

    async def get_league_started_at(self, league_id: str) -> int:
        cur = await self._db.execute(
            "SELECT started_at_real FROM league WHERE league_id=?", (league_id,))
        row = await cur.fetchone()
        return int(row["started_at_real"]) if row and row["started_at_real"] is not None else 0

    async def insert_observation(self, obs: Observation) -> bool:
        try:
            await self._db.execute(
                "INSERT INTO obs(item_id,league_id,src_ts,wall_ts,name,category,is_currency_pair,"
                "log_price,price_exalt,volume,vol_daily,stock,doi,liq_tier,trade_id,valid,gap,base_type) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (obs.item_id, obs.league_id, obs.src_ts, obs.wall_ts, obs.name, obs.category,
                 int(obs.is_currency_pair), obs.log_price, obs.price_exalt, obs.volume,
                 obs.vol_daily, obs.stock, obs.doi, int(obs.liq_tier), obs.trade_id,
                 int(obs.valid), int(obs.gap), obs.base_type))
            await self._db.commit()
            return True
        except aiosqlite.IntegrityError:
            return False

    async def last_observation(self, item_id: str) -> Observation | None:
        cur = await self._db.execute(
            "SELECT * FROM obs WHERE item_id=? ORDER BY src_ts DESC LIMIT 1", (item_id,))
        row = await cur.fetchone()
        return _row_to_obs(row) if row else None

    async def count_obs_at_latest_poll(self) -> int:
        """Number of observations sharing the newest src_ts (i.e. rows from the last poll)."""
        cur = await self._db.execute(
            "SELECT COUNT(*) c FROM obs WHERE src_ts=(SELECT MAX(src_ts) FROM obs)")
        row = await cur.fetchone()
        return int(row["c"]) if row else 0

    async def list_items(self, league_id: str) -> list[tuple[str, str]]:
        """(latest_name, item_id) for every distinct item observed in a league — the source for
        /price autocomplete. Covers every scanned category (currency + uniques) since they all
        land in `obs`. The name is taken from each item's most recent observation."""
        # SQLite returns the bare `name`/`item_id` from the same row as MAX(src_ts), so this is
        # one grouped pass — the latest name per item — rather than a correlated subquery.
        cur = await self._db.execute(
            "SELECT item_id, name, MAX(src_ts) FROM obs WHERE league_id=? GROUP BY item_id "
            "ORDER BY name", (league_id,))
        return [(r["name"], r["item_id"]) for r in await cur.fetchall()]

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

    async def price_log_window(self, item_id: str, since_ts: int) -> list[float]:
        cur = await self._db.execute(
            "SELECT log_price FROM obs WHERE item_id=? AND src_ts>=? AND valid=1 ORDER BY src_ts",
            (item_id, since_ts))
        return [r["log_price"] for r in await cur.fetchall()]

    async def volume_window(self, item_id: str, since_ts: int) -> list[float]:
        cur = await self._db.execute(
            "SELECT volume FROM obs WHERE item_id=? AND src_ts>=? AND valid=1 "
            "AND volume IS NOT NULL ORDER BY src_ts", (item_id, since_ts))
        return [r["volume"] for r in await cur.fetchall()]

    async def get_detector_state(self, item_id: str) -> dict:
        cur = await self._db.execute("SELECT * FROM detector_state WHERE item_id=?", (item_id,))
        row = await cur.fetchone()
        if not row:
            return dict(_STATE_DEFAULTS)
        return {k: row[k] for k in _STATE_DEFAULTS}

    async def update_detector_state(self, item_id: str, **fields) -> None:
        cur = await self._db.execute("SELECT item_id FROM detector_state WHERE item_id=?", (item_id,))
        if not await cur.fetchone():
            await self._db.execute("INSERT INTO detector_state(item_id) VALUES(?)", (item_id,))
        for k, v in fields.items():
            if k not in _STATE_DEFAULTS:
                raise KeyError(f"unknown detector_state field {k}")
            await self._db.execute(f"UPDATE detector_state SET {k}=? WHERE item_id=?", (v, item_id))
        await self._db.commit()

    async def record_alert(self, event: AlertEvent, fired: bool,
                           suppressed_reason: str | None, src_ts: int) -> None:
        await self._db.execute(
            "INSERT INTO alert_log(item_id,src_ts,cls,direction,magnitude,baseline,current,"
            "severity,fired,suppressed_reason,name,pct_move,price_chaos,price_exalt,liq_tier,wfs)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (event.item_id, src_ts, event.cls, event.direction, event.magnitude,
             event.baseline, event.current, event.severity, int(fired), suppressed_reason,
             event.name, event.pct_move, event.price_chaos, event.price_exalt,
             int(event.liq_tier), event.wfs))
        await self._db.commit()

    async def recent_fired_alerts(self, cls_in: tuple[str, ...], since_ts: int) -> list[dict]:
        """Fired alerts for the dashboard's rolling window, newest first."""
        marks = ",".join("?" * len(cls_in))
        cur = await self._db.execute(
            f"SELECT item_id,name,cls,direction,pct_move,price_chaos,price_exalt,"
            f"liq_tier,src_ts,wfs FROM alert_log WHERE fired=1 AND src_ts>=? "
            f"AND cls IN ({marks}) ORDER BY src_ts DESC",
            (since_ts, *cls_in))
        return [dict(r) for r in await cur.fetchall()]

    async def prune(self, now_ts: int, raw_keep_days: int = 14) -> None:
        cutoff = now_ts - raw_keep_days * 86400
        await self._db.execute("DELETE FROM obs WHERE src_ts < ?", (cutoff,))
        await self._db.execute("DELETE FROM alert_log WHERE src_ts < ?", (cutoff,))
        await self._db.commit()


def _row_to_obs(row) -> Observation:
    return Observation(
        item_id=row["item_id"], league_id=row["league_id"], src_ts=row["src_ts"],
        wall_ts=row["wall_ts"], name=row["name"], category=row["category"],
        is_currency_pair=bool(row["is_currency_pair"]), log_price=row["log_price"],
        price_exalt=row["price_exalt"], volume=row["volume"], vol_daily=row["vol_daily"],
        stock=row["stock"], doi=row["doi"], liq_tier=LiquidityTier(row["liq_tier"]),
        trade_id=row["trade_id"], valid=bool(row["valid"]), gap=bool(row["gap"]),
        base_type=row["base_type"])
