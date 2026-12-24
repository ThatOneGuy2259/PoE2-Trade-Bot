"""Everything the bot says about the market, as pure functions from a MarketService
snapshot to Discord embeds. No network and no bot state in here, so the wording and the
limits are unit-tested without Discord.

House rules, because these are read on phones in a busy channel:
  * one item per line, the size of the move first; no code-block tables (they wrap)
  * direction is an arrow and a sign, never colour alone
  * at most LINES per list, then "+N more"
  * every number says what it is measured against
  * times are Discord timestamps, so each reader sees their own time zone
"""
from __future__ import annotations
from dataclasses import dataclass, field
from urllib.parse import quote
import discord
from .market.feed import HOUR

LINES = 5
ARB_STEADY_H = 3                 # a route must hold this many hours before Discord mentions it
NAME_MAX = 60
DISCLAIMER = ("This product isn't affiliated with or endorsed by Grinding Gear Games "
              "in any way.")
GREEN, RED, NEUTRAL, AMBER = 0x2E9E6B, 0xD9534F, 0x5B6B7F, 0xD9A441
DEPTH = {"high": "Deep market", "med": "Medium market", "low": "Thin market"}
_CORE_TAILS = ("CurrencyRerollRare", "CurrencyAddModToRare")   # chaos, exalted: quote in div


# ------------------------------------------------------------------ formatting
def num(x: float | None, digits: int = 3) -> str:
    if x is None:
        return "–"
    ax = abs(x)
    if ax >= 1e6:
        return f"{x / 1e6:.{1 if ax >= 1e7 else 2}f}M"
    if ax >= 1e4:
        return f"{x / 1e3:.{0 if ax >= 1e5 else 1}f}k"
    if ax >= 100:
        return f"{x:.0f}"
    return f"{float(f'{x:.{digits}g}'):g}"


def pct(x: float | None) -> str:
    """A fraction as a signed percentage: 0.431 -> '+43%', -0.042 -> '−4.2%'."""
    if x is None:
        return "–"
    v = x * 100.0
    sign = "+" if v > 0 else "−" if v < 0 else ""
    return f"{sign}{abs(v):.0f}%" if abs(v) >= 10 else f"{sign}{abs(v):.1f}%"


def arrow(x: float | None, flat: float = 0.005) -> str:
    if x is None or abs(x) <= flat:
        return "•"
    return "▲" if x > 0 else "▼"


def _unit(div: float, rates: dict, item: str | None = None) -> tuple[str, float]:
    """The core currency a divine-denominated price reads best in, and its multiplier."""
    if div >= 1 or (item and item.endswith(_CORE_TAILS)):
        return "div", 1.0
    if div * rates["chaos_per_div"] >= 1:
        return "chaos", rates["chaos_per_div"]
    return "ex", rates["ex_per_div"]


def money(div: float | None, rates: dict, item: str | None = None) -> str:
    if div is None:
        return "–"
    label, k = _unit(div, rates, item)
    return f"{num(div * k)} {label}"


def name_of(row: dict) -> str:
    name = row.get("name") or "?"
    if len(name) > NAME_MAX:
        name = name[:NAME_MAX - 1] + "…"
    return discord.utils.escape_markdown(name)


def portal_link(portal_url: str | None, league: str, item: str | None = None) -> str | None:
    if not portal_url:
        return None
    url = f"{portal_url}/?league={quote(league, safe='')}"
    return url + (f"#item={quote(item, safe='')}" if item else "")


def link_view(label: str, url: str | None) -> discord.ui.View | None:
    if not url:
        return None
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label=label, url=url))
    return view


def _more(hidden: int, what: str, portal_url: str | None) -> str:
    return f"+{hidden} more {what}" + (" on the portal" if portal_url else "")


# ------------------------------------------------------------------ hourly post
@dataclass
class HourlyPost:
    embed: discord.Embed
    big: list[dict] = field(default_factory=list)     # moves at or above the ping size

    def headline(self) -> str:
        """Plain text for the push notification of a pinged post."""
        parts = [f"{arrow(s['pct'])} {name_of(s)} {pct(s['pct'])}" for s in self.big[:3]]
        if len(self.big) > 3:
            parts.append(f"+{len(self.big) - 3} more")
        return " · ".join(parts)


