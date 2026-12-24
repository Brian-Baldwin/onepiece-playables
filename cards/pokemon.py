"""Turn TCGplayer's Pokémon product data into normalized card attributes.

The counterpart of :mod:`cards.classify`, which handles One Piece. Pokémon
differs in a few ways that matter here:

* Card numbers restart in every set (``003/198``), so a card is identified by
  its name and number together. Prize Pack and Trick or Trade reprints keep the
  original number, which puts them on the original card's page.
* Alternate arts have their own number and rarity. What shares a card's number
  and rarity is a holo pattern (``Master Ball Pattern``) on the normal art.
* Square brackets are part of the name: ``Boss's Orders [Ghetsis]``.
"""

from __future__ import annotations

import re
from datetime import date, datetime

from django.utils.text import slugify

from .classify import STANDARD_ART_VARIANTS, Classification, SetType, Variant

TYPES = [
    "Grass",
    "Fire",
    "Water",
    "Lightning",
    "Psychic",
    "Fighting",
    "Darkness",
    "Metal",
    "Fairy",
    "Dragon",
    "Colorless",
]

RARITY_MAP = {"Common": "C", "Uncommon": "UC", "Rare": "R", "Holo Rare": "HR", "Promo": "P"}

# Ordered (pattern, variant) rules applied to each tag, first match wins.
_TAG_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"misprint|\berror\b", re.I), Variant.MISPRINT),
    (re.compile(r"\b(jumbo|oversized)\b", re.I), Variant.OVERSIZED),
    (
        re.compile(
            r"stamp|staff|prerelease|league|\bgym\b|exclusive|championship|winner|finalist|promo", re.I
        ),
        Variant.PROMO,
    ),
    (re.compile(r"^master ball( pattern)?$", re.I), Variant.MASTER_BALL),
    (re.compile(r"^pok[eé] ball( pattern)?$", re.I), Variant.POKE_BALL),
    (re.compile(r"pattern$|^\w+ ball$|^team rocket$", re.I), Variant.PATTERN),
    (re.compile(r"cosmos", re.I), Variant.COSMOS),
    (re.compile(r"cracked ice", re.I), Variant.CRACKED_ICE),
    (re.compile(r"half-deck", re.I), Variant.REPRINT),
    (re.compile(r"holo", re.I), Variant.BASE),  # only repeats the finish: "(Holo Common)"
]

# When a product has several tags, the most specific one wins.
_PRECEDENCE = [
    Variant.MISPRINT,
    Variant.OVERSIZED,
    Variant.PROMO,
    Variant.MASTER_BALL,
    Variant.POKE_BALL,
    Variant.PATTERN,
    Variant.COSMOS,
    Variant.CRACKED_ICE,
    Variant.REPRINT,
    Variant.BASE,
]

# Tags that tell apart cards sharing a name; kept in the name, not flagged for review.
_NAME_TAG = re.compile(r"^(professor \w+|cyrus|ghetsis|corbeau|lysandre|left|right|peelable ditto)$", re.I)
_DISAMBIGUATOR = re.compile(r"^#?\d+$")
_TAG = re.compile(r"\s*(?:\(([^()]*)\)|\[([^\[\]]*)\])")
_NUMBER_SUFFIX = re.compile(r"\s+-\s+(?:[A-Z]{2,4} )?[A-Z]*\d+[a-z]?(?:/[A-Z]*\d+)?(?=\s|$)")

_SKIPPED_SETS = re.compile(r"world championship decks|jumbo cards", re.I)


def wants_group(group: dict, since: date) -> bool:
    """Whether to sync a TCGplayer group at all.

    Groups without a release date, many of them vintage, are given the time of
    the feed instead (``2026-12-23T20:00:05.6397444Z``); real dates are midnight.
    """
    if _SKIPPED_SETS.search(group.get("name") or ""):
        return False
    day, _, time = (group.get("publishedOn") or "").partition("T")
    if not day or time.strip("0:.Z"):
        return False
    return datetime.fromisoformat(day).date() >= since


def classify_set(_abbreviation: str, name: str) -> str:
    if re.search(r"promo|exclusive|first partner|player placement", name, re.I):
        return SetType.PROMO
    if re.search(r"battle academy|my first battle|game classic", name, re.I):
        return SetType.OTHER
    if re.search(r"trainer kit", name, re.I):
        return SetType.STARTER
    if re.search(r"prize pack|trick or trade", name, re.I):
        return SetType.EXTRA
    return SetType.BOOSTER


def classify_name(name: str, *, promo_set: bool = False) -> Classification:
    variants: list[str] = []
    unrecognized: list[str] = []

    def replace(match: re.Match[str]) -> str:
        tag = (match.group(1) or match.group(2) or "").strip()
        if _DISAMBIGUATOR.match(tag):
            return ""
        if _NAME_TAG.match(tag):
            return match.group(0)
        for pattern, variant in _TAG_RULES:
            if pattern.search(tag):
                variants.append(variant)
                return ""
        unrecognized.append(tag)
        return match.group(0)

    clean = _NUMBER_SUFFIX.sub("", _TAG.sub(replace, name))
    clean = re.sub(r"\s+", " ", clean).strip()

    variant = min(variants, key=_PRECEDENCE.index) if variants else Variant.BASE
    if promo_set and variant in STANDARD_ART_VARIANTS:
        variant = Variant.PROMO
    return Classification(variant=variant, clean_name=clean, unrecognized_tags=unrecognized)


def card_slug(name: str, number: str) -> str:
    """``Snorlax`` ``131/185`` -> ``snorlax-131-185``"""
    return f"{slugify(name)[:100]}-{slugify(number.replace('/', '-'))}".strip("-")


def split_card_type(value: str | None) -> tuple[str, str]:
    """TCGplayer's "Card Type" as (card type, slash-separated energy types).

    It holds the energy type for Pokémon and the kind of card for the rest,
    spelled in several ways over the years.
    """
    value = (value or "").strip()
    words = ["Darkness" if word == "Dark" else word for word in value.split()]
    if words and all(word in TYPES for word in words):
        return "Pokémon", "/".join(words)
    if value.endswith("Energy"):
        return ("Basic Energy" if value.startswith("Basic") else "Special Energy"), ""
    kind = re.sub(r"^Trainer\s*[-—]\s*", "", value)
    return re.sub(r"^Pok[eé]mon Tool$", "Tool", kind), ""
