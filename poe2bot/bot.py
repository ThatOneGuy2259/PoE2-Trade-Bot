from __future__ import annotations
import asyncio
import io
import logging
import re
import time
import discord
from discord import app_commands
from discord.ext import commands
from .store import Store
from .sources.poe2scout import Poe2ScoutClient
from .models import LiquidityTier
from .signals import wfs_phase1, to_currencies
from .categories import CATEGORIES   # registry lives in a neutral module; re-exported here
from .display import BREAKPOINT_SETTING, resolve_breakpoint, resolve_mode, exalt_per_chaos
from .lootfilter.assets import load_donor_text
from .lootfilter.client import DEFAULT_FILTER_ID, FilterFetchError
from .lootfilter.package import SOUNDS_ZIP_NAME, output_filename, sounds_zip_bytes
from .lootfilter.pricing import PriceFetchError, fetch_priced_items, priced_items_from_store
from .lootfilter.transplant import transplant
from .lootfilter.unhide import UnhideResult, compose_filter
from .arbitrage.job import ArbScanError, DEFAULTS as ARB_DEFAULTS
from .dashboard import render_arb_section

log = logging.getLogger(__name__)


class LeagueService:
    def __init__(self, client: Poe2ScoutClient, ttl_s: int = 86400):
        self._client = client
        self._ttl = ttl_s
        self._cache: list[str] = []
        self._fetched_at: int | None = None

    async def refresh(self, now_ts: int) -> list[str]:
        self._cache = await self._client.get_leagues()
        self._fetched_at = now_ts
        return self._cache

    async def available(self, now_ts: int) -> list[str]:
        if self._fetched_at is None or (now_ts - self._fetched_at) >= self._ttl:
            return await self.refresh(now_ts)
        return self._cache


class ItemService:
    """Caches (display_name, item_id) pairs for /price autocomplete, sourced from the STORE so it
    covers every scanned category (currency AND uniques) and every suggestion is answerable. The
    short TTL keeps it fresh as new items are observed; re-reads when the league changes. Returns
    [] when no league is set yet (so autocomplete is empty, not an error)."""

    def __init__(self, store: Store, ttl_s: int = 60):
        self._store = store
        self._ttl = ttl_s
        self._cache: list[tuple[str, str]] = []
        self._fetched_at: int | None = None
        self._league: str | None = None

    async def refresh(self, league: str, now_ts: int) -> list[tuple[str, str]]:
        self._cache = await self._store.list_items(league)   # (name, item_id); item_id == store key
        self._fetched_at, self._league = now_ts, league
        return self._cache

    async def available(self, now_ts: int) -> list[tuple[str, str]]:
        league = await self._store.get_setting("league")
        if not league:
            return []
        stale = self._fetched_at is None or (now_ts - self._fetched_at) >= self._ttl
        if stale or league != self._league:
            return await self.refresh(league, now_ts)
        return self._cache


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


def filter_item_choices(pairs: list[tuple[str, str]], current: str,
                        limit: int = 25) -> list[tuple[str, str]]:
    """Substring-match (case-insensitive) `current` against each item's name OR api_id.
    Empty `current` returns everything. Caps at `limit` (Discord's max is 25)."""
    q = (current or "").lower()
    out = [(name, api_id) for (name, api_id) in pairs
           if not q or q in name.lower() or q in api_id.lower()]
    return out[:limit]


def filter_category_choices(current: str, limit: int = 25) -> list[tuple[str, str]]:
    """Preset-category autocomplete for the comma-separated /categories field.

    Completes the LAST comma token against CATEGORIES (api_id or label, case-insensitive),
    preserves earlier tokens verbatim, and skips categories already chosen. Returns
    (display, value) pairs where both are the full comma string the field becomes."""
    head, sep, tail = current.rpartition(",")
    prefix = f"{head}," if sep else ""
    chosen = {t.strip().lower() for t in head.split(",") if t.strip()}
    q = tail.strip().lower()
    out: list[tuple[str, str]] = []
    for api_id, label, _family in CATEGORIES:
        if api_id.lower() in chosen:
            continue
        if not q or q in api_id.lower() or q in label.lower():
            value = f"{prefix}{api_id}"
            out.append((value, value))
    return out[:limit]


async def setleague_logic(store: Store, leagues: list[str], chosen: str) -> str:
    if chosen not in leagues:
        raise ValueError(f"'{chosen}' is not in the current league list")
    await store.set_setting("league", chosen)
    return f"League set to **{chosen}**. Run **/pollnow** to fetch immediately (otherwise the next scheduled poll picks it up)."


