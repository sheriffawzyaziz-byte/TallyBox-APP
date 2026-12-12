from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Max, Q, Sum
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy as _

from accounts.permissions import has_authority
from core.models import SystemSetting
from finance.models import (
    CashBox,
    CashMovement,
    EndOfDay,
    OpenOfDay,
    TillOperation,
    TillSession,
)
from sales.models import (
    SalesInvoice,
    SalesItem,
    SalesReturn,
    SalesReturnItem,
)
from tenancy.context import (
    active_branch_identity,
    get_active_branch,
    has_active_branch_context,
)
from tenancy.models import Branch


class EndOfDayError(Exception):
    def __init__(
        self,
        message,
        pending_invoices=None,
        pending_orders=None,
        open_tills=None,
    ):
        super().__init__(message)
        self.pending_invoices = pending_invoices or []
        self.pending_orders = pending_orders or []
        self.open_tills = open_tills or []


def current_business_date(branch):
    """Return the branch's current reporting date.

    An OPEN day wins. With no OPEN day, prefer the latest closed snapshot even
    when the next day is READY; READY is used only before the branch has a
    closed day. A READY day without a date falls back to the local date.
    """
    open_day = (
        OpenOfDay._base_manager.filter(branch=branch, status="OPEN")
        .exclude(business_date=None)
        .order_by("-business_date", "-pk")
        .first()
    )
    if open_day:
        return open_day.business_date

    closed_day = (
        EndOfDay._base_manager.filter(branch=branch)
        .exclude(business_date=None)
        .order_by("-business_date", "-pk")
        .first()
    )
    if closed_day:
        return closed_day.business_date

    closed_record = (
        OpenOfDay._base_manager.filter(branch=branch, status="CLOSED")
        .exclude(business_date=None)
        .order_by("-business_date", "-pk")
        .first()
    )
    if closed_record:
        return closed_record.business_date

    ready_day = (
        OpenOfDay._base_manager.filter(branch=branch, status="READY")
        .exclude(business_date=None)
        .order_by("-business_date", "-pk")
        .first()
    )
    if ready_day:
        return ready_day.business_date

    ready_day = OpenOfDay._base_manager.filter(
        branch=branch,
        status="READY",
    ).first()
    if ready_day:
        return timezone.localdate()

    return timezone.localdate()


class TillOperationError(Exception):
    def __init__(self, message, *, page_level=False):
        super().__init__(message)
        self.page_level = page_level


def _record_cycle_audit(**kwargs):
    from restaurant.services import RestaurantAuditService

    return RestaurantAuditService.record(**kwargs)


def _open_restaurant_orders_for_till(till_session):
    from restaurant.models import RestaurantOrder

    return RestaurantOrder.objects.filter(
        till_session=till_session,
        financial_status=RestaurantOrder.FinancialStatus.OPEN,
        sales_invoice__isnull=True,
    ).exclude(
        status__in=(
            RestaurantOrder.Status.CANCELLED,
            RestaurantOrder.Status.VOIDED,
        ),
    ).order_by("created_at", "pk")


def _open_restaurant_orders_for_day(branch, business_date):
    from restaurant.models import RestaurantOrder

    return RestaurantOrder.objects.filter(
        branch=branch,
        financial_status=RestaurantOrder.FinancialStatus.OPEN,
        sales_invoice__isnull=True,
    ).filter(
        Q(till_session__business_date=business_date)
        | Q(till_session__isnull=True, business_date=business_date)
        | Q(
            till_session__isnull=True,
            business_date__isnull=True,
            created_at__date=business_date,
        )
    ).exclude(
        status__in=(
            RestaurantOrder.Status.CANCELLED,
            RestaurantOrder.Status.VOIDED,
        ),
    ).order_by("created_at", "pk")


def till_session_totals(session):
    cash_sales = (
        session.sales_invoices
        .filter(is_posted=True, payment_type="cash")
        .aggregate(total=Sum("net_total"))["total"]
        or Decimal("0")
    )
    from restaurant.models import RestaurantPaymentTender

    restaurant_cash_invoices = session.sales_invoices.filter(
        is_posted=True,
        payment_type="cash",
        restaurant_order__payments__isnull=False,
    ).distinct()
    restaurant_invoice_cash = (
        restaurant_cash_invoices.aggregate(total=Sum("net_total"))["total"]
        or Decimal("0")
    )
    restaurant_cash_tenders = (
        RestaurantPaymentTender.objects
        .filter(payment__till_session=session, payment_type="cash")
        .aggregate(total=Sum("amount"))["total"]
        or Decimal("0")
    )
    cash_sales = cash_sales - restaurant_invoice_cash + restaurant_cash_tenders
    cash_returns = (
        session.sales_returns
        .aggregate(total=Sum("total_amount"))["total"]
        or Decimal("0")
    )
    from restaurant.models import OrderReturn

    cash_returns += (
        OrderReturn.objects.filter(
            till_session=session
        )
        .aggregate(total=Sum("cash_refund_amount"))["total"]
        or Decimal("0")
    )
    operations = {
        row["operation_type"]: row["total"] or Decimal("0")
        for row in session.operations
        .values("operation_type")
        .annotate(total=Sum("amount"))
    }
    pay_ins = operations.get("PAY_IN", Decimal("0"))
    pay_outs = operations.get("PAY_OUT", Decimal("0"))
    cash_drops = operations.get("CASH_DROP", Decimal("0"))
    return {
        "cash_sales": cash_sales,
        "cash_returns": cash_returns,
        "net_cash_payment": cash_sales - cash_returns,
        "pay_ins": pay_ins,
        "pay_outs": pay_outs,
        "cash_drops": cash_drops,
        "expected_amount": (
            session.opening_amount
            + cash_sales
            - cash_returns
            + pay_ins
            - pay_outs
            - cash_drops
        ),
    }


@transaction.atomic
def record_till_cash_operation(
    *,
    till_session_id,
    actor,
    operation_type,
    amount,
    notes="",
    ip_address=None,
):
    from django.core.exceptions import PermissionDenied

    if not has_authority(actor, "manage.manage_till"):
        raise PermissionDenied
    if operation_type not in {"PAY_IN", "PAY_OUT", "CASH_DROP"}:
        raise TillOperationError("Choose a valid cash operation.")
    if not isinstance(notes, str) or not notes.strip():
        raise TillOperationError("A reason is required.")
    notes = notes.strip()
    if not isinstance(amount, Decimal) or not amount.is_finite() or amount <= 0:
        raise TillOperationError("Enter a valid amount for this operation.")
    if amount.as_tuple().exponent < -2:
        raise TillOperationError("Enter an amount with at most two decimals.")

    try:
        till = (
            TillSession.objects
            .select_for_update()
            .select_related("branch", "cashbox")
            .get(pk=till_session_id, status="OPEN")
        )
    except TillSession.DoesNotExist as error:
        raise TillOperationError(
            "The till is closed; refresh the page.",
            page_level=True,
        ) from error
    if till.opened_by_id != actor.pk:
        raise TillOperationError("You cannot record operations on another user's till.")

    if operation_type in {"PAY_OUT", "CASH_DROP"}:
        expected_amount = till_session_totals(till)["expected_amount"]
        if amount > expected_amount:
            raise TillOperationError(
                "The cash operation cannot be completed. "
                "Check the amount and try again."
            )

    operation = TillOperation.objects.create(
        branch=till.branch,
        till_session=till,
        operation_type=operation_type,
        amount=amount,
        notes=notes,
        created_by=actor,
    )
    if operation_type == "PAY_IN":
        CashService.receipt(
            till.cashbox,
            amount,
            notes=notes,
            till_session=till,
        )
    else:
        CashService.payment(
            till.cashbox,
            amount,
            notes=notes,
            till_session=till,
        )

    _record_cycle_audit(
        action="till_cash_operation_recorded",
        entity_type="till_operation",
        entity_id=operation.pk,
        branch=till.branch,
        actor=actor,
        reason=notes,
        ip_address=ip_address,
        after={
            "till_session_id": till.pk,
            "cashbox_id": till.cashbox_id,
            "operation_type": operation_type,
            "amount": str(amount),
            "notes": notes,
        },
    )
    return operation


