"""HTTP layer for the portal: a static single-page app, a small JSON API, and one
server-sent-events stream that tells browsers when a new hour of data has landed.

Built to face the internet without a login, so it is strictly a read-only window:

* GET and HEAD only; a request with a body is refused. Nothing a visitor sends is stored,
  logged, echoed back, or put into a query. There are no cookies, accounts or forms.
* The only values read from a request are `league` and `id`, and each is used solely as a
  dictionary key into state the server already holds. Anything else in a query string is
  refused. Sorting, searching and filtering happen in the browser.
* Every response carries a strict Content-Security-Policy (own scripts and styles only,
  nothing inline, images from this origin and GGG's CDN) plus the usual hardening headers.
* Requests are rate limited per client address and event streams are capped per address
  and in total, so one visitor cannot crowd out the rest or the bot sharing the process.
* JSON bodies are serialised and compressed once per hour of data, not once per request.

TLS is the reverse proxy's job; see DEPLOY.md.
"""
from __future__ import annotations
import asyncio
import gzip
import hashlib
import ipaddress
import json
import time
from dataclasses import dataclass
from pathlib import Path
from aiohttp import web
from ..market.service import MarketService

STATIC = Path(__file__).parent / "static"
MAX_LEAGUE_LEN = 80
MAX_ITEM_LEN = 160
MAX_QUERY_LEN = 400
KEEPALIVE_S = 20
WRITE_TIMEOUT_S = 10

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; "
       "img-src 'self' data: https://web.poecdn.com; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Server": "poe2bot",
}


@dataclass(frozen=True)
class PortalConfig:
    trusted_hops: int = 0       # reverse proxies in front of us that append X-Forwarded-For
    rate_per_min: int = 120     # sustained requests per client address
    burst: int = 40
    streams_per_client: int = 4
    streams_total: int = 300


SERVICE = web.AppKey("service", MarketService)
CONFIG = web.AppKey("config", PortalConfig)
LIMITER = web.AppKey("limiter", object)
STREAMS = web.AppKey("streams", dict)
CACHE = web.AppKey("cache", dict)
CLIENT = web.RequestKey("client", str)


class RateLimiter:
    """Token bucket per client key. `allow` returns 0 when the request may proceed, else
    the number of seconds until it could."""

    def __init__(self, per_min: int, burst: int, clock=time.monotonic, max_keys: int = 20000):
        self._rate = per_min / 60.0
        self._burst = float(burst)
        self._clock = clock
        self._max_keys = max_keys
        self._buckets: dict[str, tuple[float, float]] = {}

    def allow(self, key: str) -> float:
        now = self._clock()
        tokens, seen = self._buckets.get(key, (self._burst, now))
        tokens = min(self._burst, tokens + (now - seen) * self._rate)
        if tokens < 1.0:
            self._buckets[key] = (tokens, now)
            return (1.0 - tokens) / self._rate
        self._buckets[key] = (tokens - 1.0, now)
        if len(self._buckets) > self._max_keys:
            self._evict(now)
        return 0.0

    def _evict(self, now: float) -> None:
        refill_s = self._burst / self._rate         # idle this long == a full bucket again
        self._buckets = {k: v for k, v in self._buckets.items() if now - v[1] < refill_s}
        if len(self._buckets) > self._max_keys:     # a flood of distinct addresses: start over
            self._buckets.clear()


def client_key(remote: str | None, forwarded_for: str, trusted_hops: int) -> str:
    """The address to rate limit on. X-Forwarded-For is only believed for as many hops as
    there are proxies we run ourselves (each appends the address it saw), so a visitor
    cannot pick their own key by sending the header. IPv6 clients are keyed by /64."""
    ip = remote or ""
    if trusted_hops > 0:
        hops = [p.strip() for p in forwarded_for.split(",") if p.strip()]
        if len(hops) >= trusted_hops:
            ip = hops[-trusted_hops]
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return "unknown"
    if addr.version == 6:
        if addr.ipv4_mapped:
            return str(addr.ipv4_mapped)
        return str(ipaddress.ip_network((addr, 64), strict=False).network_address)
    return str(addr)


def _error(status: int, message: str, **headers: str) -> web.Response:
    return web.json_response({"error": message}, status=status,
                             headers={"Cache-Control": "no-store", **headers})


@web.middleware
async def guard(request: web.Request, handler):
    cfg = request.app[CONFIG]
    key = client_key(request.remote, ",".join(request.headers.getall("X-Forwarded-For", [])),
                     cfg.trusted_hops)
    request[CLIENT] = key
    wait = request.app[LIMITER].allow(key)
    if wait > 0:
        return _error(429, "too many requests", **{"Retry-After": str(int(wait) + 1)})
    if request.method not in ("GET", "HEAD"):
        return _error(405, "read-only: GET only", Allow="GET, HEAD")
    if request.body_exists:
        return _error(400, "requests must not carry a body")
    if len(request.query_string) > MAX_QUERY_LEN:
        return _error(400, "bad request")
    try:
        return await handler(request)
    except web.HTTPException as e:
        if e.status in (301, 302, 304, 307, 308):
            raise
        return _error(e.status, "not found" if e.status == 404 else "bad request")


async def _harden(request: web.Request, response: web.StreamResponse) -> None:
    for name, value in SECURITY_HEADERS.items():
        response.headers[name] = value
    cfg = request.app[CONFIG]
    if cfg.trusted_hops and request.headers.get("X-Forwarded-Proto") == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    if request.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"      # revalidate; files are tiny


def _only_params(request: web.Request, *allowed: str) -> bool:
    return all(k in allowed for k in request.query) and \
        all(len(request.query.getall(k)) == 1 for k in request.query)


