from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.permissions import has_authority
from inventory.models import (
    InventoryMovement,
    StocktakeItem,
    StocktakeSession,
)
from inventory.services import InventoryService
from products.models import Product


STOCKTAKE_MAX_AGE = timezone.timedelta(hours=24)
SIX_PLACES = Decimal("0.000001")


class StocktakeService:
    @staticmethod
    @transaction.atomic
    def create(*, branch, created_by, product_ids=None, notes=""):
        if branch is None:
            raise ValidationError("Select a branch for the stocktake.")
        if StocktakeSession.objects.select_for_update().filter(
            branch=branch,
            status__in=(StocktakeSession.Status.OPEN, StocktakeSession.Status.COUNTED),
        ).exists():
            raise ValidationError(
                "A stocktake session is already open for this branch."
            )

        queryset = Product.objects.filter(
            company=branch.company,
            is_active=True,
            is_stock_item=True,
        )
        if product_ids is not None:
            queryset = queryset.filter(pk__in=set(product_ids))
        products = [
            product
            for product in queryset.order_by("pk")
            if not hasattr(product, "restaurant_menu_item")
        ]
        if product_ids is not None and len(products) != len(set(product_ids)):
            raise ValidationError(
                "Stocktakes require active raw-material products in this branch."
            )
        if not products:
            raise ValidationError("Add at least one raw-material product.")

        session = StocktakeSession.objects.create(
            branch=branch,
            created_by=created_by,
            status=StocktakeSession.Status.OPEN,
            notes=notes,
        )
        for product in products:
            StocktakeItem.objects.create(
                branch=branch,
                session=session,
                product=product,
                expected_quantity=InventoryService.current_balance(product, branch),
                status=StocktakeItem.Status.UNCOUNTED,
            )
        return session

    @staticmethod
    @transaction.atomic
    def count_item(*, session_id, product_id, counted_quantity):
        try:
            session = (
                StocktakeSession.objects.select_for_update()
                .select_related("branch")
                .get(pk=session_id)
            )
        except StocktakeSession.DoesNotExist:
            raise ValidationError("The stocktake session does not exist.")
        if session.status not in (
            StocktakeSession.Status.OPEN,
            StocktakeSession.Status.COUNTED,
        ):
            raise ValidationError(
                "Only an open stocktake session can be counted."
            )
        try:
            item = (
                StocktakeItem.objects.select_for_update()
                .select_related("product")
                .get(session=session, product_id=product_id)
            )
        except StocktakeItem.DoesNotExist:
            raise ValidationError(
                "The product is not part of this stocktake session."
            )

        if counted_quantity is None:
            item.counted_quantity = None
            item.variance = None
            item.status = StocktakeItem.Status.UNCOUNTED
        else:
            if (
                not isinstance(counted_quantity, Decimal)
                or not counted_quantity.is_finite()
                or counted_quantity < 0
            ):
                raise ValidationError(
                    "Enter a finite counted quantity greater than or equal to zero."
                )
            counted_quantity = counted_quantity.quantize(
                SIX_PLACES,
                rounding=ROUND_HALF_UP,
            )
            variance = (
                counted_quantity - item.expected_quantity
            ).quantize(SIX_PLACES, rounding=ROUND_HALF_UP)
            item.counted_quantity = counted_quantity
            item.variance = variance
            if variance == 0:
                item.status = StocktakeItem.Status.ZERO
            elif variance > 0:
                item.status = StocktakeItem.Status.POSITIVE
            else:
                item.status = StocktakeItem.Status.NEGATIVE
            session.status = StocktakeSession.Status.COUNTED
        item.save(update_fields=("counted_quantity", "variance", "status"))
        session.save(update_fields=("status",))
        return item

    @staticmethod
    def _has_accountant_approval(user, branch):
        if not getattr(user, "is_authenticated", False):
            return False
        assignments = user.role_assignments.filter(
            branch=branch,
            role__is_active=True,
            role__code="accountant",
            role__rolepermission__permission__code="inventory.approve_stocktake",
            role__rolepermission__permission__is_active=True,
        )
        return assignments.exists()

    @staticmethod
    @transaction.atomic
    def approve(*, session_id, approver, reason):
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError("Approval reason/notes are required.")
        try:
            session = (
                StocktakeSession.objects.select_for_update()
                .select_related("branch")
                .get(pk=session_id)
            )
        except StocktakeSession.DoesNotExist:
            raise ValidationError("The stocktake session does not exist.")
        if session.status == StocktakeSession.Status.POSTED:
            raise ValidationError("This stocktake session is already posted.")
        if session.status != StocktakeSession.Status.COUNTED:
            raise ValidationError(
                "Only a counted stocktake session can be approved."
            )
        if not StocktakeService._has_accountant_approval(
            approver,
            session.branch,
        ):
            raise PermissionDenied(
                "Only the active accountant role can approve stocktakes."
            )
        if timezone.now() - session.created_at > STOCKTAKE_MAX_AGE:
            raise ValidationError(
                "The stocktake session is stale. Close it and start a new one."
            )

        items = list(
            StocktakeItem.objects.select_for_update()
            .select_related("product")
            .filter(session=session)
            .order_by("pk")
        )
        for item in items:
            if item.status == StocktakeItem.Status.UNCOUNTED:
                continue
            if item.variance is None or item.variance == 0:
                continue
            if item.variance > 0:
                movement_balance = InventoryService.add_stock(
                    product=item.product,
                    branch=session.branch,
                    qty=item.variance,
                    movement_type="ADJUSTMENT",
                    reference_no=f"STK-{session.pk}",
                    notes=reason,
                    created_by=approver,
                )
            else:
                movement_balance = InventoryService.remove_stock(
                    product=item.product,
                    branch=session.branch,
                    qty=-item.variance,
                    movement_type="ADJUSTMENT",
                    reference_no=f"STK-{session.pk}",
                    notes=reason,
                    created_by=approver,
                )
            movement = (
                InventoryMovement.objects
                .filter(
                    branch=session.branch,
                    product=item.product,
                    movement_type="ADJUSTMENT",
                    reference_no=f"STK-{session.pk}",
                )
                .order_by("-pk")
                .first()
            )
            if movement is not None:
                movement.stocktake_item = item
                movement.save(update_fields=("stocktake_item",))
                item.movement = movement
                item.save(update_fields=("movement",))

        session.status = StocktakeSession.Status.POSTED
        session.approved_at = timezone.now()
        session.approved_by = approver
        session.approval_reason = reason.strip()
        session.save(update_fields=(
            "status",
            "approved_at",
            "approved_by",
            "approval_reason",
        ))
        return session

    @staticmethod
    @transaction.atomic
    def close(*, session_id, closed_by, reason=""):
        try:
            session = (
                StocktakeSession.objects.select_for_update()
                .get(pk=session_id)
            )
        except StocktakeSession.DoesNotExist:
            raise ValidationError("The stocktake session does not exist.")
        if session.status in (
            StocktakeSession.Status.POSTED,
            StocktakeSession.Status.CLOSED,
        ):
            raise ValidationError(
                "Posted or closed stocktake sessions are immutable."
            )
        session.status = StocktakeSession.Status.CLOSED
        session.closed_at = timezone.now()
        session.closed_by = closed_by
        if reason:
            session.notes = reason
        session.save(update_fields=("status", "closed_at", "closed_by", "notes"))
        return session
