from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
from functools import wraps
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.permissions import has_authority
from core.models import PAYMENT_METHOD_CHOICES, SystemSetting
from core.validators import validate_english_arabic_text
from finance.models import CashBox, TillSession
from finance.services import (
    CashService,
    business_day_is_closed,
    current_business_day,
)
from inventory.services import InventoryService
from inventory.features import inventory_enabled, inventory_setting
from inventory.models import InventoryMovement
from parties.models import Party
from products.models import Product
from sales.models import SalesInvoice, SalesItem, SalesReturnItem
from sales.services import (
    SalesInvoiceService,
    SalesPostingService,
    calculate_invoice_totals,
)
from tenancy.context import get_active_branch, has_active_branch_context

from .models import (
    KitchenTicket,
    KitchenTicketItem,
    KitchenPrintJob,
    KitchenTicketPrinterRoute,
    AuditLog,
    ModifiedDiscount,
    MenuModifierGroup,
    MenuModifierOption,
    RecipeIngredient,
    RestaurantCombo,
    RestaurantCheck,
    RestaurantDevice,
    RestaurantCheckItem,
    RestaurantMenuItem,
    RestaurantMenuItemPrinter,
    RestaurantOrder,
    RestaurantOrderItem,
    RestaurantOrderItemVoid,
    OrderReturn,
    OrderReturnItem,
    RestaurantVoidApprovalPIN,
    RestaurantVoidReason,
    RestaurantPayment,
    RestaurantPaymentTender,
)
from .discounts import (
    ModifiedDiscountError,
    active_modified_discounts,
    modified_discount_requires_manager_approval,
    validate_discount_margin,
)


CENT = Decimal("0.01")


def money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


class RestaurantServiceError(Exception):
    pass


def _new_number(prefix):
    return f"{prefix}-{timezone.localdate():%y%m%d}-{uuid4().hex[:8].upper()}"


class _NoOpenTillError(RestaurantServiceError):
    def __init__(self, user, branch, action, entity_id=None):
        super().__init__("No open till. Open a new till first.")
        self.user = user
        self.branch = branch
        self.action = action
        self.entity_id = entity_id
        self.audit_recorded = False


def _record_no_open_till_rejection(error):
    if not isinstance(error, _NoOpenTillError) or error.audit_recorded:
        return
    RestaurantAuditService.record(
        action=f"{error.action}_rejected_no_open_till",
        entity_type="restaurant_order",
        entity_id=error.entity_id,
        branch=error.branch,
        actor=(
            error.user
            if getattr(error.user, "is_authenticated", False)
            else None
        ),
        reason="No open till for the acting cashier.",
        details={"attempted_action": error.action},
    )
    error.audit_recorded = True


