"""Daily sync of sets, printings and prices from TCGCSV."""

from __future__ import annotations

import logging
import traceback
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import games
from .games import Game
from .models import LISTED_RARITIES, Card, Finish, FinishPrice, PriceHistory, Printing, Set, SyncRun
from .tcgcsv import TCGCSVClient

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

    if not parsed:
        return stats

    # --- Cards -------------------------------------------------------------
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
    product_ids = [product["productId"] for product, _ in parsed]
    existing = set(
        Printing.objects.filter(tcgplayer_product_id__in=product_ids).values_list(
            "tcgplayer_product_id", flat=True
        )
    )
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
    stats["new_printings"] += len(set(product_ids) - existing)

    # --- Prices ----------------------------------------------------------
    printing_ids = dict(
        Printing.objects.filter(tcgplayer_product_id__in=product_ids).values_list(
            "tcgplayer_product_id", "id"
        )
    )
    # Listed cards' history is worth keeping for every game, the rest only where
    # the catalog is small enough.
    listable = {
        product["productId"]
        for product, item in parsed
        if item.rarity in LISTED_RARITIES and item.result.is_standard_art
    }
    current: dict[tuple[int, str], FinishPrice] = {}
    history: dict[tuple[int, str], PriceHistory] = {}
    for row in prices:
        printing_id = printing_ids.get(row.get("productId"))
        finish = Finish.from_tcgplayer(row.get("subTypeName"))
        if printing_id is None or finish is None:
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
        listed = row["productId"] in listable and market is not None and market >= settings.PLAYABLE_MIN_PRICE
        if game.full_history or listed:
            history[key] = PriceHistory(
                printing_id=printing_id, finish=finish, date=as_of.date(), market_price=market
            )

    if current:
        FinishPrice.objects.bulk_create(
            current.values(),
            update_conflicts=True,
            unique_fields=["printing", "finish"],
            update_fields=["market_price", "low_price", "updated_at"],
        )
        PriceHistory.objects.bulk_create(
            history.values(),
            update_conflicts=True,
            unique_fields=["printing", "finish", "date"],
            update_fields=["market_price"],
        )

        # A finish that dropped out of the feed must not keep its old price.
        # Only prune when the feed had prices for this set: an empty feed is
        # more likely an upstream glitch than every price disappearing.
        stale = [
            pk
            for pk, printing_id, finish in FinishPrice.objects.filter(
                printing_id__in=printing_ids.values()
            ).values_list("pk", "printing_id", "finish")
            if (printing_id, finish) not in current
        ]
        if stale:
            FinishPrice.objects.filter(pk__in=stale).delete()
            stats["stale_prices_removed"] += len(stale)
    elif printing_ids:
        log.warning("No prices in the feed for %s; keeping existing prices", set_obj)
    stats["prices"] += len(current)
    return stats


def covered_games() -> str:
    return ",".join(game.key for game in games.GAMES)


def last_full_run() -> SyncRun | None:
    """The latest run that fetched every set, whatever its outcome."""
    return SyncRun.objects.filter(is_partial=False).exclude(status=SyncRun.Status.SKIPPED).first()


def has_new_game() -> bool:
    """True when a game was added to the site and hasn't been synced yet."""
    run = last_full_run()
    return run is None or run.games != covered_games()


def _groups(client: TCGCSVClient, errors: list[str]) -> Iterator[tuple[Game, dict]]:
    """Every set to sync. A game whose set list can't be fetched doesn't stop the others."""
    for game in games.GAMES:
        try:
            groups = [group for group in client.groups(game.category_id) if game.wants_group(group)]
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
    last_full = last_full_run()
    new_game = has_new_game()
    run = SyncRun.objects.create(is_partial=bool(wanted), games=covered_games())
    stats: Counter = Counter()
    errors: list[str] = []
    try:
        source_updated = client.last_updated()
        run.source_updated_at = source_updated

        up_to_date = (
            last_full is not None
            and last_full.status == SyncRun.Status.SUCCESS
            and last_full.source_updated_at == source_updated
            and not new_game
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
                set_obj = upsert_set(game, group)
                label = set_obj.code
                stats["sets"] += 1
                if set_obj.tcgplayer_group_id not in known_groups:
                    stats["new_sets"] += 1
                    log.info("New set: %s (%s)", set_obj.code, set_obj.name)
                products = client.products(game.category_id, set_obj.tcgplayer_group_id)
                prices = client.prices(game.category_id, set_obj.tcgplayer_group_id)
                stats.update(sync_set(set_obj, products, prices, as_of=source_updated))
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
