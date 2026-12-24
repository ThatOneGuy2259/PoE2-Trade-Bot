"""Run the market core and the web portal on their own (no Discord token needed).

    python -m poe2bot.portal

Environment:
  PORTAL_HOST             interface to bind (default 127.0.0.1; 0.0.0.0 inside Docker)
  PORTAL_PORT             default 8787
  PORTAL_TRUSTED_PROXIES  reverse proxies in front (default 0); see DEPLOY.md
  MARKET_DB_PATH          default ./market.db
  BACKFILL_HOURS          history fetched on first start (default 200, about 2 minutes)
  INCLUDE_HARDCORE        1 to track hardcore leagues too (default: softcore only)
  POE2BOT_UA              User-Agent sent to GGG and poe2scout; put a contact address in it
"""
from __future__ import annotations
import asyncio
import logging
import os
from collections.abc import Mapping
import aiohttp
from .config import _flag, user_agent
from .market.catalog import Catalog
from .market.feed import ExchangeFeed
from .market.service import MarketService
from .market.signals import WINDOW_H
from .market.store import MarketStore
from .web.server import PortalConfig, start_portal

log = logging.getLogger("poe2bot.portal")


async def amain(env: Mapping[str, str]) -> None:
    host = env.get("PORTAL_HOST", "127.0.0.1")
    port = int(env.get("PORTAL_PORT", "8787"))
    store = MarketStore(env.get("MARKET_DB_PATH", "./market.db"))
    async with aiohttp.ClientSession() as session:
        ua = user_agent(env)
        service = MarketService(
            store, ExchangeFeed(session, ua), Catalog(store, session, ua),
            backfill_hours=int(env.get("BACKFILL_HOURS", str(WINDOW_H))),
            include_hardcore=_flag(env, "INCLUDE_HARDCORE", False))
        runner = await start_portal(service, host, port, PortalConfig(
            trusted_hops=int(env.get("PORTAL_TRUSTED_PROXIES", "0")),
            rate_per_min=int(env.get("PORTAL_RATE_PER_MIN", "120"))))
        log.info("portal listening on http://%s:%s", host, port)
        try:
            await service.run()
        finally:
            await runner.cleanup()
            store.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(amain(os.environ))
    except KeyboardInterrupt:
        pass
