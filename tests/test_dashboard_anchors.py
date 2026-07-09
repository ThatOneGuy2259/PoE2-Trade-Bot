import asyncio
import discord
import pytest
from types import SimpleNamespace
from poe2bot.dashboard import Dashboard


def _nf():
    return discord.NotFound(SimpleNamespace(status=404, reason="nf"), "missing")


class FakeMsg:
    def __init__(self, mid, channel):
        self.id, self.channel = mid, channel
        self.edits, self.pinned, self.deleted = [], False, False
    async def edit(self, *, content, embed=...): self.edits.append((content, embed))
    async def pin(self):
        if self.channel.forbid_pin:
            raise discord.Forbidden(SimpleNamespace(status=403, reason="f"), "no")
        self.pinned = True
    async def unpin(self): self.pinned = False
    async def delete(self): self.deleted = True


class FakeChannel:
    def __init__(self, cid, forbid_pin=False):
        self.id, self.forbid_pin = cid, forbid_pin
        self.sent, self._msgs, self._next = [], {}, 1
    async def send(self, *, content):
        m = FakeMsg(self._next, self); self._next += 1
        self._msgs[m.id] = m; self.sent.append(m)
        return m
    async def fetch_message(self, mid):
        if mid not in self._msgs: raise _nf()
        return self._msgs[mid]


class FakeBot:
    def __init__(self, channels): self._ch = channels
    def get_channel(self, cid): return self._ch.get(cid)


class FakeStore:
    def __init__(self, settings=None): self._s = dict(settings or {})
    async def get_setting(self, k): return self._s.get(k)
    async def set_setting(self, k, v): self._s[k] = v


CONTENT = "## 📉 Drops\n```ansi\nx\n```"


async def test_creates_pins_and_stores_anchor_then_edits():
    ch = FakeChannel(10)
    d = Dashboard(FakeBot({10: ch}), FakeStore({"alert_channel_id": "10"}), None)
    await d.update("drops", CONTENT)
    assert len(ch.sent) == 1 and ch.sent[0].pinned
    await d.update("drops", CONTENT)
    assert len(ch.sent) == 1 and len(ch.sent[0].edits) == 1      # edited, not reposted


async def test_recreates_when_message_deleted():
    ch = FakeChannel(10)
    store = FakeStore({"alert_channel_id": "10", "dash_msg_drops": "10:999"})  # gone
    d = Dashboard(FakeBot({10: ch}), store, None)
    await d.update("drops", CONTENT)
    assert len(ch.sent) == 1
    assert store._s["dash_msg_drops"] == "10:1"


async def test_recreates_on_channel_change():
    old, new = FakeChannel(10), FakeChannel(20)
    store = FakeStore({"alert_channel_id": "20", "dash_msg_drops": "10:1"})
    d = Dashboard(FakeBot({10: old, 20: new}), store, None)
    await d.update("drops", CONTENT)
    assert len(new.sent) == 1 and store._s["dash_msg_drops"] == "20:1"


async def test_pin_forbidden_sets_warning_but_works():
    ch = FakeChannel(10, forbid_pin=True)
    d = Dashboard(FakeBot({10: ch}), FakeStore({"alert_channel_id": "10"}), None)
    await d.update("drops", CONTENT)
    assert len(ch.sent) == 1 and d.pin_warning


async def test_no_channel_is_noop():
    d = Dashboard(FakeBot({}), FakeStore(), None)
    await d.update("drops", CONTENT)                                # no raise, no-op


async def test_concurrent_updates_create_single_anchor():
    ch = FakeChannel(10)
    d = Dashboard(FakeBot({10: ch}), FakeStore({"alert_channel_id": "10"}), None)
    await asyncio.gather(*(d.update("drops", CONTENT) for _ in range(5)))
    assert len(ch.sent) == 1 and len(ch.sent[0].edits) == 4       # lock serialized


async def test_move_to_cleans_old_anchors():
    old = FakeChannel(10)
    m = await old.send(content=CONTENT)
    store = FakeStore({"alert_channel_id": "10", "dash_msg_drops": f"10:{m.id}"})
    d = Dashboard(FakeBot({10: old}), store, None)
    await d.move_to(20)
    assert m.deleted and store._s.get("dash_msg_drops") in (None, "")


async def test_edit_passes_embed_none_to_strip_legacy_dashboard_embeds():
    ch = FakeChannel(10)
    d = Dashboard(FakeBot({10: ch}), FakeStore({"alert_channel_id": "10"}), None)
    await d.update("drops", CONTENT)
    await d.update("drops", CONTENT)
    assert ch.sent[0].edits == [(CONTENT, None)]