def till_report_data(session):
    from restaurant.models import (
        OrderReturn,
        OrderReturnItem,
        RestaurantOrder,
        RestaurantOrderItem,
        RestaurantOrderItemVoid,
        RestaurantPayment,
        RestaurantPaymentTender,
    )
    from reports.services import canonical_financial_figures, returns_summary

    invoices = session.sales_invoices.filter(
        is_posted=True,
        is_cancelled=False,
    )
    invoice_ids = list(invoices.values_list("pk", flat=True))
    payment_by_method = {}
    payment_rows = invoices.filter(
        restaurant_order__isnull=True,
    ).values("payment_type").annotate(
        amount=Sum("net_total"),
        count=Count("pk"),
    )
    for row in payment_rows:
        payment_by_method[row["payment_type"]] = {
            "amount": row["amount"] or Decimal("0"),
            "count": row["count"],
        }
    tender_rows = RestaurantPaymentTender.objects.filter(
        payment__till_session=session,
        payment__order__financial_status="paid",
        payment__order__sales_invoice__is_posted=True,
        payment__order__sales_invoice__is_cancelled=False,
    ).values("payment_type").annotate(
        amount=Sum("amount"),
        count=Count("payment_id", distinct=True),
    )
    for row in tender_rows:
        method = row["payment_type"]
        payment_by_method[method] = {
            "amount": row["amount"] or Decimal("0"),
            "count": row["count"],
        }
    invoice_only_rows = invoices.filter(
        restaurant_order__isnull=False,
    ).exclude(
        restaurant_order__payments__tenders__isnull=False,
    ).values("payment_type").annotate(
        amount=Sum("net_total"),
        count=Count("pk"),
    )
    for row in invoice_only_rows:
        summary = payment_by_method.setdefault(
            row["payment_type"],
            {"amount": Decimal("0"), "count": 0},
        )
        summary["amount"] += row["amount"] or Decimal("0")
        summary["count"] += row["count"]

    sales_returns = list(
        session.sales_returns.select_related("invoice").all()
    )
    restaurant_returns = list(
        OrderReturn.objects.filter(till_session=session)
    )
    refunds_by_method = {}
    for sales_return in sales_returns:
        method = sales_return.invoice.payment_type
        summary = refunds_by_method.setdefault(
            method,
            {"amount": Decimal("0"), "count": 0, "reasons": []},
        )
        summary["amount"] += sales_return.total_amount
        summary["count"] += 1
        summary["reasons"].append(sales_return.reason or "Not recorded")
    for return_document in restaurant_returns:
        method = return_document.refund_method
        summary = refunds_by_method.setdefault(
            method,
            {"amount": Decimal("0"), "count": 0, "reasons": []},
        )
        summary["amount"] += return_document.total_amount
        summary["count"] += 1
        summary["reasons"].append(return_document.reason or "Not recorded")

    comp_items = list(
        RestaurantOrderItem.objects.filter(
            order__till_session=session,
            order__sales_invoice_id__in=invoice_ids,
            is_comped=True,
        )
    )
    comp_amount = sum(
        (
            item.quantity
            * (item.comp_original_unit_price or item.unit_price)
            for item in comp_items
        ),
        Decimal("0"),
    )
    invoice_gross = invoices.aggregate(total=Sum("invoice_total"))["total"] or Decimal("0")
    discounts = invoices.aggregate(total=Sum("discount_amount"))["total"] or Decimal("0")
    gross_sales = invoice_gross + comp_amount
    service_total = invoices.aggregate(total=Sum("charge_amount"))["total"] or Decimal("0")
    tax_total = invoices.aggregate(total=Sum("vat_amount"))["total"] or Decimal("0")
    restaurant_orders = RestaurantOrder.objects.filter(till_session=session)
    return_data = returns_summary(
        {"valid": True, "date_from": None, "date_to": None},
        legacy_items=SalesReturnItem.objects.filter(
            sales_return__till_session=session,
        ),
        restaurant_items=OrderReturnItem.objects.filter(
            return_document__till_session=session,
        ),
    )
    return_totals = return_data["totals"]
    payment_inflows = sum(
        (values["amount"] for values in payment_by_method.values()),
        Decimal("0"),
    )
    financial_figures = canonical_financial_figures(
        gross_sales=gross_sales,
        discounts=discounts,
        comps=comp_amount,
        return_net=return_totals["return_net"],
        service=service_total,
        return_service=return_totals["return_service"],
        taxes=tax_total,
        return_taxes=return_totals["return_tax"],
        payment_inflows=payment_inflows,
        refunds=return_totals["return_total"],
    )

    restaurant_voids = RestaurantOrderItemVoid.objects.filter(
        order_item__order__till_session=session,
    )
    void_amount = sum(
        (
            row["quantity"] * row["unit_price"]
            for row in restaurant_voids.values("quantity", "unit_price")
        ),
        Decimal("0"),
    )
    void_count = restaurant_voids.count()
    transfers = []
    from restaurant.models import AuditLog

    for audit in AuditLog.objects.filter(
        branch=session.branch,
        action="ORDERS_TRANSFERRED",
        entity_type="restaurant_order",
    ).filter(
        Q(before__till_session_id=session.pk)
        | Q(after__till_session_id=session.pk)
    ).order_by("created_at", "pk"):
        transfers.append({
            "order_id": audit.entity_id,
            "from_cashier": audit.before.get("cashier", ""),
            "to_cashier": audit.after.get("cashier", ""),
            "direction": (
                "in" if audit.after.get("till_session_id") == session.pk
                else "out"
            ),
            "at": audit.created_at.isoformat(),
        })

    timestamps = list(
        invoices.values_list("created_at", flat=True)
    )
    timestamps.extend(
        RestaurantPayment.objects.filter(
            till_session=session,
        ).values_list("created_at", flat=True)
    )
    timestamps.extend(
        session.operations.values_list("created_at", flat=True)
    )
    timestamps.extend(
        session.cash_movements.values_list("created_at", flat=True)
    )
    timestamps.extend(
        (item.created_at for item in sales_returns)
    )
    timestamps.extend(
        (item.created_at for item in restaurant_returns)
    )
    timestamps = [stamp for stamp in timestamps if stamp is not None]
    timestamp_bounds = {
        "first_transaction_at": (
            timezone.localtime(min(timestamps)).isoformat() if timestamps else ""
        ),
        "last_transaction_at": (
            timezone.localtime(max(timestamps)).isoformat() if timestamps else ""
        ),
    }

    ledger = till_session_totals(session)
    variance = session.variance if session.status == "CLOSED" else None
    variance_label = (
        "SHORTAGE" if variance is not None and variance < 0
        else "OVERAGE" if variance is not None and variance > 0
        else "BALANCED" if variance is not None
        else ""
    )
    return {
        "id": session.pk,
        "cashbox": session.cashbox.name,
        "opened_by": (
            session.opened_by.get_username() if session.opened_by else "Deleted user"
        ),
        "opened_at": session.opened_at.isoformat() if session.opened_at else "",
        "closed_at": session.closed_at.isoformat() if session.closed_at else "",
        "business_date": session.business_date.isoformat(),
        "opening_amount": str(session.opening_amount),
        "sales_by_method": [
            {"method": method, "amount": str(values["amount"]), "count": values["count"]}
            for method, values in sorted(payment_by_method.items())
        ],
        "orders_count": (
            restaurant_orders.filter(
                financial_status=RestaurantOrder.FinancialStatus.PAID,
            ).exclude(
                status__in=(
                    RestaurantOrder.Status.CANCELLED,
                    RestaurantOrder.Status.VOIDED,
                ),
            ).count()
            + invoices.filter(
                restaurant_order__isnull=True,
                payment_status="paid",
            ).count()
        ),
        "payment_methods_total": str(sum(
            (values["amount"] for values in payment_by_method.values()),
            Decimal("0"),
        )),
        "refunds_by_method": [
            {
                "method": method,
                "amount": str(values["amount"]),
                "count": values["count"],
                "reasons": sorted(set(values["reasons"])),
            }
            for method, values in sorted(refunds_by_method.items())
        ],
        "gross_sales": str(financial_figures["gross_sales"]),
        "discounts": str(financial_figures["discounts"]),
        "comp_amount": str(financial_figures["comps"]),
        "comp_count": len(comp_items),
        "net_sales": str(financial_figures["net_sales"]),
        "service_total": str(financial_figures["service"]),
        "tax_total": str(financial_figures["taxes"]),
        "return_net": str(financial_figures["return_net"]),
        "return_service": str(financial_figures["return_service"]),
        "return_tax": str(financial_figures["return_taxes"]),
        "net_sales_with_tax": str(financial_figures["total_with_tax"]),
        "net_payments": str(financial_figures["net_payments"]),
        "return_amount": str(sum(
            (values["amount"] for values in refunds_by_method.values()),
            Decimal("0"),
        )),
        "return_count": sum(row["count"] for row in refunds_by_method.values()),
        "void_amount": str(void_amount),
        "void_count": void_count,
        "cash_sales": str(ledger["cash_sales"]),
        "cash_returns": str(ledger["cash_returns"]),
        "pay_ins": str(ledger["pay_ins"]),
        "pay_outs": str(ledger["pay_outs"]),
        "cash_drops": str(ledger["cash_drops"]),
        "expected_amount": str(
            session.expected_amount
            if session.status == "CLOSED" and session.expected_amount is not None
            else ledger["expected_amount"]
        ),
        "closing_amount": (
            str(session.closing_amount)
            if session.closing_amount is not None else ""
        ),
        "variance": str(variance) if variance is not None else "",
        "variance_label": variance_label,
        "transfers": transfers,
        **timestamp_bounds,
    }


