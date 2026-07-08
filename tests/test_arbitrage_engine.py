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
