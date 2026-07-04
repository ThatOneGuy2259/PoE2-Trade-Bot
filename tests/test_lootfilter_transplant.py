from poe2bot.lootfilter.transplant import (
    OverrideBlock, SoundRule, donor_override_blocks, donor_sound_map, split_blocks)

TAGGED_DONOR = """# header comment
Show # %D6 $type->gold $tier->stack3 !gold_pilehuge
\tStackSize >= 5000
\tBaseType == "Gold"
\tPlayEffect Orange
CustomAlertSound "mr-krabs.mp3" 300

Show # %D5 $type->currency $tier->divine
\tBaseType == "Divine Orb"
\tPlayAlertSound 1 300
"""

UNTAGGED_DONOR = """Show
Class Currency
BaseType == "Vaal Orb" "Orb of Chance" "Chance Shard"
SetTextColor 255 255 255 255
CustomAlertSound "no-d-no-balls.mp3" 300
"""


def test_split_blocks_is_lossless_and_keeps_preamble():
    blocks = split_blocks(TAGGED_DONOR)
    assert "".join(blocks) == TAGGED_DONOR
    assert blocks[0].startswith("# header")
    assert blocks[1].startswith("Show # %D6")
    assert len(blocks) == 3


def test_donor_sound_map_tagged_block():
    rules = donor_sound_map(TAGGED_DONOR)
    assert rules[("gold", "stack3")].sound_line == 'CustomAlertSound "mr-krabs.mp3" 300'
    assert rules[("gold", "stack3")].label == "gold/stack3"
    # the divine block has no CustomAlertSound -> not in the map
    assert ("currency", "divine") not in rules
    # untagged blocks never land in the tag map
    assert donor_sound_map(UNTAGGED_DONOR) == {}


def test_donor_override_blocks_extracts_untagged_custom_rules():
    overrides = donor_override_blocks(UNTAGGED_DONOR)
    assert len(overrides) == 1
    ob = overrides[0]
    assert ob.basetypes == frozenset({"Vaal Orb", "Orb of Chance", "Chance Shard"})
    assert ob.label == "Chance Shard, Orb of Chance, Vaal Orb"
    assert ob.text.startswith("Show") and 'CustomAlertSound "no-d-no-balls.mp3"' in ob.text
    # tagged donor blocks never become overrides
    assert donor_override_blocks(TAGGED_DONOR) == []


# Tests for apply_sounds
from poe2bot.lootfilter.transplant import apply_sounds

TARGET = """# NeverSink header
Show # %D6 $type->gold $tier->stack3 !x
\tStackSize >= 5000
\tBaseType == "Gold"
\tPlayAlertSound 6 300
\tPlayEffect Orange
# trailing comment

Show # %D5 $type->jewels $tier->rare !y
\tRarity Rare
\tPlayAlertSoundPositional 1 300

Show # %D5 $type->jewels $tier->rare !y2
\tRarity Rare
\tItemLevel >= 80

Hide # %H3 $type->gold $tier->any
\tBaseType == "Gold"
"""

RULES = {
    ("gold", "stack3"): SoundRule("gold/stack3", 'CustomAlertSound "kaching.mp3" 300'),
    ("jewels", "rare"): SoundRule("jewels/rare", 'CustomAlertSound "rizz.mp3" 300'),
    ("gold", "any"): SoundRule("gold/any", 'CustomAlertSound "never.mp3" 300'),
    ("currency", "gone"): SoundRule("currency/gone", 'CustomAlertSound "x.mp3" 300'),
}


def test_apply_sounds_matches_tags_and_removes_play_alert_sound():
    res = apply_sounds(TARGET, RULES)
    assert 'CustomAlertSound "kaching.mp3" 300' in res.text
    assert "PlayAlertSound" not in res.text        # removed from matched blocks
    assert "PlayEffect Orange" in res.text         # everything else untouched


def test_apply_sounds_applies_one_rule_to_multiple_blocks():
    res = apply_sounds(TARGET, RULES)
    assert res.text.count('CustomAlertSound "rizz.mp3" 300') == 2
    assert "jewels/rare" in res.applied


def test_apply_sounds_never_touches_hide_blocks():
    res = apply_sounds(TARGET, RULES)
    hide = res.text[res.text.index("Hide") :]
    assert "CustomAlertSound" not in hide
    assert "gold/any" in res.unmatched


def test_apply_sounds_reports_every_rule_exactly_once():
    res = apply_sounds(TARGET, RULES)
    assert "currency/gone" in res.unmatched
    assert sorted(res.applied + res.unmatched) == sorted(r.label for r in RULES.values())