def _till_report_local_time(value):
    if not value:
        return ""
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return timezone.localtime(parsed).strftime("%d %b %Y %H:%M")


def _till_report_display_name(user):
    if user is None:
        return "Deleted user"
    return user.get_full_name().strip() or user.get_username()


def build_till_closing_report_data(session):
    from reports.services import money

    report = till_report_data(session)
    money_fields = (
        "opening_amount",
        "sales_by_method",
        "payment_methods_total",
        "refunds_by_method",
        "gross_sales",
        "discounts",
        "comp_amount",
        "net_sales",
        "service_total",
        "tax_total",
        "return_net",
        "return_service",
        "return_tax",
        "net_sales_with_tax",
        "net_payments",
        "return_amount",
        "void_amount",
        "cash_sales",
        "cash_returns",
        "pay_ins",
        "pay_outs",
        "cash_drops",
        "expected_amount",
        "closing_amount",
        "variance",
    )
    for key in money_fields:
        if key in {"sales_by_method", "refunds_by_method"}:
            for row in report[key]:
                row["amount"] = format(money(row["amount"]), ".2f")
                row["amount_display"] = format(money(row["amount"]), ",.2f")
            continue
        amount = money(report.get(key) or 0)
        report[key] = format(amount, ".2f")
        report[f"{key}_display"] = format(amount, ",.2f")

    discount_amount = money(report["discounts"])
    report["discounts_display"] = format(-discount_amount, ",.2f")
    variance = money(report["variance"])
    report["variance_label"] = (
        "SHORT" if variance < 0
        else "OVER" if variance > 0
        else "BALANCED"
    )
    report["variance_display"] = (
        f"+{format(variance, ',.2f')}" if variance > 0
        else format(variance, ",.2f")
    )
    for key in ("opened_at", "closed_at", "first_transaction_at", "last_transaction_at"):
        report[key] = _till_report_local_time(report[key])
    for transfer in report["transfers"]:
        transfer["at"] = _till_report_local_time(transfer["at"])

    operation_labels = {
        "PAY_IN": "Pay-in",
        "PAY_OUT": "Pay-out",
        "CASH_DROP": "Cash drop",
    }
    report["cash_operations"] = [
        {
            "type": operation_labels[operation.operation_type],
            "at": _till_report_local_time(operation.created_at),
            "amount": format(money(operation.amount), ".2f"),
            "amount_display": format(money(operation.amount), ",.2f"),
            "reason": operation.notes or "—",
            "user": _till_report_display_name(operation.created_by),
        }
        for operation in session.operations.select_related(
            "created_by",
        ).filter(
            operation_type__in=operation_labels,
        ).order_by(
            "created_at",
            "pk",
        )
    ]

    setting = SystemSetting.objects.filter(
        company_id=session.branch.company_id,
    ).order_by("pk").first()
    report.update({
        "report_id": session.pk,
        "report_number": str(session.pk),
        "till_id": session.pk,
        "company_name": (
            setting.company_name if setting else session.branch.company.name
        ),
        "currency": setting.currency if setting else "EGP",
        "branch_name": session.branch_name,
        "branch_reference": session.branch_reference,
        "cashier_name": _till_report_display_name(session.opened_by),
        "closed_by_name": _till_report_display_name(session.closed_by),
        "business_date_display": session.business_date.strftime("%d %b %Y"),
        "opening_cash": report["opening_amount"],
        "opening_cash_display": report["opening_amount_display"],
        "counted_cash": report["closing_amount"],
        "counted_cash_display": report["closing_amount_display"],
        "total_with_tax": report["net_sales_with_tax"],
        "total_with_tax_display": report["net_sales_with_tax_display"],
    })
    return report


