# Exchange Premium (Arbitrage) Alerts — Design

**Date:** 2026-07-08
**Status:** Draft for review

## Goal

Alert when the in-game Currency Exchange shows room to profit converting one currency
to another — e.g. Omen of Erasure cheap in its Divine pair while its Chaos pair pays a
premium: buy with div, sell for chaos, convert back. Auto-alerts on a schedule, with
commands to tune cadence and thresholds.

## What this is (and is not)

poe2scout's `SnapshotPairs` carries hourly **executed-trade aggregates** per pair — no
bid/ask, no order book. Detected routes are therefore **gross-margin estimates from
last hour's average fill ratios**: to realize one you buy in the cheap pair and post a
listing into the premium flow, which must fill. This is a cross-pair premium finder
(market-making leads), NOT risk-free arbitrage. All user-facing copy reflects that,
and the gold fee (charged per exchange trade, scales with size, not modeled — not in
any data source) is explicitly footnoted.

## Verified data facts (live probes 2026-07-07/08)

- `GET /poe2/Leagues/{league}/SnapshotPairs`: ~2,225 pairs, ~2.6 MB, one anonymous
  fetch. Per pair per side: `VolumeTraded` (units filled), `ValueTraded`,
  `StockValue`, `RelativePrice`. Snapshots exactly hourly; `GET .../ExchangeSnapshot`
  exposes the current `Epoch`.
- **Correct executed rate** A→B in a pair = `VolumeTraded_B / VolumeTraded_A`
  (validated: reproduces chaos/divine ≈ league `ChaosDivinePrice`). `RelativePrice`
  is NOT a pair-local price (prior design's error — disproven and discarded).
- **Global reference price** per currency = `ValueTraded_self / VolumeTraded_self`,
  consistent across all its pairs (validated on all active pairs). Used for the
  value gate, not for route math.
- Distribution with gates value ≥ 0.5 ex and fills ≥ 300/leg (live sample): 271
  routes, median +3.8%, 122 above +5%, 98 above +10%, top ≈ +154%. Ungated the data
  is garbage (junk-currency legs produce +2000% artifacts) — gates are load-bearing.
- Example validation: user-observed erasure-omen routes computed at −4.0% / −2.2% at
  probe time — sane magnitudes, correct mechanism, rates move hourly.

## Detection (pure module)

1. Parse SnapshotPairs → per-pair fill ratios + per-currency reference prices.
2. Enumerate triangles `anchor → X → Y → anchor` where anchor ∈ {divine, chaos,
   exalted} and X, Y are distinct non-anchor-or-anchor currencies with all three
   pairs present. (Anchor→anchor legs allowed as inner legs, e.g. ex→omen→chaos→ex
   uses the chaos/ex pair as the closing leg.)
3. Route profit = product of the three executed leg rates − 1.
4. Gates (all defaults settable, persisted):
   - each leg's min-side `VolumeTraded ≥ min_fills` (default **300**),
   - every non-anchor currency reference price ≥ `min_value_ex` (default **0.5**),
   - profit ≥ `min_profit_pct` (default **10**).
5. Dedupe: keep only the best route per off-anchor currency set (the same premium
   shows up via multiple anchors — one report each).
6. Output `Route(legs: [Leg(frm, to, rate, min_fills)], profit_pct)` sorted desc.

## Alerts & commands

- APScheduler job (id `arb`), default interval 60 min (snapshot cadence), clamped
  15–360, persisted in settings, live-rescheduled on change.
- Epoch dedup: if the snapshot `Epoch` hasn't advanced, skip the cycle entirely.
  A route re-alerts only if its profit improved ≥ 5 percentage points since last
  alert or it disappeared for ≥ 1 cycle and returned (in-memory state; restart
  re-alerts once).
- Embed: top 5 routes, each as `div → Omen of Erasure → chaos → div  +23% (fills
  880/1.6k/2.3M)` plus per-leg rates on a second line. Footer: "estimates from last
  hour's executed rates — you must post & get filled; gold fee not included."
  Silent cycle when nothing qualifies.
- `/arb-config [interval_min] [min_profit_pct] [min_fills] [min_value_ex]` —
  manage-guild, validates ranges (interval 15–360, profit 1–500, fills 10–100000,
  value 0–1000), persists, reschedules.
- `/arb-now` — manual run, defer → report (reports "nothing above thresholds" rather
  than silence).
- Failures (fetch error, malformed payload) route through the existing
  CircuitBreaker/health-channel path; a new `arb` branch in the notifier payload
  dispatch carries the embed.

## Architecture

```
poe2bot/sources/poe2scout.py   # + get_exchange_snapshot(league) -> {Epoch,...}
                               # + get_exchange_pairs(league) -> list[dict] (raw)
poe2bot/arbitrage/
  engine.py    # pure: raw pairs -> gated, deduped, sorted list[Route]
  job.py       # fetch, epoch dedup, engine, re-alert policy, embed payload
poe2bot/bot.py                 # /arb-config, /arb-now
poe2bot/main.py                # job registration (id "arb"), notifier branch
```

League resolution: `store.get_active_league()` else `scout.get_current_league()`
(same as pricing.py); command reports a hint when unresolvable.

## Testing

- Engine: handcrafted pair fixtures — a known profitable triangle, each gate
  boundary (fills, value, profit), anchor dedupe, no-routes case, sort order,
  zero-volume pair skipped.
- Re-alert policy: pure state-machine tests (improve/disappear/return, epoch skip).
- Client methods: fake-session (existing pattern).
- Integration: trimmed real SnapshotPairs fixture (~30 pairs) with a hand-verified
  expected route list.
- Live smoke (manual): full fetch + engine, print top routes with gates at defaults.

## Open follow-ups (deferred)

- GGG trade2/exchange posted-listing source (researched VIABLE) for true posted-rate
  arbitrage — a later, stronger signal source; this spec ships the poe2scout version.
- Gold-fee modeling if any source ever exposes it.
- Longer-than-3 routes (unfillable in practice; scope choice).
