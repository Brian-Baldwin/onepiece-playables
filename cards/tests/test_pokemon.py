from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.urls import reverse

from cards.classify import SetType, Variant
from cards.models import Card, FinishPrice, PriceHistory, Printing, Set, SyncRun
from cards.pokemon import card_slug, classify_name, classify_set, split_card_type, wants_group
from cards.sync import run_sync

from .test_sync import make_client, price, product

SINCE = date(2017, 2, 1)


@pytest.mark.parametrize(
    ("name", "variant", "clean"),
    [
        ("Machop (63)", Variant.BASE, "Machop"),
        ("Snorlax - 131/185", Variant.BASE, "Snorlax"),
        ("Enamorus - 113 [Staff]", Variant.PROMO, "Enamorus"),
        ("Basic Grass Energy - MEE 001", Variant.BASE, "Basic Grass Energy"),
        ("Zeraora - 078/182 (Cosmos Holo)", Variant.COSMOS, "Zeraora"),
        ("Basic Darkness Energy (Cracked Ice Holo)", Variant.CRACKED_ICE, "Basic Darkness Energy"),
        ("Noibat (Master Ball Pattern)", Variant.MASTER_BALL, "Noibat"),
        ("Hop's Cramorant (Poke Ball)", Variant.POKE_BALL, "Hop's Cramorant"),
        ("Fan Rotom - 171/217 (Dusk Ball)", Variant.PATTERN, "Fan Rotom"),
        ("Terapagos (Energy Symbol Pattern)", Variant.PATTERN, "Terapagos"),
        ("Lickitung (Holo Common)", Variant.BASE, "Lickitung"),
        ("Boss's Orders [Ghetsis] - 172/193 (Cosmos Holo)", Variant.COSMOS, "Boss's Orders [Ghetsis]"),
        ("Poke Pad - 198/217 (Cosmos Holo) (Master Ball League)", Variant.PROMO, "Poke Pad"),
        ("Great Ball (#25) (Lycanroc Half-Deck)", Variant.REPRINT, "Great Ball"),
        ("Porygon-Z", Variant.BASE, "Porygon-Z"),
    ],
)
def test_classify_name(name, variant, clean):
    result = classify_name(name)
    assert (result.variant, result.clean_name, result.unrecognized_tags) == (variant, clean, [])


def test_unknown_tags_stay_in_the_name_and_are_flagged():
    result = classify_name("Pikachu (Something New)")
    assert result.clean_name == "Pikachu (Something New)"
    assert result.unrecognized_tags == ["Something New"]


@pytest.mark.parametrize(
    ("name", "published", "wanted"),
    [
        ("SM Base Set", "2017-02-03T00:00:00", True),
        ("XY - Evolutions", "2016-11-02T00:00:00", False),
        ("POP Series 1", "2026-12-23T20:00:05.6397444Z", False),  # no date: the time of the feed
        ("World Championship Decks", "2018-07-01T00:00:00", False),
        ("No date", None, False),
    ],
)
def test_wants_group(name, published, wanted):
    assert wants_group({"name": name, "publishedOn": published}, SINCE) is wanted


def test_classify_set():
    assert classify_set("SVI", "SV01: Scarlet & Violet Base Set") == SetType.BOOSTER
    assert classify_set("SVP", "SV: Scarlet & Violet Promo Cards") == SetType.PROMO
    assert classify_set("", "Prize Pack Series Cards") == SetType.EXTRA
    assert classify_set("BA24", "Battle Academy 2024") == SetType.OTHER


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Psychic", ("Pokémon", "Psychic")),
        ("Dark", ("Pokémon", "Darkness")),
        ("Water Fire", ("Pokémon", "Water/Fire")),
        ("Trainer - Pokemon Tool", ("Tool", "")),
        ("Trainer — Item", ("Item", "")),
        ("Basic Fire Energy", ("Basic Energy", "")),
        ("Special Rainbow Energy", ("Special Energy", "")),
        (None, ("", "")),
    ],
)
def test_split_card_type(value, expected):
    assert split_card_type(value) == expected


def test_card_slug():
    assert card_slug("Boss's Orders [Ghetsis]", "172/193") == "bosss-orders-ghetsis-172-193"


# --- In the site ------------------------------------------------------------


def card(pid, name, number, rarity, card_type="Water"):
    return product(pid, name, number, rarity, **{"Card Type": card_type})


