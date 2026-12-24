"""Turn TCGplayer's One Piece product data into normalized card attributes.

TCGplayer encodes variant information in the product *name* as parenthesized
tags, e.g. ``"Shanks (004) (Alternate Art)"`` or ``"Zoro-Juurou (SP)"``. The
``Rarity`` field alone is not enough: an SP printing keeps the rarity of the
original card (an SP Zoro-Juurou is rarity ``R`` and costs hundreds).

Tags fall into four buckets:

* disambiguators — ``(004)``, ``(OP04-089)``: only there to tell apart cards
  that share a name; dropped from the clean name.
* variant tags — art/treatment variants such as ``Parallel`` or ``SP``.
* promo tags — event, pack and product names such as ``Judge Pack Vol. 3``.
* anything else is assumed to be part of the card's real name, e.g.
  ``Mr.1 (Daz.Bonez)``, and is reported as unrecognized so it can be reviewed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


class Variant:
    BASE = "base"
    REPRINT = "reprint"
    FOIL_TREATMENT = "foil_treatment"
    PARALLEL = "parallel"
    ALT_ART = "alt_art"
    FULL_ART = "full_art"
    TEXTURED = "textured"
    SP = "sp"
    MANGA = "manga"
    WANTED_POSTER = "wanted_poster"
    TREASURE_RARE = "tr"
    SERIAL = "serial"
    PROMO = "promo"
    MISPRINT = "misprint"
    OVERSIZED = "oversized"
    # Pokémon holo patterns on a card's normal art
    MASTER_BALL = "master_ball"
    POKE_BALL = "poke_ball"
    PATTERN = "pattern"
    COSMOS = "cosmos"
    CRACKED_ICE = "cracked_ice"

    CHOICES = [
        (BASE, "Base"),
        (REPRINT, "Reprint"),
        (FOIL_TREATMENT, "Foil treatment"),
        (PARALLEL, "Parallel"),
        (ALT_ART, "Alternate art"),
        (FULL_ART, "Full art"),
        (TEXTURED, "Textured"),
        (SP, "SP"),
        (MANGA, "Manga"),
        (WANTED_POSTER, "Wanted poster"),
        (TREASURE_RARE, "Treasure rare"),
        (SERIAL, "Serial numbered"),
        (PROMO, "Promo"),
        (MISPRINT, "Misprint"),
        (OVERSIZED, "Oversized"),
        (MASTER_BALL, "Master Ball pattern"),
        (POKE_BALL, "Poké Ball pattern"),
        (PATTERN, "Other pattern"),
        (COSMOS, "Cosmos holo"),
        (CRACKED_ICE, "Cracked ice holo"),
    ]


# Special holo patterns, only used for Pokémon.
PATTERN_VARIANTS = frozenset(
    {Variant.MASTER_BALL, Variant.POKE_BALL, Variant.PATTERN, Variant.COSMOS, Variant.CRACKED_ICE}
)

# Printings that carry the card's original art. Only these are eligible for
# the main playables list; everything else is shown as a related printing.
STANDARD_ART_VARIANTS = frozenset({Variant.BASE, Variant.REPRINT, Variant.FOIL_TREATMENT}) | PATTERN_VARIANTS

# When a product has several tags, the most specific one wins.
_PRECEDENCE = [
    Variant.MANGA,
    Variant.SP,
    Variant.TREASURE_RARE,
    Variant.WANTED_POSTER,
    Variant.SERIAL,
    Variant.MISPRINT,
    Variant.OVERSIZED,
    Variant.TEXTURED,
    Variant.FULL_ART,
    Variant.ALT_ART,
    Variant.PARALLEL,
    Variant.PROMO,
    Variant.FOIL_TREATMENT,
    Variant.REPRINT,
    Variant.BASE,
]
_RANK = {variant: i for i, variant in enumerate(_PRECEDENCE)}

# Ordered (pattern, variant) rules applied to each tag, first match wins.
_TAG_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bmanga\b", re.I), Variant.MANGA),
    (re.compile(r"^sp$", re.I), Variant.SP),
    (re.compile(r"^tr$", re.I), Variant.TREASURE_RARE),
    (re.compile(r"wanted poster", re.I), Variant.WANTED_POSTER),
    (re.compile(r"serial numbered", re.I), Variant.SERIAL),
    (re.compile(r"misprint", re.I), Variant.MISPRINT),
    (re.compile(r"\b(jumbo|oversized)\b", re.I), Variant.OVERSIZED),
    (re.compile(r"promo reprint", re.I), Variant.PROMO),
    (re.compile(r"jolly roger foil|pirate foil", re.I), Variant.FOIL_TREATMENT),
    (re.compile(r"textured", re.I), Variant.TEXTURED),
    (re.compile(r"full art", re.I), Variant.FULL_ART),
    (re.compile(r"alternate art|alt[ -]art|super-alt|pandaman art|artwork", re.I), Variant.ALT_ART),
    (re.compile(r"parallel", re.I), Variant.PARALLEL),
    (re.compile(r"\breprint\b", re.I), Variant.REPRINT),
    # Deck-set reprints: "(Luffy Deck)", "(Zoro Deck)" in Learn Together / Set Sail sets.
    # Demo, ultra and starter decks are promo products, handled by the promo rule below.
    (re.compile(r"^(?!(demo|ultra|starter)\b)[\w.\- ]+ deck$", re.I), Variant.REPRINT),
    (
        re.compile(
            r"pack|promo|championship|regional|tournament|\bcup\b|event|winner|finalist|"
            r"participa|anniversary|\bset\b|\bbox\b|collection|playmat|celebration|judge|"
            r"\btop \d+|place|trophy|party|expo|gen con|convention|campaign|\bfest\b|"
            r"magazine|kuji|sound loader|battle|league|x one piece|one piece day|new year|"
            r"pre-release|exclusive|limited|card set|retail|leader card|certificate|"
            r"heroine|special|\bstore\b|stamped|signature|\bgold\b|film red|demo deck|"
            r"ultra deck|starter deck|binder|round 1|basketball|\barc\b|coliseum|\bsilver\b",
            re.I,
        ),
        Variant.PROMO,
    ),
]

# Parenthesized parts of real card names (mostly Baroque Works codenames).
# Kept in the name without being reported as unrecognized.
KNOWN_NAME_TAGS = frozenset(
    {
        "babe",
        "bentham",
        "brownbeard",
        "daz.bonez",
        "drophy",
        "galdino",
        "gem",
        "grandma nyon",
        "marianne",
        "mikita",
        "navy",
        "zala",
    }
)

_CARD_NUMBER = re.compile(r"^[A-Z]{1,4}\d{0,2}-\d{3}$")
_DISAMBIGUATOR = re.compile(r"^(\d{3,4}|[A-Z]{1,4}\d{0,2}-\d{3})$")
_TAG = re.compile(r"\s*\(([^()]*)\)")
_BRACKET = re.compile(r"\s*\[[^\]]*\]")
_NUMBER_SUFFIX = re.compile(r"\s+-\s+[A-Z]{1,4}\d{0,2}-\d{3}\b")

RARITY_MAP = {
    "C": "C",
    "UC": "UC",
    "R": "R",
    "SR": "SR",
    "SEC": "SEC",
    "L": "L",
    "TR": "TR",
    "PR": "P",
    "DON!!": "DON",
}


@dataclass
class Classification:
    variant: str
    clean_name: str
    unrecognized_tags: list[str] = field(default_factory=list)

    @property
    def is_standard_art(self) -> bool:
        return self.variant in STANDARD_ART_VARIANTS


def is_card_number(value: str | None) -> bool:
    return bool(value and _CARD_NUMBER.match(value))


def normalize_rarity(value: str | None) -> str:
    return RARITY_MAP.get((value or "").strip(), "")


def classify_tag(tag: str) -> str | None:
    """Return the variant a tag implies, or None if it isn't a known tag."""
    for pattern, variant in _TAG_RULES:
        if pattern.search(tag):
            return variant
    return None


