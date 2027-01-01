# pylint: disable=protected-access  # tests set up the fake client's price data
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from cards.models import Card, FinishPrice, PriceHistory, Printing, Set, SyncRun
from cards.sync import run_sync

pytestmark = pytest.mark.django_db

UPDATED = datetime(2026, 12, 7, 20, 6, tzinfo=UTC)


def product(pid, name, number, rarity, **ext):
    data = {"Number": number, "Rarity": rarity, "CardType": "Character", "Color": "Red", "Cost": "2", **ext}
    return {
        "productId": pid,
        "name": name,
        "url": f"https://www.tcgplayer.com/product/{pid}",
        "imageUrl": f"https://tcgplayer-cdn.tcgplayer.com/product/{pid}_200w.jpg",
        "modifiedOn": "2026-01-01T00:00:00",
        "extendedData": [{"name": k, "value": v} for k, v in data.items() if v is not None],
    }


def price(pid, market, sub="Normal"):
    return {"productId": pid, "marketPrice": market, "lowPrice": market, "subTypeName": sub}


class FakeClient:
    def __init__(self, groups, products, prices, updated=UPDATED):
        self._groups, self._products, self._prices, self.updated = groups, products, prices, updated

    def last_updated(self):
        return self.updated

    def groups(self, category_id):
        return self._groups.get(category_id, [])

    def products(self, _category_id, gid):
        return self._products.get(gid, [])

    def prices(self, _category_id, gid):
        if gid == 99:
            raise RuntimeError("boom")
        return self._prices.get(gid, [])


def make_client(**overrides):
    groups = [
        {"groupId": 1, "abbreviation": "OP05", "name": "OP05", "publishedOn": "2023-12-08T00:00:00"},
        {"groupId": 2, "abbreviation": "PRB01", "name": "PRB01", "publishedOn": "2024-11-08T00:00:00"},
        {"groupId": 3, "abbreviation": "OP-PR", "name": "One Piece Promotion Cards"},
    ]
    products = {
        1: [
            product(10, "Satori", "OP05-105", "R", Color="Yellow;Green"),
            product(11, "Satori (Parallel)", "OP05-105", "R"),
            product(12, "Cheap Common", "OP05-001", "C"),
            product(13, "Booster Box", None, None),
        ],
        2: [
            product(20, "Satori (Jolly Roger Foil)", "OP05-105", "R"),
            product(21, "Promo Only Card", "P-001", "PR"),
        ],
        3: [product(30, "Satori (Judge Pack Vol. 1)", "OP05-105", "R")],
    }
    prices = {
        1: [price(10, 2.5, "Foil"), price(11, 40, "Foil"), price(12, 0.1), price(13, 90)],
        2: [price(20, 1.0, "Foil"), price(20, 0.5, "Normal"), price(21, None)],
        3: [price(30, 15, "Foil")],
    }
    # A real group list with no eligible Pokémon sets differs from a missing feed.
    vintage = [{"groupId": 52, "name": "Base Set", "publishedOn": "1999-01-09T00:00:00"}]
    return FakeClient(
        {68: overrides.get("groups", groups), 3: overrides.get("pokemon", vintage)},
        products,
        prices,
        overrides.get("updated", UPDATED),
    )


def test_full_sync():
    run = run_sync(make_client())

    assert run.status == SyncRun.Status.SUCCESS
    assert run.stats["new_sets"] == 3
    assert run.stats["skipped_non_card"] == 1  # the booster box
    assert Set.objects.get(code="OP-PR").set_type == "promo"

    card = Card.objects.get(number="OP05-105")
    assert card.name == "Satori"
    assert card.colors == "Yellow/Green"  # from the home-set printing
    assert card.cost == 2
    assert card.printings.count() == 4

    variants = dict(Printing.objects.values_list("tcgplayer_product_id", "variant"))
    assert variants == {10: "base", 11: "parallel", 12: "base", 20: "foil_treatment", 21: "base", 30: "promo"}

    # Prices are stored per finish; missing market prices stay empty, not zero.
    assert FinishPrice.objects.filter(printing__tcgplayer_product_id=20).count() == 2
    assert FinishPrice.objects.get(printing__tcgplayer_product_id=21).market_price is None
    assert PriceHistory.objects.filter(date=UPDATED.date()).count() == FinishPrice.objects.count()


def test_playables_filter():
    run_sync(make_client())
    listed = {
        (fp.printing.tcgplayer_product_id, fp.finish) for fp in FinishPrice.objects.playables(Decimal("1.00"))
    }
    # Base R at $2.50 and the Jolly Roger foil at exactly $1.00. Not: the parallel
    # ($40, variant), the promo ($15), the $0.10 common, the $0.50 normal finish.
    assert listed == {(10, "foil"), (20, "foil")}


def test_playable_override():
    run_sync(make_client())
    Card.objects.filter(number="OP05-001").update(playable_override=True)
    Card.objects.filter(number="OP05-105").update(playable_override=False)
    listed = {fp.printing.tcgplayer_product_id for fp in FinishPrice.objects.playables()}
    assert listed == {12}


def test_visitor_minimum_applies_to_overridden_cards():
    run_sync(make_client())
    Card.objects.filter(number="OP05-001").update(playable_override=True)  # $0.10 common
    listed = {fp.printing.tcgplayer_product_id for fp in FinishPrice.objects.playables(Decimal("2.00"))}
    assert listed == {10}


