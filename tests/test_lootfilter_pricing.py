import pytest
from poe2bot.categories import CATEGORIES
from poe2bot.lootfilter.pricing import (FilterPrices, PriceFetchError, fetch_priced_items,
                                        market_priced_items)
from tests.market_helpers import item_row, make_snapshot

# League meta: DivinePrice = exalt/div, ChaosDivinePrice = chaos/div
# -> chaos_per_exalt = 25 / 1000 = 0.025
META = {"Value": "Big League", "DivinePrice": 1000.0, "ChaosDivinePrice": 25.0}
N_UNIQUE = sum(1 for c in CATEGORIES if c[2] == "uniques")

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


class FakeScout:
    def __init__(self, fail_categories=()):
        self.fail = set(fail_categories)
        self.calls = []
    async def get_current_league(self): return "Big League"
    async def get_league_meta(self, league): return META if league == "Big League" else None
    async def get_currency_overview(self, league, category="currency"):
        self.calls.append(category)
        if category in self.fail: raise RuntimeError("boom")
        return CURRENCY_PAGE
    async def get_uniques_overview(self, league, category):
        self.calls.append(category)
        if category in self.fail: raise RuntimeError("boom")
        return UNIQUES_PAGE


def _snap():
    return make_snapshot(items=[
        item_row("i/aug", "Orb of Augmentation", price=0.002),        # 0.05 chaos
        item_row("i/key", "Ezomyte Key", price=3.0),                  # 75 chaos
        item_row("i/unknown", "Guessed Name", price=9.0, cat="Other"),  # not in the catalog
        {**item_row("i/fluke", "Lesser Essence", price=376.0, liq="low"),
         "spark": [None, 376.0]},                                     # one careless trade
        {**item_row("i/thin", "Rare Omen", price=30.0, liq="low"),
         "spark": [2.0, None, 2.2, 30.0, 1.8]},                       # thin: median, not last
        item_row("i/bad", 'Bad "Quote" Orb', price=9.0)])


async def test_sweep_converts_to_chaos_and_maps_fields():
    league, items, failed = await fetch_priced_items(FakeScout(), None)
    assert league == "Big League" and failed == 0            # falls back to the current league
    by_base = {i.basetype: i for i in items}
    divine = by_base["Divine Orb"]
    assert divine.chaos == pytest.approx(25.0) and divine.family == "currency" and divine.via is None
    hh = by_base["Heavy Belt"]
    assert hh.family == "uniques" and hh.via == "Headhunter"
    assert hh.chaos == pytest.approx(7000.0 * 0.025)          # max unique per base wins
    assert "Bad \"Quote\" Orb" not in by_base                  # quoted name skipped
    assert all("noname" != i.basetype for i in items)          # missing Text skipped
    assert all("Fake Orb" not in i.basetype for i in items)    # newline-poisoned name skipped


async def test_sweep_tolerates_partial_failure_and_can_be_limited_to_uniques():
    scout = FakeScout(fail_categories={"essences", "runes"})
    _, items, failed = await fetch_priced_items(scout, "Big League")
    assert failed == 2 and items
    scout = FakeScout()
    _, items, failed = await fetch_priced_items(scout, "Big League", ("uniques",))
    assert len(scout.calls) == N_UNIQUE and {i.family for i in items} == {"uniques"}


async def test_sweep_raises_when_everything_fails_or_the_league_is_unknown():
    with pytest.raises(PriceFetchError):
        await fetch_priced_items(FakeScout({c[0] for c in CATEGORIES}), "Big League")
    with pytest.raises(PriceFetchError):
        await fetch_priced_items(FakeScout(), "Some Other League")


def test_market_prices_come_from_the_snapshot_in_chaos():
    by = {i.basetype: i for i in market_priced_items(_snap())}
    assert by["Divine Orb"].chaos == pytest.approx(25.0)       # divine itself has no row
    assert by["Ezomyte Key"].chaos == pytest.approx(75.0)
    assert by["Orb of Augmentation"].chaos == pytest.approx(0.05)
    assert by["Rare Omen"].chaos == pytest.approx(2.1 * 25.0)
    assert set(by) == {"Divine Orb", "Ezomyte Key", "Orb of Augmentation", "Rare Omen"}


async def test_default_path_is_market_currency_plus_cached_uniques():
    scout, now = FakeScout(), [1000.0]
    prices = FilterPrices(scout, clock=lambda: now[0])
    league, items, failed = await prices.get(_snap())
    by = {i.basetype: i for i in items}
    assert league == "Big League" and failed == 0
    assert by["Ezomyte Key"].family == "currency" and by["Heavy Belt"].via == "Headhunter"
    assert len(scout.calls) == N_UNIQUE                        # currency was not swept
    await prices.get(_snap())
    assert len(scout.calls) == N_UNIQUE                        # uniques served from cache
    now[0] += 3601
    await prices.get(_snap())
    assert len(scout.calls) == 2 * N_UNIQUE                    # and refreshed after an hour


async def test_fresh_sweeps_everything_from_poe2scout():
    scout = FakeScout()
    _, items, _ = await FilterPrices(scout).get(_snap(), fresh=True)
    assert len(scout.calls) == len(CATEGORIES)
    assert "Ezomyte Key" not in {i.basetype for i in items}    # only what poe2scout returned


async def test_uniques_outage_still_delivers_currency_and_says_so():
    down = FakeScout()
    down.get_league_meta = lambda league: _none()
    league, items, failed = await FilterPrices(down).get(_snap())
    assert failed == N_UNIQUE and {i.family for i in items} == {"currency"}


async def test_no_market_data_is_a_presentable_error():
    with pytest.raises(PriceFetchError):
        await FilterPrices(FakeScout()).get(None)


async def _none(): return None
