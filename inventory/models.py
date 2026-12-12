from decimal import Decimal, ROUND_HALF_UP

from django.db import models
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.validators import validate_english_arabic_text
from products.models import Product
from tenancy.models import BranchScopedModel


class InventoryMovement(BranchScopedModel):

    MOVEMENT_TYPES = (

        ("PURCHASE", "Purchase"),

        ("SALE", "Sale"),

        ("RETURN", "Sales return"),

        ("ADJUSTMENT", "Adjustment"),

        ("OPENING", "Opening balance"),
        ("WASTE", "Waste"),
        ("TRANSFER_OUT", "Transfer out"),
        ("TRANSFER_IN", "Transfer in"),
    )

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT
    )

    reference_no = models.CharField(
        max_length=50,
        blank=True
    )

    movement_type = models.CharField(
        max_length=20,
        choices=MOVEMENT_TYPES
    )

    movement_date = models.DateTimeField(
        auto_now_add=True
    )

    qty_in = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        default=0
    )

    qty_out = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        default=0
    )

    balance_after = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        default=0
    )

    unit_cost = models.DecimalField(
        max_digits=22,
        decimal_places=6,
        null=True,
        blank=True,
    )
    total_cost = models.DecimalField(
        max_digits=38,
        decimal_places=6,
        null=True,
        blank=True,
    )

    notes = models.TextField(
        blank=True,
        validators=[validate_english_arabic_text],
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="inventory_movements",
        null=True,
        blank=True,
    )
    receiving_document_item = models.ForeignKey(
        "purchases.ReceivingDocumentItem",
        on_delete=models.PROTECT,
        related_name="inventory_movements",
        null=True,
        blank=True,
    )
    opening_balance_item = models.ForeignKey(
        "inventory.OpeningBalanceItem",
        on_delete=models.PROTECT,
        related_name="inventory_movements",
        null=True,
        blank=True,
    )
    stocktake_item = models.ForeignKey(
        "inventory.StocktakeItem",
        on_delete=models.PROTECT,
        related_name="inventory_movements",
        null=True,
        blank=True,
    )
    transfer_item = models.ForeignKey(
        "inventory.InventoryTransferItem",
        on_delete=models.PROTECT,
        related_name="inventory_movements",
        null=True,
        blank=True,
    )

    class Meta:

        constraints = [
            models.UniqueConstraint(
                fields=("receiving_document_item",),
                condition=Q(receiving_document_item__isnull=False),
                name="unique_movement_per_receipt_item",
            ),
            models.UniqueConstraint(
                fields=("stocktake_item",),
                condition=Q(stocktake_item__isnull=False),
                name="unique_movement_per_stocktake_item",
            ),
            models.CheckConstraint(
                condition=Q(qty_in__gte=0),
                name="inventorymovement_qty_in_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(qty_out__gte=0),
                name="inventorymovement_qty_out_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(qty_in=0) | Q(qty_out=0),
                name="inventorymovement_one_direction",
            ),
        ]

        verbose_name = "Inventory movement"

        verbose_name_plural = "Inventory movements"

    def __str__(self):

        return (
            f"{self.product} - "
            f"{self.movement_type}"
        )

    def save(self, *args, **kwargs):
        previous_movement = None
        if not self._state.adding:
            previous_movement = type(self)._base_manager.filter(
                pk=self.pk,
            ).values(
                "movement_type",
                "receiving_document_item_id",
                "opening_balance_item_id",
            ).first()
        if (
            self.movement_type == "PURCHASE"
            and not self.receiving_document_item_id
            and (
                self._state.adding
                or previous_movement is None
                or previous_movement["movement_type"] != "PURCHASE"
                or previous_movement["receiving_document_item_id"] is not None
            )
        ):
            raise ValidationError({
                "receiving_document_item": _(
                    "Purchase movements must reference a receiving document item."
                ),
            })
        if self.receiving_document_item_id and self.movement_type != "PURCHASE":
            raise ValidationError({
                "receiving_document_item": _(
                    "A receiving document can only source a purchase movement."
                ),
            })
        if (
            self.transfer_item_id
            and self.movement_type not in ("TRANSFER_OUT", "TRANSFER_IN")
        ):
            raise ValidationError({
                "transfer_item": _(
                    "A transfer movement must use transfer-out or transfer-in."
                ),
            })
        if self.transfer_item_id:
            source = (
                self._meta.get_field("transfer_item")
                .remote_field.model._base_manager
                .filter(pk=self.transfer_item_id)
                .values(
                    "product_id",
                    "quantity",
                    "transfer__source_branch_id",
                    "transfer__destination_branch_id",
                )
                .first()
            )
            if source and (
                source["product_id"] != self.product_id
                or source["quantity"] != (self.qty_out or self.qty_in)
            ):
                raise ValidationError({
                    "transfer_item": _(
                        "The transfer movement must match the transfer quantity and product."
                    ),
                })
            if source:
                expected_branch = (
                    source["transfer__source_branch_id"]
                    if self.movement_type == "TRANSFER_OUT"
                    else source["transfer__destination_branch_id"]
                )
                if self.branch_id != expected_branch:
                    raise ValidationError({
                        "branch": _(
                            "The transfer movement must use the transfer's source or destination branch."
                        ),
                    })
        if (
            self.opening_balance_item_id
            and self.movement_type != "OPENING"
        ):
            raise ValidationError({
                "opening_balance_item": _(
                    "An opening balance document can only source an opening movement."
                ),
            })
        if self.opening_balance_item_id:
            source = (
                self._meta.get_field(
                    "opening_balance_item"
                ).remote_field.model._base_manager
                .filter(pk=self.opening_balance_item_id)
                .values(
                    "product_id",
                    "branch_id",
                    "quantity",
                    "unit_cost",
                    "document__status",
                )
                .first()
            )
            if source and source["document__status"] != "approved":
                raise ValidationError({
                    "opening_balance_item": _(
                        "Opening movements require an approved opening balance document."
                    ),
                })
            if source and (
                source["product_id"] != self.product_id
                or source["branch_id"] != self.branch_id
                or source["quantity"] != self.qty_in
                or source["unit_cost"] != self.unit_cost
            ):
                raise ValidationError({
                    "opening_balance_item": _(
                        "The opening movement must match its documented quantity, cost, product, and branch."
                    ),
                })
        if (
            self.receiving_document_item_id
            and self.opening_balance_item_id
        ):
            raise ValidationError(
                _("An inventory movement cannot have multiple source documents.")
            )
        if self.qty_out and self.unit_cost is None:
            raise ValidationError({
                "unit_cost": _(
                    "Stock-out movements require a cost snapshot."
                ),
            })
        if self.unit_cost is not None:
            quantity = self.qty_in or self.qty_out
            self.total_cost = (quantity * self.unit_cost).quantize(
                Decimal("0.000001"),
                rounding=ROUND_HALF_UP,
            )
        elif self._state.adding:
            self.total_cost = None
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {
                "total_cost",
            }
        if self.receiving_document_item_id:
            source = (
                self._meta.get_field(
                    "receiving_document_item"
                ).remote_field.model._base_manager
                .filter(pk=self.receiving_document_item_id)
                .values(
                    "product_id",
                    "branch_id",
                    "receiving_document__status",
                )
                .first()
            )
            if source and source["receiving_document__status"] != "posted":
                raise ValidationError({
                    "receiving_document_item": _(
                        "Purchase movements require a posted receiving document."
                    ),
                })
            if source and (
                source["product_id"] != self.product_id
                or source["branch_id"] != self.branch_id
            ):
                raise ValidationError({
                    "receiving_document_item": _(
                        "The purchase movement must match its receipt item."
                    ),
                })
        previous_product_id = None
        if not self._state.adding:
            previous_product_id = type(self)._base_manager.filter(
                pk=self.pk,
            ).values_list("product_id", flat=True).first()
        if (
            self.product_id
            and (self._state.adding or previous_product_id != self.product_id)
            and not Product._base_manager.filter(
                pk=self.product_id,
                is_stock_item=True,
                restaurant_menu_item__isnull=True,
            ).exists()
        ):
            raise ValidationError({
                "product": _(
                    "Inventory movements can only reference raw-material items."
                ),
            })
        return super().save(*args, **kwargs)


