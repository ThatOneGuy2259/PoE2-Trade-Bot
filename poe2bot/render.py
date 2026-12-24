"""The Discord messages drawn as pictures: item icons, colour and aligned columns, which a
text message cannot have all at once. cards.py still builds the embed around the picture
(title, times, footer) and its text tables remain the fallback when drawing fails.

Drawing is plain Pillow. Icons come from GGG's CDN and are cached in memory and on disk, so
a normal hour costs no downloads at all.
"""
from __future__ import annotations
import asyncio
import hashlib
import io
import logging
import os
from dataclasses import dataclass
import aiohttp
from PIL import Image, ImageDraw, ImageFont
from .cards import (LINES, _SHORT, _ranked, _tpct, _unit, hourly_parts, num, steady_routes)

log = logging.getLogger("poe2bot.render")

S = 2                                   # draw at 2x so it stays sharp when Discord scales it
W, PAD, ROW, HEAD, ICON, COIN = 620, 18, 38, 40, 28, 20
BG, BAND, INK, DIM, LINE = "#16171a", "#1e2024", "#f2f3f5", "#989aa2", "#2c2e33"
UP, DOWN, WARN = "#4fcf6b", "#f47b7b", "#f0b232"
ICON_HOST = "https://web.poecdn.com/"
ICON_MAX_BYTES = 400_000
_COIN_KEY = {"d": "div", "c": "chaos", "ex": "ex"}
_FONTS = {
    False: ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/segoeui.ttf",
            "/System/Library/Fonts/Supplemental/Arial.ttf"),
    True: ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
           "C:/Windows/Fonts/segoeuib.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
}
_font_cache: dict[tuple[int, bool], ImageFont.ImageFont] = {}


def font(size: int, bold: bool = False):
    key = (size, bold)
    if key not in _font_cache:
        for path in _FONTS[bold]:
            if os.path.exists(path):
                _font_cache[key] = ImageFont.truetype(path, size * S)
                break
        else:                                        # Pillow's built-in face: plain but legible
            _font_cache[key] = ImageFont.load_default(size * S)
    return _font_cache[key]


# ------------------------------------------------------------------ icons
class IconCache:
    """Item icons by URL. Only GGG's CDN is ever fetched, and nothing larger than an icon."""

    def __init__(self, session: aiohttp.ClientSession, user_agent: str,
                 directory: str | None = None):
        self._session, self._ua, self._dir = session, user_agent, directory
        self._images: dict[str, Image.Image | None] = {}
        if directory:
            os.makedirs(directory, exist_ok=True)

    def _path(self, url: str) -> str | None:
        if not self._dir:
            return None
        return os.path.join(self._dir, hashlib.sha256(url.encode()).hexdigest()[:32] + ".png")

    @staticmethod
    def _decode(data: bytes) -> Image.Image:
        img = Image.open(io.BytesIO(data))
        img.load()
        return img.convert("RGBA")

    async def _one(self, url: str) -> None:
        path = self._path(url)
        try:
            if path and os.path.exists(path):
                with open(path, "rb") as f:
                    self._images[url] = self._decode(f.read())
                return
            async with self._session.get(url, headers={"User-Agent": self._ua},
                                         timeout=aiohttp.ClientTimeout(total=10)) as resp:
                resp.raise_for_status()
                data = b""
                async for chunk in resp.content.iter_chunked(65536):
                    data += chunk
                    if len(data) > ICON_MAX_BYTES:
                        raise ValueError("icon too large")
            self._images[url] = self._decode(data)
            if path:
                with open(path, "wb") as f:
                    f.write(data)
        except Exception as e:                       # an icon is decoration: draw without it
            log.info("icon unavailable (%s): %s", url.rsplit("/", 1)[-1], e)
            self._images[url] = None

    async def load(self, urls) -> dict[str, Image.Image]:
        wanted = {u for u in urls if u and u.startswith(ICON_HOST) and u not in self._images}
        if wanted:
            await asyncio.gather(*(self._one(u) for u in wanted))
        return {u: img for u in urls if u and (img := self._images.get(u)) is not None}


