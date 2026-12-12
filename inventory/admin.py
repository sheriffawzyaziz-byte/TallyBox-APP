from django.contrib import admin

from .models import InventoryMovement


@admin.register(InventoryMovement)
class InventoryMovementAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "product",
        "reference_no",
        "movement_type",
        "qty_in",
        "qty_out",
        "balance_after",
        "movement_date",
    )

    readonly_fields = (
        "balance_after",
    )

    list_filter = (
        "movement_type",
    )

    search_fields = (
        "product__name",
        "reference_no",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False