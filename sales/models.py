from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from finance.models import TillSession
from parties.models import Party
from products.models import Product
from core.models import PAYMENT_METHOD_CHOICES
from tenancy.models import BranchScopedModel


class RetainedRecordQuerySet(models.QuerySet):
    def delete(self):
        raise ValidationError("This record is retained and cannot be deleted.")


class RetainedRecordManager(models.Manager.from_queryset(RetainedRecordQuerySet)):
    pass


class SalesInvoice(BranchScopedModel):

    invoice_no = models.CharField(
        max_length=50
    )

    customer = models.ForeignKey(
        Party,
        on_delete=models.PROTECT
    )

    till_session = models.ForeignKey(
        TillSession,
        on_delete=models.SET_NULL,
        related_name="sales_invoices",
        null=True,
        blank=True,
    )

    invoice_date = models.DateTimeField(
        auto_now_add=True
    )

    invoice_total = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0
    )

    discount_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0
    )

    modified_discount = models.ForeignKey(
        "restaurant.ModifiedDiscount",
        on_delete=models.PROTECT,
        related_name="sales_invoices",
        null=True,
        blank=True,
    )

    discount_name_snapshot = models.CharField(
        max_length=100,
        blank=True,
        default="",
    )

    discount_applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="sales_discounts_applied",
        null=True,
        blank=True,
    )

    discount_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0
    )

    is_vat_enabled = models.BooleanField(
        default=True
    )

    vat_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=14
    )

    is_charge_enabled = models.BooleanField(default=False)

    charge_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
    )

    charge_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0,
    )

    vat_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0
    )

    net_total = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0
    )

    is_posted = models.BooleanField(
        default=False
    )

    payment_type = models.CharField(
        max_length=20,
        choices=(*PAYMENT_METHOD_CHOICES, ("mixed", "Multiple methods")),
        default="cash"
    )

    payment_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0
    )

    received_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0
    )

    change_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0
    )

    payment_status = models.CharField(
        max_length=20,
        choices=(
            ("pending", "Pending"),
            ("paid", "Paid"),
            ("partial", "Partial"),
        ),
        default="paid"
    )

    is_cancelled = models.BooleanField(default=False)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="cancelled_sales_invoices",
        null=True,
        blank=True,
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("branch", "invoice_no"),
                name="unique_sales_invoice_per_branch",
            ),
        ]

        verbose_name = "Sales invoice"

        verbose_name_plural = "Sales invoices"

    def __str__(self):

        return self.invoice_no


class SalesItem(BranchScopedModel):

    invoice = models.ForeignKey(
        SalesInvoice,
        on_delete=models.CASCADE,
        related_name="items"
    )

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT
    )

    qty = models.DecimalField(
        max_digits=18,
        decimal_places=2
    )

    unit_price = models.DecimalField(
        max_digits=18,
        decimal_places=2
    )

    line_total = models.DecimalField(
        max_digits=18,
        decimal_places=2
    )

    class Meta:

        verbose_name = "Invoice item"

        verbose_name_plural = "Invoice items"

    def __str__(self):

        return self.product.name


class SalesReturn(BranchScopedModel):
    objects = RetainedRecordManager()

    return_no = models.CharField(
        max_length=50,
    )

    reason = models.CharField(
        max_length=500,
        blank=True,
        default="",
    )

    invoice = models.ForeignKey(
        SalesInvoice,
        on_delete=models.PROTECT,
        related_name="returns",
    )

    till_session = models.ForeignKey(
        TillSession,
        on_delete=models.SET_NULL,
        related_name="sales_returns",
        null=True,
        blank=True,
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="sales_returns_created",
        null=True,
        blank=True,
    )

    total_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("branch", "return_no"),
                name="unique_sales_return_per_branch",
            ),
        ]

        verbose_name = "Sales return"
        verbose_name_plural = "Sales returns"
        ordering = ("-created_at", "-id")

    def __str__(self):

        return self.return_no

    def delete(self, *args, **kwargs):
        raise ValidationError("Sales returns cannot be deleted.")


class SalesReturnItem(BranchScopedModel):
    objects = RetainedRecordManager()

    class Disposition(models.TextChoices):
        RESTOCK = "restock", "Restock"
        DISCARD = "discard", "Discard"

    sales_return = models.ForeignKey(
        SalesReturn,
        on_delete=models.PROTECT,
        related_name="items",
    )

    sales_item = models.ForeignKey(
        SalesItem,
        on_delete=models.PROTECT,
        related_name="returns",
    )

    qty = models.DecimalField(
        max_digits=18,
        decimal_places=2,
    )

    line_total = models.DecimalField(
        max_digits=18,
        decimal_places=2,
    )
    disposition = models.CharField(
        max_length=20,
        choices=Disposition.choices,
        default=Disposition.RESTOCK,
    )
    unit_cost_snapshot = models.DecimalField(
        max_digits=22,
        decimal_places=6,
        null=True,
        blank=True,
    )
    total_cost_snapshot = models.DecimalField(
        max_digits=38,
        decimal_places=6,
        null=True,
        blank=True,
    )
    cost_source_incomplete = models.BooleanField(default=False)

    class Meta:

        verbose_name = "Return item"
        verbose_name_plural = "Return items"
        constraints = [
            models.UniqueConstraint(
                fields=("sales_return", "sales_item"),
                name="unique_return_sales_item",
            ),
        ]

    def __str__(self):

        return f"{self.sales_return} - {self.sales_item.product.name}"

    def delete(self, *args, **kwargs):
        raise ValidationError("Sales return items cannot be deleted.")


class SalesVoidItem(BranchScopedModel):

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="sales_voids",
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="sales_voids_created",
        null=True,
        blank=True,
    )

    qty = models.DecimalField(
        max_digits=18,
        decimal_places=2,
    )

    unit_price = models.DecimalField(
        max_digits=18,
        decimal_places=2,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        verbose_name = "Voided item"
        verbose_name_plural = "Voided items"

    def __str__(self):
        return f"{self.product} - {self.qty}"