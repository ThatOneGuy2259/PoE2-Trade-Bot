"""One process: the market core, the Discord bot and the web portal.

    python -m poe2bot.main             run everything (needs DISCORD_TOKEN)
    python -m poe2bot.main --preview   no Discord: load the market and print what the bot
                                       would post for the newest hour
    python -m poe2bot.portal           market core and portal only
"""
from __future__ import annotations
import asyncio
import logging
import os
import sys
from collections.abc import Mapping
import aiohttp
from .bot import build_bot
from .cards import hourly_post, summary_embed
from .config import Settings, user_agent
from .lootfilter.client import PoeFilterClient
from .lootfilter.pricing import FilterPrices
from .market.catalog import Catalog
from .market.feed import ExchangeFeed
from .market.service import MarketService
from .market.store import MarketStore
from .notifier import Notifier, active_league
from .prefs import Prefs, migrate_legacy
from .render import IconCache, Renderer
from .sources.poe2scout import Poe2ScoutClient
from .web.server import PortalConfig, start_portal

log = logging.getLogger("poe2bot.main")


async def amain(env: Mapping[str, str]) -> None:
    settings = Settings.from_env(env)
    store = MarketStore(settings.market_db_path)
    prefs = Prefs(store)
    migrate_legacy(prefs, settings.legacy_db_path, settings.alert_channel_id)
    session = aiohttp.ClientSession()
    runner = None
    bot = None
    try:
        ua = settings.user_agent
        service = MarketService(store, ExchangeFeed(session, ua), Catalog(store, session, ua),
                                backfill_hours=settings.backfill_hours,
                                include_hardcore=settings.include_hardcore)
        bot = build_bot(service, prefs, settings,
                        filter_client=PoeFilterClient(session, ua),
                        filter_prices=FilterPrices(Poe2ScoutClient(session, ua)))
        icons = IconCache(session, ua, os.path.join(
            os.path.dirname(os.path.abspath(settings.market_db_path)), "icons"))
        notifier = Notifier(bot, service, prefs, portal_url=settings.portal_url,
                            dead_man_url=settings.dead_man_url, session=session,
                            renderer=Renderer(icons))
        bot.notifier = notifier
        service.add_listener(notifier.on_hour)
        if settings.portal_enabled:
            runner = await start_portal(
                service, settings.portal_host, settings.portal_port,
                PortalConfig(trusted_hops=settings.portal_trusted_hops,
                             rate_per_min=settings.portal_rate_per_min))
            log.info("portal listening on http://%s:%s", settings.portal_host,
                     settings.portal_port)
        # The three loops live and die together: if one stops, the process exits and the
        # container's restart policy brings all of it back.
        tasks = [asyncio.create_task(service.run(), name="market"),
                 asyncio.create_task(notifier.run(), name="notifier"),
                 asyncio.create_task(bot.start(settings.discord_token), name="discord")]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                log.error("%s loop stopped", task.get_name())
                task.result()                      # re-raise whatever ended it
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        if bot is not None and not bot.is_closed():
            await bot.close()
        if runner is not None:
            await runner.cleanup()
        await session.close()
        store.close()


def _print_embed(embed) -> None:
    data = embed.to_dict()
    print(f"# {data.get('title', '')}")
    print(data.get("description", ""))
    for f in data.get("fields", []):
        print(f"\n[{f['name']}]\n{f['value']}")
    if data.get("footer"):
        print(f"\n({data['footer']['text']})")


async def preview(env: Mapping[str, str]) -> None:
    """Dry run without Discord credentials: bring the market up to date and print the
    hourly post and the pinned summary as they would be sent."""
    store = MarketStore(env.get("MARKET_DB_PATH", "./market.db"))
    try:
        async with aiohttp.ClientSession() as session:
            ua = user_agent(env)
            service = MarketService(store, ExchangeFeed(session, ua),
                                    Catalog(store, session, ua),
                                    backfill_hours=int(env.get("BACKFILL_HOURS", "200")))
            await service.start()
            league = active_league(service, Prefs(store))
            snap = service.snapshot(league) if league else None
            if snap is None:
                print(f"No market data: {service.status}")
                return
            url = (env.get("PORTAL_URL") or "").rstrip("/") or None
            post = hourly_post(snap, snap["hour"], portal_url=url)
            print("=== hourly post ===")
            if post is None:
                print("(nothing worth posting this hour)")
            else:
                _print_embed(post.embed)
                if post.big:
                    print(f"\nping headline: {post.headline()}")
            print("\n=== pinned summary ===")
            _print_embed(summary_embed(snap, service.status, portal_url=url))
    finally:
        store.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        if "--preview" in sys.argv:
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(encoding="utf-8")
            asyncio.run(preview(os.environ))
        else:
            asyncio.run(amain(os.environ))
    except KeyboardInterrupt:
        pass