class InventoryValuation(BranchScopedModel):
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="branch_valuations",
    )
    average_cost = models.DecimalField(
        max_digits=22,
        decimal_places=6,
        default=0,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("branch", "product"),
                name="unique_inventory_valuation_per_branch_product",
            ),
            models.CheckConstraint(
                condition=Q(average_cost__gte=0),
                name="inventory_valuation_cost_nonnegative",
            ),
        ]


class OpeningBalanceDocument(BranchScopedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", _("Draft")
        APPROVED = "approved", _("Approved")

    reference_no = models.CharField(max_length=32, blank=True)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="opening_balances_created",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="opening_balances_approved",
        null=True,
        blank=True,
    )
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-pk",)
        constraints = [
            models.UniqueConstraint(
                fields=("branch", "reference_no"),
                condition=~Q(reference_no=""),
                name="unique_opening_balance_reference_per_branch",
            ),
        ]

    def clean(self):
        super().clean()
        if self.status == self.Status.APPROVED and (
            self.approved_by_id is None or self.approved_at is None
        ):
            raise ValidationError(
                _("An opening balance document requires an approver and approval time.")
            )

    def save(self, *args, **kwargs):
        previous = None
        if self.pk:
            previous = type(self)._base_manager.filter(pk=self.pk).values(
                "status",
                "branch_id",
                "reference_no",
                "notes",
                "created_by_id",
                "approved_by_id",
                "approved_at",
            ).first()
        if previous and previous["status"] == self.Status.APPROVED:
            raise ValidationError(
                _("Approved opening balance documents cannot be changed.")
            )
        if (
            previous
            and self.status == self.Status.APPROVED
            and not getattr(self, "_approval_in_progress", False)
        ):
            raise ValidationError(
                _("Opening balance documents must be approved through the approval service.")
            )
        if not previous and self.status == self.Status.APPROVED:
            raise ValidationError(
                _("Opening balance documents must be approved through the approval service.")
            )
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ProtectedError(
            _("Opening balance documents are retained for the audit trail."),
            [self],
        )

    def __str__(self):
        return self.reference_no or f"Opening balance #{self.pk or _('new')}"


