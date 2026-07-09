import pytest
from poe2bot.arbitrage.engine import EngineConfig, Leg, Route
from poe2bot.arbitrage.job import DEFAULTS, ArbScanError, load_engine_config, run_arb_scan, to_arb_embed
from poe2bot.arbitrage.policy import AlertPolicy


class FakeStore:
    def __init__(self, settings=None, league=None):
        self._s = settings or {}
        self._l = league
        self.item_names_calls = 0
    async def get_setting(self, key): return self._s.get(key)
    async def get_active_league(self): return self._l
    async def item_names(self, league):
        self.item_names_calls += 1
        return getattr(self, "names", {})


class FakeStoreRaisingNames(FakeStore):
    """FakeStore variant where item_names raises RuntimeError."""
    async def item_names(self, league):
        self.item_names_calls += 1
        raise RuntimeError("item_names failed: mock store error")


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


async def test_run_arb_scan_reports_every_completed_scan_with_new_keys():
    sent = []
    async def notify(payload): sent.append(payload)
    store = FakeStore({"arb_min_fills": "100", "arb_min_notional_ex": "100"})
    scout, policy = FakeScout(), AlertPolicy()
    routes, dev, league = await run_arb_scan(store, scout, policy, notify)
    assert routes and sent, "completed scan always reports"       # epoch 1000, no NEW yet
    assert sent[0]["arb"]["new_keys"] == set()                    # persistence holds
    sent.clear()
    await run_arb_scan(store, scout, policy, notify)              # same epoch: skipped
    assert sent == []
    scout.epoch = 2000
    await run_arb_scan(store, scout, policy, notify)
    assert sent and sent[0]["arb"]["new_keys"]                    # 2nd epoch: marked new
    assert sent[0]["arb"]["routes"]                               # full gated list


async def test_run_arb_scan_force_reports_without_alerting_or_mutating():
    sent = []
    async def notify(payload): sent.append(payload)
    store = FakeStore({"arb_min_fills": "100", "arb_min_notional_ex": "100"})
    scout, policy = FakeScout(), AlertPolicy()
    routes, dev, league = await run_arb_scan(store, scout, policy, notify, force=True)
    assert routes and sent == []                    # forced: reports, never notifies
    await run_arb_scan(store, scout, policy, notify)
    assert sent and sent[0]["arb"]["new_keys"] == set()   # policy saw epoch 1000 as ITS first


async def test_missing_epoch_raises_arb_scan_error():
    class NoEpochScout(FakeScout):
        async def get_exchange_snapshot(self, league): return {}

    async def _no_notify(p): pass

    with pytest.raises(ArbScanError, match="Epoch"):
        await run_arb_scan(FakeStore({"arb_min_fills": "100",
                                      "arb_min_notional_ex": "100"}),
                           NoEpochScout(), AlertPolicy(), _no_notify)


async def test_payload_carries_names_and_embed_uses_them():
    sent = []
    async def notify(p): sent.append(p)

    async def _no_notify(p): pass

    store = FakeStore({"arb_min_fills": "100", "arb_min_notional_ex": "100"})
    store.names = {"omen": "Omen of Testing"}          # FakeStore gains item_names
    await run_arb_scan(store, FakeScout(), AlertPolicy(), notify)
    names = sent[0]["arb"]["names"]
    assert names["omen"] == "Omen of Testing"
    e = to_arb_embed(sent[0]["arb"]["routes"], 1.0, "L", names=names)
    assert "Omen of Testing" in e.description and "omen →" not in e.description


async def test_forced_run_does_not_call_item_names():
    """Forced /arb-now runs should not fetch item_names (wasteful duplicate)."""
    store = FakeStore({"arb_min_fills": "100", "arb_min_notional_ex": "100"})
    scout, policy = FakeScout(), AlertPolicy()
    routes, dev, league = await run_arb_scan(store, scout, policy, lambda p: None, force=True)
    assert routes, "forced run returns routes"
    assert store.item_names_calls == 0, "forced run must not call item_names"


async def test_non_forced_run_resilient_to_item_names_failure():
    """Non-forced runs should survive item_names failure, using empty names dict."""
    sent = []
    async def notify(p): sent.append(p)

    store = FakeStoreRaisingNames({"arb_min_fills": "100", "arb_min_notional_ex": "100"})
    scout, policy = FakeScout(), AlertPolicy()
    routes, dev, league = await run_arb_scan(store, scout, policy, notify)
    assert routes, "non-forced run returns routes despite names failure"
    assert sent, "non-forced run notifies despite names failure"
    assert sent[0]["arb"]["names"] == {}, "payload has empty names dict on failure"
