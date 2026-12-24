"""Everything the bot says about the market, as pure functions from a MarketService
snapshot to Discord embeds. No network and no bot state in here, so the wording and the
limits are unit-tested without Discord.

House rules, because these are read in a busy channel:
  * lists are coloured tables in ```ansi blocks, at most TABLE_W characters wide so they do
    not wrap; green is up, red is down, grey is context
  * direction is a sign as well as a colour, never colour alone
  * prices use the game's shorthand: d = Divine, c = Chaos, ex = Exalted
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
        return "d", 1.0
    if div * rates["chaos_per_div"] >= 1:
        return "c", rates["chaos_per_div"]
    return "ex", rates["ex_per_div"]


def money(div: float | None, rates: dict, item: str | None = None) -> str:
    """'3.12d', '12.5c', '3ex'."""
    if div is None:
        return "–"
    label, k = _unit(div, rates, item)
    return f"{num(div * k)}{label}"


# ---- coloured tables. Discord renders ANSI colour codes inside ```ansi blocks.
TABLE_W = 46
_GREY, _RED, _GREEN, _YELLOW, _BOLD = "30", "31", "32", "33", "1"
_SHORT = {"CurrencyModValues": "d", "CurrencyRerollRare": "c", "CurrencyAddModToRare": "ex"}


def _c(code: str, text: str) -> str:
    return f"\x1b[{code}m{text}\x1b[0m"


def _fit(text: str | None, width: int) -> str:
    """Pad or cut to exactly `width`. Backticks would end the code block, so they go."""
    text = (text or "?").replace("`", "'")
    return text[:width - 1] + "…" if len(text) > width else text.ljust(width)


def _tpct(x: float | None) -> str:
    """A change for a table cell, ASCII sign so columns line up: '+43%', '-4.2%'."""
    if x is None:
        return "–"
    v = x * 100.0
    return f"{v:+.0f}%" if abs(v) >= 10 else f"{v:+.1f}%"


def _dir(x: float | None) -> str:
    return _GREEN if (x or 0) > 0 else _RED


def _block(lines: list[str]) -> str:
    return "```ansi\n" + "\n".join(lines) + "\n```"


def _move_table(rows: list[dict], rates: dict, more: str | None = None) -> str:
    """Alerts: what moved, by how much, from what price to what price."""
    out = [_c(_GREY, f"{'ITEM':<19} {'MOVE':>6} {'WAS':>7}   {'NOW':>7}")]
    for s in rows:
        label, k = _unit(s["price"], rates, s["item"])
        was, now = num(s["ref"] * k) + label, num(s["price"] * k) + label
        flag = _c(_YELLOW, " !") if (s.get("vol_x") or 0) >= 2 else ""
        out.append(f"{_fit(s.get('name'), 19)} {_c(_dir(s['pct']), _tpct(s['pct']).rjust(6))} "
                   f"{_c(_GREY, was.rjust(7))} → {_c(_BOLD, now.rjust(7))}{flag}")
    if more:
        out.append(_c(_GREY, more))
    return _block(out)


def _rank_table(rows: list[dict], key: str, rates: dict) -> str:
    """Biggest movers: item, change over the window, current price."""
    if not rows:
        return _block([_c(_GREY, "nothing to show")])
    out = [_c(_GREY, f"{'ITEM':<24} {'MOVE':>7} {'PRICE':>8}")]
    for r in rows:
        price = money(r["price"], rates, r["id"])
        out.append(f"{_fit(r.get('name'), 24)} {_c(_dir(r[key]), _tpct(r[key]).rjust(7))} "
                   f"{_c(_BOLD, price.rjust(8))}")
    return _block(out)


def _rate_rows(rates: dict) -> str:
    out = []
    for label, key in (("ex", "ex_per_div"), ("c", "chaos_per_div")):
        now, before = rates[key], rates.get(key + "_day_ago")
        change = (now / before - 1.0) if before else None
        tail = f"  {_c(_dir(change), _tpct(change).rjust(6))} {_c(_GREY, '24h')}" \
            if change is not None else ""
        out.append(f"1d = {_c(_BOLD, (num(now) + label).rjust(6))}{tail}")
    return _block(out)


def _route_rows(route: dict, held: str) -> list[str]:
    """Two table lines for one route: profit and age, then a stack walked round the loop,
    sized so the smallest holding is one whole item: '112c → 1 Medved's Felling → 135c'."""
    names = route.get("names") or route["path"]
    amounts = [1.0]
    for leg in route["legs"]:
        amounts.append(amounts[-1] * leg["rate"])
    scale = 1.0 / min(amounts)
    hops = []
    for item, name, amount in zip(route["path"], names, amounts):
        short = _SHORT.get(item.rsplit("/", 1)[-1])
        text = f"{num(amount * scale)}{short}" if short else \
            f"{num(amount * scale)} {_fit(name, 22).rstrip()}"
        hops.append(text)
    hops[-1] = _c(_GREEN, hops[-1])
    profit = _tpct(route["profit_pct"] / 100)
    return [f"{_c(_BOLD + ';' + _GREEN, profit.rjust(6))}  {_c(_GREY, held)}",
            "  " + " → ".join(hops)]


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


