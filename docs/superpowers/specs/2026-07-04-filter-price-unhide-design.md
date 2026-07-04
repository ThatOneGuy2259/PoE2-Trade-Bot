# Filter Price Un-hide — Design

**Date:** 2026-07-04
**Status:** Draft for review
**Builds on:** `2026-07-04-goatfilter-sound-transplant-design.md` (shipped as `/goatfilter`)

## Goal

Split the filter tool into three commands and add price-driven un-hiding:

- `/filter-fub-meme` — exactly today's `/goatfilter` (fubgun filter + Goat sounds), renamed.
- `/filter-price-meme [min_chaos] [filter_id]` — fubgun → Goat sounds → un-hide
  everything worth ≥ `min_chaos` (default 1.0).
- `/filter-price [min_chaos] [filter_id]` — fubgun → un-hide only, no Goat sounds.

The reply must list exactly which items were un-hidden (they were hidden in the base
fubgun filter). The tool is **strictly additive**: it un-hides, it never hides, and it
never edits existing blocks beyond what the sound transplant already does.

## Non-goals

- No demoting/hiding of anything, ever (even items worth < threshold that fubgun shows).
- No retiering or styling changes to existing blocks.
- No rare/magic gear appraisal — only items priceable by BaseType (see Scope).
- No scheduled refresh; manual commands only.
- No filter-syntax ritual handling: the "apply filter to Ritual rewards" behavior is an
  in-game client option, not filter text (verified: no ritual keyword exists in GGG's
  filter syntax API, NeverSink's, or fubgun's filters). The price commands' embed
  carries a one-line footer reminding the user to enable that option.

## Scope of "items worth ≥ X chaos" (user-accepted trade-offs)

