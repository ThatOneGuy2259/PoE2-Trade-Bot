from poe2bot.arbitrage.engine import Leg, Route
from poe2bot.dashboard import render_arb_section, render_price_section, render_status


def _row(name, pct, ts, cls="CRASH"):
    return {"item_id": name.lower(), "name": name, "cls": cls, "direction": "down",
            "pct_move": pct, "price_chaos": 41.2, "price_exalt": 340.0,
            "liq_tier": 2, "src_ts": ts, "wfs": None}


def test_price_section_rows_order_age_and_title():
    e = render_price_section([_row("Divine Orb", -0.082, 5000), _row("Chaos Orb", -0.031, 4000)],
                             "drops", now_ts=6000, window_h=6)
    assert e.title == "📉 Drops"
    body = e.description
    assert body.index("Divine Orb") < body.index("Chaos Orb")     # newest first
    assert "-8.2%" in body and "41.2c" in body and "<t:5000:R>" in body
    ex = render_price_section([_row("Divine Orb", -0.082, 5000)], "drops",
                              now_ts=6000, window_h=6, mode="exalt")
    assert "340ex" in ex.description                              # display-mode aware


def test_price_section_caps_at_20_with_more_line_and_overflow_footer():
    rows = [_row(f"Item{i:02d}", -(1.0 + i) / 100, 9000 - i) for i in range(25)]
    e = render_price_section(rows, "drops", now_ts=9000, window_h=6, overflow=7)
    assert e.description.count("\n") <= 21
    assert "+5 more in window" in e.description
    assert "7 suppressed by top-K cap <t:9000:R>" in (e.footer.text or "")
    assert len(e.description) <= 4096                             # discord desc cap


def test_price_section_empty_state():
    e = render_price_section([], "increases", now_ts=1, window_h=6)
    assert e.title == "📈 Increases"
    assert "nothing in the last 6h" in e.description


def test_price_section_null_row_from_pre_dashboard_schema_renders_without_raising():
    row = {"item_id": "some-item-id", "name": None, "cls": "CRASH", "direction": None,
           "pct_move": None, "price_chaos": None, "price_exalt": None,
           "liq_tier": None, "src_ts": 1234}
    e = render_price_section([row], "drops", now_ts=2000, window_h=6)
    assert "some-item-id" in e.description
    assert "?%" in e.description
    assert "?" in e.description


def test_price_section_demand_collapse_marks_vol_crash_does_not():
    vol_row = _row("Divine Orb", -0.60, 5000, cls="DEMAND_COLLAPSE")
    crash_row = _row("Chaos Orb", -0.60, 4000, cls="CRASH")
    e = render_price_section([vol_row, crash_row], "drops", now_ts=6000, window_h=6)
    assert "-60.0% vol" in e.description
    lines = e.description.split("\n")
    crash_line = next(l for l in lines if "Chaos Orb" in l)
    assert "vol" not in crash_line


def _route(name, pct):
    return Route(legs=(Leg("divine", name, 0.03, 2000), Leg(name, "chaos", 250.0, 1500),
                       Leg("chaos", "divine", 0.00013, 90000)), profit_pct=pct)


def test_arb_section_routes_new_marker_and_scanned():
    r1, r2 = _route("omen-a", 40.0), _route("omen-b", 30.0)
    e = render_arb_section([r1, r2], anchor_dev=7.7, league="L", scanned_ts=777,
                           new_keys={r1.key})
    assert e.title == "💱 Arbitrage"
    assert e.description.index("omen-a") < e.description.index("omen-b")
    assert e.description.count("🆕") == 1
    assert "<t:777:R>" in e.description
    assert "±7.7%" in (e.footer.text or "")


def test_arb_section_empty_state():
    e = render_arb_section([], anchor_dev=12.3, league="L", scanned_ts=42, new_keys=set())
    assert "no routes ≥ gate" in e.description
    assert "±12.3%" in e.description and "<t:42:R>" in e.description


def test_status_section_fields():
    e = render_status({"last_poll_ts": 100, "fired": 3, "league": "L", "breaker": "closed",
                       "arb_failures": 0, "last_health": (90, "source_down"),
                       "window_h": 6, "pin_warning": True})
    body = e.description
    assert e.title == "🩺 Status"
    assert "<t:100:R>" in body and "L" in body and "source_down" in body
    assert "pin" in body.lower()                                   # missing-perms note


def test_price_row_low_liq_marker_and_wfs():
    row = dict(_row("Divine Orb", -0.082, 5000), liq_tier=0, wfs=2.3)
    e = render_price_section([row], "drops", now_ts=6000, window_h=6)
    assert "⚠" in e.description and "wfs 2.3" in e.description
    row2 = dict(_row("Divine Orb", -0.082, 5000), liq_tier=2, wfs=None)
    e2 = render_price_section([row2], "drops", now_ts=6000, window_h=6)
    assert "⚠" not in e2.description and "wfs" not in e2.description


def test_price_section_pct_move_is_fraction_not_prescaled():
    # regression: pct_move is stored as a fraction (see signals.pct_from_log /
    # alerts.py's :+.0% convention) — a -0.40 crash must render "-40.0%", not "-0.4%".
    e = render_price_section([_row("Divine Orb", -0.40, 5000)], "drops",
                             now_ts=6000, window_h=6)
    assert "-40.0%" in e.description


def test_arb_section_pretty_names():
    r = _route("omen-a", 40.0)
    e = render_arb_section([r], 7.7, "L", 777, set(),
                           names={"omen-a": "Omen of Alpha", "divine": "Divine Orb"})
    assert "Omen of Alpha" in e.description and "Divine Orb" in e.description


from poe2bot.dashboard import _age, _ansi, _fit


def test_ansi_wraps_with_escape_and_reset():
    assert _ansi("31", "-38.2%") == "\x1b[31m-38.2%\x1b[0m"


def test_age_buckets():
    assert _age(1000, 990) == "now"          # < 60s
    assert _age(1000, 1100) == "now"         # clock skew clamps to 0
    assert _age(4000, 1000) == "50m"
    assert _age(10000, 1000) == "2h"
    assert _age(200_000, 1000) == "2d"


def test_fit_pads_and_truncates():
    assert _fit("Divine Orb", 12) == "Divine Orb  "
    assert _fit("Greater Essence of the Infinite", 12) == "Greater Ess…"
    assert len(_fit("Greater Essence of the Infinite", 12)) == 12
    assert _fit(None, 4) == "    "
