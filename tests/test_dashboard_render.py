from poe2bot.arbitrage.engine import Leg, Route
from poe2bot.dashboard import render_arb_section, render_price_section, render_status, _ansi, _age, _fit


def _row(name, pct, ts, cls="CRASH"):
    return {"item_id": name.lower(), "name": name, "cls": cls, "direction": "down",
            "pct_move": pct, "price_chaos": 41.2, "price_exalt": 340.0,
            "liq_tier": 2, "src_ts": ts, "wfs": None}


def test_price_section_is_content_with_header_table_and_live_footer():
    t = render_price_section([_row("Divine Orb", -0.082, 5000), _row("Chaos Orb", -0.031, 4000)],
                             "drops", now_ts=6000, window_h=6)
    assert isinstance(t, str) and t.startswith("## 📉 Drops\n```ansi\n")
    assert t.index("Divine Orb") < t.index("Chaos Orb")            # newest first
    assert _ansi("31", "   -8.2%") in t                            # red move, right-aligned to 8
    assert "41.2c" in t
    assert "<t:5000:R>" not in t                                   # no timestamps inside block
    assert "-# " in t and "updated <t:6000:R>" in t                # live footer outside block
    assert t.count("```") == 2
    ex = render_price_section([_row("Divine Orb", -0.082, 5000)], "drops",
                              now_ts=6000, window_h=6, mode="exalt")
    assert "340ex" in ex                                           # display-mode aware


def test_price_section_increases_are_green():
    t = render_price_section([_row("Divine Orb", 0.09, 5000, cls="JUMP")],
                             "increases", now_ts=6000, window_h=6)
    assert t.startswith("## 📈 Increases")
    assert _ansi("32", "   +9.0%") in t


def test_price_section_age_column_is_static():
    t = render_price_section([_row("Divine Orb", -0.082, 5000)], "drops",
                             now_ts=6000 + 7200, window_h=6)
    assert "2h" in t


def test_price_section_caps_at_20_with_more_line_and_overflow_footer():
    rows = [_row(f"Item{i:02d}", -(1.0 + i) / 100, 9000 - i) for i in range(25)]
    t = render_price_section(rows, "drops", now_ts=9000, window_h=6, overflow=7)
    assert "+5 more in window" in t
    assert "7 suppressed by top-K cap" in t.split("-# ")[1]        # footer, outside block
    assert len(t) <= 1900


def test_price_section_row_budget_drops_rows_under_char_cap(monkeypatch):
    import poe2bot.dashboard as dash
    monkeypatch.setattr(dash, "_MAX_ROWS", 60)
    rows = [_row(f"Very Long Item Name {i:02d}", -0.10 - i / 1000, 9000 - i)
            for i in range(60)]
    t = dash.render_price_section(rows, "drops", now_ts=9000, window_h=6)
    assert len(t) <= 1900
    assert "more in window" in t                                   # dropped rows accounted for


def test_price_section_empty_state():
    t = render_price_section([], "increases", now_ts=1, window_h=6)
    assert t.startswith("## 📈 Increases")
    assert "nothing in the last 6h" in t


def test_price_section_null_row_from_pre_dashboard_schema_renders_without_raising():
    row = {"item_id": "some-item-id", "name": None, "cls": "CRASH", "direction": None,
           "pct_move": None, "price_chaos": None, "price_exalt": None,
           "liq_tier": None, "src_ts": 1234}
    t = render_price_section([row], "drops", now_ts=2000, window_h=6)
    assert "some-item-id" in t and "?%" in t


def test_price_section_demand_collapse_marks_v_with_legend_crash_does_not():
    vol_row = _row("Divine Orb", -0.60, 5000, cls="DEMAND_COLLAPSE")
    crash_row = _row("Chaos Orb", -0.60, 4000, cls="CRASH")
    t = render_price_section([vol_row, crash_row], "drops", now_ts=6000, window_h=6)
    assert "-60.0%v" in t and "v volume dry-up" in t.split("-# ")[1]
    crash_line = next(l for l in t.split("\n") if "Chaos Orb" in l)
    assert "-60.0%v" not in crash_line
    t2 = render_price_section([crash_row], "drops", now_ts=6000, window_h=6)
    assert "volume dry-up" not in t2                               # legend only when used


def test_price_row_thin_market_flag_and_wfs_column():
    row = dict(_row("Divine Orb", -0.082, 5000), liq_tier=0, wfs=2.3)
    t = render_price_section([row], "drops", now_ts=6000, window_h=6)
    assert _ansi("33", "!") in t and " 2.3" in t
    assert "! thin market" in t.split("-# ")[1]
    row2 = dict(_row("Divine Orb", -0.082, 5000), liq_tier=2, wfs=None)
    t2 = render_price_section([row2], "drops", now_ts=6000, window_h=6)
    assert _ansi("33", "!") not in t2 and "thin market" not in t2 and "2.3" not in t2


def test_price_section_pct_move_is_fraction_not_prescaled():
    t = render_price_section([_row("Divine Orb", -0.40, 5000)], "drops",
                             now_ts=6000, window_h=6)
    assert "-40.0%" in t


def _route(name, pct):
    return Route(legs=(Leg("divine", name, 0.03, 2000), Leg(name, "chaos", 250.0, 1500),
                       Leg("chaos", "divine", 0.00013, 90000)), profit_pct=pct)


def test_arb_section_routes_profit_new_tag_and_live_scanned_footer():
    r1, r2 = _route("omen-a", 40.0), _route("omen-b", 30.0)
    t = render_arb_section([r1, r2], anchor_dev=7.7, league="L", scanned_ts=777,
                           new_keys={r1.key})
    assert t.startswith("## 💱 Arbitrage\n```ansi\n")
    assert t.index("omen-a") < t.index("omen-b")
    assert t.count(_ansi("1;32", "NEW")) == 1
    assert _ansi("1;32", "+40.0%") in t
    assert "fills" in t
    foot = t.split("-# ")[1]
    assert "±7.7%" in foot and "<t:777:R>" in foot and "gold fee" in foot and "league L" in foot
    assert "<t:777:R>" not in t.split("```")[1]            # not inside the code block


def test_arb_section_empty_state():
    t = render_arb_section([], anchor_dev=12.3, league="L", scanned_ts=42, new_keys=set())
    assert "no routes ≥ gate" in t and "±12.3%" in t and "<t:42:R>" in t


def test_arb_section_caps_at_five_routes():
    t = render_arb_section([_route(f"omen-{i}", 50.0 - i) for i in range(9)],
                           anchor_dev=1.0, league="L", scanned_ts=1, new_keys=set())
    assert "+46.0%" in t          # 5th-best present
    assert "+45.0%" not in t      # 6th-best absent
    assert len(t) <= 1900


def test_arb_section_pretty_names():
    r = _route("omen-a", 40.0)
    t = render_arb_section([r], 7.7, "L", 777, set(),
                           names={"omen-a": "Omen of Alpha", "divine": "Divine Orb"})
    assert "Omen of Alpha" in t and "Divine Orb" in t


def test_status_section_is_markdown_with_live_timestamps():
    t = render_status({"last_poll_ts": 100, "fired": 3, "league": "L", "breaker": "closed",
                       "arb_failures": 0, "last_health": (90, "source_down"),
                       "window_h": 6, "pin_warning": True})
    assert isinstance(t, str) and t.startswith("## 🩺 Status")
    assert "```" not in t                                   # no code block: timestamps stay live
    assert "<t:100:R>" in t and "L" in t and "source_down" in t
    assert "pin" in t.lower()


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