# ------------------------------------------------------------------ drawing
class _Canvas:
    def __init__(self, height: int, icons: dict[str, Image.Image]):
        self.img = Image.new("RGB", (W * S, height * S), BG)
        self.d = ImageDraw.Draw(self.img)
        self.icons = icons

    def text(self, x: float, y: float, s: str, *, size=15, bold=False, fill=INK,
             anchor="lm") -> float:
        """Draw at logical coordinates; returns the logical width drawn."""
        f = font(size, bold)
        self.d.text((x * S, y * S), s, font=f, fill=fill, anchor=anchor)
        return f.getlength(s) / S

    @staticmethod
    def width(s: str, size=15, bold=False) -> float:
        return font(size, bold).getlength(s) / S

    def fit(self, s: str, max_w: float, size=15, bold=False) -> str:
        if self.width(s, size, bold) <= max_w:
            return s
        while len(s) > 1 and self.width(s + "…", size, bold) > max_w:
            s = s[:-1]
        return s.rstrip() + "…"

    def icon(self, url: str | None, x: float, cy: float, size: int) -> None:
        """Paste an icon with its left edge at x, centred on cy, scaled to fit `size`."""
        img = self.icons.get(url) if url else None
        if img is None:
            return
        box = size * S
        scale = min(box / img.width, box / img.height)
        img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))),
                         Image.LANCZOS)
        self.img.paste(img, (round(x * S + (box - img.width) / 2),
                             round(cy * S - img.height / 2)), img)

    def band(self, y: float, h: float) -> None:
        self.d.rounded_rectangle((PAD / 2 * S, y * S, (W - PAD / 2) * S, (y + h) * S),
                                 radius=6 * S, fill=BAND)

    def triangle(self, x: float, cy: float, up: bool, fill: str) -> None:
        r = 5
        pts = [(x, cy + r * 0.8), (x + 2 * r, cy + r * 0.8), (x + r, cy - r * 0.9)] if up else \
              [(x, cy - r * 0.8), (x + 2 * r, cy - r * 0.8), (x + r, cy + r * 0.9)]
        self.d.polygon([(px * S, py * S) for px, py in pts], fill=fill)

    def png(self) -> bytes:
        out = io.BytesIO()
        self.img.save(out, "PNG", optimize=True)
        return out.getvalue()


def _coin(snap: dict, label: str) -> str | None:
    return ((snap.get("coins") or {}).get(_COIN_KEY[label]) or {}).get("icon")


def _amount_right(c: _Canvas, snap: dict, right: float, cy: float, text: str, label: str, *,
                  bold=True, fill=INK) -> float:
    """A price ending at `right`: the number, then its currency icon (or the shorthand when
    the icon is missing). Returns the x where it starts."""
    url = _coin(snap, label)
    if c.icons.get(url) is not None:
        c.icon(url, right - COIN, cy, COIN)
        right -= COIN + 4
    else:
        text += label
    c.text(right, cy, text, bold=bold, fill=fill, anchor="rm")
    return right - c.width(text, bold=bold)


def _move_cell(c: _Canvas, right: float, cy: float, change: float | None) -> None:
    fill = UP if (change or 0) > 0 else DOWN
    text = _tpct(change)
    c.text(right, cy, text, bold=True, fill=fill, anchor="rm")
    if change:
        c.triangle(right - c.width(text, bold=True) - 16, cy, change > 0, fill)


@dataclass
class _Section:
    title: str
    kind: str                     # "rank" | "move" | "route" | "rates"
    rows: list
    note: str | None = None

    @property
    def height(self) -> int:
        body = max(len(self.rows), 1) * (ROW + 6 if self.kind == "route" else ROW)
        return HEAD + body + (24 if self.note else 0) + 8


def _draw_rank(c: _Canvas, snap: dict, y: float, r: dict, key: str) -> None:
    cy = y + ROW / 2
    c.icon(r.get("icon"), PAD, cy, ICON)
    label, k = _unit(r["price"], snap["rates"], r["id"])
    start = _amount_right(c, snap, W - PAD, cy, num(r["price"] * k), label)
    move_right = W - PAD - 130
    _move_cell(c, move_right, cy, r[key])
    name_x = PAD + ICON + 10
    c.text(name_x, cy, c.fit(r.get("name") or "?", move_right - 90 - name_x))
    del start