def _end_of_day_local_datetime(value):
    if not value:
        return None
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return timezone.localtime(parsed)


def _end_of_day_money(value):
    from reports.services import money

    return money(value)


def _end_of_day_money_display(value):
    return f"{_end_of_day_money(value):,.2f}"


def _end_of_day_negative_display(value):
    amount = _end_of_day_money(value)
    return _end_of_day_money_display(-amount if amount else amount)


def _end_of_day_variance_display(value):
    variance = _end_of_day_money(value)
    if variance > 0:
        return gettext("OVER") + " +" + _end_of_day_money_display(variance)
    if variance < 0:
        return gettext("SHORT") + " -" + _end_of_day_money_display(abs(variance))
    return gettext("BALANCED") + " 0.00"


def build_end_of_day_report_data(record, *, can_view_till_variance=True):
    from django.contrib.auth import get_user_model

    from reports.services import canonical_financial_figures

    summary = record.summary or {}
    totals = summary.get("totals") or {}
    snapshot_tills = summary.get("tills") or []
    first_transaction_at = _end_of_day_local_datetime(
        summary.get("first_transaction_at"),
    )
    last_transaction_at = _end_of_day_local_datetime(
        summary.get("last_transaction_at"),
    )
    stored_business_date = summary.get("business_date")
    if stored_business_date:
        if isinstance(stored_business_date, datetime):
            business_date = stored_business_date.date()
        elif isinstance(stored_business_date, date):
            business_date = stored_business_date
        else:
            business_date = date.fromisoformat(stored_business_date)
    elif first_transaction_at is not None:
        business_date = first_transaction_at.date()
    else:
        business_date = record.business_date

    report = {
        "has_consolidated_totals": bool(totals),
        "business_date": business_date,
        "period_start": first_transaction_at,
        "period_end": last_transaction_at,
        "report_number": record.pk,
        "branch_name": record.branch_name,
        "branch_reference": record.branch_reference,
        "closed_by": (
            record.closed_by.get_full_name().strip()
            or record.closed_by.get_username()
            if record.closed_by
            else summary.get("closed_by") or "—"
        ),
        "closed_at": timezone.localtime(record.closed_at),
        "order_status_counts": {},
        "orders_count": 0,
        "completed_orders_count": 0,
        "average_check": Decimal("0.00"),
        "average_check_display": "0.00",
        "figures": None,
        "formatted_figures": {},
        "payments": [],
        "payment_difference": None,
        "cash_reconciliation": None,
        "exceptions": None,
        "tills": [],
        "top_items": [],
    }
    payments = [
        {
            "method": row["method"],
            "count": row["count"],
            "amount": _end_of_day_money(row["amount"]),
            "amount_display": _end_of_day_money_display(row["amount"]),
        }
        for row in summary.get("sales_by_method", [])
    ]
    top_items = []
    for item in summary.get("item_sales", []):
        amount = canonical_financial_figures(
            gross_sales=item["amount"],
            return_net=item["return_amount"],
        )["net_sales"]
        top_items.append({
            "product": item["product"],
            "quantity": item["net_quantity"],
            "net_amount": amount,
            "net_amount_display": _end_of_day_money_display(amount),
        })
    top_items.sort(
        key=lambda item: (-item["net_amount"], item["product"].casefold()),
    )
    username_values = {
        till.get("opened_by")
        for till in snapshot_tills
        if till.get("opened_by")
    }
    user_names = {
        user.get_username(): (
            user.get_full_name().strip() or user.get_username()
        )
        for user in get_user_model().objects.filter(
            username__in=username_values,
        )
    }
    till_rows = []
    for till in snapshot_tills:
        opened_by = till.get("opened_by") or "Deleted user"
        row = {
            "id": till["id"],
            "label": f"#{till['id']} {user_names.get(opened_by, opened_by)}",
            "opened_at": _end_of_day_local_datetime(till.get("opened_at")),
            "closed_at": _end_of_day_local_datetime(till.get("closed_at")),
            "opening_display": _end_of_day_money_display(
                till.get("opening_amount"),
            ),
            "net_sales_display": _end_of_day_money_display(
                till.get("net_sales"),
            ),
            "cash_sales_display": _end_of_day_money_display(
                till.get("cash_sales"),
            ),
            "refunds_display": _end_of_day_money_display(
                till.get("cash_returns"),
            ),
            "pay_ins_display": _end_of_day_money_display(
                till.get("pay_ins"),
            ),
            "pay_outs_display": _end_of_day_money_display(
                till.get("pay_outs"),
            ),
            "cash_drops_display": _end_of_day_money_display(
                till.get("cash_drops"),
            ),
        }
        if can_view_till_variance:
            if till.get("expected_amount") is not None:
                row["expected_display"] = _end_of_day_money_display(
                    till["expected_amount"],
                )
            if till.get("closing_amount") is not None:
                row["counted_display"] = _end_of_day_money_display(
                    till["closing_amount"],
                )
            if till.get("variance") is not None:
                row["variance_display"] = _end_of_day_variance_display(
                    till["variance"],
                )
        till_rows.append(row)
    report["payments"] = payments
    report["top_items"] = top_items[:10]
    report["tills"] = till_rows
    if not totals:
        return report

    order_status_counts = totals.get("order_status_counts") or {}
    orders_count = sum(int(count) for count in order_status_counts.values())
    completed_orders_count = int(
        order_status_counts.get("completed", 0),
    )
    return_net = sum(
        (_end_of_day_money(till.get("return_net")) for till in snapshot_tills),
        Decimal("0.00"),
    )
    return_service = sum(
        (
            _end_of_day_money(till.get("return_service"))
            for till in snapshot_tills
        ),
        Decimal("0.00"),
    )
    return_taxes = sum(
        (
            _end_of_day_money(till.get("return_tax"))
            for till in snapshot_tills
        ),
        Decimal("0.00"),
    )
    payment_inflows = sum(
        (
            _end_of_day_money(row.get("amount"))
            for row in summary.get("sales_by_method", [])
        ),
        Decimal("0.00"),
    )
    figures = canonical_financial_figures(
        gross_sales=totals["gross_sales"],
        discounts=totals["discounts"],
        comps=totals["comps"],
        return_net=return_net,
        service=_end_of_day_money(totals["service"]) + return_service,
        return_service=return_service,
        taxes=_end_of_day_money(totals["tax"]) + return_taxes,
        return_taxes=return_taxes,
        payment_inflows=payment_inflows,
        refunds=totals["refunds"],
    )
    formatted_figures = {
        key: _end_of_day_money_display(value)
        for key, value in figures.items()
    }
    formatted_figures["discounts_negative"] = _end_of_day_negative_display(
        figures["discounts"],
    )
    formatted_figures["comps_negative"] = _end_of_day_negative_display(
        figures["comps"],
    )
    formatted_figures["return_net_negative"] = _end_of_day_negative_display(
        figures["return_net"],
    )
    average_check = (
        _end_of_day_money(
            figures["net_sales"] / completed_orders_count,
        )
        if completed_orders_count
        else Decimal("0.00")
    )
    payment_difference = _end_of_day_money(
        figures["total_with_tax"] - figures["net_payments"],
    )
    if payment_difference:
        payment_difference_data = {
            "label": (
                "Unpaid / open"
                if payment_difference > 0
                else "Overpaid / other"
            ),
            "amount": payment_difference,
            "amount_display": _end_of_day_money_display(payment_difference),
        }
    else:
        payment_difference_data = None

    def till_total(key):
        return sum(
            (
                _end_of_day_money(till.get(key))
                for till in snapshot_tills
            ),
            Decimal("0.00"),
        )

    expected_cash = _end_of_day_money(totals["expected_cash"])
    counted_cash = _end_of_day_money(totals["actual_cash"])
    variance = _end_of_day_money(totals["net_variance"])
    cash_reconciliation = {
        "opening_cash": till_total("opening_amount"),
        "cash_sales": till_total("cash_sales"),
        "cash_refunds": till_total("cash_returns"),
        "pay_ins": till_total("pay_ins"),
        "pay_outs": till_total("pay_outs"),
        "cash_drops": till_total("cash_drops"),
        "expected_cash": expected_cash,
        "lines": [
            {
                "label": "Opening cash",
                "amount_display": _end_of_day_money_display(
                    till_total("opening_amount"),
                ),
            },
            {
                "label": "+ Cash sales",
                "amount_display": _end_of_day_money_display(
                    till_total("cash_sales"),
                ),
            },
            {
                "label": "- Cash refunds",
                "amount_display": _end_of_day_money_display(
                    -till_total("cash_returns"),
                ),
            },
            {
                "label": "+ Pay-in",
                "amount_display": _end_of_day_money_display(
                    till_total("pay_ins"),
                ),
            },
            {
                "label": "- Pay-out",
                "amount_display": _end_of_day_money_display(
                    -till_total("pay_outs"),
                ),
            },
            {
                "label": "- Cash drop",
                "amount_display": _end_of_day_money_display(
                    -till_total("cash_drops"),
                ),
            },
            {
                "label": "EXPECTED",
                "amount_display": _end_of_day_money_display(expected_cash),
                "total": True,
            },
        ],
    }
    if can_view_till_variance:
        variance_display = _end_of_day_variance_display(variance)
        cash_reconciliation.update({
            "counted_cash": counted_cash,
            "variance": variance,
            "variance_label": variance_display.split(" ", 1)[0],
            "variance_display": variance_display,
        })
        cash_reconciliation["lines"].extend((
            {
                "label": "COUNTED",
                "amount_display": _end_of_day_money_display(counted_cash),
                "total": True,
            },
            {
                "label": "Variance",
                "amount_display": variance_display,
                "total": True,
            },
        ))

    void_amount = _end_of_day_money(totals["voids"])
    refund_amount = _end_of_day_money(totals["refunds"])
    comp_amount = _end_of_day_money(totals["comps"])
    expenses = _end_of_day_money(summary.get("expenses"))

    report.update({
        "order_status_counts": order_status_counts,
        "orders_count": orders_count,
        "completed_orders_count": completed_orders_count,
        "average_check": average_check,
        "average_check_display": _end_of_day_money_display(average_check),
        "figures": figures,
        "formatted_figures": formatted_figures,
        "payments": payments,
        "payment_difference": payment_difference_data,
        "cash_reconciliation": cash_reconciliation,
        "exceptions": {
            "void_count": totals["void_count"],
            "voids_label": gettext("Voids (%(count)s)") % {
                "count": totals["void_count"],
            },
            "void_amount": void_amount,
            "void_amount_display": _end_of_day_money_display(void_amount),
            "refund_count": totals["refund_count"],
            "refunds_label": gettext("Refunds (%(count)s)") % {
                "count": totals["refund_count"],
            },
            "refund_amount": refund_amount,
            "refund_amount_display": _end_of_day_money_display(refund_amount),
            "comp_count": totals["comp_count"],
            "comps_label": gettext("Comps (%(count)s)") % {
                "count": totals["comp_count"],
            },
            "comp_amount": comp_amount,
            "comp_amount_display": _end_of_day_money_display(comp_amount),
            "expenses": expenses,
            "expenses_display": _end_of_day_money_display(expenses),
        },
        "tills": till_rows,
        "top_items": top_items[:10],
    })
    return report