def hourly_parts(snap: dict, hour: int) -> tuple[list[dict], list[dict], list[dict]]:
    """What an hour's post is made of: deep-market rises, falls (each biggest first) and the
    arbitrage routes that reached ARB_STEADY_H this hour."""
    moves = [s for s in snap["signals"]
             if s["hour"] == hour and s["family"] == "price" and s["sev"] == 3]
    moves.sort(key=lambda s: abs(s["pct"]), reverse=True)
    routes = [r for r in snap["arb"]["routes"] if r.get("streak") == ARB_STEADY_H] \
        if snap["hour"] == hour else []
    return ([s for s in moves if s["dir"] == "up"], [s for s in moves if s["dir"] == "down"],
            routes)


def hourly_post(snap: dict, hour: int, *, portal_url: str | None = None,
                ping_pct: float = 25.0, picture: str | None = None) -> HourlyPost | None:
    """The one message for a market hour, or None when nothing in it is worth a message.
    Only deep-market price moves (grade 3) make it into Discord; the portal shows the rest.
    `picture` is the file name of an attached rendering that replaces the text tables."""
    rates = snap["rates"]
    rising, falling, routes = hourly_parts(snap, hour)
    moves = sorted(rising + falling, key=lambda s: abs(s["pct"]), reverse=True)
    if not moves and not routes:
        return None

    head = f"<t:{hour}:t> – <t:{hour + HOUR}:t> · deep markets · price vs its 24h average"
    counts = [f"▲ {len(rising)} rising" if rising else "", f"▼ {len(falling)} falling"
              if falling else ""]
    title = " · ".join(c for c in counts if c) or "Arbitrage holding steady"
    colour = GREEN if rising and not falling else RED if falling and not rising else NEUTRAL
    big = [s for s in moves if abs(s["pct"]) * 100.0 >= ping_pct]
    if picture:
        embed = discord.Embed(title=title, description=head, colour=colour)
        embed.set_image(url=f"attachment://{picture}")
        embed.set_footer(text=f"{snap['league']} · GGG currency exchange, hourly")
        return HourlyPost(embed=embed, big=big)

    parts = [head]
    for label, group, what in (("📈 Rising", rising, "rising"), ("📉 Falling", falling, "falling")):
        if not group:
            continue
        more = _more(len(group) - LINES, what, portal_url) if len(group) > LINES else None
        parts.append(f"**{label}**\n" + _move_table(group[:LINES], rates, more))
    if routes:
        lines = [ln for r in routes[:2] for ln in _route_rows(r, f"held {r['streak']}h")]
        if len(routes) > 2:
            lines.append(_c(_GREY, _more(len(routes) - 2, "routes", portal_url)))
        parts.append(f"**💱 Arbitrage · held for {ARB_STEADY_H} hours now**\n" + _block(lines))

    embed = discord.Embed(title=title, description="\n".join(parts)[:4096], colour=colour)
    notes = ["! = volume at least 2× normal"] if any(
        (s.get("vol_x") or 0) >= 2 for s in (rising[:LINES] + falling[:LINES])) else []
    embed.set_footer(text=" · ".join(notes + [f"{snap['league']} · d Divine, c Chaos, ex Exalted"]))
    top = next((s for s in moves if s.get("icon")), None)
    if top:
        embed.set_thumbnail(url=top["icon"])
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