def make_pokemon_client():
    client = make_client(
        pokemon=[
            {"groupId": 50, "abbreviation": "SSP", "name": "SV08", "publishedOn": "2024-11-08T00:00:00"},
            {"groupId": 51, "name": "Prize Pack Series Cards", "publishedOn": "2022-11-30T00:00:00"},
            {"groupId": 52, "abbreviation": "BS", "name": "Base Set", "publishedOn": "1999-01-09T00:00:00"},
        ]
    )
    client._products |= {  # pylint: disable=protected-access
        50: [
            card(500, "Slowpoke", "057/191", "Common"),
            card(501, "Slowpoke (Master Ball Pattern)", "057/191", "Common"),
            card(502, "Milotic ex (Full Art)", "042/191", "Double Rare"),
            card(503, "Gengar", "066/191", "Holo Rare", "Dark"),
            card(504, "Booster Box", None, None),
        ],
        51: [card(510, "Slowpoke - 057/191", "057/191", "Common")],
        52: [card(520, "Pikachu", "58/102", "Common")],
    }
    client._prices |= {  # pylint: disable=protected-access
        50: [
            price(500, 0.05),
            price(500, 1.5, "Reverse Holofoil"),
            price(501, 12, "Holofoil"),
            price(502, 9, "Holofoil"),
            price(503, 3, "Holofoil"),
        ],
        51: [price(510, 2)],
        52: [price(520, 5)],
    }
    return client


@pytest.fixture
def synced(db):  # pylint: disable=unused-argument
    assert run_sync(make_pokemon_client()).status == SyncRun.Status.SUCCESS


def listed(response):
    return {(fp.printing.tcgplayer_product_id, fp.finish) for fp in response.context["page"].object_list}


ALL = {(500, "reverse"), (501, "holofoil"), (503, "holofoil"), (510, "normal")}


@pytest.mark.usefixtures("synced")
def test_reprints_share_the_original_card():
    slowpoke = Card.objects.get(slug="slowpoke-057-191")
    assert (slowpoke.game, slowpoke.name, slowpoke.card_type, slowpoke.colors) == (
        "pokemon",
        "Slowpoke",
        "Pokémon",
        "Water",
    )
    assert {p.tcgplayer_product_id for p in slowpoke.printings.all()} == {500, 501, 510}
    assert not Set.objects.filter(name="Base Set").exists()
    # Tags on cards that can't be listed aren't worth reviewing.
    assert not Printing.objects.exclude(unrecognized_tags="").exists()


@pytest.mark.usefixtures("synced")
def test_history_covers_only_listed_pokemon():
    ids = PriceHistory.objects.filter(printing__set__game="pokemon").values_list(
        "printing__tcgplayer_product_id", "finish"
    )
    assert set(ids) == ALL
    assert FinishPrice.objects.filter(printing__set__game="pokemon").count() == 6


@pytest.mark.usefixtures("synced")
def test_history_respects_manual_overrides():
    Card.objects.filter(name="Slowpoke").update(playable_override=False)
    Card.objects.filter(name="Gengar").update(playable_override=True)
    feed = make_pokemon_client()
    feed.updated += timedelta(days=1)
    feed._prices[50][-1] = price(503, 0.20, "Holofoil")  # pylint: disable=protected-access
    assert run_sync(feed).status == SyncRun.Status.SUCCESS
    history = PriceHistory.objects.filter(printing__set__game="pokemon")
    today = history.filter(date=feed.updated.date())
    assert list(today.values_list("printing__tcgplayer_product_id", "market_price")) == [
        (503, Decimal("0.20"))
    ]
    assert history.filter(date__lt=feed.updated.date()).count() == len(ALL)


@pytest.mark.usefixtures("synced")
def test_corrected_pokemon_name_preserves_url_override_and_reprints():
    original = Card.objects.get(slug="gengar-066-191")
    original.playable_override = False
    original.save()
    feed = make_pokemon_client()
    feed._groups[3].reverse()  # pylint: disable=protected-access
    products = feed._products  # pylint: disable=protected-access
    products[50][3]["name"] = "Corrected Name"
    products[50].append(card(5040, "Different Card", "066/191", "Rare"))
    products[51].append(card(511, "Corrected Name - 066/191", "066/191", "Holo Rare"))
    for _ in range(2):
        assert run_sync(feed, force=True).status == SyncRun.Status.SUCCESS
        original.refresh_from_db()
        assert original.slug == "gengar-066-191"
        assert original.name == "Corrected Name"
        assert original.playable_override is False
        assert set(original.printings.values_list("tcgplayer_product_id", flat=True)) == {503, 511}
        assert Card.objects.filter(number="066/191").count() == 2
        assert not FinishPrice.objects.playables().filter(printing__card=original).exists()


