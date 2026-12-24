"""Process configuration, read once from the environment. Everything a server admin tunes
at runtime (channel, league, ping role, ping size) lives in `prefs.py` and is set with
/setup, not here."""
from __future__ import annotations
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_UA = "poe2bot/2.0 (contact: unset)"


def user_agent(env: Mapping[str, str]) -> str:
    """GGG asks for an identifiable User-Agent with a contact address."""
    return env.get("POE2BOT_UA") or env.get("POE2SCOUT_UA") or DEFAULT_UA


def _flag(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    discord_token: str
    discord_guild_id: int | None     # optional: sync slash commands to this guild only
    alert_channel_id: int | None     # optional first-run default; /setup overrides it
    user_agent: str
    market_db_path: str
    legacy_db_path: str              # the pre-overhaul database, read once for its channel
    backfill_hours: int
    include_hardcore: bool
    dead_man_url: str | None
    portal_enabled: bool
    portal_host: str
    portal_port: int
    portal_url: str | None           # public address, used for links in Discord messages
    portal_trusted_hops: int         # reverse proxies in front of the portal
    portal_rate_per_min: int

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        if not env.get("DISCORD_TOKEN"):
            raise ValueError("missing required env vars: DISCORD_TOKEN")
        alert = env.get("ALERT_CHANNEL_ID")
        guild = env.get("DISCORD_GUILD_ID")
        url = (env.get("PORTAL_URL") or "").strip().rstrip("/")
        if url and not url.startswith(("https://", "http://")):
            raise ValueError("PORTAL_URL must start with https:// or http://")
        return cls(
            discord_token=env["DISCORD_TOKEN"],
            discord_guild_id=int(guild) if guild else None,
            alert_channel_id=int(alert) if alert else None,
            user_agent=user_agent(env),
            market_db_path=env.get("MARKET_DB_PATH", "./market.db"),
            legacy_db_path=env.get("DB_PATH", "./poe2bot.db"),
            backfill_hours=int(env.get("BACKFILL_HOURS", "200")),
            include_hardcore=_flag(env, "INCLUDE_HARDCORE", False),
            dead_man_url=env.get("DEAD_MAN_URL") or None,
            portal_enabled=_flag(env, "PORTAL_ENABLED", True),
            portal_host=env.get("PORTAL_HOST", "127.0.0.1"),
            portal_port=int(env.get("PORTAL_PORT", "8787")),
            portal_url=url or None,
            portal_trusted_hops=int(env.get("PORTAL_TRUSTED_PROXIES", "0")),
            portal_rate_per_min=int(env.get("PORTAL_RATE_PER_MIN", "120")),
        )
