# GoatFilter Sound Transplant — Design

**Date:** 2026-07-04
**Status:** Draft for review

## Goal

A slash command that fetches a public loot filter from pathofexile2.com (default:
fubgun's Uber-Strict Filter), transplants the custom alert sounds from the user's
"GoatFilter" onto it **without changing which items are shown or hidden**, and posts
the result in Discord as downloadable files.

## Non-goals

- No pushing filters to a PoE account (needs GGG OAuth; out of scope for now).
- No FilterBlade integration (profile API only stores save-state deltas, not compiled
  filters; the pathofexile2.com copy IS FilterBlade's compiled sync output).
- No item-visibility changes of any kind: no retiering, no price-driven rules, no
  new Show/Hide blocks.
- No scheduled auto-refresh. Manual command only.

## Background facts (verified 2026-07-04)

- `GET https://pathofexile2.com/internal-api/item-filters/<id>` returns JSON with
  `filter_name`, `version`, `lastUpdated`, `owner`, and `filter` (full raw text) for
  any **public** filter. No auth, plain HTTP client works. It is an undocumented
  endpoint backing their website — treat as breakable, fail gracefully.
- fubgun's Uber-Strict Filter id: `YP1pMltR` (NeverSink-based, updates in place,
  ~255 KB).
- Donor filter `GoonerWithSounds.filter` (from `~/Downloads/GoatFilter.zip`) is a
  NeverSink PoE2 filter (0.8.2c, Uber Strict) with 22 `CustomAlertSound` lines and
  18 mp3 files (~900 KB total).
  - 19 sound lines sit on NeverSink-tagged blocks (`$type->X $tier->Y` in the
    Show-line comment).
  - 3 sit on untagged FilterBlade custom blocks, identified by exact `BaseType ==`
    sets: (Vaal Orb / Orb of Chance / Chance Shard), (Perfect Jeweller's Orb),
    (Mirror of Kalandra).
- Prototype match against fubgun v0.10.3: 14/19 tag keys match exactly. The 5 misses
  are NeverSink tier renames across versions (gold `stack3` → `stack3lvl` etc.) —
  reported, not guessed (see Matching).

## Command UX

```
/goatfilter [filter_id]
```

- `filter_id` optional, defaults to `YP1pMltR`. Accepts any public pathofexile2.com
  filter id.
- Response (after deferring the interaction — fetch takes seconds):
  - **Embed:** source filter name, owner, version, lastUpdated; sounds applied
    `N/22`; list of unapplied donor sounds (tag or BaseType + mp3 name).
  - **Attachment 1:** the modified `.filter` file, named
    `<filter_name-slug>_GoatSounds.filter` (e.g. `Uber-Strict-Filter_GoatSounds.filter`).
  - **Attachment 2:** `GoatSounds-mp3s.zip` — the 18 mp3s. One-time install to the
    PoE2 filter folder; the `.filter` is the thing that changes per fetch. (~1.2 MB
    total, well under Discord's upload limit.)
- Errors (fetch failure, unknown id, private filter, malformed JSON) → ephemeral
  error message naming the cause.

## Architecture

New module, following existing conventions (`sources/poe2scout.py` client style,
commands registered in `bot.py`):

```
poe2bot/lootfilter/
  __init__.py
  client.py      # PoeFilterClient: aiohttp, GET internal-api/item-filters/<id>
  transplant.py  # pure functions: parse, build sound map, apply — no I/O
  package.py     # output filename slug + mp3 zip assembly
assets/goatfilter/
  GoonerWithSounds.filter   # donor, committed to repo
  *.mp3                     # 18 sound files, committed to repo
```

- `client.py`: `PoeFilterClient(session, ua)` with `async get_filter(filter_id) ->
  PublicFilter` (dataclass: name, owner, version, last_updated, text). Raises a
  typed error on non-200 / missing fields. Sends the bot's existing UA string.
- `transplant.py` is pure text-in/text-out — the testable core.
- Command handler in `bot.py` wires them: fetch → transplant → package → reply.
- Donor sound map is parsed from the committed donor filter at command time (cheap,
  ~230 KB regex pass; no caching needed).

## Matching algorithm (transplant.py)

1. **Split into blocks.** A block starts at a line beginning `Show` or `Hide` and
   runs until the next such line. (Donor's `CustomAlertSound` lines are unindented
   but sit inside the block span, so this holds for both files.)
2. **Donor → sound map.** For each donor block containing `CustomAlertSound`:
   - If the Show-line comment has `$type->X` and `$tier->Y`: key = `(type, tier)`.
   - Else: key = frozenset of the block's `BaseType ==` values.
   - Value = the full `CustomAlertSound "file.mp3" <vol>` line.
3. **Apply to target.** For each **Show** block in the fetched filter:
   - Exact `(type, tier)` tag match, else exact BaseType-set match.
   - On match: append the `CustomAlertSound` line (indented to match the block) and
     remove any `PlayAlertSound` / `PlayAlertSoundPositional` lines from that block,
     so the custom sound is unambiguous.
   - A donor sound may apply to multiple target blocks (all matches get it).
4. **Hide blocks are never touched.** Nothing else in any block is modified — no
   conditions, no colors, no icons, no ordering.
5. **Report.** Donor entries that matched zero Show blocks are returned as a list
   for the embed (includes tag-renames like the gold stacks, and donor rules whose
   items the target hides).

## Error handling

- Network/HTTP errors, non-JSON body, `filter` field missing → typed exceptions from
  `client.py`; command replies with a short cause ("GGG endpoint returned 404 —
  filter id wrong or filter no longer public?").
- Zero sounds matched (e.g. someone passes a non-NeverSink filter id) → still post
  the file, but the embed flags it loudly.
- Donor assets missing/unreadable at startup → command reports misconfiguration
  rather than crashing the bot.

## Testing

- `transplant.py`: unit tests on small handcrafted fixtures — tag match, BaseType
  fallback, PlayAlertSound removal, Hide untouched, multi-block application,
  unmatched reporting, idempotence (re-running on already-transplanted text doesn't
  double-append).
- One integration-style test running the real donor file against a stored snippet of
  the fubgun filter (fixtures in `tests/`, no network).
- `client.py`: mocked aiohttp session, success + failure paths, mirroring existing
  poe2scout client tests.
- No live-network tests in CI.

## Open follow-ups (explicitly deferred)

- GGG OAuth (`account:item_filter`) to read private filters / auto-push to account.
- Fuzzy tier matching for NeverSink renames (gold stacks), if the unmatched list
  bothers us in practice.
- Price-driven filter modifications (earlier brainstorm — separate feature).
