import discord
import pytest
from poe2bot.market.feed import HOUR
from poe2bot.market.store import MarketStore
from poe2bot.notifier import STALE_AFTER_S, Notifier, active_league
from poe2bot.prefs import Prefs
from tests.market_helpers import T0, FakeService, item_row, make_snapshot, signal

CHANNEL = 500


class _Resp:
    status, reason = 404, "Not Found"


class FakeMessage:
    def __init__(self, channel, mid, kwargs):
        self.channel, self.id, self.kwargs = channel, mid, kwargs
        self.pinned = self.deleted = False
        self.edits = []

    async def pin(self):
        if self.channel.can_pin:
            self.pinned = True
        else:
            raise discord.Forbidden(_Resp(), "missing permissions")

    async def edit(self, **kwargs):
        if self.deleted:
            raise discord.NotFound(_Resp(), "unknown message")
        self.edits.append(kwargs)

    async def delete(self):
        if self.deleted:
            raise discord.NotFound(_Resp(), "unknown message")
        self.deleted = True


class FakeChannel:
    def __init__(self, cid=CHANNEL, can_pin=True):
        self.id, self.can_pin = cid, can_pin
        self.messages: dict[int, FakeMessage] = {}
        self._next = 1000 * cid

    async def send(self, content=None, **kwargs):
        self._next += 1
        msg = FakeMessage(self, self._next, {"content": content, **kwargs})
        self.messages[msg.id] = msg
        return msg

    def get_partial_message(self, mid):
        return self.messages.get(mid) or _gone(self, mid)

    @property
    def sent(self):
        return list(self.messages.values())


def _gone(channel, mid):
    m = FakeMessage(channel, mid, {})
    m.deleted = True
    return m


class FakeBot:
    def __init__(self, *channels):
        self.channels = {c.id: c for c in channels}

    async def wait_until_ready(self):
        pass

    def get_channel(self, cid):
        return self.channels.get(cid)

    async def fetch_channel(self, cid):
        raise discord.NotFound(_Resp(), "unknown channel")


@pytest.fixture
def prefs(tmp_path):
    store = MarketStore(str(tmp_path / "m.db"))
    p = Prefs(store)
    p.channel_id = CHANNEL
    yield p
    store.close()


def _setup(prefs, snap=None, now=None, **kw):
    snap = snap or make_snapshot(
        items=[item_row("i/a", "Gainer", cday=0.4)],
        signals=[signal("Ezomyte Key", 0.43), signal("Small Rise", 0.15)])
    channel = FakeChannel()
    svc = FakeService(snap)
    clock = [now or snap["hour"] + HOUR + 10]            # ten seconds after publication
    n = Notifier(FakeBot(channel), svc, prefs, clock=lambda: clock[0], **kw)
    return n, channel, svc, clock


def _summary(channel, prefs):
    return channel.messages[prefs.summary_anchor[1]]


def _pings(channel):
    return [m for m in channel.sent if m.kwargs["content"] and not m.deleted]


async def test_the_hours_moves_go_into_the_one_message(prefs):
    n, channel, _, _ = _setup(prefs, portal_url="https://m.example")
    await n.handle_hour(T0)
    (only,) = channel.sent
    assert only is _summary(channel, prefs) and only.kwargs["silent"] is True
    assert only.kwargs["content"] is None and "allowed_mentions" not in only.kwargs
    assert "Ezomyte Key" in only.kwargs["embed"].description
    assert only.kwargs["view"].children[0].url == "https://m.example/?league=Big%20League"
    assert prefs.last_posted_hour == T0


async def test_big_move_pings_the_role_and_only_the_role(prefs):
    prefs.ping_role_id = 900
    n, channel, _, _ = _setup(prefs)
    await n.handle_hour(T0)
    (ping,) = _pings(channel)
    assert ping.kwargs["content"] == "<@&900> ▲ Ezomyte Key +43%" and "embed" not in ping.kwargs
    am = ping.kwargs["allowed_mentions"]
    assert [r.id for r in am.roles] == [900] and am.everyone is False and am.users is False
    assert len(channel.sent) == 2


async def test_a_new_ping_replaces_the_previous_one(prefs):
    prefs.ping_role_id = 900
    n, channel, svc, clock = _setup(prefs)
    await n.handle_hour(T0)
    (first,) = _pings(channel)
    svc.snap = make_snapshot(hour=T0 + HOUR, signals=[signal("Next Thing", 0.6, hour=T0 + HOUR)])
    clock[0] += HOUR
    await n.handle_hour(T0 + HOUR)
    (second,) = _pings(channel)
    assert first.deleted and "Next Thing" in second.kwargs["content"]
    assert prefs.ping_anchor == (CHANNEL, second.id)
    assert len([m for m in channel.sent if not m.deleted]) == 2      # the message and one ping