def test_second_run_is_skipped_unless_data_changed():
    run_sync(make_client())
    assert run_sync(make_client()).status == SyncRun.Status.SKIPPED
    assert run_sync(make_client(), force=True).status == SyncRun.Status.SUCCESS
    later = datetime(2026, 12, 8, 20, 6, tzinfo=UTC)
    assert run_sync(make_client(updated=later)).status == SyncRun.Status.SUCCESS
    assert PriceHistory.objects.filter(printing__tcgplayer_product_id=10).count() == 2


def test_resync_updates_prices_in_place():
    run_sync(make_client())
    client = make_client()
    client._prices[1][0] = price(10, 3.75, "Foil")
    run_sync(client, force=True)
    fp = FinishPrice.objects.get(printing__tcgplayer_product_id=10, finish="foil")
    assert fp.market_price == Decimal("3.75")
    assert PriceHistory.objects.get(printing__tcgplayer_product_id=10).market_price == Decimal("3.75")


def test_one_failing_set_does_not_stop_the_others():
    groups = [
        {"groupId": 99, "abbreviation": "BAD", "name": "Broken"},
        {"groupId": 1, "abbreviation": "OP05", "name": "OP05: Awakening"},
    ]
    run = run_sync(make_client(groups=groups))
    assert run.status == SyncRun.Status.FAILED
    assert "BAD" in run.message
    assert Printing.objects.filter(set__code="OP05").exists()


def test_partial_run_does_not_cause_full_run_to_skip():
    partial = run_sync(make_client(), only_sets=["op05"])
    assert partial.status == SyncRun.Status.SUCCESS
    assert partial.is_partial
    assert partial.stats["sets"] == 1

    full = run_sync(make_client())
    assert full.status == SyncRun.Status.SUCCESS
    assert full.stats["sets"] == 3
    assert run_sync(make_client()).status == SyncRun.Status.SKIPPED


def test_unknown_set_code_fails_the_run():
    run = run_sync(make_client(), only_sets=["OP5"])
    assert run.status == SyncRun.Status.FAILED
    assert "OP5: no TCGCSV set has this code" in run.message


def test_finish_missing_from_feed_loses_its_price():
    run_sync(make_client())
    client = make_client()
    client._prices[2] = [
        p for p in client._prices[2] if not (p["productId"] == 20 and p["subTypeName"] == "Normal")
    ]
    run = run_sync(client, force=True)
    assert run.stats["stale_prices_removed"] == 1
    finishes = set(
        FinishPrice.objects.filter(printing__tcgplayer_product_id=20).values_list("finish", flat=True)
    )
    assert finishes == {"foil"}


def test_empty_price_feed_keeps_existing_prices():
    run_sync(make_client())
    before = FinishPrice.objects.filter(printing__set__code="OP05").count()
    assert before == 3
    client = make_client()
    client._prices[1] = []
    assert run_sync(client, force=True).status == SyncRun.Status.FAILED
    assert FinishPrice.objects.filter(printing__set__code="OP05").count() == before
    assert run_sync(make_client()).status == SyncRun.Status.SUCCESS


def test_removed_product_loses_current_prices_but_can_return():
    run_sync(make_client())
    client = make_client(updated=UPDATED + timedelta(days=1))
    client._products[1].pop(0)
    client._prices[1].pop(0)
    run = run_sync(client)
    assert run.status == SyncRun.Status.SUCCESS
    assert run.stats["stale_prices_removed"] == 1
    printing = Printing.objects.get(tcgplayer_product_id=10)
    assert not printing.prices.exists()
    assert printing.history.count() == 1
    assert run_sync(make_client(updated=UPDATED + timedelta(days=2))).status == SyncRun.Status.SUCCESS
    assert printing.prices.exists()
    assert printing.history.count() == 2


@pytest.mark.parametrize("missing", ["groups", "products", "one_product"])
def test_incomplete_feed_is_retried_without_changing_existing_prices(missing):
    run_sync(make_client())
    client = make_client(updated=UPDATED + timedelta(days=1))
    client._groups[68][0]["name"] = "Premature update"
    if missing == "groups":
        client._groups[68] = []
    elif missing == "products":
        client._products[1] = []
    else:
        client._products[1].pop(0)
    assert run_sync(client).status == SyncRun.Status.FAILED
    assert Set.objects.get(code="OP05").name == "OP05"
    assert FinishPrice.objects.get(printing__tcgplayer_product_id=10).market_price == Decimal("2.50")
    assert run_sync(make_client(updated=client.updated)).status == SyncRun.Status.SUCCESS


@pytest.mark.parametrize("options", [{}, {"force": True}, {"only_sets": ["OP05"]}])
def test_older_feed_cannot_replace_successful_snapshot(options):
    run_sync(make_client())
    client = make_client(updated=UPDATED - timedelta(days=1))
    client._prices[1][0] = price(10, 50, "Foil")
    for _ in range(2):
        run = run_sync(client, **options)
        assert run.status == SyncRun.Status.FAILED
        assert "predates" in run.message
    assert FinishPrice.objects.get(printing__tcgplayer_product_id=10).market_price == Decimal("2.50")
    assert not PriceHistory.objects.filter(date=client.updated.date()).exists()


def test_malformed_group_does_not_stop_the_others():
    groups = [
        {"abbreviation": "NOID", "name": "Group without an id"},
        {"groupId": 1, "abbreviation": "OP05", "name": "OP05: Awakening"},
    ]
    run = run_sync(make_client(groups=groups))
    assert run.status == SyncRun.Status.FAILED
    assert "NOID" in run.message
    assert Printing.objects.filter(set__code="OP05").exists()
