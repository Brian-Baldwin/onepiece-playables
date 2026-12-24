"""What differs between the games the site covers.

Everything else (syncing, listing, exporting) is shared. To add a game, write
its parsing rules and add a :class:`Game` to ``GAMES``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from django.conf import settings

from . import classify, pokemon
from .classify import PROMO_SET_TYPES, Classification, SetType


@dataclass
class ParsedCard:
    """One product, as the sync stores it."""

    slug: str
    number: str
    rarity: str
    result: Classification
    card_type: str = ""
    colors: str = ""
    cost: int | None = None
    # From the set the card belongs to, so its attributes can be trusted.
    is_home: bool = False


@dataclass(frozen=True)
class Game:
    key: str
    name: str
    category_id: int  # TCGplayer's
    url_name: str
    publisher: str
    rarities: tuple[str, ...]
    rarity_text: str
    finishes: tuple[str, ...]
    color_label: str
    colors: tuple[str, ...]
    has_patterns: bool
    # Keep every price ever seen, or only those of cards on the list.
    full_history: bool
    wants_group: Callable[[dict], bool]
    classify_set: Callable[[str, str], str]
    # (product, extended data, set code, set type) -> card, or None when it isn't one
    parse: Callable[[dict, dict[str, str], str, str], ParsedCard | None]


def _int(value: str | None) -> int | None:
    try:
        return int(value or "")
    except ValueError:
        return None


def _is_onepiece_home_set(set_code: str, number: str) -> bool:
    """True when the printing is from the set the card number belongs to.

    OP05-067 is home in OP05; ST01-006 in ST-01; EB04-012 in OP14-EB04.
    """
    prefix = number.split("-", 1)[0]
    codes = re.findall(r"[A-Z]+\d+", set_code.upper().replace("-", ""))
    return prefix in codes


def _parse_onepiece(product: dict, ext: dict[str, str], set_code: str, set_type: str) -> ParsedCard | None:
    number = (ext.get("Number") or "").strip()
    if not classify.is_card_number(number):
        return None  # sealed product, DON!! cards, oddities
    return ParsedCard(
        slug=number,
        number=number,
        rarity=classify.normalize_rarity(ext.get("Rarity")),
        result=classify.classify_name(product["name"], number, promo_set=set_type in PROMO_SET_TYPES),
        card_type=ext.get("CardType") or "",
        colors="/".join(c for c in (ext.get("Color") or "").split(";") if c),
        cost=_int(ext.get("Cost")),
        is_home=_is_onepiece_home_set(set_code, number),
    )


def _parse_pokemon(product: dict, ext: dict[str, str], _set_code: str, set_type: str) -> ParsedCard | None:
    number = (ext.get("Number") or "").strip()[:16]
    if not number:
        return None  # sealed product, code cards
    result = pokemon.classify_name(product["name"], promo_set=set_type in PROMO_SET_TYPES)
    rarity = pokemon.RARITY_MAP.get((ext.get("Rarity") or "").strip(), "")
    if rarity not in POKEMON.rarities:
        result.unrecognized_tags.clear()  # never listed, so not worth reviewing
    card_type, types = pokemon.split_card_type(ext.get("Card Type"))
    return ParsedCard(
        slug=pokemon.card_slug(result.clean_name, number),
        number=number,
        rarity=rarity,
        result=result,
        card_type=card_type,
        colors=types,
        is_home=set_type == SetType.BOOSTER,
    )


ONE_PIECE = Game(
    key="onepiece",
    name="One Piece",
    category_id=68,
    url_name="cards:playables",
    publisher="Bandai",
    rarities=("C", "UC", "R"),
    rarity_text="commons, uncommons and rares",
    finishes=("normal", "foil"),
    color_label="Color",
    colors=("Red", "Green", "Blue", "Purple", "Black", "Yellow"),
    has_patterns=False,
    full_history=True,
    wants_group=lambda group: True,
    classify_set=classify.classify_set,
    parse=_parse_onepiece,
)

POKEMON = Game(
    key="pokemon",
    name="Pokémon",
    category_id=3,
    url_name="cards:pokemon",
    publisher="The Pokémon Company",
    rarities=("C", "UC", "R", "HR"),
    rarity_text="commons, uncommons, rares and holo rares",
    finishes=("normal", "reverse", "holofoil"),
    color_label="Type",
    colors=tuple(pokemon.TYPES),
    has_patterns=True,
    full_history=False,
    wants_group=lambda group: pokemon.wants_group(group, settings.POKEMON_SINCE),
    classify_set=pokemon.classify_set,
    parse=_parse_pokemon,
)

GAMES = (ONE_PIECE, POKEMON)
BY_KEY = {game.key: game for game in GAMES}
CHOICES = [(game.key, game.name) for game in GAMES]
