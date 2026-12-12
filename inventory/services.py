from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.db.models import Sum
from django.utils.translation import gettext as _

from inventory.models import InventoryMovement, InventoryValuation
from products.models import Product
from tenancy.context import get_active_branch, has_active_branch_context


_SIX_PLACES = Decimal("0.000001")


class InventoryService:
    @staticmethod
    def _validated_quantity(qty):
        if (
            not isinstance(qty, Decimal)
            or not qty.is_finite()
            or qty <= 0
        ):
            raise ValueError(
                _("Quantity must be a finite Decimal greater than zero.")
            )
        qty = qty.quantize(_SIX_PLACES, rounding=ROUND_HALF_UP)
        if qty <= 0:
            raise ValueError(
                _("Quantity must be greater than zero at six-decimal precision.")
            )
        return qty

    @staticmethod
    def _validated_branch(product, branch, *, enforce_active=True):
        if branch is None and has_active_branch_context():
            branch = get_active_branch()
        if branch is None or product.company_id != branch.company_id:
            raise ValueError(_("Select the product's branch explicitly."))
        if enforce_active and has_active_branch_context():
            active_branch = get_active_branch()
            if active_branch is None or active_branch.pk != branch.pk:
                raise ValueError(_("The movement must match the active branch."))
        return branch

    @staticmethod
    def _lock_product(product, branch):
        try:
            locked_product = (
                Product._base_manager.select_for_update()
                .get(pk=product.pk, company_id=branch.company_id)
            )
        except Product.DoesNotExist:
            raise ValueError(_("The product does not belong to this branch.")) from None
        if (
            not locked_product.is_active
            or not locked_product.is_stock_item
            or hasattr(locked_product, "restaurant_menu_item")
        ):
            raise ValueError(_("Inventory movements require an active raw-material item."))
        return locked_product

    @staticmethod
    def current_balance(product, branch):
        branch = InventoryService._validated_branch(
            product,
            branch,
            enforce_active=False,
        )
        totals = InventoryMovement._base_manager.filter(
            product_id=product.pk,
            branch_id=branch.pk,
        ).aggregate(
            qty_in=Sum("qty_in"),
            qty_out=Sum("qty_out"),
        )
        return (
            (totals["qty_in"] or Decimal("0"))
            - (totals["qty_out"] or Decimal("0"))
        ).quantize(_SIX_PLACES)

    @staticmethod
    @transaction.atomic
    def add_stock(
        product,
        qty,
        movement_type,
        reference_no="",
        notes="",
        created_by=None,
        unit_cost=None,
        receiving_document_item=None,
        opening_balance_item=None,
        transfer_item=None,
        branch=None,
    ):
        qty = InventoryService._validated_quantity(qty)
        branch = InventoryService._validated_branch(product, branch)
        product = InventoryService._lock_product(product, branch)

        if movement_type == "PURCHASE" and receiving_document_item is None:
            raise ValueError(
                _("Purchase stock must be posted from a receiving document.")
            )
        if movement_type != "PURCHASE" and receiving_document_item is not None:
            raise ValueError(
                _("A receiving document can only source a purchase movement.")
            )
        if movement_type == "OPENING" and opening_balance_item is None:
            raise ValueError(
                _("Opening stock must be posted from an approved opening document.")
            )
        if movement_type != "OPENING" and opening_balance_item is not None:
            raise ValueError(
                _("An opening document can only source an opening movement.")
            )
        if movement_type == "TRANSFER_IN" and transfer_item is None:
            raise ValueError(
                _("Transfer-in stock must be posted from a transfer line.")
            )
        if movement_type != "TRANSFER_IN" and transfer_item is not None:
            raise ValueError(
                _("A transfer line can only source a transfer-in movement.")
            )

        current_balance = InventoryService.current_balance(product, branch)
        new_balance = current_balance + qty

        if movement_type == "OPENING":
            if (
                opening_balance_item.product_id != product.pk
                or opening_balance_item.branch_id != branch.pk
            ):
                raise ValueError(_("The opening document does not match this product and branch."))
            unit_cost = opening_balance_item.unit_cost
        elif movement_type == "TRANSFER_IN":
            if unit_cost is None:
                raise ValueError(
                    _("A transfer-in movement requires the dispatch cost snapshot.")
                )
            valuation = (
                InventoryValuation._base_manager.select_for_update()
                .filter(branch_id=branch.pk, product_id=product.pk)
                .first()
            )
            if valuation is not None:
                incoming_value = qty * unit_cost
                existing_value = current_balance * valuation.average_cost
                new_valuation = (
                    (existing_value + incoming_value)
                    / (current_balance + qty)
                ).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
                valuation.average_cost = new_valuation
                valuation.save(update_fields=("average_cost",))
            else:
                InventoryValuation._base_manager.create(
                    branch=branch,
                    product=product,
                    average_cost=unit_cost,
                )
            unit_cost = unit_cost.quantize(
                Decimal("0.000001"),
                rounding=ROUND_HALF_UP,
            )
        elif movement_type != "PURCHASE":
            valuation = (
                InventoryValuation._base_manager.select_for_update()
                .filter(branch_id=branch.pk, product_id=product.pk)
                .first()
            )
            if valuation is None:
                if movement_type != "RETURN":
                    raise ValueError(
                        _(
                            "An approved, costed opening balance is required "
                            "before adding stock."
                        )
                    )
                unit_cost = None
            else:
                if movement_type == "RETURN" and unit_cost is not None:
                    unit_cost = unit_cost.quantize(
                        Decimal("0.000001"),
                        rounding=ROUND_HALF_UP,
                    )
                    old_balance = current_balance
                    new_weighted_cost = (
                        (
                            Decimal(old_balance) * valuation.average_cost
                            + Decimal(qty) * unit_cost
                        )
                        / Decimal(new_balance)
                    ).quantize(
                        Decimal("0.000001"),
                        rounding=ROUND_HALF_UP,
                    )
                    valuation.average_cost = new_weighted_cost
                    valuation.save(update_fields=("average_cost",))
                elif movement_type != "RETURN":
                    unit_cost = valuation.average_cost

        InventoryMovement._base_manager.create(
            branch=branch,
            product=product,
            reference_no=reference_no,
            movement_type=movement_type,
            qty_in=qty,
            qty_out=0,
            balance_after=new_balance,
            unit_cost=unit_cost,
            notes=notes,
            created_by=created_by,
            receiving_document_item=receiving_document_item,
            opening_balance_item=opening_balance_item,
            transfer_item=transfer_item,
        )
        return new_balance

    @staticmethod
    @transaction.atomic
    def remove_stock(
        product,
        qty,
        movement_type,
        reference_no="",
        notes="",
        created_by=None,
        allow_negative=False,
        transfer_item=None,
        branch=None,
    ):
        qty = InventoryService._validated_quantity(qty)
        branch = InventoryService._validated_branch(product, branch)
        if allow_negative:
            raise ValueError(_("Negative stock is not permitted."))
        if movement_type != "TRANSFER_OUT" and transfer_item is not None:
            raise ValueError(_("A transfer line can only source a transfer-out movement."))

        product = InventoryService._lock_product(product, branch)
        current_balance = InventoryService.current_balance(product, branch)
        if current_balance < qty:
            raise ValueError(
                _(
                    "Insufficient stock for %(product)s; available quantity: %(available)s."
                ) % {
                    "product": product.name,
                    "available": f"{current_balance:.6f}",
                }
            )

        valuation = (
            InventoryValuation._base_manager.select_for_update()
            .filter(branch_id=branch.pk, product_id=product.pk)
            .first()
        )
        if valuation is None:
            raise ValueError(
                _(
                    "A documented opening cost is required before stock-out for %(product)s; "
                    "available quantity: %(available)s."
                ) % {
                    "product": product.name,
                    "available": f"{current_balance:.6f}",
                }
            )

        new_balance = current_balance - qty
        InventoryMovement._base_manager.create(
            branch=branch,
            product=product,
            reference_no=reference_no,
            movement_type=movement_type,
            qty_in=0,
            qty_out=qty,
            balance_after=new_balance,
            unit_cost=valuation.average_cost,
            notes=notes,
            created_by=created_by,
            transfer_item=transfer_item,
        )
        return new_balance
