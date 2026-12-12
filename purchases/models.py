from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.deletion import ProtectedError
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from parties.models import Party
from products.models import Product
from tenancy.models import BranchScopedModel


class PurchaseOrder(BranchScopedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", _("Draft")
        PARTIALLY_RECEIVED = "partially_received", _("Partially received")
        POSTED = "posted", _("Posted")
        CANCELLED = "cancelled", _("Cancelled")

    supplier = models.ForeignKey(
        Party,
        on_delete=models.PROTECT,
        related_name="purchase_orders",
    )
    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    issued_at = models.DateTimeField(auto_now_add=True)
    due_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True, default="")

    class Meta:
        ordering = ("-issued_at", "-pk")

    def save(self, *args, **kwargs):
        previous_status = None
        if self.pk:
            previous_order = type(self)._base_manager.filter(
                pk=self.pk,
            ).values("status", "supplier_id", "due_date", "notes").first()
        else:
            previous_order = None
        previous_status = previous_order["status"] if previous_order else None
        if previous_status in {self.Status.POSTED, self.Status.CANCELLED}:
            if self.status != previous_status:
                raise ValidationError({
                    "status": _("A closed purchase order cannot change status."),
                })
        if previous_status in {
            self.Status.PARTIALLY_RECEIVED,
            self.Status.POSTED,
            self.Status.CANCELLED,
        } and (
            self.supplier_id != previous_order["supplier_id"]
            or self.due_date != previous_order["due_date"]
            or self.notes != previous_order["notes"]
        ):
            raise ValidationError(
                _("A purchase order cannot be edited after receiving starts.")
            )
        if (
            previous_status == self.Status.PARTIALLY_RECEIVED
            and self.status == self.Status.DRAFT
        ):
            raise ValidationError({
                "status": _("A purchase order with receipts cannot return to draft."),
            })
        if self.supplier_id and not Party._base_manager.filter(
            pk=self.supplier_id,
            party_type="SUPPLIER",
        ).exists():
            raise ValidationError({"supplier": _("Select a supplier.")})
        if self.status in {
            self.Status.PARTIALLY_RECEIVED,
            self.Status.POSTED,
        }:
            has_posted_receipt = (
                self.receiving_documents.filter(status=ReceivingDocument.Status.POSTED)
                .exists()
                if self.pk
                else False
            )
            if not has_posted_receipt:
                raise ValidationError({
                    "status": _(
                        "A purchase order can only be received after a receipt is posted."
                    ),
                })
        if self.status == self.Status.CANCELLED and self.pk:
            if self.receiving_documents.filter(
                status__in=(
                    ReceivingDocument.Status.POSTED,
                )
            ).exists():
                raise ValidationError({
                    "status": _(
                        "A purchase order with posted receipts cannot be cancelled."
                    ),
                })
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ProtectedError(
            _("Purchase orders are retained for the audit trail."),
            [self],
        )

    def __str__(self):
        return f"PO-{self.pk or _('new')} - {self.supplier}"


class PurchaseOrderItem(BranchScopedModel):
    purchase_order = models.ForeignKey(
        PurchaseOrder,
        on_delete=models.PROTECT,
        related_name="items",
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="purchase_order_items",
    )
    qty = models.DecimalField(max_digits=18, decimal_places=6)
    unit_price = models.DecimalField(max_digits=22, decimal_places=6)
    total = models.DecimalField(
        max_digits=22,
        decimal_places=2,
        default=0,
    )
    purchase_unit = models.CharField(max_length=20, blank=True, default="")
    purchase_to_stock_factor = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        default=1,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("purchase_order", "product"),
                name="unique_product_per_purchase_order",
            ),
            models.CheckConstraint(
                condition=Q(qty__gt=0),
                name="purchase_order_item_qty_positive",
            ),
            models.CheckConstraint(
                condition=Q(unit_price__gte=0),
                name="purchase_order_item_price_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(purchase_to_stock_factor__gt=0),
                name="purchase_order_item_factor_positive",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.purchase_order_id:
            order_status = PurchaseOrder._base_manager.filter(
                pk=self.purchase_order_id,
            ).values_list("status", flat=True).first()
            if order_status != PurchaseOrder.Status.DRAFT:
                raise ValidationError(
                    _("Purchase-order items cannot change after receiving starts.")
                )
        if not self.product.is_stock_item or hasattr(
            self.product,
            "restaurant_menu_item",
        ):
            raise ValidationError({
                "product": _("Purchase orders require raw-material items."),
            })
        self.total = (self.qty * self.unit_price).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"total"}
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.purchase_order.status != PurchaseOrder.Status.DRAFT:
            raise ProtectedError(
                _("Purchase-order items are retained after receiving starts."),
                [self],
            )
        return super().delete(*args, **kwargs)

    def __str__(self):
        return f"{self.product} - {self.qty}"