class OpeningBalanceItem(BranchScopedModel):
    document = models.ForeignKey(
        OpeningBalanceDocument,
        on_delete=models.PROTECT,
        related_name="items",
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="opening_balance_items",
    )
    quantity = models.DecimalField(max_digits=18, decimal_places=6)
    unit_cost = models.DecimalField(max_digits=22, decimal_places=6)
    total_cost = models.DecimalField(max_digits=38, decimal_places=6, default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("document", "product"),
                name="unique_product_per_opening_balance",
            ),
            models.CheckConstraint(
                condition=Q(quantity__gt=0),
                name="opening_balance_item_quantity_positive",
            ),
            models.CheckConstraint(
                condition=Q(unit_cost__gte=0),
                name="opening_balance_item_unit_cost_nonnegative",
            ),
        ]

    def clean(self):
        super().clean()
        if self.document_id and self.branch_id != self.document.branch_id:
            raise ValidationError(
                _("Opening balance item and document must belong to the same branch.")
            )
        if self.product_id and (
            self.product.company_id != self.document.branch.company_id
            or not self.product.is_active
            or not self.product.is_stock_item
            or hasattr(self.product, "restaurant_menu_item")
        ):
            raise ValidationError({
                "product": _("Opening balances require active raw-material items.")
            })

    def save(self, *args, **kwargs):
        document = self.document
        if document.status != OpeningBalanceDocument.Status.DRAFT:
            raise ValidationError(
                _("Opening balance items cannot change after approval.")
            )
        self.branch_id = document.branch_id
        self.total_cost = (self.quantity * self.unit_cost).quantize(
            Decimal("0.000001"),
            rounding=ROUND_HALF_UP,
        )
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {
                "branch",
                "total_cost",
            }
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.document.status != OpeningBalanceDocument.Status.DRAFT:
            raise ProtectedError(
                _("Approved opening balance items are retained."),
                [self],
            )
        return super().delete(*args, **kwargs)


