"""Slash commands. The market commands are thin: they read the current MarketService
snapshot and hand it to a builder in cards.py. The loot-filter commands are unchanged from
the pre-overhaul bot apart from where their prices come from."""
from __future__ import annotations
import io
import logging
import re
from typing import Literal
import discord
from discord import app_commands
from discord.ext import commands
from .cards import (about_embed, arb_embed, divine_embed, link_view, movers_embed,
                    portal_link, price_embed)
from .lootfilter.assets import load_donor_text
from .lootfilter.client import DEFAULT_FILTER_ID, FilterFetchError
from .lootfilter.package import SOUNDS_ZIP_NAME, output_filename, sounds_zip_bytes
from .lootfilter.pricing import PriceFetchError
from .lootfilter.transplant import transplant
from .lootfilter.unhide import UnhideResult, compose_filter
from .market.feed import HOUR
from .market.pricing import DIV
from .market.service import MarketService
from .notifier import active_league
from .prefs import PING_PCT_RANGE, Prefs

log = logging.getLogger("poe2bot.bot")
CHOICES = 25                     # Discord's cap on autocomplete results


def sync_target_guilds(guild_id: int | None, joined_guild_ids: list[int]) -> list[int]:
    """Which guilds get instant slash-command sync: the explicit DISCORD_GUILD_ID if set,
    else every guild the bot has joined (auto, no config). Empty -> caller does a global
    sync (the ~1h-propagation default)."""
    if guild_id:
        return [guild_id]
    return list(joined_guild_ids)


async def sync_commands(tree, joined_guild_ids: list[int], guild_id: int | None) -> dict:
    """Push slash commands so they appear instantly.

    Per target guild: copy the globals into the guild and sync (instant). The global copies
    are cleared ONLY if at least one guild synced — otherwise a wrong/inaccessible guild id
    would both fail to sync AND strand the bot with no commands. With no targets at all, fall
    back to a global sync. Returns {"mode", "synced", "failed"} for logging/tests."""
    targets = sync_target_guilds(guild_id, joined_guild_ids)
    if not targets:
        await tree.sync()
        return {"mode": "global", "synced": [], "failed": []}
    synced: list[int] = []
    failed: list[int] = []
    for gid in targets:
        try:
            tree.copy_global_to(guild=discord.Object(id=gid))
            await tree.sync(guild=discord.Object(id=gid))
            synced.append(gid)
        except discord.HTTPException as e:
            failed.append(gid)
            log.warning("slash-command sync to guild %s failed: %s", gid, e)
    if synced:
        tree.clear_commands(guild=None)   # drop global copies so commands don't show twice
        await tree.sync()
    else:
        log.warning("all guild syncs failed (%s); leaving global commands intact", failed)
    return {"mode": "guild", "synced": synced, "failed": failed}


# ------------------------------------------------------------------ market helpers
def item_choices(snap: dict | None, current: str, limit: int = CHOICES) -> list[tuple[str, str]]:
    """(label, item id) autocomplete rows: names starting with the text first, then names
    containing it, busiest markets first within each."""
    if not snap:
        return []
    q = current.strip().lower()
    rows = snap["items"]                              # already busiest first
    starts = [r for r in rows if r["name"].lower().startswith(q)]
    contains = [r for r in rows if q in r["name"].lower() and r not in starts] if q else []
    found = [(r["name"][:100], r["id"]) for r in starts + contains if len(r["id"]) <= 100]
    if q in "divine orb":                             # the unit itself has no market row
        found.insert(0, ("Divine Orb", DIV))
    return found[:limit]


def is_divine(text: str) -> bool:
    return text == DIV or text.strip().lower() in ("divine orb", "divine", "div")


def resolve_item(snap: dict, text: str) -> dict | None:
    """The row a /price argument means: a picked id, an exact name, or the busiest match."""
    text = text.strip()
    for row in snap["items"]:
        if row["id"] == text:
            return row
    low = text.lower()
    for row in snap["items"]:
        if row["name"].lower() == low:
            return row
    hits = item_choices(snap, text, 1)
    return next((r for r in snap["items"] if hits and r["id"] == hits[0][1]), None)


def setup_text(service: MarketService, prefs: Prefs, portal_url: str | None) -> str:
    league = active_league(service, prefs)
    tracked = ", ".join(lg["name"] for lg in service.leagues()) or "none yet"
    channel = f"<#{prefs.channel_id}>" if prefs.channel_id else "not set, run `/setup channel:`"
    if prefs.ping_role_id:
        pings = (f"<@&{prefs.ping_role_id}> is pinged when a deep-market item moves "
                 f"{prefs.ping_pct:g}% or more")
    else:
        pings = "off. Hourly posts arrive silently"
    return (f"**Channel:** {channel}\n"
            f"**League:** {league or 'waiting for data'} (tracked: {tracked})\n"
            f"**Pings:** {pings}\n"
            f"**Portal:** {portal_url or 'no public address configured'}")