async def pollnow_logic(store: Store, poll_now) -> str:
    """Trigger one immediate poll via the injected `poll_now` coroutine (returns the alert
    count, or -1 if the source was down). No-ops with a hint when no league is set, so we
    never fire a pointless empty poll."""
    league = await store.get_setting("league")
    if not league:
        return "⚠️ No league set — run **/setleague** first, then /pollnow."
    n = await poll_now()
    if n < 0:
        return "⚠️ poe2scout fetch failed (source down). Try again shortly."
    items = await store.count_obs_at_latest_poll()
    return (f"✅ Polled **{league}** — {items} item(s) ingested, {n} alert(s) fired. "
            f"(a cold ledger fires 0 until a baseline builds over the next few polls)")


async def set_categories_logic(store: Store, categories: list[str]) -> str:
    await store.set_setting("categories", ",".join(categories))
    return f"Scanning categories: {', '.join(categories)}"


async def set_threshold_logic(store: Store, category: str, spike_pct: float) -> str:
    # spike_pct is a fraction (0.2 == 20%). Reject out-of-range values so a "/threshold currency 20"
    # footgun (stored as 20.0 → that category could never fire) is caught at entry.
    if not (0 < spike_pct < 5):
        raise ValueError(f"threshold must be a fraction between 0 and 5 (e.g. 0.2 for 20%), got {spike_pct}")
    await store.set_setting(f"thr:{category}", str(spike_pct))
    return f"Threshold for {category} set to {spike_pct:.0%}"


async def set_breakpoint_logic(store: Store, exalts: float) -> str:
    # exalts = how many Exalted 1 Chaos must be worth before output switches to Chaos/Divine.
    if exalts <= 0:
        raise ValueError(f"breakpoint must be > 0 exalts, got {exalts}")
    await store.set_setting(BREAKPOINT_SETTING, str(exalts))
    return f"Currency-display breakpoint set to {exalts:g} exalts per chaos."


async def set_alert_channel_logic(store: Store, channel_id: int) -> str:
    await store.set_setting("alert_channel_id", str(channel_id))
    return f"✅ Price/demand alerts will now post in <#{channel_id}>."


async def resolve_channel_id(store: Store, key: str, fallback: int | None) -> int | None:
    """Channel set live via a command wins; otherwise fall back to the env default."""
    v = await store.get_setting(key)
    return int(v) if v else fallback


async def price_text(store: Store, item_id: str) -> str:
    obs = await store.last_observation(item_id)
    if obs is None:
        return f"No data for `{item_id}` yet."
    divine = float(await store.get_setting("anchor_divine") or "1.0")
    chaos_divine = float(await store.get_setting("anchor_chaos_divine") or "1.0")
    px, pdiv, pchaos = to_currencies(obs.price_exalt, divine, chaos_divine)
    vol = obs.volume or 0.0
    wfs = wfs_phase1(obs.price_exalt, obs.liq_tier.gate, max(divine, 1e-9), vol)
    note = "  ⚠ low liquidity" if obs.liq_tier == LiquidityTier.LOW else ""
    return (f"**{obs.name}** — {px:,.4g} ex | {pdiv:,.4g} div | {pchaos:,.4g} chaos\n"
            f"Liquidity: {obs.liq_tier.name}{note} | daily volume: {vol:,.0f} | WFS: {wfs:.3g}")


async def topmovers_text(store: Store, n: int) -> str:
    cur = await store._db.execute(
        "SELECT item_id, cls, direction, magnitude FROM alert_log WHERE fired=1 "
        "ORDER BY alert_id DESC LIMIT ?", (n,))
    rows = await cur.fetchall()
    if not rows:
        return "(no movers yet)"
    lines = [f"{r['item_id']}: {r['cls']} {r['direction']} ({r['magnitude']:+.2f} log)" for r in rows]
    return "\n".join(lines)


