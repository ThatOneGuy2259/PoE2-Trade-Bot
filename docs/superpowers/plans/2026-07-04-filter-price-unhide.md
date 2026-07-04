# Filter Price Un-hide Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rename `/goatfilter` → `/filter-fub-meme` and add `/filter-price-meme` + `/filter-price`, which un-hide every item worth ≥ min_chaos (default 1.0) in the fetched filter via a strictly-additive prepended override section, reporting exactly what was un-hidden.

**Architecture:** Two new modules in `poe2bot/lootfilter/`: `pricing.py` (async I/O — poe2scout fetch across the existing 24-category registry, chaos conversion via league meta) and `unhide.py` (pure text — hidden-detection reusing `transplant.py`'s block analysis, price-override section generation, and a `compose_filter` entry point that layers sounds + price overrides). Command layer follows the existing `/goatfilter` (now `/filter-fub-meme`) patterns in `bot.py`, with the poe2scout client passed into `build_bot` the same optional way `filter_client` is.

**Tech Stack:** Python 3.11, discord.py 2.x, aiohttp, pytest (`asyncio_mode = "auto"`), stdlib only otherwise.

**Spec:** `docs/superpowers/specs/2026-07-04-filter-price-unhide-design.md`

## Global Constraints

- **Strictly additive:** generated sections never contain `Hide`; stripping the generated marker sections from the output must yield text byte-identical to the input it was applied to (dedicated test).
- Price marker line: `#=== Price overrides (>={min_chaos:g}c) ===`; the price section sits ABOVE the GoatSounds override section when both exist.
- Hidden-detection runs against the BASE fubgun text (pre-sounds), so the report means "hidden in the original fubgun filter".
- Currency-family items map by exact BaseType (poe2scout `Text`); uniques map per base (`Type`, priced as max across uniques on that base, `Name` kept as `via`) and are emitted under `Rarity Unique`.
- Chaos conversion: `chaos_per_exalt = ChaosDivinePrice / DivinePrice` from poe2scout league meta (`signals.to_currencies` embodies the same math).
- `min_chaos` valid range 0.01–100000, validated BEFORE `interaction.response.defer()` (ephemeral rejection). `filter_id` validation unchanged (`_valid_filter_id`).
- No live-network tests; fake clients per existing `tests/test_poe2scout.py` / `tests/test_lootfilter_client.py` patterns.
- Run tests with `.venv/bin/python -m pytest <path> -v` from the repo root.
- Commit messages end with the repo's `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>` trailer.

---

### Task 1: pricing.py — priced-item fetch + chaos conversion

**Files:**
- Create: `poe2bot/lootfilter/pricing.py`
- Test: `tests/test_lootfilter_pricing.py`

**Interfaces:**
- Consumes: `poe2bot.categories.CATEGORIES` (list of `(api_id, label, family)`), a `Poe2ScoutClient`-shaped object (`get_current_league()`, `get_league_meta(league)`, `get_currency_overview(league, category)`, `get_uniques_overview(league, category)` — all async), a `Store`-shaped object (`get_active_league()` async).
- Produces (Tasks 2–5 rely on these exact names):
  - `@dataclass(frozen=True) PricedItem(basetype: str, chaos: float, family: str, via: str | None = None)` — `family` is `"currency"` or `"uniques"`.
  - `class PriceFetchError(Exception)` — user-presentable.
  - `async fetch_priced_items(scout, store) -> tuple[str, list[PricedItem], int]` — `(league_name, items, failed_category_count)`. Raises `PriceFetchError` if the league/meta can't be resolved or ALL categories fail.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_lootfilter_pricing.py
import pytest
from poe2bot.lootfilter.pricing import PricedItem, PriceFetchError, fetch_priced_items

# League meta: DivinePrice = exalt/div, ChaosDivinePrice = chaos/div
# -> chaos_per_exalt = 25 / 1000 = 0.025
META = {"Value": "TestLeague", "DivinePrice": 1000.0, "ChaosDivinePrice": 25.0}

CURRENCY_PAGE = {"Items": [
    {"ApiId": "divine", "Text": "Divine Orb", "CurrentPrice": 1000.0},
    {"ApiId": "aug", "Text": "Orb of Augmentation", "CurrentPrice": 0.4},
    {"ApiId": "noname", "CurrentPrice": 50.0},                      # no Text -> skipped
    {"ApiId": "weird", "Text": 'Bad "Quote" Orb', "CurrentPrice": 900.0},  # quote -> skipped
]}
UNIQUES_PAGE = {"Items": [
    {"UniqueItemId": 22, "Name": "Headhunter", "Type": "Heavy Belt", "CurrentPrice": 7000.0},
    {"UniqueItemId": 30, "Name": "Junk Belt", "Type": "Heavy Belt", "CurrentPrice": 4.0},
    {"UniqueItemId": 31, "Name": "NoType", "CurrentPrice": 5000.0},  # no Type -> skipped
]}


class FakeStore:
    def __init__(self, league=None): self._l = league
    async def get_active_league(self): return self._l


class FakeScout:
    def __init__(self, fail_categories=()):
        self.fail = set(fail_categories)
        self.calls = []
    async def get_current_league(self): return "TestLeague"
    async def get_league_meta(self, league): return META if league == "TestLeague" else None
    async def get_currency_overview(self, league, category="currency"):
        self.calls.append(category)
        if category in self.fail: raise RuntimeError("boom")
        return CURRENCY_PAGE
    async def get_uniques_overview(self, league, category):
        self.calls.append(category)
        if category in self.fail: raise RuntimeError("boom")
        return UNIQUES_PAGE


async def test_fetch_converts_to_chaos_and_maps_fields():
    league, items, failed = await fetch_priced_items(FakeScout(), FakeStore())
    assert league == "TestLeague" and failed == 0
    by_base = {i.basetype: i for i in items}
    divine = by_base["Divine Orb"]
    assert divine.chaos == pytest.approx(25.0) and divine.family == "currency" and divine.via is None
    hh = by_base["Heavy Belt"]
    assert hh.family == "uniques" and hh.via == "Headhunter"
    assert hh.chaos == pytest.approx(7000.0 * 0.025)          # max unique per base wins
    assert "Bad \"Quote\" Orb" not in by_base                  # quoted name skipped
    assert all("noname" != i.basetype for i in items)          # missing Text skipped


async def test_fetch_uses_active_league_and_counts_failures():
    scout = FakeScout(fail_categories={"essences", "runes"})
    league, items, failed = await fetch_priced_items(scout, FakeStore("TestLeague"))
    assert failed == 2 and items                               # partial failure tolerated


async def test_fetch_raises_when_all_categories_fail():
    from poe2bot.categories import CATEGORIES
    scout = FakeScout(fail_categories={c[0] for c in CATEGORIES})
    with pytest.raises(PriceFetchError):
        await fetch_priced_items(scout, FakeStore())


async def test_fetch_raises_when_meta_missing():
    scout = FakeScout()
    scout.get_league_meta = lambda league: _none()
    with pytest.raises(PriceFetchError):
        await fetch_priced_items(scout, FakeStore())

async def _none(): return None
```

Note: `test_fetch_raises_when_meta_missing` replaces the method with a coroutine-returning
lambda — keep it exactly as written (calling `_none()` produces the awaitable).

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_lootfilter_pricing.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'poe2bot.lootfilter.pricing'`

- [ ] **Step 3: Implement**

```python
# poe2bot/lootfilter/pricing.py
"""Fetch poe2scout prices across the category registry and express them in chaos.

I/O layer for the price-unhide feature: everything text-pure lives in unhide.py.
"""
from __future__ import annotations
import logging
from dataclasses import dataclass
from ..categories import CATEGORIES

log = logging.getLogger("poe2bot.lootfilter.pricing")


class PriceFetchError(Exception):
    """User-presentable price-fetch failure."""


@dataclass(frozen=True)
class PricedItem:
    basetype: str
    chaos: float
    family: str            # "currency" | "uniques"
    via: str | None = None  # unique name when family == "uniques"


async def fetch_priced_items(scout, store) -> tuple[str, list[PricedItem], int]:
    """(league_name, deduped priced items, failed_category_count).

    Currency items key on Text (== in-game BaseType); uniques key on Type (base),
    priced as the max across uniques sharing the base, with the winning unique's
    Name kept as `via`. Names containing '"' would break filter syntax — skipped.
    """
    league = await store.get_active_league() or await scout.get_current_league()
    if not league:
        raise PriceFetchError("couldn't resolve a league to price against")
    meta = await scout.get_league_meta(league)
    if not meta or not meta.get("DivinePrice") or not meta.get("ChaosDivinePrice"):
        raise PriceFetchError(f"no exchange rates for league {league!r}")
    chaos_per_exalt = float(meta["ChaosDivinePrice"]) / float(meta["DivinePrice"])

    best: dict[str, PricedItem] = {}
    failed = 0
    for api_id, _label, family in CATEGORIES:
        try:
            if family == "currency":
                raw = await scout.get_currency_overview(league, api_id)
            else:
                raw = await scout.get_uniques_overview(league, api_id)
        except Exception as e:
            log.warning("price fetch failed for category %s: %s", api_id, e)
            failed += 1
            continue
        for it in raw.get("Items", []):
            price = it.get("CurrentPrice")
            base = it.get("Text") if family == "currency" else it.get("Type")
            via = None if family == "currency" else it.get("Name")
            if price is None or price <= 0 or not base:
                continue
            if '"' in base:
                log.warning("skipping item with quote in name: %r", base)
                continue
            item = PricedItem(basetype=base, chaos=float(price) * chaos_per_exalt,
                              family=family, via=via)
            cur = best.get(base)
            if cur is None or item.chaos > cur.chaos:
                best[base] = item
    if failed == len(CATEGORIES):
        raise PriceFetchError("poe2scout returned no price data (all categories failed)")
    return league, list(best.values()), failed
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_lootfilter_pricing.py -v`
Expected: 4 PASS

- [ ] **Step 5: Commit**

```bash
git add poe2bot/lootfilter/pricing.py tests/test_lootfilter_pricing.py
git commit -m "feat: poe2scout priced-item fetch with chaos conversion"
```

---

### Task 2: unhide.py — hidden-detection + price-override section

**Files:**
- Create: `poe2bot/lootfilter/unhide.py`
- Test: `tests/test_lootfilter_unhide.py`

**Interfaces:**
- Consumes: `split_blocks`, `_references`, `_is_unconditional` from `poe2bot.lootfilter.transplant` (private-by-underscore but same package — import directly); `PricedItem` from Task 1.
- Produces (Tasks 3 and 5 rely on these exact names):
  - `PRICE_MARKER_PREFIX = "#=== Price overrides"`
  - `price_marker(min_chaos: float) -> str` — `f"#=== Price overrides (>={min_chaos:g}c) ==="`
  - `@dataclass UnhideResult(text: str, added: list[PricedItem], skipped_shown: int)` — `added` sorted by chaos descending.
  - `apply_price_overrides(text: str, items: list[PricedItem], min_chaos: float, analyze: str | None = None) -> UnhideResult` — hidden-detection runs against `analyze` (the base filter) when given, else `text`; the section is inserted into `text`, above the GoatSounds marker if present, else above the first Show/Hide block. If `PRICE_MARKER_PREFIX` already in `text`, returns `text` unchanged with `added=[]`, `skipped_shown=0`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_lootfilter_unhide.py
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_lootfilter_unhide.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'poe2bot.lootfilter.unhide'`

- [ ] **Step 3: Implement**

```python
# poe2bot/lootfilter/unhide.py
"""Price-driven un-hiding: prepend Show blocks for hidden-but-valuable items.

Pure text module (no I/O), mirroring transplant.py. Strictly additive: it only
ever inserts new Show blocks; existing blocks are never modified, and generated
sections never contain Hide.
"""
from __future__ import annotations
import re
from dataclasses import dataclass
from .pricing import PricedItem
from .transplant import OVERRIDE_MARKER, _is_unconditional, _references, split_blocks

PRICE_MARKER_PREFIX = "#=== Price overrides"
_RARITY_LINE = re.compile(r"^\s*Rarity\b(.*)$", re.M)

_STYLE_LINES = [
    '\tSetFontSize 40',
    '\tSetTextColor 255 255 255 255',
    '\tSetBorderColor 255 255 255 255',
    '\tSetBackgroundColor 120 20 20 255',
    '\tMinimapIcon 1 Yellow Star',
    '\tPlayEffect Yellow',
    '\tPlayAlertSound 2 300',
]
_MAX_BASETYPE_LINE = 1200   # conservative wrap; sibling blocks share the body


def price_marker(min_chaos: float) -> str:
    return f"#=== Price overrides (>={min_chaos:g}c) ==="


@dataclass
class UnhideResult:
    text: str
    added: list[PricedItem]      # chaos-descending
    skipped_shown: int           # >= threshold but already visibly shown


def _rarity_allows_unique(block: str) -> bool:
    m = _RARITY_LINE.search(block)
    return m is None or "Unique" in m.group(1)


def _block_is_unconditional_for(block: str, unique: bool) -> bool:
    if not unique:
        return _is_unconditional(block)
    # For unique-rarity scanning, a Rarity line that includes Unique is scoping,
    # not narrowing — strip it before the standard unconditional check.
    return _is_unconditional(_RARITY_LINE.sub("", block, count=1))


def _is_hidden(blocks: list[str], basetype: str, unique: bool) -> bool:
    """Hidden iff the first block that could match the item and references its
    BaseType is not an unconditional Show. Unreferenced -> falls to the strict
    filter's hide-everything fallback -> hidden."""
    for b in blocks:
        if not b.startswith(("Show", "Hide")):
            continue
        if unique and not _rarity_allows_unique(b):
            continue
        if _references(b, basetype):
            return not (b.startswith("Show") and _block_is_unconditional_for(b, unique))
    return True


def _blocks_for(names: list[str], unique: bool) -> list[str]:
    """One or more Show blocks covering `names`, wrapping long BaseType lines."""
    out, batch, length = [], [], 0
    def flush():
        if not batch:
            return
        lines = ["Show # goatbot price override"]
        if unique:
            lines.append("\tRarity Unique")
        lines.append('\tBaseType == ' + " ".join(f'"{n}"' for n in batch))
        lines.extend(_STYLE_LINES)
        out.append("\n".join(lines))
    for n in sorted(names):
        if length + len(n) > _MAX_BASETYPE_LINE:
            flush(); batch, length = [], 0
        batch.append(n); length += len(n) + 3
    flush()
    return out


def apply_price_overrides(text: str, items: list[PricedItem], min_chaos: float,
                          analyze: str | None = None) -> UnhideResult:
    if PRICE_MARKER_PREFIX in text:
        return UnhideResult(text=text, added=[], skipped_shown=0)
    base_blocks = split_blocks(analyze if analyze is not None else text)
    added, skipped = [], 0
    for it in items:
        if it.chaos < min_chaos:
            continue
        if _is_hidden(base_blocks, it.basetype, unique=(it.family == "uniques")):
            added.append(it)
        else:
            skipped += 1
    added.sort(key=lambda i: i.chaos, reverse=True)
    if not added:
        return UnhideResult(text=text, added=[], skipped_shown=skipped)
    blocks = (_blocks_for([i.basetype for i in added if i.family == "currency"], unique=False)
              + _blocks_for([i.basetype for i in added if i.family == "uniques"], unique=True))
    section = price_marker(min_chaos) + "\n" + "\n\n".join(blocks) + "\n\n"
    # Insert above the GoatSounds marker when present, else above the first block.
    if OVERRIDE_MARKER in text:
        pos = text.index(OVERRIDE_MARKER)
    else:
        pieces = split_blocks(text)
        first = next((i for i, b in enumerate(pieces)
                      if b.startswith(("Show", "Hide"))), len(pieces))
        pos = len("".join(pieces[:first]))
    return UnhideResult(text=text[:pos] + section + text[pos:],
                        added=added, skipped_shown=skipped)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_lootfilter_unhide.py -v`
Expected: 9 PASS

- [ ] **Step 5: Commit**

```bash
git add poe2bot/lootfilter/unhide.py tests/test_lootfilter_unhide.py
git commit -m "feat: price-override un-hide section generation"
```

---

### Task 3: compose_filter orchestrator + real-fixture integration test

**Files:**
- Modify: `poe2bot/lootfilter/unhide.py` (append)
- Test: `tests/test_lootfilter_unhide.py` (append)

**Interfaces:**
- Consumes: `transplant(target, donor) -> TransplantResult` from `transplant.py`; everything above.
- Produces (Task 5 relies on this exact name):
  - `compose_filter(base: str, donor: str | None, items: list[PricedItem], min_chaos: float) -> tuple[str, "TransplantResult | None", UnhideResult]` — donor given: sounds first, then price section (analysis against `base`); donor None: price section only.

- [ ] **Step 1: Write the failing tests**

```python
# append to tests/test_lootfilter_unhide.py
from poe2bot.lootfilter.assets import load_donor_text
from poe2bot.lootfilter.transplant import OVERRIDE_MARKER
from poe2bot.lootfilter.unhide import compose_filter


def test_compose_with_donor_layers_sounds_then_price_on_top():
    text, sounds, prices = compose_filter(BASE, load_donor_text(),
                                          [CUR("Chance Shard", 2.0)], 1.0)
    assert sounds is not None and prices.added
    assert text.index(PRICE_MARKER_PREFIX) < text.index(OVERRIDE_MARKER)
    # hidden-detection ran against BASE: Chance Shard is hidden there -> added
    assert [i.basetype for i in prices.added] == ["Chance Shard"]


def test_compose_without_donor_is_price_only():
    text, sounds, prices = compose_filter(BASE, None, [CUR("Chance Shard", 2.0)], 1.0)
    assert sounds is None
    assert OVERRIDE_MARKER not in text and PRICE_MARKER_PREFIX in text


def test_compose_additive_strip_restores_base():
    text, _, _ = compose_filter(BASE, None, [CUR("Chance Shard", 2.0)], 1.0)
    start = text.index(PRICE_MARKER_PREFIX)
    end = text.index("Show # $type->currency")
    assert text[:start] + text[end:] == BASE


def test_compose_against_real_fubgun_snippet():
    snippet = open("tests/fixtures/fubgun_snippet.filter", encoding="utf-8").read()
    items = [CUR("Chance Shard", 2.0),                 # in the snippet's Hide d block
             CUR("Mirror of Kalandra", 900000.0)]      # shown in the s-tier block
    text, sounds, prices = compose_filter(snippet, load_donor_text(), items, 1.0)
    assert [i.basetype for i in prices.added] == ["Chance Shard"]
    assert prices.skipped_shown == 1
    assert text.index(PRICE_MARKER_PREFIX) < text.index(OVERRIDE_MARKER)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_lootfilter_unhide.py -v`
Expected: new tests FAIL — `ImportError: cannot import name 'compose_filter'`

- [ ] **Step 3: Implement**

```python
# append to poe2bot/lootfilter/unhide.py
from .transplant import TransplantResult, transplant  # noqa: E402  (bottom import mirrors usage)


def compose_filter(base: str, donor: str | None, items: list[PricedItem],
                   min_chaos: float) -> tuple[str, TransplantResult | None, UnhideResult]:
    """Layer the output filter: (optional) Goat sounds, then price overrides on top.

    Hidden-detection always runs against `base` so the report means "hidden in the
    original filter", regardless of what the sound transplant prepended."""
    sounds = transplant(base, donor) if donor is not None else None
    working = sounds.text if sounds is not None else base
    prices = apply_price_overrides(working, items, min_chaos, analyze=base)
    return prices.text, sounds, prices
```

Move the import to the top of `unhide.py` with the existing `.transplant` import
(one combined import line) — the snippet above shows the logic, not final import
placement; final file has ONE `from .transplant import ...` line at the top:
`from .transplant import OVERRIDE_MARKER, TransplantResult, _is_unconditional, _references, split_blocks, transplant`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_lootfilter_unhide.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add poe2bot/lootfilter/unhide.py tests/test_lootfilter_unhide.py
git commit -m "feat: compose_filter layers sounds and price overrides"
```

---

### Task 4: packaging suffix + price embed + min_chaos validation

**Files:**
- Modify: `poe2bot/lootfilter/package.py` (`output_filename` gains a suffix param)
- Modify: `poe2bot/bot.py` (add `to_price_embed`, `_valid_min_chaos` — module level, near `to_goatfilter_embed`)
- Test: `tests/test_lootfilter_package.py` (append), `tests/test_bot_commands.py` (append)

**Interfaces:**
- Consumes: `PricedItem`, `UnhideResult` (Tasks 1–2); `PublicFilter` (existing); `TransplantResult` (existing).
- Produces (Task 5 relies on these exact names):
  - `output_filename(filter_name: str, suffix: str = "GoatSounds") -> str` — existing callers unchanged; new: `output_filename(n, "PriceMeme")`, `output_filename(n, "Price")`.
  - `to_price_embed(pf, prices: UnhideResult, sounds, league: str, min_chaos: float, failed_categories: int) -> discord.Embed` — `sounds` is `TransplantResult | None`.
  - `_valid_min_chaos(v: float) -> bool` — `0.01 <= v <= 100000`.

- [ ] **Step 1: Write the failing tests**

```python
# append to tests/test_lootfilter_package.py
def test_output_filename_custom_suffix():
    assert output_filename("Uber-Strict Filter", "Price") == "Uber-Strict-Filter_Price.filter"
    assert output_filename("Uber-Strict Filter") == "Uber-Strict-Filter_GoatSounds.filter"
```

```python
# append to tests/test_bot_commands.py
from poe2bot.bot import _valid_min_chaos, to_price_embed
from poe2bot.lootfilter.pricing import PricedItem
from poe2bot.lootfilter.unhide import UnhideResult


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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_lootfilter_package.py tests/test_bot_commands.py -v -k "suffix or price or min_chaos"`
Expected: FAIL — missing names.

- [ ] **Step 3: Implement**

`package.py` — change signature only:

```python
def output_filename(filter_name: str, suffix: str = "GoatSounds") -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", filter_name).strip("-.")
    return f"{slug}_{suffix}.filter"
```

`bot.py` (module level; extend the existing lootfilter import lines rather than adding duplicates):

```python
def _valid_min_chaos(v: float) -> bool:
    return 0.01 <= v <= 100000


def _chaos_str(c: float) -> str:
    return f"{c:g}c"


def to_price_embed(pf, prices, sounds, league: str, min_chaos: float,
                   failed_categories: int) -> discord.Embed:
    desc = (f"Source: **{pf.owner}** · v{pf.version} · league **{league}** · "
            f"threshold **{_chaos_str(min_chaos)}**")
    if sounds is not None:
        total = len(sounds.applied) + len(sounds.unmatched)
        desc += f"\nGoat sounds applied: **{len(sounds.applied)}/{total}**"
    if not prices.added:
        desc += (f"\nNothing hidden was worth ≥ {_chaos_str(min_chaos)} — "
                 f"filter unchanged apart from sounds.")
    if failed_categories:
        desc += f"\n⚠️ prices unavailable for {failed_categories} categories"
    e = discord.Embed(title=f"{pf.name} + price un-hides", description=desc)
    lines = [f"{i.basetype} (via {i.via}) — {_chaos_str(round(i.chaos, 1))}" if i.via
             else f"{i.basetype} — {_chaos_str(round(i.chaos, 1))}" for i in prices.added]
    fields, cur = [], ""
    for ln in lines:
        if len(cur) + len(ln) + 1 > 1000 and cur:
            if len(fields) == 2:            # last allowed field -> overflow line
                shown = sum(f.count("\n") + 1 for f in fields) + cur.count("\n") + 1
                cur += f"\n…and {len(lines) - shown} more (see filter)"
                break
            fields.append(cur); cur = ""
        cur = f"{cur}\n{ln}" if cur else ln
    if cur:
        fields.append(cur)
    for i, val in enumerate(fields):
        e.add_field(name="Un-hidden items" if i == 0 else "…continued",
                    value=val[:1024], inline=False)
    e.set_footer(text='Tip: enable "apply item filter to Ritual rewards" in the game options.')
    return e
```

Note the rounding: `_chaos_str(round(i.chaos, 1))` renders `2.0 -> "2c"`, `45.0 -> "45c"`
(via `%g`), matching the embed tests.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_lootfilter_package.py tests/test_bot_commands.py -v`
Expected: all PASS (existing tests included — `output_filename` default unchanged)

- [ ] **Step 5: Commit**

```bash
git add poe2bot/lootfilter/package.py poe2bot/bot.py tests/test_lootfilter_package.py tests/test_bot_commands.py
git commit -m "feat: price embed, filename suffixes, min_chaos validation"
```

---

### Task 5: commands, wiring, README, live smoke

**Files:**
- Modify: `poe2bot/bot.py` (rename `/goatfilter`; add the two price commands; `build_bot` gains `scout_client=None`)
- Modify: `poe2bot/main.py` (pass `scout_client=client`)
- Modify: `README.md` (command list line)
- Test: full suite (no new unit tests — command handlers stay thin; all logic tested in Tasks 1–4)

**Interfaces:**
- Consumes: everything above, plus existing `Poe2ScoutClient` instance already built in `main.py:amain` as `client`.
- Produces: `/filter-fub-meme`, `/filter-price-meme`, `/filter-price` slash commands.

- [ ] **Step 1: Rename the existing command**

In `poe2bot/bot.py`, the existing handler (`@bot.tree.command(name="goatfilter", ...)`) becomes:

```python
    @bot.tree.command(name="filter-fub-meme",
                      description="Fetch a public PoE2 filter and add the Goat alert sounds")
```

Function name `goatfilter_cmd` → `filter_fub_meme_cmd`; log line `"/goatfilter donor assets unavailable"` → `"/filter-fub-meme donor assets unavailable"`. Body otherwise unchanged.

- [ ] **Step 2: Add the price commands**

`build_bot` signature (currently `..., poll_now=None, filter_client=None`):

```python
def build_bot(store: Store, league_service: LeagueService, item_service: ItemService,
              settings, poll_now=None, filter_client=None, scout_client=None) -> commands.Bot:
```

Shared core + two thin commands, placed next to `filter_fub_meme_cmd` (imports: extend the existing lootfilter import block with `from .lootfilter.pricing import PriceFetchError, fetch_priced_items` and `from .lootfilter.unhide import compose_filter`):

```python
    async def _price_filter_core(interaction: discord.Interaction, filter_id: str,
                                 min_chaos: float, with_sounds: bool):
        if filter_client is None or scout_client is None:
            await interaction.response.send_message(
                "⚠️ Filter/price fetching isn't wired in this process.", ephemeral=True)
            return
        if not _valid_filter_id(filter_id):
            await interaction.response.send_message(
                "⚠️ That doesn't look like a pathofexile2.com filter id.", ephemeral=True)
            return
        if not _valid_min_chaos(min_chaos):
            await interaction.response.send_message(
                "⚠️ min_chaos must be between 0.01 and 100000.", ephemeral=True)
            return
        await interaction.response.defer()   # public: the files are the deliverable
        try:
            pf = await filter_client.get_filter(filter_id)
        except FilterFetchError as e:
            await interaction.followup.send(f"⚠️ {e}")
            return
        donor = None
        if with_sounds:
            try:
                donor = load_donor_text()
            except OSError as e:
                log.warning("price command donor assets unavailable: %s", e)
                await interaction.followup.send("⚠️ Donor sound assets are missing on the bot host.")
                return
        try:
            league, items, failed = await fetch_priced_items(scout_client, store)
        except PriceFetchError as e:
            if not with_sounds:
                await interaction.followup.send(f"⚠️ {e} — nothing to deliver.")
                return
            # meme variant still delivers the sound-only filter, loudly flagged
            text, sounds, prices = compose_filter(pf.text, donor, [], min_chaos)
            embed = to_price_embed(pf, prices, sounds, "?", min_chaos, failed_categories=0)
            embed.description = f"⚠️ {e} — price un-hides skipped.\n" + (embed.description or "")
            await interaction.followup.send(embed=embed, files=[
                discord.File(io.BytesIO(text.encode("utf-8")),
                             filename=output_filename(pf.name, "PriceMeme")),
                discord.File(io.BytesIO(sounds_zip_bytes()), filename=SOUNDS_ZIP_NAME)])
            return
        text, sounds, prices = compose_filter(pf.text, donor, items, min_chaos)
        suffix = "PriceMeme" if with_sounds else "Price"
        files = [discord.File(io.BytesIO(text.encode("utf-8")),
                              filename=output_filename(pf.name, suffix))]
        if with_sounds:
            files.append(discord.File(io.BytesIO(sounds_zip_bytes()), filename=SOUNDS_ZIP_NAME))
        await interaction.followup.send(
            embed=to_price_embed(pf, prices, sounds, league, min_chaos, failed), files=files)

    @bot.tree.command(name="filter-price-meme",
                      description="Fubgun filter + Goat sounds + un-hide items worth ≥ min_chaos")
    @app_commands.describe(min_chaos="Un-hide items worth at least this many chaos (default 1)",
                           filter_id="pathofexile2.com filter id (default: fubgun Uber-Strict)")
    async def filter_price_meme_cmd(interaction: discord.Interaction,
                                    min_chaos: float = 1.0,
                                    filter_id: str = DEFAULT_FILTER_ID):
        await _price_filter_core(interaction, filter_id, min_chaos, with_sounds=True)

    @bot.tree.command(name="filter-price",
                      description="Fubgun filter + un-hide items worth ≥ min_chaos (no meme sounds)")
    @app_commands.describe(min_chaos="Un-hide items worth at least this many chaos (default 1)",
                           filter_id="pathofexile2.com filter id (default: fubgun Uber-Strict)")
    async def filter_price_cmd(interaction: discord.Interaction,
                               min_chaos: float = 1.0,
                               filter_id: str = DEFAULT_FILTER_ID):
        await _price_filter_core(interaction, filter_id, min_chaos, with_sounds=False)
```

- [ ] **Step 3: Wire main.py and README**

`poe2bot/main.py` — the existing `build_bot(...)` call gains `scout_client=client`:

```python
    bot = build_bot(store, league_service, item_service, settings, run_poll,
                    filter_client=filter_client, scout_client=client)
```

`README.md` — replace the `/goatfilter` sentence with:
`/filter-fub-meme` fetches fubgun's uber-strict filter (or any public filter id) and adds the Goat alert sounds; `/filter-price-meme` and `/filter-price` additionally un-hide anything worth ≥ 1 chaos (settable), listing what was un-hidden.

- [ ] **Step 4: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all PASS.

- [ ] **Step 5: Manual live smoke (one fubgun fetch + one full price sweep)**

```bash
.venv/bin/python - <<'EOF'
import asyncio, aiohttp
from poe2bot.lootfilter.client import PoeFilterClient, DEFAULT_FILTER_ID
from poe2bot.lootfilter.assets import load_donor_text
from poe2bot.lootfilter.pricing import fetch_priced_items
from poe2bot.lootfilter.unhide import compose_filter
from poe2bot.sources.poe2scout import Poe2ScoutClient

class _S:  # storeless smoke: force current-league resolution
    async def get_active_league(self): return None

async def main():
    async with aiohttp.ClientSession() as s:
        pf = await PoeFilterClient(s, "poe2bot/0.1 (smoke)").get_filter(DEFAULT_FILTER_ID)
        league, items, failed = await fetch_priced_items(
            Poe2ScoutClient(s, "poe2bot/0.1 (smoke)"), _S())
    text, sounds, prices = compose_filter(pf.text, load_donor_text(), items, 1.0)
    print(f"{pf.name} | league {league} | {len(items)} priced items ({failed} cats failed)")
    print(f"sounds {len(sounds.applied)} applied | un-hidden {len(prices.added)}, "
          f"already-shown {prices.skipped_shown}")
    for it in prices.added[:15]:
        print(f"  {it.basetype}" + (f" (via {it.via})" if it.via else ""), f"{it.chaos:.1f}c")
EOF
```

Expected: prints league, a nonzero priced-item count, sounds 17 applied, and a plausible
un-hidden list (hidden low-tier currency worth ≥1c; unique bases fubgun hides). If TLS
fails locally: `export SSL_CERT_FILE="$(.venv/bin/python -m certifi)"`.

- [ ] **Step 6: Commit**

```bash
git add poe2bot/bot.py poe2bot/main.py README.md
git commit -m "feat: /filter-fub-meme rename, /filter-price-meme and /filter-price commands"
```
