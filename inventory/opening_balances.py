from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import (
    InventoryMovement,
    InventoryValuation,
    OpeningBalanceDocument,
    OpeningBalanceItem,
)
from products.models import Product


class OpeningBalanceService:
    @staticmethod
    @transaction.atomic
    def create_and_approve(*, branch, actor, items, notes=""):
        if branch is None:
            raise ValidationError(_("Select a branch for the opening balance."))
        if not items:
            raise ValidationError(_("Add at least one product to the opening balance."))

        product_ids = [
            getattr(item.get("product"), "pk", item.get("product"))
            for item in items
        ]
        if None in product_ids or len(product_ids) != len(set(product_ids)):
            raise ValidationError(
                _("Each active stock item may appear once in an opening document.")
            )

        locked_products = {
            product.pk: product
            for product in Product._base_manager.select_for_update()
            .filter(pk__in=sorted(product_ids), company_id=branch.company_id)
            .order_by("pk")
        }
        if len(locked_products) != len(product_ids):
            raise ValidationError(_("An opening-balance product does not exist in this branch."))

        for item, product_id in zip(items, product_ids):
            product = locked_products[product_id]
            quantity = item.get("quantity")
            unit_cost = item.get("unit_cost")
            if (
                not product.is_active
                or not product.is_stock_item
                or hasattr(product, "restaurant_menu_item")
            ):
                raise ValidationError({
                    "items": _("Opening balances require active raw-material items.")
                })
            if (
                not isinstance(quantity, Decimal)
                or not quantity.is_finite()
                or quantity <= 0
                or not isinstance(unit_cost, Decimal)
                or not unit_cost.is_finite()
                or unit_cost < 0
            ):
                raise ValidationError({
                    "items": _(
                        "Enter a positive opening quantity and a non-negative documented unit cost."
                    )
                })

        has_prior_movements = InventoryMovement._base_manager.filter(
            branch=branch,
            product_id__in=product_ids,
        ).exists()
        has_prior_valuation = InventoryValuation._base_manager.filter(
            branch=branch,
            product_id__in=product_ids,
        ).exists()
        if has_prior_movements or has_prior_valuation:
            raise ValidationError(
                _(
                    "Opening balances can only initialize products with no prior "
                    "movement or valuation in this branch."
                )
            )

        document = OpeningBalanceDocument(
            branch=branch,
            created_by=actor,
            notes=notes,
        )
        document.full_clean()
        document.save()
        document.reference_no = f"OB-{document.pk:08d}"
        document.save(update_fields=("reference_no",))

        for item, product_id in zip(items, product_ids):
            opening_item = OpeningBalanceItem(
                branch=branch,
                document=document,
                product=locked_products[product_id],
                quantity=item["quantity"],
                unit_cost=item["unit_cost"],
            )
            opening_item.full_clean()
            opening_item.save()

        return OpeningBalanceService.approve(
            document_id=document.pk,
            approver=actor,
        )

    @staticmethod
    @transaction.atomic
    def approve(*, document_id, approver):
        try:
            document = (
                OpeningBalanceDocument._base_manager.select_for_update()
                .get(pk=document_id)
            )
        except OpeningBalanceDocument.DoesNotExist:
            raise ValidationError(_("The opening balance document does not exist.")) from None
        if document.status != OpeningBalanceDocument.Status.DRAFT:
            raise ValidationError(_("This opening balance document is already approved."))

        items = list(
            document.items.select_related("product").order_by("product_id", "pk")
        )
        if not items:
            raise ValidationError(_("Add at least one product to the opening balance."))

        product_ids = [item.product_id for item in items]
        locked_products = {
            product.pk: product
            for product in Product._base_manager.select_for_update()
            .filter(pk__in=product_ids)
            .order_by("pk")
        }
        if len(locked_products) != len(product_ids):
            raise ValidationError(_("An opening-balance product is no longer available."))
        if InventoryMovement._base_manager.filter(
            branch_id=document.branch_id,
            product_id__in=product_ids,
        ).exists() or InventoryValuation._base_manager.filter(
            branch_id=document.branch_id,
            product_id__in=product_ids,
        ).exists():
            raise ValidationError(
                _(
                    "Opening balances can only initialize products with no prior "
                    "movement or valuation in this branch."
                )
            )

        document.status = OpeningBalanceDocument.Status.APPROVED
        document.approved_by = approver
        document.approved_at = timezone.now()
        document._approval_in_progress = True
        document.full_clean()
        document.save(update_fields=(
            "status",
            "approved_by",
            "approved_at",
        ))

        for item in items:
            product = locked_products[item.product_id]
            if (
                not product.is_active
                or not product.is_stock_item
                or hasattr(product, "restaurant_menu_item")
            ):
                raise ValidationError({
                    "items": _("Opening balances require active raw-material items.")
                })
            InventoryValuation._base_manager.create(
                branch=document.branch,
                product=product,
                average_cost=item.unit_cost,
            )
            InventoryMovement._base_manager.create(
                branch=document.branch,
                product=product,
                reference_no=document.reference_no,
                movement_type="OPENING",
                qty_in=item.quantity,
                qty_out=0,
                balance_after=item.quantity,
                unit_cost=item.unit_cost,
                notes=document.notes,
                created_by=approver,
                opening_balance_item=item,
            )

        return document
