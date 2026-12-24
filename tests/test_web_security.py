"""The portal is meant to face the internet with no login, so these pin down that it is a
read-only window: what it refuses, what it sends on every response, and how it meters."""
import asyncio
import gzip
import json
import pytest
from aiohttp.test_utils import TestClient, TestServer
from poe2bot.web.server import (PortalConfig, RateLimiter, SECURITY_HEADERS, build_app,
                                client_key)
from tests.test_market_service import ITEMS, LEAGUE, service  # noqa: F401  (fixture)


@pytest.fixture
async def started(service):  # noqa: F811
    await service.start()
    return service


def _client(service, **cfg):
    return TestClient(TestServer(build_app(service, PortalConfig(**cfg))))


async def test_every_response_carries_the_hardening_headers(started):
    async with _client(started) as c:
        for path in ("/", "/static/app.js", "/static/style.css", "/api/status",
                     "/api/snapshot", "/nope", "/static/nope.js"):
            r = await c.get(path)
            for name, value in SECURITY_HEADERS.items():
                assert r.headers.get(name) == value, (path, name)
        csp = (await c.get("/")).headers["Content-Security-Policy"]
        assert "default-src 'none'" in csp and "unsafe" not in csp
        assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
        assert "form-action 'none'" in csp
        assert "Set-Cookie" not in (await c.get("/")).headers
        assert "Access-Control-Allow-Origin" not in (await c.get("/api/status")).headers


async def test_page_has_nothing_inline_for_the_csp_to_block():
    from poe2bot.web.server import STATIC
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "<script src=" in html and "<script>" not in html
    assert " style=" not in html and "<style" not in html and " onclick=" not in html
    assert "<form" not in html
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "eval(" not in js and "document.write" not in js
    assert 'method: "POST"' not in js


async def test_only_get_and_head_are_served(started):
    async with _client(started) as c:
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for path in ("/", "/api/snapshot", "/api/item", "/static/app.js", "/anything"):
                r = await c.request(method, path, data=b"x=1")
                assert r.status == 405 and r.headers["Allow"] == "GET, HEAD", (method, path)
        assert (await c.head("/api/status")).status == 200
        r = await c.request("GET", "/api/status", data=b'{"a":1}')
        assert r.status == 400                                # GET with a body


async def test_query_values_are_lookups_and_nothing_else(started):
    async with _client(started) as c:
        ok = await c.get("/api/snapshot", params={"league": LEAGUE})
        assert ok.status == 200
        assert (await c.get("/api/snapshot", params={"league": "x" * 500})).status in (400, 404)
        assert (await c.get("/api/snapshot", params={"league": "nope"})).status == 404
        assert (await c.get("/api/snapshot", params={"debug": "1"})).status == 400
        assert (await c.get("/api/snapshot?league=a&league=b")).status == 400
        assert (await c.get("/api/status", params={"x": "1"})).status == 400
        assert (await c.get("/api/stream", params={"x": "1"})).status == 400
        assert (await c.get("/api/item", params={"league": LEAGUE})).status == 404
        assert (await c.get("/api/item", params={"league": LEAGUE, "id": "y" * 200})).status == 404
        assert (await c.get("/api/item", params={"league": LEAGUE, "id": "y" * 900})).status == 400
        assert (await c.get("/api/snapshot?" + "a" * 1000)).status == 400
        probe = "<script>alert(1)</script>' OR 1=1 --"
        for path, params in (("/api/item", {"league": LEAGUE, "id": probe}),
                             ("/api/snapshot", {"league": probe}),
                             ("/api/item", {"league": probe, "id": ITEMS[0]})):
            r = await c.get(path, params=params)
            body = await r.text()
            assert r.status == 404 and "script" not in body and "OR 1=1" not in body
        assert (await c.get("/static/../server.py")).status in (403, 404)
        assert (await c.get("/static/%2e%2e/server.py")).status in (403, 404)
        r = await c.get("/nope")
        assert r.status == 404 and await r.json() == {"error": "not found"}