def pending_invoices_for_business_day(business_date, branch_reference):
    branch_invoices = Q(till_session__isnull=True) | Q(
        till_session__business_date=business_date,
        till_session__branch_reference=branch_reference,
    )
    return (
        SalesInvoice.objects
        .filter(
            Q(invoice_date__date=business_date)
            | Q(
                till_session__business_date=business_date,
                till_session__branch_reference=branch_reference,
            )
        )
        .filter(branch_invoices)
        .filter(is_cancelled=False)
        .filter(Q(is_posted=False) | ~Q(payment_status="paid"))
        .select_related("customer")
        .order_by("invoice_date", "pk")
    )


def business_day_is_closed(business_date=None, branch_reference=None):
    business_date = business_date or timezone.localdate()
    settings = SystemSetting.objects.first()
    if branch_reference is None:
        _, branch_reference = active_branch_identity(
            settings.branch_name if settings else "Main Branch",
            settings.branch_reference if settings else "MAIN",
        )
    if branch_reference is None:
        return False
    return EndOfDay.objects.filter(
        business_date=business_date,
        branch_reference=branch_reference,
    ).exists()


def business_day_is_open(business_date=None, branch_reference=None):
    explicit_business_date = business_date is not None
    settings = SystemSetting.objects.first()
    if branch_reference is None:
        _, branch_reference = active_branch_identity(
            settings.branch_name if settings else "Main Branch",
            settings.branch_reference if settings else "MAIN",
        )
    if branch_reference is None:
        return False
    days = OpenOfDay.objects.filter(
        business_date=business_date,
        branch_reference=branch_reference,
        status="OPEN",
    ) if explicit_business_date else OpenOfDay.objects.filter(
        branch_reference=branch_reference,
        status="OPEN",
    )
    return days.exists()


def current_business_day(branch_reference, *, for_update=False):
    days = OpenOfDay.objects.filter(
        branch_reference=branch_reference,
        status="OPEN",
    )
    if for_update:
        days = days.select_for_update()
    return days.order_by("-business_date", "-pk").first()


def open_business_day(*, branch, actor):
    Branch.objects.select_for_update().get(pk=branch.pk)
    open_day = current_business_day(branch.code, for_update=True)
    if open_day is not None:
        return open_day, False

    ready_day = (
        OpenOfDay.objects.select_for_update()
        .filter(branch=branch, status="READY")
        .first()
    )
    if ready_day is not None:
        ready_day.status = "OPEN"
        ready_day.business_date = next_business_date(branch)
        ready_day.branch_name = branch.name
        ready_day.branch_reference = branch.code
        ready_day.opened_by = actor
        ready_day.opened_at = timezone.now()
        ready_day.save(update_fields=(
            "status",
            "business_date",
            "branch_name",
            "branch_reference",
            "opened_by",
            "opened_at",
        ))
        return ready_day, True

    today = next_business_date(branch)
    if EndOfDay.objects.filter(
        branch=branch,
        business_date=today,
    ).exists():
        raise EndOfDayError("The business day is closed and no next day is ready.")

    open_day = OpenOfDay.objects.create(
        branch=branch,
        business_date=today,
        status="OPEN",
        branch_name=branch.name,
        branch_reference=branch.code,
        opened_by=actor,
    )
    return open_day, True


