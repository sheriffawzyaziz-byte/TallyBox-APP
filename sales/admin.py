from django.contrib import admin

from .models import (
    SalesInvoice,
    SalesItem,
    SalesReturn,
    SalesReturnItem,
    SalesVoidItem,
)

class SalesItemInline(admin.TabularInline):

    model = SalesItem

    extra = 1

@admin.register(SalesInvoice)
class SalesInvoiceAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "invoice_no",
        "customer",
        "invoice_total",
        "is_posted",
        "invoice_date",
    )

    search_fields = (
        "invoice_no",
    )

    actions = None
    inlines = []

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

@admin.register(SalesItem)
class SalesItemAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "invoice",
        "product",
        "qty",
        "unit_price",
        "line_total",
    )


class SalesReturnItemInline(admin.TabularInline):

    model = SalesReturnItem
    extra = 0
    can_delete = False
    readonly_fields = ("sales_item", "qty", "line_total")


@admin.register(SalesReturn)
class SalesReturnAdmin(admin.ModelAdmin):

    list_display = ("return_no", "invoice", "total_amount", "created_at")
    search_fields = ("return_no", "invoice__invoice_no")
    readonly_fields = ("return_no", "invoice", "total_amount", "created_at")
    inlines = (SalesReturnItemInline,)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return True

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SalesVoidItem)
class SalesVoidItemAdmin(admin.ModelAdmin):

    list_display = ("product", "qty", "unit_price", "created_at")
    list_filter = ("created_at",)
    readonly_fields = ("product", "qty", "unit_price", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False