import asyncio
import pytest
from aiohttp.test_utils import TestClient, TestServer
from poe2bot.market.catalog import Catalog, fallback_name
from poe2bot.market.feed import HOUR, parse_digest
from poe2bot.market.pricing import CHAOS, DIV, EX
from poe2bot.market.service import MarketService
from poe2bot.market.store import MarketStore
from poe2bot.web.server import build_app
from tests.market_helpers import T0, raw_market

LEAGUE = "Big League"
HC_LEAGUE = "HC Big League"
ITEMS = [f"Metadata/Items/Currency/CurrencyThing{i}" for i in range(60)]
N_HOURS = 60


class FakeFeed:
    """Serves deterministic hours T0 .. T0+(published-1)h; later hours are 'not out yet'."""
    def __init__(self, published: int):
        self.published = published
        self.calls: list[int] = []

    async def fetch_hour(self, hour: int):
        self.calls.append(hour)
        idx = (hour - T0) // HOUR
        if idx < 0 or idx >= self.published:
            return None
        markets = [raw_market(LEAGUE, DIV, EX, 1000, 300000),
                   raw_market(LEAGUE, DIV, CHAOS, 1000, 25000),
                   raw_market(LEAGUE, EX, CHAOS, 300000, 25000),
                   raw_market("Tiny (PL123)", DIV, EX, 5, 1500)]
        for league in (LEAGUE, HC_LEAGUE):
            if league != LEAGUE:
                markets += [raw_market(league, DIV, EX, 1000, 300000),
                            raw_market(league, DIV, CHAOS, 1000, 25000),
                            raw_market(league, EX, CHAOS, 300000, 25000)]
            for n, item in enumerate(ITEMS):
                ex_each = 30 + n
                if n == 0 and idx >= N_HOURS - 2:
                    ex_each = 60                  # item 0 doubles in the last two hours
                markets.append(raw_market(league, item, EX, 400, 400 * ex_each))
        return parse_digest({"next_change_id": hour + HOUR, "markets": markets})


@pytest.fixture
def service(tmp_path):
    store = MarketStore(str(tmp_path / "m.db"))
    now = [T0 + N_HOURS * HOUR + 120]             # two minutes into the next hour
    feed = FakeFeed(published=N_HOURS)
    svc = MarketService(store, feed, Catalog(store), backfill_hours=N_HOURS,
                        clock=lambda: now[0])
    svc._test_feed, svc._test_now = feed, now
    yield svc
    store.close()


async def test_start_backfills_prices_and_detects(service):
    await service.start()
    assert service.status["state"] == "live"
    assert service.last_hour == T0 + (N_HOURS - 1) * HOUR
    snap = service.snapshot()
    assert snap["league"] == LEAGUE and len(snap["items"]) == len(ITEMS) + 2   # + ex, chaos
    assert [lg["name"] for lg in service.leagues()] == [LEAGUE]                # private skipped
    assert snap["rates"]["ex_per_div"] == pytest.approx(300)
    assert set(snap["coins"]) == {"div", "ex", "chaos"}                        # portal coin icons
    assert snap["coins"]["div"]["name"] == "Divine Orb"
    moved = [s for s in snap["signals"] if s["item"] == ITEMS[0]]
    assert moved and moved[0]["kind"] == "rise" and moved[0]["name"] == "Thing 0"
    assert not [s for s in snap["signals"] if s["item"] == ITEMS[5]]


async def test_hardcore_is_left_out_unless_asked_for(service, tmp_path):
    await service.start()
    assert [lg["name"] for lg in service.leagues()] == [LEAGUE]
    assert service.snapshot(HC_LEAGUE) is None
    assert HC_LEAGUE not in service._store.load_bars(0)          # not even stored
    store = MarketStore(str(tmp_path / "hc.db"))
    both = MarketService(store, FakeFeed(published=N_HOURS), Catalog(store),
                         backfill_hours=N_HOURS, include_hardcore=True,
                         clock=lambda: T0 + N_HOURS * HOUR + 120)
    await both.start()
    assert {lg["name"] for lg in both.leagues()} == {LEAGUE, HC_LEAGUE}
    store.close()


def test_is_hardcore_names():
    from poe2bot.market.service import is_hardcore
    assert is_hardcore("HC Conquerors of Wraeclast") and is_hardcore("Hardcore")
    assert is_hardcore("HC Early Access")
    assert not is_hardcore("Conquerors of Wraeclast") and not is_hardcore("Standard")
    assert not is_hardcore("Early Access") and not is_hardcore("HCish Name")


