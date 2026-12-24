from poe2bot.market.feed import HOUR
from poe2bot.market.signals import (SignalConfig, analyze, detect, market_activity,
                                    primary_quote, rank_liquidity)
from tests.market_helpers import ITEM, T0, bar

CFG = SignalConfig()


def flat(n=120, price=1.0, **kw):
    # a tiny deterministic wobble so the series is realistic, not perfectly constant
    return [bar(i, price * (1 + 0.01 * ((i % 3) - 1)), **kw) for i in range(n)]


def view(bars, liq="high"):
    v = analyze(bars, bars[-1].hour, CFG)
    v.liq = liq
    return v


def test_flat_series_raises_nothing():
    v = view(flat())
    assert abs(v.chg_2h) < 0.03 and detect(v, {}, CFG) == []


def test_sustained_jump_fires_a_rise_with_the_move_size():
    bars = flat() + [bar(120, 1.5), bar(121, 1.5)]
    sigs = detect(view(bars), {}, CFG)
    assert [s["kind"] for s in sigs] == ["rise"]
    s = sigs[0]
    assert s["sev"] == 3 and 0.4 < s["pct"] < 0.55 and s["dir"] == "up"


def test_first_hour_of_a_jump_fires_only_on_liquid_markets():
    bars = flat() + [bar(120, 1.6)]
    assert [s["window"] for s in detect(view(bars, "high"), {}, CFG)] == ["1h"]
    low = detect(view(bars, "low"), {}, CFG)
    assert all(s["window"] == "2h" and s["sev"] == 1 for s in low)


def test_repeat_needs_the_price_to_travel_further_the_same_way():
    bars = flat() + [bar(120, 1.5), bar(121, 1.5)]
    first = detect(view(bars), {}, CFG)[0]
    last = {"price": first}
    assert detect(view(bars + [bar(122, 1.52)]), last, CFG) == []      # still up, not further
    assert detect(view(bars + [bar(122, 1.40)]), last, CFG) == []      # drifting back
    again = detect(view(bars + [bar(122, 2.2)]), last, CFG)
    assert again and again[0]["again"] is True


def test_series_stays_on_one_quote_when_the_busiest_market_flips():
    # Trades mostly vs divine at 1.0; one hour the chaos market (priced 30% higher) is busier.
    bars = flat()
    odd = bar(120, 1.0, vol=50.0)
    odd = type(odd)(item=ITEM, hour=odd.hour, px=(1.0, 0.0, 1.3), pv=(50.0, 0.0, 900.0),
                    units=odd.units, ask=odd.ask, bid=odd.bid)
    v = view(bars + [odd])
    assert primary_quote(bars + [odd], odd.hour) == 0
    assert abs(v.chg_2h) < 0.03 and detect(v, {}, CFG) == []


def test_stale_item_reports_age_and_never_alerts():
    bars = flat()
    v = analyze(bars, bars[-1].hour + 3 * HOUR, CFG)
    assert v.age_h == 3 and detect(v, {}, CFG) == []
    assert analyze(bars, bars[-1].hour + 30 * HOUR, CFG) is None


def test_supply_squeeze_when_offered_units_collapse_without_a_price_move():
    bars = flat(ask=100.0) + [bar(120, 1.0, ask=20.0)]
    sigs = detect(view(bars, "med"), {}, CFG)
    assert [(s["family"], s["kind"], s["sev"]) for s in sigs] == [("supply", "squeeze", 1)]
    assert detect(view(bars, "low"), {}, CFG) == []                     # thin: no supply calls


def test_rank_liquidity_is_relative_with_an_absolute_floor_for_high():
    views = []
    for i, vol in enumerate([5000, 800, 60, 30, 10, 5, 3, 1, 0.5, 0.2]):
        v = analyze(flat(vol=vol, item=f"item{i}"), T0 + 119 * HOUR, CFG)
        views.append(v)
    rank_liquidity(views, CFG)
    liq = [v.liq for v in views]
    assert liq[0] == "high" and liq[1] == "high"       # top 15% of 10 -> ranks 0 and 1
    assert liq[2] == "med" and liq[-1] == "low"        # below liq_min_vol is always low
    small = [analyze(flat(vol=40, item="only"), T0 + 119 * HOUR, CFG)]
    rank_liquidity(small, CFG)
    assert small[0].liq == "med"                       # best market of a tiny league != deep


def test_market_activity_flags_a_quiet_hour():
    bars = {"a": flat(vol=100.0) + [bar(120, 1.0, vol=10.0)]}
    assert market_activity(bars, T0 + 120 * HOUR) < 0.2
    assert 0.9 < market_activity(bars, T0 + 119 * HOUR) < 1.1
