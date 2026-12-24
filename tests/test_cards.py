from poe2bot.cards import (ARB_STEADY_H, DISCLAIMER, LINES, about_embed, arb_embed, hourly_post,
                           money, movers_embed, num, pct, portal_link, price_embed,
                           summary_embed)
from poe2bot.market.feed import HOUR
from tests.market_helpers import T0, FakeService, item_row, make_snapshot, route, signal

RATES = {"ex_per_div": 300.0, "chaos_per_div": 25.0}


def test_number_and_percent_formatting():
    assert num(3.1234) == "3.12" and num(191.4) == "191" and num(20500) == "20.5k"
    assert num(0.004567) == "0.00457" and num(None) == "–"
    assert pct(0.431) == "+43%" and pct(-0.042) == "−4.2%" and pct(0) == "0.0%"
    assert money(3.12, RATES) == "3.12 div"
    assert money(0.5, RATES) == "12.5 chaos"                 # under a divine: chaos
    assert money(0.01, RATES) == "3 ex"                      # under a chaos: exalted
    assert money(0.04, RATES, "Metadata/Items/Currency/CurrencyRerollRare") == "0.04 div"


def test_portal_link_encodes_league_and_item():
    assert portal_link(None, "A B") is None
    assert portal_link("https://m.example", "A B") == "https://m.example/?league=A%20B"
    assert portal_link("https://m.example", "L", "Metadata/Items/X").endswith(
        "#item=Metadata%2FItems%2FX")


def test_hourly_post_is_none_when_nothing_deep_moved():
    quiet = make_snapshot(signals=[signal("Thin Thing", 0.9, sev=1),
                                   signal("Medium Thing", 0.5, sev=2),
                                   signal("Old Move", 0.5, hour=T0 - HOUR),
                                   signal("Supply", 0.5, family="supply")])
    assert hourly_post(quiet, T0) is None


def test_hourly_post_lines_show_direction_size_and_reference():
    snap = make_snapshot(signals=[
        signal("Ezomyte Key", 0.43, price=3.12, vol_x=3.2, icon="https://web.poecdn.com/i.png"),
        signal("Seraph's Heart", -0.42, price=27.8, again=True),
        signal("Small Rise", 0.15)])
    post = hourly_post(snap, T0, portal_url="https://m.example")
    e = post.embed
    assert e.title == "▲ 2 rising · ▼ 1 falling"
    d = e.description
    assert f"<t:{T0}:t> – <t:{T0 + HOUR}:t>" in d and "24h average" in d
    assert "▲ **+43%** Ezomyte Key · 3.12 div (was 2.18) · volume 3.2× normal" in d
    assert "▼ **−42%** Seraph's Heart · 27.8 div (was 47.9) · still moving" in d
    assert d.index("Ezomyte Key") < d.index("Small Rise") < d.index("Seraph's Heart")
    assert e.thumbnail.url == "https://web.poecdn.com/i.png"
    assert "Big League" in e.footer.text
    assert [s["name"] for s in post.big] == ["Ezomyte Key", "Seraph's Heart"]   # >= 25%
    assert post.headline() == "▲ Ezomyte Key +43% · ▼ Seraph's Heart −42%"


def test_hourly_post_caps_each_list_and_counts_the_rest():
    snap = make_snapshot(signals=[signal(f"Riser {i}", 0.2 + i / 100) for i in range(8)])
    post = hourly_post(snap, T0, portal_url="https://m.example", ping_pct=26)
    lines = [ln for ln in post.embed.description.splitlines() if ln.startswith("▲")]
    assert len(lines) == LINES
    assert "+3 more rising on the portal" in post.embed.description
    assert "on the portal" not in hourly_post(snap, T0).embed.description   # no portal: no promise
    assert len(post.big) == 2 and len(post.embed.description) <= 4096


def test_hourly_post_escapes_names_from_the_feed():
    snap = make_snapshot(signals=[signal("**@everyone** _x_", 0.5)])
    d = hourly_post(snap, T0).embed.description
    assert "\\*\\*@everyone\\*\\*" in d and "\\_x\\_" in d


def test_arbitrage_is_mentioned_once_when_a_route_reaches_three_hours():
    assert ARB_STEADY_H == 3
    fresh = make_snapshot(routes=[route(streak=2)])
    assert hourly_post(fresh, T0) is None
    steady = make_snapshot(routes=[route(streak=3), route("Old Route", streak=9)])
    post = hourly_post(steady, T0)
    d = post.embed.description
    assert post.embed.title == "Arbitrage holding steady" and not post.big
    assert "held for 3 hours now" in d
    assert "**+16%** 1 Divine Orb → 300 Exalted Orb → 2.7 Orb of Annulment → 1.16 Divine Orb" in d
    assert "Old Route" not in d