async def test_listeners_hear_startup_and_each_live_hour(service):
    heard = []

    async def listener(hour, startup):
        heard.append((hour, startup))

    async def broken(hour, startup):
        raise RuntimeError("a consumer bug must not stop the feed")

    service.add_listener(broken)
    service.add_listener(listener)
    await service.start()
    assert heard == [(T0 + (N_HOURS - 1) * HOUR, True)]
    service._test_feed.published += 1
    service._test_now[0] += HOUR
    assert await service._ingest(service.last_hour + HOUR, live=True) is True
    assert heard[-1] == (T0 + N_HOURS * HOUR, False)
    assert service.item_row(LEAGUE, ITEMS[3])["name"] == "Thing 3"
    assert service.item_row(LEAGUE, "nope") is None and service.item_row("nope", ITEMS[3]) is None


async def test_restart_fetches_only_missing_hours(service, tmp_path):
    await service.start()
    store = MarketStore(str(tmp_path / "m.db"))
    feed = FakeFeed(published=N_HOURS)
    again = MarketService(store, feed, Catalog(store), backfill_hours=N_HOURS,
                          clock=lambda: T0 + N_HOURS * HOUR + 120)
    await again.start()
    assert again.snapshot() is not None
    assert len(feed.calls) <= 6                   # only the arbitrage re-read, no backfill
    store.close()


async def test_new_hour_is_ingested_and_announced(service):
    await service.start()
    queue = service.subscribe()
    service._test_feed.published += 1
    service._test_now[0] += HOUR
    assert await service._ingest(service.last_hour + HOUR, live=True) is True
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    assert {"type": "digest", "hour": T0 + N_HOURS * HOUR} in events
    assert service.snapshot()["hour"] == T0 + N_HOURS * HOUR
    assert await service._ingest(service.last_hour + HOUR, live=True) is False   # not out yet


async def test_http_api(service):
    await service.start()
    async with TestClient(TestServer(build_app(service))) as client:
        r = await client.get("/api/snapshot")
        body = await r.json()
        assert r.status == 200 and body["league"] == LEAGUE and body["status"]["state"] == "live"
        assert (await client.get("/api/snapshot", params={"league": "nope"})).status == 404
        r = await client.get("/api/item", params={"league": LEAGUE, "id": ITEMS[0]})
        detail = await r.json()
        assert len(detail["series"]) == N_HOURS and detail["quote"] == "ex"
        assert (await client.get("/api/item", params={"league": LEAGUE, "id": "x"})).status == 404
        assert (await client.get("/")).status == 200
        async with client.get("/api/stream") as stream:
            first = await asyncio.wait_for(stream.content.readline(), timeout=2)
            assert first.strip() == b"event: status"


def test_store_round_trip_and_prune(tmp_path):
    from tests.market_helpers import bar
    from poe2bot.market.pricing import Rates
    store = MarketStore(str(tmp_path / "s.db"))
    b = bar(0, 1.5)
    store.save_hour(b.hour, 1, {"L": (Rates(300, 25), {b.item: b})})
    assert store.load_bars(0)["L"][b.item] == [b]
    assert store.ingested_hours(0) == {b.hour}
    store.save_signals("L", b.hour, [{"item": b.item, "family": "price", "pct": 0.5}])
    assert store.load_signals("L", 0)[0]["pct"] == 0.5
    store.prune(b.hour + 1)
    assert store.load_bars(0) == {} and store.ingested_hours(0) == set()
    store.close()


def test_fallback_name_is_readable():
    assert fallback_name("Metadata/Items/Currency/CurrencyUpgradeToMagic3") == "Upgrade To Magic 3"
    assert fallback_name("Metadata/Items/SoulCores/RuneWardSpecial3") == "Rune Ward Special 3"


async def test_run_loop_waits_for_the_hour_then_retries_until_published(service, monkeypatch):
    """Drive run() on a fake clock: sleeping advances time instead of waiting."""
    feed, now = service._test_feed, service._test_now
    real_sleep = asyncio.sleep
    publish_at = T0 + (N_HOURS + 1) * HOUR + 20          # GGG is 20s late this hour

    async def fake_sleep(delay):
        now[0] += delay
        if now[0] >= publish_at:
            feed.published = N_HOURS + 1
        await real_sleep(0)

    monkeypatch.setattr("poe2bot.market.service.asyncio.sleep", fake_sleep)
    queue = service.subscribe()
    states = []

    async def drain():                                   # like a connected browser would
        while True:
            states.append(await queue.get())

    tasks = [asyncio.create_task(service.run()), asyncio.create_task(drain())]
    try:
        for _ in range(2000):
            await real_sleep(0.005)
            if any(e["type"] == "digest" and e["hour"] == T0 + N_HOURS * HOUR
                   for e in states):
                break
    finally:
        for t in tasks:
            t.cancel()
    assert service.last_hour == T0 + N_HOURS * HOUR
    assert any(e["type"] == "status" and e["state"] == "retrying" for e in states)
    assert any(e["type"] == "digest" and e["hour"] == T0 + N_HOURS * HOUR for e in states)
    early = [h for h in feed.calls if h == T0 + N_HOURS * HOUR]
    assert len(early) >= 2                               # asked, got "not yet", asked again
