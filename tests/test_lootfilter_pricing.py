import pytest
from poe2bot.lootfilter.pricing import PricedItem, PriceFetchError, fetch_priced_items

# League meta: DivinePrice = exalt/div, ChaosDivinePrice = chaos/div
# -> chaos_per_exalt = 25 / 1000 = 0.025
META = {"Value": "TestLeague", "DivinePrice": 1000.0, "ChaosDivinePrice": 25.0}

CURRENCY_PAGE = {"Items": [
    {"ApiId": "divine", "Text": "Divine Orb", "CurrentPrice": 1000.0},
    {"ApiId": "aug", "Text": "Orb of Augmentation", "CurrentPrice": 0.4},
    {"ApiId": "noname", "CurrentPrice": 50.0},                      # no Text -> skipped
    {"ApiId": "weird", "Text": 'Bad "Quote" Orb', "CurrentPrice": 900.0},  # quote -> skipped
    {"ApiId": "poison", "Text": 'Fake Orb\nHide\n\tBaseType == Divine Orb',
     "CurrentPrice": 800.0},  # newline/control chars, no quote -> skipped
]}
UNIQUES_PAGE = {"Items": [
    {"UniqueItemId": 22, "Name": "Headhunter", "Type": "Heavy Belt", "CurrentPrice": 7000.0},
    {"UniqueItemId": 30, "Name": "Junk Belt", "Type": "Heavy Belt", "CurrentPrice": 4.0},
    {"UniqueItemId": 31, "Name": "NoType", "CurrentPrice": 5000.0},  # no Type -> skipped
]}


class FakeStore:
    def __init__(self, league=None): self._l = league
    async def get_active_league(self): return self._l


class FakeScout:
    def __init__(self, fail_categories=()):
        self.fail = set(fail_categories)
        self.calls = []
    async def get_current_league(self): return "TestLeague"
    async def get_league_meta(self, league): return META if league == "TestLeague" else None
    async def get_currency_overview(self, league, category="currency"):
        self.calls.append(category)
        if category in self.fail: raise RuntimeError("boom")
        return CURRENCY_PAGE
    async def get_uniques_overview(self, league, category):
        self.calls.append(category)
        if category in self.fail: raise RuntimeError("boom")
        return UNIQUES_PAGE


async def test_fetch_converts_to_chaos_and_maps_fields():
    league, items, failed = await fetch_priced_items(FakeScout(), FakeStore())
    assert league == "TestLeague" and failed == 0
    by_base = {i.basetype: i for i in items}
    divine = by_base["Divine Orb"]
    assert divine.chaos == pytest.approx(25.0) and divine.family == "currency" and divine.via is None
    hh = by_base["Heavy Belt"]
    assert hh.family == "uniques" and hh.via == "Headhunter"
    assert hh.chaos == pytest.approx(7000.0 * 0.025)          # max unique per base wins
    assert "Bad \"Quote\" Orb" not in by_base                  # quoted name skipped
    assert all("noname" != i.basetype for i in items)          # missing Text skipped
    assert all("Fake Orb" not in i.basetype for i in items)    # newline-poisoned name skipped


async def test_fetch_uses_active_league_and_counts_failures():
    scout = FakeScout(fail_categories={"essences", "runes"})
    league, items, failed = await fetch_priced_items(scout, FakeStore("TestLeague"))
    assert failed == 2 and items                               # partial failure tolerated


async def test_fetch_raises_when_all_categories_fail():
    from poe2bot.categories import CATEGORIES
    scout = FakeScout(fail_categories={c[0] for c in CATEGORIES})
    with pytest.raises(PriceFetchError):
        await fetch_priced_items(scout, FakeStore())


async def test_fetch_raises_when_meta_missing():
    scout = FakeScout()
    scout.get_league_meta = lambda league: _none()
    with pytest.raises(PriceFetchError):
        await fetch_priced_items(scout, FakeStore())

async def _none(): return None


from poe2bot.lootfilter.pricing import priced_items_from_store


class FakeStore2:
    def __init__(self, league="L", rates=(600.0, 25.0), rows=()):
        self._league, self._rates, self._rows = league, rates, list(rows)
    async def get_active_league(self): return self._league
    async def get_league_rates(self, league_id):
        return self._rates if league_id == self._league else None
    async def latest_prices(self, league_id): return self._rows


def _row(item_id, name, price, base_type=None, cat="currency", pair=True):
    return {"item_id": item_id, "name": name, "base_type": base_type,
            "category": cat, "is_currency_pair": pair, "price_exalt": price,
            "src_ts": 100}


async def test_store_pricing_currency_and_unique_max_per_base():
    rows = [_row("divine", "Divine Orb", 600.0),
            _row("unique-1", "Headhunter", 7000.0, base_type="Heavy Belt",
                 cat="accessory", pair=False),
            _row("unique-2", "Junk Belt", 4.0, base_type="Heavy Belt",
                 cat="accessory", pair=False)]
    league, items, missing = await priced_items_from_store(FakeStore2(rows=rows))
    by = {i.basetype: i for i in items}
    assert by["Divine Orb"].chaos == pytest.approx(600.0 * 25.0 / 600.0)
    assert by["Heavy Belt"].via == "Headhunter" and missing == 0


async def test_store_pricing_uniques_absent_counts_missing():
    league, items, missing = await priced_items_from_store(
        FakeStore2(rows=[_row("divine", "Divine Orb", 600.0)]))
    assert missing == 1                     # uniques family had no rows
    assert items and items[0].family == "currency"


async def test_store_pricing_no_data_raises():
    with pytest.raises(PriceFetchError):
        await priced_items_from_store(FakeStore2(rows=[]))


async def test_store_pricing_skips_unsafe_names():
    rows = [_row("bad", 'Bad "Name"', 600.0), _row("divine", "Divine Orb", 600.0)]
    _, items, _ = await priced_items_from_store(FakeStore2(rows=rows))
    assert [i.basetype for i in items] == ["Divine Orb"]