class _Body:
    """One JSON document, serialised and gzipped once, served many times."""

    def __init__(self, data, source=None):
        self.source = source                      # the object it was built from (identity)
        self.raw = json.dumps(data, separators=(",", ":")).encode()
        self.gz = gzip.compress(self.raw, compresslevel=6)
        self.etag = '"' + hashlib.blake2b(self.raw, digest_size=12).hexdigest() + '"'

    def respond(self, request: web.Request) -> web.Response:
        headers = {"ETag": self.etag, "Cache-Control": "no-cache", "Vary": "Accept-Encoding"}
        if request.headers.get("If-None-Match") == self.etag:
            return web.Response(status=304, headers=headers)
        if "gzip" in request.headers.get("Accept-Encoding", ""):
            return web.Response(body=self.gz, content_type="application/json",
                                headers={**headers, "Content-Encoding": "gzip"})
        return web.Response(body=self.raw, content_type="application/json", headers=headers)


def _league(request: web.Request) -> tuple[MarketService, dict | None]:
    """The snapshot the request names, or the default league's when it names none."""
    svc = request.app[SERVICE]
    name = request.query.get("league")
    if name is not None and len(name) > MAX_LEAGUE_LEN:
        return svc, None
    return svc, svc.snapshot(name)


async def index(request: web.Request) -> web.StreamResponse:
    return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


async def api_status(request: web.Request) -> web.Response:
    if request.query:
        return _error(400, "bad request")
    svc = request.app[SERVICE]
    return web.json_response({"status": svc.status, "leagues": svc.leagues()},
                             headers={"Cache-Control": "no-store"})


async def api_snapshot(request: web.Request) -> web.Response:
    if not _only_params(request, "league"):
        return _error(400, "bad request")
    svc, snap = _league(request)
    if snap is None:
        return web.json_response({"error": "no data for that league", "status": svc.status},
                                 status=404, headers={"Cache-Control": "no-store"})
    cache = request.app[CACHE]
    extra = {"leagues": svc.leagues(), "status": svc.status}
    key = ("snapshot", snap["league"])
    hit = cache.get(key)
    if hit is None or hit.source[0] is not snap or hit.source[1] != extra:
        hit = cache[key] = _Body({**snap, **extra}, source=(snap, extra))
    return hit.respond(request)


async def api_item(request: web.Request) -> web.Response:
    if not _only_params(request, "league", "id"):
        return _error(400, "bad request")
    svc, snap = _league(request)
    item = request.query.get("id", "")
    if snap is None or not item or len(item) > MAX_ITEM_LEN \
            or svc.item_row(snap["league"], item) is None:
        return _error(404, "unknown item")
    cache = request.app[CACHE]
    key = ("item", snap["league"], item)
    hit = cache.get(key)
    if hit is None or hit.source is not snap:
        if len(cache) > 4000:                     # bounded: one league-hour of items at most
            for k in [k for k, v in cache.items() if k[0] == "item" and v.source is not snap]:
                del cache[k]
        hit = cache[key] = _Body(svc.item_detail(snap["league"], item), source=snap)
    return hit.respond(request)


async def api_stream(request: web.Request) -> web.StreamResponse:
    if request.query:
        return _error(400, "bad request")
    svc, cfg, streams = request.app[SERVICE], request.app[CONFIG], request.app[STREAMS]
    who = request[CLIENT]
    if streams.get(who, 0) >= cfg.streams_per_client \
            or sum(streams.values()) >= cfg.streams_total:
        return _error(429, "too many open streams", **{"Retry-After": "30"})
    streams[who] = streams.get(who, 0) + 1
    queue = svc.subscribe()
    resp = web.StreamResponse(headers={
        "Content-Type": "text/event-stream", "Cache-Control": "no-store",
        "X-Accel-Buffering": "no"})

    async def write(chunk: bytes) -> None:        # a client that stops reading is dropped
        await asyncio.wait_for(resp.write(chunk), WRITE_TIMEOUT_S)

    try:
        await resp.prepare(request)
        first = {"type": "status", **svc.status}
        await write(f"event: status\ndata: {json.dumps(first)}\n\n".encode())
        while svc.subscribed(queue):              # False once the service dropped a full queue
            try:
                event = await asyncio.wait_for(queue.get(), timeout=KEEPALIVE_S)
            except asyncio.TimeoutError:
                await write(b": keepalive\n\n")
                continue
            await write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
    except (ConnectionError, asyncio.TimeoutError, asyncio.CancelledError):
        pass
    finally:
        svc.unsubscribe(queue)
        streams[who] -= 1
        if streams[who] <= 0:
            del streams[who]
    return resp


def build_app(service: MarketService, config: PortalConfig = PortalConfig()) -> web.Application:
    app = web.Application(middlewares=[guard], client_max_size=1024)
    app[SERVICE] = service
    app[CONFIG] = config
    app[LIMITER] = RateLimiter(config.rate_per_min, config.burst)
    app[STREAMS] = {}
    app[CACHE] = {}
    app.on_response_prepare.append(_harden)
    app.router.add_get("/", index)
    app.router.add_get("/api/status", api_status)
    app.router.add_get("/api/snapshot", api_snapshot)
    app.router.add_get("/api/item", api_item)
    app.router.add_get("/api/stream", api_stream)
    app.router.add_static("/static/", STATIC)
    return app


async def start_portal(service: MarketService, host: str, port: int,
                       config: PortalConfig = PortalConfig()) -> web.AppRunner:
    """Serve the portal; the caller awaits `runner.cleanup()` on shutdown. Access logging
    is off: visitor addresses are not written anywhere."""
    runner = web.AppRunner(build_app(service, config), access_log=None, shutdown_timeout=2.0)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    return runner
