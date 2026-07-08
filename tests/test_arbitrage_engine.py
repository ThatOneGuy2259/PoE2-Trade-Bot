import pytest
from poe2bot.arbitrage.engine import build_market, ANCHORS, EngineConfig, anchor_deviation_pct, find_routes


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