def test_apply_sounds_inserts_before_trailing_comments():
    res = apply_sounds(TARGET, RULES)
    assert res.text.index('CustomAlertSound "kaching.mp3"') < res.text.index("# trailing comment")


def test_apply_sounds_is_idempotent():
    once = apply_sounds(TARGET, RULES)
    twice = apply_sounds(once.text, RULES)
    assert twice.text == once.text
    assert twice.applied == once.applied


def test_apply_sounds_visibility_unchanged():
    res = apply_sounds(TARGET, RULES)
    strip = lambda t: [ln for ln in t.split("\n")
                       if ln.lstrip().startswith(("Show", "Hide", "BaseType", "StackSize", "Rarity"))]
    assert strip(res.text) == strip(TARGET)


# Tests for transplant orchestrator
from poe2bot.lootfilter.transplant import OVERRIDE_MARKER, transplant

DONOR = """# donor header
Show
Class Currency
BaseType == "Vaal Orb" "Orb of Chance" "Chance Shard"
CustomAlertSound "no-d.mp3" 300

Show
BaseType == "Mirror of Kalandra"
CustomAlertSound "magus.mp3" 300

Show # $type->gold $tier->stack3 !x
\tBaseType == "Gold"
CustomAlertSound "kaching.mp3" 300
"""

TARGET2 = """# NeverSink header
Show # %D6 $type->gold $tier->stack3 !x
\tStackSize >= 5000
\tBaseType == "Gold"
\tPlayAlertSound 6 300

Show # $type->currency $tier->s !s
\tBaseType == "Divine Orb" "Mirror of Kalandra" "Vaal Orb" "Orb of Chance"

Hide # %H5 $type->currency $tier->d !d
\tBaseType == "Chance Shard"
"""


def test_transplant_prepends_overrides_above_first_block():
    res = transplant(TARGET2, DONOR)
    assert OVERRIDE_MARKER in res.text
    assert res.text.index(OVERRIDE_MARKER) < res.text.index("Show # %D6")
    assert res.text.index("# NeverSink header") < res.text.index(OVERRIDE_MARKER)
    assert 'CustomAlertSound "magus.mp3" 300' in res.text


def test_transplant_strips_hidden_basetypes_from_overrides():
    res = transplant(TARGET2, DONOR)
    override_zone = res.text[: res.text.index("Show # %D6")]
    assert '"Chance Shard"' not in override_zone      # first ref in target is a Hide
    assert '"Vaal Orb"' in override_zone and '"Orb of Chance"' in override_zone
    # the Hide block itself is untouched
    assert 'BaseType == "Chance Shard"' in res.text


def test_transplant_drops_override_when_all_basetypes_hidden():
    target = 'Hide # x\n\tBaseType == "Vaal Orb" "Orb of Chance" "Chance Shard"\n'
    donor = ('Show\nBaseType == "Vaal Orb" "Orb of Chance" "Chance Shard"\n'
             'CustomAlertSound "no-d.mp3" 300\n')
    res = transplant(target, donor)
    assert OVERRIDE_MARKER not in res.text
    assert "Chance Shard, Orb of Chance, Vaal Orb" in res.unmatched


def test_transplant_merges_tag_and_override_reports():
    res = transplant(TARGET2, DONOR)
    assert "gold/stack3" in res.applied                          # tag transplant
    assert "Mirror of Kalandra" in res.applied                   # override
    assert "Chance Shard, Orb of Chance, Vaal Orb" in res.applied  # partially stripped still applies


def test_transplant_is_idempotent():
    once = transplant(TARGET2, DONOR)
    twice = transplant(once.text, DONOR)
    assert twice.text == once.text
    assert twice.applied == once.applied and twice.unmatched == once.unmatched


def test_transplant_visibility_of_target_blocks_unchanged():
    res = transplant(TARGET2, DONOR)
    tail = res.text[res.text.index("Show # %D6") :]   # target blocks, past the override zone
    strip = lambda t: [ln for ln in t.split("\n")
                       if ln.lstrip().startswith(("Show", "Hide", "BaseType", "StackSize"))]
    assert strip(tail) == strip(TARGET2)              # TARGET2's preamble has no such lines


from poe2bot.lootfilter.assets import load_donor_text


def test_real_donor_yields_19_tagged_rules_and_3_overrides():
    donor = load_donor_text()
    assert len(donor_sound_map(donor)) == 19
    labels = [ob.label for ob in donor_override_blocks(donor)]
    assert len(labels) == 3
    assert "Mirror of Kalandra" in labels and "Perfect Jeweller's Orb" in labels