async def test_small_moves_stay_silent_even_with_a_role(prefs):
    prefs.ping_role_id, prefs.ping_pct = 900, 50.0
    n, channel, _, _ = _setup(prefs)
    await n.handle_hour(T0)
    assert _pings(channel) == [] and len(channel.sent) == 1


async def test_an_hour_is_pinged_once(prefs):
    prefs.ping_role_id = 900
    n, channel, _, _ = _setup(prefs)
    await n.handle_hour(T0)
    await n.handle_hour(T0)                              # restart, reconnect, duplicate event
    assert len(_pings(channel)) == 1 and len(channel.sent) == 2


async def test_backlog_hours_are_recorded_but_not_pinged(prefs):
    prefs.ping_role_id = 900
    n, channel, _, _ = _setup(prefs, now=T0 + 5 * HOUR)  # catching up after downtime
    await n.handle_hour(T0)
    assert _pings(channel) == [] and prefs.last_posted_hour == T0
    assert len(channel.sent) == 1                        # the message is still brought up to date


async def test_quiet_hour_sends_nothing_new(prefs):
    prefs.ping_role_id = 900
    n, channel, _, _ = _setup(prefs, snap=make_snapshot(signals=[signal("Thin", 0.9, sev=1)]))
    await n.handle_hour(T0)
    assert len(channel.sent) == 1


async def test_summary_is_pinned_once_then_edited_in_place(prefs):
    n, channel, svc, clock = _setup(prefs)
    await n.handle_hour(T0)
    summary = channel.messages[prefs.summary_anchor[1]]
    assert summary.pinned and summary.kwargs["silent"] is True
    svc.snap = make_snapshot(hour=T0 + HOUR)
    clock[0] += HOUR
    await n.handle_hour(T0 + HOUR)
    assert len(summary.edits) == 1 and prefs.summary_anchor == (CHANNEL, summary.id)
    assert len([m for m in channel.sent if m.kwargs["embed"].title.startswith("PoE2 market")]) == 1


async def test_summary_is_reposted_if_deleted_and_survives_no_pin_permission(prefs):
    n, channel, _, _ = _setup(prefs)
    channel.can_pin = False
    await n.handle_hour(T0)
    first = channel.messages[prefs.summary_anchor[1]]
    assert not first.pinned                              # posted anyway
    first.deleted = True
    await n.refresh_summary()
    assert prefs.summary_anchor[1] != first.id


async def test_summary_follows_a_channel_change(prefs):
    n, channel, _, _ = _setup(prefs)
    await n.handle_hour(T0)
    old = channel.messages[prefs.summary_anchor[1]]
    other = FakeChannel(cid=600)
    n._bot.channels[600] = other
    prefs.channel_id = 600
    await n.refresh_summary()
    assert old.deleted and prefs.summary_anchor[0] == 600 and len(other.sent) == 1


async def test_nothing_happens_without_a_channel(prefs):
    prefs.channel_id = None
    n, channel, _, _ = _setup(prefs)
    await n.handle_hour(T0)
    await n.tick()
    assert channel.sent == [] and prefs.last_posted_hour == 0


async def test_old_dashboard_messages_are_removed_once(prefs):
    n, channel, _, _ = _setup(prefs)
    old = [await channel.send("old board") for _ in range(2)]
    prefs.legacy_messages = [(CHANNEL, m.id) for m in old] + [(CHANNEL, 424242), (999, 1)]
    await n.handle_hour(T0)
    assert all(m.deleted for m in old) and prefs.legacy_messages == []


async def test_late_feed_is_reported_once_and_recovery_is_announced(prefs):
    pings = []
    n, channel, svc, clock = _setup(prefs)

    async def fake_ping():
        pings.append(clock[0])
    n._ping_dead_man = fake_ping
    await n.handle_hour(T0)
    before = len(channel.sent)
    await n.tick()
    assert len(channel.sent) == before and len(pings) == 1     # healthy: heartbeat only
    clock[0] = svc.status["next_at"] + STALE_AFTER_S + 60
    await n.tick()
    await n.tick()
    notices = [m for m in channel.sent if m.kwargs["content"] and "late" in m.kwargs["content"]]
    assert len(notices) == 1 and notices[0].kwargs["silent"] is True
    assert prefs.feed_stale_since and len(pings) == 1           # no heartbeat while stale
    summary = channel.messages[prefs.summary_anchor[1]]
    assert "feed is late" in summary.edits[-1]["embed"].description
    svc.snap = make_snapshot(hour=T0 + 3 * HOUR)
    svc.status = {**svc.status, "next_at": T0 + 5 * HOUR + 2}
    await n.handle_hour(T0 + 3 * HOUR)
    assert any(m.kwargs["content"] and "is back" in m.kwargs["content"] for m in channel.sent)
    assert prefs.feed_stale_since == 0