def classify_name(name: str, number: str | None = None, *, promo_set: bool = False) -> Classification:
    """Classify a TCGplayer product name.

    ``promo_set`` marks products from promo/event/other sets: their
    standard-art printings are promos (stamped, event-only), not playable
    copies a player would normally buy.
    """
    variants: list[str] = []
    unrecognized: list[str] = []

    def replace(match: re.Match[str]) -> str:
        tag = match.group(1).strip()
        if _DISAMBIGUATOR.match(tag) or (number and tag == number):
            return ""
        variant = classify_tag(tag)
        if variant is None:
            # Part of the card's real name, e.g. "Mr.1 (Daz.Bonez)".
            if tag.lower() not in KNOWN_NAME_TAGS:
                unrecognized.append(tag)
            return match.group(0)
        variants.append(variant)
        return ""

    clean = _TAG.sub(replace, name)
    if _BRACKET.search(clean):
        variants.append(Variant.PROMO)  # "[Participant]", "[Winner]", ...
        clean = _BRACKET.sub("", clean)
    clean = _NUMBER_SUFFIX.sub("", clean)
    clean = re.sub(r"\s+", " ", clean).strip()

    variant = min(variants, key=_RANK.__getitem__) if variants else Variant.BASE
    if promo_set and variant in STANDARD_ART_VARIANTS:
        variant = Variant.PROMO

    return Classification(variant=variant, clean_name=clean, unrecognized_tags=unrecognized)


class SetType:
    BOOSTER = "booster"
    EXTRA = "extra"
    PREMIUM = "premium"
    STARTER = "starter"
    EVENT = "event"
    PROMO = "promo"
    OTHER = "other"

    CHOICES = [
        (BOOSTER, "Booster"),
        (EXTRA, "Extra booster"),
        (PREMIUM, "Premium booster"),
        (STARTER, "Starter / deck set"),
        (EVENT, "Release event"),
        (PROMO, "Promo"),
        (OTHER, "Other"),
    ]


# Printings from these sets are always treated as promos.
PROMO_SET_TYPES = frozenset({SetType.EVENT, SetType.PROMO, SetType.OTHER})


def classify_set(abbreviation: str, name: str) -> str:
    abbr = (abbreviation or "").upper().strip()
    if re.search(r"\s(RE|PRE|ANN)$", abbr) or "release event" in name.lower():
        return SetType.EVENT
    if abbr == "OP-PR":
        return SetType.PROMO
    if re.match(r"^OP\d+", abbr):
        return SetType.BOOSTER
    if abbr.startswith("EB"):
        return SetType.EXTRA
    if abbr.startswith("PRB"):
        return SetType.PREMIUM
    if re.match(r"^(ST|SD|LT)-?\d+", abbr):
        return SetType.STARTER
    return SetType.OTHER
