from decimal import Decimal
from decimal import ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext as _
from django.db import transaction

from finance.services import CashService
from inventory.models import InventoryMovement, InventoryValuation
from products.models import Product
from tenancy.context import get_active_branch, has_active_branch_context

from .models import (
    PurchaseInvoice,
    PurchaseOrder,
    PurchaseOrderItem,
    ReceivingDocument,
    ReceivingDocumentItem,
)


_SIX_PLACES = Decimal("0.000001")


def _to_six_places(value):
    return value.quantize(_SIX_PLACES, rounding=ROUND_HALF_UP)


class ReceivingService:
    @staticmethod
    @transaction.atomic
    def create_and_post(
        *,
        supplier,
        branch,
        receiving_date,
        receiving_user,
        items,
        purchase_order=None,
        purchase_invoice=None,
        notes="",
    ):
        if branch is None:
            raise ValidationError(_("Select an active branch for the receipt."))
        active_branch = get_active_branch()
        if (
            has_active_branch_context()
            and (
                active_branch is None
                or active_branch.pk != branch.pk
            )
        ):
            raise ValidationError(_("The receipt must belong to the active branch."))

        if purchase_invoice is not None:
            invoice_id = getattr(purchase_invoice, "pk", purchase_invoice)
            try:
                purchase_invoice = (
                    PurchaseInvoice.objects.select_for_update()
                    .get(pk=invoice_id)
                )
            except (PurchaseInvoice.DoesNotExist, ValueError, TypeError):
                raise ValidationError({
                    "purchase_invoice": _("The selected purchase invoice does not exist."),
                }) from None
            if (
                purchase_invoice.branch_id != branch.pk
                or purchase_invoice.supplier_id != supplier.pk
            ):
                raise ValidationError({
                    "purchase_invoice": _(
                        "The purchase invoice must match the receipt supplier and branch."
                    ),
                })

        if purchase_order is not None:
            order_id = getattr(purchase_order, "pk", purchase_order)
            try:
                purchase_order = (
                    PurchaseOrder.objects.select_for_update()
                    .get(pk=order_id)
                )
            except (PurchaseOrder.DoesNotExist, ValueError, TypeError):
                raise ValidationError({
                    "purchase_order": _("The selected purchase order does not exist."),
                }) from None
            if purchase_order.branch_id != branch.pk:
                raise ValidationError({
                    "purchase_order": _(
                        "The purchase order must belong to the active branch."
                    ),
                })
            if purchase_order.supplier_id != supplier.pk:
                raise ValidationError({
                    "purchase_order": _(
                        "The purchase-order supplier must match the receipt supplier."
                    ),
                })
            if purchase_order.status in {
                PurchaseOrder.Status.POSTED,
                PurchaseOrder.Status.CANCELLED,
            }:
                raise ValidationError({
                    "purchase_order": _(
                        "This purchase order cannot receive additional stock."
                    ),
                })

        document = ReceivingDocument(
            branch=branch,
            supplier=supplier,
            purchase_order=purchase_order,
            purchase_invoice=purchase_invoice,
            receiving_date=receiving_date,
            receiving_user=receiving_user,
            notes=notes,
        )
        document.full_clean()
        document.save()

        if not items:
            raise ValidationError(_("Add at least one item to the receipt."))

        for item_data in items:
            product_id = getattr(item_data["product"], "pk", item_data["product"])
            try:
                product = Product.objects.get(pk=product_id)
            except (Product.DoesNotExist, ValueError, TypeError):
                raise ValidationError({
                    "items": _("A received item does not exist in this branch."),
                }) from None

            if not product.is_active or not product.is_stock_item:
                raise ValidationError({
                    "items": _("Receiving documents require active raw-material items."),
                })

            order_item = None
            factor = item_data["purchase_to_stock_factor"]
            unit = item_data["unit_of_measure"]
            if purchase_order:
                try:
                    order_item = PurchaseOrderItem.objects.get(
                        purchase_order=purchase_order,
                        product=product,
                    )
                except PurchaseOrderItem.DoesNotExist:
                    raise ValidationError({
                        "items": _(
                            "Every received item must be included in the purchase order."
                        ),
                    }) from None
                factor = order_item.purchase_to_stock_factor
                unit = order_item.purchase_unit or unit

            line = ReceivingDocumentItem(
                branch=branch,
                receiving_document=document,
                purchase_order_item=order_item,
                product=product,
                quantity_in=item_data["quantity_in"],
                unit_cost=item_data["unit_cost"],
                unit_of_measure=unit,
                purchase_to_stock_factor=factor,
            )
            line.full_clean()
            line.save()

        ReceivingService.post_document(document.pk, receiving_user)
        document.refresh_from_db()
        return document

    @staticmethod
    @transaction.atomic
    def post_document(document_id, actor=None):
        try:
            document = (
                ReceivingDocument.objects.select_for_update(of=("self",))
                .select_related("purchase_order", "supplier", "branch")
                .get(pk=document_id)
            )
        except ReceivingDocument.DoesNotExist:
            raise ValidationError(_("The receiving document does not exist.")) from None

        if document.status == ReceivingDocument.Status.POSTED:
            return False
        if document.purchase_order_id:
            order = (
                PurchaseOrder.objects.select_for_update()
                .get(pk=document.purchase_order_id)
            )
            if order.status in {
                PurchaseOrder.Status.POSTED,
                PurchaseOrder.Status.CANCELLED,
            }:
                raise ValidationError({
                    "purchase_order": _(
                        "This purchase order cannot receive additional stock."
                    ),
                })

        lines = list(
            document.items.select_related("product", "purchase_order_item")
            .order_by("product_id", "pk")
        )
        if not lines:
            raise ValidationError(_("Add at least one item to the receipt."))

        if has_active_branch_context():
            active_branch = get_active_branch()
            if active_branch is None or active_branch.pk != document.branch_id:
                raise ValidationError(
                    _("The receipt must belong to the active branch.")
                )

        if document.purchase_order_id:
            ReceivingService._validate_order_quantities(order, lines)

        product_ids = sorted({line.product_id for line in lines})
        locked_products = {
            product.pk: product
            for product in Product.objects.select_for_update()
            .filter(pk__in=product_ids)
            .order_by("pk")
        }

        document.status = ReceivingDocument.Status.POSTED
        document.posted_at = timezone.now()
        if actor is not None:
            document.receiving_user = actor
        document.save(update_fields=("status", "posted_at", "receiving_user"))

        for line in lines:
            product = locked_products.get(line.product_id)
            if (
                product is None
                or not product.is_active
                or not product.is_stock_item
            ):
                raise ValidationError({
                    "items": _("Receiving documents require active raw-material items."),
                })

            current_balance = ReceivingService._branch_balance(
                product,
                document.branch_id,
            )
            if current_balance < 0:
                raise ValidationError({
                    "items": _(
                        "Cannot value a receipt while this branch has negative stock; "
                        "the negative-stock costing policy is not defined."
                    ),
                })

            stock_quantity = _to_six_places(
                line.quantity_in * line.purchase_to_stock_factor
            )
            stock_unit_cost = _to_six_places(
                line.unit_cost / line.purchase_to_stock_factor
            )
            valuation = (
                InventoryValuation.objects.select_for_update()
                .filter(branch_id=document.branch_id, product_id=product.pk)
                .first()
            )
            if (
                stock_quantity > 0
                and current_balance > 0
                and valuation is None
            ):
                raise ValidationError({
                    "items": _(
                        "A valuation baseline is required before receiving into "
                        "existing unvalued stock."
                    ),
                })

            if stock_quantity == 0:
                average_cost = valuation.average_cost if valuation else (
                    stock_unit_cost if current_balance == 0 else None
                )
            elif current_balance == 0:
                average_cost = stock_unit_cost
            else:
                total_quantity = current_balance + stock_quantity
                if total_quantity <= 0:
                    raise ValidationError({
                        "items": _("The receipt cannot produce a non-positive stock balance.")
                    })
                average_cost = _to_six_places(
                    (
                        current_balance * valuation.average_cost
                        + stock_quantity * stock_unit_cost
                    )
                    / total_quantity
                )

            InventoryMovement.objects.create(
                branch=document.branch,
                product=product,
                reference_no=f"GRN-{document.pk}",
                movement_type="PURCHASE",
                qty_in=stock_quantity,
                qty_out=0,
                balance_after=current_balance + stock_quantity,
                unit_cost=stock_unit_cost,
                notes=document.notes,
                created_by=actor or document.receiving_user,
                receiving_document_item=line,
            )
            if average_cost is not None:
                valuation, created = InventoryValuation.objects.get_or_create(
                    branch=document.branch,
                    product=product,
                    defaults={"average_cost": average_cost},
                )
                if not created and valuation.average_cost != average_cost:
                    valuation.average_cost = average_cost
                    valuation.save(update_fields=("average_cost", "updated_at"))

        if document.purchase_order_id:
            order_items = list(order.items.all())
            completed = all(
                (
                    ReceivingDocumentItem.objects.filter(
                    purchase_order_item=order_item,
                    receiving_document__status=ReceivingDocument.Status.POSTED,
                    ).aggregate(quantity=Sum("quantity_in"))["quantity"]
                    or Decimal("0")
                ) >= order_item.qty
                for order_item in order_items
            )
            order.status = (
                PurchaseOrder.Status.POSTED
                if completed
                else PurchaseOrder.Status.PARTIALLY_RECEIVED
            )
            order.save(update_fields=("status",))
        return True

    @staticmethod
    def _branch_balance(product, branch_id):
        totals = InventoryMovement._base_manager.filter(
            product=product,
            branch_id=branch_id,
        ).aggregate(qty_in=Sum("qty_in"), qty_out=Sum("qty_out"))
        return (
            (totals["qty_in"] or Decimal("0"))
            - (totals["qty_out"] or Decimal("0"))
        )

    @staticmethod
    def _validate_order_quantities(order, lines):
        if order.status not in {
            PurchaseOrder.Status.DRAFT,
            PurchaseOrder.Status.PARTIALLY_RECEIVED,
        }:
            raise ValidationError({
                "purchase_order": _("This purchase order is not open for receiving.")
            })
        for line in lines:
            order_item = line.purchase_order_item
            if order_item is None or order_item.purchase_order_id != order.pk:
                raise ValidationError({
                    "items": _("Every received item must match a purchase-order item.")
                })
            already_received = (
                ReceivingDocumentItem.objects.filter(
                    purchase_order_item=order_item,
                    receiving_document__status=ReceivingDocument.Status.POSTED,
                ).aggregate(quantity=Sum("quantity_in"))["quantity"]
                or Decimal("0")
            )
            if already_received + line.quantity_in > order_item.qty:
                raise ValidationError({
                    "items": _("The received quantity exceeds the outstanding order quantity.")
                })


class PurchasePostingService:

    @staticmethod
    @transaction.atomic
    def post_invoice(invoice_id, actor=None):

        invoice = PurchaseInvoice.objects.select_for_update().get(
            pk=invoice_id
        )

        if invoice.is_posted:
            return False

        cashbox = (
            CashService
            .get_default_cashbox()
        )

        CashService.payment(
            cashbox=cashbox,
            amount=invoice.invoice_total,
            reference_no=invoice.invoice_no,
            notes="Purchase Invoice"
        )

        invoice.is_posted = True

        invoice.save(
            update_fields=[
                "is_posted"
            ]
        )

        return True