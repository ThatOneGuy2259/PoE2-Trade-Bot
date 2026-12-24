"""SQLite persistence for the market core.

Synchronous on purpose: writes are one small batch per hour and reads are served from
MarketService's in-memory state, so there is nothing here worth an async driver.
"""
from __future__ import annotations
import json
import sqlite3
from .pricing import Bar, Rates

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS hour_log (hour INTEGER PRIMARY KEY, ingested_at INTEGER);
CREATE TABLE IF NOT EXISTS rate (
  league TEXT, hour INTEGER, ex_per_div REAL, chaos_per_div REAL,
  PRIMARY KEY (league, hour));
CREATE TABLE IF NOT EXISTS bar (
  league TEXT, item TEXT, hour INTEGER, units INTEGER, ask REAL, bid REAL,
  px_div REAL, px_ex REAL, px_chaos REAL, pv_div REAL, pv_ex REAL, pv_chaos REAL,
  PRIMARY KEY (league, item, hour)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_bar_hour ON bar(hour);
CREATE TABLE IF NOT EXISTS signal (
  league TEXT, item TEXT, hour INTEGER, family TEXT, data TEXT,
  PRIMARY KEY (league, item, hour, family));
CREATE INDEX IF NOT EXISTS ix_signal_hour ON signal(league, hour);
CREATE TABLE IF NOT EXISTS arb (
  league TEXT, hour INTEGER, key TEXT, data TEXT,
  PRIMARY KEY (league, hour, key));
CREATE TABLE IF NOT EXISTS catalog (
  item TEXT PRIMARY KEY, name TEXT, icon TEXT, category TEXT, api_id TEXT);
"""


class MarketStore:
    def __init__(self, path: str):
        self._db = sqlite3.connect(path)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(_SCHEMA)
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    # ---- meta ----
    def get_meta(self, key: str) -> str | None:
        row = self._db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self._db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) "
                         "DO UPDATE SET value=excluded.value", (key, value))
        self._db.commit()

    # ---- hours ----
    def ingested_hours(self, since: int) -> set[int]:
        return {r["hour"] for r in self._db.execute(
            "SELECT hour FROM hour_log WHERE hour>=?", (since,))}

    def save_hour(self, hour: int, ingested_at: int,
                  leagues: dict[str, tuple[Rates, dict[str, Bar]]]) -> None:
        """Persist one ingested hour atomically (all leagues, plus the hour marker)."""
        with self._db:
            for league, (rates, bars) in leagues.items():
                self._db.execute(
                    "INSERT OR REPLACE INTO rate VALUES(?,?,?,?)",
                    (league, hour, rates.ex_per_div, rates.chaos_per_div))
                self._db.executemany(
                    "INSERT OR REPLACE INTO bar VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    [(league, b.item, b.hour, b.units, b.ask, b.bid, *b.px, *b.pv)
                     for b in bars.values()])
            self._db.execute("INSERT OR REPLACE INTO hour_log VALUES(?,?)",
                             (hour, ingested_at))

    def load_bars(self, since: int) -> dict[str, dict[str, list[Bar]]]:
        """{league: {item: [Bar oldest..newest]}} for hours >= since."""
        out: dict[str, dict[str, list[Bar]]] = {}
        for r in self._db.execute(
                "SELECT * FROM bar WHERE hour>=? ORDER BY hour", (since,)):
            out.setdefault(r["league"], {}).setdefault(r["item"], []).append(Bar(
                item=r["item"], hour=r["hour"],
                px=(r["px_div"], r["px_ex"], r["px_chaos"]),
                pv=(r["pv_div"], r["pv_ex"], r["pv_chaos"]),
                units=r["units"], ask=r["ask"], bid=r["bid"]))
        return out

    def load_rates(self, since: int) -> dict[str, dict[int, Rates]]:
        out: dict[str, dict[int, Rates]] = {}
        for r in self._db.execute("SELECT * FROM rate WHERE hour>=?", (since,)):
            out.setdefault(r["league"], {})[r["hour"]] = Rates(r["ex_per_div"],
                                                              r["chaos_per_div"])
        return out

    # ---- signals / arb (opaque JSON payloads keyed for idempotent re-runs) ----
    def save_signals(self, league: str, hour: int, signals: list[dict]) -> None:
        with self._db:
            self._db.execute("DELETE FROM signal WHERE league=? AND hour=?", (league, hour))
            self._db.executemany(
                "INSERT OR REPLACE INTO signal VALUES(?,?,?,?,?)",
                [(league, s["item"], hour, s["family"], json.dumps(s)) for s in signals])

    def load_signals(self, league: str, since: int) -> list[dict]:
        return [json.loads(r["data"]) for r in self._db.execute(
            "SELECT data FROM signal WHERE league=? AND hour>=? ORDER BY hour DESC",
            (league, since))]

    def signal_hours(self, league: str, since: int) -> set[int]:
        v = self.get_meta(f"signals_done:{league}")
        done = set(json.loads(v)) if v else set()
        return {h for h in done if h >= since}

    def mark_signal_hour(self, league: str, hour: int, keep_since: int) -> None:
        done = self.signal_hours(league, keep_since) | {hour}
        self.set_meta(f"signals_done:{league}", json.dumps(sorted(done)))

    def save_arb(self, league: str, hour: int, routes: list[dict]) -> None:
        with self._db:
            self._db.execute("DELETE FROM arb WHERE league=? AND hour=?", (league, hour))
            self._db.executemany(
                "INSERT OR REPLACE INTO arb VALUES(?,?,?,?)",
                [(league, hour, r["key"], json.dumps(r)) for r in routes])

    def load_arb(self, league: str, hour: int) -> list[dict]:
        return [json.loads(r["data"]) for r in self._db.execute(
            "SELECT data FROM arb WHERE league=? AND hour=?", (league, hour))]

    # ---- catalog ----
    def save_catalog(self, rows: list[dict]) -> None:
        with self._db:
            self._db.executemany(
                "INSERT OR REPLACE INTO catalog VALUES(?,?,?,?,?)",
                [(r["item"], r["name"], r.get("icon"), r.get("category"), r.get("api_id"))
                 for r in rows])

    def load_catalog(self) -> dict[str, dict]:
        return {r["item"]: dict(r) for r in self._db.execute("SELECT * FROM catalog")}

    # ---- retention ----
    def prune(self, before: int) -> None:
        with self._db:
            for table in ("bar", "rate", "signal", "arb", "hour_log"):
                self._db.execute(f"DELETE FROM {table} WHERE hour<?", (before,))