class WasteLog(BranchScopedModel):
    class Reason(models.TextChoices):
        EXPIRED = "expired", "Expired"
        DAMAGED = "damaged", "Damaged"
        SPOILED = "spoiled", "Spoiled"
        SPILLAGE = "spillage", "Spillage"
        BREAKAGE = "breakage", "Breakage"
        OTHER = "other", "Other"

    source_void = models.ForeignKey(
        "restaurant.RestaurantOrderItemVoid",
        on_delete=models.PROTECT,
        related_name="waste_logs",
        null=True,
        blank=True,
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="waste_logs",
    )
    quantity = models.DecimalField(max_digits=18, decimal_places=6)
    reason = models.CharField(
        max_length=20,
        choices=Reason.choices,
        default=Reason.OTHER,
    )
    unit_cost = models.DecimalField(
        max_digits=22,
        decimal_places=6,
        null=True,
        blank=True,
    )
    total_cost = models.DecimalField(
        max_digits=38,
        decimal_places=6,
        null=True,
        blank=True,
    )
    inventory_movement = models.ForeignKey(
        InventoryMovement,
        on_delete=models.PROTECT,
        related_name="waste_logs",
        null=True,
        blank=True,
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="inventory_waste_logs",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=("source_void", "product"),
                condition=Q(source_void__isnull=False),
                name="inventory_waste_per_void_product",
            ),
            models.CheckConstraint(
                condition=Q(quantity__gt=0),
                name="inventory_waste_quantity_positive",
            ),
        ]


class StocktakeSession(BranchScopedModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        COUNTED = "counted", "Counted"
        POSTED = "posted", "Posted"
        CLOSED = "closed", "Closed"

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="stocktake_sessions_created",
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.OPEN,
    )
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="stocktake_sessions_closed",
        null=True,
        blank=True,
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="stocktake_sessions_approved",
        null=True,
        blank=True,
    )
    approval_reason = models.TextField(blank=True, default="")

    class Meta:
        ordering = ("-created_at", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=("branch",),
                condition=Q(status="open"),
                name="unique_open_stocktake_per_branch",
            ),
            models.UniqueConstraint(
                fields=("branch",),
                condition=Q(status="counted"),
                name="unique_counted_stocktake_per_branch",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.pk:
            previous = type(self)._base_manager.filter(pk=self.pk).values(
                "status",
                "notes",
                "approved_by_id",
                "approved_at",
                "approval_reason",
            ).first()
            if previous and previous["status"] == self.Status.POSTED:
                raise ValidationError(
                    "Posted stocktake sessions are immutable."
                )
        return super().save(*args, **kwargs)


class StocktakeItem(BranchScopedModel):
    class Status(models.TextChoices):
        UNCOUNTED = "uncounted", "Uncounted"
        ZERO = "zero", "Zero"
        POSITIVE = "positive", "Positive"
        NEGATIVE = "negative", "Negative"

    session = models.ForeignKey(
        StocktakeSession,
        on_delete=models.PROTECT,
        related_name="items",
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="stocktake_items",
    )
    expected_quantity = models.DecimalField(
        max_digits=18,
        decimal_places=6,
    )
    counted_quantity = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        null=True,
        blank=True,
    )
    variance = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        null=True,
        blank=True,
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.UNCOUNTED,
    )
    movement = models.ForeignKey(
        "inventory.InventoryMovement",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ("product__name", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("session", "product"),
                name="unique_product_per_stocktake_session",
            ),
            models.UniqueConstraint(
                fields=("movement",),
                condition=Q(movement__isnull=False),
                name="unique_stocktake_movement",
            ),
            models.CheckConstraint(
                condition=Q(expected_quantity__gte=0),
                name="stocktake_expected_quantity_nonnegative",
            ),
        ]


