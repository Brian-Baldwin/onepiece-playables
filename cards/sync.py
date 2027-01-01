"""Daily sync of sets, printings and prices from TCGCSV."""

from __future__ import annotations

import logging
import traceback
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from . import games, pokemon
from .classify import SetType
from .games import Game, ParsedCard
from .models import Card, Finish, FinishPrice, PriceHistory, Printing, Set, SyncRun
from .tcgcsv import TCGCSVClient, TCGCSVError

log = logging.getLogger(__name__)

CENT = Decimal("0.01")


def _price(value) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value)).quantize(CENT)
    except (InvalidOperation, ValueError):
        return None


def _datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.UTC)
    return parsed


def _extended(product: dict) -> dict[str, str]:
    return {item["name"]: item.get("value") for item in product.get("extendedData") or []}


def upsert_set(game: Game, group: dict) -> Set:
    published = _datetime(group.get("publishedOn"))
    set_obj, _ = Set.objects.update_or_create(
        tcgplayer_group_id=group["groupId"],
        defaults={
            "game": game.key,
            "code": (group.get("abbreviation") or str(group["groupId"]))[:32],
            "name": (group.get("name") or "")[:255],
            "set_type": game.classify_set(group.get("abbreviation") or "", group.get("name") or ""),
            "published_on": published.date() if published else None,
            "modified_on": _datetime(group.get("modifiedOn")),
        },
    )
    return set_obj


def _keep_pokemon_slugs(parsed: list[tuple[dict, ParsedCard]], existing: dict[int, tuple[str, str]]) -> None:
    """Recognize corrected names by product ID and number, keeping the original card URL."""
    aliases: dict[str, set[str]] = {}
    new_items = []
    for product, item in parsed:
        previous = existing.get(product["productId"])
        if previous and previous[0] == item.number:
            aliases.setdefault(item.slug, set()).add(previous[1])
            item.slug = previous[1]
        else:
            new_items.append(item)

    # A new reprint may arrive in another set after the original was renamed.
    new_numbers = {item.number for item in new_items}
    cards = Card.objects.filter(game=games.POKEMON.key, number__in=new_numbers)
    for number, name, slug in cards.values_list("number", "name", "slug"):
        aliases.setdefault(pokemon.card_slug(name, number), set()).add(slug)

    for item in new_items:
        if matches := aliases.get(item.slug):
            if len(matches) > 1:
                raise TCGCSVError(f"Ambiguous card identity for {item.slug}")
            item.slug = next(iter(matches))