def _audit_no_open_till_rejection(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except _NoOpenTillError as error:
            if connection.in_atomic_block:
                raise
            _record_no_open_till_rejection(error)
            raise RestaurantServiceError(str(error)) from error

    return wrapped


def _validate_text(value, field_name):
    if not isinstance(value, str):
        raise RestaurantServiceError(f"Invalid {field_name}.")
    try:
        validate_english_arabic_text(value)
    except ValidationError as error:
        raise RestaurantServiceError(
            f"Invalid {field_name}: {error.messages[0]}"
        ) from error


class RestaurantAuditService:
    @staticmethod
    @transaction.atomic
    def record(
        *,
        action,
        entity_type,
        entity_id=None,
        branch=None,
        actor=None,
        approved_by=None,
        reason="",
        before=None,
        after=None,
        ip_address=None,
        details=None,
    ):
        details = details or {}
        if branch is None and has_active_branch_context():
            branch = get_active_branch()
        return AuditLog.objects.create(
            branch=branch,
            actor=actor,
            approved_by=approved_by,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            object_type=entity_type,
            object_id=entity_id,
            reason=reason,
            before=before or {},
            after=after or {},
            ip_address=ip_address,
            details=details,
        )


def _require_open_till(user, branch, *, action, entity_id=None):
    if user is None:
        return None

    till_session = (
        TillSession.objects.select_for_update()
        .filter(
            branch=branch,
            opened_by=user,
            status="OPEN",
        )
        .first()
    )
    if till_session is not None:
        return till_session

    raise _NoOpenTillError(user, branch, action, entity_id)


def record_no_open_till_rejection(error):
    _record_no_open_till_rejection(error)


def _require_restaurant_service_actor(
    user,
    branch,
    permission_codes,
    *,
    action,
    entity_type,
    entity_id=None,
    ip_address=None,
):
    allowed = bool(
        user
        and user.is_authenticated
        and branch
        and branch.is_active
        and branch.company.is_active
        and (
            user.is_superuser
            or user.role_assignments.filter(
                branch=branch,
                role__is_active=True,
                role__rolepermission__permission__code__in=permission_codes,
                role__rolepermission__permission__is_active=True,
            ).exists()
        )
    )
    if allowed:
        return
    RestaurantAuditService.record(
        action="permission_denied",
        entity_type=entity_type,
        entity_id=entity_id,
        branch=branch,
        actor=user if user and user.is_authenticated else None,
        reason=f"Permission denied for restaurant {action}.",
        ip_address=ip_address,
        details={"attempted_action": action},
    )
    raise RestaurantServiceError(
        f"You do not have permission to {action} in this branch."
    )


class RestaurantManagerApprovalService:
    MAX_FAILED_ATTEMPTS = 5
    LOCKOUT_DURATION = timedelta(minutes=5)
    MANAGER_PERMISSION_BY_ACTION = {
        "void": "restaurant.manage_orders",
        "comp": "restaurant.can_comp_items",
        "discount": "pos.approve_discount",
        "return": "pos.approve_late_return",
    }

    @staticmethod
    def _user_has_branch_authority(user, branch, code):
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        return user.role_assignments.filter(
            branch=branch,
            role__is_active=True,
            role__rolepermission__permission__code=code,
            role__rolepermission__permission__is_active=True,
        ).exists()

    @classmethod
    def validate_approver(
        cls,
        *,
        approver,
        actor,
        branch,
        permission_code,
        message="The approving manager is not authorized for this branch.",
    ):
        if (
            not approver
            or not approver.is_active
            or approver.pk == getattr(actor, "pk", None)
            or not cls._user_has_branch_authority(
                approver,
                branch,
                permission_code,
            )
        ):
            raise RestaurantServiceError(message)
        return approver

    @classmethod
    @transaction.atomic
    def verify_manager_pin(
        cls,
        pin,
        *,
        manager_username,
        branch,
        permission_code,
        actor,
        action,
        entity_type,
        entity_id=None,
        ip_address=None,
    ):
        if not branch or not actor or not actor.is_authenticated:
            raise RestaurantServiceError(
                "A signed-in user and active branch are required to verify manager approval."
            )
        try:
            return cls.authorize(
                user=actor,
                branch=branch,
                manager_username=manager_username,
                manager_pin=pin,
                permission_code=permission_code,
                manager_permission_code=cls.MANAGER_PERMISSION_BY_ACTION.get(
                    action,
                    permission_code,
                ),
                force_manager=True,
            )
        except RestaurantServiceError:
            cls.record_failed_attempt(
                manager_username=manager_username,
                branch=branch,
                actor=actor,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                ip_address=ip_address,
            )
            return None

    @classmethod
    def authorize(
        cls,
        *,
        user,
        branch,
        manager_username,
        manager_pin,
        permission_code,
        manager_permission_code="restaurant.manage_orders",
        message="Manager approval PIN is required.",
        force_manager=False,
    ):
        if (
            not force_manager
            and cls._user_has_branch_authority(user, branch, permission_code)
        ):
            return None
        if not manager_username or not manager_pin:
            raise RestaurantServiceError(message)
        if (
            len(manager_pin) < 4
            or len(manager_pin) > 8
            or not manager_pin.isdigit()
        ):
            raise RestaurantServiceError("Enter a valid manager PIN.")

        user_model = get_user_model()
        manager = user_model._default_manager.filter(
            **{
                user_model.USERNAME_FIELD: manager_username,
                "is_active": True,
            }
        ).first()
        if (
            manager is None
            or manager.pk == getattr(user, "pk", None)
            or not cls._user_has_branch_authority(
                manager,
                branch,
                manager_permission_code,
            )
        ):
            raise RestaurantServiceError(
                "Manager approval could not be verified."
            )
        try:
            approval_pin = (
                RestaurantVoidApprovalPIN.objects
                .select_for_update()
                .get(user=manager)
            )
        except RestaurantVoidApprovalPIN.DoesNotExist:
            approval_pin = None
        now = timezone.now()
        if approval_pin is None:
            raise RestaurantServiceError(
                "Manager approval could not be verified."
            )
        if approval_pin.locked_until and approval_pin.locked_until > now:
            raise RestaurantServiceError(
                "Manager PIN is locked after failed attempts. Try again in five minutes."
            )
        if approval_pin.locked_until and approval_pin.locked_until <= now:
            approval_pin.failed_attempts = 0
            approval_pin.locked_until = None
        if not approval_pin.check_pin(manager_pin):
            raise RestaurantServiceError(
                "Manager approval could not be verified."
            )
        approval_pin.failed_attempts = 0
        approval_pin.locked_until = None
        approval_pin.save(update_fields=(
            "failed_attempts",
            "locked_until",
            "updated_at",
        ))
        return manager

    @classmethod
    @transaction.atomic
    def record_failed_attempt(
        cls,
        *,
        manager_username,
        branch,
        actor,
        action,
        entity_type,
        entity_id=None,
        ip_address=None,
    ):
        user_model = get_user_model()
        manager = user_model._default_manager.filter(
            **{
                user_model.USERNAME_FIELD: manager_username,
                "is_active": True,
            }
        ).first() if manager_username else None
        pin_record = None
        now = timezone.now()
        manager_permission = cls.MANAGER_PERMISSION_BY_ACTION.get(action)
        if (
            manager is not None
            and manager_permission
            and cls._user_has_branch_authority(
                manager,
                branch,
                manager_permission,
            )
        ):
            try:
                pin_record = (
                    RestaurantVoidApprovalPIN.objects
                    .select_for_update()
                    .get(user=manager)
                )
            except RestaurantVoidApprovalPIN.DoesNotExist:
                pass
        if pin_record is not None:
            if pin_record.locked_until and pin_record.locked_until > now:
                pass
            else:
                if pin_record.locked_until and pin_record.locked_until <= now:
                    pin_record.failed_attempts = 0
                    pin_record.locked_until = None
                pin_record.failed_attempts += 1
                if pin_record.failed_attempts >= cls.MAX_FAILED_ATTEMPTS:
                    pin_record.locked_until = now + cls.LOCKOUT_DURATION
                pin_record.save(update_fields=(
                    "failed_attempts",
                    "locked_until",
                    "updated_at",
                ))
        RestaurantAuditService.record(
            branch=branch,
            actor=actor,
            action="manager_pin_failed",
            entity_type=entity_type,
            entity_id=entity_id,
            ip_address=ip_address,
            reason="Manager PIN verification failed.",
            details={
                "attempted_action": action,
                "manager_username": manager_username or "",
                "failed_attempts": (
                    pin_record.failed_attempts
                    if pin_record is not None
                    else None
                ),
                "locked_until": (
                    pin_record.locked_until.isoformat()
                    if pin_record is not None and pin_record.locked_until
                    else None
                ),
            },
        )


class RestaurantReturnService:
    @staticmethod
    def _user_has_branch_authority(user, branch, code):
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        return user.role_assignments.filter(
            branch=branch,
            role__is_active=True,
            role__rolepermission__permission__code=code,
            role__rolepermission__permission__is_active=True,
        ).exists()

    @classmethod
    def _manager_return_approval(
        cls,
        *,
        user,
        branch,
        manager_username,
        manager_pin,
        approved_by=None,
        message="Manager approval PIN is required for this late return.",
    ):
        if approved_by is not None:
            return RestaurantManagerApprovalService.validate_approver(
                approver=approved_by,
                actor=user,
                branch=branch,
                permission_code="pos.approve_late_return",
            )
        return RestaurantManagerApprovalService.authorize(
            user=user,
            branch=branch,
            manager_username=manager_username,
            manager_pin=manager_pin,
            permission_code="pos.approve_late_return",
            manager_permission_code="pos.approve_late_return",
            message=message,
        )

    @staticmethod
    def _allocate_amount(amount, items, weights):
        amount = money(amount)
        total_weight = sum(weights.values(), Decimal("0"))
        if amount == 0:
            return {item.pk: Decimal("0.00") for item in items}
        if total_weight <= 0:
            raise RestaurantServiceError(
                "The paid order amounts cannot be allocated to its items."
            )

        allocations = {}
        remainders = {}
        for item in items:
            exact = amount * weights[item.pk] / total_weight
            allocated = exact.quantize(CENT, rounding=ROUND_DOWN)
            allocations[item.pk] = allocated
            remainders[item.pk] = exact - allocated
        cents_left = int(
            (amount - sum(allocations.values(), Decimal("0.00"))) / CENT
        )
        ranked_items = sorted(
            items,
            key=lambda item: (-remainders[item.pk], item.pk),
        )
        for item in ranked_items[:cents_left]:
            allocations[item.pk] += CENT
        return allocations

    @staticmethod
    def _legacy_return_quantities(order, items):
        if not order.sales_invoice_id:
            return {}
        returned_by_product = dict(
            SalesReturnItem.objects
            .filter(sales_item__invoice_id=order.sales_invoice_id)
            .values("sales_item__product_id")
            .annotate(total=Sum("qty"))
            .values_list("sales_item__product_id", "total")
        )
        returned_by_item = {}
        for item in items:
            product_id = item.menu_item.product_id
            remaining = returned_by_product.get(product_id, Decimal("0"))
            returned = min(item.quantity, remaining)
            returned_by_item[item.pk] = returned
            returned_by_product[product_id] = remaining - returned
        return returned_by_item

    @classmethod
    def returnable_quantities(cls, order, items=None):
        items = list(
            items
            if items is not None
            else order.items.filter(is_voided=False)
            .select_related("menu_item")
            .order_by("pk")
        )
        returned_by_item = dict(
            OrderReturnItem.objects
            .filter(order_item__in=items)
            .values("order_item_id")
            .annotate(total=Sum("quantity"))
            .values_list("order_item_id", "total")
        )
        legacy_by_item = cls._legacy_return_quantities(order, items)
        return {
            item.pk: max(
                Decimal("0"),
                item.quantity
                - returned_by_item.get(item.pk, Decimal("0"))
                - legacy_by_item.get(item.pk, Decimal("0")),
            )
            for item in items
        }

    @staticmethod
    def _allocate_order_components(order, items):
        invoice = order.sales_invoice
        line_subtotals = {
            item.pk: money(item.quantity * item.unit_price)
            for item in items
        }
        if sum(line_subtotals.values(), Decimal("0.00")) != money(
            invoice.invoice_total
        ):
            raise RestaurantServiceError(
                "The order lines do not match the paid invoice total."
            )

        discount = {
            item.pk: RestaurantOrderService.item_discount_amount(item)
            for item in items
        }
        item_discount_total = sum(discount.values(), Decimal("0.00"))
        order_discount_amount = money(
            (invoice.discount_amount or Decimal("0"))
            - item_discount_total
        )
        order_discount = RestaurantReturnService._allocate_amount(
            order_discount_amount,
            items,
            {
                item.pk: line_subtotals[item.pk] - discount[item.pk]
                for item in items
            },
        )
        discount = {
            item.pk: discount[item.pk] + order_discount[item.pk]
            for item in items
        }
        after_discount = {
            item.pk: line_subtotals[item.pk] - discount[item.pk]
            for item in items
        }
        service_charge = RestaurantReturnService._allocate_amount(
            invoice.charge_amount or Decimal("0"),
            items,
            after_discount,
        )
        taxable = {
            item.pk: after_discount[item.pk] + service_charge[item.pk]
            for item in items
        }
        tax = RestaurantReturnService._allocate_amount(
            invoice.vat_amount or Decimal("0"),
            items,
            taxable,
        )
        components = {
            item.pk: {
                "subtotal_amount": line_subtotals[item.pk],
                "discount_amount": discount[item.pk],
                "service_charge_amount": service_charge[item.pk],
                "tax_amount": tax[item.pk],
            }
            for item in items
        }
        allocated_total = sum(
            (
                parts["subtotal_amount"]
                - parts["discount_amount"]
                + parts["service_charge_amount"]
                + parts["tax_amount"]
                for parts in components.values()
            ),
            Decimal("0.00"),
        )
        if allocated_total != money(invoice.net_total):
            raise RestaurantServiceError(
                "The paid invoice totals cannot be allocated exactly."
            )
        return components

    @classmethod
    def preview_return_amounts(cls, order, items=None):
        items = list(
            items
            if items is not None
            else order.items.filter(is_voided=False)
            .select_related("menu_item__product")
            .order_by("pk")
        )
        components = cls._allocate_order_components(order, items)
        previous_lines = {
            row["order_item_id"]: row
            for row in OrderReturnItem.objects
            .filter(order_item__in=items)
            .values("order_item_id")
            .annotate(
                quantity=Sum("quantity"),
                subtotal_amount=Sum("subtotal_amount"),
                discount_amount=Sum("discount_amount"),
                service_charge_amount=Sum("service_charge_amount"),
                tax_amount=Sum("tax_amount"),
            )
        }
        legacy_quantities = cls._legacy_return_quantities(order, items)
        previews = {}
        for item in items:
            previous = previous_lines.get(item.pk, {})
            legacy_quantity = legacy_quantities.get(
                item.pk,
                Decimal("0"),
            )
            returned_quantity = (
                previous.get("quantity") or Decimal("0")
            ) + legacy_quantity
            returned_components = {}
            for name, amount in components[item.pk].items():
                legacy_amount = cls._component_at_quantity(
                    amount,
                    legacy_quantity,
                    item.quantity,
                )
                returned_components[name] = (
                    previous.get(name) or Decimal("0.00")
                ) + legacy_amount
            previews[item.pk] = {
                "ordered_quantity": item.quantity,
                "returned_quantity": returned_quantity,
                "components": components[item.pk],
                "returned_components": returned_components,
            }
        return previews

    @staticmethod
    def _component_at_quantity(amount, quantity, ordered_quantity):
        if quantity >= ordered_quantity:
            return amount
        return money(amount * quantity / ordered_quantity)

    @classmethod
    @transaction.atomic
    def create_return(
        cls,
        order_or_id,
        *args,
        refund_method=None,
        reason=None,
        note="",
        approved_by=None,
        manager_username="",
        manager_pin="",
        user=None,
        ip_address=None,
    ):
        if isinstance(order_or_id, RestaurantOrder):
            if len(args) < 2 or len(args) > 5:
                raise RestaurantServiceError(
                    "Pass the acting user, return lines, refund method, and reason with the order."
                )
            user, lines = args[:2]
            if len(args) > 2:
                if refund_method is not None:
                    raise RestaurantServiceError(
                        "Specify the refund method only once."
                    )
                refund_method = args[2]
            if len(args) > 3:
                if reason is not None:
                    raise RestaurantServiceError(
                        "Specify the return reason only once."
                    )
                reason = args[3]
            if len(args) > 4:
                if approved_by is not None:
                    raise RestaurantServiceError(
                        "Specify the approving manager only once."
                    )
                approved_by = args[4]
            order_id = order_or_id.pk
            _require_restaurant_service_actor(
                user,
                order_or_id.branch,
                (
                    "restaurant.access",
                    "restaurant.manage_orders",
                    "restaurant.can_process_returns",
                ),
                action="return",
                entity_type="restaurant_order",
                entity_id=order_or_id.pk,
                ip_address=ip_address,
            )
        else:
            if len(args) != 1:
                raise RestaurantServiceError(
                    "Return lines are required."
                )
            (lines,) = args
            order_id = order_or_id
        try:
            order = (
                RestaurantOrder.objects
                .select_for_update(of=("self",))
                .select_related("branch", "sales_invoice", "till_session")
                .get(pk=order_id)
            )
        except RestaurantOrder.DoesNotExist as error:
            raise RestaurantServiceError("Order not found.") from error

        if (
            order.financial_status != RestaurantOrder.FinancialStatus.PAID
            or not order.sales_invoice_id
            or not order.sales_invoice.is_posted
            or order.lifecycle_status not in (
                RestaurantOrder.LifecycleStatus.PAID,
                RestaurantOrder.LifecycleStatus.PARTIALLY_RETURNED,
            )
        ):
            raise RestaurantServiceError(
                "Returns are available only for paid orders with items remaining."
            )

        if order.till_session_id is None:
            raise RestaurantServiceError(
                "This order has no till session, so its business date cannot be verified."
            )
        order_business_date = order.till_session.business_date
        if business_day_is_closed(
            order_business_date,
            order.branch.code,
        ):
            raise RestaurantServiceError(
                "The order's business day is closed; returns are not allowed."
            )
        open_day = current_business_day(order.branch.code, for_update=True)
        if (
            open_day is None
            or open_day.business_date != order_business_date
        ):
            raise RestaurantServiceError(
                "Returns are accepted only while the order's business day is open."
            )

        till_session = None
        if user is not None and getattr(user, "is_authenticated", False):
            till_session = (
                TillSession.objects.select_for_update()
                .filter(
                    branch=order.branch,
                    opened_by=user,
                    status="OPEN",
                    business_date=order_business_date,
                )
                .select_related("cashbox")
                .first()
            )
        if till_session is None:
            raise RestaurantServiceError(
                "An open till for the current business day is required to process a return."
            )

        reason = reason.strip() if isinstance(reason, str) else ""
        if not reason or len(reason) > 500:
            raise RestaurantServiceError(
                "A return reason of 500 characters or fewer is required."
            )
        _validate_text(reason, "return reason")
        note = note.strip() if isinstance(note, str) else ""
        if len(note) > 500:
            raise RestaurantServiceError(
                "A return note must be 500 characters or fewer."
            )
        if note:
            _validate_text(note, "return note")
        if not isinstance(refund_method, str):
            raise RestaurantServiceError("Choose a valid refund method.")
        method_values = {choice for choice, _ in OrderReturn.RefundMethod.choices}
        if refund_method not in method_values:
            raise RestaurantServiceError("Choose a valid refund method.")
        if not isinstance(lines, dict):
            raise RestaurantServiceError("The selected return lines are invalid.")

        # invoice_date is a DateTimeField created when the final payment settles;
        # use it so split-payment orders get one stable settlement timestamp.
        settlement_time = order.sales_invoice.invoice_date
        elapsed = timezone.now() - settlement_time
        if elapsed < timedelta(0):
            raise RestaurantServiceError(
                "The order settlement time is invalid; a return cannot be processed."
            )
        setting = SystemSetting.objects.filter(
            company=order.branch.company,
        ).first()
        return_window_minutes = (
            setting.return_window_minutes if setting else 60
        )
        return_window = timedelta(minutes=return_window_minutes)
        late_return = elapsed > return_window
        if late_return:
            if has_authority(user, "pos.approve_late_return"):
                approved_by = user
            else:
                approved_by = cls._manager_return_approval(
                    user=user,
                    branch=order.branch,
                    manager_username=manager_username,
                    manager_pin=manager_pin,
                    approved_by=approved_by,
                    message=(
                        f"This return is outside the {return_window_minutes}-minute "
                        "return window. Manager approval is required."
                    ),
                )
        else:
            approved_by = None
        items = list(
            order.items
            .select_for_update()
            .select_related("menu_item__product")
            .filter(is_voided=False)
            .order_by("pk")
        )
        available = cls.returnable_quantities(order, items)
        normalized_lines = []
        try:
            for raw_item_id, values in lines.items():
                item_id = int(raw_item_id)
                item = next(
                    (entry for entry in items if entry.pk == item_id),
                    None,
                )
                if item is None or not isinstance(values, dict):
                    raise RestaurantServiceError(
                        "A selected return item does not belong to this order."
                    )
                quantity = Decimal(str(values.get("quantity", "0")))
                disposition = str(values.get("disposition", ""))
                if not quantity.is_finite() or quantity < 0:
                    raise RestaurantServiceError(
                        "Return quantities must be zero or greater."
                    )
                if quantity != quantity.to_integral_value():
                    raise RestaurantServiceError(
                        "Return quantities must be whole numbers."
                    )
                if quantity == 0:
                    continue
                if quantity > available.get(item.pk, Decimal("0")):
                    raise RestaurantServiceError(
                        f"The return quantity for {item.item_name} exceeds the remaining quantity."
                    )
                if disposition not in {
                    choice for choice, _ in OrderReturnItem.Disposition.choices
                }:
                    raise RestaurantServiceError(
                        f"Choose a valid disposition for {item.item_name}."
                    )
                normalized_lines.append((item, quantity, disposition))
        except (InvalidOperation, ValueError, TypeError) as error:
            raise RestaurantServiceError(
                "The return quantities are invalid."
            ) from error
        if not normalized_lines:
            raise RestaurantServiceError(
                "Select a quantity for at least one item."
            )

        payments_total = order.payments.aggregate(
            total=Sum("amount"),
        )["total"] or Decimal("0")
        previous_return_total = OrderReturn.objects.filter(
            order=order,
        ).aggregate(total=Sum("total_amount"))["total"] or Decimal("0")
        legacy_return_total = order.sales_invoice.returns.aggregate(
            total=Sum("total_amount"),
        )["total"] or Decimal("0")

        components = cls._allocate_order_components(order, items)
        previous_lines = {
            row["order_item_id"]: row
            for row in OrderReturnItem.objects
            .filter(order_item__in=items)
            .values("order_item_id")
            .annotate(
                quantity=Sum("quantity"),
                subtotal_amount=Sum("subtotal_amount"),
                discount_amount=Sum("discount_amount"),
                service_charge_amount=Sum("service_charge_amount"),
                tax_amount=Sum("tax_amount"),
            )
        }
        legacy_quantities = cls._legacy_return_quantities(order, items)
        return_lines = []
        for item, quantity, disposition in normalized_lines:
            previous = previous_lines.get(item.pk, {})
            legacy_quantity = legacy_quantities.get(
                item.pk,
                Decimal("0"),
            )
            previous_quantity = (
                previous.get("quantity") or Decimal("0")
            ) + legacy_quantity
            cumulative_quantity = previous_quantity + quantity
            amounts = {}
            for component_name, component_amount in components[item.pk].items():
                previously_returned_component = (
                    previous.get(component_name) or Decimal("0.00")
                )
                legacy_component = cls._component_at_quantity(
                    component_amount,
                    legacy_quantity,
                    item.quantity,
                )
                cumulative_component = cls._component_at_quantity(
                    component_amount,
                    cumulative_quantity,
                    item.quantity,
                )
                amounts[component_name] = (
                    cumulative_component
                    - previously_returned_component
                    - legacy_component
                )
            refund_amount = money(
                amounts["subtotal_amount"]
                - amounts["discount_amount"]
                + amounts["service_charge_amount"]
                + amounts["tax_amount"]
            )
            if refund_amount < 0:
                raise RestaurantServiceError(
                    "The calculated refund amount is invalid."
                )
            return_lines.append({
                "item": item,
                "quantity": quantity,
                "disposition": disposition,
                "refund_amount": refund_amount,
                **amounts,
            })

        total_amount = money(sum(
            (line["refund_amount"] for line in return_lines),
            Decimal("0.00"),
        ))
        if money(previous_return_total + legacy_return_total + total_amount) > money(
            payments_total
        ):
            raise RestaurantServiceError(
                "The total of all returns cannot exceed the amount paid."
            )

        cash_refund_amount = Decimal("0.00")
        if refund_method == OrderReturn.RefundMethod.CASH:
            cash_refund_amount = total_amount
        elif refund_method == OrderReturn.RefundMethod.ORIGINAL and payments_total:
            cash_paid = order.payments.filter(
                tenders__payment_type="cash",
            ).aggregate(total=Sum("tenders__amount"))["total"] or Decimal("0")
            previous_original_total = OrderReturn.objects.filter(
                order=order,
                refund_method=OrderReturn.RefundMethod.ORIGINAL,
            ).aggregate(total=Sum("total_amount"))["total"] or Decimal("0")
            previous_original_cash = OrderReturn.objects.filter(
                order=order,
                refund_method=OrderReturn.RefundMethod.ORIGINAL,
            ).aggregate(total=Sum("cash_refund_amount"))["total"] or Decimal("0")
            proportional_cash_amount = max(
                Decimal("0.00"),
                money(
                    (previous_original_total + total_amount)
                    * cash_paid
                    / payments_total
                )
                - previous_original_cash,
            )
            previous_cash_paid_out = OrderReturn.objects.filter(
                order=order,
            ).aggregate(total=Sum("cash_refund_amount"))["total"] or Decimal("0")
            cash_refund_amount = min(
                proportional_cash_amount,
                max(Decimal("0.00"), cash_paid - previous_cash_paid_out),
            )

        cashbox = till_session.cashbox if cash_refund_amount > 0 else None

        return_document = OrderReturn.objects.create(
            branch=order.branch,
            order=order,
            till_session=till_session,
            refund_method=refund_method,
            reason=reason,
            note=note,
            subtotal=money(sum(
                (line["subtotal_amount"] for line in return_lines),
                Decimal("0.00"),
            )),
            service_charge=money(sum(
                (line["service_charge_amount"] for line in return_lines),
                Decimal("0.00"),
            )),
            tax=money(sum(
                (line["tax_amount"] for line in return_lines),
                Decimal("0.00"),
            )),
            total_amount=total_amount,
            cash_refund_amount=cash_refund_amount,
            created_by=user,
            approved_by=approved_by,
            approved_at=timezone.now() if approved_by else None,
        )
        return_document.return_number = (
            f"RET-{timezone.localdate():%y%m%d}-{return_document.pk:04d}"
        )
        return_document.save(update_fields=("return_number",))

        created_return_lines = {}
        for line in return_lines:
            item = line["item"]
            created_line = OrderReturnItem.objects.create(
                branch=order.branch,
                return_document=return_document,
                order_item=item,
                item_name=item.item_name,
                quantity=line["quantity"],
                unit_price=item.unit_price,
                disposition=line["disposition"],
                restock=(
                    line["disposition"]
                    == OrderReturnItem.Disposition.STOCK
                ),
                waste=(
                    line["disposition"]
                    == OrderReturnItem.Disposition.WASTE
                ),
                subtotal_amount=line["subtotal_amount"],
                discount_amount=line["discount_amount"],
                service_charge_amount=line["service_charge_amount"],
                tax_amount=line["tax_amount"],
                refund_amount=line["refund_amount"],
            )
            created_return_lines[item.pk] = created_line

        if cash_refund_amount > 0:
            CashService.payment(
                cashbox=cashbox,
                amount=cash_refund_amount,
                reference_no=return_document.return_number,
                notes=f"Restaurant return for {order.order_number}",
                till_session=till_session,
            )

        if late_return:
            elapsed_minutes = (
                Decimal(str(elapsed.total_seconds()))
                / Decimal("60")
            ).quantize(Decimal("0.01"))
            RestaurantAuditService.record(
                action="RETURN_LATE_APPROVED",
                entity_type="restaurant_order_return",
                entity_id=return_document.pk,
                branch=order.branch,
                actor=user,
                approved_by=approved_by,
                reason=reason,
                ip_address=ip_address,
                after={
                    "order_id": order.pk,
                    "return_id": return_document.pk,
                    "amount": str(total_amount),
                },
                details={
                    "order_id": order.pk,
                    "return_id": return_document.pk,
                    "cashier_id": getattr(user, "pk", None),
                    "minutes_elapsed": str(elapsed_minutes),
                    "amount": str(total_amount),
                },
            )

        stock_return_lines = [
            line
            for line in return_lines
            if line["disposition"] == OrderReturnItem.Disposition.STOCK
            and line["item"].menu_item.tracks_inventory
        ]
        if inventory_enabled(order.branch) and stock_return_lines:
            recipe_lines = list(
                RecipeIngredient.objects
                .filter(
                    menu_item_id__in=[
                        line["item"].menu_item_id
                        for line in stock_return_lines
                    ],
                )
                .select_related("ingredient")
                .order_by("ingredient_id", "pk")
            )
            for line in stock_return_lines:
                created_line = created_return_lines[line["item"].pk]
                line_cost_total = Decimal("0")
                line_cost_complete = True
                for recipe_line in recipe_lines:
                    if recipe_line.menu_item_id != line["item"].menu_item_id:
                        continue
                    ingredient = recipe_line.ingredient
                    quantity = recipe_line.quantity * line["quantity"]
                    sale_movement = (
                        InventoryMovement.objects
                        .filter(
                            branch=order.branch,
                            product=ingredient,
                            movement_type="SALE",
                            reference_no=order.sales_invoice.invoice_no,
                            unit_cost__isnull=False,
                        )
                        .order_by("-pk")
                        .first()
                    )
                    unit_cost = (
                        sale_movement.unit_cost
                        if sale_movement is not None
                        else None
                    )
                    total_cost = (
                        (quantity * unit_cost).quantize(
                            Decimal("0.000001"),
                            rounding=ROUND_HALF_UP,
                        )
                        if unit_cost is not None
                        else None
                    )
                    if unit_cost is None:
                        line_cost_complete = False
                    else:
                        line_cost_total += total_cost
                    InventoryService.add_stock(
                        product=ingredient,
                        branch=order.branch,
                        qty=quantity,
                        movement_type="RETURN",
                        reference_no=return_document.return_number,
                        notes=f"Restaurant return for {order.order_number}",
                        created_by=user,
                        unit_cost=unit_cost,
                    )
                created_line.cost_source_incomplete = not line_cost_complete
                created_line.total_cost_snapshot = (
                    line_cost_total if line_cost_complete else None
                )
                created_line.save(
                    update_fields=("cost_source_incomplete", "total_cost_snapshot")
                )

        RestaurantAuditService.record(
            action="return",
            entity_type="restaurant_order",
            entity_id=order.pk,
            branch=order.branch,
            actor=user,
            approved_by=approved_by,
            reason=reason,
            ip_address=ip_address,
            after={
                "return_id": return_document.pk,
                "return_number": return_document.return_number,
                "total_amount": str(total_amount),
                "refund_method": refund_method,
                "lines": [
                    {
                        "order_item_id": line["item"].pk,
                        "quantity": str(line["quantity"]),
                        "refund_amount": str(line["refund_amount"]),
                    }
                    for line in return_lines
                ],
            },
            details={
                "return_id": return_document.pk,
                "return_number": return_document.return_number,
                "total_amount": str(total_amount),
                "cash_refund_amount": str(cash_refund_amount),
                "refund_method": refund_method,
                "reason": reason,
                "approved_by_id": getattr(approved_by, "pk", None),
                "lines": [
                    {
                        "order_item_id": line["item"].pk,
                        "item_name": line["item"].item_name,
                        "quantity": str(line["quantity"]),
                        "disposition": line["disposition"],
                        "refund_amount": str(line["refund_amount"]),
                    }
                    for line in return_lines
                ],
            },
        )
        return return_document


class RestaurantOrderService:
    @staticmethod
    def item_discount_amount(item):
        if item.is_comped or item.is_voided or not item.discount_percent:
            return Decimal("0.00")
        gross = money(item.quantity * item.unit_price)
        return money(
            gross * item.discount_percent / Decimal("100")
        )

    @staticmethod
    def _authorized_modified_discount(
        user,
        branch,
        discount,
        *,
        manager_username="",
        manager_pin="",
    ):
        if discount is None:
            return None, None
        if not user or not user.is_authenticated:
            raise RestaurantServiceError(
                "An authenticated cashier is required to apply a discount."
            )
        try:
            selected_discount = active_modified_discounts(branch).get(
                pk=discount.pk,
            )
        except (ModifiedDiscount.DoesNotExist, AttributeError) as error:
            raise RestaurantServiceError(
                "Choose an active discount for this company."
            ) from error

        requires_manager = modified_discount_requires_manager_approval(
            user,
            branch,
            selected_discount,
        )
        approver = None
        if requires_manager:
            try:
                approver = RestaurantManagerApprovalService.authorize(
                    user=user,
                    branch=branch,
                    manager_username=manager_username,
                    manager_pin=manager_pin,
                    permission_code="pos.approve_discount",
                    manager_permission_code="pos.approve_discount",
                    message=(
                        "Manager approval is required for this discount."
                    ),
                    force_manager=True,
                )
            except RestaurantServiceError as error:
                raise RestaurantServiceError(str(error)) from error
        return selected_discount, approver

    @staticmethod
    def _validate_discount_margin(order, discount_percent, setting):
        minimum_margin = (
            setting.minimum_profit_margin if setting else Decimal("10")
        )
        items = order.items.filter(
            is_voided=False,
            is_comped=False,
        ).select_related("menu_item__product")
        try:
            validate_discount_margin(
                (
                    (
                        item.item_name,
                        item.unit_price,
                        item.menu_item.product.purchase_price or Decimal("0"),
                    )
                    for item in items
                ),
                discount_percent,
                minimum_margin,
            )
        except ModifiedDiscountError as error:
            raise RestaurantServiceError(str(error)) from error

    @staticmethod
    def _user_has_branch_authority(user, branch, code):
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        return user.role_assignments.filter(
            branch=branch,
            role__is_active=True,
            role__rolepermission__permission__code=code,
            role__rolepermission__permission__is_active=True,
        ).exists()

    @classmethod
    @transaction.atomic
    def void_line(
        cls,
        order_item,
        user,
        reason,
        note=None,
        approved_by=None,
        *,
        quantity=None,
        ip_address=None,
    ):
        if not isinstance(order_item, RestaurantOrderItem):
            raise RestaurantServiceError("A valid order item is required.")
        _require_restaurant_service_actor(
            user,
            order_item.branch,
            (
                "restaurant.access",
                "restaurant.manage_orders",
                "restaurant.can_void_sent_items",
            ),
            action="void an order item",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            ip_address=ip_address,
        )
        cls.void_order_item(
            order_item.pk,
            quantity=quantity,
            reason=reason or "",
            reason_details=note or "",
            approved_by=approved_by,
            user=user,
            ip_address=ip_address,
        )
        order_item.refresh_from_db()
        return order_item

    @classmethod
    @transaction.atomic
    def void_order(
        cls,
        order,
        user,
        reason,
        note=None,
        approved_by=None,
        *,
        ip_address=None,
    ):
        if not isinstance(order, RestaurantOrder):
            raise RestaurantServiceError("A valid restaurant order is required.")
        _require_restaurant_service_actor(
            user,
            order.branch,
            (
                "restaurant.access",
                "restaurant.manage_orders",
                "restaurant.can_void_sent_items",
            ),
            action="void an order",
            entity_type="restaurant_order",
            entity_id=order.pk,
            ip_address=ip_address,
        )
        return cls.cancel_order(
            order.pk,
            reason=reason,
            reason_details=note or "",
            approved_by=approved_by,
            user=user,
            ip_address=ip_address,
        )

    @classmethod
    @transaction.atomic
    def comp_line(
        cls,
        order_item,
        user,
        reason,
        approved_by,
        *,
        ip_address=None,
    ):
        if not isinstance(order_item, RestaurantOrderItem):
            raise RestaurantServiceError("A valid order item is required.")
        _require_restaurant_service_actor(
            user,
            order_item.branch,
            (
                "restaurant.access",
                "restaurant.manage_orders",
                "restaurant.can_comp_items",
            ),
            action="comp an order item",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            ip_address=ip_address,
        )
        cls.comp_order_item(
            order_item.pk,
            reason=reason,
            approved_by=approved_by,
            user=user,
            ip_address=ip_address,
        )
        order_item.refresh_from_db()
        return order_item

    @classmethod
    @transaction.atomic
    def apply_item_discount(
        cls,
        order_item_id,
        *,
        discount,
        user,
        manager_username="",
        manager_pin="",
        ip_address=None,
    ):
        try:
            item = (
                RestaurantOrderItem.objects
                .select_for_update()
                .select_related(
                    "order",
                    "order__branch",
                    "order__branch__company",
                    "menu_item__product",
                )
                .get(pk=order_item_id)
            )
        except RestaurantOrderItem.DoesNotExist as error:
            raise RestaurantServiceError("Order item not found.") from error
        order = item.order
        _require_restaurant_service_actor(
            user,
            item.branch,
            ("restaurant.access", "restaurant.manage_orders"),
            action="apply an item discount",
            entity_type="restaurant_order_item",
            entity_id=item.pk,
            ip_address=ip_address,
        )
        if (
            order.financial_status != RestaurantOrder.FinancialStatus.OPEN
            or order.sales_invoice_id
            or order.status in (
                RestaurantOrder.Status.COMPLETED,
                RestaurantOrder.Status.CANCELLED,
                RestaurantOrder.Status.VOIDED,
            )
            or order.payments.exists()
            or order.checks.exists()
        ):
            raise RestaurantServiceError(
                "Item discounts can only be changed on unpaid, open orders."
            )
        if item.is_voided or item.is_comped:
            raise RestaurantServiceError(
                "A voided or comped item cannot receive a discount."
            )
        setting = SystemSetting.objects.filter(
            company=order.branch.company,
        ).first()
        selected_discount, approved_by = cls._authorized_modified_discount(
            user,
            order.branch,
            discount,
            manager_username=manager_username,
            manager_pin=manager_pin,
        )
        discount_percent = (
            selected_discount.percentage
            if selected_discount
            else Decimal("0")
        )
        if discount_percent == Decimal("100.00") and approved_by is None:
            raise RestaurantServiceError(
                "Manager approval is required for a 100% item discount."
            )
        if discount_percent and not (
            discount_percent == Decimal("100.00")
            and approved_by is not None
        ):
            minimum_margin = (
                setting.minimum_profit_margin
                if setting
                else Decimal("10")
            )
            product_cost = (
                item.menu_item.product.purchase_price or Decimal("0")
            )
            try:
                validate_discount_margin(
                    (
                        (
                            item.item_name,
                            item.unit_price,
                            product_cost,
                        ),
                    ),
                    discount_percent,
                    minimum_margin,
                )
            except ModifiedDiscountError as error:
                raise RestaurantServiceError(str(error)) from error

        before = {
            "discount_percent": str(item.discount_percent),
            "modified_discount_id": item.modified_discount_id,
            "discount_name": item.discount_name_snapshot,
            "discount_approved_by_id": item.discount_approved_by_id,
        }
        item.discount_percent = discount_percent
        item.modified_discount = selected_discount
        item.discount_name_snapshot = (
            selected_discount.name_en if selected_discount else ""
        )
        item.discount_applied_by = user if selected_discount else None
        item.discount_approved_by = approved_by
        item.save(update_fields=(
            "discount_percent",
            "modified_discount",
            "discount_name_snapshot",
            "discount_applied_by",
            "discount_approved_by",
        ))
        RestaurantAuditService.record(
            action="discount",
            entity_type="restaurant_order_item",
            entity_id=item.pk,
            branch=item.branch,
            actor=user,
            approved_by=approved_by,
            reason="Modified item discount changed",
            ip_address=ip_address,
            before=before,
            after={
                "discount_percent": str(discount_percent),
                "modified_discount_id": (
                    selected_discount.pk if selected_discount else None
                ),
                "discount_name": item.discount_name_snapshot,
                "discount_amount": str(cls.item_discount_amount(item)),
            },
            details={
                "order_number": order.order_number,
                "item_name": item.item_name,
                "discount_percent": str(discount_percent),
                "discount_name": item.discount_name_snapshot,
            },
        )
        return item

    @staticmethod
    def recalculate_totals(order):
        if not isinstance(order, RestaurantOrder):
            raise RestaurantServiceError("A valid restaurant order is required.")
        setting = SystemSetting.objects.filter(
            company_id=order.branch.company_id,
        ).first()
        return RestaurantOrderService._calculate_order_totals(order, setting)

    @staticmethod
    def verify_manager_pin(pin, **context):
        return RestaurantManagerApprovalService.verify_manager_pin(
            pin,
            **context,
        )

    @classmethod
    def _manager_void_approval(
        cls,
        *,
        user,
        branch,
        manager_username,
        manager_pin,
        approved_by=None,
    ):
        if approved_by is not None:
            return RestaurantManagerApprovalService.validate_approver(
                approver=approved_by,
                actor=user,
                branch=branch,
                permission_code="restaurant.manage_orders",
            )
        return RestaurantManagerApprovalService.authorize(
            user=user,
            branch=branch,
            manager_username=manager_username,
            manager_pin=manager_pin,
            permission_code="restaurant.can_void_sent_items",
            message=(
                "Manager approval PIN is required to void an item "
                "already sent to the kitchen."
            ),
        )

    @staticmethod
    def _queue_void_ticket(
        order,
        entries,
        *,
        user,
        reason,
        reason_details="",
    ):
        if not entries:
            return None
        reason_name = RestaurantVoidReason.objects.filter(
            code=reason,
        ).values_list("label_en", flat=True).first()
        ticket = KitchenTicket.objects.create(
            branch=order.branch,
            ticket_number=_new_number("KIT"),
            order=order,
            created_by=user,
            is_void_ticket=True,
            void_reason=(
                f"{reason_name or reason}: {reason_details}"
                if reason_details
                else reason_name or reason
            ),
        )
        ticket_items = KitchenTicketItem.objects.bulk_create([
            KitchenTicketItem(
                branch=order.branch,
                ticket=ticket,
                order_item=item,
                quantity=quantity,
            )
            for item, quantity in entries
        ])
        routes = []
        for ticket_item in ticket_items:
            item = ticket_item.order_item
            printer_ids = set(
                item.kitchen_ticket_items.filter(
                    ticket__order=order,
                ).values_list(
                    "printer_routes__printer_id",
                    flat=True,
                ).exclude(printer_routes__printer_id__isnull=True)
            )
            if not printer_ids:
                printer_ids = set(
                    item.menu_item.kitchen_printers.filter(
                        branch=order.branch,
                        device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
                        is_active=True,
                    ).values_list("pk", flat=True)
                )
            if not printer_ids:
                raise RestaurantServiceError(
                    f"No kitchen printer is assigned to {item.item_name}; "
                    "the void was not recorded."
                )
            routes.extend(
                KitchenTicketPrinterRoute(
                    branch=order.branch,
                    ticket_item=ticket_item,
                    printer_id=printer_id,
                )
                for printer_id in printer_ids
            )
        if routes:
            KitchenTicketPrinterRoute.objects.bulk_create(routes)
            printer_ids = set(
                route.printer_id
                for route in routes
            )
            KitchenPrintJob.objects.bulk_create([
                KitchenPrintJob(
                    branch=order.branch,
                    ticket=ticket,
                    printer_id=printer_id,
                    next_attempt_at=timezone.now(),
                )
                for printer_id in printer_ids
            ])
        return ticket

    @staticmethod
    @transaction.atomic
    def update_order_item(order_item_id, *, quantity, notes=""):
        try:
            order_id = RestaurantOrderItem.objects.values_list(
                "order_id",
                flat=True,
            ).get(pk=order_item_id)
            order = RestaurantOrder.objects.select_for_update().get(pk=order_id)
            order_item = RestaurantOrderItem.objects.select_for_update().get(
                pk=order_item_id,
                order=order,
            )
        except (RestaurantOrder.DoesNotExist, RestaurantOrderItem.DoesNotExist) as error:
            raise RestaurantServiceError("Order item not found.") from error

        if (
            order.financial_status != RestaurantOrder.FinancialStatus.OPEN
            or order.sales_invoice_id
            or order.status in (
                RestaurantOrder.Status.COMPLETED,
                RestaurantOrder.Status.CANCELLED,
                RestaurantOrder.Status.VOIDED,
            )
            or order.checks.exists()
            or order.payments.exists()
        ):
            raise RestaurantServiceError("This order item can no longer be changed.")
        if order_item.is_voided:
            raise RestaurantServiceError("A voided item cannot be edited.")
        if order_item.kitchen_status != RestaurantOrderItem.KitchenStatus.NEW:
            raise RestaurantServiceError(
                "Sent items cannot be edited; void the quantity or add a new item."
            )
        if (
            not isinstance(quantity, Decimal)
            or not quantity.is_finite()
            or quantity <= 0
        ):
            raise RestaurantServiceError("Quantity must be greater than zero.")
        if not isinstance(notes, str):
            raise RestaurantServiceError("Invalid item notes.")
        notes = notes.strip()
        _validate_text(notes, "item notes")

        previous_quantity = order_item.quantity
        previous_notes = order_item.notes
        order_item.quantity = quantity
        order_item.notes = notes
        order_item.save(update_fields=("quantity", "notes"))
        RestaurantAuditService.record(
            action="order_item_updated",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            branch=order.branch,
            details={
                "order_id": order.pk,
                "quantity": str(quantity),
                "notes": notes,
                "previous_quantity": str(previous_quantity),
                "previous_notes": previous_notes,
            },
        )
        return order_item

    @staticmethod
    @transaction.atomic
    def comp_order_item(
        order_item_id,
        *,
        reason,
        approved_by=None,
        manager_username="",
        manager_pin="",
        user=None,
        ip_address=None,
    ):
        try:
            order_id = RestaurantOrderItem.objects.values_list(
                "order_id",
                flat=True,
            ).get(pk=order_item_id)
            order = RestaurantOrder.objects.select_for_update().get(pk=order_id)
            order_item = RestaurantOrderItem.objects.select_for_update().get(
                pk=order_item_id,
                order=order,
            )
        except (RestaurantOrder.DoesNotExist, RestaurantOrderItem.DoesNotExist) as error:
            raise RestaurantServiceError("Order item not found.") from error

        if (
            order.financial_status != RestaurantOrder.FinancialStatus.OPEN
            or order.sales_invoice_id
            or order.status in (
                RestaurantOrder.Status.COMPLETED,
                RestaurantOrder.Status.CANCELLED,
                RestaurantOrder.Status.VOIDED,
            )
            or order.checks.exists()
            or order.payments.exists()
        ):
            raise RestaurantServiceError("This order item can no longer be comped.")
        if order_item.is_voided:
            raise RestaurantServiceError("A voided item cannot be comped.")
        if order_item.is_comped:
            raise RestaurantServiceError("This item has already been comped.")
        if order_item.unit_price <= 0:
            raise RestaurantServiceError("This item has no amount to comp.")
        if not order.items.filter(
            is_voided=False,
            is_comped=False,
            unit_price__gt=0,
        ).exclude(pk=order_item.pk).exists():
            raise RestaurantServiceError(
                "At least one chargeable item must remain on the order."
            )

        reason = reason.strip()
        _validate_text(reason, "comp reason")
        if not reason:
            raise RestaurantServiceError("Enter a reason for the comp.")
        if user is None:
            raise RestaurantServiceError(
                "An approving user is required for a comp."
            )

        if approved_by is None:
            approved_by = RestaurantManagerApprovalService.authorize(
                user=user,
                branch=order.branch,
                manager_username=manager_username,
                manager_pin=manager_pin,
                permission_code="restaurant.can_comp_items",
                manager_permission_code="restaurant.can_comp_items",
                message="Manager approval PIN is required to comp an item.",
            ) or user
        else:
            approved_by = RestaurantManagerApprovalService.validate_approver(
                approver=approved_by,
                actor=user,
                branch=order.branch,
                permission_code="restaurant.can_comp_items",
                message="The approving manager cannot comp items in this branch.",
            )
        order_item.is_comped = True
        order_item.comp_original_unit_price = order_item.unit_price
        order_item.unit_price = Decimal("0.00")
        order_item.comp_reason = reason
        order_item.comped_by = user
        order_item.comp_approved_by = approved_by
        order_item.comped_at = timezone.now()
        order_item.save(update_fields=(
            "is_comped",
            "comp_original_unit_price",
            "unit_price",
            "comp_reason",
            "comped_by",
            "comp_approved_by",
            "comped_at",
        ))
        RestaurantAuditService.record(
            action="comp",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            branch=order.branch,
            actor=user,
            approved_by=approved_by,
            reason=reason,
            ip_address=ip_address,
            before={
                "is_comped": False,
                "unit_price": str(order_item.comp_original_unit_price),
            },
            after={
                "is_comped": True,
                "unit_price": str(order_item.unit_price),
                "comp_reason": reason,
            },
            details={
                "order_id": order.pk,
                "item_name": order_item.item_name,
                "quantity": str(order_item.quantity),
                "original_unit_price": str(order_item.comp_original_unit_price),
                "comp_reason": reason,
                "approved_by": (
                    approved_by.get_username()
                    if approved_by is not None
                    else None
                ),
            },
        )
        return order_item

    @staticmethod
    def _save_menu_item_printers(menu_item, company, printers):
        branch = get_active_branch()
        existing_printer_ids = set()
        if branch is not None and menu_item.pk:
            existing_printer_ids = set(
                menu_item.printer_assignments.filter(
                    branch=branch,
                ).values_list("printer_id", flat=True)
            )
        if printers and branch is None:
            raise RestaurantServiceError(
                "An active branch is required to assign kitchen printers."
            )
        if branch is not None and branch.company_id != company.pk:
            raise RestaurantServiceError(
                "The active branch does not belong to this company."
            )
        if any(
            not isinstance(printer, RestaurantDevice)
            or printer.branch_id != (branch.pk if branch else None)
            or printer.device_type != RestaurantDevice.DeviceType.KITCHEN_PRINTER
            or (
                not printer.is_active
                and printer.pk not in existing_printer_ids
            )
            for printer in printers
        ):
            raise RestaurantServiceError(
                "Choose active kitchen printers from the active branch."
            )
        if branch is None:
            return
        RestaurantMenuItemPrinter.objects.filter(
            branch=branch,
            menu_item=menu_item,
        ).delete()
        RestaurantMenuItemPrinter.objects.bulk_create([
            RestaurantMenuItemPrinter(
                branch=branch,
                menu_item=menu_item,
                printer=printer,
            )
            for printer in printers
        ])

    @staticmethod
    def _calculate_order_totals(order, setting):
        items = list(order.items.filter(is_voided=False))
        subtotal = sum(
            (money(item.quantity * item.unit_price) for item in items),
            Decimal("0.00"),
        )
        item_discount_amount = sum(
            (
                RestaurantOrderService.item_discount_amount(item)
                for item in items
            ),
            Decimal("0.00"),
        )
        is_vat_enabled = (
            order.is_vat_enabled
            if order.is_vat_enabled is not None
            else setting.default_vat_enabled if setting else True
        )
        vat_rate = (
            order.vat_rate
            if order.vat_rate is not None
            else setting.vat_rate if setting else Decimal("14")
        )
        is_charge_enabled = (
            order.order_type == RestaurantOrder.OrderType.DINE_IN
            and (
                order.is_charge_enabled
                if order.is_charge_enabled is not None
                else setting.default_charge_enabled if setting else False
            )
        )
        if order.order_type != RestaurantOrder.OrderType.DINE_IN:
            charge_rate = Decimal("0")
        else:
            charge_rate = (
                order.charge_rate
                if order.charge_rate is not None
                else setting.charge_rate if setting else Decimal("0")
            )
        result = calculate_invoice_totals(
            subtotal - item_discount_amount,
            order.discount_percent or Decimal("0"),
            charge_rate,
            is_charge_enabled,
            vat_rate,
            is_vat_enabled,
        )
        return {
            **result,
            "subtotal": subtotal,
            "item_discount_amount": item_discount_amount,
            "discount_amount": (
                item_discount_amount + result["discount_amount"]
            ),
            "is_vat_enabled": is_vat_enabled,
            "vat_rate": vat_rate,
            "is_charge_enabled": is_charge_enabled,
            "charge_rate": charge_rate,
        }

    @classmethod
    @transaction.atomic
    def apply_discount(
        cls,
        order_id,
        *,
        discount,
        user,
        manager_username="",
        manager_pin="",
        ip_address=None,
    ):
        try:
            order = (
                RestaurantOrder.objects
                .select_for_update()
                .select_related("branch", "branch__company")
                .get(pk=order_id)
            )
        except RestaurantOrder.DoesNotExist as error:
            raise RestaurantServiceError("Order not found.") from error
        _require_restaurant_service_actor(
            user,
            order.branch,
            (
                "restaurant.access",
                "restaurant.manage_orders",
            ),
            action="apply a discount",
            entity_type="restaurant_order",
            entity_id=order.pk,
            ip_address=ip_address,
        )
        if (
            order.financial_status != RestaurantOrder.FinancialStatus.OPEN
            or order.sales_invoice_id
            or order.status in (
                RestaurantOrder.Status.COMPLETED,
                RestaurantOrder.Status.CANCELLED,
                RestaurantOrder.Status.VOIDED,
            )
            or order.payments.exists()
            or order.checks.exists()
        ):
            raise RestaurantServiceError(
                "Discounts can only be changed on unpaid, open orders."
            )
        setting = SystemSetting.objects.filter(
            company=order.branch.company,
        ).first()
        selected_discount, approved_by = cls._authorized_modified_discount(
            user,
            order.branch,
            discount,
            manager_username=manager_username,
            manager_pin=manager_pin,
        )
        discount_percent = (
            selected_discount.percentage if selected_discount else Decimal("0")
        )
        if not (
            discount_percent == Decimal("100.00")
            and approved_by is not None
        ):
            cls._validate_discount_margin(order, discount_percent, setting)

        before = {
            "discount_percent": str(order.discount_percent),
            "discount_approved_by_id": order.discount_approved_by_id,
            "modified_discount_id": order.modified_discount_id,
            "discount_name": order.discount_name_snapshot,
        }
        order.discount_percent = discount_percent
        order.modified_discount = selected_discount
        order.discount_name_snapshot = (
            selected_discount.name_en if selected_discount else ""
        )
        order.discount_applied_by = user if selected_discount else None
        order.discount_approved_by = approved_by
        order.save(update_fields=(
            "discount_percent",
            "modified_discount",
            "discount_name_snapshot",
            "discount_applied_by",
            "discount_approved_by",
            "updated_at",
        ))
        order_totals = cls._calculate_order_totals(order, setting)
        order_discount_amount = money(
            order_totals["discount_amount"]
            - order_totals["item_discount_amount"]
        )
        audit_reason = "Modified discount changed"
        RestaurantAuditService.record(
            action="discount",
            entity_type="restaurant_order",
            entity_id=order.pk,
            branch=order.branch,
            actor=user,
            approved_by=approved_by,
            reason=audit_reason,
            ip_address=ip_address,
            before=before,
            after={
                "discount_percent": str(discount_percent),
                "discount_amount": str(order_discount_amount),
                "modified_discount_id": (
                    selected_discount.pk if selected_discount else None
                ),
                "discount_name": order.discount_name_snapshot,
            },
            details={
                "order_number": order.order_number,
                "order_id": order.pk,
                "cashier": user.get_username(),
                "approver": (
                    approved_by.get_username() if approved_by else ""
                ),
                "reason": audit_reason,
                "discount_percent": str(discount_percent),
                "discount_amount": str(order_discount_amount),
                "discount_name": order.discount_name_snapshot,
            },
        )
        return order

    @staticmethod
    @_audit_no_open_till_rejection
    @transaction.atomic
    def create_order(
        order_type,
        lines,
        created_by=None,
        table_id=None,
        guest_count=None,
        customer=None,
        customer_name="",
        customer_phone="",
        discount=None,
        manager_username="",
        manager_pin="",
        is_vat_enabled=None,
        delivery_address="",
        notes="",
        ip_address=None,
        source=RestaurantOrder.Source.POS,
        business_date=None,
    ):
        if not lines:
            raise RestaurantServiceError("An order must contain at least one item.")

        for value, field_name in (
            (customer_name, "customer name"),
            (delivery_address, "delivery address"),
            (notes, "order notes"),
        ):
            _validate_text(value, field_name)

        branch = get_active_branch()
        if branch is None or not branch.is_active or not branch.company.is_active:
            raise RestaurantServiceError("Select an active branch before creating an order.")
        till_session = _require_open_till(
            created_by,
            branch,
            action="sale",
        )

        setting = SystemSetting.objects.filter(company=branch.company).first()
        selected_discount, approved_by = (
            RestaurantOrderService._authorized_modified_discount(
                created_by,
                branch,
                discount,
                manager_username=manager_username,
                manager_pin=manager_pin,
            )
        )
        discount_percent = (
            selected_discount.percentage if selected_discount else Decimal("0")
        )

        if customer is not None and (
            customer.company_id != branch.company_id
            or not customer.is_active
            or customer.party_type != "CUSTOMER"
        ):
            raise RestaurantServiceError("Choose an active customer for this company.")
        if guest_count is not None:
            try:
                guest_count = int(guest_count)
            except (TypeError, ValueError) as error:
                raise RestaurantServiceError("Enter a valid guest count.") from error
            if (
                order_type != RestaurantOrder.OrderType.DINE_IN
                or guest_count < 1
                or guest_count > 50
            ):
                raise RestaurantServiceError("Enter a valid guest count.")

        if is_vat_enabled is None:
            is_vat_enabled = setting.default_vat_enabled if setting else True
        vat_rate = setting.vat_rate if setting else Decimal("14")

        table = None
        if table_id is not None:
            from .models import RestaurantTable

            try:
                table = RestaurantTable.objects.select_for_update().get(
                    pk=table_id,
                    is_active=True,
                )
            except RestaurantTable.DoesNotExist as error:
                raise RestaurantServiceError(
                    "The selected table is not available."
                ) from error

        order = RestaurantOrder(
            branch=branch,
            till_session=till_session,
            order_number=_new_number("ORD"),
            order_type=order_type,
            source=source,
            status=RestaurantOrder.Status.DRAFT,
            business_date=business_date,
            financial_status=RestaurantOrder.FinancialStatus.OPEN,
            table=table,
            table_name_snapshot=table.name if table else "",
            table_section_name_snapshot=(
                table.section.name if table and table.section_id else ""
            ),
            guest_count=guest_count,
            customer=customer,
            discount_percent=discount_percent,
            modified_discount=selected_discount,
            discount_name_snapshot=(
                selected_discount.name_en if selected_discount else ""
            ),
            discount_applied_by=created_by if selected_discount else None,
            discount_approved_by=approved_by,
            is_vat_enabled=is_vat_enabled,
            vat_rate=vat_rate,
            is_charge_enabled=(
                setting.default_charge_enabled
                if (
                    setting
                    and order_type == RestaurantOrder.OrderType.DINE_IN
                )
                else False
            ),
            charge_rate=(
                setting.charge_rate
                if (
                    setting
                    and order_type == RestaurantOrder.OrderType.DINE_IN
                )
                else Decimal("0")
            ),
            customer_name=customer_name.strip(),
            customer_phone=customer_phone.strip(),
            delivery_address=delivery_address.strip(),
            notes=notes.strip(),
            created_by=created_by,
        )
        try:
            order.full_clean()
            order.save()
        except ValidationError as error:
            raise RestaurantServiceError("; ".join(error.messages)) from error

        for line in lines:
            if "combo_id" in line:
                RestaurantOrderService._create_combo_order_items(order, line)
            else:
                RestaurantOrderService._create_order_item(order, line)

        if not (
            discount_percent == Decimal("100.00")
            and approved_by is not None
        ):
            RestaurantOrderService._validate_discount_margin(
                order,
                discount_percent,
                setting,
            )
        if discount_percent:
            order_totals = RestaurantOrderService._calculate_order_totals(
                order,
                setting,
            )
            RestaurantAuditService.record(
                action="discount",
                entity_type="restaurant_order",
                entity_id=order.pk,
                branch=branch,
                actor=created_by,
                approved_by=approved_by,
                reason="Modified discount applied",
                ip_address=ip_address,
                after={
                    "discount_percent": str(discount_percent),
                    "discount_amount": str(order_totals["discount_amount"]),
                },
                details={
                    "discount_percent": str(discount_percent),
                    "discount_amount": str(order_totals["discount_amount"]),
                    "subtotal": str(order_totals["subtotal"]),
                    "modified_discount_id": selected_discount.pk,
                    "discount_name": selected_discount.name_en,
                    "approved_by": (
                        approved_by.get_username() if approved_by else ""
                    ),
                },
            )

        return order

    @staticmethod
    @transaction.atomic
    def create_major_category(company, **values):
        from products.models import MajorCategory

        category = MajorCategory(company=company, **values)
        return RestaurantOrderService._save_validated(category)

    @staticmethod
    @transaction.atomic
    def create_family_category(company, **values):
        from products.models import Category

        category = Category(company=company, **values)
        return RestaurantOrderService._save_validated(category)

    @staticmethod
    @transaction.atomic
    def update_family_category(company, category, **values):
        if category.company_id != company.pk:
            raise RestaurantServiceError(
                "Family categories must belong to the active company."
            )
        for field, value in values.items():
            setattr(category, field, value)
        return RestaurantOrderService._save_validated(category)

    @staticmethod
    @transaction.atomic
    def create_menu_item(company, **values):
        modifier_groups = list(values.pop("modifier_groups", ()))
        kitchen_printers = values.pop("kitchen_printers", None)
        if any(
            not isinstance(group, MenuModifierGroup)
            or group.company_id != company.pk
            for group in modifier_groups
        ):
            raise RestaurantServiceError(
                "Modifier groups must belong to the active company."
            )
        menu_item = RestaurantMenuItem(company=company, **values)
        menu_item.product.category = menu_item.category
        RestaurantOrderService._save_validated(menu_item.product)
        RestaurantOrderService._save_validated(menu_item)
        menu_item.modifier_groups.set(modifier_groups)
        if kitchen_printers is not None:
            RestaurantOrderService._save_menu_item_printers(
                menu_item,
                company,
                list(kitchen_printers),
            )
        return menu_item

    @staticmethod
    @transaction.atomic
    def update_menu_item(company, menu_item, **values):
        if menu_item.company_id != company.pk:
            raise RestaurantServiceError(
                "Menu items must belong to the active company."
            )
        menu_item = (
            RestaurantMenuItem.objects
            .select_for_update()
            .select_related("product")
            .get(pk=menu_item.pk, company=company)
        )
        modifier_groups = list(values.pop("modifier_groups", ()))
        kitchen_printers = values.pop("kitchen_printers", None)
        if any(
            not isinstance(group, MenuModifierGroup)
            or group.company_id != company.pk
            for group in modifier_groups
        ):
            raise RestaurantServiceError(
                "Modifier groups must belong to the active company."
            )
        selling_price = values.pop("selling_price", menu_item.product.selling_price)
        for field, value in values.items():
            setattr(menu_item, field, value)
        menu_item.product.selling_price = selling_price
        menu_item.product.category = menu_item.category
        RestaurantOrderService._save_validated(menu_item.product)
        RestaurantOrderService._save_validated(menu_item)
        menu_item.modifier_groups.set(modifier_groups)
        if kitchen_printers is not None:
            RestaurantOrderService._save_menu_item_printers(
                menu_item,
                company,
                list(kitchen_printers),
            )
        return menu_item

    @staticmethod
    @transaction.atomic
    def create_menu_product(company, **values):
        product_code = values.pop("product_code", "").strip()
        if not product_code:
            product_code = f"MENU-{uuid4().hex[:12].upper()}"
        product = Product(
            company=company,
            product_code=product_code,
            name=values.pop("name"),
            category=values["category"],
            selling_price=values.pop("selling_price"),
            is_stock_item=False,
        )
        RestaurantOrderService._save_validated(product)
        return RestaurantOrderService.create_menu_item(
            company,
            product=product,
            **values,
        )

    @staticmethod
    @transaction.atomic
    def create_modifier_group(company, **values):
        from .models import MenuModifierGroup

        return RestaurantOrderService._save_validated(
            MenuModifierGroup(company=company, **values)
        )

    @staticmethod
    @transaction.atomic
    def update_modifier_group(company, group, **values):
        if group.company_id != company.pk:
            raise RestaurantServiceError(
                "Modifier groups must belong to the active company."
            )
        for field, value in values.items():
            setattr(group, field, value)
        return RestaurantOrderService._save_validated(group)

    @staticmethod
    @transaction.atomic
    def create_modifier_option(company, **values):
        group = values.get("group")
        if (
            not isinstance(group, MenuModifierGroup)
            or group.company_id != company.pk
        ):
            raise RestaurantServiceError(
                "Modifier groups must belong to the active company."
            )
        return RestaurantOrderService._save_validated(
            MenuModifierOption(company=company, **values)
        )

    @staticmethod
    @transaction.atomic
    def update_modifier_option(company, option, **values):
        if option.company_id != company.pk:
            raise RestaurantServiceError(
                "Modifier options must belong to the active company."
            )
        group = values.get("group", option.group)
        if (
            not isinstance(group, MenuModifierGroup)
            or group.company_id != company.pk
        ):
            raise RestaurantServiceError(
                "Modifier groups must belong to the active company."
            )
        for field, value in values.items():
            setattr(option, field, value)
        return RestaurantOrderService._save_validated(option)

    @staticmethod
    @transaction.atomic
    def create_combo(company, **values):
        items = list(values.pop("items", ()))
        if len(items) < 2 or any(
            not isinstance(item, RestaurantMenuItem)
            or item.company_id != company.pk
            or not item.is_available
            or not item.product.is_active
            or not item.category.is_active
            or item.modifier_groups.filter(
                is_active=True,
                minimum_selections__gt=0,
            ).exists()
            for item in items
        ):
            raise RestaurantServiceError(
                "A combo must contain at least two available menu items "
                "from the active company."
            )
        if len({item.pk for item in items}) != len(items):
            raise RestaurantServiceError("A combo cannot contain duplicate menu items.")
        combo = RestaurantCombo(company=company, **values)
        RestaurantOrderService._save_validated(combo)
        combo.items.set(items)
        return combo

    @staticmethod
    @transaction.atomic
    def add_recipe_ingredient(company, menu_item, **values):
        menu_item = (
            RestaurantMenuItem.objects
            .select_for_update()
            .get(pk=menu_item.pk, company=company)
        )
        recipe = RecipeIngredient(
            company=company,
            menu_item=menu_item,
            **values,
        )
        return RestaurantOrderService._save_validated(recipe)

    @staticmethod
    @transaction.atomic
    def remove_recipe_ingredient(company, recipe):
        if recipe.company_id != company.pk:
            raise RestaurantServiceError(
                "Recipe ingredients must belong to the active company."
            )
        menu_item = (
            RestaurantMenuItem.objects
            .select_for_update()
            .get(pk=recipe.menu_item_id, company=company)
        )
        recipe = (
            RecipeIngredient.objects
            .select_for_update()
            .get(pk=recipe.pk, menu_item=menu_item)
        )
        if (
            menu_item.tracks_inventory
            and menu_item.recipe_ingredients.count() <= 1
        ):
            raise RestaurantServiceError(
                "Untrack inventory before removing the last recipe ingredient."
            )
        recipe.delete()

    @staticmethod
    @transaction.atomic
    def create_table(branch, **values):
        from .models import RestaurantTable

        section = values.get("section")
        last_table = (
            RestaurantTable.objects
            .filter(branch=branch, section=section)
            .order_by("-display_order", "-pk")
            .first()
        )
        values.setdefault(
            "display_order",
            last_table.display_order + 1 if last_table else 0,
        )
        return RestaurantOrderService._save_validated(
            RestaurantTable(branch=branch, **values)
        )

    @staticmethod
    @transaction.atomic
    def create_table_section(branch, name, number_of_tables):
        from .models import RestaurantTable, RestaurantTableSection

        last_section = (
            RestaurantTableSection.objects
            .filter(branch=branch)
            .order_by("-display_order", "-pk")
            .first()
        )
        section = RestaurantOrderService._save_validated(
            RestaurantTableSection(
                branch=branch,
                name=name,
                display_order=last_section.display_order + 1 if last_section else 0,
            )
        )
        for number in range(1, number_of_tables + 1):
            RestaurantOrderService._save_validated(
                RestaurantTable(
                    branch=branch,
                    section=section,
                    name=str(number),
                    capacity=2,
                    display_order=number - 1,
                )
            )
        return section

    @staticmethod
    def _save_validated(instance):
        try:
            instance.full_clean()
            instance.save()
        except ValidationError as error:
            raise RestaurantServiceError("; ".join(error.messages)) from error
        return instance

    @staticmethod
    def _create_order_item(order, line):
        try:
            quantity = Decimal(str(line["quantity"]))
            menu_item = (
                RestaurantMenuItem.objects
                .select_related("product", "category")
                .get(
                    pk=line["menu_item_id"],
                    is_available=True,
                    category__is_active=True,
                    product__is_active=True,
                )
            )
        except (
            KeyError,
            InvalidOperation,
            ValueError,
            TypeError,
            RestaurantMenuItem.DoesNotExist,
        ) as error:
            raise RestaurantServiceError(
                "A selected menu item or quantity is invalid."
            ) from error

        if not quantity.is_finite() or quantity <= 0:
            raise RestaurantServiceError("Quantity must be greater than zero.")

        selected_ids = line.get("modifier_option_ids", [])
        if not isinstance(selected_ids, (list, tuple)):
            raise RestaurantServiceError("Modifier selections are invalid.")
        if any(
            isinstance(option_id, bool)
            or not isinstance(option_id, (int, str))
            or not str(option_id).isdigit()
            for option_id in selected_ids
        ):
            raise RestaurantServiceError("Modifier selections are invalid.")
        try:
            normalized_ids = [int(option_id) for option_id in selected_ids]
        except (ValueError, TypeError, OverflowError) as error:
            raise RestaurantServiceError(
                "Modifier selections are invalid."
            ) from error
        if any(option_id <= 0 for option_id in normalized_ids):
            raise RestaurantServiceError("Modifier selections are invalid.")
        if len(normalized_ids) != len(set(normalized_ids)):
            raise RestaurantServiceError("Modifier selections are invalid.")

        allowed_groups = list(menu_item.modifier_groups.filter(is_active=True))
        allowed_group_ids = {group.pk for group in allowed_groups}
        options = list(
            MenuModifierOption.objects
            .filter(
                pk__in=normalized_ids,
                is_active=True,
                group_id__in=allowed_group_ids,
            )
            .select_related("group")
        )
        if len(options) != len(normalized_ids):
            raise RestaurantServiceError(
                "A selected modifier is not available for this menu item."
            )

        selected_by_group = defaultdict(list)
        for option in options:
            selected_by_group[option.group_id].append(option)
        for group in allowed_groups:
            count = len(selected_by_group[group.pk])
            if count < group.minimum_selections or count > group.maximum_selections:
                raise RestaurantServiceError(
                    f"Select between {group.minimum_selections} and "
                    f"{group.maximum_selections} options for {group.name}."
                )

        if "notes" in line:
            _validate_text(line["notes"] or "", "item notes")
        item_notes = (line.get("notes") or "").strip()
        modifier_total = sum(
            (option.price_delta for option in options),
            Decimal("0"),
        )
        unit_price = money(menu_item.product.selling_price + modifier_total)
        if unit_price < 0:
            raise RestaurantServiceError("Menu item prices cannot be negative.")
        item = RestaurantOrderItem(
            branch=order.branch,
            order=order,
            menu_item=menu_item,
            item_name=menu_item.product.name,
            quantity=quantity,
            unit_price=unit_price,
            notes=item_notes,
        )
        try:
            item.full_clean()
            item.save()
        except ValidationError as error:
            raise RestaurantServiceError("; ".join(error.messages)) from error

        for option in options:
            item.selected_modifiers.create(
                branch=order.branch,
                option=option,
                option_name=option.name,
                price_delta=option.price_delta,
            )

    @staticmethod
    def _create_combo_order_items(order, line):
        try:
            combo_id = line["combo_id"]
            if (
                isinstance(combo_id, bool)
                or not isinstance(combo_id, (int, str))
                or not str(combo_id).isdigit()
            ):
                raise ValueError
            quantity = Decimal(str(line["quantity"]))
            combo = (
                RestaurantCombo.objects
                .prefetch_related(
                    "items__product",
                    "items__category",
                    "items__modifier_groups",
                )
                .get(
                    pk=int(combo_id),
                    company=order.branch.company,
                    is_active=True,
                )
            )
        except (
            KeyError,
            InvalidOperation,
            ValueError,
            TypeError,
            RestaurantCombo.DoesNotExist,
        ) as error:
            raise RestaurantServiceError(
                "A selected combo or quantity is invalid."
            ) from error

        if not quantity.is_finite() or quantity <= 0:
            raise RestaurantServiceError("Quantity must be greater than zero.")

        selected_ids = line.get("modifier_option_ids", [])
        if selected_ids:
            raise RestaurantServiceError("Modifiers cannot be selected for a combo.")
        line_notes = line.get("notes", "") or ""
        _validate_text(line_notes, "item notes")
        line_notes = line_notes.strip()

        items = list(combo.items.all())
        if len(items) < 2 or any(
            not item.is_available
            or not item.product.is_active
            or not item.category.is_active
            or any(
                group.is_active and group.minimum_selections > 0
                for group in item.modifier_groups.all()
            )
            for item in items
        ):
            raise RestaurantServiceError(
                "A combo contains a menu item that is no longer available."
            )

        combo_price = money(combo.price)
        total_cents = int(combo_price * 100)
        base_cents, remainder_cents = divmod(total_cents, len(items))
        allocated_prices = [
            Decimal(base_cents + (index < remainder_cents)) / 100
            for index in range(len(items))
        ]
        combo_note = f"Combo: {combo.name}"
        if line_notes:
            combo_note = f"{combo_note}; {line_notes}"

        for menu_item, unit_price in zip(items, allocated_prices):
            order_item = RestaurantOrderItem(
                branch=order.branch,
                order=order,
                menu_item=menu_item,
                item_name=menu_item.product.name,
                quantity=quantity,
                unit_price=unit_price,
                notes=combo_note,
            )
            try:
                order_item.full_clean()
                order_item.save()
            except ValidationError as error:
                raise RestaurantServiceError("; ".join(error.messages)) from error

    @staticmethod
    @transaction.atomic
    def add_items(order_id, lines):
        if not lines:
            raise RestaurantServiceError("Add at least one item.")
        try:
            order = (
                RestaurantOrder.objects
                .select_for_update()
                .get(pk=order_id)
            )
        except RestaurantOrder.DoesNotExist as error:
            raise RestaurantServiceError("Order not found.") from error
        if (
            order.financial_status != RestaurantOrder.FinancialStatus.OPEN
            or order.sales_invoice_id
            or order.status in (
                RestaurantOrder.Status.COMPLETED,
                RestaurantOrder.Status.CANCELLED,
                RestaurantOrder.Status.VOIDED,
            )
        ):
            raise RestaurantServiceError("Items cannot be added to a closed order.")
        if order.checks.exists() or order.payments.exists():
            raise RestaurantServiceError(
                "Items cannot be added after a bill has been split or paid."
            )

        for line in lines:
            RestaurantOrderService._create_order_item(order, line)

        if order.status == RestaurantOrder.Status.READY:
            order.status = RestaurantOrder.Status.PLACED
            order.save(update_fields=("status", "updated_at"))
        return order

    @staticmethod
    @transaction.atomic
    def send_to_kitchen(order_id, user=None):
        try:
            order = (
                RestaurantOrder.objects
                .select_for_update()
                .get(pk=order_id)
            )
        except RestaurantOrder.DoesNotExist as error:
            raise RestaurantServiceError("Order not found.") from error

        if (
            order.financial_status != RestaurantOrder.FinancialStatus.OPEN
            or order.status in (
                RestaurantOrder.Status.COMPLETED,
                RestaurantOrder.Status.CANCELLED,
                RestaurantOrder.Status.VOIDED,
            )
        ):
            raise RestaurantServiceError("This order can no longer be sent to the kitchen.")

        pending_items = list(
            order.items
            .select_for_update()
            .prefetch_related("menu_item__kitchen_printers")
            .filter(
                kitchen_status=RestaurantOrderItem.KitchenStatus.NEW,
                is_voided=False,
            )
        )
        if not pending_items:
            raise RestaurantServiceError("There are no new items to send.")

        ticket = KitchenTicket.objects.create(
            branch=order.branch,
            ticket_number=_new_number("KIT"),
            order=order,
            created_by=user,
        )
        ticket_items = KitchenTicketItem.objects.bulk_create([
            KitchenTicketItem(
                branch=order.branch,
                ticket=ticket,
                order_item=item,
                quantity=item.quantity,
            )
            for item in pending_items
        ])
        routes = []
        for ticket_item in ticket_items:
            for printer in ticket_item.order_item.menu_item.kitchen_printers.all():
                if (
                    printer.branch_id == order.branch_id
                    and printer.device_type
                    == RestaurantDevice.DeviceType.KITCHEN_PRINTER
                    and printer.is_active
                ):
                    routes.append(KitchenTicketPrinterRoute(
                        branch=order.branch,
                        ticket_item=ticket_item,
                        printer=printer,
                    ))
        if routes:
            KitchenTicketPrinterRoute.objects.bulk_create(routes)
            printer_ids = set(KitchenTicketPrinterRoute.objects.filter(
                ticket_item__ticket=ticket,
            ).values_list("printer_id", flat=True))
            KitchenPrintJob.objects.bulk_create([
                KitchenPrintJob(
                    branch=order.branch,
                    ticket=ticket,
                    printer_id=printer_id,
                    next_attempt_at=timezone.now(),
                )
                for printer_id in printer_ids
            ])
        RestaurantOrderItem.objects.filter(
            pk__in=[item.pk for item in pending_items]
        ).update(kitchen_status=RestaurantOrderItem.KitchenStatus.SENT)
        for item in pending_items:
            RestaurantAuditService.record(
                action="order_item_status_changed",
                entity_type="restaurant_order_item",
                entity_id=item.pk,
                branch=order.branch,
                actor=user,
                details={
                    "order_id": order.pk,
                    "from_status": RestaurantOrderItem.KitchenStatus.NEW,
                    "to_status": RestaurantOrderItem.KitchenStatus.SENT,
                },
            )

        order.status = RestaurantOrder.Status.READY
        order.save(update_fields=("status", "updated_at"))
        return ticket

    @classmethod
    @transaction.atomic
    def cancel_order(
        cls,
        order_id,
        *,
        reason,
        reason_details="",
        approved_by=None,
        manager_username="",
        manager_pin="",
        user=None,
        ip_address=None,
    ):
        try:
            order = (
                RestaurantOrder.objects
                .select_for_update()
                .get(pk=order_id)
            )
        except RestaurantOrder.DoesNotExist as error:
            raise RestaurantServiceError("Order not found.") from error

        if (
            order.financial_status != RestaurantOrder.FinancialStatus.OPEN
            or order.sales_invoice_id
            or order.status in (
                RestaurantOrder.Status.COMPLETED,
                RestaurantOrder.Status.CANCELLED,
                RestaurantOrder.Status.VOIDED,
            )
        ):
            raise RestaurantServiceError("A paid or closed order cannot be voided.")
        if order.payments.exists():
            raise RestaurantServiceError(
                "An order with recorded payments cannot be voided."
            )
        active_items = list(
            order.items
            .select_for_update()
            .select_related("menu_item")
            .filter(is_voided=False)
        )
        if not active_items:
            raise RestaurantServiceError("There are no active items to void.")
        reason_option = RestaurantVoidReason.objects.filter(
            code=reason,
            is_active=True,
        ).first()
        if not reason_option:
            raise RestaurantServiceError("Choose a valid order void reason.")
        reason_details = reason_details.strip()
        if reason_option.requires_note and not reason_details:
            raise RestaurantServiceError(
                "Enter details for this order void reason."
            )
        if reason_details:
            _validate_text(reason_details, "order void reason details")

        sent_items = [
            item
            for item in active_items
            if item.kitchen_status != RestaurantOrderItem.KitchenStatus.NEW
        ]
        if sent_items:
            if approved_by is None:
                approved_by = cls._manager_void_approval(
                    user=user,
                    branch=order.branch,
                    manager_username=manager_username,
                    manager_pin=manager_pin,
                )
            else:
                approved_by = RestaurantManagerApprovalService.validate_approver(
                    approver=approved_by,
                    actor=user,
                    branch=order.branch,
                    permission_code="restaurant.manage_orders",
                )
        ticket = cls._queue_void_ticket(
            order,
            [(item, item.quantity) for item in sent_items],
            user=user,
            reason=reason,
            reason_details=reason_details,
        )
        voided_at = timezone.now()
        for item in active_items:
            sent_to_kitchen = (
                item.kitchen_status != RestaurantOrderItem.KitchenStatus.NEW
            )
            item_reason = reason
            item_details = reason_details
            void = RestaurantOrderItemVoid.objects.create(
                branch=order.branch,
                order_item=item,
                kitchen_ticket=ticket if sent_to_kitchen else None,
                item_name=item.item_name,
                quantity=item.quantity,
                unit_price=item.unit_price,
                reason=item_reason,
                reason_details=item_details,
                sent_to_kitchen=sent_to_kitchen,
                kitchen_status=item.kitchen_status,
                is_waste=item.kitchen_status in (
                    RestaurantOrderItem.KitchenStatus.PREPARING,
                    RestaurantOrderItem.KitchenStatus.READY,
                    RestaurantOrderItem.KitchenStatus.SERVED,
                ),
                created_by=user,
                approved_by=approved_by if sent_to_kitchen else None,
            )
            if void.is_waste:
                RestaurantInventoryService.record_prepared_void_waste(
                    item,
                    item.quantity,
                    void,
                    created_by=user,
                )
            item.is_voided = True
            item.voided_at = voided_at
            item.voided_by = user
            item.void_reason = (
                item_details
                if reason_option.requires_note
                else item_reason
            )
            item.void_note = item_details
            item.is_waste = void.is_waste
            item.void_approved_by = (
                approved_by if sent_to_kitchen else None
            )
            item.save(update_fields=(
                "is_voided",
                "voided_at",
                "voided_by",
                "void_reason",
                "void_note",
                "is_waste",
                "void_approved_by",
            ))
            RestaurantAuditService.record(
                action="void",
                entity_type="restaurant_order_item",
                entity_id=item.pk,
                branch=order.branch,
                actor=user,
                approved_by=approved_by if sent_to_kitchen else None,
                reason=item_details or item_reason,
                ip_address=ip_address,
                after={
                    "quantity_voided": str(item.quantity),
                    "reason": item_reason,
                    "reason_details": item_details,
                    "sent_to_kitchen": sent_to_kitchen,
                    "is_waste": void.is_waste,
                },
                details={
                    "order_id": order.pk,
                    "void_id": void.pk,
                    "item_name": item.item_name,
                    "quantity": str(item.quantity),
                    "unit_price": str(money(item.unit_price)),
                    "amount": str(money(item.quantity * item.unit_price)),
                    "reason": item_reason,
                    "reason_details": item_details,
                    "sent_to_kitchen": sent_to_kitchen,
                    "kitchen_status": item.kitchen_status,
                    "is_waste": void.is_waste,
                    "approved_by_id": getattr(approved_by, "pk", None),
                    "kitchen_ticket_id": getattr(ticket, "pk", None),
                },
            )
        order.kitchen_tickets.filter(is_void_ticket=False).update(
            status=KitchenTicket.Status.CANCELLED,
        )
        order.void_reason = reason
        order.void_reason_details = reason_details
        order.voided_at = voided_at
        order.voided_by = user
        order.void_approved_by = approved_by
        order.status = RestaurantOrder.Status.VOIDED
        order.financial_status = RestaurantOrder.FinancialStatus.VOIDED
        order.save(update_fields=(
            "void_reason",
            "void_reason_details",
            "voided_at",
            "voided_by",
            "void_approved_by",
            "status",
            "financial_status",
            "updated_at",
        ))
        RestaurantAuditService.record(
            action="void",
            entity_type="restaurant_order",
            entity_id=order.pk,
            branch=order.branch,
            actor=user,
            approved_by=approved_by,
            reason=reason_details or reason,
            ip_address=ip_address,
            after={
                "status": RestaurantOrder.Status.VOIDED,
                "reason": reason,
                "reason_details": reason_details,
                "voided_item_ids": [item.pk for item in active_items],
            },
            details={
                "order_id": order.pk,
                "order_number": order.order_number,
                "void_reason": reason,
                "void_reason_details": reason_details,
                "item_ids": [item.pk for item in active_items],
                "sent_item_ids": [item.pk for item in sent_items],
                "approved_by_id": getattr(approved_by, "pk", None),
                "kitchen_ticket_id": getattr(ticket, "pk", None),
            },
        )
        return order

    @classmethod
    @transaction.atomic
    def void_order_item(
        cls,
        order_item_id,
        *,
        quantity,
        reason,
        reason_details="",
        approved_by=None,
        manager_username="",
        manager_pin="",
        user=None,
        ip_address=None,
    ):
        try:
            order_id = RestaurantOrderItem.objects.values_list(
                "order_id",
                flat=True,
            ).get(pk=order_item_id)
        except RestaurantOrderItem.DoesNotExist as error:
            raise RestaurantServiceError("Order item not found.") from error

        try:
            order = RestaurantOrder.objects.select_for_update().get(pk=order_id)
        except RestaurantOrder.DoesNotExist as error:
            raise RestaurantServiceError("Order not found.") from error

        try:
            order_item = (
                RestaurantOrderItem.objects
                .select_for_update()
                .select_related("menu_item__product")
                .get(pk=order_item_id, order=order)
            )
        except RestaurantOrderItem.DoesNotExist as error:
            raise RestaurantServiceError("Order item not found.") from error

        if (
            order.financial_status != RestaurantOrder.FinancialStatus.OPEN
            or order.sales_invoice_id
            or order.status in (
                RestaurantOrder.Status.COMPLETED,
                RestaurantOrder.Status.CANCELLED,
                RestaurantOrder.Status.VOIDED,
            )
        ):
            raise RestaurantServiceError("A paid or closed order cannot be voided.")
        if order.payments.exists() or order.checks.exists():
            raise RestaurantServiceError(
                "Items cannot be voided after a bill has been split or paid."
            )
        if order_item.is_voided:
            raise RestaurantServiceError("This order item has already been voided.")
        if quantity is None:
            quantity = order_item.quantity
        if not isinstance(quantity, Decimal) or not quantity.is_finite():
            raise RestaurantServiceError("Enter a valid void quantity.")
        if quantity <= 0 or quantity > order_item.quantity:
            raise RestaurantServiceError(
                "The void quantity must be positive and cannot exceed the remaining item quantity."
            )

        sent_to_kitchen = (
            order_item.kitchen_status
            != RestaurantOrderItem.KitchenStatus.NEW
        )
        reason_option = None
        if reason:
            reason_option = RestaurantVoidReason.objects.filter(
                code=reason,
                is_active=True,
            ).first()
            if not reason_option:
                raise RestaurantServiceError("Choose a valid void reason.")
        if sent_to_kitchen and not reason_option:
            raise RestaurantServiceError("Choose a valid void reason.")
        reason_details = reason_details.strip()
        if reason_details and not reason_option:
            raise RestaurantServiceError(
                "Choose a void reason before entering details."
            )
        if reason_option and reason_option.requires_note and not reason_details:
            raise RestaurantServiceError(
                "Enter details for this void reason."
            )
        if reason_details:
            _validate_text(reason_details, "void reason details")

        if sent_to_kitchen:
            if approved_by is None:
                approved_by = cls._manager_void_approval(
                    user=user,
                    branch=order.branch,
                    manager_username=manager_username,
                    manager_pin=manager_pin,
                )
            else:
                approved_by = RestaurantManagerApprovalService.validate_approver(
                    approver=approved_by,
                    actor=user,
                    branch=order.branch,
                    permission_code="restaurant.manage_orders",
                )
        ticket = cls._queue_void_ticket(
            order,
            [(order_item, quantity)] if sent_to_kitchen else [],
            user=user,
            reason=reason,
            reason_details=reason_details,
        )
        is_waste = order_item.kitchen_status in (
            RestaurantOrderItem.KitchenStatus.PREPARING,
            RestaurantOrderItem.KitchenStatus.READY,
            RestaurantOrderItem.KitchenStatus.SERVED,
        )
        void = RestaurantOrderItemVoid.objects.create(
            branch=order.branch,
            order_item=order_item,
            kitchen_ticket=ticket,
            item_name=order_item.item_name,
            quantity=quantity,
            unit_price=order_item.unit_price,
            reason=reason or "",
            reason_details=reason_details,
            sent_to_kitchen=sent_to_kitchen,
            kitchen_status=order_item.kitchen_status,
            is_waste=is_waste,
            created_by=user,
            approved_by=approved_by,
        )
        if is_waste:
            RestaurantInventoryService.record_prepared_void_waste(
                order_item,
                quantity,
                void,
                created_by=user,
            )
        order_item.is_waste = order_item.is_waste or is_waste
        order_item.void_note = reason_details or order_item.void_note
        order_item.void_reason = (
            reason_details
            if reason_option and reason_option.requires_note
            else reason or order_item.void_reason
        )
        order_item.void_approved_by = approved_by
        RestaurantAuditService.record(
            action="void",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            branch=order.branch,
            actor=user,
            approved_by=approved_by,
            reason=reason_details or reason,
            ip_address=ip_address,
            before={
                "quantity": str(order_item.quantity),
                "is_voided": False,
            },
            after={
                "quantity": str(order_item.quantity - quantity),
                "quantity_voided": str(quantity),
                "is_voided": quantity == order_item.quantity,
                "reason": reason,
                "reason_details": reason_details,
                "sent_to_kitchen": sent_to_kitchen,
                "is_waste": is_waste,
            },
            details={
                "order_id": order.pk,
                "void_id": void.pk,
                "item_name": order_item.item_name,
                "quantity": str(quantity),
                "unit_price": str(money(order_item.unit_price)),
                "amount": str(money(quantity * order_item.unit_price)),
                "reason": reason,
                "reason_details": reason_details,
                "sent_to_kitchen": sent_to_kitchen,
                "kitchen_status": order_item.kitchen_status,
                "is_waste": is_waste,
                "approved_by_id": getattr(approved_by, "pk", None),
                "kitchen_ticket_id": getattr(ticket, "pk", None),
            },
        )

        if quantity == order_item.quantity:
            order_item.is_voided = True
            order_item.voided_at = timezone.now()
            order_item.voided_by = user
        else:
            order_item.quantity -= quantity
        order_item.save(update_fields=(
            "quantity",
            "is_voided",
            "voided_at",
            "voided_by",
            "void_reason",
            "void_note",
            "is_waste",
            "void_approved_by",
        ))

        if not order.items.filter(is_voided=False).exists():
            order.status = RestaurantOrder.Status.VOIDED
            order.financial_status = RestaurantOrder.FinancialStatus.VOIDED
            order.voided_at = timezone.now()
            order.voided_by = user
            order.void_approved_by = approved_by
            order.save(update_fields=(
                "status",
                "financial_status",
                "voided_at",
                "voided_by",
                "void_approved_by",
                "updated_at",
            ))
            RestaurantAuditService.record(
                action="void",
                entity_type="restaurant_order",
                entity_id=order.pk,
                branch=order.branch,
                actor=user,
                approved_by=approved_by,
                reason=reason or "All order items voided",
                ip_address=ip_address,
                after={
                    "status": RestaurantOrder.Status.VOIDED,
                    "reason": reason or "All order items voided",
                    "void_id": void.pk,
                },
                details={
                    "order_id": order.pk,
                    "order_number": order.order_number,
                    "void_reason": "All order items voided",
                    "void_id": void.pk,
                },
            )

        return void

    @staticmethod
    @transaction.atomic
    def update_order_item_status(order_item_id, status, user=None):
        try:
            order_id = RestaurantOrderItem.objects.values_list(
                "order_id",
                flat=True,
            ).get(pk=order_item_id)
            order = RestaurantOrder.objects.select_for_update().get(pk=order_id)
            order_item = RestaurantOrderItem.objects.select_for_update().get(
                pk=order_item_id,
                order=order,
            )
        except (RestaurantOrder.DoesNotExist, RestaurantOrderItem.DoesNotExist) as error:
            raise RestaurantServiceError("Order item not found.") from error

        if (
            order.financial_status != RestaurantOrder.FinancialStatus.OPEN
            or order.sales_invoice_id
            or order.status in (
                RestaurantOrder.Status.COMPLETED,
                RestaurantOrder.Status.CANCELLED,
            )
        ):
            raise RestaurantServiceError(
                "A paid or closed order's item status cannot be changed."
            )
        if order_item.is_voided:
            raise RestaurantServiceError("A voided item's status cannot be changed.")

        transitions = {
            RestaurantOrderItem.KitchenStatus.SENT:
                RestaurantOrderItem.KitchenStatus.PREPARING,
            RestaurantOrderItem.KitchenStatus.PREPARING:
                RestaurantOrderItem.KitchenStatus.READY,
            RestaurantOrderItem.KitchenStatus.READY:
                RestaurantOrderItem.KitchenStatus.SERVED,
        }
        expected_next_status = transitions.get(order_item.kitchen_status)
        if status != expected_next_status:
            raise RestaurantServiceError(
                "Order item status must advance one step at a time."
            )

        previous_status = order_item.kitchen_status
        order_item.kitchen_status = status
        order_item.save(update_fields=("kitchen_status",))
        RestaurantAuditService.record(
            action="order_item_status_changed",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            branch=order.branch,
            actor=user,
            details={
                "order_id": order.pk,
                "from_status": previous_status,
                "to_status": status,
            },
        )
        return order_item

    @staticmethod
    @transaction.atomic
    def create_equal_checks(order_id, count):
        return RestaurantOrderService.create_split_checks(
            order_id,
            RestaurantCheck.SplitMethod.EQUAL,
            count=count,
        )

    @staticmethod
    @transaction.atomic
    def create_split_checks(
        order_id,
        split_method,
        *,
        count,
        percentages=None,
        item_assignments=None,
    ):
        try:
            count = int(count)
        except (TypeError, ValueError) as error:
            raise RestaurantServiceError("Enter a valid number of checks.") from error
        if count < 2 or count > 20:
            raise RestaurantServiceError("Split the bill into 2 to 20 checks.")
        if split_method not in RestaurantCheck.SplitMethod.values:
            raise RestaurantServiceError("Choose a valid bill-splitting method.")

        try:
            order = (
                RestaurantOrder.objects.select_for_update()
                .select_related("branch", "branch__company")
                .get(pk=order_id)
            )
        except RestaurantOrder.DoesNotExist as error:
            raise RestaurantServiceError("Order not found.") from error
        if (
            order.financial_status != RestaurantOrder.FinancialStatus.OPEN
            or order.sales_invoice_id
        ):
            raise RestaurantServiceError("A paid order cannot be split.")
        if order.status != RestaurantOrder.Status.READY:
            raise RestaurantServiceError(
                "Only an order sent to the kitchen can be split."
            )
        if order.payments.exists():
            raise RestaurantServiceError(
                "The bill cannot be split after a payment has been recorded."
            )
        if order.checks.exists():
            raise RestaurantServiceError("This bill has already been split.")

        setting = SystemSetting.objects.filter(
            company=order.branch.company,
        ).first()
        totals = RestaurantOrderService._calculate_order_totals(order, setting)
        total_cents = int(money(totals["net_total"]) * 100)
        if total_cents < count:
            raise RestaurantServiceError(
                "Each check must have a positive balance of at least 0.01."
            )

        percentage_values = None
        item_amounts = {}
        if split_method == RestaurantCheck.SplitMethod.EQUAL:
            base_cents, remainder = divmod(total_cents, count)
            check_cents = [
                base_cents + (1 if index < remainder else 0)
                for index in range(count)
            ]
        elif split_method == RestaurantCheck.SplitMethod.PERCENTAGE:
            try:
                percentage_values = [
                    Decimal(str(value)).quantize(CENT)
                    for value in percentages
                ]
            except (TypeError, InvalidOperation, ValueError) as error:
                raise RestaurantServiceError(
                    "Enter a valid percentage for every check."
                ) from error
            if (
                len(percentage_values) != count
                or any(
                    not value.is_finite() or value <= 0 or value > 100
                    for value in percentage_values
                )
                or sum(percentage_values, Decimal("0")) != Decimal("100.00")
            ):
                raise RestaurantServiceError(
                    "Check percentages must be positive and add up to 100%."
                )
            exact_cents = [
                Decimal(total_cents) * value / Decimal("100")
                for value in percentage_values
            ]
            check_cents = [
                int(value.to_integral_value(rounding=ROUND_DOWN))
                for value in exact_cents
            ]
            remainder = total_cents - sum(check_cents)
            remainder_order = sorted(
                range(count),
                key=lambda index: (
                    exact_cents[index] - check_cents[index],
                    -index,
                ),
                reverse=True,
            )
            for index in remainder_order[:remainder]:
                check_cents[index] += 1
            if any(cents <= 0 for cents in check_cents):
                raise RestaurantServiceError(
                    "Each percentage must produce a check balance of at least 0.01."
                )
        else:
            items = list(order.items.filter(is_voided=False))
            item_ids = {item.pk for item in items}
            if not isinstance(item_assignments, dict):
                raise RestaurantServiceError(
                    "Assign every order item to a check."
                )
            try:
                assignments = {
                    int(item_id): int(check_number)
                    for item_id, check_number in item_assignments.items()
                }
            except (TypeError, ValueError) as error:
                raise RestaurantServiceError(
                    "The item-to-check assignments are invalid."
                ) from error
            if (
                set(assignments) != item_ids
                or any(not 1 <= number <= count for number in assignments.values())
            ):
                raise RestaurantServiceError(
                    "Assign every order item to exactly one valid check."
                )

            line_values = {
                item.pk: money(
                    item.quantity * item.unit_price
                    - RestaurantOrderService.item_discount_amount(item)
                )
                for item in items
            }
            subtotal_cents = sum(
                int(amount * 100)
                for amount in line_values.values()
            )
            if subtotal_cents <= 0:
                raise RestaurantServiceError(
                    "Items with no billable amount cannot be split by item."
                )
            exact_item_cents = {
                item_id: (
                    Decimal(total_cents)
                    * Decimal(int(amount * 100))
                    / Decimal(subtotal_cents)
                )
                for item_id, amount in line_values.items()
            }
            item_cents = {
                item_id: int(value.to_integral_value(rounding=ROUND_DOWN))
                for item_id, value in exact_item_cents.items()
            }
            remainder = total_cents - sum(item_cents.values())
            remainder_items = sorted(
                item_cents,
                key=lambda item_id: (
                    exact_item_cents[item_id] - item_cents[item_id],
                    -item_id,
                ),
                reverse=True,
            )
            for item_id in remainder_items[:remainder]:
                item_cents[item_id] += 1

            check_cents = [0] * count
            for item_id, check_number in assignments.items():
                item_amount = item_cents[item_id]
                item_amounts[item_id] = item_amount
                check_cents[check_number - 1] += item_amount
            if any(cents <= 0 for cents in check_cents):
                raise RestaurantServiceError(
                    "Every check must contain items worth at least 0.01."
                )

        checks = []
        for index in range(count):
            cents = check_cents[index]
            checks.append(RestaurantCheck(
                branch=order.branch,
                order=order,
                check_number=index + 1,
                label=f"Check {index + 1}",
                split_method=split_method,
                percentage=(
                    percentage_values[index]
                    if percentage_values is not None
                    else None
                ),
                amount_due=Decimal(cents) / 100,
            ))
        created_checks = RestaurantCheck.objects.bulk_create(checks)
        if item_amounts:
            checks_by_number = {
                check.check_number: check
                for check in created_checks
            }
            RestaurantCheckItem.objects.bulk_create([
                RestaurantCheckItem(
                    branch=order.branch,
                    restaurant_check=checks_by_number[assignments[item_id]],
                    order_item_id=item_id,
                    amount_due=Decimal(cents) / 100,
                )
                for item_id, cents in item_amounts.items()
            ])
        return created_checks

    @staticmethod
    @_audit_no_open_till_rejection
    @transaction.atomic
    def record_payment(
        order_id,
        tenders,
        *,
        received_amount=None,
        check_id=None,
        recorded_by=None,
        till_session_id=None,
    ):
        try:
            order = (
                RestaurantOrder.objects.select_for_update()
                .select_related("branch", "branch__company")
                .get(pk=order_id)
            )
        except RestaurantOrder.DoesNotExist as error:
            raise RestaurantServiceError("Order not found.") from error
        if (
            order.financial_status != RestaurantOrder.FinancialStatus.OPEN
            or order.sales_invoice_id
        ):
            raise RestaurantServiceError("This order has already been paid.")
        if order.status != RestaurantOrder.Status.READY:
            raise RestaurantServiceError(
                "The order must be sent to the kitchen before payment."
            )

        setting = SystemSetting.objects.filter(
            company=order.branch.company,
        ).first()
        acting_cashier = recorded_by or order.created_by
        till_session = _require_open_till(
            acting_cashier,
            order.branch,
            action="payment",
            entity_id=order.pk,
        )
        if till_session is not None and till_session_id not in (
            None,
            till_session.pk,
        ):
            raise RestaurantServiceError(
                "The selected till session is not open for this cashier."
            )
        if business_day_is_closed(
            (
                till_session.business_date
                if till_session is not None
                else timezone.localdate()
            ),
            order.branch.code,
        ):
            raise RestaurantServiceError(
                "The business day is closed; no payment can be posted."
            )
        if order.till_session_id is None and till_session is not None:
            order.till_session = till_session
            order.save(update_fields=("till_session", "updated_at"))
        totals = RestaurantOrderService._calculate_order_totals(order, setting)
        order_total = totals["net_total"]
        paid_total = order.payments.aggregate(total=Sum("amount"))["total"] or Decimal("0")
        remaining = money(order_total - paid_total)
        if remaining <= 0:
            raise RestaurantServiceError("The order has no outstanding balance.")

        checks = list(order.checks.select_for_update())
        check = None
        if checks:
            if check_id is None:
                raise RestaurantServiceError("Choose the check receiving this payment.")
            check = next((entry for entry in checks if entry.pk == int(check_id)), None)
            if check is None:
                raise RestaurantServiceError("The selected check does not belong to this order.")
            check_paid = check.payments.aggregate(
                total=Sum("amount"),
            )["total"] or Decimal("0")
            remaining = money(check.amount_due - check_paid)
            if remaining <= 0:
                raise RestaurantServiceError("This check is already fully paid.")
        elif check_id is not None:
            raise RestaurantServiceError("This order has not been split into checks.")

        if not isinstance(tenders, (list, tuple)) or not tenders:
            raise RestaurantServiceError("Enter at least one payment method and amount.")
        allowed_methods = {method for method, _ in PAYMENT_METHOD_CHOICES}
        if setting:
            allowed_methods.intersection_update(setting.payment_methods or [])
        normalized_tenders = []
        tender_total = Decimal("0.00")
        try:
            for tender in tenders:
                method = str(tender["payment_type"]).strip().lower()
                amount = money(Decimal(str(tender["amount"])))
                if method not in allowed_methods:
                    raise RestaurantServiceError(
                        "A selected payment method is not enabled."
                    )
                if not amount.is_finite() or amount <= 0:
                    raise RestaurantServiceError("Payment amounts must be positive.")
                normalized_tenders.append((method, amount))
                tender_total += amount
        except (KeyError, InvalidOperation, ValueError, TypeError) as error:
            raise RestaurantServiceError("The payment amounts are invalid.") from error
        tender_total = money(tender_total)
        if tender_total > remaining:
            raise RestaurantServiceError(
                "The tender total cannot exceed the outstanding balance."
            )
        if received_amount is None:
            received = tender_total
        else:
            try:
                received = money(Decimal(str(received_amount)))
            except (InvalidOperation, ValueError, TypeError) as error:
                raise RestaurantServiceError("The received amount is invalid.") from error
        if not received.is_finite() or received < tender_total:
            raise RestaurantServiceError(
                "The amount received cannot be less than the payment total."
            )
        if received > tender_total and (
            len(normalized_tenders) != 1
            or normalized_tenders[0][0] != "cash"
        ):
            raise RestaurantServiceError(
                "Change can only be given for a cash-only payment."
            )

        if till_session is None and till_session_id is not None:
            try:
                till_session = TillSession.objects.select_for_update().get(
                    pk=till_session_id,
                    status="OPEN",
                    branch=order.branch,
                )
            except TillSession.DoesNotExist as error:
                raise RestaurantServiceError(
                    "The selected till session is not open for this branch."
                ) from error

        cashbox = None
        if any(method == "cash" for method, _ in normalized_tenders):
            cashbox = (
                till_session.cashbox
                if till_session
                else CashBox.objects.filter(
                    branch=order.branch,
                    is_active=True,
                ).first()
            )
            if cashbox is None:
                raise RestaurantServiceError(
                    "An active cash box is required for cash payments."
                )

        payment = RestaurantPayment.objects.create(
            branch=order.branch,
            order=order,
            split_check=check,
            payment_number=_new_number("PAY"),
            amount=tender_total,
            received_amount=received,
            change_amount=received - tender_total,
            till_session=till_session,
            recorded_by=recorded_by,
        )
        for method, amount in normalized_tenders:
            tender = RestaurantPaymentTender.objects.create(
                branch=order.branch,
                payment=payment,
                payment_type=method,
                amount=amount,
                cashbox=cashbox if method == "cash" else None,
            )
            if method == "cash":
                CashService.receipt(
                    cashbox=cashbox,
                    amount=amount,
                    reference_no=payment.payment_number,
                    notes=f"Restaurant payment for {order.order_number}",
                    till_session=till_session,
                )

        updated_paid = money(paid_total + tender_total)
        invoice = None
        if updated_paid == order_total:
            all_tenders = list(
                RestaurantPaymentTender.objects.filter(
                    payment__order=order,
                ).values_list("payment_type", flat=True)
            )
            invoice_method = (
                all_tenders[0]
                if len(set(all_tenders)) == 1
                else "mixed"
            )
            invoice = RestaurantOrderService.settle_order(
                order.pk,
                payment_type=(
                    invoice_method
                    if invoice_method != "mixed"
                    else normalized_tenders[0][0]
                ),
                received_amount=order_total,
                till_session_id=till_session.pk if till_session else None,
                record_cash_receipt=False,
                recorded_by=recorded_by,
            )
            payment.is_final_payment = True
            payment.save(update_fields=("is_final_payment",))
            if invoice_method == "mixed":
                invoice.payment_type = "mixed"
                invoice.save(update_fields=("payment_type",))
        return payment, invoice

    @staticmethod
    @transaction.atomic
    def settle_order(
        order_id,
        payment_type,
        received_amount=None,
        till_session_id=None,
        record_cash_receipt=True,
        recorded_by=None,
    ):
        try:
            order = (
                RestaurantOrder.objects
                .select_for_update()
                .select_related("branch", "branch__company")
                .get(pk=order_id)
            )
        except RestaurantOrder.DoesNotExist as error:
            raise RestaurantServiceError("Order not found.") from error

        if (
            order.financial_status != RestaurantOrder.FinancialStatus.OPEN
            or order.sales_invoice_id
        ):
            raise RestaurantServiceError("This order has already been paid.")
        if order.status != RestaurantOrder.Status.READY:
            raise RestaurantServiceError(
                "The order must be sent to the kitchen before payment."
            )

        setting = SystemSetting.objects.filter(
            company=order.branch.company,
        ).first()
        acting_cashier = recorded_by or order.created_by
        till_session = _require_open_till(
            acting_cashier,
            order.branch,
            action="payment",
            entity_id=order.pk,
        )
        if till_session is not None and till_session_id not in (
            None,
            till_session.pk,
        ):
            raise RestaurantServiceError(
                "The selected till session is not open for this cashier."
            )

        payment_type = str(payment_type or "").strip().lower()
        allowed_methods = {method for method, _ in PAYMENT_METHOD_CHOICES}
        if setting:
            allowed_methods.intersection_update(setting.payment_methods or [])
        if payment_type not in allowed_methods:
            raise RestaurantServiceError("The selected payment method is not enabled.")

        if till_session is None and till_session_id is not None:
            try:
                till_session = TillSession.objects.select_for_update().get(
                    pk=till_session_id,
                    status="OPEN",
                    branch=order.branch,
                )
            except TillSession.DoesNotExist as error:
                raise RestaurantServiceError(
                    "The selected till session is not open for this branch."
                ) from error

        if business_day_is_closed(
            (
                till_session.business_date
                if till_session is not None
                else timezone.localdate()
            ),
            order.branch.code,
        ):
            raise RestaurantServiceError(
                "The business day is closed; no payment can be posted."
            )
        if order.till_session_id is None and till_session is not None:
            order.till_session = till_session
            order.save(update_fields=("till_session", "updated_at"))

        if payment_type == "cash" and till_session is None:
            if not CashBox.objects.filter(branch=order.branch, is_active=True).exists():
                raise RestaurantServiceError(
                    "An active cash box is required for cash payments."
                )

        items = list(
            order.items
            .filter(is_voided=False)
            .select_related("menu_item__product", "modified_discount")
            .prefetch_related("selected_modifiers")
        )
        if not items:
            raise RestaurantServiceError("The order has no payable items.")

        totals = RestaurantOrderService._calculate_order_totals(
            order,
            setting,
        )
        subtotal = totals["subtotal"]
        discount_percent = order.discount_percent or Decimal("0")
        is_vat_enabled = (
            order.is_vat_enabled
            if order.is_vat_enabled is not None
            else setting.default_vat_enabled if setting else True
        )
        vat_rate = (
            order.vat_rate
            if order.vat_rate is not None
            else setting.vat_rate if setting else Decimal("14")
        )
        is_charge_enabled = (
            order.order_type == RestaurantOrder.OrderType.DINE_IN
            and (
                order.is_charge_enabled
                if order.is_charge_enabled is not None
                else setting.default_charge_enabled if setting else False
            )
        )
        if order.order_type != RestaurantOrder.OrderType.DINE_IN:
            charge_rate = Decimal("0")
        else:
            charge_rate = (
                order.charge_rate
                if order.charge_rate is not None
                else setting.charge_rate if setting else Decimal("0")
            )
        total = totals["net_total"]
        try:
            received = Decimal(str(received_amount)) if received_amount is not None else total
        except (InvalidOperation, ValueError, TypeError) as error:
            raise RestaurantServiceError("The received amount is invalid.") from error
        if not received.is_finite():
            raise RestaurantServiceError("The received amount is invalid.")
        if received < total:
            raise RestaurantServiceError("The received amount is less than the order total.")

        customer = order.customer
        if customer is None:
            customer, _ = Party.objects.get_or_create(
                company=order.branch.company,
                party_type="CUSTOMER",
                name="Restaurant Guest",
            )
        elif (
            customer.company_id != order.branch.company_id
            or not customer.is_active
            or customer.party_type != "CUSTOMER"
        ):
            raise RestaurantServiceError(
                "The order customer is not active for this company."
            )
        invoice = SalesInvoice.objects.create(
            invoice_no=SalesInvoiceService.next_invoice_no(),
            customer=customer,
            till_session=till_session,
            invoice_total=subtotal,
            discount_percent=discount_percent,
            discount_amount=totals["discount_amount"],
            is_vat_enabled=is_vat_enabled,
            vat_rate=vat_rate,
            is_charge_enabled=is_charge_enabled,
            charge_rate=charge_rate,
            charge_amount=totals["charge_amount"],
            vat_amount=totals["vat_amount"],
            net_total=total,
            payment_type=payment_type,
            payment_amount=total,
            received_amount=received,
            change_amount=max(received - total, Decimal("0")),
            payment_status="paid",
        )
        for item in items:
            SalesItem.objects.create(
                invoice=invoice,
                product=item.menu_item.product,
                qty=item.quantity,
                unit_price=item.unit_price,
                line_total=money(item.quantity * item.unit_price),
            )

        order.sales_invoice = invoice
        order.status = RestaurantOrder.Status.COMPLETED
        order.financial_status = RestaurantOrder.FinancialStatus.PAID
        order.save(update_fields=(
            "sales_invoice",
            "status",
            "financial_status",
            "updated_at",
        ))
        SalesPostingService.post_invoice(
            invoice.pk,
            till_session=till_session,
            record_cash_receipt=record_cash_receipt,
            created_by=acting_cashier,
        )
        invoice.refresh_from_db()
        return invoice

class RestaurantInventoryService:
    @staticmethod
    @transaction.atomic
    def record_prepared_void_waste(order_item, quantity, void_record, created_by=None):
        from inventory.models import WasteLog
        from inventory.waste import WasteRecordingService

        if not order_item.menu_item.tracks_inventory:
            return
        setting = inventory_setting(order_item.order.branch)
        if not setting or not setting.inventory_enabled:
            return

        required_quantities = defaultdict(Decimal)
        ingredients = {}
        recipe = list(
            RecipeIngredient.objects
            .filter(menu_item=order_item.menu_item)
            .select_related("ingredient")
        )
        for recipe_line in recipe:
            ingredient = recipe_line.ingredient
            required_quantities[ingredient.pk] += (
                recipe_line.quantity * quantity
            )
            ingredients[ingredient.pk] = ingredient

        locked_products = {
            product.pk: product
            for product in Product.objects.select_for_update()
            .filter(pk__in=sorted(ingredients))
            .order_by("pk")
        }
        if len(locked_products) != len(ingredients):
            raise RestaurantServiceError(
                "A recipe ingredient is no longer available."
            )

        for product_id, required_quantity in required_quantities.items():
            ingredient = locked_products[product_id]
            waste_reason = (
                void_record.reason
                if void_record.reason in WasteLog.Reason.values
                else WasteLog.Reason.DAMAGED
            )
            try:
                WasteRecordingService.record(
                    branch=order_item.order.branch,
                    product=ingredient,
                    quantity=required_quantity,
                    reason=waste_reason,
                    source_void=void_record,
                    recorded_by=created_by,
                    notes=f"Prepared item waste void {void_record.pk}",
                )
            except ValueError as error:
                raise RestaurantServiceError(str(error)) from error

    @staticmethod
    def consume_order(order, invoice_number, created_by=None):
        setting = inventory_setting(order.branch)
        if not setting or not setting.inventory_enabled:
            return

        required_quantities = defaultdict(Decimal)
        ingredient_products = {}
        order_items = list(
            order.items
            .filter(is_voided=False)
            .select_related("menu_item")
        )

        for order_item in order_items:
            menu_item = order_item.menu_item
            if not menu_item.tracks_inventory:
                continue
            recipe = list(
                RecipeIngredient.objects
                .filter(menu_item=menu_item)
                .select_related("ingredient")
            )
            if not recipe:
                continue
            for recipe_line in recipe:
                ingredient = recipe_line.ingredient
                required_quantities[ingredient.pk] += (
                    recipe_line.quantity * order_item.quantity
                )
                ingredient_products[ingredient.pk] = ingredient

        locked_products = {
            product.pk: product
            for product in Product.objects.select_for_update()
            .filter(pk__in=sorted(ingredient_products))
            .order_by("pk")
        }
        if len(locked_products) != len(ingredient_products):
            raise RestaurantServiceError(
                "A recipe ingredient is no longer available."
            )

        for product_id, quantity in required_quantities.items():
            ingredient = locked_products[product_id]
            if not ingredient.is_active:
                raise RestaurantServiceError(
                    f"Recipe ingredient is inactive: {ingredient.name}."
                )
            available_quantity = InventoryService.current_balance(
                ingredient,
                order.branch,
            )
            if available_quantity < quantity:
                raise RestaurantServiceError(
                    _(
                        "Insufficient stock for %(product)s; available quantity: "
                        "%(available)s."
                    ) % {
                        "product": ingredient.name,
                        "available": f"{available_quantity:.6f}",
                    }
                )

        for product_id, quantity in required_quantities.items():
            ingredient = locked_products[product_id]
            InventoryService.remove_stock(
                product=ingredient,
                branch=order.branch,
                qty=quantity,
                movement_type="SALE",
                reference_no=invoice_number,
                notes=f"Restaurant order {order.order_number} recipe consumption",
                created_by=created_by,
            )
