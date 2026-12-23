from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q

from .classify import STANDARD_ART_VARIANTS, SetType, Variant

LISTED_RARITIES = ("C", "UC", "R")


class Rarity(models.TextChoices):
    COMMON = "C", "Common"
    UNCOMMON = "UC", "Uncommon"
    RARE = "R", "Rare"
    SUPER_RARE = "SR", "Super Rare"
    SECRET_RARE = "SEC", "Secret Rare"
    LEADER = "L", "Leader"
    PROMO = "P", "Promo"
    TREASURE_RARE = "TR", "Treasure Rare"
    DON = "DON", "DON!!"
    NONE = "", "None"


class Finish(models.TextChoices):
    NORMAL = "normal", "Normal"
    FOIL = "foil", "Foil"

    @classmethod
    def from_tcgplayer(cls, sub_type_name: str | None) -> "Finish | None":
        key = (sub_type_name or "").strip().lower()
        return cls(key) if key in cls.values else None


class Set(models.Model):
    tcgplayer_group_id = models.PositiveIntegerField(unique=True)
    code = models.CharField(max_length=32, help_text="TCGplayer abbreviation, e.g. OP09 or ST-15")
    name = models.CharField(max_length=255)
    set_type = models.CharField(max_length=16, choices=SetType.CHOICES)
    published_on = models.DateField(null=True, blank=True)
    modified_on = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-published_on", "code"]

    def __str__(self) -> str:
        return self.code


class Card(models.Model):
    """The game piece, independent of art or printing."""

    number = models.CharField(max_length=16, unique=True, help_text="e.g. OP05-067")
    name = models.CharField(max_length=255)
    card_type = models.CharField(max_length=32, blank=True)
    colors = models.CharField(max_length=128, blank=True, help_text="Slash-separated, e.g. Red/Green")
    cost = models.PositiveSmallIntegerField(null=True, blank=True)
    playable_override = models.BooleanField(
        null=True,
        blank=True,
        help_text="Leave empty to use the price threshold. Yes forces the card into the list, "
        "No keeps it out.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["number"]

    def __str__(self) -> str:
        return f"{self.number} {self.name}"

    @property
    def color_list(self) -> list[str]:
        return [c for c in self.colors.split("/") if c]


class Printing(models.Model):
    """One TCGplayer product: a specific print of a card in a specific set."""

    tcgplayer_product_id = models.PositiveIntegerField(unique=True)
    card = models.ForeignKey(Card, on_delete=models.CASCADE, related_name="printings")
    set = models.ForeignKey(Set, on_delete=models.CASCADE, related_name="printings")
    product_name = models.CharField(max_length=255, help_text="Raw TCGplayer product name")
    rarity = models.CharField(max_length=4, choices=Rarity.choices, blank=True)
    variant = models.CharField(max_length=16, choices=Variant.CHOICES)
    unrecognized_tags = models.CharField(
        max_length=255,
        blank=True,
        help_text="Name tags the classifier did not recognize; review these.",
    )
    url = models.URLField(max_length=500, blank=True)
    image_url = models.URLField(max_length=500, blank=True)
    modified_on = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["card__number", "set__published_on", "tcgplayer_product_id"]
        indexes = [models.Index(fields=["rarity", "variant"])]

    def __str__(self) -> str:
        return f"{self.product_name} [{self.set.code}]"

    @property
    def is_standard_art(self) -> bool:
        return self.variant in STANDARD_ART_VARIANTS

    @property
    def image_url_medium(self) -> str:
        return self.image_url.replace("_200w.", "_400w.") if self.image_url else ""

    @property
    def image_url_large(self) -> str:
        return self.image_url.replace("_200w.", "_in_1000x1000.") if self.image_url else ""


class FinishPriceQuerySet(models.QuerySet):
    def playables(self, min_price: Decimal | None = None) -> "FinishPriceQuerySet":
        """Standard-art C/UC/R printings that are worth more than bulk.

        A card's ``playable_override`` wins over the default threshold
        (``PLAYABLE_MIN_PRICE``). ``min_price`` is a minimum the visitor
        chose; it applies to every card, overridden or not.
        """
        threshold = settings.PLAYABLE_MIN_PRICE
        if min_price is not None:
            threshold = max(threshold, min_price)
        forced = Q(printing__card__playable_override=True)
        if min_price is not None:
            forced &= Q(market_price__gte=min_price)
        return self.filter(
            printing__rarity__in=LISTED_RARITIES,
            printing__variant__in=STANDARD_ART_VARIANTS,
            market_price__isnull=False,
        ).filter(forced | Q(printing__card__playable_override__isnull=True, market_price__gte=threshold))


class FinishPrice(models.Model):
    """Current price of one finish (normal/foil) of a printing."""

    printing = models.ForeignKey(Printing, on_delete=models.CASCADE, related_name="prices")
    finish = models.CharField(max_length=8, choices=Finish.choices)
    market_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    low_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    updated_at = models.DateTimeField()

    objects = FinishPriceQuerySet.as_manager()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["printing", "finish"], name="unique_printing_finish")]
        indexes = [models.Index(fields=["market_price"])]

    def __str__(self) -> str:
        return f"{self.printing} {self.finish}: {self.market_price}"


class PriceHistory(models.Model):
    printing = models.ForeignKey(Printing, on_delete=models.CASCADE, related_name="history")
    finish = models.CharField(max_length=8, choices=Finish.choices)
    date = models.DateField()
    market_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["printing", "finish", "date"], name="unique_printing_finish_date")
        ]
        ordering = ["printing", "finish", "date"]
        verbose_name_plural = "price history"

    def __str__(self) -> str:
        return f"{self.printing_id} {self.finish} {self.date}: {self.market_price}"


class SyncRun(models.Model):
    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        SUCCESS = "success", "Success"
        SKIPPED = "skipped", "Skipped (no new data)"
        FAILED = "failed", "Failed"

    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RUNNING)
    source_updated_at = models.DateTimeField(
        null=True, blank=True, help_text="TCGCSV's last-updated timestamp for this data"
    )
    is_partial = models.BooleanField(
        default=False, help_text="Only some sets were synced (--set); never used to skip a full sync."
    )
    stats = models.JSONField(default=dict, blank=True)
    message = models.TextField(blank=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self) -> str:
        return f"{self.started_at:%Y-%m-%d %H:%M} {self.status}"