def status_text(service: MarketService, prefs: Prefs, portal_url: str | None, *,
                late: bool = False) -> str:
    st = service.status
    if st["state"] == "live" and st["last_hour"] and not late:
        feed = (f"🟢 live · data through <t:{st['last_hour'] + HOUR}:t> · "
                f"next update <t:{st['next_at']}:R>")
    elif st["state"] == "live":
        feed = f"⚠️ GGG's feed is late · last data <t:{st['last_hour'] + HOUR}:R>"
    elif st["state"] == "backfilling":
        feed = f"⏳ catching up on history ({st['detail']})"
    else:
        feed = f"⚠️ {st['state']}: {st['detail'] or 'no detail'}"
    return f"**Feed:** {feed}\n" + setup_text(service, prefs, portal_url)


_FILTER_ID_RE = re.compile(r"[A-Za-z0-9]{1,32}")


def _valid_filter_id(filter_id: str) -> bool:
    """pathofexile2.com filter ids are short alphanumeric slugs. Reject anything
    else so the f-string URL can't be abused for path/query injection."""
    return re.fullmatch(_FILTER_ID_RE, filter_id) is not None


def to_goatfilter_embed(pf, result) -> discord.Embed:
    total = len(result.applied) + len(result.unmatched)
    desc = (f"Source: **{pf.owner}** · v{pf.version} · updated {pf.last_updated}\n"
            f"Sounds applied: **{len(result.applied)}/{total}**")
    if not result.applied:
        desc += "\n⚠️ No sounds matched — is this a NeverSink-based filter?"
    e = discord.Embed(title=f"{pf.name} + Goat sounds", description=desc)
    if result.unmatched:
        e.add_field(name="Not applied (no matching block)",
                    value="\n".join(result.unmatched)[:1024], inline=False)
    return e


def _valid_min_chaos(v: float) -> bool:
    return 0.01 <= v <= 100000


def _chaos_str(c: float) -> str:
    return f"{c:g}c"


def to_price_embed(pf, prices: UnhideResult, sounds, league: str, min_chaos: float,
                   failed_categories: int) -> discord.Embed:
    desc = (f"Source: **{pf.owner}** · v{pf.version} · league **{league}** · "
            f"threshold **{_chaos_str(min_chaos)}**")
    if sounds is not None:
        total = len(sounds.applied) + len(sounds.unmatched)
        desc += f"\nGoat sounds applied: **{len(sounds.applied)}/{total}**"
    if not prices.added:
        desc += (f"\nNothing hidden was worth ≥ {_chaos_str(min_chaos)} — "
                 f"filter unchanged apart from sounds.")
    if failed_categories:
        desc += f"\n⚠️ prices unavailable for {failed_categories} categories"
    e = discord.Embed(title=f"{pf.name} + price un-hides", description=desc)
    lines = [f"{i.basetype} (via {i.via}) — {_chaos_str(round(i.chaos, 1))}" if i.via
             else f"{i.basetype} — {_chaos_str(round(i.chaos, 1))}" for i in prices.added]

    # Cap any single line to ~950 chars with trailing ellipsis
    LINE_MAX = 950
    capped_lines = []
    for ln in lines:
        if len(ln) > LINE_MAX:
            capped_lines.append(ln[:LINE_MAX] + "…")
        else:
            capped_lines.append(ln)

    # Pack lines into fields, reserving headroom for overflow marker
    fields, cur = [], ""
    for i, ln in enumerate(capped_lines):
        # When accumulating would exceed field limit, or we're on last field and next won't fit
        would_exceed = len(cur) + len(ln) + 1 > 990 if cur else len(ln) > 990
        if would_exceed:
            if len(fields) == 2:  # last allowed field -> append overflow marker and stop
                unrendered = len(capped_lines) - i
                if unrendered > 0:
                    cur += f"\n…and {unrendered} more (see filter)"
                break
            if cur:
                fields.append(cur)
            cur = ln
        else:
            cur = f"{cur}\n{ln}" if cur else ln

    if cur:
        fields.append(cur)

    for i, val in enumerate(fields):
        e.add_field(name="Un-hidden items" if i == 0 else "…continued",
                    value=val[:1024], inline=False)
    e.set_footer(text='Tip: enable "apply item filter to Ritual rewards" in the game options.')
    return e