def _move_line(s: dict, rates: dict) -> str:
    label, k = _unit(s["price"], rates, s["item"])
    line = (f"{arrow(s['pct'])} **{pct(s['pct'])}** {name_of(s)} · "
            f"{num(s['price'] * k)} {label} (was {num(s['ref'] * k)})")
    if (s.get("vol_x") or 0) >= 2:
        line += f" · volume {num(s['vol_x'], 2)}× normal"
    if s.get("again"):
        line += " · still moving"
    return line


def _route_walk(route: dict) -> str:
    """'1 Divine Orb → 289 Exalted Orb → 2.67 Orb of Annulment → 1.16 Divine Orb'."""
    names = route.get("names") or route["path"]
    amount, steps = 1.0, [f"1 {discord.utils.escape_markdown(names[0])}"]
    for leg, to in zip(route["legs"], names[1:]):
        amount *= leg["rate"]
        steps.append(f"{num(amount)} {discord.utils.escape_markdown(to)}")
    return " → ".join(steps)


def hourly_post(snap: dict, hour: int, *, portal_url: str | None = None,
                ping_pct: float = 25.0) -> HourlyPost | None:
    """The one message for a market hour, or None when nothing in it is worth a message.
    Only deep-market price moves (grade 3) make it into Discord; the portal shows the rest."""
    rates = snap["rates"]
    moves = [s for s in snap["signals"]
             if s["hour"] == hour and s["family"] == "price" and s["sev"] == 3]
    moves.sort(key=lambda s: abs(s["pct"]), reverse=True)
    rising = [s for s in moves if s["dir"] == "up"]
    falling = [s for s in moves if s["dir"] == "down"]
    routes = [r for r in snap["arb"]["routes"] if r.get("streak") == ARB_STEADY_H] \
        if snap["hour"] == hour else []
    if not moves and not routes:
        return None

    parts = [f"<t:{hour}:t> – <t:{hour + HOUR}:t> · deep markets · price vs its 24h average"]
    for title, group, what in (("Rising", rising, "rising"), ("Falling", falling, "falling")):
        if not group:
            continue
        lines = [_move_line(s, rates) for s in group[:LINES]]
        if len(group) > LINES:
            lines.append(_more(len(group) - LINES, what, portal_url))
        parts.append(f"**{title}**\n" + "\n".join(lines))
    if routes:
        lines = [f"⇄ **{pct(r['profit_pct'] / 100)}** {_route_walk(r)}" for r in routes[:2]]
        if len(routes) > 2:
            lines.append(_more(len(routes) - 2, "routes", portal_url))
        parts.append(f"**Arbitrage · held for {ARB_STEADY_H} hours now**\n" + "\n".join(lines))

    counts = [f"▲ {len(rising)} rising" if rising else "", f"▼ {len(falling)} falling"
              if falling else ""]
    title = " · ".join(c for c in counts if c) or "Arbitrage holding steady"
    colour = GREEN if rising and not falling else RED if falling and not rising else NEUTRAL
    embed = discord.Embed(title=title, description="\n\n".join(parts)[:4096], colour=colour)
    embed.set_footer(text=f"{snap['league']} · GGG currency exchange, hourly")
    top = next((s for s in moves if s.get("icon")), None)
    if top:
        embed.set_thumbnail(url=top["icon"])
    big = [s for s in moves if abs(s["pct"]) * 100.0 >= ping_pct]
    return HourlyPost(embed=embed, big=big)


# ------------------------------------------------------------------ pinned summary
def _rate_line(label: str, now: float, before: float | None) -> str:
    change = (now / before - 1.0) if before else None
    tail = f" ({arrow(change)} {pct(change)} 24h)" if change is not None else ""
    return f"**{num(now)}** {label}{tail}"


def _ranked(snap: dict, key: str, depth: tuple[str, ...]) -> list[dict]:
    """Items that traded recently, on a market of the given depth, with a known change."""
    return [r for r in snap["items"]
            if r["liq"] in depth and r["age"] <= 2 and r.get(key) is not None]


def _mover_lines(rows: list[dict], key: str, rates: dict) -> str:
    return "\n".join(f"{arrow(r[key])} **{pct(r[key])}** {name_of(r)} · "
                     f"{money(r['price'], rates, r['id'])}" for r in rows) or "–"


