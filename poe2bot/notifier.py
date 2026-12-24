"""Delivers the market to Discord: one post per market hour (silent unless a ping is
warranted), one pinned summary that is edited in place, and a notice when GGG's feed
goes quiet.

MarketService calls `on_hour` from its feed loop; that only queues the hour, so a slow or
disconnected Discord can never hold up ingestion or the portal. `run` does the talking.
"""
from __future__ import annotations
import asyncio
import io
import logging
import time
import aiohttp
import discord
from .cards import hourly_post, link_view, portal_link, summary_embed
from .market.feed import HOUR, hour_floor
from .market.service import MarketService
from .prefs import Prefs

log = logging.getLogger("poe2bot.notifier")

TICK_S = 300
STALE_AFTER_S = 45 * 60          # past the expected publish time before we say so


def active_league(service: MarketService, prefs: Prefs) -> str | None:
    """The league Discord talks about: the one chosen with /setup while it is still
    tracked, otherwise the busiest."""
    names = [lg["name"] for lg in service.leagues()]
    if prefs.league in names:
        return prefs.league
    return names[0] if names else None


class Notifier:
    def __init__(self, bot: discord.Client, service: MarketService, prefs: Prefs, *,
                 portal_url: str | None = None, dead_man_url: str | None = None,
                 session: aiohttp.ClientSession | None = None, clock=time.time,
                 renderer=None):
        self._bot, self._service, self._prefs = bot, service, prefs
        self._portal_url, self._dead_man_url = portal_url, dead_man_url
        self._session, self._clock = session, clock
        self._renderer = renderer        # draws the messages as pictures; None = text tables
        self._queue: asyncio.Queue[tuple[int, bool]] = asyncio.Queue()
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ plumbing
    async def on_hour(self, hour: int, startup: bool) -> None:
        """MarketService listener: never blocks."""
        self._queue.put_nowait((hour, startup))

    async def run(self) -> None:
        while True:
            try:
                hour, _startup = await asyncio.wait_for(self._queue.get(), TICK_S)
            except asyncio.TimeoutError:
                hour = None
            try:
                await self._ready()
                if hour is None:
                    await self.tick()
                else:
                    await self.handle_hour(hour)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("notifier step failed")

    async def _ready(self) -> None:
        while True:
            try:
                await self._bot.wait_until_ready()
                return
            except RuntimeError:               # the bot has not begun logging in yet
                await asyncio.sleep(1)

    async def _channel(self):
        channel_id = self._prefs.channel_id
        if not channel_id:
            return None
        channel = self._bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self._bot.fetch_channel(channel_id)
            except discord.DiscordException as e:
                log.warning("alert channel %s is not reachable: %s", channel_id, e)
                return None
        return channel

    def _snapshot(self) -> dict | None:
        league = active_league(self._service, self._prefs)
        return self._service.snapshot(league) if league else None

    # ------------------------------------------------------------------ hourly post
    async def handle_hour(self, hour: int) -> None:
        async with self._lock:
            channel = await self._channel()
            if channel is None:
                return
            await self._remove_legacy_messages()
            snap = self._snapshot()
            if snap is None:
                return
            if self._prefs.feed_stale_since:
                self._prefs.feed_stale_since = 0
                await channel.send(f"✅ GGG's exchange feed is back. Data is current through "
                                   f"<t:{snap['hour'] + HOUR}:t>.", silent=True)
            if snap["hour"] == hour and hour > self._prefs.last_posted_hour:
                # Only the newest completed hour is news. After downtime the service works
                # through the backlog; those hours are recorded, not announced.
                if hour >= hour_floor(self._clock()) - HOUR:
                    await self._post_hour(channel, snap, hour)
                self._prefs.last_posted_hour = hour
            await self._refresh_summary(channel, snap)

    async def _picture(self, name: str, draw) -> discord.File | None:
        """The rendered picture for a message, or None to fall back to the text tables."""
        if self._renderer is None:
            return None
        try:
            png = await draw()
        except Exception:
            log.warning("could not draw %s; sending the text version", name, exc_info=True)
            return None
        return discord.File(io.BytesIO(png), filename=name) if png else None

    async def _post_hour(self, channel, snap: dict, hour: int) -> None:
        if hourly_post(snap, hour) is None:
            return
        file = await self._picture(f"hour-{hour}.png", lambda: self._renderer.hourly(snap, hour))
        post = hourly_post(snap, hour, portal_url=self._portal_url,
                           ping_pct=self._prefs.ping_pct,
                           picture=file.filename if file else None)
        role = self._prefs.ping_role_id
        loud = bool(role and post.big)
        kwargs: dict = {"embed": post.embed, "silent": not loud}
        if file is not None:
            kwargs["file"] = file
        view = link_view("Open portal", portal_link(self._portal_url, snap["league"]))
        if view is not None:
            kwargs["view"] = view
        if loud:
            kwargs["content"] = f"<@&{role}> {post.headline()}"[:2000]
            kwargs["allowed_mentions"] = discord.AllowedMentions(
                everyone=False, users=False, roles=[discord.Object(id=role)])
        await channel.send(**kwargs)

    # ------------------------------------------------------------------ pinned summary
    async def refresh_summary(self) -> None:
        """Re-render the pinned summary now (after /setup changes the channel or league)."""
        async with self._lock:
            channel, snap = await self._channel(), self._snapshot()
            if channel is not None and snap is not None:
                await self._refresh_summary(channel, snap)

    async def _refresh_summary(self, channel, snap: dict) -> None:
        # A new file name each hour, or Discord clients keep showing the cached picture.
        file = await self._picture(f"summary-{snap['hour']}.png",
                                   lambda: self._renderer.summary(snap))
        embed = summary_embed(snap, self._service.status, portal_url=self._portal_url,
                              stale=bool(self._prefs.feed_stale_since),
                              picture=file.filename if file else None)
        view = link_view("Open portal", portal_link(self._portal_url, snap["league"]))
        anchor = self._prefs.summary_anchor
        if anchor and anchor[0] == channel.id:
            try:
                # `attachments` replaces whatever picture the message carried before.
                await channel.get_partial_message(anchor[1]).edit(
                    embed=embed, view=view, attachments=[file] if file else [])
                return
            except discord.NotFound:
                pass                               # someone deleted it: post a new one
        elif anchor:
            await self._delete(*anchor)            # the channel changed: take the old one down
        kwargs = {"embed": embed, "silent": True}
        if file is not None:
            kwargs["file"] = file
        if view is not None:
            kwargs["view"] = view
        message = await channel.send(**kwargs)
        self._prefs.summary_anchor = (channel.id, message.id)
        try:
            await message.pin()
        except discord.HTTPException as e:
            log.info("summary posted but not pinned (needs Manage Messages): %s", e)

    async def _delete(self, channel_id: int, message_id: int) -> None:
        try:
            channel = self._bot.get_channel(channel_id) \
                or await self._bot.fetch_channel(channel_id)
            await channel.get_partial_message(message_id).delete()
        except (discord.DiscordException, AttributeError):
            pass                                   # gone, not ours to reach, or not a text channel

    async def _remove_legacy_messages(self) -> None:
        """Take down the four pinned dashboard messages of the pre-overhaul bot; they would
        otherwise sit there frozen. The bot only ever deletes its own messages here."""
        legacy = self._prefs.legacy_messages
        if not legacy:
            return
        self._prefs.legacy_messages = []           # one attempt; never let this block posting
        for channel_id, message_id in legacy:
            await self._delete(channel_id, message_id)
        log.info("removed %d old dashboard message(s)", len(legacy))

    # ------------------------------------------------------------------ health
    def feed_is_late(self) -> bool:
        status = self._service.status
        if status.get("state") not in ("live", "retrying"):
            return False                           # still loading history: not the feed's fault
        next_at = status.get("next_at") or 0
        return bool(next_at) and self._clock() - next_at > STALE_AFTER_S

    async def tick(self) -> None:
        """Every few minutes: say so once if the feed has gone quiet, and tell the
        dead-man monitor we are alive while everything is healthy."""
        if self.feed_is_late():
            if not self._prefs.feed_stale_since:
                async with self._lock:
                    channel, snap = await self._channel(), self._snapshot()
                    if channel is None or snap is None:
                        return
                    self._prefs.feed_stale_since = int(self._clock())
                    await channel.send(
                        f"⚠️ GGG's exchange feed is late: nothing new since "
                        f"<t:{snap['hour'] + HOUR}:t>. Alerts pause until it returns; "
                        f"your settings are fine.", silent=True)
                    await self._refresh_summary(channel, snap)
            return
        if self._service.status.get("state") == "live":
            await self._ping_dead_man()

    async def _ping_dead_man(self) -> None:
        if not self._dead_man_url or self._session is None:
            return
        try:
            async with self._session.get(self._dead_man_url,
                                         timeout=aiohttp.ClientTimeout(total=15)):
                pass
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            log.info("dead-man ping failed: %s", e)