async def status_text(store: Store) -> str:
    league = await store.get_setting("league") or "(unset)"
    last_poll = await store.get_setting("last_poll_ts") or "(never)"
    top_k = await store.get_setting("top_k") or "8"
    cats = await store.get_setting("categories") or "currency (default)"
    alert_ch = await store.get_setting("alert_channel_id")
    alert_disp = f"<#{alert_ch}>" if alert_ch else "(env default / run /setchannel)"
    divine = float(await store.get_setting("anchor_divine") or "1.0")
    chaos_divine = float(await store.get_setting("anchor_chaos_divine") or "1.0")
    bp = await resolve_breakpoint(store)
    mode = await resolve_mode(store, divine, chaos_divine)
    ratio = exalt_per_chaos(divine, chaos_divine)
    display_line = f"Display: {mode}-mode (breakpoint {bp:g} ex/chaos, now {ratio:.3g})"
    return (f"League: {league}\nScanning: {cats}\nLast poll: {last_poll}\n"
            f"Per-category alert cap (K): {top_k}\n"
            f"Alert channel: {alert_disp}\n{display_line}")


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


_ARB_RANGES = {
    "interval_min": (5, 360),
    "min_profit_pct": (1, 500),
    "min_fills": (10, 100000),
    "min_notional_ex": (0, 1_000_000),
    "min_value_ex": (0, 1000),
}


def _valid_arb_value(name: str, v: float) -> bool:
    lo, hi = _ARB_RANGES[name]
    return lo <= v <= hi


def _valid_window_hours(v: int) -> bool:
    return 1 <= v <= 48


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


