# Exchange Premium Alerts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Scheduled Discord alerts for cross-pair premium routes on the PoE2 in-game Currency Exchange (e.g. buy omen with div, sell for chaos), from poe2scout hourly exchange snapshots, with `/arb-config` and `/arb-now`.

**Architecture:** Two poe2scout client methods fetch the raw snapshot; `poe2bot/arbitrage/engine.py` (pure) turns pairs into executed-rate lookups and enumerates anchor triangles with a dynamic noise floor (the all-anchor cycle's own deviation); `poe2bot/arbitrage/policy.py` (pure state machine) decides what alerts; `poe2bot/arbitrage/job.py` orchestrates and builds the embed; main.py registers the job (`id="arb"`) and a notifier branch; bot.py adds the two commands, receiving the scheduler handle for live rescheduling.

**Tech Stack:** Python 3.11, aiohttp, discord.py 2.x, APScheduler 3.x, pytest (`asyncio_mode = "auto"`), stdlib.

**Spec:** `docs/superpowers/specs/2026-07-08-exchange-premium-alerts-design.md`

## Global Constraints

- Executed rate A→B in a pair = `VolumeTraded_B / VolumeTraded_A`. Reference price of a currency = `ValueTraded_self / VolumeTraded_self`. RelativePrice is never used.
- Anchors = `("divine", "chaos", "exalted")`. All-anchor triangles never alert; the div→ex→chaos→div cycle defines `anchor_dev`; effective profit floor = `max(min_profit_pct, 2 * anchor_dev_pct)`.
- Gate defaults (settable, persisted in settings table as strings): `arb_interval_min=60` (clamp 15–360), `arb_min_profit_pct=25` (1–500), `arb_min_fills=1000` (10–100000), `arb_min_notional_ex=1000` (0–1000000), `arb_min_value_ex=0.5` (0–1000).
- Alert policy: skip cycle if snapshot Epoch unchanged; first alert after qualifying 2 consecutive epochs; re-alert only on ≥10pp improvement; disappearing for ≥2 cycles resets persistence.
- Embed framing: gross-margin estimates; footer carries the noise baseline AND "estimates from last hour's executed rates — you must post & get filled; gold fee not included."
- Honest reporting: routes deduped to best-per-non-anchor-currency-set; top 5 per embed; silent scheduled cycle when nothing qualifies ( `/arb-now` reports the empty case in words).
- No live-network tests; fake sessions/clients per `tests/test_poe2scout.py` / `tests/test_lootfilter_pricing.py` patterns.
- Run tests with `.venv/bin/python -m pytest <path> -v`. Commits end with the repo's `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>` trailer.

---

### Task 1: poe2scout client — exchange endpoints

**Files:**
- Modify: `poe2bot/sources/poe2scout.py` (append two methods to `Poe2ScoutClient`)
- Test: `tests/test_poe2scout.py` (append)

**Interfaces:**
- Consumes: existing `Poe2ScoutClient` (`self._base`, `self._realm`, `self._headers()`, `self._session`, quote from urllib already imported).
- Produces (Task 5 relies on): `async get_exchange_snapshot(league: str) -> dict` (has `Epoch`), `async get_exchange_pairs(league: str) -> list[dict]` (raw SnapshotPairs list).

- [ ] **Step 1: Write the failing tests**

```python
# append to tests/test_poe2scout.py
async def test_get_exchange_snapshot_hits_endpoint():
    sess = _FakeSession({"Epoch": 1783526400, "BaseCurrencyApiId": "exalted"})
    client = Poe2ScoutClient(sess, ua="poe2bot/test", req_delay_s=0)
    snap = await client.get_exchange_snapshot("Rise of the Abyssal")
    assert snap["Epoch"] == 1783526400
    assert "/Leagues/Rise%20of%20the%20Abyssal/ExchangeSnapshot" in str(sess.last_url)


async def test_get_exchange_pairs_returns_raw_list():
    sess = _FakeSession([{"CurrencyOne": {"ApiId": "vaal"}}])
    client = Poe2ScoutClient(sess, ua="poe2bot/test", req_delay_s=0)
    pairs = await client.get_exchange_pairs("Rise of the Abyssal")
    assert pairs[0]["CurrencyOne"]["ApiId"] == "vaal"
    assert "/SnapshotPairs" in str(sess.last_url)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_poe2scout.py -v -k exchange`
Expected: FAIL — `AttributeError: 'Poe2ScoutClient' object has no attribute 'get_exchange_snapshot'`

- [ ] **Step 3: Implement** (append to `Poe2ScoutClient`; mirror `get_leagues_meta`'s shape)

```python
    async def get_exchange_snapshot(self, league: str) -> dict:
        """Current in-game Currency Exchange snapshot header (Epoch, base currency)."""
        url = f"{self._base}/{self._realm}/Leagues/{quote(league, safe='')}/ExchangeSnapshot"
        async with self._session.get(url, headers=self._headers()) as r:
            r.raise_for_status()
            return await r.json()

    async def get_exchange_pairs(self, league: str) -> list[dict]:
        """Raw SnapshotPairs list (~2.2k pairs, one fetch) for the current snapshot."""
        url = f"{self._base}/{self._realm}/Leagues/{quote(league, safe='')}/SnapshotPairs"
        async with self._session.get(url, headers=self._headers()) as r:
            r.raise_for_status()
            return await r.json()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_poe2scout.py -v`
Expected: all PASS (existing tests included)

- [ ] **Step 5: Commit**

```bash
git add poe2bot/sources/poe2scout.py tests/test_poe2scout.py
git commit -m "feat: poe2scout exchange snapshot endpoints"
```

---

### Task 2: engine — market model from raw pairs

**Files:**
- Create: `poe2bot/arbitrage/__init__.py` (empty)
- Create: `poe2bot/arbitrage/engine.py`
- Test: `tests/test_arbitrage_engine.py`

**Interfaces:**
- Consumes: nothing (pure).
- Produces (Tasks 3, 5 rely on):
  - `@dataclass(frozen=True) Market(rates, fills, notionals, ref, adj)` — internal dict shapes documented in code; built ONLY via `build_market`.
  - `build_market(raw_pairs: list[dict]) -> Market` — skips zero-volume sides; `market.rate(f, t) -> float | None` (executed units of t per 1 f), `market.min_fills(f, t) -> int | None`, `market.min_notional_ex(f, t) -> float | None` (min over the two sides of units×ref), `market.ref(c) -> float` (0.0 unknown), `market.adjacent(c) -> set[str]`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_arbitrage_engine.py
import pytest
from poe2bot.arbitrage.engine import build_market


def pair(a, va, vala, b, vb, valb):
    return {
        "CurrencyOne": {"ApiId": a}, "CurrencyOneData":
            {"VolumeTraded": va, "ValueTraded": str(vala), "StockValue": "0"},
        "CurrencyTwo": {"ApiId": b}, "CurrencyTwoData":
            {"VolumeTraded": vb, "ValueTraded": str(valb), "StockValue": "0"},
    }


# chaos/divine: 8300 chaos <-> 1000 divine traded; ref chaos 0.12ex, divine 670ex
PAIRS = [
    pair("chaos", 8300, 8300 * 0.12, "divine", 1000, 1000 * 670.0),
    pair("divine", 500, 500 * 670.0, "exalted", 335000, 335000 * 1.0),
    pair("dead", 0, 0, "chaos", 50, 6.0),          # zero-volume side -> skipped
]


def test_rate_is_fill_ratio_both_directions():
    m = build_market(PAIRS)
    assert m.rate("chaos", "divine") == pytest.approx(1000 / 8300)
    assert m.rate("divine", "chaos") == pytest.approx(8300 / 1000)
    assert m.rate("chaos", "exalted") is None       # pair absent


def test_ref_price_and_notional_and_fills():
    m = build_market(PAIRS)
    assert m.ref("divine") == pytest.approx(670.0)
    assert m.ref("unknown") == 0.0
    assert m.min_fills("chaos", "divine") == 1000   # min side
    # notional: min(8300*0.12, 1000*670) = 996 ex
    assert m.min_notional_ex("chaos", "divine") == pytest.approx(996.0)


def test_zero_volume_pair_excluded_and_adjacency():
    m = build_market(PAIRS)
    assert m.rate("dead", "chaos") is None
    assert m.adjacent("divine") == {"chaos", "exalted"}
    assert "dead" not in m.adjacent("chaos")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_arbitrage_engine.py -v`
Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: Implement**

```python
# poe2bot/arbitrage/engine.py
"""Cross-pair premium detection over poe2scout exchange snapshots.

Pure module: raw SnapshotPairs JSON in, gated routes out. Executed rate A->B in a
pair is VolumeTraded_B / VolumeTraded_A (validated against league exchange rates);
RelativePrice is never used. Detected routes are gross-margin ESTIMATES from
hour-averaged fills, not risk-free arbitrage — calibration and honest framing live
in the spec (docs/superpowers/specs/2026-07-08-exchange-premium-alerts-design.md).
"""
from __future__ import annotations
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Market:
    # key: frozenset({a, b}) -> {a: units_traded, b: units_traded}
    _vol: dict = field(default_factory=dict)
    # currency -> reference price in exalted (ValueTraded/VolumeTraded, first seen)
    _ref: dict = field(default_factory=dict)
    _adj: dict = field(default_factory=dict)

    def rate(self, frm: str, to: str) -> float | None:
        v = self._vol.get(frozenset((frm, to)))
        return (v[to] / v[frm]) if v else None

    def min_fills(self, frm: str, to: str) -> int | None:
        v = self._vol.get(frozenset((frm, to)))
        return min(v.values()) if v else None

    def min_notional_ex(self, frm: str, to: str) -> float | None:
        v = self._vol.get(frozenset((frm, to)))
        if not v:
            return None
        return min(units * self._ref.get(c, 0.0) for c, units in v.items())

    def ref(self, currency: str) -> float:
        return self._ref.get(currency, 0.0)

    def adjacent(self, currency: str) -> set[str]:
        return self._adj.get(currency, set())


def build_market(raw_pairs: list[dict]) -> Market:
    vol: dict = {}
    ref: dict = {}
    adj: dict = {}
    for p in raw_pairs:
        a, da = p["CurrencyOne"]["ApiId"], p["CurrencyOneData"]
        b, db = p["CurrencyTwo"]["ApiId"], p["CurrencyTwoData"]
        va, vb = int(da["VolumeTraded"]), int(db["VolumeTraded"])
        if va <= 0 or vb <= 0:
            continue
        vol[frozenset((a, b))] = {a: va, b: vb}
        ref.setdefault(a, float(da["ValueTraded"]) / va)
        ref.setdefault(b, float(db["ValueTraded"]) / vb)
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    return Market(_vol=vol, _ref=ref, _adj=adj)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_arbitrage_engine.py -v`
Expected: 3 PASS

- [ ] **Step 5: Commit**

```bash
git add poe2bot/arbitrage/__init__.py poe2bot/arbitrage/engine.py tests/test_arbitrage_engine.py
git commit -m "feat: arbitrage market model from exchange pairs"
```

---

### Task 3: engine — triangle routes, noise floor, gates, dedupe

**Files:**
- Modify: `poe2bot/arbitrage/engine.py` (append)
- Test: `tests/test_arbitrage_engine.py` (append)

**Interfaces:**
- Consumes: `Market` from Task 2.
- Produces (Tasks 4–6 rely on):
  - `ANCHORS = ("divine", "chaos", "exalted")`
  - `@dataclass(frozen=True) EngineConfig(min_profit_pct=25.0, min_fills=1000, min_notional_ex=1000.0, min_value_ex=0.5)`
  - `@dataclass(frozen=True) Leg(frm: str, to: str, rate: float, fills: int)`
  - `@dataclass(frozen=True) Route(legs: tuple[Leg, ...], profit_pct: float)` with property `key -> frozenset[str]` (non-anchor currencies; used by policy + dedupe).
  - `anchor_deviation_pct(market) -> float` — `abs(product(div→ex→chaos→div) − 1) × 100`, 0.0 if any leg missing.
  - `find_routes(market, cfg) -> tuple[list[Route], float]` — `(sorted routes, anchor_dev_pct)`; effective floor `max(cfg.min_profit_pct, 2 * anchor_dev)`.

- [ ] **Step 1: Write the failing tests**

```python
# append to tests/test_arbitrage_engine.py
from poe2bot.arbitrage.engine import ANCHORS, EngineConfig, anchor_deviation_pct, find_routes

# Consistent anchor cycle (dev = 0) + one omen priced 20 ex in its div pair but
# 30 ex-equivalent in its chaos pair -> route div -> omen -> chaos -> div ~ +50%.
# ref prices: divine 600ex, chaos 0.12ex, exalted 1ex, omen 20ex.
BASE_PAIRS = [
    pair("chaos", 5000 * 5000, 5000 * 5000 * 0.12, "divine", 5000, 5000 * 600.0),
    pair("divine", 5000, 5000 * 600.0, "exalted", 5000 * 600, 5000 * 600 * 1.0),
    pair("chaos", 8, 8 * 0.12, "exalted", 1, 1.0),  # tiny; consistent (1 ex = 8.333c ~ 8)
    # divine pair: 30 omen per div (omen ~ 20 ex)
    pair("omen", 30000, 30000 * 20.0, "divine", 1000, 1000 * 600.0),
    # chaos pair: 1 omen fetches 250 chaos (= 30 ex-equiv) -> premium
    pair("omen", 2000, 2000 * 20.0, "chaos", 500000, 500000 * 0.12),
]
CFG = EngineConfig(min_profit_pct=25.0, min_fills=100, min_notional_ex=100.0,
                   min_value_ex=0.5)


def test_anchor_deviation_zero_when_cycle_consistent():
    # make the ex/chaos leg exactly consistent: 1 divine = 600 ex = 5000 chaos
    pairs = BASE_PAIRS[:2] + [pair("chaos", 50000, 50000 * 0.12, "exalted", 6000, 6000.0)]
    dev = anchor_deviation_pct(build_market(pairs))
    assert dev == pytest.approx(0.0, abs=0.5)


def test_find_routes_detects_premium_and_reports_legs():
    pairs = BASE_PAIRS[:2] + [pair("chaos", 50000, 50000 * 0.12, "exalted", 6000, 6000.0)] + BASE_PAIRS[3:]
    routes, dev = find_routes(build_market(pairs), CFG)
    assert routes, "expected the omen premium route"
    top = routes[0]
    assert top.key == frozenset({"omen"})
    assert top.profit_pct > 25
    assert [(l.frm, l.to) for l in top.legs][0][0] in ANCHORS
    assert all(l.fills >= 100 for l in top.legs)


def test_all_anchor_triangle_never_alerts_but_sets_floor():
    # skew div/ex so the anchor cycle itself shows +40% -> floor becomes 80%
    skewed = [
        pair("chaos", 5000 * 5000, 5000 * 5000 * 0.12, "divine", 5000, 5000 * 600.0),
        pair("divine", 5000, 5000 * 600.0, "exalted", int(5000 * 600 * 1.4), 5000 * 600 * 1.4),
        pair("chaos", 50000, 50000 * 0.12, "exalted", 6000, 6000.0),
    ] + BASE_PAIRS[3:]
    routes, dev = find_routes(build_market(skewed), CFG)
    assert dev > 30
    # omen route (~+50%) is now BELOW the dynamic floor (2*dev > 60) -> filtered
    assert routes == []


def test_gates_fills_notional_value():
    m = build_market(BASE_PAIRS[:2] + [pair("chaos", 50000, 50000 * 0.12, "exalted", 6000, 6000.0)] + BASE_PAIRS[3:])
    assert find_routes(m, EngineConfig(25.0, min_fills=10**7, min_notional_ex=100, min_value_ex=0.5))[0] == []
    assert find_routes(m, EngineConfig(25.0, min_fills=100, min_notional_ex=10**9, min_value_ex=0.5))[0] == []
    assert find_routes(m, EngineConfig(25.0, min_fills=100, min_notional_ex=100, min_value_ex=100.0))[0] == []


def test_dedupe_keeps_best_route_per_currency_set():
    pairs = BASE_PAIRS[:2] + [pair("chaos", 50000, 50000 * 0.12, "exalted", 6000, 6000.0)] + BASE_PAIRS[3:] + [
        pair("omen", 3000, 3000 * 20.0, "exalted", 60000, 60000.0),  # third omen pair
    ]
    routes, _ = find_routes(build_market(pairs), CFG)
    assert len([r for r in routes if r.key == frozenset({"omen"})]) == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_arbitrage_engine.py -v`
Expected: new tests FAIL — `ImportError: cannot import name 'find_routes'`

- [ ] **Step 3: Implement**

```python
# append to poe2bot/arbitrage/engine.py
ANCHORS = ("divine", "chaos", "exalted")


@dataclass(frozen=True)
class EngineConfig:
    min_profit_pct: float = 25.0
    min_fills: int = 1000
    min_notional_ex: float = 1000.0
    min_value_ex: float = 0.5


@dataclass(frozen=True)
class Leg:
    frm: str
    to: str
    rate: float
    fills: int


@dataclass(frozen=True)
class Route:
    legs: tuple[Leg, ...]
    profit_pct: float

    @property
    def key(self) -> frozenset[str]:
        """Non-anchor currencies — dedupe/re-alert identity."""
        return frozenset(c for l in self.legs for c in (l.frm, l.to)) - set(ANCHORS)


def anchor_deviation_pct(market: Market) -> float:
    """|div->ex->chaos->div − 1| in % — the model's own measurement error this hour.

    The three most liquid currencies cannot present a real premium; any deviation
    here is direction-mix noise baked into averaged fill ratios."""
    prod = 1.0
    for frm, to in (("divine", "exalted"), ("exalted", "chaos"), ("chaos", "divine")):
        r = market.rate(frm, to)
        if r is None:
            return 0.0
        prod *= r
    return abs(prod - 1.0) * 100.0


def _leg(market: Market, frm: str, to: str, cfg: EngineConfig) -> Leg | None:
    rate = market.rate(frm, to)
    fills = market.min_fills(frm, to)
    notional = market.min_notional_ex(frm, to)
    if rate is None or fills < cfg.min_fills or notional < cfg.min_notional_ex:
        return None
    return Leg(frm=frm, to=to, rate=rate, fills=fills)


def find_routes(market: Market, cfg: EngineConfig) -> tuple[list[Route], float]:
    anchor_dev = anchor_deviation_pct(market)
    floor = max(cfg.min_profit_pct, 2.0 * anchor_dev)
    best: dict[frozenset, Route] = {}
    # No triangle-level dedupe here: the two orientations of a triangle have
    # near-reciprocal products (only one can profit), so both must be evaluated;
    # best-per-key below absorbs duplicates. (A `seen` set keyed on the undirected
    # triangle made route survival depend on set-iteration order — real bug.)
    for a in ANCHORS:
        for b in market.adjacent(a):
            for c in market.adjacent(b) & market.adjacent(a):
                if b == a or c == a or c == b:
                    continue
                non_anchor = {b, c} - set(ANCHORS)
                if not non_anchor:
                    continue                     # all-anchor: baseline only, never alerts
                if any(market.ref(x) < cfg.min_value_ex for x in non_anchor):
                    continue
                legs = (_leg(market, a, b, cfg), _leg(market, b, c, cfg),
                        _leg(market, c, a, cfg))
                if any(l is None for l in legs):
                    continue
                profit = (legs[0].rate * legs[1].rate * legs[2].rate - 1.0) * 100.0
                if profit < floor:
                    continue
                route = Route(legs=legs, profit_pct=profit)
                cur = best.get(route.key)
                if cur is None or route.profit_pct > cur.profit_pct:
                    best[route.key] = route
    return sorted(best.values(), key=lambda r: r.profit_pct, reverse=True), anchor_dev
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_arbitrage_engine.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add poe2bot/arbitrage/engine.py tests/test_arbitrage_engine.py
git commit -m "feat: triangle route detection with dynamic noise floor"
```

---

### Task 4: alert policy state machine

**Files:**
- Create: `poe2bot/arbitrage/policy.py`
- Test: `tests/test_arbitrage_policy.py`

**Interfaces:**
- Consumes: `Route` from Task 3 (only `.key` and `.profit_pct`).
- Produces (Task 5 relies on): `class AlertPolicy` with `update(epoch: int, routes: list[Route]) -> list[Route]` — returns the routes to alert this cycle, implementing: same-epoch skip (returns []), 2-consecutive-epoch persistence before first alert, ≥10pp improvement re-alert, disappearance ≥2 cycles resets persistence. In-memory only.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_arbitrage_policy.py
from poe2bot.arbitrage.engine import Leg, Route
from poe2bot.arbitrage.policy import AlertPolicy


def route(name, pct):
    return Route(legs=(Leg("divine", name, 1.0, 5000),
                       Leg(name, "chaos", 1.0, 5000),
                       Leg("chaos", "divine", 1.0, 5000)), profit_pct=pct)


def test_first_alert_needs_two_consecutive_epochs():
    p = AlertPolicy()
    assert p.update(1, [route("omen", 30)]) == []           # first sighting: hold
    out = p.update(2, [route("omen", 31)])                  # second epoch: alert
    assert [r.key for r in out] == [frozenset({"omen"})]


def test_same_epoch_is_skipped_entirely():
    p = AlertPolicy()
    p.update(1, [route("omen", 30)])
    assert p.update(1, [route("omen", 99)]) == []           # epoch unchanged
    assert p.update(2, [route("omen", 30)]) != []           # advances normally


def test_realert_only_on_10pp_improvement():
    p = AlertPolicy()
    p.update(1, [route("omen", 30)])
    assert p.update(2, [route("omen", 30)]) != []           # first alert
    assert p.update(3, [route("omen", 35)]) == []           # +5pp: silent
    assert p.update(4, [route("omen", 41)]) != []           # +11pp vs alerted 30
    assert p.update(5, [route("omen", 45)]) == []           # +4pp vs alerted 41


def test_disappear_two_cycles_resets_persistence():
    p = AlertPolicy()
    p.update(1, [route("omen", 30)])
    p.update(2, [route("omen", 30)])                        # alerted
    p.update(3, [])                                          # gone 1
    p.update(4, [])                                          # gone 2 -> reset
    assert p.update(5, [route("omen", 30)]) == []           # must persist again
    assert p.update(6, [route("omen", 30)]) != []


def test_one_cycle_gap_does_not_reset_alerted_state():
    p = AlertPolicy()
    p.update(1, [route("omen", 30)])
    p.update(2, [route("omen", 30)])                        # alerted at 30
    p.update(3, [])                                          # gone 1 only
    assert p.update(4, [route("omen", 33)]) == []           # back, +3pp: still silent
    # the alerted baseline (30) must have survived the gap: +5pp still silent,
    # (a buggy reset would treat this as a fresh route and alert after 2 epochs)
    assert p.update(5, [route("omen", 35)]) == []
    assert p.update(6, [route("omen", 41)]) != []           # +11pp vs 30: alerts
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_arbitrage_policy.py -v`
Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: Implement**

```python
# poe2bot/arbitrage/policy.py
"""Alert damping for premium routes.

Hourly averaged ratios carry ~±15% noise, so: a route must qualify in 2
consecutive epochs before its first alert; an alerted route re-alerts only when
its profit improves >= 10 percentage points; disappearing for >= 2 cycles resets
persistence. State is in-memory — a restart delays (never duplicates) alerts.
"""
from __future__ import annotations

REALERT_PP = 10.0
PERSIST_EPOCHS = 2
RESET_AFTER_MISSING = 2


class AlertPolicy:
    def __init__(self):
        self._last_epoch: int | None = None
        self._streak: dict[frozenset, int] = {}       # consecutive qualifying epochs
        self._alerted_pct: dict[frozenset, float] = {}
        self._missing: dict[frozenset, int] = {}

    @property
    def last_epoch(self) -> int | None:
        return self._last_epoch

    def update(self, epoch: int, routes: list) -> list:
        if epoch == self._last_epoch:
            return []
        self._last_epoch = epoch
        present = {r.key: r for r in routes}
        # age out absentees — union, NOT concatenation: an alerted key lives in both
        # dicts and double-visiting it would double-count its missing cycles
        for key in set(self._streak) | set(self._alerted_pct):
            if key in present:
                continue
            self._missing[key] = self._missing.get(key, 0) + 1
            if self._missing[key] >= RESET_AFTER_MISSING:
                self._streak.pop(key, None)
                self._alerted_pct.pop(key, None)
                self._missing.pop(key, None)
        out = []
        for key, r in present.items():
            self._missing.pop(key, None)
            self._streak[key] = self._streak.get(key, 0) + 1
            alerted = self._alerted_pct.get(key)
            if alerted is None:
                if self._streak[key] >= PERSIST_EPOCHS:
                    self._alerted_pct[key] = r.profit_pct
                    out.append(r)
            elif r.profit_pct - alerted >= REALERT_PP:
                self._alerted_pct[key] = r.profit_pct
                out.append(r)
        return out
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_arbitrage_policy.py -v`
Expected: 5 PASS

- [ ] **Step 5: Commit**

```bash
git add poe2bot/arbitrage/policy.py tests/test_arbitrage_policy.py
git commit -m "feat: arb alert damping policy"
```

---

### Task 5: job orchestration + embed

**Files:**
- Create: `poe2bot/arbitrage/job.py`
- Test: `tests/test_arbitrage_job.py`

**Interfaces:**
- Consumes: Tasks 1–4 (`get_exchange_snapshot`, `get_exchange_pairs`, `build_market`, `find_routes`, `EngineConfig`, `AlertPolicy`); `signals` not needed; store settings via `store.get_setting`.
- Produces (Task 6 relies on):
  - `DEFAULTS = {"arb_interval_min": 60, "arb_min_profit_pct": 25.0, "arb_min_fills": 1000, "arb_min_notional_ex": 1000.0, "arb_min_value_ex": 0.5}`
  - `async load_engine_config(store) -> EngineConfig` (settings with fallbacks).
  - `class ArbScanError(Exception)` — user-presentable (`/arb-now` shows `str(e)`, e.g. the no-league `/setleague` hint).
  - `async run_arb_scan(store, scout, policy, notify, *, force: bool = False) -> tuple[list, float, str]` — resolves league (active setting else current), fetches snapshot + pairs, builds market, finds routes, applies policy (bypassed when `force` — `/arb-now` reports current routes regardless of damping and does NOT mutate policy state), sends `{"arb": {...}}` through `notify` only for non-forced runs with alerts; returns `(routes, anchor_dev, league)` for the command path.
  - `to_arb_embed(routes, anchor_dev: float, league: str) -> discord.Embed` — top 5, per-route line `div → omen-x → chaos → div  +32.5%` + second line with per-leg rates and fills; footer: `model noise this hour: ±N% · estimates from last hour's executed rates — you must post & get filled; gold fee not included`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_arbitrage_job.py
from poe2bot.arbitrage.engine import EngineConfig, Leg, Route
from poe2bot.arbitrage.job import DEFAULTS, load_engine_config, run_arb_scan, to_arb_embed
from poe2bot.arbitrage.policy import AlertPolicy


class FakeStore:
    def __init__(self, settings=None, league=None):
        self._s = settings or {}
        self._l = league
    async def get_setting(self, key): return self._s.get(key)
    async def get_active_league(self): return self._l


def _r(pct=30.0):
    return Route(legs=(Leg("divine", "omen", 0.03, 2000),
                       Leg("omen", "chaos", 250.0, 1500),
                       Leg("chaos", "divine", 0.00013, 90000)), profit_pct=pct)


async def test_load_engine_config_defaults_and_overrides():
    cfg = await load_engine_config(FakeStore())
    assert cfg == EngineConfig(25.0, 1000, 1000.0, 0.5)
    cfg = await load_engine_config(FakeStore({"arb_min_profit_pct": "40",
                                              "arb_min_fills": "500"}))
    assert cfg.min_profit_pct == 40.0 and cfg.min_fills == 500


def test_embed_shows_routes_noise_and_caveats():
    e = to_arb_embed([_r(32.5)], anchor_dev=6.2, league="TestLeague")
    assert "TestLeague" in e.title or "TestLeague" in (e.description or "")
    body = (e.description or "") + "".join(f.value or "" for f in e.fields)
    assert "divine" in body and "omen" in body and "+32.5%" in body
    ft = e.footer.text or ""
    assert "±6.2%" in ft and "gold fee" in ft


def test_embed_caps_at_five_routes():
    e = to_arb_embed([_r(50 - i) for i in range(9)], anchor_dev=1.0, league="L")
    body = (e.description or "") + "".join(f.value or "" for f in e.fields)
    assert "+46.0%" in body               # 5th-best route present
    assert "+45.0%" not in body           # 6th-best route absent


PAIRS_JSON = [  # minimal: consistent anchors + one premium omen (same shape as engine tests)
    {"CurrencyOne": {"ApiId": "chaos"}, "CurrencyOneData": {"VolumeTraded": 25_000_000, "ValueTraded": "3000000", "StockValue": "0"},
     "CurrencyTwo": {"ApiId": "divine"}, "CurrencyTwoData": {"VolumeTraded": 5000, "ValueTraded": "3000000", "StockValue": "0"}},
    {"CurrencyOne": {"ApiId": "divine"}, "CurrencyOneData": {"VolumeTraded": 5000, "ValueTraded": "3000000", "StockValue": "0"},
     "CurrencyTwo": {"ApiId": "exalted"}, "CurrencyTwoData": {"VolumeTraded": 3_000_000, "ValueTraded": "3000000", "StockValue": "0"}},
    {"CurrencyOne": {"ApiId": "chaos"}, "CurrencyOneData": {"VolumeTraded": 50000, "ValueTraded": "6000", "StockValue": "0"},
     "CurrencyTwo": {"ApiId": "exalted"}, "CurrencyTwoData": {"VolumeTraded": 6000, "ValueTraded": "6000", "StockValue": "0"}},
    {"CurrencyOne": {"ApiId": "omen"}, "CurrencyOneData": {"VolumeTraded": 30000, "ValueTraded": "600000", "StockValue": "0"},
     "CurrencyTwo": {"ApiId": "divine"}, "CurrencyTwoData": {"VolumeTraded": 1000, "ValueTraded": "600000", "StockValue": "0"}},
    {"CurrencyOne": {"ApiId": "omen"}, "CurrencyOneData": {"VolumeTraded": 2000, "ValueTraded": "40000", "StockValue": "0"},
     "CurrencyTwo": {"ApiId": "chaos"}, "CurrencyTwoData": {"VolumeTraded": 500_000, "ValueTraded": "60000", "StockValue": "0"}},
]


class FakeScout:
    def __init__(self):
        self.epoch = 1000
    async def get_current_league(self): return "TestLeague"
    async def get_exchange_snapshot(self, league): return {"Epoch": self.epoch}
    async def get_exchange_pairs(self, league): return PAIRS_JSON


async def test_run_arb_scan_alerts_after_persistence_and_dedups_epoch():
    sent = []
    async def notify(payload): sent.append(payload)
    store = FakeStore({"arb_min_fills": "100", "arb_min_notional_ex": "100"})
    scout, policy = FakeScout(), AlertPolicy()
    await run_arb_scan(store, scout, policy, notify)         # epoch 1000: hold (persistence)
    assert sent == []
    await run_arb_scan(store, scout, policy, notify)         # same epoch: skipped
    assert sent == []
    scout.epoch = 2000
    routes, dev, league = await run_arb_scan(store, scout, policy, notify)
    assert sent and "arb" in sent[0]                         # second epoch: alert
    assert league == "TestLeague" and routes


async def test_run_arb_scan_force_reports_without_alerting_or_mutating():
    sent = []
    async def notify(payload): sent.append(payload)
    store = FakeStore({"arb_min_fills": "100", "arb_min_notional_ex": "100"})
    scout, policy = FakeScout(), AlertPolicy()
    routes, dev, league = await run_arb_scan(store, scout, policy, notify, force=True)
    assert routes and sent == []                             # reports, never notifies
    await run_arb_scan(store, scout, policy, notify)         # policy state untouched:
    assert sent == []                                        # still 1st persistence epoch
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_arbitrage_job.py -v`
Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: Implement**

```python
# poe2bot/arbitrage/job.py
"""Scheduled premium scan: fetch snapshot -> engine -> policy -> alert embed."""
from __future__ import annotations
import logging
import discord
from .engine import EngineConfig, build_market, find_routes
from .policy import AlertPolicy

log = logging.getLogger("poe2bot.arbitrage")

DEFAULTS = {
    "arb_interval_min": 60,
    "arb_min_profit_pct": 25.0,
    "arb_min_fills": 1000,
    "arb_min_notional_ex": 1000.0,
    "arb_min_value_ex": 0.5,
}


async def load_engine_config(store) -> EngineConfig:
    async def _get(key, cast, default):
        raw = await store.get_setting(key)
        return cast(raw) if raw is not None else default
    return EngineConfig(
        min_profit_pct=await _get("arb_min_profit_pct", float, DEFAULTS["arb_min_profit_pct"]),
        min_fills=await _get("arb_min_fills", int, DEFAULTS["arb_min_fills"]),
        min_notional_ex=await _get("arb_min_notional_ex", float, DEFAULTS["arb_min_notional_ex"]),
        min_value_ex=await _get("arb_min_value_ex", float, DEFAULTS["arb_min_value_ex"]),
    )


def _fmt_fills(n: int) -> str:
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    return f"{n/1000:.1f}k" if n >= 1000 else str(n)


def to_arb_embed(routes, anchor_dev: float, league: str) -> discord.Embed:
    e = discord.Embed(title=f"💱 Exchange premiums — {league}")
    lines = []
    for r in routes[:5]:
        path = " → ".join([r.legs[0].frm] + [l.to for l in r.legs])
        lines.append(f"**{path}  {r.profit_pct:+.1f}%**")
        lines.append("  " + " · ".join(
            f"{l.frm}→{l.to} @{l.rate:.4g} ({_fmt_fills(l.fills)} fills)" for l in r.legs))
    e.description = "\n".join(lines) or "(no routes)"
    e.set_footer(text=(f"model noise this hour: ±{anchor_dev:.1f}% · estimates from last "
                       f"hour's executed rates — you must post & get filled; gold fee not included"))
    return e


class ArbScanError(Exception):
    """User-presentable scan failure (e.g. no league resolvable)."""


async def run_arb_scan(store, scout, policy: AlertPolicy, notify, *,
                       force: bool = False):
    """One scan. Scheduled runs (force=False) go through the damping policy and
    notify; /arb-now (force=True) reports the current gated routes without touching
    policy state or the alert channel. Returns (routes, anchor_dev_pct, league)."""
    league = await store.get_active_league() or await scout.get_current_league()
    if not league:
        raise ArbScanError("no league resolved — set one with /setleague")
    snap = await scout.get_exchange_snapshot(league)
    epoch = int(snap.get("Epoch", 0))
    # Same snapshot as last cycle -> nothing can change; skip BEFORE the ~2.6 MB
    # pairs fetch (spec: "skip the cycle entirely"). Policy re-checks as defense.
    if not force and epoch == policy.last_epoch:
        return [], 0.0, league
    pairs = await scout.get_exchange_pairs(league)
    cfg = await load_engine_config(store)
    routes, anchor_dev = find_routes(build_market(pairs), cfg)
    if force:
        return routes, anchor_dev, league
    to_alert = policy.update(epoch, routes)
    if to_alert:
        await notify({"arb": {"routes": to_alert, "anchor_dev": anchor_dev,
                              "league": league}})
    return to_alert, anchor_dev, league
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_arbitrage_job.py -v`
Expected: 5 PASS

- [ ] **Step 5: Commit**

```bash
git add poe2bot/arbitrage/job.py tests/test_arbitrage_job.py
git commit -m "feat: arb scan job and premium embed"
```

---

### Task 6: commands, notifier branch, scheduler wiring, README, smoke

**Files:**
- Modify: `poe2bot/bot.py` (validators + two commands; `build_bot` gains `arb_now=None, scheduler=None`)
- Modify: `poe2bot/main.py` (notifier `arb` branch; job registration `id="arb"`; wiring)
- Modify: `README.md` (one sentence)
- Test: `tests/test_bot_commands.py` (append validator tests); full suite

**Interfaces:**
- Consumes: everything above.
- Produces: `/arb-config`, `/arb-now` slash commands; `build_bot(..., arb_now=None, scheduler=None)`.

- [ ] **Step 1: Write the failing validator test**

```python
# append to tests/test_bot_commands.py
from poe2bot.bot import _ARB_RANGES, _valid_arb_value


def test_arb_ranges_validate():
    assert _valid_arb_value("interval_min", 60) and not _valid_arb_value("interval_min", 5)
    assert _valid_arb_value("min_profit_pct", 25) and not _valid_arb_value("min_profit_pct", 0.5)
    assert _valid_arb_value("min_fills", 1000) and not _valid_arb_value("min_fills", 5)
    assert _valid_arb_value("min_notional_ex", 0) and not _valid_arb_value("min_notional_ex", 2e6)
    assert _valid_arb_value("min_value_ex", 0.5) and not _valid_arb_value("min_value_ex", 2000)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_bot_commands.py -v -k arb`
Expected: FAIL — ImportError.

- [ ] **Step 3: Implement bot.py side**

Module level (near `_valid_min_chaos`):

```python
_ARB_RANGES = {
    "interval_min": (15, 360),
    "min_profit_pct": (1, 500),
    "min_fills": (10, 100000),
    "min_notional_ex": (0, 1_000_000),
    "min_value_ex": (0, 1000),
}


def _valid_arb_value(name: str, v: float) -> bool:
    lo, hi = _ARB_RANGES[name]
    return lo <= v <= hi
```

`build_bot` signature (currently `..., filter_client=None, scout_client=None`):

```python
def build_bot(store: Store, league_service: LeagueService, item_service: ItemService,
              settings, poll_now=None, filter_client=None, scout_client=None,
              arb_now=None, scheduler=None) -> commands.Bot:
```

Commands (next to the other handlers; imports: `from .arbitrage.job import ArbScanError, DEFAULTS as ARB_DEFAULTS, to_arb_embed`):

```python
    @bot.tree.command(name="arb-config",
                      description="Tune exchange-premium alerts (blank = leave unchanged)")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(interval_min="Scan interval, minutes (15–360)",
                           min_profit_pct="Min route profit % (1–500)",
                           min_fills="Min fills per leg (10–100000)",
                           min_notional_ex="Min per-leg traded value in exalted (0–1000000)",
                           min_value_ex="Min currency value in exalted (0–1000)")
    async def arb_config_cmd(interaction: discord.Interaction,
                             interval_min: int | None = None,
                             min_profit_pct: float | None = None,
                             min_fills: int | None = None,
                             min_notional_ex: float | None = None,
                             min_value_ex: float | None = None):
        provided = {k: v for k, v in {
            "interval_min": interval_min, "min_profit_pct": min_profit_pct,
            "min_fills": min_fills, "min_notional_ex": min_notional_ex,
            "min_value_ex": min_value_ex}.items() if v is not None}
        if not provided:
            current = {k: (await store.get_setting(f"arb_{k}")) or ARB_DEFAULTS[f"arb_{k}"]
                       for k in _ARB_RANGES}
            await interaction.response.send_message(
                "Current arb settings: " + ", ".join(f"{k}={v}" for k, v in current.items()),
                ephemeral=True)
            return
        bad = [k for k, v in provided.items() if not _valid_arb_value(k, v)]
        if bad:
            ranges = "; ".join(f"{k}: {_ARB_RANGES[k][0]}–{_ARB_RANGES[k][1]}" for k in bad)
            await interaction.response.send_message(f"⚠️ Out of range — {ranges}", ephemeral=True)
            return
        for k, v in provided.items():
            await store.set_setting(f"arb_{k}", str(v))
        if "interval_min" in provided and scheduler is not None:
            try:
                scheduler.reschedule_job("arb", trigger="interval",
                                         minutes=provided["interval_min"])
            except Exception as e:   # job not registered (e.g. --once) — settings still saved
                log.warning("arb reschedule failed: %s", e)
        await interaction.response.send_message(
            "✅ Updated: " + ", ".join(f"{k}={v}" for k, v in provided.items()), ephemeral=True)

    @bot.tree.command(name="arb-now",
                      description="Scan the currency exchange for premium routes right now")
    async def arb_now_cmd(interaction: discord.Interaction):
        if arb_now is None:
            await interaction.response.send_message(
                "⚠️ Arb scanning isn't wired in this process.", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            routes, anchor_dev, league = await arb_now()
        except ArbScanError as e:
            await interaction.followup.send(f"⚠️ {e}")
            return
        except Exception as e:
            log.warning("/arb-now failed: %s", e)
            await interaction.followup.send("⚠️ Scan errored — check the logs.")
            return
        if not routes:
            await interaction.followup.send(
                f"No routes above thresholds right now (model noise ±{anchor_dev:.1f}%).")
            return
        await interaction.followup.send(embed=to_arb_embed(routes, anchor_dev, league))
```

- [ ] **Step 4: Wire main.py**

Imports: `from .arbitrage.job import DEFAULTS as ARB_DEFAULTS, run_arb_scan, to_arb_embed` and `from .arbitrage.policy import AlertPolicy`.

In `build_notifier`'s `notify`, add a branch BEFORE the legacy fallback (after the `overflow` elif):

```python
        elif isinstance(payload, dict) and "arb" in payload:
            a = payload["arb"]
            await channel.send(embed=to_arb_embed(a["routes"], a["anchor_dev"], a["league"]))
```

In `amain` (after `run_poll` definition):

```python
    arb_policy = AlertPolicy()

    async def run_arb(force: bool = False):
        return await run_arb_scan(store, client, arb_policy, notify, force=force)

    arb_failures = 0

    async def arb_job():
        nonlocal arb_failures
        try:
            await run_arb()
            arb_failures = 0
        except Exception as e:
            arb_failures += 1
            log.warning("arb scan failed (%d consecutive): %s", arb_failures, e)
            if arb_failures % 3 == 0:   # health channel at every 3rd consecutive failure
                await notify({"health": f"arb scan failing ({arb_failures} consecutive): {e}"})
```

(`log = logging.getLogger(...)` — main.py has no module logger; add `log = logging.getLogger("poe2bot.main")` at module level if absent.)

`build_bot` call gains `arb_now=lambda: run_arb(force=True), scheduler=scheduler` — NOTE: `scheduler` is created AFTER `build_bot` today. Reorder: create `scheduler = AsyncIOScheduler()` BEFORE `build_bot`, keep `add_job` calls where they are. Then register the job with its persisted interval:

```python
    arb_interval = int(await store.get_setting("arb_interval_min")
                       or ARB_DEFAULTS["arb_interval_min"])
    scheduler.add_job(arb_job, "interval", minutes=arb_interval, id="arb")
```

README (Run section, after the filter-command sentence): `/arb-now` and `/arb-config` scan the in-game currency exchange for cross-pair premium routes (estimates from executed rates, not guaranteed fills) and alert on a schedule.

- [ ] **Step 5: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all PASS (build_bot changes are keyword-with-default; scheduler reorder is behavior-neutral).

- [ ] **Step 6: Manual live smoke**

```bash
.venv/bin/python - <<'EOF'
import asyncio, aiohttp
from poe2bot.sources.poe2scout import Poe2ScoutClient
from poe2bot.arbitrage.engine import build_market, find_routes, EngineConfig

async def main():
    async with aiohttp.ClientSession() as s:
        c = Poe2ScoutClient(s, "poe2bot/0.1 (smoke)", req_delay_s=0)
        league = await c.get_current_league()
        snap = await c.get_exchange_snapshot(league)
        pairs = await c.get_exchange_pairs(league)
    routes, dev = find_routes(build_market(pairs), EngineConfig())
    print(f"{league} epoch {snap['Epoch']} | noise ±{dev:.1f}% | {len(routes)} routes ≥ gate")
    for r in routes[:5]:
        path = " → ".join([r.legs[0].frm] + [l.to for l in r.legs])
        print(f"  {r.profit_pct:+7.1f}%  {path}  (min fills {min(l.fills for l in r.legs)})")
asyncio.run(main())
EOF
```

Expected: single-digit-to-low-tens route count at default gates (reviewer measured 9 at 25%/1000 fills), plausible omen/currency cross-pair routes in the top 5, noise baseline printed. If TLS fails: `export SSL_CERT_FILE="$(.venv/bin/python -m certifi)"`.

- [ ] **Step 7: Commit**

```bash
git add poe2bot/bot.py poe2bot/main.py README.md tests/test_bot_commands.py
git commit -m "feat: /arb-config and /arb-now with scheduled premium alerts"
```