@pytest.mark.usefixtures("synced")
def test_cutoff_applies_to_previously_synced_sets(settings, client, tmp_path):
    settings.POKEMON_SINCE = date(2024, 11, 8)
    assert run_sync(make_pokemon_client(), force=True).status == SyncRun.Status.SUCCESS
    page = client.get(reverse("cards:pokemon"))
    assert listed(page) == ALL - {(510, "normal")}
    assert [group.code for group in page.context["sets"]] == ["SSP"]
    assert listed(client.get(reverse("cards:playables"))) == {(10, "foil"), (20, "foil")}
    assert PriceHistory.objects.filter(printing__tcgplayer_product_id=510).exists()
    call_command("export_site", output=tmp_path, verbosity=0)
    for path in ("pokemon/index.html", "card/slowpoke-057-191/index.html"):
        assert "Prize Pack Series Cards" not in (tmp_path / path).read_text(encoding="utf-8")


@pytest.mark.usefixtures("synced")
@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({}, ALL),
        ({"pattern": "none"}, ALL - {(501, "holofoil")}),
        ({"pattern": "only"}, {(501, "holofoil")}),
        ({"rarity": "HR"}, {(503, "holofoil")}),
        ({"color": "Darkness"}, {(503, "holofoil")}),
        ({"finish": "reverse"}, {(500, "reverse")}),
        ({"q": "057/191"}, ALL - {(503, "holofoil")}),
    ],
)
def test_pokemon_list(client, params, expected):
    assert listed(client.get(reverse("cards:pokemon"), params)) == expected


@pytest.mark.usefixtures("synced")
def test_games_are_listed_separately(client):
    onepiece = client.get(reverse("cards:playables"), {"pattern": "only"})
    assert listed(onepiece) == {(10, "foil"), (20, "foil")}
    assert b"Holo Rare" not in onepiece.content
    detail = client.get(reverse("cards:card_detail", args=["slowpoke-057-191"]))
    assert "All Pokémon playables" in detail.content.decode()


@pytest.mark.usefixtures("synced")
def test_export_has_a_page_per_game(tmp_path):
    call_command("export_site", output=tmp_path, verbosity=0)
    page = (tmp_path / "pokemon/index.html").read_text(encoding="utf-8")
    assert page.count('<li class="tile"') == len(ALL)
    assert page.count(" data-pattern ") == 1
    assert '<p class="tile-set">Prize Pack Series Cards</p>' in page  # it has no code
    assert (tmp_path / "card/slowpoke-057-191/index.html").is_file()
    assert "Slowpoke" not in (tmp_path / "index.html").read_text(encoding="utf-8")


@pytest.mark.django_db
def test_one_game_failing_does_not_stop_the_other():
    client = make_pokemon_client()
    original = client.groups

    def groups(category_id):
        if category_id == 68:
            raise RuntimeError("down")
        return original(category_id)

    client.groups = groups
    run = run_sync(client)
    assert run.status == SyncRun.Status.FAILED
    assert "One Piece: down" in run.message
    assert Printing.objects.filter(set__game="pokemon").exists()
    # The failed run is not a reason to skip the next one.
    assert run_sync(make_pokemon_client()).status == SyncRun.Status.SUCCESS
    assert run_sync(make_pokemon_client()).status == SyncRun.Status.SKIPPED


@pytest.mark.django_db
def test_threshold_applies(settings):
    settings.PLAYABLE_MIN_PRICE = Decimal("5.00")
    run_sync(make_pokemon_client())
    ids = FinishPrice.objects.playables().filter(printing__set__game="pokemon")
    assert [fp.printing.tcgplayer_product_id for fp in ids] == [501]


@pytest.mark.usefixtures("synced")
def test_card_page_shows_printings_without_a_price(client):
    FinishPrice.objects.filter(printing__tcgplayer_product_id=510).delete()
    page = client.get(reverse("cards:card_detail", args=["slowpoke-057-191"])).content.decode()
    assert page.count("No data") == 1
    assert "<td>—</td>" in page
    assert "$12.00" in page
