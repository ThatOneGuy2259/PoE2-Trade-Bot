import pytest
from poe2bot.market.arb import ArbConfig, find_routes, with_streaks
from poe2bot.market.pricing import CHAOS, DIV, EX, Rates
from tests.market_helpers import ITEM, core_markets, mk

RATES = Rates(ex_per_div=300, chaos_per_div=25)
CFG = ArbConfig(min_profit_pct=10, min_leg_div=5, min_leg_units=10)


def test_finds_the_profitable_direction_of_a_triangle():
    # Item costs 60 ex (0.2 div) on the ex market but sells for 0.26 div on the div market.
    markets = core_markets() + [mk(ITEM, EX, 500, 30000), mk(ITEM, DIV, 500, 130)]
    routes, noise = find_routes(markets, RATES, {ITEM: 0.2}, CFG)
    assert noise == pytest.approx(0, abs=1e-9)
    assert len(routes) == 1
    r = routes[0]
    assert r["path"] == [DIV, EX, ITEM, DIV] and r["key"] == ITEM
    assert r["profit_pct"] == pytest.approx(30.0)
    assert r["cap_div"] == pytest.approx(100.0)        # thinnest leg: 30000 ex = 100 div
    assert r["pool_div"] == pytest.approx(100 * 30 / 130)


def test_thin_leg_is_gated_out():
    markets = core_markets() + [mk(ITEM, EX, 500, 30000), mk(ITEM, DIV, 12, 4)]
    assert find_routes(markets, RATES, {ITEM: 0.2}, CFG)[0] == []


def test_noise_from_the_core_loop_raises_the_bar():
    skewed = [mk(DIV, EX, 1000, 300000), mk(DIV, CHAOS, 1000, 25000),
              mk(EX, CHAOS, 300000, 30000)]             # core loop is 20% off
    markets = skewed + [mk(ITEM, EX, 500, 30000), mk(ITEM, DIV, 500, 130)]
    routes, noise = find_routes(markets, RATES, {ITEM: 0.2}, CFG)
    assert noise == pytest.approx(20.0, abs=0.5)
    assert all(r["profit_pct"] >= 2 * noise for r in routes)


def test_streak_counts_consecutive_hours():
    r = [{"key": "x", "profit_pct": 20.0}]
    first = with_streaks(r, [])
    assert first[0]["streak"] == 1
    assert with_streaks(r, first)[0]["streak"] == 2