def test_summary_shows_rates_movers_routes_and_next_update():
    snap = make_snapshot(
        items=[item_row("i/up", "Gainer", cday=0.5, price=3.0),
               item_row("i/down", "Loser", cday=-0.3, price=0.5),
               item_row("i/thin", "Thin Rocket", cday=9.0, liq="low"),
               item_row("i/stale", "Stale Rocket", cday=9.0, age=30),
               item_row("i/flat", "Flat", cday=0.0)],
        routes=[route(streak=5), route("New Route", streak=1)])
    svc = FakeService(snap)
    e = summary_embed(snap, svc.status, portal_url="https://m.example")
    assert e.title == "PoE2 market · Big League" and e.url.startswith("https://m.example/")
    assert "**300** Exalted (▲ +3.4% 24h)" in e.description
    assert "**25** Chaos (▼ −3.8% 24h)" in e.description
    assert f"next update <t:{svc.status['next_at']}:R>" in e.description
    gain, lose, arb = e.fields
    assert gain.value == "▲ **+50%** Gainer · 3 div"
    assert lose.value == "▼ **−30%** Loser · 12.5 chaos"
    assert "Thin Rocket" not in gain.value and "Stale Rocket" not in gain.value
    assert "for 5h" in arb.value and "New Route" not in arb.value
    stale = summary_embed(snap, svc.status, stale=True)
    assert "feed is late" in stale.description and "next update" not in stale.description


def test_summary_survives_an_empty_market():
    snap = make_snapshot()
    snap["rates"]["ex_per_div_day_ago"] = None
    e = summary_embed(snap, {"next_at": 0})
    assert [f.value for f in e.fields] == ["–", "–"] and "24h)" not in e.description.split("·")[0]


def test_price_embed():
    row = item_row("Metadata/Items/Currency/EzomyteKey", "Ezomyte Key", price=3.12, c2h=0.43,
                   cday=0.5, cweek=-0.1, icon="https://web.poecdn.com/i.png")
    snap = make_snapshot(items=[row])
    e = price_embed(snap, row, [signal("Ezomyte Key", 0.43)], portal_url="https://m.example")
    assert e.title == "Ezomyte Key" and "#item=" in e.url
    assert "**3.12 div**" in e.description and "Deep market" in e.description
    change, market, recent = e.fields
    assert "▲ +43% last 2h vs 24h average" in change.value
    assert "▼ −10% vs 7 days ago" in change.value
    assert "500 div traded per hour" in market.value
    assert f"<t:{T0 + HOUR}:R>" in recent.value


def test_divine_embed_shows_both_rates():
    from poe2bot.cards import divine_embed
    e = divine_embed(make_snapshot())
    assert "**300** Exalted (▲ +3.4% 24h)" in e.fields[0].value
    assert "**25** Chaos (▼ −3.8% 24h)" in e.fields[0].value


def test_movers_embed_respects_window_and_depth():
    snap = make_snapshot(items=[item_row("a", "Deep Up", c2h=0.2, liq="high"),
                                item_row("b", "Thin Up", c2h=0.9, liq="low"),
                                item_row("c", "Deep Down", c2h=-0.2, liq="high")])
    e = movers_embed(snap, "2h", "deep")
    assert "Deep Up" in e.fields[0].value and "Thin Up" not in e.fields[0].value
    assert "Deep Down" in e.fields[1].value
    assert movers_embed(snap, "2h", "all").fields[0].value.startswith("▲ **+90%** Thin Up")


def test_arb_embed_lists_routes_or_says_there_are_none():
    assert "No three-trade loop" in arb_embed(make_snapshot()).description
    snap = make_snapshot(routes=[route(streak=4)] + [route(f"R{i}", streak=1) for i in range(6)])
    d = arb_embed(snap).description
    assert "**1. +16%** · held 4h · thinnest leg 900 div/h" in d and "new this hour" in d
    assert "+2 more on the portal" in d and "not live offers" in arb_embed(snap).footer.text


def test_about_carries_the_ggg_notice():
    e = about_embed("https://m.example")
    assert e.footer.text == DISCLAIMER and "https://m.example" in e.fields[-1].value
