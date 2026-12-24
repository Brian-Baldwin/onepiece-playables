from django.contrib import admin

from .models import Card, FinishPrice, Printing, Set, SyncRun


@admin.register(Set)
class SetAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "game", "set_type", "published_on", "tcgplayer_group_id")
    list_filter = ("game", "set_type")
    search_fields = ("code", "name")


class PrintingInline(admin.TabularInline):
    model = Printing
    fields = ("product_name", "set", "rarity", "variant", "unrecognized_tags")
    readonly_fields = fields
    extra = 0
    can_delete = False
    show_change_link = True


@admin.register(Card)
class CardAdmin(admin.ModelAdmin):
    list_display = ("slug", "number", "name", "game", "card_type", "colors", "playable_override")
    list_editable = ("playable_override",)
    list_filter = ("game", "playable_override", "card_type")
    search_fields = ("number", "name")
    readonly_fields = ("updated_at",)
    inlines = [PrintingInline]


class HasUnrecognizedTags(admin.SimpleListFilter):
    title = "needs review"
    parameter_name = "review"

    def lookups(self, request, model_admin):
        return [("yes", "Unrecognized name tags")]

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.exclude(unrecognized_tags="")
        return queryset


class FinishPriceInline(admin.TabularInline):
    model = FinishPrice
    fields = ("finish", "market_price", "low_price", "updated_at")
    readonly_fields = fields
    extra = 0
    can_delete = False


@admin.register(Printing)
class PrintingAdmin(admin.ModelAdmin):
    list_display = ("product_name", "card", "set", "rarity", "variant", "unrecognized_tags")
    list_filter = (HasUnrecognizedTags, "set__game", "variant", "rarity", "set__set_type", "set")
    search_fields = ("product_name", "card__number", "tcgplayer_product_id")
    list_select_related = ("card", "set")
    raw_id_fields = ("card",)
    inlines = [FinishPriceInline]


@admin.register(SyncRun)
class SyncRunAdmin(admin.ModelAdmin):
    list_display = (
        "started_at",
        "finished_at",
        "status",
        "games",
        "is_partial",
        "source_updated_at",
        "stats",
    )
    list_filter = ("status", "is_partial")
    readonly_fields = (
        "started_at",
        "finished_at",
        "status",
        "games",
        "is_partial",
        "source_updated_at",
        "stats",
        "message",
    )

    def has_add_permission(self, request):
        return False