def build_bot(service: MarketService, prefs: Prefs, settings=None, *,
              filter_client=None, filter_prices=None) -> commands.Bot:
    """The bot and its commands. `bot.notifier` is attached by main once it exists."""
    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents,
                       allowed_mentions=discord.AllowedMentions.none())
    bot.notifier = None
    portal_url = getattr(settings, "portal_url", None)

    def current_snapshot() -> dict | None:
        league = active_league(service, prefs)
        return service.snapshot(league) if league else None

    async def need_snapshot(interaction: discord.Interaction) -> dict | None:
        snap = current_snapshot()
        if snap is None:
            await interaction.response.send_message(
                "⏳ Still loading market history. Try again in a couple of minutes.",
                ephemeral=True)
        return snap

    @bot.event
    async def on_ready():
        # Sync once per process: on_ready re-fires on reconnect, and the sync endpoints are
        # heavily rate limited. Guild-scoped sync is instant; global takes up to an hour.
        if not getattr(bot, "_commands_synced", False):
            bot._commands_synced = True
            try:
                result = await sync_commands(bot.tree, [g.id for g in bot.guilds],
                                             getattr(settings, "discord_guild_id", None))
                log.info("slash-command sync: %s", result)
            except discord.HTTPException as e:
                log.warning("command sync failed: %s", e)

    # ---- market ----
    async def _item_autocomplete(interaction: discord.Interaction, current: str):
        return [app_commands.Choice(name=name, value=value)
                for name, value in item_choices(current_snapshot(), current)]

    @bot.tree.command(name="price", description="Price, recent change and market depth of one item")
    @app_commands.describe(item="Start typing a name")
    @app_commands.autocomplete(item=_item_autocomplete)
    async def price_cmd(interaction: discord.Interaction, item: str):
        snap = await need_snapshot(interaction)
        if snap is None:
            return
        if is_divine(item):
            await interaction.response.send_message(
                embed=divine_embed(snap, portal_url=portal_url))
            return
        row = resolve_item(snap, item)
        if row is None:
            await interaction.response.send_message(
                "No exchange-traded item matches that. Pick one from the suggestions.",
                ephemeral=True)
            return
        detail = service.item_detail(snap["league"], row["id"]) or {"signals": []}
        url = portal_link(portal_url, snap["league"], row["id"])
        kwargs = {"embed": price_embed(snap, row, detail["signals"], portal_url=portal_url)}
        view = link_view("Chart on the portal", url)
        if view is not None:
            kwargs["view"] = view
        await interaction.response.send_message(**kwargs)

    @bot.tree.command(name="movers", description="Biggest price changes right now")
    @app_commands.describe(window="Measured over (default 24h)",
                           markets="Which markets to include (default deep and medium)")
    async def movers_cmd(interaction: discord.Interaction,
                         window: Literal["2h", "24h", "7d"] = "24h",
                         markets: Literal["deep", "busy", "all"] = "busy"):
        snap = await need_snapshot(interaction)
        if snap is not None:
            await interaction.response.send_message(embed=movers_embed(snap, window, markets))

    @bot.tree.command(name="arb", description="Three-trade exchange loops that ended ahead last hour")
    async def arb_cmd(interaction: discord.Interaction):
        snap = await need_snapshot(interaction)
        if snap is None:
            return
        kwargs = {"embed": arb_embed(snap)}
        view = link_view("All routes on the portal", portal_link(portal_url, snap["league"]))
        if view is not None:
            kwargs["view"] = view
        await interaction.response.send_message(**kwargs)

    @bot.tree.command(name="status", description="Feed health and current settings")
    async def status_cmd(interaction: discord.Interaction):
        late = bool(bot.notifier and bot.notifier.feed_is_late())
        await interaction.response.send_message(
            status_text(service, prefs, portal_url, late=late), ephemeral=True)

    @bot.tree.command(name="about", description="Where the prices come from and what triggers a post")
    async def about_cmd(interaction: discord.Interaction):
        await interaction.response.send_message(embed=about_embed(portal_url), ephemeral=True)

    async def _league_autocomplete(interaction: discord.Interaction, current: str):
        names = [lg["name"] for lg in service.leagues()]
        return [app_commands.Choice(name=n[:100], value=n[:100])
                for n in names if current.lower() in n.lower()][:CHOICES]

    @bot.tree.command(name="setup", description="Choose the channel, league and pings (no options: show settings)")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    @app_commands.describe(
        channel="Where the hourly post and the pinned summary go",
        league="Which league to report on",
        ping_role="Role to mention on big deep-market moves",
        ping_percent="How big a move earns a ping (default 25)",
        stop_pings="Turn pings off; hourly posts stay, silently")
    @app_commands.autocomplete(league=_league_autocomplete)
    async def setup_cmd(interaction: discord.Interaction,
                        channel: discord.TextChannel | None = None,
                        league: str | None = None,
                        ping_role: discord.Role | None = None,
                        ping_percent: app_commands.Range[float, PING_PCT_RANGE[0],
                                                         PING_PCT_RANGE[1]] | None = None,
                        stop_pings: bool = False):
        notes: list[str] = []
        if league is not None and league not in [lg["name"] for lg in service.leagues()]:
            await interaction.response.send_message(
                "⚠️ That league isn't tracked. Pick one from the suggestions.", ephemeral=True)
            return
        me = interaction.guild.me if interaction.guild else None
        if channel is not None:
            perms = channel.permissions_for(me) if me else None
            if perms and not (perms.view_channel and perms.send_messages and perms.embed_links):
                await interaction.response.send_message(
                    f"⚠️ I need View Channel, Send Messages and Embed Links in "
                    f"{channel.mention} first.", ephemeral=True)
                return
            if perms and not perms.manage_messages:
                notes.append("I can't pin the summary there without Manage Messages; "
                             "it will be posted unpinned.")
            prefs.channel_id = channel.id
        if league is not None:
            prefs.league = league
        if ping_percent is not None:
            prefs.ping_pct = float(ping_percent)
        if stop_pings:
            prefs.ping_role_id = None
        elif ping_role is not None:
            if ping_role.is_default():
                await interaction.response.send_message(
                    "⚠️ Pick a dedicated role, not @everyone.", ephemeral=True)
                return
            target = channel or (interaction.guild.get_channel(prefs.channel_id)
                                 if interaction.guild and prefs.channel_id else None)
            can_mention = ping_role.mentionable or bool(
                target and me and target.permissions_for(me).mention_everyone)
            if not can_mention:
                notes.append(f"{ping_role.mention} isn't mentionable, so the ping would not "
                             f"notify anyone. Allow mentions on the role or give me "
                             f"Mention Everyone.")
            prefs.ping_role_id = ping_role.id
        await interaction.response.send_message(
            "\n".join([setup_text(service, prefs, portal_url), *(f"⚠️ {n}" for n in notes)]),
            ephemeral=True)
        if bot.notifier and (channel is not None or league is not None):
            try:
                await bot.notifier.refresh_summary()
            except discord.HTTPException as e:
                log.warning("summary refresh after /setup failed: %s", e)

    # ---- loot filters ----
    @bot.tree.command(name="filter-fub-meme",
                      description="Fetch a public PoE2 filter and add the Goat alert sounds")
    @app_commands.describe(filter_id="pathofexile2.com filter id (default: fubgun Uber-Strict)")
    async def filter_fub_meme_cmd(interaction: discord.Interaction,
                             filter_id: str = DEFAULT_FILTER_ID):
        if filter_client is None:
            await interaction.response.send_message(
                "⚠️ Filter fetching isn't wired in this process.", ephemeral=True)
            return
        if not _valid_filter_id(filter_id):
            await interaction.response.send_message(
                "⚠️ That doesn't look like a pathofexile2.com filter id.", ephemeral=True)
            return
        await interaction.response.defer()   # fetch takes seconds; 3s ack limit
        try:
            pf = await filter_client.get_filter(filter_id)
            result = transplant(pf.text, load_donor_text())
        except FilterFetchError as e:
            # Note: ephemeral is ignored by Discord on followups after a public
            # defer (see spec's Error-handling section) — this renders in-channel.
            await interaction.followup.send(f"⚠️ {e}")
            return
        except OSError as e:   # donor assets missing/unreadable — misconfig, not a crash
            log.warning("/filter-fub-meme donor assets unavailable: %s", e)
            await interaction.followup.send(
                "⚠️ Donor sound assets are missing on the bot host.")
            return
        files = [
            discord.File(io.BytesIO(result.text.encode("utf-8")),
                         filename=output_filename(pf.name)),
        ]
        embed = to_goatfilter_embed(pf, result)
        embed.description = (embed.description or "") + (
            "\n🔊 sounds are a one-time install — run /filter-sounds to get them")
        await interaction.followup.send(embed=embed, files=files)

    async def _price_filter_core(interaction: discord.Interaction, filter_id: str,
                                 min_chaos: float, with_sounds: bool, fresh: bool):
        if filter_client is None or filter_prices is None:
            await interaction.response.send_message(
                "⚠️ Filter/price fetching isn't wired in this process.", ephemeral=True)
            return
        if not _valid_filter_id(filter_id):
            await interaction.response.send_message(
                "⚠️ That doesn't look like a pathofexile2.com filter id.", ephemeral=True)
            return
        if not _valid_min_chaos(min_chaos):
            await interaction.response.send_message(
                "⚠️ min_chaos must be between 0.01 and 100000.", ephemeral=True)
            return
        await interaction.response.defer()   # public: the files are the deliverable
        try:
            pf = await filter_client.get_filter(filter_id)
        except FilterFetchError as e:
            await interaction.followup.send(f"⚠️ {e}")
            return
        donor = None
        if with_sounds:
            try:
                donor = load_donor_text()
            except OSError as e:
                log.warning("price command donor assets unavailable: %s", e)
                await interaction.followup.send("⚠️ Donor sound assets are missing on the bot host.")
                return
        try:
            league, items, failed = await filter_prices.get(current_snapshot(), fresh=fresh)
        except PriceFetchError as e:
            if not with_sounds:
                await interaction.followup.send(f"⚠️ {e} — nothing to deliver.")
                return
            # meme variant still delivers the sound-only filter, loudly flagged
            text, sounds, prices = compose_filter(pf.text, donor, [], min_chaos)
            embed = to_price_embed(pf, prices, sounds, "?", min_chaos, failed_categories=0)
            embed.description = f"⚠️ {e} — price un-hides skipped.\n" + (embed.description or "")
            embed.description += "\n🔊 sounds are a one-time install — run /filter-sounds to get them"
            await interaction.followup.send(embed=embed, files=[
                discord.File(io.BytesIO(text.encode("utf-8")),
                             filename=output_filename(pf.name, "PriceMeme"))])
            return
        text, sounds, prices = compose_filter(pf.text, donor, items, min_chaos)
        suffix = "PriceMeme" if with_sounds else "Price"
        files = [discord.File(io.BytesIO(text.encode("utf-8")),
                              filename=output_filename(pf.name, suffix))]
        embed = to_price_embed(pf, prices, sounds, league, min_chaos, failed)
        if with_sounds:
            embed.description = (embed.description or "") + (
                "\n🔊 sounds are a one-time install — run /filter-sounds to get them")
        await interaction.followup.send(embed=embed, files=files)

    @bot.tree.command(name="filter-price-meme",
                      description="Fubgun filter + Goat sounds + un-hide items worth ≥ min_chaos")
    @app_commands.describe(min_chaos="Un-hide items worth at least this many chaos (default 1)",
                           filter_id="pathofexile2.com filter id (default: fubgun Uber-Strict)",
                           fresh="Re-read every price from poe2scout now (~15s) instead of "
                                 "using the bot's hourly data")
    async def filter_price_meme_cmd(interaction: discord.Interaction,
                                    min_chaos: float = 1.0,
                                    filter_id: str = DEFAULT_FILTER_ID,
                                    fresh: bool = False):
        await _price_filter_core(interaction, filter_id, min_chaos, with_sounds=True, fresh=fresh)

    @bot.tree.command(name="filter-price",
                      description="Fubgun filter + un-hide items worth ≥ min_chaos (no meme sounds)")
    @app_commands.describe(min_chaos="Un-hide items worth at least this many chaos (default 1)",
                           filter_id="pathofexile2.com filter id (default: fubgun Uber-Strict)",
                           fresh="Re-read every price from poe2scout now (~15s) instead of "
                                 "using the bot's hourly data")
    async def filter_price_cmd(interaction: discord.Interaction,
                               min_chaos: float = 1.0,
                               filter_id: str = DEFAULT_FILTER_ID,
                               fresh: bool = False):
        await _price_filter_core(interaction, filter_id, min_chaos, with_sounds=False, fresh=fresh)

    @bot.tree.command(name="filter-sounds",
                      description="Get the Goat sounds mp3 pack (one-time install)")
    async def filter_sounds_cmd(interaction: discord.Interaction):
        try:
            data = sounds_zip_bytes()
        except OSError as e:
            log.warning("/filter-sounds assets unavailable: %s", e)
            await interaction.response.send_message(
                "⚠️ Sound assets are missing on the bot host.", ephemeral=True)
            return
        await interaction.response.send_message(
            "Unzip into `Documents/My Games/Path of Exile 2/` — one-time install; "
            "filter updates never change the sounds.",
            file=discord.File(io.BytesIO(data), filename=SOUNDS_ZIP_NAME))

    return bot
