from django.contrib import admin

from .models import (
    PurchaseInvoice,
    PurchaseItem,
)

from .services import (
    PurchasePostingService,
)


class PurchaseItemInline(admin.TabularInline):

    model = PurchaseItem

    extra = 1


@admin.action(
    description="Post purchase invoice"
)
def post_purchase_invoice(
    modeladmin,
    request,
    queryset
):

    for invoice in queryset:

        PurchasePostingService.post_invoice(
            invoice.id,
            actor=request.user,
        )


@admin.register(PurchaseInvoice)
class PurchaseInvoiceAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "invoice_no",
        "supplier",
        "invoice_total",
        "is_posted",
        "invoice_date",
    )

    search_fields = (
        "invoice_no",
    )

    actions = [
        post_purchase_invoice
    ]

    inlines = [
        PurchaseItemInline
    ]

    def has_change_permission(
        self,
        request,
        obj=None
    ):

        if obj and obj.is_posted:

            return False

        return super().has_change_permission(
            request,
            obj
        )


@admin.register(PurchaseItem)
class PurchaseItemAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "invoice",
        "product",
        "qty",
        "unit_price",
        "line_total",
    )