@transaction.atomic
def sync_set(set_obj: Set, products: Iterable[dict], prices: Iterable[dict], as_of: datetime) -> Counter:
    stats: Counter = Counter()
    game = games.BY_KEY[set_obj.game]
    now = timezone.now()

    # --- Parse products --------------------------------------------------
    parsed = []
    for product in products:
        item = game.parse(product, _extended(product), set_obj.code, set_obj.set_type)
        if item is None:
            stats["skipped_non_card"] += 1
            continue
        result = item.result
        if result.unrecognized_tags:
            stats["unrecognized"] += 1
            log.info("Unrecognized tags %s in %r (%s)", result.unrecognized_tags, product["name"], set_obj)
        parsed.append((product, item))

    set_prices = FinishPrice.objects.filter(printing__set=set_obj)
    if not parsed:
        if set_prices.exists():
            raise TCGCSVError("No card products for a previously priced set")
        return stats

    # --- Cards -------------------------------------------------------------
    product_ids = [product["productId"] for product, _ in parsed]
    existing = {
        pid: (number, slug)
        for pid, number, slug in Printing.objects.filter(
            tcgplayer_product_id__in=product_ids, card__game=game.key
        ).values_list("tcgplayer_product_id", "card__number", "card__slug")
    }
    if game == games.POKEMON:
        _keep_pokemon_slugs(parsed, existing)

    # Card attributes come from the printing in the card's home set (OP05-067
    # from OP05) with standard art. Other printings only create missing cards.
    home_cards: dict[str, Card] = {}
    other_cards: dict[str, Card] = {}
    for _product, item in parsed:
        card = Card(
            game=game.key,
            slug=item.slug,
            number=item.number,
            name=item.result.clean_name[:255],
            card_type=item.card_type[:32],
            colors=item.colors[:128],
            cost=item.cost,
        )
        if item.is_home and item.result.is_standard_art:
            home_cards.setdefault(item.slug, card)
        else:
            other_cards.setdefault(item.slug, card)

    if home_cards:
        Card.objects.bulk_create(
            home_cards.values(),
            update_conflicts=True,
            unique_fields=["slug"],
            update_fields=["name", "card_type", "colors", "cost", "updated_at"],
        )
    missing = [card for slug, card in other_cards.items() if slug not in home_cards]
    if missing:
        Card.objects.bulk_create(missing, ignore_conflicts=True)

    slugs = {item.slug for _, item in parsed}
    card_ids = dict(Card.objects.filter(slug__in=slugs).values_list("slug", "id"))

    # --- Printings -------------------------------------------------------
    printings = [
        Printing(
            tcgplayer_product_id=product["productId"],
            card_id=card_ids[item.slug],
            set=set_obj,
            product_name=product["name"][:255],
            rarity=item.rarity,
            variant=item.result.variant,
            unrecognized_tags=", ".join(item.result.unrecognized_tags)[:255],
            url=(product.get("url") or "")[:500],
            image_url=(product.get("imageUrl") or "")[:500],
            modified_on=_datetime(product.get("modifiedOn")),
        )
        for product, item in parsed
    ]
    Printing.objects.bulk_create(
        printings,
        update_conflicts=True,
        unique_fields=["tcgplayer_product_id"],
        update_fields=[
            "card",
            "set",
            "product_name",
            "rarity",
            "variant",
            "unrecognized_tags",
            "url",
            "image_url",
            "modified_on",
            "updated_at",
        ],
    )
    stats["printings"] += len(printings)
    stats["new_printings"] += len(set(product_ids) - existing.keys())

    # --- Prices ----------------------------------------------------------
    printing_ids = dict(
        Printing.objects.filter(tcgplayer_product_id__in=product_ids).values_list(
            "tcgplayer_product_id", "id"
        )
    )
    current: dict[tuple[int, str], FinishPrice] = {}
    unmatched_products = set()
    for row in prices:
        printing_id = printing_ids.get(row.get("productId"))
        if printing_id is None:
            unmatched_products.add(row.get("productId"))
            continue
        finish = Finish.from_tcgplayer(row.get("subTypeName"))
        if finish is None:
            continue
        market = _price(row.get("marketPrice"))
        key = (printing_id, finish)
        current[key] = FinishPrice(
            printing_id=printing_id,
            finish=finish,
            market_price=market,
            low_price=_price(row.get("lowPrice")),
            updated_at=now,
        )

    # Sealed products can have prices too. A price for a previously tracked
    # card missing from the product feed, however, indicates an incomplete feed.
    if (
        unmatched_products
        and set_prices.filter(printing__tcgplayer_product_id__in=unmatched_products).exists()
    ):
        raise TCGCSVError("Missing products for previously tracked prices")

    if current:
        FinishPrice.objects.bulk_create(
            current.values(),
            update_conflicts=True,
            unique_fields=["printing", "finish"],
            update_fields=["market_price", "low_price", "updated_at"],
        )
        # Reconcile every printing in the set, including retired products.
        # Keep the printing and its history so it can return under the same ID.
        stale = [
            pk
            for pk, printing_id, finish in set_prices.values_list("pk", "printing_id", "finish")
            if (printing_id, finish) not in current
        ]
        if stale:
            FinishPrice.objects.filter(pk__in=stale).delete()
            stats["stale_prices_removed"] += len(stale)

        history = set_prices if game.full_history else set_prices.playables()
        PriceHistory.objects.bulk_create(
            [
                PriceHistory(printing_id=pid, finish=finish, date=as_of.date(), market_price=market)
                for pid, finish, market in history.values_list("printing_id", "finish", "market_price")
            ],
            update_conflicts=True,
            unique_fields=["printing", "finish", "date"],
            update_fields=["market_price"],
        )
    elif set_prices.exists():
        raise TCGCSVError("No usable prices for a previously priced set")
    stats["prices"] += len(current)
    return stats


def covered_games() -> str:
    return ",".join(game.key for game in games.GAMES)


def latest_attempt() -> SyncRun | None:
    """A targeted run can change prices even when the last full run succeeded."""
    return SyncRun.objects.exclude(status=SyncRun.Status.SKIPPED).order_by("-started_at", "-pk").first()


