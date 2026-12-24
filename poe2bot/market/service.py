"""MarketService: owns the feed loop and the in-memory market state.

Lifecycle: load stored bars -> backfill any missing hours -> replay recent signals ->
then one fetch per hour, a couple of seconds after each hour boundary. Consumers (the web
portal and the Discord bot) read `snapshot()` / `item_detail()`; browsers are told about a
new hour through `subscribe()`, the bot through `add_listener()`. Nothing here knows about
HTTP serving or Discord. Hardcore leagues are left out unless `include_hardcore` is set.
"""
from __future__ import annotations
import asyncio
import logging
import time
from .arb import ArbConfig, find_routes, with_streaks
from .catalog import Catalog
from .feed import HOUR, ExchangeFeed, FeedError, Market, hour_floor
from .pricing import CORE, CORE_SHORT, Bar, Rates, build_bars
from .signals import (WINDOW_H, ItemView, SignalConfig, analyze, detect, market_activity,
                      rank_liquidity)
from .store import MarketStore

log = logging.getLogger("poe2bot.market")

MIN_LEAGUE_BARS = 50          # a league needs this many priced items in an hour to be tracked
SIGNAL_FEED_H = 24            # how far back the signal feed (and startup replay) reaches
PUBLISH_LAG_S = 2             # GGG publishes within ~1s of the hour; ask just after
KEEP_DAYS = 30


def _is_private(league: str) -> bool:
    return "(PL" in league


def is_hardcore(league: str) -> bool:
    return league.startswith("HC ") or "Hardcore" in league


