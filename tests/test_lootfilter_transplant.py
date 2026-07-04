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