def covers_all_games(run: SyncRun | None) -> bool:
    """Only a complete, successful snapshot can be reused for a rebuild."""
    return (
        run is not None
        and not run.is_partial
        and run.status == SyncRun.Status.SUCCESS
        and run.games == covered_games()
    )


def _groups(client: TCGCSVClient, errors: list[str]) -> Iterator[tuple[Game, dict]]:
    """Every set to sync. A game whose set list can't be fetched doesn't stop the others."""
    for game in games.GAMES:
        try:
            feed = client.groups(game.category_id)
            if not feed:
                raise TCGCSVError("Empty group feed")
            groups = [group for group in feed if game.wants_group(group)]
            if game == games.POKEMON:
                # Resolve home-set name corrections before linking new reprints.
                groups.sort(
                    key=lambda g: (
                        pokemon.classify_set(g.get("abbreviation") or "", g.get("name") or "")
                        != SetType.BOOSTER
                    )
                )
        except Exception as exc:  # pylint: disable=broad-exception-caught
            log.exception("Could not list the %s sets", game.name)
            errors.append(f"{game.name}: {exc}")
            continue
        for group in groups:
            yield game, group


def run_sync(
    client: TCGCSVClient | None = None,
    *,
    force: bool = False,
    only_sets: list[str] | None = None,
) -> SyncRun:
    """Sync everything from TCGCSV and record the outcome as a SyncRun.

    Skips the work when TCGCSV has not published new data since the last
    full run, provided that one succeeded, unless ``force`` is set. A failure in one set is
    recorded and the remaining sets still sync; the run is then marked failed.
    ``only_sets`` limits the run to those set codes; such a partial run is
    never used to skip a later full run.
    """
    client = client or TCGCSVClient()
    wanted = {code.strip().upper() for code in only_sets or [] if code.strip()}
    previous = latest_attempt()
    run = SyncRun.objects.create(is_partial=bool(wanted), games=covered_games())
    stats: Counter = Counter()
    errors: list[str] = []
    try:
        source_updated = client.last_updated()
        run.source_updated_at = source_updated

        if SyncRun.objects.filter(
            status=SyncRun.Status.SUCCESS, source_updated_at__gt=source_updated
        ).exists():
            raise TCGCSVError("Source timestamp predates the latest successful sync")

        up_to_date = (
            previous is not None
            and covers_all_games(previous)
            and previous.source_updated_at == source_updated
        )
        if up_to_date and not force and not wanted:
            run.status = SyncRun.Status.SKIPPED
            run.message = f"TCGCSV data unchanged since {source_updated:%Y-%m-%d %H:%M} UTC"
            return run

        matched: set[str] = set()
        known_groups = set(Set.objects.values_list("tcgplayer_group_id", flat=True))
        for game, group in _groups(client, errors):
            code = (group.get("abbreviation") or "").strip().upper()
            if wanted and code not in wanted:
                continue
            matched.add(code)
            label = code or str(group.get("groupId", "?"))
            try:
                group_id = group["groupId"]
                products = client.products(game.category_id, group_id)
                prices = client.prices(game.category_id, group_id)
                with transaction.atomic():
                    set_obj = upsert_set(game, group)
                    stats.update(sync_set(set_obj, products, prices, as_of=source_updated))
                stats["sets"] += 1
                if set_obj.tcgplayer_group_id not in known_groups:
                    stats["new_sets"] += 1
                    log.info("New set: %s (%s)", set_obj.code, set_obj.name)
            except Exception as exc:  # pylint: disable=broad-exception-caught  # keep going; report at the end
                log.exception("Sync failed for set %s", label)
                errors.append(f"{label}: {exc}")

        for code in sorted(wanted - matched):
            errors.append(f"{code}: no TCGCSV set has this code")

        run.status = SyncRun.Status.FAILED if errors else SyncRun.Status.SUCCESS
        run.message = "\n".join(errors)
    except Exception:  # pylint: disable=broad-exception-caught
        run.status = SyncRun.Status.FAILED
        run.message = traceback.format_exc()
        log.exception("Sync failed")
    finally:
        run.stats = dict(stats)
        run.finished_at = timezone.now()
        run.save()
    return run