class MarketService:
    def __init__(self, store: MarketStore, feed: ExchangeFeed, catalog: Catalog, *,
                 backfill_hours: int = WINDOW_H, cfg: SignalConfig = SignalConfig(),
                 arb_cfg: ArbConfig = ArbConfig(), include_hardcore: bool = False,
                 clock=time.time):
        self._store, self._feed, self._catalog = store, feed, catalog
        self._backfill_hours = backfill_hours
        self._include_hardcore = include_hardcore
        self._listeners: list = []
        self._index: dict[str, dict[str, dict]] = {}
        self._cfg, self._arb_cfg, self._clock = cfg, arb_cfg, clock
        self._bars: dict[str, dict[str, list[Bar]]] = {}
        self._rates: dict[str, dict[int, Rates]] = {}
        self._last_sig: dict[str, dict[str, dict[str, dict]]] = {}
        self._signals: dict[str, list[dict]] = {}
        self._arb: dict[str, dict] = {}
        self._snapshots: dict[str, dict] = {}
        self._subs: set[asyncio.Queue] = set()
        self.last_hour: int = 0
        self.status: dict = {"state": "starting", "detail": "", "last_hour": 0,
                             "next_at": 0, "progress": None}

    # ------------------------------------------------------------------ pub/sub
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=64)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def subscribed(self, q: asyncio.Queue) -> bool:
        return q in self._subs

    def _publish(self, event: dict) -> None:
        for q in list(self._subs):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:      # a stalled client: drop it, it will reconnect
                self._subs.discard(q)

    def add_listener(self, callback) -> None:
        """Register `async callback(hour, startup)`: awaited once when start() finishes
        (startup=True, newest hour) and after every live hour (startup=False). For
        in-process consumers such as the Discord notifier; a failing listener is logged
        and never stops the feed loop."""
        self._listeners.append(callback)

    async def _notify(self, hour: int, startup: bool) -> None:
        for cb in self._listeners:
            try:
                await cb(hour, startup)
            except Exception:
                log.exception("market listener failed for hour %s", hour)

    def _set_status(self, state: str, detail: str = "", progress=None) -> None:
        self.status = {"state": state, "detail": detail, "last_hour": self.last_hour,
                       "next_at": (self.last_hour + 2 * HOUR + PUBLISH_LAG_S)
                       if self.last_hour else 0,
                       "progress": progress}
        self._publish({"type": "status", **self.status})

    # ------------------------------------------------------------------ reads
    def leagues(self) -> list[dict]:
        """Tracked leagues, busiest first."""
        rows = [{"name": lg, "items": len(snap["items"])}
                for lg, snap in self._snapshots.items()]
        return sorted(rows, key=lambda r: r["items"], reverse=True)

    def snapshot(self, league: str | None = None) -> dict | None:
        if league is None:
            ranked = self.leagues()
            league = ranked[0]["name"] if ranked else None
        return self._snapshots.get(league) if league else None

    def item_row(self, league: str, item: str) -> dict | None:
        """One item's row from the league's current snapshot."""
        return self._index.get(league, {}).get(item)

    def item_detail(self, league: str, item: str) -> dict | None:
        bars = self._bars.get(league, {}).get(item)
        if not bars:
            return None
        v = analyze(bars, self.last_hour, self._cfg)
        q = v.quote if v else 0
        return {
            "id": item, "name": self._catalog.name(item), "icon": self._catalog.icon(item),
            "category": self._catalog.category(item), "quote": CORE_SHORT[CORE[q]],
            "series": [{"t": b.hour, "p": b.px[q] or None, "v": b.pv[q], "ask": b.ask,
                        "bid": b.bid} for b in bars],
            "signals": [s for s in self._signals.get(league, []) if s["item"] == item],
        }

    # ------------------------------------------------------------------ ingest
    def _absorb(self, hour: int, by_league: dict[str, list[Market]]) -> dict[str, list[Market]]:
        """Price one fetched hour, persist it, fold it into memory. Returns the markets of
        the leagues that were kept (for the arbitrage scan)."""
        priced: dict[str, tuple[Rates, dict[str, Bar]]] = {}
        kept: dict[str, list[Market]] = {}
        for league, markets in by_league.items():
            if _is_private(league) or (is_hardcore(league) and not self._include_hardcore):
                continue
            hist = self._rates.get(league, {})
            prev = hist[max(hist)] if hist else None
            rates, bars = build_bars(markets, hour, prev)
            if rates is None or len(bars) < MIN_LEAGUE_BARS:
                continue                   # dead or near-dead league: not worth tracking
            priced[league] = (rates, bars)
            kept[league] = markets
        self._store.save_hour(hour, int(self._clock()), priced)
        cutoff = hour - (WINDOW_H + 8) * HOUR
        for league, (rates, bars) in priced.items():
            self._rates.setdefault(league, {})[hour] = rates
            items = self._bars.setdefault(league, {})
            for item, bar in bars.items():
                series = items.setdefault(item, [])
                series.append(bar)
                while series and series[0].hour < cutoff:
                    series.pop(0)
        self.last_hour = max(self.last_hour, hour)
        return kept

    def _scan_arb(self, league: str, hour: int, markets: list[Market]) -> None:
        rates = self._rates[league][hour]
        ref = {item: max(zip(bs[-1].pv, bs[-1].px))[1]
               for item, bs in self._bars[league].items() if bs and bs[-1].hour == hour}
        routes, noise = find_routes(markets, rates, ref, self._arb_cfg)
        previous = self._store.load_arb(league, hour - HOUR)
        routes = [{**r, "noise_pct": noise} for r in with_streaks(routes, previous)]
        self._store.save_arb(league, hour, routes)
        self._arb[league] = {"hour": hour, "noise_pct": noise, "routes": routes}

    def _views(self, league: str, hour: int) -> list[ItemView]:
        bars = self._bars.get(league, {})
        activity = market_activity(bars, hour)
        views = [v for v in (analyze(bs, hour, self._cfg, activity) for bs in bars.values())
                 if v is not None]
        rank_liquidity(views, self._cfg)
        return views

    def _detect(self, league: str, views: list[ItemView]) -> list[dict]:
        last = self._last_sig.setdefault(league, {})
        out: list[dict] = []
        for v in views:
            for s in detect(v, last.get(v.item, {}), self._cfg):
                last.setdefault(v.item, {})[s["family"]] = s
                out.append(s)
        return out

    def _decorate(self, s: dict) -> dict:
        return {**s, "name": self._catalog.name(s["item"]), "icon": self._catalog.icon(s["item"]),
                "quote": CORE_SHORT[CORE[s["quote"]]] if isinstance(s["quote"], int)
                else s["quote"]}

    def _build_snapshot(self, league: str, hour: int, views: list[ItemView]) -> None:
        rates = self._rates[league]
        now_r = rates[max(rates)]
        day_ago = rates.get(max(rates) - 24 * HOUR)
        cat = self._catalog
        items = [{
            "id": v.item, "name": cat.name(v.item), "icon": cat.icon(v.item),
            "cat": cat.category(v.item), "price": v.price,
            "quote": CORE_SHORT[CORE[v.quote]], "age": v.age_h,
            "c2h": v.chg_2h, "cday": v.chg_day, "cweek": v.chg_week,
            "vol": v.vol, "vol_med": v.vol_med, "volx": v.vol_x,
            "ask": v.ask, "askx": v.ask_x, "bid": v.bid, "liq": v.liq,
            "spark": [None if p is None else float(f"{p:.5g}") for p in v.spark],
        } for v in views]
        items.sort(key=lambda r: r["vol_med"], reverse=True)
        arb = self._arb.get(league) or {"hour": 0, "noise_pct": 0.0, "routes": []}
        routes = [{**r, "names": [cat.name(x) for x in r["path"]],
                   "icons": [cat.icon(x) for x in r["path"]]}
                  for r in (arb["routes"] if arb["hour"] == hour else [])]
        feed_from = hour - (SIGNAL_FEED_H - 1) * HOUR
        self._signals[league] = [s for s in self._signals.get(league, [])
                                 if s["hour"] >= feed_from]
        self._index[league] = {row["id"]: row for row in items}
        self._snapshots[league] = {
            "league": league, "hour": hour, "generated_at": int(self._clock()),
            "rates": {"ex_per_div": now_r.ex_per_div, "chaos_per_div": now_r.chaos_per_div,
                      "ex_per_div_day_ago": day_ago.ex_per_div if day_ago else None,
                      "chaos_per_div_day_ago": day_ago.chaos_per_div if day_ago else None},
            # The three currencies every price is quoted in, so the portal can show a coin
            # icon beside a number instead of spelling the unit out.
            "coins": {CORE_SHORT[c]: {"name": cat.name(c), "icon": cat.icon(c)} for c in CORE},
            "items": items,
            "signals": sorted(self._signals[league],
                              key=lambda s: (s["hour"], s["sev"], s["score"]), reverse=True),
            "arb": {"noise_pct": arb["noise_pct"] if arb["hour"] == hour else 0.0,
                    "routes": routes},
        }

    async def _ingest(self, hour: int, *, live: bool) -> bool:
        """Fetch + absorb one hour. False when GGG has not published it yet. `live` hours
        also get detection, arbitrage and fresh snapshots; backfill hours are just stored
        (arbitrage is still scanned for the most recent ones so streaks are meaningful)."""
        by_league = await self._feed.fetch_hour(hour)
        if by_league is None:
            return False
        kept = self._absorb(hour, by_league)
        if live or hour >= hour_floor(self._clock()) - 13 * HOUR:
            for league, markets in kept.items():
                self._scan_arb(league, hour, markets)
        if live:
            await self._analyze_hour(hour, list(kept))
            self._publish({"type": "digest", "hour": hour})
            await self._notify(hour, startup=False)
        return True

    async def _analyze_hour(self, hour: int, leagues: list[str]) -> None:
        for league in leagues:
            views = await asyncio.to_thread(self._views, league, hour)
            new = [self._decorate(s) for s in self._detect(league, views)]
            self._store.save_signals(league, hour, new)
            self._signals[league] = new + self._signals.get(league, [])
            self._build_snapshot(league, hour, views)

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        """Bring state up to the newest published hour. Safe to call on every boot: only
        hours missing from the store are fetched."""
        newest = hour_floor(self._clock()) - HOUR
        first = newest - (self._backfill_hours - 1) * HOUR
        self._bars = self._store.load_bars(first - 8 * HOUR)
        self._rates = self._store.load_rates(first - 8 * HOUR)
        if not self._include_hardcore:     # history stored before the softcore-only switch
            for league in [lg for lg in self._bars if is_hardcore(lg)]:
                del self._bars[league]
                self._rates.pop(league, None)
        have = self._store.ingested_hours(first)
        self.last_hour = max(have) if have else 0
        missing = [h for h in range(first, newest + HOUR, HOUR) if h not in have]
        if self._catalog.stale(self._clock()):
            self._set_status("backfilling", "loading item names")
            await self._catalog.refresh()
        for n, hour in enumerate(missing, 1):
            self._set_status("backfilling", f"history {n}/{len(missing)}",
                             progress=[n, len(missing)])
            try:
                if not await self._ingest(hour, live=False):
                    break                  # newest hour not out yet; the run loop gets it
            except FeedError as e:
                log.warning("backfill of %s failed: %s", hour, e)
            await asyncio.sleep(0.05)
        if missing:                        # bars arrived out of order vs. stored ones
            for items in self._bars.values():
                for series in items.values():
                    series.sort(key=lambda b: b.hour)
        if not self.last_hour:
            self._set_status("error", "no exchange history could be fetched")
            return
        await self._seed_arb()
        await self._replay_recent()
        self._set_status("live")
        await self._notify(self.last_hour, startup=True)

    async def _seed_arb(self, hours: int = 6) -> None:
        """Arbitrage needs the raw markets, which are not stored. If the newest hour has no
        stored scan (first run on an existing database), re-read the last few hours from
        the CDN so routes and their streaks are present from the first page load."""
        if any(self._store.load_arb(lg, self.last_hour) for lg in self._bars):
            return
        self._set_status("backfilling", "scanning arbitrage routes")
        for hour in range(self.last_hour - (hours - 1) * HOUR, self.last_hour + HOUR, HOUR):
            try:
                by_league = await self._feed.fetch_hour(hour)
            except FeedError as e:
                log.warning("arbitrage seed for %s failed: %s", hour, e)
                continue
            for league, markets in (by_league or {}).items():
                if hour in self._rates.get(league, {}) and league in self._bars:
                    self._scan_arb(league, hour, markets)

    async def _replay_recent(self) -> None:
        """Rebuild the signal feed for the last SIGNAL_FEED_H hours, oldest first, so
        re-arm state and the feed are right after a restart, then snapshot each league."""
        hours = list(range(self.last_hour - (SIGNAL_FEED_H - 1) * HOUR,
                           self.last_hour + HOUR, HOUR))
        leagues = [lg for lg, items in self._bars.items()
                   if sum(1 for bs in items.values()
                          if bs and bs[-1].hour == self.last_hour) >= MIN_LEAGUE_BARS]
        for league in leagues:
            self._last_sig[league] = {}
            self._signals[league] = []
            views: list[ItemView] = []
            for n, hour in enumerate(hours, 1):
                self._set_status("backfilling", f"analysing {league} {n}/{len(hours)}",
                                 progress=[n, len(hours)])
                views = await asyncio.to_thread(self._views, league, hour)
                new = [self._decorate(s) for s in self._detect(league, views)]
                self._store.save_signals(league, hour, new)
                self._signals[league] = new + self._signals[league]
            stored = self._store.load_arb(league, self.last_hour)
            if stored and league not in self._arb:
                stored.sort(key=lambda r: r.get("pool_div", 0.0), reverse=True)
                self._arb[league] = {"hour": self.last_hour, "routes": stored,
                                     "noise_pct": stored[0].get("noise_pct", 0.0)}
            if league in self._rates and views:
                self._build_snapshot(league, self.last_hour, views)
        self._publish({"type": "digest", "hour": self.last_hour})

    async def run(self) -> None:
        """Forever: wait for the next hour boundary, fetch, publish. Catches up on its own
        after downtime because the next hour to fetch is always last_hour + 1h."""
        await self.start()
        last_prune = 0.0
        misses = 0
        while True:
            if not self.last_hour:
                await asyncio.sleep(60)
                await self.start()
                continue
            target = self.last_hour + HOUR
            wait = target + HOUR + PUBLISH_LAG_S - self._clock()
            if wait > 0:
                self._set_status("live")
                await asyncio.sleep(min(wait, 300))
                continue
            try:
                ok = await self._ingest(target, live=True)
            except FeedError as e:
                misses += 1
                log.warning("hour %s: %s", target, e)
                self._set_status("retrying", "the exchange feed is not answering")
                await asyncio.sleep(min(15 * misses, 300))
                continue
            except Exception:
                log.exception("ingest of hour %s failed", target)
                misses += 1
                self._set_status("retrying", "internal error, see logs")
                await asyncio.sleep(min(30 * misses, 600))
                continue
            if not ok:
                misses += 1
                self._set_status("retrying", "waiting for GGG to publish the hour")
                await asyncio.sleep(5 if misses < 24 else 60)
                continue
            misses = 0
            self._set_status("live")
            if self._clock() - last_prune > 86400:
                last_prune = self._clock()
                self._store.prune(self.last_hour - KEEP_DAYS * 24 * HOUR)
                if self._catalog.stale(self._clock()):
                    await self._catalog.refresh()
