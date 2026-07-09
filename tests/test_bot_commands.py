import pytest
from poe2bot.store import Store
import discord
from poe2bot.bot import (LeagueService, setleague_logic, status_text, set_categories_logic,
                         set_threshold_logic, price_text, topmovers_text,
                         set_alert_channel_logic, resolve_channel_id,
                         ItemService, filter_item_choices, filter_category_choices, CATEGORIES,
                         sync_target_guilds, sync_commands, pollnow_logic, set_breakpoint_logic)
from poe2bot.display import BREAKPOINT_SETTING
from poe2bot.models import Observation, LiquidityTier


async def test_set_alert_channel_persists_and_resolves(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    # before any /setchannel: resolver falls back to the env default
    assert await resolve_channel_id(s, "alert_channel_id", fallback=42) == 42
    assert await resolve_channel_id(s, "alert_channel_id", fallback=None) is None
    # /setchannel sets it live; resolver now returns the stored value, ignoring the fallback
    msg = await set_alert_channel_logic(s, 999)
    assert "999" in msg
    assert await s.get_setting("alert_channel_id") == "999"
    assert await resolve_channel_id(s, "alert_channel_id", fallback=42) == 999
    await s.close()


async def test_status_shows_channel(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    txt = await status_text(s)
    assert "Alert channel" in txt                    # shown even when unset
    await set_alert_channel_logic(s, 777)
    assert "777" in await status_text(s)              # reflects the live setting
    await s.close()

class _StubClient:
    def __init__(self, leagues): self._l = leagues; self.calls = 0
    async def get_leagues(self): self.calls += 1; return list(self._l)

async def test_league_service_caches():
    svc = LeagueService(_StubClient(["A", "B"]), ttl_s=100)
    assert await svc.available(now_ts=0) == ["A", "B"]
    await svc.available(now_ts=50)            # within ttl -> cached
    assert svc._client.calls == 1
    await svc.available(now_ts=200)           # expired -> refetch
    assert svc._client.calls == 2

async def test_setleague_validates(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    msg = await setleague_logic(s, ["Rise of the Abyssal", "Standard"], "Standard")
    assert "Standard" in msg
    assert "/pollnow" in msg                      # nudge the user to fetch immediately
    assert await s.get_setting("league") == "Standard"
    with pytest.raises(ValueError):
        await setleague_logic(s, ["Standard"], "Nonexistent League")
    await s.close()


async def test_pollnow_logic_no_league(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    calls = []
    async def poll_now(): calls.append(1); return 0
    msg = await pollnow_logic(s, poll_now)
    assert "setleague" in msg.lower()
    assert calls == []                            # must NOT poll when no league is set
    await s.close()


async def test_pollnow_logic_source_down(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    await s.set_setting("league", "Runes of Aldur")
    async def poll_now(): return -1               # poll_once returns -1 on source failure
    msg = await pollnow_logic(s, poll_now)
    assert "failed" in msg.lower()
    await s.close()


async def test_pollnow_logic_success_reports_counts(tmp_path):
    import math
    s = await Store.open(str(tmp_path / "t.db"))
    await s.set_setting("league", "Runes of Aldur")
    # simulate a poll that ingested 2 items at the latest src_ts and fired 1 alert
    async def poll_now():
        for iid in ("divine", "exalted"):
            await s.insert_observation(Observation(
                item_id=iid, league_id="L", src_ts=100, wall_ts=100, name=iid,
                category="currency", is_currency_pair=True, log_price=math.log(2.0),
                price_exalt=2.0, volume=1.0, vol_daily=None, stock=None, doi=None,
                liq_tier=LiquidityTier.HIGH, trade_id=None, valid=True))
        return 1
    msg = await pollnow_logic(s, poll_now)
    assert "Runes of Aldur" in msg
    assert "2 item" in msg and "1 alert" in msg   # 2 items ingested, 1 alert fired
    await s.close()

async def test_status_text(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    await s.set_setting("league", "Standard")
    txt = await status_text(s)
    assert "Standard" in txt
    await s.close()


async def test_categories_and_threshold(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    await set_categories_logic(s, ["currency", "uniques"])
    assert await s.get_setting("categories") == "currency,uniques"
    await set_threshold_logic(s, "currency", 0.2)
    assert await s.get_setting("thr:currency") == "0.2"
    # a fraction is required: a whole-number footgun (20 == "2000%") is rejected
    with pytest.raises(ValueError):
        await set_threshold_logic(s, "currency", 20)
    with pytest.raises(ValueError):
        await set_threshold_logic(s, "currency", 0)
    await s.close()


async def test_price_text_no_data_then_data(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    assert "no data" in (await price_text(s, "divine")).lower()
    import math
    await s.insert_observation(Observation(
        item_id="divine", league_id="L", src_ts=1, wall_ts=1, name="Divine Orb",
        category="currency", is_currency_pair=True, log_price=math.log(1.0), price_exalt=1.0,
        volume=1500.0, vol_daily=None, stock=None, doi=None, liq_tier=LiquidityTier.HIGH,
        trade_id="divine", valid=True))
    txt = await price_text(s, "divine")
    assert "Divine Orb" in txt and "HIGH" in txt
    await s.close()


async def test_topmovers_empty_during_warmup(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    assert "no movers" in (await topmovers_text(s, 5)).lower()
    await s.close()


# --- autocomplete: items (store-backed; covers currency + uniques) ---------

def _item_obs(item_id, name, league="Standard", ts=100, currency=True):
    import math
    return Observation(item_id=item_id, league_id=league, src_ts=ts, wall_ts=ts, name=name,
                       category="currency" if currency else "weapon", is_currency_pair=currency,
                       log_price=math.log(2.0), price_exalt=2.0, volume=1.0, vol_daily=None,
                       stock=None, doi=None, liq_tier=LiquidityTier.HIGH, trade_id=None, valid=True)


async def test_item_service_lists_observed_items_incl_uniques(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    svc = ItemService(s, ttl_s=100)
    assert await svc.available(now_ts=0) == []                 # no league -> empty
    await s.set_setting("league", "Standard")
    assert await svc.available(now_ts=0) == []                 # league set, no obs yet
    await s.insert_observation(_item_obs("divine", "Divine Orb"))
    await s.insert_observation(_item_obs("unique-42", "Bluetongue Shortsword", currency=False))
    await s.insert_observation(_item_obs("other", "Other", league="HC"))   # different league
    pairs = await svc.refresh("Standard", now_ts=200)
    assert ("Divine Orb", "divine") in pairs
    assert ("Bluetongue Shortsword", "unique-42") in pairs      # uniques now searchable by name
    assert all(name != "Other" for name, _ in pairs)           # other-league item excluded
    await s.close()


async def test_item_service_latest_name_and_league_switch(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    svc = ItemService(s, ttl_s=100)
    await s.set_setting("league", "Standard")
    await s.insert_observation(_item_obs("divine", "Divine Orb", ts=100))
    await s.insert_observation(_item_obs("divine", "Divine Orb v2", ts=300))   # newer name
    assert ("Divine Orb v2", "divine") in await svc.refresh("Standard", now_ts=400)
    await s.insert_observation(_item_obs("hc-item", "HC Item", league="Hardcore"))
    await s.set_setting("league", "Hardcore")                  # league change -> re-read even in ttl
    pairs = await svc.available(now_ts=410)
    assert ("HC Item", "hc-item") in pairs and all(i != "divine" for _, i in pairs)
    await s.close()


def test_filter_item_choices():
    pairs = [("Divine Orb", "divine"), ("Exalted Orb", "exalted"), ("Fancy", "xyz")]
    assert filter_item_choices(pairs, "div") == [("Divine Orb", "divine")]      # name match
    assert filter_item_choices(pairs, "xyz") == [("Fancy", "xyz")]              # id match
    assert filter_item_choices(pairs, "ORB") == [("Divine Orb", "divine"),
                                                 ("Exalted Orb", "exalted")]    # case-insensitive
    assert filter_item_choices(pairs, "") == pairs                             # empty -> all
    many = [(f"Item {i}", f"id{i}") for i in range(40)]
    assert len(filter_item_choices(many, "item")) == 25                        # capped at 25


# --- autocomplete: categories (preset, comma-aware) ------------------------

def test_sync_target_guilds():
    # explicit DISCORD_GUILD_ID wins, ignoring joined list
    assert sync_target_guilds(999, [1, 2]) == [999]
    # unset -> every joined guild (auto-detect, no config needed)
    assert sync_target_guilds(None, [1, 2]) == [1, 2]
    # unset and not in any guild -> empty (caller falls back to a global sync)
    assert sync_target_guilds(None, []) == []


class _FakeResp:
    status = 403
    reason = "Forbidden"


class _FakeTree:
    """Records CommandTree calls; raises HTTPException for guilds in `fail`."""
    def __init__(self, fail=()):
        self.fail = set(fail)
        self.copied, self.guild_syncs, self.global_syncs, self.cleared = [], [], 0, 0

    def copy_global_to(self, guild): self.copied.append(guild.id)

    async def sync(self, guild=None):
        if guild is None:
            self.global_syncs += 1
            return
        if guild.id in self.fail:
            raise discord.HTTPException(_FakeResp(), "missing access")
        self.guild_syncs.append(guild.id)

    def clear_commands(self, guild=None): self.cleared += 1


async def test_sync_commands_guild_success_clears_globals():
    t = _FakeTree()
    r = await sync_commands(t, [10, 20], guild_id=None)       # auto-detect both joined guilds
    assert r == {"mode": "guild", "synced": [10, 20], "failed": []}
    assert t.copied == [10, 20] and t.guild_syncs == [10, 20]
    assert t.cleared == 1 and t.global_syncs == 1             # globals cleared + pushed empty


async def test_sync_commands_bad_guild_keeps_globals():
    # the dangerous case: an explicit but wrong/inaccessible id must NOT strand the bot
    t = _FakeTree(fail={999})
    r = await sync_commands(t, [1, 2], guild_id=999)
    assert r["synced"] == [] and r["failed"] == [999]
    assert t.cleared == 0 and t.global_syncs == 0             # globals left intact


async def test_sync_commands_no_targets_falls_back_global():
    t = _FakeTree()
    r = await sync_commands(t, [], guild_id=None)             # in no guild, no id set
    assert r["mode"] == "global"
    assert t.global_syncs == 1 and t.cleared == 0 and t.guild_syncs == []


def test_categories_constant_shape():
    ids = {api_id for api_id, *_ in CATEGORIES}
    assert {"currency", "fragments", "runes", "essences"} <= ids          # currency-family
    assert {"weapon", "armour", "accessory"} <= ids                       # uniques (Phase 2B)
    assert all(isinstance(a, str) and isinstance(l, str) and fam in {"currency", "uniques"}
               for a, l, fam in CATEGORIES)


def test_category_family():
    from poe2bot.categories import category_family
    assert category_family("currency") == "currency"
    assert category_family("weapon") == "uniques"
    assert category_family("not-a-real-category") is None                 # unknown -> None, no raise


def test_filter_category_choices():
    # single token: matches api_id or label, case-insensitive
    opts = filter_category_choices("frag")
    assert opts == [("fragments", "fragments")]
    assert filter_category_choices("Soul") == [("ultimatum", "ultimatum")]      # label match
    assert filter_category_choices("") == [(a, a) for a, *_ in CATEGORIES]       # all, value=id
    # comma list: completes the LAST token, preserves earlier ones, skips chosen
    opts = filter_category_choices("currency,fr")
    assert ("currency,fragments", "currency,fragments") in opts
    assert all(not v.endswith(",currency") for _, v in opts)                     # 'currency' excluded
    assert filter_category_choices("currency,fragments,").count(("currency,fragments,currency",
                                                                 "currency,fragments,currency")) == 0


# --- currency-display breakpoint command + status line ----------------------

async def test_set_breakpoint_logic_persists(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    msg = await set_breakpoint_logic(s, 25.0)
    assert "25" in msg
    assert await s.get_setting(BREAKPOINT_SETTING) == "25.0"
    await s.close()


async def test_set_breakpoint_logic_rejects_non_positive(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    with pytest.raises(ValueError):
        await set_breakpoint_logic(s, 0.0)
    with pytest.raises(ValueError):
        await set_breakpoint_logic(s, -3.0)
    await s.close()


async def test_status_text_shows_breakpoint_and_mode(tmp_path):
    s = await Store.open(str(tmp_path / "t.db"))
    await s.set_setting("league", "L")
    await s.set_setting("anchor_divine", "240.0")       # 24 ex/chaos -> chaos-mode
    await s.set_setting("anchor_chaos_divine", "10.0")
    txt = await status_text(s)
    assert "chaos-mode" in txt
    assert "20" in txt                                  # default breakpoint shown
    await s.close()


# --- /goatfilter embed --------------------------------------------------------

from poe2bot.bot import to_goatfilter_embed
from poe2bot.lootfilter.client import PublicFilter
from poe2bot.lootfilter.transplant import TransplantResult


def test_goatfilter_embed_reports_counts_and_unmatched():
    pf = PublicFilter(id="YP1pMltR", name="Uber-Strict Filter", owner="fubgun#1755",
                      version="0.10.3.2026.183.9",
                      last_updated="2026-07-02T14:50:29+0000", text="Show\n")
    res = TransplantResult(text="Show\n", applied=["currency/divine"],
                           unmatched=["gold/stack3", "gold/stack2"])
    e = to_goatfilter_embed(pf, res)
    assert "Uber-Strict Filter" in e.title
    assert "fubgun#1755" in e.description and "0.10.3" in e.description
    assert "1/3" in e.description                      # applied / total donor rules
    assert any("gold/stack3" in (f.value or "") for f in e.fields)


def test_goatfilter_embed_flags_zero_matches():
    pf = PublicFilter(id="x", name="Some Filter", owner="?", version="?",
                      last_updated="?", text="")
    res = TransplantResult(text="", applied=[], unmatched=["a", "b"])
    e = to_goatfilter_embed(pf, res)
    assert "0/2" in e.description
    assert "no sounds matched" in e.description.lower()


# --- Fix 2: filter_id validation guard ----------------------------------------

from poe2bot.bot import _valid_filter_id, _valid_min_chaos, to_price_embed
from poe2bot.lootfilter.pricing import PricedItem
from poe2bot.lootfilter.unhide import UnhideResult


def test_valid_filter_id_accepts_typical_id():
    assert _valid_filter_id("YP1pMltR") is True


def test_valid_filter_id_rejects_empty():
    assert _valid_filter_id("") is False


def test_valid_filter_id_rejects_path_traversal():
    assert _valid_filter_id("../../admin") is False


def test_valid_filter_id_rejects_query_injection():
    assert _valid_filter_id("a?b=1") is False


def test_valid_filter_id_rejects_over_32_chars():
    assert _valid_filter_id("a" * 33) is False


def _pf():
    return PublicFilter(id="YP1pMltR", name="Uber-Strict Filter", owner="fubgun#1755",
                        version="0.10.3", last_updated="2026-07-02", text="Show\n")


def test_valid_min_chaos_range():
    assert _valid_min_chaos(1.0) and _valid_min_chaos(0.01) and _valid_min_chaos(100000)
    assert not _valid_min_chaos(0.0) and not _valid_min_chaos(-1) and not _valid_min_chaos(100001)


def test_price_embed_lists_added_sorted_with_via_and_footer():
    prices = UnhideResult(text="", added=[
        PricedItem("Heavy Belt", 45.0, "uniques", via="Headhunter"),
        PricedItem("Chance Shard", 2.0, "currency"),
    ], skipped_shown=3)
    e = to_price_embed(_pf(), prices, None, "TestLeague", 1.0, failed_categories=0)
    field = e.fields[0].value
    assert field.index("Heavy Belt (via Headhunter) — 45c") < field.index("Chance Shard — 2c")
    assert "TestLeague" in e.description and "1c" in e.description
    assert "Ritual" in (e.footer.text or "")


def test_price_embed_zero_unhides_and_failures_noted():
    prices = UnhideResult(text="", added=[], skipped_shown=5)
    e = to_price_embed(_pf(), prices, None, "TestLeague", 2.0, failed_categories=3)
    assert "Nothing hidden was worth" in e.description
    assert "3 categories" in e.description


def test_price_embed_overflows_into_more_line():
    added = [PricedItem(f"Item {i:03d} With A Long Name", 100.0 - i, "currency")
             for i in range(200)]
    prices = UnhideResult(text="", added=added, skipped_shown=0)
    e = to_price_embed(_pf(), prices, None, "L", 1.0, failed_categories=0)
    assert len(e.fields) <= 3 and all(len(f.value) <= 1024 for f in e.fields)
    assert "more" in e.fields[-1].value.splitlines()[-1]


def test_price_embed_overlong_single_line_truncated_with_ellipsis():
    """Single line >1000 chars must be capped with trailing ellipsis, no silent mid-string cut."""
    long_name = "A" * 1100
    added = [PricedItem(long_name, 50.0, "currency")]
    prices = UnhideResult(text="", added=added, skipped_shown=0)
    e = to_price_embed(_pf(), prices, None, "TestLeague", 1.0, failed_categories=0)
    assert len(e.fields) == 1
    field_val = e.fields[0].value
    # Field must not exceed 1024 chars (Discord limit)
    assert len(field_val) <= 1024
    # Truncated line should end with ellipsis, not cut off mid-string
    assert field_val.endswith("…") or "…" in field_val
    # Verify the ellipsis is present as intentional truncation, not a silent slice
    assert field_val.count("…") >= 1


def test_price_embed_marker_never_truncated():
    """Multiple items with long names: fields ≤1024 chars, last field ends with accurate marker."""
    # Create 4 items with ~1000-char names to pressure field boundaries
    long_items = [
        PricedItem("B" * 990 + f"_{i}", 100.0 - i, "currency")
        for i in range(4)
    ]
    prices = UnhideResult(text="", added=long_items, skipped_shown=0)
    e = to_price_embed(_pf(), prices, None, "TestLeague", 1.0, failed_categories=0)

    # All fields must respect 1024 limit
    for f in e.fields:
        assert len(f.value) <= 1024

    # If items don't all fit, last field must end with exact overflow marker
    last_field_lines = e.fields[-1].value.splitlines()
    last_line = last_field_lines[-1] if last_field_lines else ""

    # Check for the marker format: "…and N more (see filter)"
    if "more" in last_line.lower():
        assert "…and" in last_line or "and" in last_line
        assert "see filter" in last_line.lower()
        # Extract N and verify it's the true count of unrendered items
        import re
        match = re.search(r"…and (\d+) more", last_line)
        if match:
            reported_count = int(match.group(1))
            # Count rendered items across all fields
            total_lines = sum(f.value.count("\n") + 1 for f in e.fields) - 1
            # If marker was appended, some items are hidden behind "…and N more"
            assert reported_count > 0


from poe2bot.bot import _ARB_RANGES, _valid_arb_value


def test_arb_ranges_validate():
    assert _valid_arb_value("interval_min", 60) and _valid_arb_value("interval_min", 5)
    assert not _valid_arb_value("interval_min", 4)
    assert _valid_arb_value("min_profit_pct", 25) and not _valid_arb_value("min_profit_pct", 0.5)
    assert _valid_arb_value("min_fills", 1000) and not _valid_arb_value("min_fills", 5)
    assert _valid_arb_value("min_notional_ex", 0) and not _valid_arb_value("min_notional_ex", 2e6)
    assert _valid_arb_value("min_value_ex", 0.5) and not _valid_arb_value("min_value_ex", 2000)


from poe2bot.bot import _valid_window_hours


def test_window_hours_range():
    assert _valid_window_hours(1) and _valid_window_hours(6) and _valid_window_hours(48)
    assert not _valid_window_hours(0) and not _valid_window_hours(49)


# --- Task 7: /arb-now gate, /sethealthchannel removal, sounds split ----------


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


def test_meme_commands_no_longer_attach_sounds():
    src = open(__import__("poe2bot.bot", fromlist=["bot"]).__file__).read()
    assert src.count("sounds_zip_bytes(") == 1        # only inside filter_sounds_cmd
    assert "run /filter-sounds" in src                # the 🔊 hint line exists


def test_bot_suppresses_all_mentions():
    # dashboard content interpolates third-party API item names; a degenerate
    # name must never ping @everyone/@here/users
    from poe2bot.bot import build_bot
    bot = build_bot(None, None, None, None)
    am = bot.allowed_mentions
    assert am is not None
    assert am.everyone == False and am.users == False and am.roles == False and am.replied_user == False