def next_business_date(branch):
    today = timezone.localdate()
    latest_closed_date = EndOfDay.objects.filter(
        branch=branch,
    ).aggregate(business_date=Max("business_date"))["business_date"]
    if latest_closed_date is not None:
        today = max(today, latest_closed_date + timedelta(days=1))
    return today


@transaction.atomic
def open_till(*, branch, cashier, opening_amount):
    from accounts.permissions import has_authority

    if not has_authority(cashier, "pos.open_till"):
        raise EndOfDayError("You do not have permission to open a till.")
    Branch.objects.select_for_update().get(pk=branch.pk)
    get_user_model().objects.select_for_update().get(pk=cashier.pk)
    if TillSession.objects.select_for_update().filter(
        opened_by=cashier,
        status="OPEN",
    ).exists():
        raise EndOfDayError("You already have an open till.")

    business_day, day_opened = open_business_day(
        branch=branch,
        actor=cashier,
    )
    cashbox = CashBox.objects.filter(
        branch=branch,
        is_active=True,
    ).order_by("pk").first()
    if cashbox is None:
        raise EndOfDayError("No active cash box is available for this branch.")

    try:
        with transaction.atomic():
            till = TillSession.objects.create(
                branch=branch,
                cashbox=cashbox,
                business_date=business_day.business_date,
                branch_name=branch.name,
                branch_reference=branch.code,
                opened_by=cashier,
                opening_amount=opening_amount,
            )
    except IntegrityError as error:
        if TillSession.objects.filter(
            opened_by=cashier,
            status="OPEN",
        ).exists():
            raise EndOfDayError("You already have an open till.") from error
        raise

    if day_opened:
        _record_cycle_audit(
            action="business_day_auto_opened",
            entity_type="business_day",
            entity_id=business_day.pk,
            branch=branch,
            actor=cashier,
            after={
                "status": "OPEN",
                "business_date": business_day.business_date.isoformat(),
                "triggering_till_id": till.pk,
            },
        )
    _record_cycle_audit(
        action="till_opened",
        entity_type="till_session",
        entity_id=till.pk,
        branch=branch,
        actor=cashier,
        after={
            "business_day_id": business_day.pk,
            "business_date": business_day.business_date.isoformat(),
            "opening_amount": str(till.opening_amount),
            "branch_id": str(branch.pk),
        },
    )
    return till


def close_till_session(*, till_session_id, cashier, closing_amount):
    from accounts.permissions import has_authority

    if not has_authority(cashier, "pos.close_till"):
        raise EndOfDayError("You do not have permission to close this till.")
    if (
        not isinstance(closing_amount, Decimal)
        or not closing_amount.is_finite()
        or closing_amount < 0
    ):
        raise EndOfDayError(
            _("Enter a valid, non-negative cash amount."),
        )
    blocking_orders = []
    with transaction.atomic():
        initial_till = TillSession.objects.select_related("branch").get(
            pk=till_session_id,
        )
        Branch.objects.select_for_update().get(pk=initial_till.branch_id)
        OpenOfDay.objects.select_for_update().filter(
            branch=initial_till.branch,
            business_date=initial_till.business_date,
            status="OPEN",
        ).first()
        try:
            till = TillSession.objects.select_for_update().get(
                pk=till_session_id,
                opened_by=cashier,
                branch=initial_till.branch,
                status="OPEN",
            )
        except TillSession.DoesNotExist as error:
            raise EndOfDayError("The till is already closed.") from error

        blocking_orders = list(_open_restaurant_orders_for_till(till))
        if not blocking_orders:
            if not OpenOfDay.objects.filter(
                branch=till.branch,
                business_date=till.business_date,
                status="OPEN",
            ).exists():
                raise EndOfDayError("The business day is not open.")

            totals = till_session_totals(till)
            now = timezone.now()
            till.closing_amount = closing_amount
            till.expected_amount = totals["expected_amount"]
            till.variance = closing_amount - totals["expected_amount"]
            till.closed_by = cashier
            till.closed_at = now
            till.status = "CLOSED"
            till.closing_report = build_till_closing_report_data(till)
            till.save(update_fields=(
                "closing_amount",
                "expected_amount",
                "variance",
                "closed_by",
                "closed_at",
                "status",
                "closing_report",
            ))
            _record_cycle_audit(
                action="till_closed",
                entity_type="till_session",
                entity_id=till.pk,
                branch=till.branch,
                actor=cashier,
                before={
                    "status": "OPEN",
                    "opened_at": till.opened_at.isoformat(),
                },
                after={
                    "status": "CLOSED",
                    "closing_amount": str(closing_amount),
                    "expected_amount": str(totals["expected_amount"]),
                    "variance": str(till.variance),
                    "opened_at": till.opened_at.isoformat(),
                    "closed_at": now.isoformat(),
                },
            )

    if blocking_orders:
        _record_cycle_audit(
            action="till_close_rejected_open_orders",
            entity_type="till_session",
            entity_id=till.pk,
            branch=till.branch,
            actor=cashier,
            details={"blocking_order_count": len(blocking_orders)},
        )
        raise EndOfDayError(
            "Transfer or settle all open orders before closing this till.",
            pending_orders=blocking_orders,
        )
    return till


@transaction.atomic
def transfer_restaurant_order(*, order_id, target_till_id, actor):
    from accounts.permissions import has_authority
    from restaurant.models import RestaurantOrder

    if not has_authority(actor, "pos.transfer_orders"):
        raise EndOfDayError("You do not have permission to transfer orders.")

    initial_order = RestaurantOrder.objects.select_related("branch").get(
        pk=order_id,
    )
    Branch.objects.select_for_update().get(pk=initial_order.branch_id)
    order = RestaurantOrder.objects.select_for_update().get(pk=order_id)
    if (
        order.financial_status != RestaurantOrder.FinancialStatus.OPEN
        or order.sales_invoice_id
        or order.status in (
            RestaurantOrder.Status.CANCELLED,
            RestaurantOrder.Status.VOIDED,
        )
    ):
        raise EndOfDayError("Only an active unpaid order can be transferred.")

    try:
        source_till = TillSession.objects.select_for_update().get(
            pk=order.till_session_id,
            branch=order.branch,
            status="OPEN",
            opened_by=actor,
        )
        target_till = TillSession.objects.select_for_update().get(
            pk=target_till_id,
            branch=order.branch,
            status="OPEN",
        )
    except TillSession.DoesNotExist as error:
        raise EndOfDayError(
            "The source or target cashier does not have an open till."
        ) from error
    if target_till.pk == source_till.pk:
        raise EndOfDayError("Choose another cashier with an open till.")

    before = {
        "till_session_id": source_till.pk,
        "cashier_id": order.created_by_id,
        "cashier": (
            source_till.opened_by.get_username()
            if source_till.opened_by else ""
        ),
    }
    previous_cashier_id = order.created_by_id
    order.till_session = target_till
    order.created_by = target_till.opened_by
    order.save(update_fields=("till_session", "created_by", "updated_at"))
    _record_cycle_audit(
        action="orders_transferred",
        entity_type="restaurant_order",
        entity_id=order.pk,
        branch=order.branch,
        actor=actor,
        before=before,
        after={
            "till_session_id": target_till.pk,
            "cashier_id": target_till.opened_by_id,
            "cashier": target_till.opened_by.get_username(),
        },
        details={
            "order_ids": [order.pk],
            "from_cashier_id": previous_cashier_id,
            "to_cashier_id": target_till.opened_by_id,
            "till_id": target_till.pk,
        },
    )
    return order