def build_bot(store: Store, league_service: LeagueService, item_service: ItemService,
              settings, poll_now=None, filter_client=None, scout_client=None,
              arb_now=None, scheduler=None, dashboard=None) -> commands.Bot:
    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents,
                       allowed_mentions=discord.AllowedMentions.none())

    @bot.event
    async def on_ready():
        # Sync once per process: on_ready can re-fire on reconnect/RESUME, and command-sync
        # endpoints are heavily rate-limited. Guild-scoped sync propagates instantly (vs. up
        # to ~1h for global); target the explicit DISCORD_GUILD_ID, else auto-detect joined
        # guilds. bot.guilds is only populated here (not in setup_hook), so this lives here.
        if not getattr(bot, "_commands_synced", False):
            guild_id = getattr(settings, "discord_guild_id", None) if settings else None
            try:
                result = await sync_commands(bot.tree, [g.id for g in bot.guilds], guild_id)
                log.info("slash-command sync: %s", result)
            except discord.HTTPException as e:
                log.warning("command sync failed: %s", e)
            bot._commands_synced = True
        # Best-effort cache pre-warm so the first /price autocomplete is already hot.
        try:
            await item_service.available(int(time.time()))
        except Exception:
            pass
        # One immediate poll, AFTER the gateway is connected (so any alert can actually send
        # via bot.get_channel) and once per process (on_ready re-fires on reconnect). This is
        # why the scheduler's first run is a full interval out, not next_run_time=now.
        if poll_now is not None and not getattr(bot, "_initial_poll_done", False):
            bot._initial_poll_done = True
            try:
                n = await poll_now()
                log.info("startup poll fired %s alert(s)", n)
            except Exception as e:
                log.warning("startup poll failed: %s", e)

    async def _league_autocomplete(interaction: discord.Interaction, current: str):
        leagues = await league_service.available(int(time.time()))
        return [app_commands.Choice(name=l, value=l)
                for l in leagues if current.lower() in l.lower()][:25]

    async def _item_autocomplete(interaction: discord.Interaction, current: str):
        # Autocomplete must answer within Discord's ~3s budget. Steady state is a cached,
        # in-memory filter; the cold/expired/league-change path fetches the catalog, so
        # bound it and degrade to "no suggestions" rather than raise on a slow/failed fetch.
        try:
            pairs = await asyncio.wait_for(item_service.available(int(time.time())), timeout=2.0)
        except Exception:   # timeout, network, or parse — degrade to no suggestions
            return []
        return [app_commands.Choice(name=name[:100], value=api_id)
                for (name, api_id) in filter_item_choices(pairs, current)]

    async def _category_autocomplete(interaction: discord.Interaction, current: str):
        # Presets are static/in-memory; drop (don't slice) any value over Discord's 100-char
        # limit so a long comma chain can't submit a token truncated mid-word.
        return [app_commands.Choice(name=val, value=val)
                for (disp, val) in filter_category_choices(current) if len(val) <= 100]

    @bot.tree.command(name="leagues", description="List currently available leagues")
    async def leagues_cmd(interaction: discord.Interaction):
        leagues = await league_service.available(int(time.time()))
        await interaction.response.send_message(", ".join(leagues) or "(none)", ephemeral=True)

    @bot.tree.command(name="setleague", description="Set the active league")
    @app_commands.autocomplete(name=_league_autocomplete)
    async def setleague_cmd(interaction: discord.Interaction, name: str):
        leagues = await league_service.available(int(time.time()))
        try:
            msg = await setleague_logic(store, leagues, name)
        except ValueError as e:
            await interaction.response.send_message(f"⚠️ {e}", ephemeral=True)
            return
        await interaction.response.send_message(msg, ephemeral=True)

    @bot.tree.command(name="status", description="Show bot status")
    async def status_cmd(interaction: discord.Interaction):
        await interaction.response.send_message(await status_text(store), ephemeral=True)

    @bot.tree.command(name="pollnow", description="Poll poe2scout right now (don't wait for the 30-min timer)")
    @app_commands.default_permissions(manage_guild=True)
    async def pollnow_cmd(interaction: discord.Interaction):
        if poll_now is None:
            await interaction.response.send_message(
                "⚠️ Manual polling isn't wired in this process.", ephemeral=True)
            return
        # A poll makes several HTTP calls, so ack first (3s limit) then follow up.
        await interaction.response.defer(ephemeral=True)
        try:
            msg = await pollnow_logic(store, poll_now)
        except Exception as e:
            log.warning("/pollnow failed: %s", e)
            msg = "⚠️ Poll errored — check the logs."
        await interaction.followup.send(msg, ephemeral=True)

    @bot.tree.command(name="setchannel", description="Send price/demand alerts to THIS channel")
    @app_commands.default_permissions(manage_guild=True)
    async def setchannel_cmd(interaction: discord.Interaction):
        # re-anchoring makes ~12 REST calls — ack first (3s limit), then follow up
        await interaction.response.defer()
        msg = await set_alert_channel_logic(store, interaction.channel_id)
        if dashboard is not None:
            await dashboard.move_to(interaction.channel_id)   # Dispatcher.move_to delegate
            await dashboard.refresh_all()
        await interaction.followup.send(msg)

    @bot.tree.command(name="dashboard",
                      description="Refresh the dashboard, or set its rolling window")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(window_hours="Price sections show alerts from the last N hours (1–48)")
    async def dashboard_cmd(interaction: discord.Interaction,
                            window_hours: int | None = None):
        if dashboard is None:
            await interaction.response.send_message(
                "⚠️ Dashboard isn't wired in this process.", ephemeral=True)
            return
        if window_hours is not None and not _valid_window_hours(window_hours):
            await interaction.response.send_message(
                "⚠️ window_hours must be 1–48.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        if window_hours is not None:
            await store.set_setting("dash_window_hours", str(window_hours))
        await dashboard.refresh_all()
        await interaction.followup.send(
            f"✅ Dashboard refreshed"
            + (f" · window set to {window_hours}h" if window_hours is not None else ""),
            ephemeral=True)

    @bot.tree.command(name="categories", description="Set item categories to scan (comma-separated)")
    @app_commands.autocomplete(categories=_category_autocomplete)
    async def categories_cmd(interaction: discord.Interaction, categories: str):
        cats = [c.strip() for c in categories.split(",") if c.strip()]
        msg = await set_categories_logic(store, cats)
        await interaction.response.send_message(msg, ephemeral=True)

    @bot.tree.command(name="threshold", description="Set spike threshold for a category")
    @app_commands.choices(category=[app_commands.Choice(name=label, value=api_id)
                                    for api_id, label, _family in CATEGORIES])
    async def threshold_cmd(interaction: discord.Interaction,
                            category: app_commands.Choice[str], spike_pct: float):
        try:
            msg = await set_threshold_logic(store, category.value, spike_pct)
        except ValueError as e:
            await interaction.response.send_message(f"⚠️ {e}", ephemeral=True)
            return
        await interaction.response.send_message(msg, ephemeral=True)

    @bot.tree.command(name="pricebreakpoint",
                      description="Set the 1-chaos≥N-exalts breakpoint that switches display units")
    @app_commands.default_permissions(manage_guild=True)
    async def pricebreakpoint_cmd(interaction: discord.Interaction, exalts: float):
        try:
            msg = await set_breakpoint_logic(store, exalts)
        except ValueError as e:
            await interaction.response.send_message(f"⚠️ {e}", ephemeral=True)
            return
        await interaction.response.send_message(msg, ephemeral=True)

    @bot.tree.command(name="price", description="Current value of an item")
    @app_commands.autocomplete(item_id=_item_autocomplete)
    async def price_cmd(interaction: discord.Interaction, item_id: str):
        await interaction.response.send_message(await price_text(store, item_id))

    @bot.tree.command(name="topmovers", description="Show top movers from recent alerts")
    async def topmovers_cmd(interaction: discord.Interaction, n: int = 5):
        await interaction.response.send_message(await topmovers_text(store, n))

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
        if filter_client is None or scout_client is None:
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
            if fresh:
                league, items, failed = await fetch_priced_items(scout_client, store)
            else:
                league, items, failed = await priced_items_from_store(store)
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
                           fresh="Force a live price sweep (~15s) instead of the bot's "
                                 "≤30-min-old data")
    async def filter_price_meme_cmd(interaction: discord.Interaction,
                                    min_chaos: float = 1.0,
                                    filter_id: str = DEFAULT_FILTER_ID,
                                    fresh: bool = False):
        await _price_filter_core(interaction, filter_id, min_chaos, with_sounds=True, fresh=fresh)

    @bot.tree.command(name="filter-price",
                      description="Fubgun filter + un-hide items worth ≥ min_chaos (no meme sounds)")
    @app_commands.describe(min_chaos="Un-hide items worth at least this many chaos (default 1)",
                           filter_id="pathofexile2.com filter id (default: fubgun Uber-Strict)",
                           fresh="Force a live price sweep (~15s) instead of the bot's "
                                 "≤30-min-old data")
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

    @bot.tree.command(name="arb-config",
                      description="Tune exchange-premium alerts (blank = leave unchanged)")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(interval_min="Scan interval, minutes (5–360)",
                           min_profit_pct="Min route profit % (1–500)",
                           min_fills="Min fills per leg (10–100000)",
                           min_notional_ex="Min per-leg traded value in exalted (0–1000000)",
                           min_value_ex="Min currency value in exalted (0–1000)")
    async def arb_config_cmd(interaction: discord.Interaction,
                             interval_min: int | None = None,
                             min_profit_pct: float | None = None,
                             min_fills: int | None = None,
                             min_notional_ex: float | None = None,
                             min_value_ex: float | None = None):
        provided = {k: v for k, v in {
            "interval_min": interval_min, "min_profit_pct": min_profit_pct,
            "min_fills": min_fills, "min_notional_ex": min_notional_ex,
            "min_value_ex": min_value_ex}.items() if v is not None}
        if not provided:
            current = {k: (await store.get_setting(f"arb_{k}")) or ARB_DEFAULTS[f"arb_{k}"]
                       for k in _ARB_RANGES}
            await interaction.response.send_message(
                "Current arb settings: " + ", ".join(f"{k}={v}" for k, v in current.items()),
                ephemeral=True)
            return
        bad = [k for k, v in provided.items() if not _valid_arb_value(k, v)]
        if bad:
            ranges = "; ".join(f"{k}: {_ARB_RANGES[k][0]}–{_ARB_RANGES[k][1]}" for k in bad)
            await interaction.response.send_message(f"⚠️ Out of range — {ranges}", ephemeral=True)
            return
        for k, v in provided.items():
            await store.set_setting(f"arb_{k}", str(v))
        if "interval_min" in provided and scheduler is not None:
            try:
                scheduler.reschedule_job("arb", trigger="interval",
                                         minutes=provided["interval_min"])
            except Exception as e:   # job not registered (e.g. --once) — settings still saved
                log.warning("arb reschedule failed: %s", e)
        await interaction.response.send_message(
            "✅ Updated: " + ", ".join(f"{k}={v}" for k, v in provided.items()), ephemeral=True)

    @bot.tree.command(name="arb-now",
                      description="Scan the currency exchange for premium routes right now")
    @app_commands.default_permissions(manage_guild=True)
    async def arb_now_cmd(interaction: discord.Interaction):
        if arb_now is None:
            await interaction.response.send_message(
                "⚠️ Arb scanning isn't wired in this process.", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            routes, anchor_dev, league = await arb_now()
        except ArbScanError as e:
            await interaction.followup.send(f"⚠️ {e}")
            return
        except Exception as e:
            log.warning("/arb-now failed: %s", e)
            await interaction.followup.send("⚠️ Scan errored — check the logs.")
            return
        if not routes:
            await interaction.followup.send(
                f"No routes above thresholds right now (model noise ±{anchor_dev:.1f}%).")
            return
        try:
            names = await store.item_names(await store.get_active_league() or league)
        except Exception:
            names = {}
        await interaction.followup.send(render_arb_section(
            routes, anchor_dev, league, int(time.time()), set(), names=names))

    return bot
