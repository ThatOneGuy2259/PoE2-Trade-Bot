from poe2bot.lootfilter.pricing import PricedItem
from poe2bot.lootfilter.unhide import (
    PRICE_MARKER_PREFIX, UnhideResult, apply_price_overrides, price_marker)

BASE = """# NeverSink header
Show # $type->currency $tier->s !s
\tClass == "Stackable Currency"
\tBaseType == "Divine Orb" "Mirror of Kalandra"
\tSetFontSize 45

Show # $type->gold $tier->stack3lvl !g
\tStackSize >= 400
\tBaseType == "Gold"

Hide # $type->currency $tier->d !d
\tBaseType == "Chance Shard" "Scroll Fragment"

Show # $type->uniques $tier->t1 !u
\tRarity Unique
\tBaseType == "Heavy Belt"
\tSetFontSize 45
"""

CUR = lambda b, c: PricedItem(basetype=b, chaos=c, family="currency")
UNI = lambda b, c, via: PricedItem(basetype=b, chaos=c, family="uniques", via=via)


def test_marker_formats_threshold():
    assert price_marker(1.0) == "#=== Price overrides (>=1c) ==="
    assert price_marker(2.5) == "#=== Price overrides (>=2.5c) ==="


def test_hidden_currency_added_shown_excluded():
    items = [CUR("Chance Shard", 2.0), CUR("Divine Orb", 500.0)]
    res = apply_price_overrides(BASE, items, 1.0)
    assert [i.basetype for i in res.added] == ["Chance Shard"]
    assert res.skipped_shown == 1                       # Divine Orb already shown
    section = res.text[res.text.index(PRICE_MARKER_PREFIX):
                       res.text.index("Show # $type->currency")]
    assert '"Chance Shard"' in section and '"Divine Orb"' not in section


def test_threshold_filters_and_sorts_desc():
    items = [CUR("Chance Shard", 2.0), CUR("Scroll Fragment", 0.5),
             UNI("Wide Belt", 90.0, "The Gnashing Sash")]
    res = apply_price_overrides(BASE, items, 1.0)
    assert [i.basetype for i in res.added] == ["Wide Belt", "Chance Shard"]  # 90 > 2; 0.5 dropped


def test_conditional_show_counts_as_hidden():
    res = apply_price_overrides(BASE, [CUR("Gold", 3.0)], 1.0)   # StackSize-gated Show
    assert [i.basetype for i in res.added] == ["Gold"]


def test_unique_base_hidden_vs_shown():
    # Heavy Belt is shown by a Rarity Unique block -> excluded; Wide Belt unreferenced -> added
    res = apply_price_overrides(
        BASE, [UNI("Heavy Belt", 200.0, "Headhunter"), UNI("Wide Belt", 90.0, "Sash")], 1.0)
    assert [i.basetype for i in res.added] == ["Wide Belt"]
    assert res.skipped_shown == 1
    section = res.text[res.text.index(PRICE_MARKER_PREFIX):
                       res.text.index("Show # $type->currency")]
    assert "Rarity Unique" in section


def test_section_contains_no_hide_and_is_additive():
    items = [CUR("Chance Shard", 2.0), UNI("Wide Belt", 90.0, "Sash")]
    res = apply_price_overrides(BASE, items, 1.0)
    start = res.text.index(PRICE_MARKER_PREFIX)
    end = res.text.index("Show # $type->currency")
    assert "Hide" not in res.text[start:end]
    # additive: removing the inserted span restores the input byte-identically
    assert res.text[:start] + res.text[end:] == BASE


def test_inserts_above_goatsounds_marker_when_present():
    from poe2bot.lootfilter.transplant import OVERRIDE_MARKER
    sounded = BASE.replace("Show # $type->currency",
                           OVERRIDE_MARKER + "\nShow\nBaseType == \"Vaal Orb\"\n\nShow # $type->currency", 1)
    res = apply_price_overrides(sounded, [CUR("Chance Shard", 2.0)], 1.0, analyze=BASE)
    assert res.text.index(PRICE_MARKER_PREFIX) < res.text.index(OVERRIDE_MARKER)


def test_idempotent_when_marker_present():
    res1 = apply_price_overrides(BASE, [CUR("Chance Shard", 2.0)], 1.0)
    res2 = apply_price_overrides(res1.text, [CUR("Chance Shard", 2.0)], 1.0)
    assert res2.text == res1.text and res2.added == [] and res2.skipped_shown == 0


def test_no_qualifying_items_emits_no_marker():
    res = apply_price_overrides(BASE, [CUR("Scroll Fragment", 0.2)], 1.0)
    assert res.text == BASE and res.added == []