class InventoryTransfer(BranchScopedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        DISPATCHED = "dispatched", "Dispatched"
        RECEIVED = "received", "Received"
        CANCELLED = "cancelled", "Cancelled"

    source_branch = models.ForeignKey(
        "tenancy.Branch",
        on_delete=models.PROTECT,
        related_name="inventory_transfers_out",
    )
    destination_branch = models.ForeignKey(
        "tenancy.Branch",
        on_delete=models.PROTECT,
        related_name="inventory_transfers_in",
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="inventory_transfers_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    dispatched_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="inventory_transfers_dispatched",
        null=True,
        blank=True,
    )
    received_at = models.DateTimeField(null=True, blank=True)
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="inventory_transfers_received",
        null=True,
        blank=True,
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="inventory_transfers_cancelled",
        null=True,
        blank=True,
    )
    notes = models.TextField(blank=True, default="")

    class Meta:
        ordering = ("-created_at", "-pk")

    def clean(self):
        super().clean()
        if self.source_branch_id and self.destination_branch_id:
            if self.source_branch_id == self.destination_branch_id:
                raise ValidationError("Source and destination branches must differ.")
            if (
                self.source_branch.company_id
                != self.destination_branch.company_id
            ):
                raise ValidationError(
                    "Transfer branches must belong to the same company."
                )

    def save(self, *args, **kwargs):
        if self.pk:
            previous = type(self)._base_manager.filter(pk=self.pk).values(
                "status",
            ).first()
            if previous and previous["status"] in (
                self.Status.RECEIVED,
                self.Status.CANCELLED,
            ):
                raise ValidationError(
                    "Received or cancelled transfers are immutable."
                )
        return super().save(*args, **kwargs)


class InventoryTransferItem(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        DISPATCHED = "dispatched", "Dispatched"
        RECEIVED = "received", "Received"
        CANCELLED = "cancelled", "Cancelled"

    transfer = models.ForeignKey(
        InventoryTransfer,
        on_delete=models.PROTECT,
        related_name="items",
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="inventory_transfer_items",
    )
    quantity = models.DecimalField(
        max_digits=18,
        decimal_places=6,
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    transfer_out_movement = models.ForeignKey(
        "inventory.InventoryMovement",
        on_delete=models.PROTECT,
        related_name="transfer_out_lines",
        null=True,
        blank=True,
    )
    transfer_in_movement = models.ForeignKey(
        "inventory.InventoryMovement",
        on_delete=models.PROTECT,
        related_name="transfer_in_lines",
        null=True,
        blank=True,
    )
    dispatched_at = models.DateTimeField(null=True, blank=True)
    dispatched_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="transfer_lines_dispatched",
        null=True,
        blank=True,
    )
    received_at = models.DateTimeField(null=True, blank=True)
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="transfer_lines_received",
        null=True,
        blank=True,
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="transfer_lines_cancelled",
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ("product__name", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("transfer", "product"),
                name="unique_product_per_inventory_transfer",
            ),
            models.CheckConstraint(
                condition=Q(quantity__gt=0),
                name="inventory_transfer_quantity_positive",
            ),
        ]

    def clean(self):
        super().clean()
        if self.product_id:
            if (
                not self.product.is_active
                or not self.product.is_stock_item
                or hasattr(self.product, "restaurant_menu_item")
            ):
                raise ValidationError(
                    "Inventory transfers require active raw-material products."
                )
            if self.product.company_id != self.transfer.source_branch.company_id:
                raise ValidationError(
                    "The transfer product must belong to the source company."
                )


class InventoryTransferAudit(models.Model):
    transfer = models.ForeignKey(
        InventoryTransfer,
        on_delete=models.PROTECT,
        related_name="audit_events",
    )
    line = models.ForeignKey(
        InventoryTransferItem,
        on_delete=models.PROTECT,
        related_name="audit_events",
        null=True,
        blank=True,
    )
    action = models.CharField(max_length=32)
    from_status = models.CharField(max_length=16, blank=True, default="")
    to_status = models.CharField(max_length=16)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="inventory_transfer_audit_events",
    )
    timestamp = models.DateTimeField(auto_now_add=True)
    notes = models.TextField(blank=True, default="")