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


def test_pre_alert_streak_resets_on_any_gap():
    p = AlertPolicy()
    p.update(1, [route("omen", 30)])                        # streak 1
    p.update(2, [])                                          # gap before ever alerting
    assert p.update(3, [route("omen", 30)]) == []           # NOT consecutive: no alert
    assert p.update(4, [route("omen", 30)]) != []           # 3,4 consecutive: alerts
