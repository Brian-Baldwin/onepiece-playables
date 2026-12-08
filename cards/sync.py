"""Daily sync of sets, printings and prices from TCGCSV."""

from __future__ import annotations

import logging
import re
import traceback
from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from .classify import PROMO_SET_TYPES, classify_name, classify_set, is_card_number, normalize_rarity
from .models import Card, Finish, FinishPrice, PriceHistory, Printing, Set, SyncRun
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


def _cost(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _is_home_set(set_code: str, number: str) -> bool:
    """True when the printing is from the set the card number belongs to.

    OP05-067 is home in OP05; ST01-006 in ST-01; EB04-012 in OP14-EB04.
    """
    prefix = number.split("-", 1)[0]
    codes = re.findall(r"[A-Z]+\d+", set_code.upper().replace("-", ""))
    return prefix in codes


def upsert_set(group: dict) -> Set:
    published = _datetime(group.get("publishedOn"))
    set_obj, _ = Set.objects.update_or_create(
        tcgplayer_group_id=group["groupId"],
        defaults={
            "code": (group.get("abbreviation") or str(group["groupId"]))[:32],
            "name": (group.get("name") or "")[:255],
            "set_type": classify_set(group.get("abbreviation", ""), group.get("name", "")),
            "published_on": published.date() if published else None,
            "modified_on": _datetime(group.get("modifiedOn")),
        },
    )
    return set_obj


@transaction.atomic
def sync_set(set_obj: Set, products: Iterable[dict], prices: Iterable[dict], as_of: datetime) -> Counter:
    stats: Counter = Counter()
    promo_set = set_obj.set_type in PROMO_SET_TYPES
    now = timezone.now()

    # --- Parse products --------------------------------------------------
    parsed = []
    for product in products:
        ext = _extended(product)
        number = (ext.get("Number") or "").strip()
        if not is_card_number(number):
            stats["skipped_non_card"] += 1  # sealed product, DON!! cards, oddities
            continue
        result = classify_name(product["name"], number, promo_set=promo_set)
        if result.unrecognized_tags:
            stats["unrecognized"] += 1
            log.info("Unrecognized tags %s in %r (%s)", result.unrecognized_tags, product["name"], set_obj)
        parsed.append((product, ext, number, result))

    if not parsed:
        return stats

    # --- Cards -------------------------------------------------------------
    # Card attributes come from the printing in the card's home set (OP05-067
    # from OP05) with standard art. Other printings only create missing cards.
    home_cards: dict[str, Card] = {}
    other_cards: dict[str, Card] = {}
    for _product, ext, number, result in parsed:
        card = Card(
            number=number,
            name=result.clean_name[:255],
            card_type=(ext.get("CardType") or "")[:32],
            colors="/".join(c for c in (ext.get("Color") or "").split(";") if c)[:128],
            cost=_cost(ext.get("Cost")),
        )
        if result.is_standard_art and _is_home_set(set_obj.code, number):
            home_cards.setdefault(number, card)
        else:
            other_cards.setdefault(number, card)

    if home_cards:
        Card.objects.bulk_create(
            home_cards.values(),
            update_conflicts=True,
            unique_fields=["number"],
            update_fields=["name", "card_type", "colors", "cost", "updated_at"],
        )
    missing = [c for n, c in other_cards.items() if n not in home_cards]
    if missing:
        Card.objects.bulk_create(missing, ignore_conflicts=True)

    numbers = {number for _, _, number, _ in parsed}
    card_ids = dict(Card.objects.filter(number__in=numbers).values_list("number", "id"))

    # --- Printings -------------------------------------------------------
    product_ids = [product["productId"] for product, *_ in parsed]
    existing = set(
        Printing.objects.filter(tcgplayer_product_id__in=product_ids).values_list(
            "tcgplayer_product_id", flat=True
        )
    )
    printings = [
        Printing(
            tcgplayer_product_id=product["productId"],
            card_id=card_ids[number],
            set=set_obj,
            product_name=product["name"][:255],
            rarity=normalize_rarity(ext.get("Rarity")),
            variant=result.variant,
            unrecognized_tags=", ".join(result.unrecognized_tags)[:255],
            url=(product.get("url") or "")[:500],
            image_url=(product.get("imageUrl") or "")[:500],
            modified_on=_datetime(product.get("modifiedOn")),
        )
        for product, ext, number, result in parsed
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


def run_sync(
    client: TCGCSVClient | None = None,
    *,
    force: bool = False,
    only_sets: list[str] | None = None,
) -> SyncRun:
    """Sync everything from TCGCSV and record the outcome as a SyncRun.

    Skips the work when TCGCSV has not published new data since the last
    successful full run, unless ``force`` is set. A failure in one set is
    recorded and the remaining sets still sync; the run is then marked failed.
    ``only_sets`` limits the run to those set codes; such a partial run is
    never used to skip a later full run.
    """
    client = client or TCGCSVClient()
    wanted = {code.strip().upper() for code in only_sets or [] if code.strip()}
    run = SyncRun.objects.create(is_partial=bool(wanted))
    stats: Counter = Counter()
    errors: list[str] = []
    try:
        source_updated = client.last_updated()
        run.source_updated_at = source_updated

        last_full = (
            SyncRun.objects.filter(status=SyncRun.Status.SUCCESS, is_partial=False).exclude(pk=run.pk).first()
        )
        if not force and not wanted and last_full and last_full.source_updated_at == source_updated:
            run.status = SyncRun.Status.SKIPPED
            run.message = f"TCGCSV data unchanged since {source_updated:%Y-%m-%d %H:%M} UTC"
            return run

        matched: set[str] = set()
        known_groups = set(Set.objects.values_list("tcgplayer_group_id", flat=True))
        for group in client.groups():
            code = (group.get("abbreviation") or "").strip().upper()
            if wanted and code not in wanted:
                continue
            matched.add(code)
            label = code or str(group.get("groupId", "?"))
            try:
                set_obj = upsert_set(group)
                label = set_obj.code
                stats["sets"] += 1
                if set_obj.tcgplayer_group_id not in known_groups:
                    stats["new_sets"] += 1
                    log.info("New set: %s (%s)", set_obj.code, set_obj.name)
                products = client.products(set_obj.tcgplayer_group_id)
                prices = client.prices(set_obj.tcgplayer_group_id)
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