async def test_snapshot_is_cached_compressed_and_revalidated(started):
    async with _client(started) as c:
        r = await c.get("/api/snapshot", headers={"Accept-Encoding": "gzip"},
                        auto_decompress=False)
        assert r.headers["Content-Encoding"] == "gzip"
        body = json.loads(gzip.decompress(await r.read()))
        assert body["league"] == LEAGUE and body["status"]["state"] == "live"
        etag = r.headers["ETag"]
        again = await c.get("/api/snapshot", headers={"If-None-Match": etag})
        assert again.status == 304 and await again.read() == b""
        plain = await c.get("/api/snapshot", headers={"Accept-Encoding": "identity"})
        assert "Content-Encoding" not in plain.headers and (await plain.json())["hour"] == body["hour"]
        cache = c.app[__import__("poe2bot.web.server", fromlist=["CACHE"]).CACHE]
        first = cache[("snapshot", LEAGUE)]
        await c.get("/api/snapshot")
        assert cache[("snapshot", LEAGUE)] is first           # built once, served many times
        started._set_status("retrying", "x")                  # status changed: rebuilt
        r = await c.get("/api/snapshot")
        assert (await r.json())["status"]["state"] == "retrying" and r.headers["ETag"] != etag
        item = await c.get("/api/item", params={"league": LEAGUE, "id": ITEMS[0]})
        assert item.status == 200 and (await item.json())["id"] == ITEMS[0]
        assert ("item", LEAGUE, ITEMS[0]) in cache


async def test_requests_are_rate_limited_per_client(started):
    async with _client(started, rate_per_min=60, burst=5) as c:
        codes = [(await c.get("/api/status")).status for _ in range(8)]
        assert codes[:5] == [200] * 5 and codes[5:] == [429] * 3
        r = await c.get("/api/status")
        assert int(r.headers["Retry-After"]) >= 1 and "Content-Security-Policy" in r.headers
        assert (await c.post("/api/status")).status == 429    # refused before anything else


async def test_event_streams_are_capped_per_client(started):
    async with _client(started, streams_per_client=2) as c:
        a = await c.get("/api/stream")
        b = await c.get("/api/stream")
        assert a.status == b.status == 200
        assert a.headers["Content-Type"].startswith("text/event-stream")
        assert (await asyncio.wait_for(a.content.readline(), 2)).strip() == b"event: status"
        third = await c.get("/api/stream")
        assert third.status == 429 and third.headers["Retry-After"] == "30"
        a.close()
        for _ in range(100):                                  # the slot frees when it closes
            await asyncio.sleep(0.02)
            if sum(c.app[__import__("poe2bot.web.server", fromlist=["STREAMS"]).STREAMS]
                   .values()) < 2:
                break
        again = await c.get("/api/stream")
        assert again.status == 200
        again.close()
        b.close()


def test_rate_limiter_refills_and_forgets():
    now = [0.0]
    rl = RateLimiter(per_min=60, burst=2, clock=lambda: now[0], max_keys=3)
    assert rl.allow("a") == 0 and rl.allow("a") == 0
    assert rl.allow("a") == pytest.approx(1.0)                # one token per second
    assert rl.allow("b") == 0                                 # others are unaffected
    now[0] += 1.0
    assert rl.allow("a") == 0
    now[0] += 60
    for key in "cdef":
        rl.allow(key)
    assert len(rl._buckets) <= 4                              # idle buckets were dropped


def test_client_key_trusts_forwarded_for_only_as_configured():
    assert client_key("203.0.113.9", "1.2.3.4", 0) == "203.0.113.9"     # header ignored
    assert client_key("10.0.0.1", "1.2.3.4", 1) == "1.2.3.4"
    assert client_key("10.0.0.1", "6.6.6.6, 1.2.3.4", 1) == "1.2.3.4"   # spoofed prefix ignored
    assert client_key("10.0.0.1", "6.6.6.6, 1.2.3.4, 10.0.0.2", 2) == "1.2.3.4"
    assert client_key("10.0.0.1", "", 1) == "10.0.0.1"                  # proxy sent none
    assert client_key("10.0.0.1", "not-an-ip", 1) == "unknown"
    assert client_key("2001:db8:1:2:aaaa::1", "", 0) == client_key("2001:db8:1:2:bbbb::9", "", 0)
    assert client_key("::ffff:203.0.113.9", "", 0) == "203.0.113.9"
    assert client_key(None, "", 0) == "unknown"
