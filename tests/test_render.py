import io
import pytest
from PIL import Image
from poe2bot.market.feed import HOUR
from poe2bot.notifier import Notifier
from poe2bot.render import (ICON_HOST, S, W, IconCache, Renderer, _draw, hourly_sections,
                            summary_sections)
from tests.market_helpers import T0, item_row, make_snapshot, route, signal
from tests.test_notifier import _setup, prefs  # noqa: F401  (fixture)

ICON = ICON_HOST + "gen/image/x/Thing.png"


def _snap():
    snap = make_snapshot(
        items=[item_row("i/up", "Gainer", cday=0.5, price=3.0, icon=ICON),
               item_row("i/down", "A Very Long Item Name That Cannot Possibly Fit " * 3,
                        cday=-0.3, price=0.5)],
        signals=[signal("Ezomyte Key", 0.43, price=3.12, vol_x=3.2, icon=ICON),
                 signal("Seraph's Heart", -0.42, price=27.8)],
        routes=[route(streak=3)])
    snap["coins"] = {"div": {"name": "Divine Orb", "icon": ICON}, "ex": {"icon": None},
                     "chaos": {"icon": None}}
    return snap


def _png(data: bytes) -> Image.Image:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return Image.open(io.BytesIO(data))


def test_summary_and_hourly_draw_with_and_without_icons():
    snap = _snap()
    icons = {ICON: Image.new("RGBA", (78, 78), (200, 160, 40, 255))}
    for sections in (summary_sections(snap), hourly_sections(snap, T0)):
        assert sections
        with_icons, without = _png(_draw(snap, sections, icons)), _png(_draw(snap, sections, {}))
        assert with_icons.width == without.width == W * S
        assert with_icons.height == without.height > 100 * S
        assert with_icons.tobytes() != without.tobytes()          # the icon was really pasted
    assert [s.kind for s in summary_sections(snap)] == ["rates", "rank", "rank", "route"]
    assert [s.kind for s in hourly_sections(snap, T0)] == ["move", "move", "route"]


def test_a_quiet_hour_has_nothing_to_draw():
    assert hourly_sections(make_snapshot(), T0) == []
    empty = summary_sections(make_snapshot())                     # still draws rates + "nothing"
    assert _png(_draw(make_snapshot(), empty, {})).width == W * S


class _NoSession:
    def get(self, *a, **k):
        raise AssertionError("must not fetch")


async def test_icon_cache_only_fetches_from_the_ggg_cdn(tmp_path):
    cache = IconCache(_NoSession(), "ua", str(tmp_path))
    assert await cache.load(["https://evil.example/a.png", "http://web.poecdn.com/a.png",
                             None, ""]) == {}
    Image.new("RGBA", (4, 4)).save(cache._path(ICON))             # already on disk: no fetch
    assert set(await cache.load([ICON])) == {ICON}


class FakeRenderer:
    def __init__(self, fail=False):
        self.fail = fail

    async def summary(self, snap):
        if self.fail:
            raise RuntimeError("boom")
        return b"PNG-summary"

    async def hourly(self, snap, hour):
        return b"PNG-hourly"


async def test_notifier_attaches_pictures_and_swaps_them_on_edit(prefs):  # noqa: F811
    n, channel, svc, clock = _setup(prefs, renderer=FakeRenderer())
    await n.handle_hour(svc.snap["hour"])
    post, summary = channel.sent
    assert post.kwargs["file"].filename == f"hour-{T0}.png"
    assert post.kwargs["embed"].image.url == f"attachment://hour-{T0}.png"
    assert "```" not in post.kwargs["embed"].description
    assert summary.kwargs["file"].filename == f"summary-{T0}.png"
    svc.snap["hour"] += HOUR
    clock[0] += HOUR
    await n.handle_hour(svc.snap["hour"])
    edit = summary.edits[-1]
    assert [f.filename for f in edit["attachments"]] == [f"summary-{T0 + HOUR}.png"]
    assert edit["embed"].image.url == f"attachment://summary-{T0 + HOUR}.png"


async def test_notifier_falls_back_to_text_when_drawing_fails(prefs):  # noqa: F811
    n, channel, svc, _ = _setup(prefs, renderer=FakeRenderer(fail=True))
    await n.refresh_summary()
    (summary,) = channel.sent
    assert "file" not in summary.kwargs and "```ansi" in summary.kwargs["embed"].description
    await n.refresh_summary()
    assert summary.edits[-1]["attachments"] == []


def test_renderer_is_optional():
    assert Notifier.__init__.__kwdefaults__["renderer"] is None
