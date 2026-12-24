import pytest
from poe2bot.config import DEFAULT_UA, Settings, user_agent


def test_from_env_minimal_defaults():
    s = Settings.from_env({"DISCORD_TOKEN": "t", "ALERT_CHANNEL_ID": "42"})
    assert s.discord_token == "t" and s.alert_channel_id == 42
    assert s.market_db_path == "./market.db" and s.backfill_hours == 200
    assert s.include_hardcore is False                 # softcore only unless asked
    assert s.portal_enabled and s.portal_host == "127.0.0.1" and s.portal_port == 8787
    assert s.portal_url is None and s.portal_trusted_hops == 0
    assert s.user_agent == DEFAULT_UA


def test_only_the_token_is_required():
    assert Settings.from_env({"DISCORD_TOKEN": "t"}).alert_channel_id is None
    with pytest.raises(ValueError) as e:
        Settings.from_env({})
    assert "DISCORD_TOKEN" in str(e.value)


def test_guild_id_optional_and_parsed():
    assert Settings.from_env({"DISCORD_TOKEN": "t"}).discord_guild_id is None
    assert Settings.from_env({"DISCORD_TOKEN": "t", "DISCORD_GUILD_ID": ""}).discord_guild_id is None
    assert Settings.from_env({"DISCORD_TOKEN": "t", "DISCORD_GUILD_ID": "123"}).discord_guild_id == 123


def test_portal_settings():
    s = Settings.from_env({"DISCORD_TOKEN": "t", "PORTAL_URL": "https://m.example/",
                           "PORTAL_TRUSTED_PROXIES": "1", "PORTAL_ENABLED": "0",
                           "INCLUDE_HARDCORE": "yes", "PORTAL_HOST": "0.0.0.0"})
    assert s.portal_url == "https://m.example" and s.portal_trusted_hops == 1
    assert s.portal_enabled is False and s.include_hardcore is True
    with pytest.raises(ValueError):
        Settings.from_env({"DISCORD_TOKEN": "t", "PORTAL_URL": "javascript:alert(1)"})


def test_user_agent_precedence():
    assert user_agent({"POE2BOT_UA": "a", "POE2SCOUT_UA": "b"}) == "a"
    assert user_agent({"POE2SCOUT_UA": "b"}) == "b"
    assert user_agent({}) == DEFAULT_UA
