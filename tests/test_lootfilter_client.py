import aiohttp
import pytest
from poe2bot.lootfilter.client import PoeFilterClient, FilterFetchError

PAYLOAD = {
    "id": "YP1pMltR", "filter_name": "Uber-Strict Filter", "realm": "poe2",
    "version": "0.10.3.2026.183.9", "owner": "fubgun#1755", "public": True,
    "lastUpdated": "2026-07-02T14:50:29+0000", "filter": "Show\n\tBaseType == \"Gold\"\n",
}


class _FakeResp:
    def __init__(self, payload, status=200):
        self._p, self.status = payload, status
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    def raise_for_status(self):
        if self.status >= 400:
            raise aiohttp.ClientResponseError(None, (), status=self.status, message="x")
    async def json(self): return self._p


class _FakeSession:
    def __init__(self, payload, status=200):
        self._p, self._s = payload, status
        self.last_url = None
        self.last_headers = None
    def get(self, url, headers=None):
        self.last_url, self.last_headers = url, headers
        return _FakeResp(self._p, self._s)


async def test_get_filter_parses_payload_and_sends_ua():
    sess = _FakeSession(PAYLOAD)
    pf = await PoeFilterClient(sess, ua="poe2bot/test").get_filter("YP1pMltR")
    assert pf.name == "Uber-Strict Filter" and pf.owner == "fubgun#1755"
    assert pf.version.startswith("0.10.3") and pf.text.startswith("Show")
    assert sess.last_url == "https://pathofexile2.com/internal-api/item-filters/YP1pMltR"
    assert sess.last_headers["User-Agent"] == "poe2bot/test"


async def test_get_filter_wraps_http_error():
    sess = _FakeSession({}, status=404)
    with pytest.raises(FilterFetchError, match="404"):
        await PoeFilterClient(sess, ua="poe2bot/test").get_filter("nope1234")


async def test_get_filter_rejects_payload_without_filter_text():
    sess = _FakeSession({"filter_name": "x"})
    with pytest.raises(FilterFetchError, match="no filter text"):
        await PoeFilterClient(sess, ua="poe2bot/test").get_filter("YP1pMltR")