def steady_routes(snap: dict, limit: int = 3) -> list[dict]:
    routes = [r for r in snap["arb"]["routes"] if r.get("streak", 0) >= ARB_STEADY_H]
    return sorted(routes, key=lambda r: r["pool_div"], reverse=True)[:limit]


def summary_embed(snap: dict, status: dict, *, portal_url: str | None = None,
                  stale: bool = False) -> discord.Embed:
    """The pinned board: edited every hour, never notifies anyone."""
    rates, hour = snap["rates"], snap["hour"]
    head = ("1 Divine Orb = "
            + _rate_line("Exalted", rates["ex_per_div"], rates.get("ex_per_div_day_ago"))
            + " · "
            + _rate_line("Chaos", rates["chaos_per_div"], rates.get("chaos_per_div_day_ago")))
    if stale:
        health = (f"⚠️ No new data since <t:{hour + HOUR}:t>: GGG's feed is late. "
                  f"Alerts resume when it returns.")
    else:
        nxt = f" · next update <t:{status['next_at']}:R>" if status.get("next_at") else ""
        health = f"Data through <t:{hour + HOUR}:t>{nxt}"
    embed = discord.Embed(title=f"PoE2 market · {snap['league']}",
                          description=f"{head}\n{health}",
                          colour=AMBER if stale else NEUTRAL,
                          url=portal_link(portal_url, snap["league"]))
    ranked = sorted(_ranked(snap, "cday", ("high", "med")), key=lambda r: r["cday"])
    gainers = [r for r in reversed(ranked) if r["cday"] > 0.005][:LINES]
    losers = [r for r in ranked if r["cday"] < -0.005][:LINES]
    embed.add_field(name="Top gainers · 24h", value=_mover_lines(gainers, "cday", rates)[:1024])
    embed.add_field(name="Top losers · 24h", value=_mover_lines(losers, "cday", rates)[:1024])
    routes = steady_routes(snap)
    if routes:
        lines = [f"**{pct(r['profit_pct'] / 100)}** for {r['streak']}h · {_route_walk(r)}"
                 for r in routes]
        embed.add_field(name=f"Arbitrage routes holding {ARB_STEADY_H}h or longer",
                        value="\n".join(lines)[:1024], inline=False)
    embed.set_footer(text="Busy markets only · rates are hourly averages, not live offers")
    return embed


# ------------------------------------------------------------------ command replies
def price_embed(snap: dict, row: dict, signals: list[dict], *,
                portal_url: str | None = None) -> discord.Embed:
    rates = snap["rates"]
    age = "this hour" if row["age"] == 0 else f"{row['age']}h ago"
    embed = discord.Embed(
        title=name_of(row), colour=NEUTRAL,
        url=portal_link(portal_url, snap["league"], row["id"]),
        description=(f"**{money(row['price'], rates, row['id'])}** · last traded {age} · "
                     f"{DEPTH[row['liq']]}"))
    changes = "\n".join(f"{arrow(row[k])} {pct(row[k])} {label}" for k, label in
                        (("c2h", "last 2h vs 24h average"), ("cday", "vs 24h ago"),
                         ("cweek", "vs 7 days ago")) if row.get(k) is not None)
    embed.add_field(name="Change", value=changes or "Not enough history yet")
    market = [f"{num(row['vol_med'])} div traded per hour (typical)"]
    if row.get("volx") is not None:
        market.append(f"Volume {num(row['volx'], 2)}× normal this hour")
    if row.get("askx") is not None:
        market.append(f"On offer {num(row['askx'], 2)}× normal")
    embed.add_field(name="Market", value="\n".join(market))
    recent = [s for s in signals if s["family"] == "price"][:3]
    if recent:
        embed.add_field(name="Recent alerts", inline=False, value="\n".join(
            f"{arrow(s['pct'])} {pct(s['pct'])} · <t:{s['hour'] + HOUR}:R>" for s in recent))
    if row.get("icon"):
        embed.set_thumbnail(url=row["icon"])
    embed.set_footer(text=f"{snap['league']} · hourly average from GGG's currency exchange")
    return embed