def _draw_move(c: _Canvas, snap: dict, y: float, s: dict) -> None:
    cy = y + ROW / 2
    c.icon(s.get("icon"), PAD, cy, ICON)
    label, k = _unit(s["price"], snap["rates"], s["item"])
    x = _amount_right(c, snap, W - PAD, cy, num(s["price"] * k), label)
    x -= 8
    x -= c.text(x, cy, "→", fill=DIM, anchor="rm") + 8
    x -= c.text(x, cy, num(s["ref"] * k), fill=DIM, anchor="rm")
    move_right = W - PAD - 210
    _move_cell(c, move_right, cy, s["pct"])
    name_x = PAD + ICON + 10
    heavy = (s.get("vol_x") or 0) >= 2
    name = c.fit(s.get("name") or "?", move_right - 90 - name_x - (70 if heavy else 0))
    used = c.text(name_x, cy, name)
    if heavy:
        c.text(name_x + used + 8, cy, f"vol ×{num(s['vol_x'], 2)}", size=12, fill=WARN)


def _draw_route(c: _Canvas, snap: dict, y: float, r: dict, held: str) -> None:
    cy = y + (ROW + 6) / 2
    c.text(PAD, cy, _tpct(r["profit_pct"] / 100), bold=True, fill=UP)
    held_w = c.width(held, 12)
    c.text(W - PAD, cy, held, size=12, fill=DIM, anchor="rm")
    limit = W - PAD - held_w - 12
    names = r.get("names") or r["path"]
    icons = r.get("icons") or [None] * len(names)
    amounts = [1.0]
    for leg in r["legs"]:
        amounts.append(amounts[-1] * leg["rate"])
    scale = 1.0 / min(amounts)                   # the smallest holding is one whole item
    named = [i for i, item in enumerate(r["path"]) if item.rsplit("/", 1)[-1] not in _SHORT]
    fixed = sum(c.width(num(a * scale), bold=True) + 4 + 24 for a in amounts) \
        + (len(amounts) - 1) * (c.width("→") + 16)
    name_w = max(0.0, (limit - (PAD + 70) - fixed) / max(len(named), 1) - 6)
    x = PAD + 70
    for i, (item, name, amount) in enumerate(zip(r["path"], names, amounts)):
        if i:
            x += 8 + c.text(x + 8, cy, "→", fill=DIM) + 8
        last = i == len(amounts) - 1
        x += c.text(x, cy, num(amount * scale), bold=True, fill=UP if last else INK) + 4
        short = _SHORT.get(item.rsplit("/", 1)[-1])
        url = _coin(snap, short) if short else icons[i]
        if c.icons.get(url) is not None:
            c.icon(url, x, cy, 24)
            x += 24
        elif short:
            x += c.text(x, cy, short, fill=DIM)
        if not short and name_w > 24:
            x += 4 + c.text(x + 4, cy, c.fit(name, name_w, 13), size=13, fill=DIM)


def _draw_rates(c: _Canvas, snap: dict, y: float) -> None:
    rates, cy = snap["rates"], y + ROW / 2
    x = PAD
    for label, key in (("ex", "ex_per_div"), ("c", "chaos_per_div")):
        now, before = rates[key], rates.get(key + "_day_ago")
        x += c.text(x, cy, "1", bold=True) + 4
        if c.icons.get(_coin(snap, "d")) is not None:
            c.icon(_coin(snap, "d"), x, cy, COIN)
            x += COIN + 6
        else:
            x += c.text(x, cy, "d ", fill=DIM)
        x += c.text(x, cy, "=", fill=DIM) + 8
        x += c.text(x, cy, num(now), size=17, bold=True) + 4
        if c.icons.get(_coin(snap, label)) is not None:
            c.icon(_coin(snap, label), x, cy, COIN)
            x += COIN + 10
        else:
            x += c.text(x, cy, label, fill=DIM) + 10
        if before:
            change = now / before - 1.0
            fill = UP if change > 0 else DOWN
            c.triangle(x, cy, change > 0, fill)
            x += 14 + c.text(x + 14, cy, _tpct(change), size=13, bold=True, fill=fill)
            x += 4 + c.text(x + 4, cy, "24h", size=12, fill=DIM)
        x = max(x + 28, W / 2 + PAD / 2) if label == "ex" else x


