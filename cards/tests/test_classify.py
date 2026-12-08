import pytest

from cards.classify import (
    SetType,
    Variant,
    classify_name,
    classify_set,
    is_card_number,
    normalize_rarity,
)


@pytest.mark.parametrize(
    ("name", "number", "variant", "clean"),
    [
        # Plain and disambiguated base printings
        ("Pierre", "OP09-110", Variant.BASE, "Pierre"),
        ("Trafalgar Law (069)", "OP09-069", Variant.BASE, "Trafalgar Law"),
        ("Izo (OP03-003) (Jolly Roger Foil)", "OP03-003", Variant.FOIL_TREATMENT, "Izo"),
        ("Nami - OP01-016 (Luffy Deck)", "OP01-016", Variant.REPRINT, "Nami"),
        ("Otama (Reprint)", "OP01-006", Variant.REPRINT, "Otama"),
        (
            "Just Shut Up and Come with Us!!!! (Pirate Foil)",
            "OP08-020",
            Variant.FOIL_TREATMENT,
            "Just Shut Up and Come with Us!!!!",
        ),
        # Art variants
        ("Uta (Parallel)", "OP09-002", Variant.PARALLEL, "Uta"),
        ("Shanks (004) (Alternate Art)", "OP09-004", Variant.ALT_ART, "Shanks"),
        ("Zoro-Juurou (SP)", "OP05-067", Variant.SP, "Zoro-Juurou"),
        ("Shanks (004) (Manga)", "OP09-004", Variant.MANGA, "Shanks"),
        ("Buggy (051) (Wanted Poster)", "OP09-051", Variant.WANTED_POSTER, "Buggy"),
        ("Kalifa (Full Art)", "OP03-060", Variant.FULL_ART, "Kalifa"),
        ("Radical Beam!! (Textured Foil)", "OP01-029", Variant.TEXTURED, "Radical Beam!!"),
        ("Zoro-Juurou (ST18-004) (TR)", "ST18-004", Variant.TREASURE_RARE, "Zoro-Juurou"),
        ("Kingdew (Pandaman Art)", "OP17-001", Variant.ALT_ART, "Kingdew"),
        ("Nico Robin (033) (O-Robi Misprint)", "EB05-033", Variant.MISPRINT, "Nico Robin"),
        # The most specific tag wins
        ("Portgas.D.Ace (Parallel) (Manga) (Alternate Art)", "OP02-013", Variant.MANGA, "Portgas.D.Ace"),
        ("Buggy - OP09-051 (SP) (Gold)", "OP09-051", Variant.SP, "Buggy"),
        # Promos
        ("Killer (Judge Pack Vol. 3)", "OP01-001", Variant.PROMO, "Killer"),
        ("Brannew (Online Regional 2024) [Participant]", "OP02-001", Variant.PROMO, "Brannew"),
        ("Monkey.D.Luffy (Dash Pack)", "OP04-001", Variant.PROMO, "Monkey.D.Luffy"),
        ("Squard (Box Topper)", "OP02-001", Variant.PROMO, "Squard"),
        ("Usopp (Demo Deck)", "OP01-004", Variant.PROMO, "Usopp"),
        ("Nami (Ultra Deck)", "OP01-016", Variant.PROMO, "Nami"),
        ("Koby (Starter Deck)", "ST06-001", Variant.PROMO, "Koby"),
        # Real name parts are kept
        ("Mr.1 (Daz.Bonez)", "OP01-083", Variant.BASE, "Mr.1 (Daz.Bonez)"),
        ("Miss Doublefinger(Zala) (Reprint)", "OP01-080", Variant.REPRINT, "Miss Doublefinger(Zala)"),
        ("Mr.3(Galdino) - PRB02-009 (Alternate Art)", "PRB02-009", Variant.ALT_ART, "Mr.3(Galdino)"),
    ],
)
def test_classify_name(name, number, variant, clean):
    result = classify_name(name, number)
    assert result.variant == variant
    assert result.clean_name == clean


def test_known_name_tags_are_not_reported():
    assert classify_name("Mr.1 (Daz.Bonez)", "OP01-083").unrecognized_tags == []  # pylint: disable=use-implicit-booleaness-not-comparison


def test_unknown_tags_are_kept_and_reported():
    result = classify_name("Sleeptids (These Things Are a Vision of the World...)", "OP18-050")
    assert result.variant == Variant.BASE
    assert result.clean_name == "Sleeptids (These Things Are a Vision of the World...)"
    assert result.unrecognized_tags == ["These Things Are a Vision of the World..."]


def test_promo_set_turns_standard_art_into_promo():
    assert classify_name("Nami", "OP01-016", promo_set=True).variant == Variant.PROMO
    # A more specific art variant is kept.
    assert classify_name("Nami (Alternate Art)", "OP01-016", promo_set=True).variant == Variant.ALT_ART


def test_standard_art():
    assert classify_name("Otama (Reprint)", "OP01-006").is_standard_art
    assert not classify_name("Uta (Parallel)", "OP09-002").is_standard_art


@pytest.mark.parametrize(
    ("abbr", "name", "expected"),
    [
        ("OP09", "OP09: Emperors in the New World", SetType.BOOSTER),
        ("OP14-EB04", "OP14-EB04: The Azure Sea's Seven", SetType.BOOSTER),
        ("EB02", "EB02: Extra Booster Anime 25th Collection", SetType.EXTRA),
        ("PRB01", "PRB01: Premium Booster -The Best-", SetType.PREMIUM),
        ("ST-15", "ST-15: Starter Deck 15 RED Edward.Newgate", SetType.STARTER),
        ("LT01", "LT01: Learn Together Deck Set", SetType.STARTER),
        ("SD01", "SD01: Set Sail Deck Set", SetType.STARTER),
        ("OP10 RE", "OP10: Royal Blood Release Event Cards", SetType.EVENT),
        ("OP07 PRE", "OP07: 500 Years in the Future Release Event Cards", SetType.EVENT),
        ("OP05 ANN", "OP05: Release Event Cards (1st Anniversary Tournament)", SetType.EVENT),
        ("ST-01 PRE", "ST-01: Starter Deck 1 (Super Pre-Release Edition)", SetType.EVENT),
        ("OP-PR", "One Piece Promotion Cards", SetType.PROMO),
        ("OP-CS", "One Piece Collection Sets", SetType.OTHER),
    ],
)
def test_classify_set(abbr, name, expected):
    assert classify_set(abbr, name) == expected


def test_card_numbers_and_rarity():
    assert is_card_number("OP05-067")
    assert is_card_number("PRB01-001")
    assert is_card_number("P-053")
    assert not is_card_number("1/1000")
    assert not is_card_number(None)
    assert normalize_rarity("PR") == "P"
    assert normalize_rarity("DON!!") == "DON"
    assert normalize_rarity(None) == ""
