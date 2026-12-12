from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.utils.translation import gettext as _

from inventory.models import InventoryMovement, InventoryValuation, WasteLog
from inventory.services import InventoryService
from products.models import Product


class WasteRecordingError(ValueError):
    pass


class WasteRecordingService:
    @staticmethod
    @transaction.atomic
    def record(
        *,
        branch,
        product,
        quantity,
        reason,
        recorded_by=None,
        source_void=None,
        notes="",
    ):
        if not isinstance(quantity, Decimal) or not quantity.is_finite():
            raise WasteRecordingError(_("Enter a valid waste quantity."))
        quantity = quantity.quantize(
            Decimal("0.000001"),
            rounding=ROUND_HALF_UP,
        )
        if quantity <= 0:
            raise WasteRecordingError(_("Waste quantity must be greater than zero."))

        if reason not in WasteLog.Reason.values:
            raise WasteRecordingError(_("Choose a valid waste reason."))

        if source_void is not None:
            existing = (
                WasteLog.objects.select_for_update()
                .filter(source_void=source_void, product=product)
                .first()
            )
            if existing is not None:
                return existing

        locked_product = (
            Product.objects.select_for_update()
            .filter(pk=product.pk, company_id=branch.company_id)
            .first()
        )
        if (
            locked_product is None
            or not locked_product.is_active
            or not locked_product.is_stock_item
            or hasattr(locked_product, "restaurant_menu_item")
        ):
            raise WasteRecordingError(
                _("Waste requires an active raw-material product.")
            )

        reference_no = (
            f"WASTE-{source_void.pk}" if source_void is not None
            else f"WASTE-{branch.pk}-{locked_product.pk}"
        )
        try:
            InventoryService.remove_stock(
                product=locked_product,
                branch=branch,
                qty=quantity,
                movement_type="WASTE",
                reference_no=reference_no,
                notes=notes,
                created_by=recorded_by,
            )
        except ValueError as error:
            raise WasteRecordingError(str(error)) from error
        movement = (
            InventoryMovement.objects
            .filter(
                branch=branch,
                product=locked_product,
                movement_type="WASTE",
                reference_no=reference_no,
            )
            .order_by("-pk")
            .first()
        )
        if movement is None:
            raise WasteRecordingError(_("The waste movement could not be recorded."))

        record = WasteLog.objects.create(
            branch=branch,
            source_void=source_void,
            product=locked_product,
            quantity=quantity,
            reason=reason,
            unit_cost=movement.unit_cost,
            total_cost=movement.total_cost,
            inventory_movement=movement,
            user=recorded_by,
        )
        return record
