from django.contrib import admin, messages
from django.http import HttpResponseRedirect
from django.urls import reverse

from .forms import RestaurantMenuItemAdminForm

from .models import (
    AuditLog,
    KitchenTicket,
    KitchenTicketItem,
    MenuModifierGroup,
    MenuModifierOption,
    RecipeIngredient,
    RestaurantMenuItem,
    RestaurantOrder,
    RestaurantOrderItem,
    RestaurantOrderItemModifier,
    RestaurantTable,
    RestaurantVoidReason,
)


class RestaurantOrderItemInline(admin.TabularInline):
    model = RestaurantOrderItem
    extra = 0
    can_delete = False
    readonly_fields = (
        "item_name",
        "quantity",
        "unit_price",
        "kitchen_status",
        "is_voided",
        "voided_at",
        "voided_by",
        "void_reason",
        "void_approved_by",
        "is_comped",
        "comp_original_unit_price",
        "comp_reason",
        "comped_by",
        "comp_approved_by",
        "comped_at",
    )

    def has_add_permission(self, request, obj=None):
        return False


class KitchenTicketItemInline(admin.TabularInline):
    model = KitchenTicketItem
    extra = 0
    readonly_fields = ("order_item", "quantity")


@admin.register(RestaurantOrder)
class RestaurantOrderAdmin(admin.ModelAdmin):
    list_display = (
        "order_number",
        "order_type",
        "status",
        "financial_status",
        "table",
        "created_at",
    )
    list_filter = ("order_type", "status", "financial_status", "branch")
    search_fields = ("order_number", "customer_name", "customer_phone")
    readonly_fields = (
        "order_number",
        "created_at",
        "updated_at",
        "sales_invoice",
        "financial_status",
        "void_reason",
        "void_reason_details",
        "voided_at",
        "voided_by",
    )
    inlines = (RestaurantOrderItemInline,)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = (
        "action",
        "object_type",
        "object_id",
        "actor",
        "approved_by",
        "branch",
        "created_at",
    )
    list_filter = ("action", "object_type", "branch", "created_at")
    search_fields = (
        "object_type",
        "object_id",
        "reason",
        "actor__username",
        "approved_by__username",
    )
    readonly_fields = tuple(field.name for field in AuditLog._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RestaurantTable)
class RestaurantTableAdmin(admin.ModelAdmin):
    list_display = ("name", "branch", "capacity", "is_active")
    list_filter = ("branch", "is_active")
    search_fields = ("name",)


@admin.register(RestaurantVoidReason)
class RestaurantVoidReasonAdmin(admin.ModelAdmin):
    list_display = (
        "label_en",
        "label_ar",
        "code",
        "requires_note",
        "is_active",
        "display_order",
    )
    list_filter = ("is_active", "requires_note")
    search_fields = ("label_en", "label_ar", "code")
    ordering = ("display_order", "pk")

    def get_readonly_fields(self, request, obj=None):
        return ("code",) if obj else ()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RestaurantMenuItem)
class RestaurantMenuItemAdmin(admin.ModelAdmin):
    form = RestaurantMenuItemAdminForm
    list_display = (
        "product",
        "category",
        "tracks_inventory",
        "is_available",
    )
    list_filter = (
        "company",
        "category",
        "tracks_inventory",
        "is_available",
    )
    search_fields = ("product__name",)
    filter_horizontal = ("modifier_groups",)


@admin.register(MenuModifierGroup)
class MenuModifierGroupAdmin(admin.ModelAdmin):
    list_display = ("name", "company", "minimum_selections", "maximum_selections", "is_active")
    list_filter = ("company", "is_active")
    search_fields = ("name",)


@admin.register(MenuModifierOption)
class MenuModifierOptionAdmin(admin.ModelAdmin):
    list_display = ("name", "group", "price_delta", "is_active")
    list_filter = ("company", "group", "is_active")
    search_fields = ("name", "group__name")


@admin.register(RecipeIngredient)
class RecipeIngredientAdmin(admin.ModelAdmin):
    actions = None
    list_display = ("menu_item", "ingredient", "quantity", "company")
    list_filter = ("company",)
    search_fields = ("menu_item__product__name", "ingredient__name")

    def delete_view(self, request, object_id, extra_context=None):
        recipe = self.get_object(request, object_id)
        if (
            recipe is not None
            and recipe.menu_item.tracks_inventory
            and recipe.menu_item.recipe_ingredients.count() == 1
            and self.has_delete_permission(request, recipe)
        ):
            self.message_user(
                request,
                "Untrack inventory before removing the last recipe ingredient.",
                level=messages.ERROR,
            )
            return HttpResponseRedirect(
                reverse("admin:restaurant_recipeingredient_changelist")
            )
        return super().delete_view(request, object_id, extra_context)


@admin.register(KitchenTicket)
class KitchenTicketAdmin(admin.ModelAdmin):
    list_display = (
        "ticket_number",
        "order",
        "is_void_ticket",
        "status",
        "created_at",
    )
    list_filter = ("branch", "status", "is_void_ticket")
    search_fields = ("ticket_number", "order__order_number")
    readonly_fields = ("ticket_number", "created_at", "started_at", "ready_at")
    inlines = (KitchenTicketItemInline,)


@admin.register(RestaurantOrderItemModifier)
class RestaurantOrderItemModifierAdmin(admin.ModelAdmin):
    list_display = ("order_item", "option_name", "price_delta", "branch")
    list_filter = ("branch",)
    search_fields = ("option_name", "order_item__item_name")