async def test_run_waits_for_login_then_delivers(prefs):
    import asyncio
    n, channel, svc, _ = _setup(prefs)
    calls = {"n": 0}

    async def not_yet_then_ready():
        calls["n"] += 1
        if calls["n"] == 1:                              # discord.py before login() has begun
            raise RuntimeError("Client has not been properly initialised")
    n._bot.wait_until_ready = not_yet_then_ready
    real_sleep = asyncio.sleep

    async def fast_sleep(_):
        await real_sleep(0)
    import poe2bot.notifier as mod
    mod.asyncio.sleep, keep = fast_sleep, mod.asyncio.sleep
    task = asyncio.create_task(n.run())
    try:
        await n.on_hour(T0, True)
        for _ in range(200):
            await real_sleep(0.005)
            if prefs.last_posted_hour == T0:
                break
    finally:
        mod.asyncio.sleep = keep
        task.cancel()
    assert prefs.last_posted_hour == T0 and len(channel.sent) == 1 and calls["n"] == 2


async def test_loading_history_is_not_reported_as_a_late_feed(prefs):
    n, channel, svc, clock = _setup(prefs)
    svc.status = {**svc.status, "state": "backfilling"}
    clock[0] = svc.status["next_at"] + 10 * HOUR
    assert n.feed_is_late() is False
    await n.tick()
    assert channel.sent == []


async def test_on_hour_only_queues(prefs):
    n, channel, _, _ = _setup(prefs)
    await n.on_hour(T0, True)
    assert channel.sent == [] and n._queue.qsize() == 1


def test_active_league_prefers_the_chosen_one_while_tracked(prefs):
    svc = FakeService(make_snapshot())
    assert active_league(svc, prefs) == "Big League"
    prefs.league = "Gone League"
    assert active_league(svc, prefs) == "Big League"
    assert active_league(FakeService(None), prefs) is None


async def test_end_to_end_real_service_to_channel(tmp_path):
    """The real MarketService (on a fake feed) driving the real notifier and every reply
    builder: catches any drift between the snapshot the service produces and what the
    Discord layer reads from it."""
    from poe2bot.cards import arb_embed, movers_embed, price_embed
    from poe2bot.lootfilter.pricing import market_priced_items
    from poe2bot.market.catalog import Catalog
    from poe2bot.market.service import MarketService
    from tests.test_market_service import ITEMS, LEAGUE, N_HOURS, FakeFeed
    store = MarketStore(str(tmp_path / "e2e.db"))
    now = [T0 + N_HOURS * HOUR + 120]
    feed = FakeFeed(published=N_HOURS)
    svc = MarketService(store, feed, Catalog(store), backfill_hours=N_HOURS,
                        clock=lambda: now[0])
    p = Prefs(store)
    p.channel_id, p.ping_role_id = CHANNEL, 900
    channel = FakeChannel()
    n = Notifier(FakeBot(channel), svc, p, clock=lambda: now[0])
    heard = []

    async def listener(hour, startup):
        heard.append(hour)
        await n.handle_hour(hour)
    svc.add_listener(listener)
    await svc.start()
    newest = T0 + (N_HOURS - 1) * HOUR
    assert heard == [newest] and p.last_posted_hour == newest
    snap = svc.snapshot()
    kinds = {s["liq"] for s in snap["signals"] if s["hour"] == newest}
    if "high" in kinds:                                  # item 0 doubled: a deep-market rise
        (ping,) = _pings(channel)
        assert ping.kwargs["content"].startswith("<@&900> ▲ Thing 0")
        assert "Thing 0" in _summary(channel, p).kwargs["embed"].description
    assert p.summary_anchor is not None
    row = svc.item_row(LEAGUE, ITEMS[0])
    detail = svc.item_detail(LEAGUE, ITEMS[0])
    assert price_embed(snap, row, detail["signals"]).title == "Thing 0"
    for window in ("2h", "24h", "7d"):
        for depth in ("deep", "busy", "all"):
            assert "```ansi" in movers_embed(snap, window, depth).description
    assert arb_embed(snap).title
    assert any(i.basetype == "Divine Orb" for i in market_priced_items(snap))
    store.close()
