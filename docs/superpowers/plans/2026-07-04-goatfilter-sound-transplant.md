# GoatFilter Sound Transplant Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `/goatfilter` slash command that fetches a public PoE2 loot filter from pathofexile2.com, transplants the GoatFilter custom alert sounds onto it without changing item visibility, and posts the result in Discord.

**Architecture:** New `poe2bot/lootfilter/` package: an aiohttp client for `https://pathofexile2.com/internal-api/item-filters/<id>` (undocumented public endpoint, verified working), a pure text-in/text-out transplant module (the testable core), and a packaging module (output filename + mp3 zip). Donor assets committed under `poe2bot/assets/goatfilter/` so the Dockerfile's `COPY poe2bot ./poe2bot` ships them. Command registered in `build_bot` following the existing `poll_now=None` optional-dependency pattern.

**Tech Stack:** Python 3.11, discord.py 2.x, aiohttp, pytest (+pytest-asyncio, `asyncio_mode = "auto"`), stdlib `re`/`zipfile`/`dataclasses`.

**Spec:** `docs/superpowers/specs/2026-07-04-goatfilter-sound-transplant-design.md`

## Global Constraints

- Never change item visibility. Existing target blocks: only **Show** blocks are modified, and only by adding `CustomAlertSound` / removing `PlayAlertSound`/`PlayAlertSoundPositional` lines. Prepended override blocks must be BaseType-filtered so they can never reference an item the target filter hides.
- Default filter id: `YP1pMltR` (fubgun Uber-Strict).
- Donor file: `GoonerWithSounds.filter` (22 `CustomAlertSound` lines: 19 on `$type->`/`$tier->` tagged blocks, 3 on untagged FilterBlade custom override blocks: Vaal/Chance, Perfect Jeweller's Orb, Mirror of Kalandra). 18 mp3 files.
- No live-network tests. HTTP clients are tested with the fake-session pattern from `tests/test_poe2scout.py`.
- Run tests with `python -m pytest <path> -v` from the repo root.
- Commit after every task (messages below); end commit messages with the Claude co-author trailer used in this repo.

---

### Task 1: Vendor donor assets + asset loader

**Files:**
- Create: `poe2bot/assets/goatfilter/` (donor `.filter` + 18 mp3s, from `~/Downloads/GoatFilter.zip`)
- Create: `poe2bot/lootfilter/__init__.py` (empty)
- Create: `poe2bot/lootfilter/assets.py`
- Modify: `pyproject.toml` (package-data)
- Test: `tests/test_lootfilter_assets.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `poe2bot.lootfilter.assets.load_donor_text() -> str`, `mp3_paths() -> list[pathlib.Path]`, constants `ASSET_DIR: Path`, `DONOR_FILENAME = "GoonerWithSounds.filter"`. Later tasks (4, 6, 7) rely on these exact names.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_lootfilter_assets.py
from poe2bot.lootfilter.assets import load_donor_text, mp3_paths


def test_donor_text_loads_with_all_sound_lines():
    text = load_donor_text()
    assert text.count("CustomAlertSound") == 22
    assert text.startswith("#")   # NeverSink header comment


def test_all_donor_mp3s_present():
    paths = mp3_paths()
    assert len(paths) == 18
    assert all(p.suffix == ".mp3" and p.is_file() for p in paths)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_lootfilter_assets.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'poe2bot.lootfilter'`

- [ ] **Step 3: Copy assets into the package**

```bash
mkdir -p poe2bot/assets/goatfilter poe2bot/lootfilter
unzip -j -o ~/Downloads/GoatFilter.zip "Filter/*" -d poe2bot/assets/goatfilter/
ls poe2bot/assets/goatfilter | wc -l   # expect 19 (1 .filter + 18 .mp3)
touch poe2bot/lootfilter/__init__.py
```

- [ ] **Step 4: Write the loader**

```python
# poe2bot/lootfilter/assets.py
from __future__ import annotations
from pathlib import Path

ASSET_DIR = Path(__file__).resolve().parent.parent / "assets" / "goatfilter"
DONOR_FILENAME = "GoonerWithSounds.filter"


def load_donor_text() -> str:
    return (ASSET_DIR / DONOR_FILENAME).read_text(encoding="utf-8")


def mp3_paths() -> list[Path]:
    return sorted(ASSET_DIR.glob("*.mp3"))
```

And register the data files so a wheel/sdist install ships them (the editable
install and Docker `COPY poe2bot` already do):

```toml
# pyproject.toml — add after [tool.setuptools.packages.find]
[tool.setuptools.package-data]
poe2bot = ["assets/goatfilter/*"]
```

- [ ] **Step 5: Run test to verify it passes**

Run: `python -m pytest tests/test_lootfilter_assets.py -v`
Expected: 2 PASS

- [ ] **Step 6: Commit**

```bash
git add poe2bot/assets/goatfilter poe2bot/lootfilter tests/test_lootfilter_assets.py pyproject.toml
git commit -m "feat: vendor GoatFilter donor assets with loader"
```

---

### Task 2: Transplant core — block split, tagged sound map, override extraction

**Files:**
- Create: `poe2bot/lootfilter/transplant.py`
- Test: `tests/test_lootfilter_transplant.py`

**Interfaces:**
- Consumes: nothing (pure text functions).
- Produces (Tasks 3–4 and 7 rely on these exact names):
  - `split_blocks(text: str) -> list[str]` — lossless: `"".join(split_blocks(t)) == t`; element 0 is any preamble before the first `Show`/`Hide`.
  - `@dataclass(frozen=True) SoundRule(label: str, sound_line: str)`
  - `donor_sound_map(text: str) -> dict[tuple[str, str], SoundRule]` — keys are `(type, tier)` from tagged donor blocks only.
  - `@dataclass(frozen=True) OverrideBlock(label: str, text: str, basetypes: frozenset[str])` — `text` is the full donor block, `label` is the sorted comma-joined BaseType list.
  - `donor_override_blocks(text: str) -> list[OverrideBlock]` — untagged donor `CustomAlertSound` blocks, in donor order.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_lootfilter_transplant.py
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_lootfilter_transplant.py -v`
Expected: FAIL — `ImportError` (module doesn't exist)

- [ ] **Step 3: Implement**

```python
# poe2bot/lootfilter/transplant.py
"""Pure text transforms: transplant GoatFilter alert sounds onto a NeverSink-style
filter without touching item visibility. No I/O in this module."""
from __future__ import annotations
import re
from dataclasses import dataclass

_BLOCK_START = re.compile(r"(?=^(?:Show|Hide)\b)", re.M)
_TYPE_TAG = re.compile(r"\$type->(\S+)")
_TIER_TAG = re.compile(r"\$tier->(\S+)")
_QUOTED = re.compile(r'"([^"]+)"')
_CUSTOM_SOUND = re.compile(r"^\s*(CustomAlertSound\b.*?)\s*$", re.M)


@dataclass(frozen=True)
class SoundRule:
    label: str        # human-readable, for the Discord report
    sound_line: str   # e.g. CustomAlertSound "kaching.mp3" 300


@dataclass(frozen=True)
class OverrideBlock:
    label: str                 # sorted, comma-joined BaseTypes
    text: str                  # the full donor block, stripped of trailing blank lines
    basetypes: frozenset[str]


def split_blocks(text: str) -> list[str]:
    """Split at every line starting with Show/Hide; lossless (join == original)."""
    return [b for b in _BLOCK_START.split(text) if b]


def _basetypes_of(block: str) -> frozenset[str]:
    values: set[str] = set()
    for line in block.split("\n"):
        if line.lstrip().startswith("BaseType"):
            values.update(_QUOTED.findall(line))
    return frozenset(values)


def _tags_of(block: str) -> tuple[str, str] | None:
    header = block.split("\n", 1)[0]
    ty, ti = _TYPE_TAG.search(header), _TIER_TAG.search(header)
    return (ty.group(1), ti.group(1)) if ty and ti else None


def donor_sound_map(text: str) -> dict[tuple[str, str], SoundRule]:
    rules: dict[tuple[str, str], SoundRule] = {}
    for block in split_blocks(text):
        if not block.startswith(("Show", "Hide")):
            continue
        m = _CUSTOM_SOUND.search(block)
        tags = _tags_of(block)
        if m and tags:
            rules[tags] = SoundRule(label=f"{tags[0]}/{tags[1]}", sound_line=m.group(1))
    return rules


def donor_override_blocks(text: str) -> list[OverrideBlock]:
    out: list[OverrideBlock] = []
    for block in split_blocks(text):
        if not block.startswith(("Show", "Hide")):
            continue
        if not _CUSTOM_SOUND.search(block) or _tags_of(block) is not None:
            continue
        base = _basetypes_of(block)
        if not base:
            continue
        out.append(OverrideBlock(label=", ".join(sorted(base)),
                                 text=block.rstrip("\n"), basetypes=base))
    return out
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_lootfilter_transplant.py -v`
Expected: 3 PASS

- [ ] **Step 5: Commit**

```bash
git add poe2bot/lootfilter/transplant.py tests/test_lootfilter_transplant.py
git commit -m "feat: filter block parsing, donor sound map, override extraction"
```

---

### Task 3: Transplant core — apply_sounds (tag transplant)

**Files:**
- Modify: `poe2bot/lootfilter/transplant.py` (append)
- Test: `tests/test_lootfilter_transplant.py` (append)

**Interfaces:**
- Consumes: `split_blocks`, `SoundRule`, `_tags_of` from Task 2.
- Produces (Tasks 4 and 7 rely on these exact names):
  - `@dataclass TransplantResult(text: str, applied: list[str], unmatched: list[str])` — sorted donor-rule labels; every donor rule appears in exactly one list.
  - `apply_sounds(target: str, rules: dict[tuple[str, str], SoundRule]) -> TransplantResult`

- [ ] **Step 1: Write the failing tests**

```python
# append to tests/test_lootfilter_transplant.py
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_lootfilter_transplant.py -v`
Expected: new tests FAIL — `ImportError: cannot import name 'apply_sounds'`

- [ ] **Step 3: Implement**

```python
# append to poe2bot/lootfilter/transplant.py
@dataclass
class TransplantResult:
    text: str
    applied: list[str]     # donor rule labels applied at least once (sorted)
    unmatched: list[str]   # donor rule labels that applied nowhere (sorted)


def _insert_sound(block: str, sound_line: str) -> str:
    """Drop PlayAlertSound* lines, add the custom sound after the last rule line
    (before trailing comments/blank lines so it stays visually inside the block)."""
    lines = [ln for ln in block.split("\n") if not ln.lstrip().startswith("PlayAlertSound")]
    last_rule = max(i for i, ln in enumerate(lines)
                    if ln.strip() and not ln.lstrip().startswith("#"))
    lines.insert(last_rule + 1, "\t" + sound_line)
    return "\n".join(lines)


def apply_sounds(target: str, rules: dict[tuple[str, str], SoundRule]) -> TransplantResult:
    applied: set[str] = set()
    out: list[str] = []
    for block in split_blocks(target):
        rule = rules.get(_tags_of(block)) if block.startswith("Show") else None
        if rule is None:
            out.append(block)
            continue
        if "CustomAlertSound" in block:          # already transplanted -> idempotent
            applied.add(rule.label)
            out.append(block)
            continue
        out.append(_insert_sound(block, rule.sound_line))
        applied.add(rule.label)
    all_labels = {r.label for r in rules.values()}
    return TransplantResult(text="".join(out), applied=sorted(applied),
                            unmatched=sorted(all_labels - applied))
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_lootfilter_transplant.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add poe2bot/lootfilter/transplant.py tests/test_lootfilter_transplant.py
git commit -m "feat: apply_sounds tag transplant with visibility guarantee"
```

---

### Task 4: Transplant core — visibility-safe override prepend + orchestrator

**Files:**
- Modify: `poe2bot/lootfilter/transplant.py` (append)
- Test: `tests/test_lootfilter_transplant.py` (append)

**Interfaces:**
- Consumes: everything from Tasks 2–3; `load_donor_text` from Task 1 (test only).
- Produces (Task 7 relies on this exact name):
  - `OVERRIDE_MARKER = "#=== GoatSounds overrides ==="`
  - `transplant(target: str, donor: str) -> TransplantResult` — the single entry point: tag transplant + override prepend, merged report.

- [ ] **Step 1: Write the failing tests**

```python
# append to tests/test_lootfilter_transplant.py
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_lootfilter_transplant.py -v`
Expected: new tests FAIL — `ImportError: cannot import name 'transplant'`

- [ ] **Step 3: Implement**

```python
# append to poe2bot/lootfilter/transplant.py
OVERRIDE_MARKER = "#=== GoatSounds overrides ==="
_BASETYPE_LINE = re.compile(r"^(\s*BaseType\s*==?\s*).*$", re.M)


def _first_verb(target_blocks: list[str], basetype: str) -> str | None:
    """'Show'/'Hide' of the first target block referencing basetype, else None."""
    for b in target_blocks:
        if b.startswith(("Show", "Hide")) and basetype in _basetypes_of(b):
            return "Show" if b.startswith("Show") else "Hide"
    return None


def _filter_override(ob: OverrideBlock, target_blocks: list[str]) -> str | None:
    """Override block text with only the BaseTypes the target shows; None if empty."""
    kept = [bt for bt in sorted(ob.basetypes)
            if _first_verb(target_blocks, bt) == "Show"]
    if not kept:
        return None
    quoted = " ".join(f'"{bt}"' for bt in kept)
    return _BASETYPE_LINE.sub(lambda m: m.group(1) + quoted, ob.text, count=1)


def transplant(target: str, donor: str) -> TransplantResult:
    result = apply_sounds(target, donor_sound_map(donor))
    overrides = donor_override_blocks(donor)
    applied, unmatched = set(result.applied), set(result.unmatched)
    text = result.text
    if OVERRIDE_MARKER in text:                       # already prepended -> idempotent
        for ob in overrides:
            (applied if _CUSTOM_SOUND.search(ob.text).group(1) in text
             else unmatched).add(ob.label)
    else:
        target_blocks = split_blocks(target)
        kept_texts = []
        for ob in overrides:
            filtered = _filter_override(ob, target_blocks)
            if filtered is None:
                unmatched.add(ob.label)
            else:
                kept_texts.append(filtered)
                applied.add(ob.label)
        if kept_texts:
            section = OVERRIDE_MARKER + "\n" + "\n\n".join(kept_texts) + "\n\n"
            blocks = split_blocks(text)
            first = next((i for i, b in enumerate(blocks)
                          if b.startswith(("Show", "Hide"))), len(blocks))
            text = "".join(blocks[:first]) + section + "".join(blocks[first:])
    return TransplantResult(text=text, applied=sorted(applied), unmatched=sorted(unmatched))
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_lootfilter_transplant.py -v`
Expected: all PASS

- [ ] **Step 5: Add the real-donor integration test**

```python
# append to tests/test_lootfilter_transplant.py
from poe2bot.lootfilter.assets import load_donor_text


def test_real_donor_yields_19_tagged_rules_and_3_overrides():
    donor = load_donor_text()
    assert len(donor_sound_map(donor)) == 19
    labels = [ob.label for ob in donor_override_blocks(donor)]
    assert len(labels) == 3
    assert "Mirror of Kalandra" in labels and "Perfect Jeweller's Orb" in labels
```

Run: `python -m pytest tests/test_lootfilter_transplant.py -v`
Expected: all PASS (counts verified against the donor file 2026-07-04)

- [ ] **Step 6: Commit**

```bash
git add poe2bot/lootfilter/transplant.py tests/test_lootfilter_transplant.py
git commit -m "feat: visibility-safe override prepend and transplant orchestrator"
```

---

### Task 5: pathofexile2.com filter client

**Files:**
- Create: `poe2bot/lootfilter/client.py`
- Test: `tests/test_lootfilter_client.py`

**Interfaces:**
- Consumes: nothing new.
- Produces (Task 7 relies on these exact names):
  - `DEFAULT_FILTER_ID = "YP1pMltR"`
  - `class FilterFetchError(Exception)` — `str(e)` is user-presentable.
  - `@dataclass PublicFilter(id: str, name: str, owner: str, version: str, last_updated: str, text: str)`
  - `class PoeFilterClient: __init__(self, session, ua)`, `async get_filter(self, filter_id: str) -> PublicFilter`

- [ ] **Step 1: Write the failing tests** (fake-session pattern from `tests/test_poe2scout.py`)

```python
# tests/test_lootfilter_client.py
import aiohttp
import pytest
from poe2bot.lootfilter.client import PoeFilterClient, FilterFetchError

PAYLOAD = {
    "id": "YP1pMltR", "filter_name": "Uber-Strict Filter", "realm": "poe2",
    "version": "0.10.3.2026.183.9", "owner": "fubgun#1755", "public": True,
    "lastUpdated": "2026-07-02T14:50:29+0000", "filter": "Show\n\tBaseType == \"Gold\"\n",
}


class _FakeResp:
    def __init__(self, payload, status=200):
        self._p, self.status = payload, status
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    def raise_for_status(self):
        if self.status >= 400:
            raise aiohttp.ClientResponseError(None, (), status=self.status, message="x")
    async def json(self): return self._p


class _FakeSession:
    def __init__(self, payload, status=200):
        self._p, self._s = payload, status
        self.last_url = None
        self.last_headers = None
    def get(self, url, headers=None):
        self.last_url, self.last_headers = url, headers
        return _FakeResp(self._p, self._s)


async def test_get_filter_parses_payload_and_sends_ua():
    sess = _FakeSession(PAYLOAD)
    pf = await PoeFilterClient(sess, ua="poe2bot/test").get_filter("YP1pMltR")
    assert pf.name == "Uber-Strict Filter" and pf.owner == "fubgun#1755"
    assert pf.version.startswith("0.10.3") and pf.text.startswith("Show")
    assert sess.last_url == "https://pathofexile2.com/internal-api/item-filters/YP1pMltR"
    assert sess.last_headers["User-Agent"] == "poe2bot/test"


async def test_get_filter_wraps_http_error():
    sess = _FakeSession({}, status=404)
    with pytest.raises(FilterFetchError, match="404"):
        await PoeFilterClient(sess, ua="poe2bot/test").get_filter("nope1234")


async def test_get_filter_rejects_payload_without_filter_text():
    sess = _FakeSession({"filter_name": "x"})
    with pytest.raises(FilterFetchError, match="no filter text"):
        await PoeFilterClient(sess, ua="poe2bot/test").get_filter("YP1pMltR")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_lootfilter_client.py -v`
Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: Implement**

```python
# poe2bot/lootfilter/client.py
from __future__ import annotations
from dataclasses import dataclass
import aiohttp

# Undocumented endpoint backing pathofexile2.com's public filter pages (verified
# 2026-07-04). Serves any PUBLIC filter anonymously; may change without notice.
BASE = "https://pathofexile2.com/internal-api/item-filters"
DEFAULT_FILTER_ID = "YP1pMltR"   # fubgun's Uber-Strict Filter (NeverSink-based)


class FilterFetchError(Exception):
    """User-presentable fetch failure."""


@dataclass
class PublicFilter:
    id: str
    name: str
    owner: str
    version: str
    last_updated: str
    text: str


class PoeFilterClient:
    def __init__(self, session: aiohttp.ClientSession, ua: str):
        self._session = session
        self._ua = ua

    async def get_filter(self, filter_id: str) -> PublicFilter:
        url = f"{BASE}/{filter_id}"
        try:
            async with self._session.get(
                    url, headers={"User-Agent": self._ua, "Accept": "application/json"}) as r:
                r.raise_for_status()
                data = await r.json()
        except aiohttp.ClientResponseError as e:
            raise FilterFetchError(
                f"GGG endpoint returned {e.status} — wrong id, or filter no longer public?") from e
        except aiohttp.ClientError as e:
            raise FilterFetchError(f"couldn't reach pathofexile2.com ({e})") from e
        if not isinstance(data, dict) or not data.get("filter"):
            raise FilterFetchError("response had no filter text — endpoint may have changed")
        return PublicFilter(
            id=data.get("id", filter_id),
            name=data.get("filter_name", filter_id),
            owner=data.get("owner", "?"),
            version=data.get("version", "?"),
            last_updated=data.get("lastUpdated", "?"),
            text=data["filter"],
        )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_lootfilter_client.py -v`
Expected: 3 PASS

- [ ] **Step 5: Commit**

```bash
git add poe2bot/lootfilter/client.py tests/test_lootfilter_client.py
git commit -m "feat: pathofexile2.com public filter client"
```

---

### Task 6: Packaging — output filename + sounds zip

**Files:**
- Create: `poe2bot/lootfilter/package.py`
- Test: `tests/test_lootfilter_package.py`

**Interfaces:**
- Consumes: `mp3_paths` from Task 1.
- Produces (Task 7 relies on these exact names):
  - `output_filename(filter_name: str) -> str` — e.g. `"Uber-Strict Filter"` → `"Uber-Strict-Filter_GoatSounds.filter"`
  - `sounds_zip_bytes() -> bytes` — zip of all donor mp3s, built once and cached.
  - `SOUNDS_ZIP_NAME = "GoatSounds-mp3s.zip"`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_lootfilter_package.py
import io
import zipfile
from poe2bot.lootfilter.package import output_filename, sounds_zip_bytes, SOUNDS_ZIP_NAME


def test_output_filename_slugifies():
    assert output_filename("Uber-Strict Filter") == "Uber-Strict-Filter_GoatSounds.filter"
    assert output_filename("weird/name?? here") == "weird-name-here_GoatSounds.filter"


def test_sounds_zip_contains_all_mp3s_and_caches():
    data = sounds_zip_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        assert len(names) == 18 and all(n.endswith(".mp3") for n in names)
        assert all(z.getinfo(n).file_size > 0 for n in names)
    assert sounds_zip_bytes() is data       # cached
    assert SOUNDS_ZIP_NAME.endswith(".zip")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_lootfilter_package.py -v`
Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: Implement**

```python
# poe2bot/lootfilter/package.py
from __future__ import annotations
import functools
import io
import re
import zipfile
from .assets import mp3_paths

SOUNDS_ZIP_NAME = "GoatSounds-mp3s.zip"


def output_filename(filter_name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", filter_name).strip("-.")
    return f"{slug}_GoatSounds.filter"


@functools.lru_cache(maxsize=1)
def sounds_zip_bytes() -> bytes:
    # mp3s are already compressed; ZIP_STORED avoids pointless deflate work.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for p in mp3_paths():
            z.write(p, arcname=p.name)
    return buf.getvalue()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_lootfilter_package.py -v`
Expected: 2 PASS

- [ ] **Step 5: Commit**

```bash
git add poe2bot/lootfilter/package.py tests/test_lootfilter_package.py
git commit -m "feat: goatfilter output naming and sounds zip"
```

---

### Task 7: `/goatfilter` command, embed, and wiring

**Files:**
- Modify: `poe2bot/bot.py` (imports; embed helper; command inside `build_bot`; new `build_bot` param)
- Modify: `poe2bot/main.py` (construct `PoeFilterClient`, pass to `build_bot`)
- Modify: `README.md` (one line in the Discord commands sentence)
- Test: `tests/test_bot_commands.py` (append)

**Interfaces:**
- Consumes: `PoeFilterClient`, `PublicFilter`, `FilterFetchError`, `DEFAULT_FILTER_ID` (Task 5); `load_donor_text` (Task 1); `transplant`, `TransplantResult` (Task 4); `output_filename`, `sounds_zip_bytes`, `SOUNDS_ZIP_NAME` (Task 6).
- Produces: `to_goatfilter_embed(pf: PublicFilter, result: TransplantResult) -> discord.Embed`; `build_bot(..., filter_client=None)` keyword param.

- [ ] **Step 1: Write the failing test for the embed helper**

```python
# append to tests/test_bot_commands.py (reuse its existing imports style)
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_bot_commands.py -v -k goatfilter`
Expected: FAIL — `ImportError: cannot import name 'to_goatfilter_embed'`

- [ ] **Step 3: Implement the embed helper** (module level in `poe2bot/bot.py`, near `status_text`)

```python
# poe2bot/bot.py — add imports at the top:
import io
from .lootfilter.assets import load_donor_text
from .lootfilter.client import DEFAULT_FILTER_ID, FilterFetchError
from .lootfilter.package import SOUNDS_ZIP_NAME, output_filename, sounds_zip_bytes
from .lootfilter.transplant import transplant


# module level, near status_text:
def to_goatfilter_embed(pf, result) -> discord.Embed:
    total = len(result.applied) + len(result.unmatched)
    desc = (f"Source: **{pf.owner}** · v{pf.version} · updated {pf.last_updated}\n"
            f"Sounds applied: **{len(result.applied)}/{total}**")
    if not result.applied:
        desc += "\n⚠️ No sounds matched — is this a NeverSink-based filter?"
    e = discord.Embed(title=f"{pf.name} + Goat sounds", description=desc)
    if result.unmatched:
        e.add_field(name="Not applied (no matching block)",
                    value="\n".join(result.unmatched)[:1024], inline=False)
    return e
```

- [ ] **Step 4: Run embed tests to verify they pass**

Run: `python -m pytest tests/test_bot_commands.py -v -k goatfilter`
Expected: 2 PASS

- [ ] **Step 5: Add the command and wiring**

In `poe2bot/bot.py`, change the `build_bot` signature (currently
`def build_bot(store, league_service, item_service, settings, poll_now=None)`):

```python
def build_bot(store: Store, league_service: LeagueService, item_service: ItemService,
              settings, poll_now=None, filter_client=None) -> commands.Bot:
```

Add the command next to the other `@bot.tree.command` handlers (follows the
`/pollnow` defer-then-followup pattern; the reply is public — the files are the
deliverable):

```python
    @bot.tree.command(name="goatfilter",
                      description="Fetch a public PoE2 filter and add the Goat alert sounds")
    @app_commands.describe(filter_id="pathofexile2.com filter id (default: fubgun Uber-Strict)")
    async def goatfilter_cmd(interaction: discord.Interaction,
                             filter_id: str = DEFAULT_FILTER_ID):
        if filter_client is None:
            await interaction.response.send_message(
                "⚠️ Filter fetching isn't wired in this process.", ephemeral=True)
            return
        await interaction.response.defer()   # fetch takes seconds; 3s ack limit
        try:
            pf = await filter_client.get_filter(filter_id)
            result = transplant(pf.text, load_donor_text())
        except FilterFetchError as e:
            await interaction.followup.send(f"⚠️ {e}", ephemeral=True)
            return
        except OSError as e:   # donor assets missing/unreadable — misconfig, not a crash
            log.warning("/goatfilter donor assets unavailable: %s", e)
            await interaction.followup.send(
                "⚠️ Donor sound assets are missing on the bot host.", ephemeral=True)
            return
        files = [
            discord.File(io.BytesIO(result.text.encode("utf-8")),
                         filename=output_filename(pf.name)),
            discord.File(io.BytesIO(sounds_zip_bytes()), filename=SOUNDS_ZIP_NAME),
        ]
        await interaction.followup.send(embed=to_goatfilter_embed(pf, result), files=files)
```

In `poe2bot/main.py` (`amain`, right after `client = Poe2ScoutClient(...)`):

```python
from .lootfilter.client import PoeFilterClient
# ...
    filter_client = PoeFilterClient(session, settings.poe2scout_ua)
```

and pass it through:

```python
    bot = build_bot(store, league_service, item_service, settings, run_poll,
                    filter_client=filter_client)
```

In `README.md`, extend the in-Discord command sentence (step 3 of **Run**) with:
`/goatfilter` fetches fubgun's uber-strict filter (or any public filter id), adds the Goat alert sounds, and posts the `.filter` + mp3 zip.

- [ ] **Step 6: Run the full suite**

Run: `python -m pytest -q`
Expected: all tests PASS (no regressions from the `build_bot` signature change —
the new param is keyword-with-default)

- [ ] **Step 7: Manual smoke test (live, one fetch)**

```bash
python - <<'EOF'
import asyncio, aiohttp
from poe2bot.lootfilter.client import PoeFilterClient, DEFAULT_FILTER_ID
from poe2bot.lootfilter.assets import load_donor_text
from poe2bot.lootfilter.transplant import transplant

async def main():
    async with aiohttp.ClientSession() as s:
        pf = await PoeFilterClient(s, "poe2bot/0.1 (smoke)").get_filter(DEFAULT_FILTER_ID)
    res = transplant(pf.text, load_donor_text())
    print(pf.name, pf.version, "| applied:", len(res.applied), "| unmatched:", res.unmatched)
asyncio.run(main())
EOF
```

Expected: prints filter name/version; **applied 17/22** — 14 tag matches + 3
overrides (Chance Shard stripped from the Vaal override); unmatched = the 3 gold
stacks + currency/d + currency/artifactlike (exact counts depend on fubgun's
current filter version).

- [ ] **Step 8: Commit**

```bash
git add poe2bot/bot.py poe2bot/main.py README.md tests/test_bot_commands.py
git commit -m "feat: /goatfilter command fetches filter and transplants sounds"
```