def divine_embed(snap: dict, *, portal_url: str | None = None) -> discord.Embed:
    """/price for the Divine Orb itself, which is the unit and so has no row of its own."""
    rates = snap["rates"]
    embed = discord.Embed(title="Divine Orb", colour=NEUTRAL,
                          url=portal_link(portal_url, snap["league"]),
                          description="Every price here is measured in Divine Orbs.")
    embed.add_field(name="1 Divine Orb buys", value="\n".join((
        _rate_line("Exalted", rates["ex_per_div"], rates.get("ex_per_div_day_ago")),
        _rate_line("Chaos", rates["chaos_per_div"], rates.get("chaos_per_div_day_ago")))))
    embed.set_footer(text=f"{snap['league']} · hourly average from GGG's currency exchange")
    return embed


WINDOWS = {"2h": ("c2h", "last 2h vs 24h average"), "24h": ("cday", "vs 24h ago"),
           "7d": ("cweek", "vs 7 days ago")}
DEPTHS = {"deep": ("high",), "busy": ("high", "med"), "all": ("high", "med", "low")}


def movers_embed(snap: dict, window: str = "24h", depth: str = "busy") -> discord.Embed:
    key, label = WINDOWS[window]
    ranked = sorted(_ranked(snap, key, DEPTHS[depth]), key=lambda r: r[key])
    gainers = [r for r in reversed(ranked) if r[key] > 0.005][:LINES]
    losers = [r for r in ranked if r[key] < -0.005][:LINES]
    scope = {"deep": "deep markets", "busy": "deep and medium markets",
             "all": "all markets, thin ones included"}[depth]
    embed = discord.Embed(title=f"Biggest movers · {label}", colour=NEUTRAL,
                          description=f"{snap['league']} · {scope} · "
                                      f"data through <t:{snap['hour'] + HOUR}:t>")
    embed.add_field(name="Rising", value=_mover_lines(gainers, key, snap["rates"])[:1024])
    embed.add_field(name="Falling", value=_mover_lines(losers, key, snap["rates"])[:1024])
    return embed


def arb_embed(snap: dict) -> discord.Embed:
    routes = snap["arb"]["routes"][:LINES]
    embed = discord.Embed(title="Arbitrage routes · last market hour", colour=NEUTRAL)
    if not routes:
        embed.description = ("No three-trade loop cleared the bar this hour "
                             "(at least 10% after rate noise, on markets with real volume).")
        return embed
    blocks = []
    for n, r in enumerate(routes, 1):
        held = f"held {r['streak']}h" if r.get("streak", 1) > 1 else "new this hour"
        blocks.append(f"**{n}. {pct(r['profit_pct'] / 100)}** · {held} · thinnest leg "
                      f"{num(r['cap_div'])} div/h\n{_route_walk(r)}")
    hidden = len(snap["arb"]["routes"]) - len(routes)
    if hidden > 0:
        blocks.append(f"+{hidden} more on the portal")
    embed.description = (f"{snap['league']} · data through <t:{snap['hour'] + HOUR}:t>\n\n"
                         + "\n\n".join(blocks))[:4096]
    embed.set_footer(text="Built from last hour's average rates, not live offers. A route that "
                          "has held for hours is more believable than a new one.")
    return embed


def about_embed(portal_url: str | None) -> discord.Embed:
    embed = discord.Embed(title="About this bot", colour=NEUTRAL, description=(
        "Prices come from Grinding Gear Games' public Currency Exchange feed, which "
        "publishes one file per completed hour. That makes an hour the earliest anyone "
        "outside GGG can see a move, and this bot reads each file within seconds of it "
        "appearing. Softcore trade leagues only."))
    embed.add_field(name="What triggers a post", inline=False, value=(
        "An item's price over the last two hours is compared with its own average over the "
        "24 hours before. It has to move at least 12% and well outside that item's normal "
        "wobble. Only deep markets (the busiest 15% of items) are posted here, because on "
        "past data about 4 in 5 of those moves were still holding six hours later. Thinner "
        "markets are on the portal, marked as such."))
    embed.add_field(name="Commands", inline=False, value=(
        "`/price` one item · `/movers` biggest changes · `/arb` exchange loops · "
        "`/status` feed health · `/setup` channel, league and pings (admins) · "
        "`/filter-price`, `/filter-price-meme`, `/filter-fub-meme`, `/filter-sounds` "
        "loot filters"))
    if portal_url:
        embed.add_field(name="Portal", value=portal_url, inline=False)
    embed.set_footer(text=DISCLAIMER)
    return embed
