from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django.conf import settings
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import QueryDict
from django.shortcuts import get_object_or_404, render

from . import games
from .classify import PATTERN_VARIANTS
from .games import Game
from .models import LISTED_RARITIES, Card, Finish, FinishPrice, Rarity, Set, SyncRun

SORTS = {
    "price": ("-market_price", "printing__card__number"),
    "price_asc": ("market_price", "printing__card__number"),
    "number": ("printing__card__number", "-market_price"),
    "name": ("printing__card__name", "-market_price"),
    "newest": ("-printing__set__published_on", "printing__card__number"),
}

PAGE_SIZE = 100


# Largest value FinishPrice.market_price can hold (max_digits=10, decimal_places=2).
MAX_PRICE = Decimal("99999999.99")


def last_sync() -> SyncRun | None:
    return SyncRun.objects.filter(status=SyncRun.Status.SUCCESS, is_partial=False).first()


def parse_min_price(raw: str | None, threshold: Decimal) -> Decimal | None:
    """A visitor-chosen minimum price, or None when absent or below the threshold.

    Rejects anything that isn't a finite number, and clamps to what the price
    column can hold so the query never fails validation.
    """
    try:
        value = Decimal((raw or "").strip())
    except InvalidOperation:
        return None
    if not value.is_finite() or value < threshold:
        return None
    return min(value, MAX_PRICE).quantize(Decimal("0.01"))


def playables_context(game: Game, params: QueryDict | dict, page_size: int | None = PAGE_SIZE) -> dict:
    """Everything the list page needs except the sync date. No page size means one big page."""
    threshold = settings.PLAYABLE_MIN_PRICE
    params = params if isinstance(params, QueryDict) else QueryDict(urlencode(params, doseq=True))

    selected_sets = [s for s in params.getlist("set") if s]
    selected_rarities = [r for r in params.getlist("rarity") if r in game.rarities]
    finish = params.get("finish", "")
    color = params.get("color", "")
    pattern = params.get("pattern", "") if game.has_patterns else ""
    query = params.get("q", "").strip()
    sort = params.get("sort", "price")
    if sort not in SORTS:
        sort = "price"
    min_price = parse_min_price(params.get("min"), threshold)

    base = FinishPrice.objects.playables(min_price).filter(printing__set__game=game.key)
    rows = base.select_related("printing__card", "printing__set")
    if selected_sets:
        rows = rows.filter(printing__set__code__in=selected_sets)
    if selected_rarities:
        rows = rows.filter(printing__rarity__in=selected_rarities)
    if finish in game.finishes:
        rows = rows.filter(finish=finish)
    if color in game.colors:
        rows = rows.filter(printing__card__colors__icontains=color)
    if pattern == "none":
        rows = rows.exclude(printing__variant__in=PATTERN_VARIANTS)
    elif pattern == "only":
        rows = rows.filter(printing__variant__in=PATTERN_VARIANTS)
    if query:
        rows = rows.filter(Q(printing__card__name__icontains=query) | Q(printing__card__number__iexact=query))
    rows = rows.order_by(*SORTS[sort])

    if page_size is None:
        rows = list(rows)
        page_size = max(len(rows), 1)
    page = Paginator(rows, page_size).get_page(params.get("page"))

    # Only offer sets that have something in the list.
    set_ids = base.values("printing__set_id").distinct()
    sets = Set.objects.filter(id__in=set_ids).order_by("-published_on", "code")

    querystring = params.copy()
    querystring.pop("page", None)

    return {
        "game": game,
        "games": games.GAMES,
        "page": page,
        "sets": sets,
        "rarities": [(value, label) for value, label in Rarity.choices if value in game.rarities],
        "finishes": [(value, label) for value, label in Finish.choices if value in game.finishes],
        "pattern": pattern,
        "selected_sets": selected_sets,
        "selected_rarities": selected_rarities,
        "finish": finish,
        "color": color,
        "query": query,
        "sort": sort,
        "min_price": min_price if min_price is not None else "",
        "threshold": threshold,
        "querystring": querystring.urlencode(),
    }


def playables(request, game_key):
    context = playables_context(games.BY_KEY[game_key], request.GET)
    return render(request, "cards/playables.html", {**context, "last_sync": last_sync()})


def card_detail_context(card: Card) -> dict:
    available = card.printings.all()
    if card.game == games.POKEMON.key:
        available = available.filter(set__published_on__gte=settings.POKEMON_SINCE)
    printings = list(
        available.select_related("set")
        .prefetch_related("prices")
        .order_by("set__published_on", "tcgplayer_product_id")
    )
    standard = [p for p in printings if p.is_standard_art and p.rarity in LISTED_RARITIES]
    return {
        "game": games.BY_KEY[card.game],
        "games": games.GAMES,
        "card": card,
        "standard": standard,
        "variants": [p for p in printings if p not in standard],
        "hero": (standard or printings or [None])[0],
        "threshold": settings.PLAYABLE_MIN_PRICE,
    }


def card_detail(request, slug):
    context = card_detail_context(get_object_or_404(Card, slug=slug))
    return render(request, "cards/card_detail.html", {**context, "last_sync": last_sync()})