class EndOfDayService:
    @staticmethod
    @transaction.atomic
    def close_day(
        *,
        closed_by,
        closing_amounts=None,
        business_date=None,
        zero_till_manager_override=False,
        zero_till_override_reason="",
    ):
        settings = SystemSetting.objects.first()
        branch_name, branch_reference = active_branch_identity(
            settings.branch_name if settings else "Main Branch",
            settings.branch_reference if settings else "MAIN",
        )
        if branch_reference is None:
            raise EndOfDayError("A branch context is required.")

        branches = Branch.objects.select_for_update().filter(
            code=branch_reference,
            is_active=True,
        )
        if has_active_branch_context():
            active_branch = get_active_branch()
            branch = (
                branches.filter(pk=active_branch.pk).first()
                if active_branch is not None
                else None
            )
        else:
            branch = branches.first()
        if branch is None:
            raise EndOfDayError("An active branch context is required.")
        if business_date is None:
            active_day = OpenOfDay.objects.select_for_update().filter(
                branch=branch,
                status="OPEN",
            ).first()
            business_date = (
                active_day.business_date
                if active_day is not None
                else timezone.localdate()
            )
        day = OpenOfDay.objects.select_for_update().filter(
            branch=branch,
            business_date=business_date,
            status="OPEN",
        ).first()
        if day is None:
            raise EndOfDayError("Open the business day before closing it.")

        if EndOfDay.objects.filter(
            branch=branch,
            business_date=business_date,
        ).exists():
            raise EndOfDayError("This business day has already been closed.")

        open_tills = list(
            TillSession.objects.select_for_update()
            .filter(
                branch=branch,
                business_date=business_date,
                status="OPEN",
            )
            .order_by("opened_at", "pk")
        )
        if open_tills:
            raise EndOfDayError(
                "Close every open till before ending the business day.",
                open_tills=open_tills,
            )

        pending_invoices = list(
            pending_invoices_for_business_day(business_date, branch_reference)
        )
        if pending_invoices:
            raise EndOfDayError(
                "The business day cannot be closed while invoices are "
                "unposted or unpaid.",
                pending_invoices=pending_invoices,
            )

        pending_orders = list(
            _open_restaurant_orders_for_day(branch, business_date)
        )
        if pending_orders:
            raise EndOfDayError(
                "Settle or cancel every open order before ending the business day.",
                pending_orders=pending_orders,
            )

        all_sessions = list(
            TillSession.objects.select_for_update()
            .filter(
                branch=branch,
                business_date=business_date,
            )
            .select_related("cashbox")
            .order_by("opened_at", "pk")
        )
        if not isinstance(zero_till_override_reason, str):
            raise EndOfDayError("The zero-till override reason is invalid.")
        zero_till_override_reason = zero_till_override_reason.strip()
        if not all_sessions:
            if (
                not zero_till_manager_override
                or not zero_till_override_reason
            ):
                raise EndOfDayError(
                    "A manager override and reason are required to close "
                    "a business day without tills."
                )
            if (
                closed_by is None
                or not has_authority(closed_by, "pos.end_of_day")
            ):
                raise EndOfDayError(
                    "Only an End-of-Day manager can approve closing a day "
                    "without tills."
                )
        till_summaries = [till_report_data(session) for session in all_sessions]

        session_ids = [session.pk for session in all_sessions]
        from restaurant.models import (
            OrderReturnItem,
            RestaurantOrder,
            RestaurantPayment,
        )

        posted_invoices = SalesInvoice.objects.filter(
            till_session_id__in=session_ids,
            is_posted=True,
            is_cancelled=False,
        )
        sales_returns = SalesReturn.objects.filter(
            till_session_id__in=session_ids,
        )
        pay_outs = (
            TillOperation.objects
            .filter(
                till_session_id__in=session_ids,
                operation_type="PAY_OUT",
            )
            .aggregate(total=Sum("amount"))["total"]
            or Decimal("0")
        )
        sold_items = {
            row["product_id"]: row
            for row in SalesItem.objects.filter(
                invoice__in=posted_invoices,
            ).values(
                "product_id",
                "product__name",
                "product__product_code",
            ).annotate(
                quantity=Sum("qty"),
                amount=Sum("line_total"),
            )
        }
        returned_items = {
            row["sales_item__product_id"]: row
            for row in SalesReturnItem.objects.filter(
                sales_return__in=sales_returns,
            ).values(
                "sales_item__product_id",
            ).annotate(
                quantity=Sum("qty"),
                amount=Sum("line_total"),
            )
        }
        restaurant_orders = RestaurantOrder.objects.filter(
            Q(till_session_id__in=session_ids)
            | Q(sales_invoice__till_session_id__in=session_ids),
        ).distinct()
        for row in OrderReturnItem.objects.filter(
            Q(return_document__till_session_id__in=session_ids)
            | Q(
                return_document__till_session__isnull=True,
                return_document__order__in=restaurant_orders,
            ),
        ).values(
            "order_item__menu_item__product_id",
        ).annotate(
            quantity=Sum("quantity"),
            amount=Sum("refund_amount"),
        ):
            product_id = row["order_item__menu_item__product_id"]
            returned = returned_items.setdefault(
                product_id,
                {"quantity": Decimal("0"), "amount": Decimal("0")},
            )
            returned["quantity"] += row["quantity"] or Decimal("0")
            returned["amount"] += row["amount"] or Decimal("0")
        item_sales = []
        for product_id, row in sold_items.items():
            returned = returned_items.get(product_id, {})
            sold_quantity = row["quantity"] or Decimal("0")
            returned_quantity = returned.get("quantity") or Decimal("0")
            item_sales.append({
                "product": row["product__name"],
                "product_code": row["product__product_code"],
                "sold_quantity": str(sold_quantity),
                "returned_quantity": str(returned_quantity),
                "net_quantity": str(sold_quantity - returned_quantity),
                "amount": str(row["amount"] or Decimal("0")),
                "return_amount": str(returned.get("amount") or Decimal("0")),
            })
        item_sales.sort(
            key=lambda row: Decimal(row["net_quantity"]),
            reverse=True,
        )

        def total_for(key):
            return sum(
                (Decimal(till.get(key) or "0") for till in till_summaries),
                Decimal("0"),
            )

        payment_methods = {}
        refund_methods = {}
        for till in till_summaries:
            for row in till["sales_by_method"]:
                method = row["method"]
                payment_methods.setdefault(
                    method,
                    {"method": method, "amount": Decimal("0"), "count": 0},
                )
                payment_methods[method]["amount"] += Decimal(row["amount"])
                payment_methods[method]["count"] += row["count"]
            for row in till["refunds_by_method"]:
                method = row["method"]
                refund_methods.setdefault(
                    method,
                    {"method": method, "amount": Decimal("0"), "count": 0},
                )
                refund_methods[method]["amount"] += Decimal(row["amount"])
                refund_methods[method]["count"] += row["count"]

        linked_orders = RestaurantOrder.objects.filter(
            branch=branch,
        ).filter(
            Q(till_session_id__in=session_ids)
            | Q(till_session__isnull=True, business_date=business_date)
            | Q(
                till_session__isnull=True,
                business_date__isnull=True,
                created_at__date=business_date,
            )
        )
        order_status_counts = {
            row["status"]: row["count"]
            for row in linked_orders.values("status").annotate(count=Count("pk"))
        }
        after_midnight_invoices = SalesInvoice.objects.filter(
            till_session_id__in=session_ids,
            is_posted=True,
            is_cancelled=False,
        ).exclude(created_at__date=business_date)
        after_midnight_payments = RestaurantPayment.objects.filter(
            till_session_id__in=session_ids,
        ).exclude(created_at__date=business_date)
        all_transaction_stamps = [
            stamp
            for till in till_summaries
            for stamp in (
                till["first_transaction_at"],
                till["last_transaction_at"],
            )
            if stamp
        ]
        summary = {
            "business_date": business_date.isoformat(),
            "branch_name": branch_name,
            "branch_reference": branch_reference,
            "closed_at": timezone.localtime(timezone.now()).isoformat(),
            "closed_by": (
                closed_by.get_username() if closed_by is not None else ""
            ),
            "tills": till_summaries,
            "sales_by_method": [
                {**row, "amount": str(row["amount"])}
                for row in sorted(
                    payment_methods.values(),
                    key=lambda item: item["method"],
                )
            ],
            "return_amount": str(total_for("return_amount")),
            "expenses": str(pay_outs),
            "void_amount": str(total_for("void_amount")),
            "totals": {
                "till_count": len(all_sessions),
                "gross_sales": str(total_for("gross_sales")),
                "discounts": str(total_for("discounts")),
                "refunds": str(total_for("return_amount")),
                "refund_count": sum(till["return_count"] for till in till_summaries),
                "voids": str(total_for("void_amount")),
                "void_count": sum(
                    till["void_count"] for till in till_summaries
                ),
                "comps": str(total_for("comp_amount")),
                "comp_count": sum(till["comp_count"] for till in till_summaries),
                "tax": str(total_for("tax_total")),
                "service": str(total_for("service_total")),
                "net_sales": str(total_for("net_sales")),
                "net_sales_with_tax": str(total_for("net_sales_with_tax")),
                "net_payments": str(total_for("net_payments")),
                "expected_cash": str(total_for("expected_amount")),
                "actual_cash": str(total_for("closing_amount")),
                "pay_ins": str(total_for("pay_ins")),
                "pay_outs": str(total_for("pay_outs")),
                "cash_drops": str(total_for("cash_drops")),
                "shortage": str(sum(
                    (
                        -Decimal(till["variance"])
                        for till in till_summaries
                        if till["variance"]
                        and Decimal(till["variance"]) < 0
                    ),
                    Decimal("0"),
                )),
                "overage": str(sum(
                    (
                        Decimal(till["variance"])
                        for till in till_summaries
                        if till["variance"]
                        and Decimal(till["variance"]) > 0
                    ),
                    Decimal("0"),
                )),
                "net_variance": str(total_for("variance")),
                "sales_by_method": [
                    {**row, "amount": str(row["amount"])}
                    for row in sorted(
                        payment_methods.values(),
                        key=lambda item: item["method"],
                    )
                ],
                "refunds_by_method": [
                    {**row, "amount": str(row["amount"])}
                    for row in sorted(
                        refund_methods.values(),
                        key=lambda item: item["method"],
                    )
                ],
                "order_status_counts": order_status_counts,
            },
            "first_transaction_at": min(all_transaction_stamps) if all_transaction_stamps else "",
            "last_transaction_at": max(all_transaction_stamps) if all_transaction_stamps else "",
            "day_status": "CLOSED",
            "next_day_status": "READY",
            "zero_till_manager_override": {
                "used": not all_sessions,
                "reason": zero_till_override_reason if not all_sessions else "",
            },
            "calendar_date_mismatch": {
                "invoice_count": after_midnight_invoices.count(),
                "invoice_total": str(
                    after_midnight_invoices.aggregate(
                        total=Sum("net_total"),
                    )["total"] or Decimal("0")
                ),
                "payment_count": after_midnight_payments.count(),
                "payment_total": str(
                    after_midnight_payments.aggregate(
                        total=Sum("amount"),
                    )["total"] or Decimal("0")
                ),
            },
            "item_sales": item_sales,
        }
        day.status = "CLOSED"
        day.save(update_fields=("status",))
        record = EndOfDay.objects.create(
            branch=branch,
            business_date=business_date,
            branch_name=branch_name,
            branch_reference=branch_reference,
            closed_by=closed_by,
            summary=summary,
        )
        next_day = OpenOfDay.objects.create(
            branch=branch,
            business_date=None,
            status="READY",
            branch_name=branch_name,
            branch_reference=branch_reference,
        )
        total_variance = sum(
            (session.variance or Decimal("0") for session in all_sessions),
            Decimal("0"),
        )
        _record_cycle_audit(
            action="end_of_day_performed",
            entity_type="business_day",
            entity_id=day.pk,
            branch=branch,
            actor=closed_by,
            after={
                "end_of_day_id": record.pk,
                "business_date": business_date.isoformat(),
                "till_ids": [session.pk for session in all_sessions],
                "total_variance": str(total_variance),
                "zero_till_manager_override": not all_sessions,
            },
        )
        if not all_sessions:
            _record_cycle_audit(
                action="end_of_day_zero_till_override",
                entity_type="business_day",
                entity_id=day.pk,
                branch=branch,
                actor=closed_by,
                reason=zero_till_override_reason,
                before={"till_count": 0},
                after={
                    "end_of_day_id": record.pk,
                    "business_date": business_date.isoformat(),
                    "status": "CLOSED",
                },
            )
        _record_cycle_audit(
            action="next_day_auto_created",
            entity_type="business_day",
            entity_id=next_day.pk,
            branch=branch,
            actor=closed_by,
            after={
                "status": "READY",
                "business_date": None,
            },
        )
        return record


class CashService:

    @staticmethod
    def receipt(
        cashbox,
        amount,
        reference_no="",
        notes="",
        till_session=None,
    ):

        return CashMovement.objects.create(
            cashbox=cashbox,
            movement_type="RECEIPT",
            reference_no=reference_no,
            amount=amount,
            notes=notes,
            till_session=till_session,
        )

    @staticmethod
    def payment(
        cashbox,
        amount,
        reference_no="",
        notes="",
        till_session=None,
    ):

        return CashMovement.objects.create(
            cashbox=cashbox,
            movement_type="PAYMENT",
            reference_no=reference_no,
            amount=amount,
            notes=notes,
            till_session=till_session,
        )

    @staticmethod
    def get_default_cashbox():

        return CashBox.objects.filter(is_active=True).first()