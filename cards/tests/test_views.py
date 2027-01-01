# The `synced` fixture is requested for its side effect only.
# pylint: disable=unused-argument
import pytest
from django.urls import reverse

from cards.models import Card
from cards.sync import run_sync

from .test_sync import make_client

pytestmark = pytest.mark.django_db


@pytest.fixture
def synced():
    run_sync(make_client())


def listed_ids(response):
    return {fp.printing.tcgplayer_product_id for fp in response.context["page"].object_list}


def test_list_shows_playables(client, synced):
    response = client.get(reverse("cards:playables"))
    assert response.status_code == 200
    assert listed_ids(response) == {10, 20}
    assert b"Satori" in response.content
    assert b"_in_1000x1000.jpg 2x" in response.content


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"set": "OP05"}, {10}),
        ({"set": "PRB01"}, {20}),
        ({"rarity": "C"}, set()),
        ({"rarity": ["C", "R"]}, {10, 20}),
        ({"finish": "foil"}, {10, 20}),
        ({"finish": "normal"}, set()),
        ({"color": "Green"}, {10, 20}),
        ({"color": "Blue"}, set()),
        ({"q": "sato"}, {10, 20}),
        ({"q": "OP05-105"}, {10, 20}),
        ({"min": "2"}, {10}),
        ({"min": "0.01"}, {10, 20}),  # can't go below the threshold
        ({"min": "abc", "sort": "bogus"}, {10, 20}),
        ({"min": "Infinity"}, {10, 20}),
        ({"min": "-Infinity"}, {10, 20}),
        ({"min": "NaN"}, {10, 20}),
        ({"min": "1e400"}, set()),  # clamped to the largest storable price
        ({"min": "-5"}, {10, 20}),
    ],
)
def test_list_filters(client, synced, params, expected):
    assert listed_ids(client.get(reverse("cards:playables"), params)) == expected


def test_set_options_only_include_sets_with_playables(client, synced):
    response = client.get(reverse("cards:playables"))
    assert [s.code for s in response.context["sets"]] == ["PRB01", "OP05"]


def test_card_detail(client, synced):
    response = client.get(reverse("cards:card_detail", args=["OP05-105"]))
    assert response.status_code == 200
    assert [p.tcgplayer_product_id for p in response.context["standard"]] == [10, 20]
    assert {p.tcgplayer_product_id for p in response.context["variants"]} == {11, 30}


def test_card_detail_404(client, synced):
    assert client.get(reverse("cards:card_detail", args=["OP99-999"])).status_code == 404


def test_visitor_minimum_applies_to_overridden_cards(client, synced):
    Card.objects.filter(number="OP05-001").update(playable_override=True)  # $0.10 common
    assert 12 in listed_ids(client.get(reverse("cards:playables")))
    assert 12 in listed_ids(client.get(reverse("cards:playables"), {"min": ""}))
    assert listed_ids(client.get(reverse("cards:playables"), {"min": "1.00"})) == {10, 20}
    assert listed_ids(client.get(reverse("cards:playables"), {"min": "2"})) == {10}
