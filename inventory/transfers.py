from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from inventory.models import (
    InventoryMovement,
    InventoryTransfer,
    InventoryTransferAudit,
    InventoryTransferItem,
)
from inventory.services import InventoryService
from products.models import Product


SIX_PLACES = Decimal("0.000001")


class InventoryTransferService:
    @staticmethod
    def _audit(*, line, actor, action, from_status, to_status, notes=""):
        transfer = line.transfer
        InventoryTransferAudit.objects.create(
            transfer=transfer,
            line=line,
            action=action,
            from_status=from_status or "",
            to_status=to_status,
            actor=actor,
            notes=notes,
        )

    @staticmethod
    @transaction.atomic
    def create(*, source_branch, destination_branch, actor, items, notes=""):
        if source_branch is None or destination_branch is None:
            raise ValidationError("Select both source and destination branches.")
        if source_branch.pk == destination_branch.pk:
            raise ValidationError("Source and destination branches must differ.")
        if source_branch.company_id != destination_branch.company_id:
            raise ValidationError(
                "Transfer branches must belong to the same company."
            )
        if not items:
            raise ValidationError("Add at least one transfer item.")

        product_ids = [getattr(item["product"], "pk", item["product"]) for item in items]
        if len(product_ids) != len(set(product_ids)):
            raise ValidationError("A product may appear only once in a transfer.")

        locked_products = {
            product.pk: product
            for product in Product.objects.select_for_update()
            .filter(
                pk__in=product_ids,
                company_id=source_branch.company_id,
                is_active=True,
                is_stock_item=True,
            )
        }
        if len(locked_products) != len(product_ids):
            raise ValidationError(
                "Transfers require active raw-material products in the source company."
            )

        transfer = InventoryTransfer.objects.create(
            branch=source_branch,
            source_branch=source_branch,
            destination_branch=destination_branch,
            status=InventoryTransfer.Status.DRAFT,
            created_by=actor,
            notes=notes,
        )
        for item in items:
            product = locked_products[product_ids[len(
                [i for i in items if i is item]
            ) - 1]] if False else locked_products[
                getattr(item["product"], "pk", item["product"])
            ]
            quantity = item["quantity"]
            if (
                not isinstance(quantity, Decimal)
                or not quantity.is_finite()
                or quantity <= 0
            ):
                raise ValidationError(
                    "Transfer quantity must be a positive six-decimal quantity."
                )
            quantity = quantity.quantize(SIX_PLACES, rounding=ROUND_HALF_UP)
            if quantity <= 0:
                raise ValidationError(
                    "Transfer quantity must be positive at six-decimal precision."
                )
            line = InventoryTransferItem.objects.create(
                transfer=transfer,
                product=product,
                quantity=quantity,
                status=InventoryTransferItem.Status.DRAFT,
            )
            InventoryTransferService._audit(
                line=line,
                actor=actor,
                action="create",
                from_status="",
                to_status=InventoryTransferItem.Status.DRAFT,
                notes=notes,
            )
        return transfer

    @staticmethod
    def _sync_document_status(transfer):
        lines = list(transfer.items.all())
        statuses = {line.status for line in lines}
        if statuses and statuses == {InventoryTransferItem.Status.RECEIVED}:
            transfer.status = InventoryTransfer.Status.RECEIVED
            transfer.save(update_fields=("status",))
        elif InventoryTransferItem.Status.DISPATCHED in statuses:
            transfer.status = InventoryTransfer.Status.DISPATCHED
            transfer.save(update_fields=("status",))

    @staticmethod
    @transaction.atomic
    def dispatch(*, line_id, actor):
        try:
            line = (
                InventoryTransferItem.objects.select_for_update()
                .select_related(
                    "transfer",
                    "transfer__source_branch",
                    "transfer__destination_branch",
                    "product",
                )
                .get(pk=line_id)
            )
        except InventoryTransferItem.DoesNotExist:
            raise ValidationError("Transfer line does not exist.")
        if line.status != InventoryTransferItem.Status.DRAFT:
            raise ValidationError(
                "Only a draft transfer line can be dispatched."
            )
        transfer = line.transfer
        if (
            transfer.status == InventoryTransfer.Status.CANCELLED
            or transfer.source_branch_id == transfer.destination_branch_id
        ):
            raise ValidationError("This transfer cannot be dispatched.")

        InventoryService.remove_stock(
            product=line.product,
            branch=transfer.source_branch,
            qty=line.quantity,
            movement_type="TRANSFER_OUT",
            reference_no=f"TR-{transfer.pk}",
            notes=f"Inter-branch transfer {transfer.pk}",
            created_by=actor,
            transfer_item=line,
        )
        movement = (
            InventoryMovement.objects
            .filter(
                transfer_item=line,
                movement_type="TRANSFER_OUT",
            )
            .order_by("-pk")
            .first()
        )
        if movement is None:
            raise ValidationError("Transfer-out movement could not be posted.")

        line.transfer_out_movement = movement
        line.status = InventoryTransferItem.Status.DISPATCHED
        line.dispatched_at = timezone.now()
        line.dispatched_by = actor
        line.save(update_fields=(
            "transfer_out_movement",
            "status",
            "dispatched_at",
            "dispatched_by",
        ))
        transfer.status = InventoryTransfer.Status.DISPATCHED
        transfer.dispatched_at = timezone.now()
        transfer.dispatched_by = actor
        transfer.save(update_fields=("status", "dispatched_at", "dispatched_by"))
        InventoryTransferService._audit(
            line=line,
            actor=actor,
            action="dispatch",
            from_status=InventoryTransferItem.Status.DRAFT,
            to_status=InventoryTransferItem.Status.DISPATCHED,
        )
        return line

    @staticmethod
    @transaction.atomic
    def receive(*, line_id, destination_branch, actor):
        try:
            line = (
                InventoryTransferItem.objects.select_for_update()
                .select_related(
                    "transfer",
                    "transfer__source_branch",
                    "transfer__destination_branch",
                    "product",
                )
                .get(pk=line_id)
            )
        except InventoryTransferItem.DoesNotExist:
            raise ValidationError("Transfer line does not exist.")
        transfer = line.transfer
        if line.status == InventoryTransferItem.Status.RECEIVED:
            return line
        if line.status != InventoryTransferItem.Status.DISPATCHED:
            raise ValidationError(
                "Only a dispatched transfer line can be received."
            )
        if destination_branch.pk != transfer.destination_branch_id:
            raise ValidationError(
                "Receive the transfer only on its destination branch."
            )
        if destination_branch.company_id != transfer.source_branch.company_id:
            raise ValidationError(
                "The destination branch must belong to the transfer company."
            )

        source_movement = line.transfer_out_movement
        if source_movement is None:
            raise ValidationError(
                "The transfer has no dispatch cost snapshot."
            )
        InventoryService.add_stock(
            product=line.product,
            branch=destination_branch,
            qty=line.quantity,
            movement_type="TRANSFER_IN",
            reference_no=f"TR-{transfer.pk}",
            notes=f"Inter-branch transfer receipt {transfer.pk}",
            created_by=actor,
            unit_cost=source_movement.unit_cost,
            transfer_item=line,
        )
        movement = (
            InventoryMovement.objects
            .filter(
                transfer_item=line,
                movement_type="TRANSFER_IN",
            )
            .order_by("-pk")
            .first()
        )
        if movement is None:
            raise ValidationError("Transfer-in movement could not be posted.")

        line.transfer_in_movement = movement
        line.status = InventoryTransferItem.Status.RECEIVED
        line.received_at = timezone.now()
        line.received_by = actor
        line.save(update_fields=(
            "transfer_in_movement",
            "status",
            "received_at",
            "received_by",
        ))
        InventoryTransfer.objects.filter(pk=transfer.pk).update(
            status=InventoryTransfer.Status.RECEIVED,
            received_at=timezone.now(),
            received_by=actor,
        )
        InventoryTransferService._audit(
            line=line,
            actor=actor,
            action="receive",
            from_status=InventoryTransferItem.Status.DISPATCHED,
            to_status=InventoryTransferItem.Status.RECEIVED,
        )
        return line

    @staticmethod
    @transaction.atomic
    def cancel(*, line_id, actor, reason=""):
        try:
            line = (
                InventoryTransferItem.objects.select_for_update()
                .select_related("transfer")
                .get(pk=line_id)
            )
        except InventoryTransferItem.DoesNotExist:
            raise ValidationError("Transfer line does not exist.")
        if line.status != InventoryTransferItem.Status.DRAFT:
            raise ValidationError(
                "Only draft transfer lines can be cancelled."
            )
        line.status = InventoryTransferItem.Status.CANCELLED
        line.cancelled_at = timezone.now()
        line.cancelled_by = actor
        line.save(update_fields=("status", "cancelled_at", "cancelled_by"))
        line.transfer.status = InventoryTransfer.Status.CANCELLED
        line.transfer.cancelled_at = timezone.now()
        line.transfer.cancelled_by = actor
        line.transfer.save(update_fields=("status", "cancelled_at", "cancelled_by"))
        InventoryTransferService._audit(
            line=line,
            actor=actor,
            action="cancel",
            from_status=InventoryTransferItem.Status.DRAFT,
            to_status=InventoryTransferItem.Status.CANCELLED,
            notes=reason,
        )
        return line
