"""What the server admin chose with /setup, plus the bot's own bookkeeping, kept in the
market database's `meta` table so there is one file to back up.

The bot serves one Discord server: one channel, one league, one optional ping role.
"""
from __future__ import annotations
import json
import logging
import os
import sqlite3
from .market.store import MarketStore

log = logging.getLogger("poe2bot.prefs")

DEFAULT_PING_PCT = 25.0
PING_PCT_RANGE = (12.0, 500.0)       # 12% is the detector's own floor


class Prefs:
    def __init__(self, store: MarketStore):
        self._store = store

    def _int(self, key: str) -> int | None:
        raw = self._store.get_meta(key)
        return int(raw) if raw else None

    def _set(self, key: str, value) -> None:
        self._store.set_meta(key, "" if value is None else str(value))

    # ---- chosen with /setup ----
    @property
    def channel_id(self) -> int | None:
        return self._int("discord_channel_id")

    @channel_id.setter
    def channel_id(self, value: int | None) -> None:
        self._set("discord_channel_id", value)

    @property
    def league(self) -> str | None:
        return self._store.get_meta("discord_league") or None

    @league.setter
    def league(self, value: str | None) -> None:
        self._set("discord_league", value)

    @property
    def ping_role_id(self) -> int | None:
        return self._int("discord_ping_role_id")

    @ping_role_id.setter
    def ping_role_id(self, value: int | None) -> None:
        self._set("discord_ping_role_id", value)

    @property
    def ping_pct(self) -> float:
        raw = self._store.get_meta("discord_ping_pct")
        return float(raw) if raw else DEFAULT_PING_PCT

    @ping_pct.setter
    def ping_pct(self, value: float) -> None:
        self._set("discord_ping_pct", value)

    # ---- bookkeeping ----
    @property
    def last_posted_hour(self) -> int:
        return self._int("discord_last_posted_hour") or 0

    @last_posted_hour.setter
    def last_posted_hour(self, value: int) -> None:
        self._set("discord_last_posted_hour", value)

    @property
    def summary_anchor(self) -> tuple[int, int] | None:
        """(channel id, message id) of the pinned summary."""
        raw = self._store.get_meta("discord_summary_msg")
        if not raw or ":" not in raw:
            return None
        channel, message = raw.split(":", 1)
        return int(channel), int(message)

    @summary_anchor.setter
    def summary_anchor(self, value: tuple[int, int] | None) -> None:
        self._set("discord_summary_msg", f"{value[0]}:{value[1]}" if value else None)

    @property
    def ping_anchor(self) -> tuple[int, int] | None:
        """(channel id, message id) of the last ping line, so the next one replaces it."""
        raw = self._store.get_meta("discord_ping_msg")
        if not raw or ":" not in raw:
            return None
        channel, message = raw.split(":", 1)
        return int(channel), int(message)

    @ping_anchor.setter
    def ping_anchor(self, value: tuple[int, int] | None) -> None:
        self._set("discord_ping_msg", f"{value[0]}:{value[1]}" if value else None)

    @property
    def feed_stale_since(self) -> int:
        """Non-zero while a 'feed is stale' notice is outstanding."""
        return self._int("discord_feed_stale_since") or 0

    @feed_stale_since.setter
    def feed_stale_since(self, value: int) -> None:
        self._set("discord_feed_stale_since", value or None)

    @property
    def legacy_messages(self) -> list[tuple[int, int]]:
        """Pinned dashboard messages left behind by the pre-overhaul bot."""
        raw = self._store.get_meta("discord_legacy_messages")
        return [tuple(x) for x in json.loads(raw)] if raw else []

    @legacy_messages.setter
    def legacy_messages(self, value: list[tuple[int, int]]) -> None:
        self._set("discord_legacy_messages", json.dumps(value) if value else None)


def migrate_legacy(prefs: Prefs, legacy_db_path: str, env_channel_id: int | None) -> None:
    """First start on the new core: carry the alert channel over from the old database
    (or the ALERT_CHANNEL_ID default) and note the old pinned dashboard messages so the
    notifier can remove them. Runs once; later starts are a no-op."""
    store = prefs._store
    if store.get_meta("discord_migrated"):
        return
    channel, anchors = env_channel_id, []
    if os.path.exists(legacy_db_path):
        try:
            db = sqlite3.connect(f"file:{legacy_db_path}?mode=ro", uri=True)
            try:
                rows = dict(db.execute("SELECT key, value FROM settings").fetchall())
            finally:
                db.close()
            if rows.get("alert_channel_id"):
                channel = int(rows["alert_channel_id"])
            for key, value in rows.items():
                if key.startswith("dash_msg_") and value and ":" in value:
                    ch, msg = value.split(":", 1)
                    anchors.append((int(ch), int(msg)))
        except (sqlite3.Error, ValueError) as e:
            log.warning("could not read the old database %s: %s", legacy_db_path, e)
    if channel and prefs.channel_id is None:
        prefs.channel_id = channel
    if anchors:
        prefs.legacy_messages = anchors
    store.set_meta("discord_migrated", "1")
    log.info("first start on the new core: channel=%s, %d old dashboard message(s) to remove",
             channel, len(anchors))
