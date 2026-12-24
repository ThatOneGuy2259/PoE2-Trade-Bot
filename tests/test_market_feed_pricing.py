import pytest
from poe2bot.market.feed import parse_digest
from poe2bot.market.pricing import CHAOS, DIV, EX, build_bars, core_rates
from tests.market_helpers import ITEM, LEAGUE, core_markets, mk, raw_market


def test_parse_digest_groups_by_league_and_skips_malformed_rows():
    payload = {"next_change_id": 1, "markets": [
        raw_market("A", DIV, EX, 2, 600), raw_market("B", DIV, EX, 1, 300),
        {"league": "A", "market_pair": [DIV]},            # malformed: dropped
    ]}
    out = parse_digest(payload)
    assert set(out) == {"A", "B"} and len(out["A"]) == 1
    assert out["A"][0].rate(DIV) == 300


def test_market_rate_is_units_received_per_unit_given():
    m = mk(ITEM, EX, 10, 120)
    assert m.rate(ITEM) == 12 and m.rate(EX) == pytest.approx(1 / 12)
    assert not mk(ITEM, EX, 0, 0).traded


def test_core_rates_bridge_a_missing_leg_then_fall_back_to_previous():
    full = core_rates(core_markets(300, 25))
    assert (full.ex_per_div, full.chaos_per_div) == (300, 25)
    no_div_chaos = [m for m in core_markets(300, 25) if {m.a, m.b} != {DIV, CHAOS}]
    assert core_rates(no_div_chaos).chaos_per_div == pytest.approx(25)
    assert core_rates([], prev=full) == full
    assert core_rates([]) is None


def test_bar_prices_each_quote_market_separately_in_divine():
    markets = core_markets(300, 25) + [
        mk(ITEM, EX, 10, 600, sa=40),         # 60 ex each  -> 0.2 div
        mk(ITEM, CHAOS, 4, 30, sa=10),        # 7.5 c each  -> 0.3 div
    ]
    rates, bars = build_bars(markets, hour=3600)
    b = bars[ITEM]
    assert b.px == pytest.approx((0.0, 0.2, 0.3))
    assert b.pv == pytest.approx((0.0, 2.0, 1.2))     # divine value traded per market
    assert b.units == 14 and b.ask == 50
    assert DIV not in bars                             # divine is the unit
    assert bars[EX].px[0] == pytest.approx(1 / 300)
    assert bars[CHAOS].px[0] == pytest.approx(1 / 25)


def test_untraded_market_contributes_depth_but_no_price():
    markets = core_markets() + [mk(ITEM, EX, 0, 0, sa=77)]
    _, bars = build_bars(markets, hour=0)
    assert ITEM not in bars                            # no trades anywhere: no bar