def _draw(snap: dict, sections: list[_Section], icons: dict[str, Image.Image]) -> bytes:
    c = _Canvas(sum(s.height for s in sections) + PAD, icons)
    y = PAD / 2
    for sec in sections:
        c.text(PAD, y + HEAD / 2 + 2, sec.title.upper(), size=12, bold=True, fill=DIM)
        c.d.line((PAD * S, (y + HEAD - 2) * S, (W - PAD) * S, (y + HEAD - 2) * S), fill=LINE,
                 width=S)
        y += HEAD
        if not sec.rows:
            c.text(PAD, y + ROW / 2, "Nothing to show", fill=DIM)
            y += ROW
        for n, row in enumerate(sec.rows):
            h = ROW + 6 if sec.kind == "route" else ROW
            if n % 2 and sec.kind != "rates":
                c.band(y, h)
            if sec.kind == "rates":
                _draw_rates(c, snap, y)
            elif sec.kind == "rank":
                _draw_rank(c, snap, y, row, "cday")
            elif sec.kind == "move":
                _draw_move(c, snap, y, row)
            else:
                _draw_route(c, snap, y, row, f"held {row['streak']}h")
            y += h
        if sec.note:
            c.text(PAD, y + 12, sec.note, size=12, fill=DIM)
            y += 24
        y += 8
    return c.png()


def _urls(snap: dict, sections: list[_Section]) -> set[str]:
    urls = {(c or {}).get("icon") for c in (snap.get("coins") or {}).values()}
    for sec in sections:
        for row in sec.rows:
            if sec.kind == "route":
                urls.update(row.get("icons") or [])
            elif isinstance(row, dict):
                urls.add(row.get("icon"))
    return {u for u in urls if u}


def summary_sections(snap: dict) -> list[_Section]:
    ranked = sorted(_ranked(snap, "cday", ("high", "med")), key=lambda r: r["cday"])
    gainers = [r for r in reversed(ranked) if r["cday"] > 0.005][:LINES]
    losers = [r for r in ranked if r["cday"] < -0.005][:LINES]
    out = [_Section("Divine Orb rate", "rates", [None]),
           _Section("Top gainers · 24h", "rank", gainers),
           _Section("Top losers · 24h", "rank", losers)]
    routes = steady_routes(snap)
    if routes:
        out.append(_Section("Arbitrage · holding 3h or longer", "route", routes))
    return out


def hourly_sections(snap: dict, hour: int) -> list[_Section]:
    rising, falling, routes = hourly_parts(snap, hour)
    out = []
    for title, group, what in (("Rising", rising, "rising"), ("Falling", falling, "falling")):
        if group:
            hidden = len(group) - LINES
            out.append(_Section(f"{title} · vs 24h average", "move", group[:LINES],
                                f"+{hidden} more {what}" if hidden > 0 else None))
    if routes:
        hidden = len(routes) - 2
        out.append(_Section("Arbitrage · held for 3 hours now", "route", routes[:2],
                            f"+{hidden} more routes" if hidden > 0 else None))
    return out


class Renderer:
    """What the notifier calls. Returns PNG bytes, or None when there is nothing to draw."""

    def __init__(self, icons: IconCache):
        self._icons = icons

    async def _render(self, snap: dict, sections: list[_Section]) -> bytes | None:
        if not sections:
            return None
        icons = await self._icons.load(_urls(snap, sections))
        return await asyncio.get_running_loop().run_in_executor(
            None, _draw, snap, sections, icons)

    async def summary(self, snap: dict) -> bytes | None:
        return await self._render(snap, summary_sections(snap))

    async def hourly(self, snap: dict, hour: int) -> bytes | None:
        return await self._render(snap, hourly_sections(snap, hour))