class ReceivingDocument(BranchScopedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", _("Draft")
        POSTED = "posted", _("Posted")

    supplier = models.ForeignKey(
        Party,
        on_delete=models.PROTECT,
        related_name="receiving_documents",
    )
    purchase_order = models.ForeignKey(
        PurchaseOrder,
        on_delete=models.PROTECT,
        related_name="receiving_documents",
        null=True,
        blank=True,
    )
    purchase_invoice = models.ForeignKey(
        "purchases.PurchaseInvoice",
        on_delete=models.PROTECT,
        related_name="receiving_documents",
        null=True,
        blank=True,
    )
    receiving_date = models.DateTimeField()
    receiving_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="receiving_documents",
        null=True,
        blank=True,
    )
    notes = models.TextField(blank=True, default="")
    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    posted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-receiving_date", "-pk")

    def save(self, *args, **kwargs):
        if self.pk:
            previous_status = type(self)._base_manager.filter(
                pk=self.pk,
            ).values_list("status", flat=True).first()
            if previous_status == self.Status.POSTED:
                raise ValidationError({
                    "status": _("A posted receiving document cannot be changed."),
                })
        return super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.supplier_id and not Party._base_manager.filter(
            pk=self.supplier_id,
            party_type="SUPPLIER",
        ).exists():
            raise ValidationError({"supplier": _("Select a supplier.")})
        if self.purchase_order_id:
            order = PurchaseOrder._base_manager.filter(
                pk=self.purchase_order_id,
            ).first()
            if order and (
                order.branch_id != self.branch_id
                or order.supplier_id != self.supplier_id
            ):
                raise ValidationError({
                    "purchase_order": _(
                        "The purchase order must match the receipt supplier and branch."
                    ),
                })
        if self.purchase_invoice_id:
            invoice = PurchaseInvoice._base_manager.filter(
                pk=self.purchase_invoice_id,
            ).first()
            if invoice and (
                invoice.branch_id != self.branch_id
                or invoice.supplier_id != self.supplier_id
            ):
                raise ValidationError({
                    "purchase_invoice": _(
                        "The purchase invoice must match the receipt supplier and branch."
                    ),
                })

    def delete(self, *args, **kwargs):
        if self.status != self.Status.DRAFT:
            raise ProtectedError(
                _("Posted receiving documents are retained for the audit trail."),
                [self],
            )
        return super().delete(*args, **kwargs)

    def __str__(self):
        return f"GRN-{self.pk or _('new')} - {self.supplier}"


class ReceivingDocumentItem(BranchScopedModel):
    receiving_document = models.ForeignKey(
        ReceivingDocument,
        on_delete=models.PROTECT,
        related_name="items",
    )
    purchase_order_item = models.ForeignKey(
        PurchaseOrderItem,
        on_delete=models.PROTECT,
        related_name="receiving_items",
        null=True,
        blank=True,
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="receiving_document_items",
    )
    quantity_in = models.DecimalField(max_digits=18, decimal_places=6)
    unit_cost = models.DecimalField(max_digits=22, decimal_places=6)
    unit_of_measure = models.CharField(max_length=20)
    purchase_to_stock_factor = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        default=1,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("receiving_document", "product"),
                name="unique_product_per_receiving_document",
            ),
            models.CheckConstraint(
                condition=Q(quantity_in__gte=0),
                name="receiving_item_qty_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(unit_cost__gte=0),
                name="receiving_item_cost_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(purchase_to_stock_factor__gt=0),
                name="receiving_item_factor_positive",
            ),
        ]

    def save(self, *args, **kwargs):
        if (
            self.receiving_document_id
            and ReceivingDocument._base_manager.filter(
                pk=self.receiving_document_id,
                status=ReceivingDocument.Status.POSTED,
            ).exists()
        ):
            raise ValidationError(
                _("Items on a posted receiving document cannot be changed.")
            )
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.receiving_document.status != ReceivingDocument.Status.DRAFT:
            raise ProtectedError(
                _("Items on a posted receiving document are retained."),
                [self],
            )
        return super().delete(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.product_id and not Product._base_manager.filter(
            pk=self.product_id,
            is_stock_item=True,
            restaurant_menu_item__isnull=True,
        ).exists():
            raise ValidationError({
                "product": _("Receiving documents require raw-material items."),
            })
        if self.purchase_order_item_id:
            order_item = self.purchase_order_item
            if (
                order_item.product_id != self.product_id
                or order_item.branch_id != self.branch_id
            ):
                raise ValidationError({
                    "purchase_order_item": _(
                        "The purchase-order item must match the received product and branch."
                    ),
                })

    def __str__(self):
        return f"{self.product} - {self.quantity_in} {self.unit_of_measure}"


class PurchaseInvoice(BranchScopedModel):

    invoice_no = models.CharField(
        max_length=50,
    )

    supplier = models.ForeignKey(
        Party,
        on_delete=models.PROTECT
    )

    invoice_date = models.DateTimeField(
        auto_now_add=True
    )

    invoice_total = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0
    )

    is_posted = models.BooleanField(
        default=False
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("branch", "invoice_no"),
                name="unique_purchase_invoice_per_branch",
            ),
        ]

        verbose_name = "Purchase invoice"

        verbose_name_plural = "Purchase invoices"

    def __str__(self):
        return self.invoice_no


class PurchaseItem(BranchScopedModel):

    invoice = models.ForeignKey(
        PurchaseInvoice,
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
    purchase_unit = models.CharField(
        max_length=10,
        blank=True,
        default="",
    )
    purchase_to_stock_factor = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        default=1,
    )

    class Meta:

        verbose_name = "Purchase item"

        verbose_name_plural = "Purchase items"

    def __str__(self):
        return self.product.name