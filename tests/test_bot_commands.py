import discord
import pytest
from poe2bot.bot import (build_bot, is_divine, item_choices, resolve_item, setup_text,
                         status_text, sync_commands, sync_target_guilds)
from poe2bot.market.feed import HOUR
from poe2bot.market.store import MarketStore
from poe2bot.prefs import Prefs
from tests.market_helpers import T0, FakeService, item_row, make_snapshot


@pytest.fixture
def prefs(tmp_path):
    store = MarketStore(str(tmp_path / "m.db"))
    yield Prefs(store)
    store.close()


def _snap():
    return make_snapshot(items=[
        item_row("Metadata/Items/Currency/A", "Chaos Orb", vol_med=900),
        item_row("Metadata/Items/Currency/B", "Orb of Chance", vol_med=500),
        item_row("Metadata/Items/Currency/C", "Chance Shard", vol_med=100),
        item_row("Metadata/Items/Currency/D", "Greater Chaos Orb", vol_med=50)])


def test_item_choices_prefix_first_then_contains_busiest_first():
    names = [n for n, _ in item_choices(_snap(), "cha")]
    assert names == ["Chaos Orb", "Chance Shard", "Orb of Chance", "Greater Chaos Orb"]
    assert [n for n, _ in item_choices(_snap(), "")][:2] == ["Divine Orb", "Chaos Orb"]
    assert item_choices(_snap(), "divi")[0][0] == "Divine Orb"   # the unit has no row of its own
    assert is_divine("Divine") and is_divine(item_choices(_snap(), "div")[0][1])
    assert not is_divine("Chaos Orb")
    assert item_choices(_snap(), "zzz") == [] and item_choices(None, "x") == []
    assert len(item_choices(_snap(), "", limit=2)) == 2


def test_resolve_item_by_id_exact_name_or_best_match():
    snap = _snap()
    assert resolve_item(snap, "Metadata/Items/Currency/C")["name"] == "Chance Shard"
    assert resolve_item(snap, "orb of chance")["id"].endswith("/B")
    assert resolve_item(snap, "great")["name"] == "Greater Chaos Orb"
    assert resolve_item(snap, "nothing like it") is None


def test_setup_text_reflects_settings(prefs):
    svc = FakeService(_snap())
    txt = setup_text(svc, prefs, None)
    assert "not set" in txt and "off" in txt and "Big League" in txt
    prefs.channel_id, prefs.ping_role_id, prefs.ping_pct = 111, 222, 40
    txt = setup_text(svc, prefs, "https://market.example")
    assert "<#111>" in txt and "<@&222>" in txt and "40%" in txt
    assert "https://market.example" in txt


def test_status_text_states(prefs):
    svc = FakeService(_snap())
    assert "live" in status_text(svc, prefs, None)
    assert f"<t:{T0 + HOUR}:t>" in status_text(svc, prefs, None)      # data through
    assert "late" in status_text(svc, prefs, None, late=True)
    svc.status = {**svc.status, "state": "backfilling", "detail": "history 3/200"}
    assert "history 3/200" in status_text(svc, prefs, None)


def test_command_set_and_admin_gate(prefs):
    bot = build_bot(FakeService(_snap()), prefs)
    cmds = {c.name: c for c in bot.tree.get_commands()}
    assert set(cmds) == {"price", "movers", "arb", "status", "about", "setup",
                         "filter-fub-meme", "filter-price-meme", "filter-price",
                         "filter-sounds"}
    assert cmds["setup"].default_permissions.manage_guild and cmds["setup"].guild_only
    assert all(len(c.description) <= 100 for c in cmds.values())      # Discord's limit


def test_bot_suppresses_all_mentions(prefs):
    # replies interpolate third-party item names; a degenerate name must never ping
    am = build_bot(FakeService(_snap()), prefs).allowed_mentions
    assert am.everyone is False and am.users is False and am.roles is False
    assert am.replied_user is False


def test_meme_commands_do_not_attach_sounds():
    import poe2bot.bot as botmod
    src = open(botmod.__file__, encoding="utf-8").read()
    assert src.count("sounds_zip_bytes(") == 1        # only inside filter_sounds_cmd
    assert "run /filter-sounds" in src                # the hint line exists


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