Prices come from poe2scout (the bot's existing 24-category registry, both families):

- **Currency-family categories** (currency, fragments, runes, essences, soul cores,
  expedition, ritual omens, reliquary keys, breach, abyss, uncut gems, lineage
  supports, delirium, incursion, idols, verisium, vaal): item name == BaseType.
  Exact, no over-showing.
- **Uniques-family categories** (accessories, armour, flasks, jewels, maps, weapons,
  sanctum): priced per **base type** as the max price across uniques on that base
  (poe2scout `Name`/`Type` fields). Un-hiding emits `Rarity Unique` + BaseType — this
  intentionally over-shows worthless uniques sharing the base (filter syntax cannot
  distinguish uniques by name; user accepted).

Chaos conversion: poe2scout league meta `DivinePrice` (exalt/div) and
`ChaosDivinePrice` (chaos/div); `chaos = price_exalt * chaos_divine / divine_exalt`
(already implemented as `signals.to_currencies` — reuse). League: the bot's active
league (`store.get_active_league()`), else poe2scout's current league.

Prices are fetched **fresh at command time** (deferred reply; ~20 requests with the
client's built-in courtesy delay, ≈10 s).

## Mechanism: prepended price-override section

Same first-match-wins mechanism the Goat-sound overrides use, new marker:

```
#=== Price overrides (>=1c) ===
```

(threshold interpolated, one decimal max). Section sits ABOVE the GoatSounds override
section when both exist (price blocks are the most specific intent). Within it:

- **One currency block:** `Show` with only a `BaseType == "..."` list of the un-hidden
  currency-family names (no Class line — exact BaseType match is sufficient and avoids
  class-name drift), bright NeverSink-ish styling: `SetFontSize 40`, white text on dark red (`SetTextColor 255 255 255 255`,
  `SetBorderColor 255 255 255 255`, `SetBackgroundColor 120 20 20 255`),
  `MinimapIcon 1 Yellow Star`, `PlayEffect Yellow`, `PlayAlertSound 2 300`.
- **One uniques block:** same styling plus `Rarity Unique`, BaseType list from the
  uniques family.

Blocks are emitted only if non-empty. Splitting into multiple blocks if a BaseType list
exceeds ~1200 chars per line is allowed (filter lines have no hard documented cap, but
stay conservative and wrap into sibling blocks with identical bodies).

### Which items qualify as "hidden originally"

Reuse the first-referencing-block analysis from `transplant.py` (exact `BaseType ==`
match + soft `BaseType` substring match), extended rarity-aware for uniques:

- **Currency item** is hidden iff its first referencing block is a `Hide`, OR a
  conditional `Show` (narrowing conditions — some instances hidden), OR no block
  references it (falls through to fubgun's final fallback, and NeverSink strict
  filters' fallback hides). All three cases qualify for un-hiding.
- **Unique base** is hidden iff scanning only blocks that could match a Unique-rarity
  item (no `Rarity` condition, or a `Rarity` condition including `Unique`), the first
  reference is `Hide`/conditional/absent. This prevents clobbering fubgun's existing
  unique tier styling: bases his filter already shows as uniques are NOT prepended.
- Items already visibly shown are never added — the override section contains only
  genuine un-hides, so the report == the section contents.

## Report embed (price commands)

- Header line: source filter name/owner/version, threshold, league, sound-transplant
  summary (meme variant only).
- **Un-hidden items** field(s): sorted by chaos value descending, `name — 12.3c` per
  line; unique bases as `BaseType (via Unique Name) — 45c`. Discord field cap 1024
  chars each, up to 3 fields, then `…and N more (see filter)`.
- Zero un-hides → "Nothing hidden was worth ≥ X chaos — filter unchanged apart from
  sounds." (and no empty marker section is emitted).
- Footer: `Tip: enable "apply item filter to Ritual rewards" in the game options.`
- Attachments: the `.filter` (named `<slug>_PriceMeme.filter` / `<slug>_Price.filter`)
  plus, for the meme variant only, the sounds zip.

## Architecture

```
poe2bot/lootfilter/
  pricing.py   # poe2scout -> list[PricedItem]; league + chaos conversion (async, I/O)
  unhide.py    # pure: (filter_text, [PricedItem], threshold) -> UnhideResult
  transplant.py, client.py, package.py, assets.py  # unchanged
```

- `PricedItem(basetype: str, chaos: float, family: str, via: str | None)` — `via` is
  the unique's name for uniques-family items (embed renders `Heavy Belt (via
  Headhunter) — 45c`), `None` for currency-family.
- `pricing.fetch_priced_items(scout_client, store) -> tuple[str, list[PricedItem]]`
  (league display name + items). Categories that fail individually are skipped with a
  count reported ("prices unavailable for N categories") rather than failing the whole
  command; if ALL fail → command error.
- `unhide.apply_price_overrides(text, items, min_chaos) -> UnhideResult(text, added:
  list[PricedItem], skipped_shown: int)` — pure, testable; `added` sorted by chaos desc.
- `bot.py`: one shared handler core; three thin command registrations. `build_bot`
  signature unchanged (`filter_client` already passed; scout client is already
  reachable — pass it in as `scout_client=None` following the same optional pattern).
- Existing `goatfilter_cmd` becomes `/filter-fub-meme` (same body; rename only).
  `DEFAULT_FILTER_ID` unchanged.

## Robustness requirements

- `min_chaos` validated: 0.01–100000, else ephemeral rejection pre-defer.
- `filter_id` validation unchanged (existing `_valid_filter_id`).
- Strictly-additive guarantee testable: stripping the two marker sections from the
  output must yield byte-identical text to the sound-only (or raw, for `/filter-price`)
  result. A dedicated test asserts this.
- Never emit `Hide` in generated sections (asserted in tests).
- Idempotent: price marker present → recompute nothing, return text unchanged (prices
  shift between runs; the user re-runs against a FRESH fubgun fetch each time, so
  idempotence only guards accidental double-application in one run).
- poe2scout item names can contain no quotes today; if a name ever contains `"`, skip
  it with a log warning rather than emit broken syntax.

## Testing

- `unhide.py` unit tests: currency hidden→added; currency conditionally-shown→added;
  currency already shown→excluded (`skipped_shown` counted); unique base hidden→added
  with `Rarity Unique`; unique base already shown as unique→excluded; threshold
  filtering; sorting; quote-name skip; strictly-additive strip test; no-Hide assert;
  empty result → no marker.
- `pricing.py`: fake scout client (existing fake-session/`Poe2ScoutClient` test
  patterns), chaos conversion, partial category failure, all-fail error.
- Command layer: embed builder unit tests (overflow, zero-unhide, footer); rename
  covered by existing tests updated to the new name.
- Real-fixture test: run against `tests/fixtures/fubgun_snippet.filter` with synthetic
  prices (e.g. price the snippet's Hide-block Chance Shard at 2c → appears in added).
- Live smoke (manual step): `/filter-price` pipeline end-to-end printing added counts.

## Open follow-ups (explicitly deferred)

- Tier renames alias table for donor sounds (gold stacks) — separate small change.
- Hiding/demotion of worthless-but-shown items (explicitly out of scope "for now").
- Unique-name-precision un-hiding if GGG ever adds name matching to filter syntax.