def steady_routes(snap: dict, limit: int = 3) -> list[dict]:
    routes = [r for r in snap["arb"]["routes"] if r.get("streak", 0) >= ARB_STEADY_H]
    return sorted(routes, key=lambda r: r["pool_div"], reverse=True)[:limit]


def summary_embed(snap: dict, status: dict, *, portal_url: str | None = None,
                  stale: bool = False, picture: str | None = None) -> discord.Embed:
    """The pinned board: edited every hour, never notifies anyone. `picture` is the file
    name of an attached rendering that replaces the text tables."""
    rates, hour = snap["rates"], snap["hour"]
    if stale:
        health = (f"⚠️ No new data since <t:{hour + HOUR}:t>: GGG's feed is late. "
                  f"Alerts resume when it returns.")
    else:
        nxt = f" · next update <t:{status['next_at']}:R>" if status.get("next_at") else ""
        health = f"Data through <t:{hour + HOUR}:t>{nxt}"
    if picture:
        embed = discord.Embed(title=f"PoE2 market · {snap['league']}", description=health,
                              colour=AMBER if stale else NEUTRAL,
                              url=portal_link(portal_url, snap["league"]))
        embed.set_image(url=f"attachment://{picture}")
        embed.set_footer(text="Busy markets only · hourly averages, not live offers")
        return embed
    ranked = sorted(_ranked(snap, "cday", ("high", "med")), key=lambda r: r["cday"])
    gainers = [r for r in reversed(ranked) if r["cday"] > 0.005][:LINES]
    losers = [r for r in ranked if r["cday"] < -0.005][:LINES]
    parts = [health, _rate_rows(rates),
             "**📈 Top gainers · 24h**", _rank_table(gainers, "cday", rates),
             "**📉 Top losers · 24h**", _rank_table(losers, "cday", rates)]
    routes = steady_routes(snap)
    if routes:
        parts += [f"**💱 Arbitrage · holding {ARB_STEADY_H}h or longer**",
                  _block([ln for r in routes for ln in _route_rows(r, f"held {r['streak']}h")])]
    embed = discord.Embed(title=f"PoE2 market · {snap['league']}",
                          description="\n".join(parts)[:4096],
                          colour=AMBER if stale else NEUTRAL,
                          url=portal_link(portal_url, snap["league"]))
    embed.set_footer(text="Busy markets only · hourly averages, not live offers · "
                          "d Divine, c Chaos, ex Exalted")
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
    market = [f"{num(row['vol_med'])}d traded per hour (typical)"]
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
    embed.description += ("\n**📈 Rising**\n" + _rank_table(gainers, key, snap["rates"])
                          + "\n**📉 Falling**\n" + _rank_table(losers, key, snap["rates"]))
    embed.set_footer(text="d Divine, c Chaos, ex Exalted")
    return embed


def arb_embed(snap: dict) -> discord.Embed:
    routes = snap["arb"]["routes"][:LINES]
    embed = discord.Embed(title="Arbitrage routes · last market hour", colour=NEUTRAL)
    if not routes:
        embed.description = ("No three-trade loop cleared the bar this hour "
                             "(at least 10% after rate noise, on markets with real volume).")
        return embed
    lines = []
    for r in routes:
        held = f"held {r['streak']}h" if r.get("streak", 1) > 1 else "new this hour"
        lines += _route_rows(r, f"{held} · thinnest leg {num(r['cap_div'])}d/h")
    hidden = len(snap["arb"]["routes"]) - len(routes)
    if hidden > 0:
        lines.append(_c(_GREY, f"+{hidden} more on the portal"))
    embed.description = (f"{snap['league']} · data through <t:{snap['hour'] + HOUR}:t>\n"
                         + _block(lines))[:4096]
    embed.set_footer(text="Built from last hour's average rates, not live offers. A route that "
                          "has held for hours is more believable than a new one. "
                          "d Divine, c Chaos, ex Exalted.")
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
