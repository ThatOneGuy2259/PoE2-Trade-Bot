from poe2bot.dashboard import Dispatcher


class FakeDash:
    def __init__(self): self.updates = []
    pin_warning = False
    async def update(self, section, embed): self.updates.append((section, embed))


class FakeStore:
    def __init__(self, settings=None, alerts=None):
        self._s = dict(settings or {}); self._alerts = alerts or []
    async def get_setting(self, k): return self._s.get(k)
    async def set_setting(self, k, v): self._s[k] = v
    async def get_active_league(self): return self._s.get("league")
    async def recent_fired_alerts(self, cls_in, since_ts):
        return [a for a in self._alerts if a["cls"] in cls_in and a["src_ts"] >= since_ts]


ROW = {"item_id": "d", "name": "Divine Orb", "cls": "CRASH", "direction": "down",
       "pct_move": -0.08, "price_chaos": 41.0, "price_exalt": 340.0,
       "liq_tier": 2, "src_ts": 900, "wfs": None}


async def test_digest_renders_window_section():
    dash = FakeDash()
    disp = Dispatcher(dash, FakeStore(alerts=[ROW]), now_fn=lambda: 1000)
    await disp.handle({"digest": [], "kind": "drops", "mode": "exalt"})
    assert dash.updates and dash.updates[0][0] == "drops"
    assert "Divine Orb" in dash.updates[0][1].description


async def test_jumps_kind_maps_to_increases_section():
    dash = FakeDash()
    disp = Dispatcher(dash, FakeStore(), now_fn=lambda: 1000)
    await disp.handle({"digest": [], "kind": "jumps", "mode": "exalt"})
    assert dash.updates[0][0] == "increases"


async def test_overflow_rerenders_both_price_sections_with_footer():
    dash = FakeDash()
    disp = Dispatcher(dash, FakeStore(alerts=[ROW]), now_fn=lambda: 1000)
    await disp.handle({"overflow": 4})
    sections = {s for s, _ in dash.updates}
    assert sections == {"drops", "increases"}
    assert any("4 suppressed" in (e.footer.text or "") for _, e in dash.updates)


async def test_arb_payload_renders_arb_section():
    dash = FakeDash()
    disp = Dispatcher(dash, FakeStore(), now_fn=lambda: 1000)
    await disp.handle({"arb": {"routes": [], "new_keys": set(), "anchor_dev": 9.9,
                               "league": "L", "epoch_ts": 500}})
    assert dash.updates[0][0] == "arb"
    assert "±9.9%" in dash.updates[0][1].description


async def test_health_stores_and_refreshes_status():
    dash = FakeDash()
    store = FakeStore({"league": "L"})
    disp = Dispatcher(dash, store, now_fn=lambda: 1000)
    await disp.handle({"health": "source_down"})
    assert store._s["last_health"].endswith(":source_down")
    assert dash.updates[-1][0] == "status"
    assert "source_down" in dash.updates[-1][1].description


async def test_status_payload_refreshes_with_overrides():
    dash = FakeDash()
    disp = Dispatcher(dash, FakeStore({"league": "L"}), now_fn=lambda: 1000)
    await disp.handle({"status": {"last_poll_ts": 999, "fired": 2}})
    assert dash.updates[0][0] == "status"
    assert "<t:999:R>" in dash.updates[0][1].description


async def test_refresh_all_updates_price_status_and_arb_placeholder():
    dash = FakeDash()
    disp = Dispatcher(dash, FakeStore({"league": "L"}), now_fn=lambda: 1000)
    await disp.refresh_all()
    assert {s for s, _ in dash.updates} == {"drops", "increases", "status", "arb"}


async def test_arb_payload_names_reach_renderer():
    dash = FakeDash()
    disp = Dispatcher(dash, FakeStore(), now_fn=lambda: 1000)
    await disp.handle({"arb": {"routes": [], "new_keys": set(), "anchor_dev": 1.0,
                               "league": "L", "epoch_ts": 5, "names": {"x": "X"}}})
    # empty routes -> names unused, but the call must not raise; routes case covered
    # by the renderer test. Assert section updated:
    assert dash.updates[0][0] == "arb"
