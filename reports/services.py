"""Shared report calculations and the R1 created-at date basis."""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.db.models import (
    Case,
    Count,
    DateTimeField,
    DecimalField,
    Exists,
    F,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce, ExtractHour
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.translation import gettext

from finance.models import TillOperation, TillSession
from inventory.models import InventoryMovement, InventoryValuation
from products.category_filters import product_matches_category
from products.models import Product
from restaurant.models import (
    AuditLog,
    KitchenTicketItem,
    OrderReturn,
    OrderReturnItem,
    RestaurantDocumentPrint,
    RestaurantOrder,
    RestaurantOrderItem,
    RestaurantOrderItemVoid,
    RestaurantPayment,
    RestaurantPaymentTender,
    RestaurantVoidReason,
)
from sales.models import (
    SalesInvoice,
    SalesItem,
    SalesReturn,
    SalesReturnItem,
    SalesVoidItem,
)


ZERO = Decimal("0.00")
CAIRO_TIMEZONE = ZoneInfo("Africa/Cairo")


def resolve_report_period(params, *, business_date):
    """Resolve a shareable report preset to an inclusive business-date range."""
    period = (params.get("preset") or params.get("period") or "").strip()
    date_from_value = (params.get("date_from") or "").strip()
    date_to_value = (params.get("date_to") or "").strip()
    errors = []

    if not period:
        period = "custom" if date_from_value or date_to_value else "this_month"

    if period == "today":
        date_from = date_to = business_date
    elif period == "yesterday":
        date_from = date_to = business_date - timedelta(days=1)
    elif period == "last_7_days":
        date_from = business_date - timedelta(days=6)
        date_to = business_date
    elif period == "this_week":
        date_from = business_date - timedelta(
            days=(business_date.weekday() - 5) % 7
        )
        date_to = business_date
    elif period == "this_month":
        date_from = business_date.replace(day=1)
        date_to = business_date
    elif period == "last_month":
        date_to = business_date.replace(day=1) - timedelta(days=1)
        date_from = date_to.replace(day=1)
    elif period == "custom":
        date_from = parse_date(date_from_value) if date_from_value else None
        date_to = parse_date(date_to_value) if date_to_value else None
        if date_from_value and date_from is None:
            errors.append("The start date is invalid.")
        if date_to_value and date_to is None:
            errors.append("The end date is invalid.")
        if date_from and date_to and date_from > date_to:
            errors.append("The start date must not be after the end date.")
    else:
        date_from = date_to = None
        errors.append("The selected period is invalid.")

    if period != "custom" and not errors:
        date_from_value = date_from.isoformat()
        date_to_value = date_to.isoformat()

    return {
        "date_from": date_from,
        "date_to": date_to,
        "date_from_value": date_from_value if period == "custom" else (
            date_from.isoformat() if date_from else ""
        ),
        "date_to_value": date_to_value if period == "custom" else (
            date_to.isoformat() if date_to else ""
        ),
        "period": period,
        "preset": period,
        "valid": not errors,
        "active": period != "this_month"
        or bool(date_from_value or date_to_value),
        "errors": errors,
    }


def money(value):
    return Decimal(value or 0).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )


def display_decimal(value, places):
    quantum = Decimal("1").scaleb(-places)
    return Decimal(value or 0).quantize(
        quantum,
        rounding=ROUND_HALF_UP,
    )


def canonical_financial_figures(
    *,
    gross_sales=ZERO,
    discounts=ZERO,
    comps=ZERO,
    return_net=ZERO,
    service=ZERO,
    return_service=ZERO,
    taxes=ZERO,
    return_taxes=ZERO,
    payment_inflows=ZERO,
    refunds=ZERO,
):
    """Calculate reconciled sales, tax, service, and payment figures."""
    gross_sales = money(gross_sales)
    discounts = money(discounts)
    comps = money(comps)
    return_net = money(return_net)
    net_sales_before_returns = money(gross_sales - discounts - comps)
    net_sales = money(net_sales_before_returns - return_net)
    net_service = money(money(service) - money(return_service))
    net_taxes = money(money(taxes) - money(return_taxes))
    net_payments = money(money(payment_inflows) - money(refunds))
    return {
        "gross_sales": gross_sales,
        "discounts": discounts,
        "comps": comps,
        "return_net": return_net,
        "net_sales_before_returns": net_sales_before_returns,
        "net_sales": net_sales,
        "service": net_service,
        "taxes": net_taxes,
        "total_with_tax": money(net_sales + net_service + net_taxes),
        "payment_inflows": money(payment_inflows),
        "refunds": money(refunds),
        "net_payments": net_payments,
        "return_service": money(return_service),
        "return_taxes": money(return_taxes),
    }


def filter_report_dates(queryset, field, date_filters):
    """Apply R1 calendar-date bounds to a timestamp field.

    Sales use invoice.created_at; restaurant tenders use payment.created_at;
    returns use their document.created_at; voids use void.created_at.
    """
    if not date_filters["valid"]:
        return queryset.none()
    if date_filters["date_from"]:
        queryset = queryset.filter(
            **{f"{field}__date__gte": date_filters["date_from"]}
        )
    if date_filters["date_to"]:
        queryset = queryset.filter(
            **{f"{field}__date__lte": date_filters["date_to"]}
        )
    return queryset


def filter_business_dates(queryset, till_field, date_filters):
    """Apply inclusive bounds to the canonical till business date."""
    if not date_filters["valid"]:
        return queryset.none()
    queryset = queryset.filter(
        **{f"{till_field}__isnull": False}
    )
    if date_filters["date_from"]:
        queryset = queryset.filter(
            **{f"{till_field}__business_date__gte": date_filters["date_from"]}
        )
    if date_filters["date_to"]:
        queryset = queryset.filter(
            **{f"{till_field}__business_date__lte": date_filters["date_to"]}
        )
    if date_filters.get("weekday"):
        queryset = queryset.filter(
            **{
                f"{till_field}__business_date__iso_week_day": int(
                    date_filters["weekday"]
                )
            }
        )
    return queryset


def filter_report_hours(queryset, field, date_filters):
    """Filter event hours using the Africa/Cairo local clock."""
    hour_from = date_filters.get("hour_from")
    hour_to = date_filters.get("hour_to")
    if not hour_from and not hour_to:
        return queryset
    queryset = queryset.annotate(
        _report_hour=ExtractHour(field, tzinfo=CAIRO_TIMEZONE),
    )
    if hour_from:
        queryset = queryset.filter(_report_hour__gte=int(hour_from))
    if hour_to:
        queryset = queryset.filter(_report_hour__lte=int(hour_to))
    return queryset


def build_daily_trend(amounts_by_date, date_filters, *, metric_label):
    dates = sorted(amounts_by_date)
    if date_filters.get("date_from") and date_filters.get("date_to"):
        dates = []
        current_date = date_filters["date_from"]
        while current_date <= date_filters["date_to"]:
            dates.append(current_date)
            current_date += timedelta(days=1)

    values = [
        (business_date, money(amounts_by_date.get(business_date, ZERO)))
        for business_date in dates
    ]
    max_magnitude = max(
        (abs(amount) for _, amount in values),
        default=ZERO,
    )
    peak_amount = max((amount for _, amount in values), default=ZERO)
    points = [
        {
            "date": business_date,
            "label": business_date.strftime("%d %b"),
            "amount": amount,
            "amount_display": f"{amount:,.2f}",
            "bar_height": (
                max(4, int(abs(amount) * 100 / max_magnitude))
                if max_magnitude and amount
                else 0
            ),
            "is_peak": amount > 0 and amount == peak_amount,
            "is_negative": amount < 0,
        }
        for business_date, amount in values
    ]
    total = sum((amount for _, amount in values), ZERO)
    summary = gettext(
        "%(metric_label)s totals EGP %(total)s across "
        "%(count)s business dates."
    ) % {
        "metric_label": gettext(metric_label),
        "total": f"{money(total):,.2f}",
        "count": len(points),
    }
    return points, summary


def _category_match(product, category_filters):
    return (
        not category_filters["active"]
        or product_matches_category(product, category_filters)
    )


def _return_querysets(
    date_filters,
    legacy_items=None,
    restaurant_items=None,
    *,
    branch_ids=None,
    cashier_id=None,
    product_id=None,
    product_ids=None,
    invoice_ids=None,
):
    invoice_manager = (
        SalesInvoice._base_manager
        if branch_ids is not None
        else SalesInvoice.objects
    )
    restaurant_invoice_ids = invoice_manager.filter(
        restaurant_order__isnull=False,
    ).values_list("pk", flat=True)
    if legacy_items is None:
        legacy_items = (
            (
                SalesReturnItem._base_manager
                if branch_ids is not None
                else SalesReturnItem.objects
            )
            .select_related(
                "sales_return__created_by",
                "sales_return__branch",
                "sales_return__invoice",
                "sales_return__till_session",
                "sales_item__product",
            )
        )
    legacy_items = legacy_items.filter(
        sales_return__invoice__is_posted=True,
        sales_return__invoice__is_cancelled=False,
    ).exclude(sales_return__invoice_id__in=restaurant_invoice_ids)
    if restaurant_items is None:
        restaurant_items = (
            (
                OrderReturnItem._base_manager
                if branch_ids is not None
                else OrderReturnItem.objects
            )
            .select_related(
                "branch",
                "return_document__created_by",
                "return_document__order__sales_invoice",
                "return_document__order",
                "return_document__till_session",
                "order_item__menu_item__product",
            )
        )
    restaurant_items = restaurant_items.filter(
        return_document__order__financial_status="paid",
        return_document__order__sales_invoice__is_posted=True,
        return_document__order__sales_invoice__is_cancelled=False,
    )
    if invoice_ids is not None:
        legacy_items = legacy_items.filter(
            sales_return__invoice_id__in=invoice_ids,
        )
        restaurant_items = restaurant_items.filter(
            return_document__order__sales_invoice_id__in=invoice_ids,
        )
    if branch_ids is not None:
        legacy_items = legacy_items.filter(
            sales_return__branch_id__in=branch_ids,
        )
        restaurant_items = restaurant_items.filter(branch_id__in=branch_ids)
    if cashier_id is not None:
        legacy_items = legacy_items.filter(
            Q(sales_return__created_by_id=cashier_id)
            | Q(sales_return__invoice__till_session__opened_by_id=cashier_id),
        )
        restaurant_items = restaurant_items.filter(
            Q(return_document__created_by_id=cashier_id)
            | Q(return_document__order__created_by_id=cashier_id)
            | Q(return_document__order__till_session__opened_by_id=cashier_id),
        )
    if product_ids is None and product_id is not None:
        product_ids = {product_id}
    if product_ids is not None:
        legacy_items = legacy_items.filter(
            sales_item__product_id__in=product_ids,
        )
        restaurant_items = restaurant_items.filter(
            order_item__menu_item__product_id__in=product_ids,
        )
    return (
        filter_report_hours(
            filter_business_dates(
                legacy_items,
                "sales_return__till_session",
                date_filters,
            ),
            "sales_return__created_at",
            date_filters,
        ),
        filter_report_hours(
            filter_business_dates(
                restaurant_items,
                "return_document__till_session",
                date_filters,
            ),
            "return_document__created_at",
            date_filters,
        ),
    )


def returns_summary(
    date_filters,
    legacy_items=None,
    restaurant_items=None,
    *,
    branch_ids=None,
    cashier_id=None,
    product_id=None,
    product_ids=None,
    invoice_ids=None,
):
    """Return canonical legacy and restaurant return rows and Decimal totals."""
    legacy_items, restaurant_items = _return_querysets(
        date_filters,
        legacy_items,
        restaurant_items,
        branch_ids=branch_ids,
        cashier_id=cashier_id,
        product_id=product_id,
        product_ids=product_ids,
        invoice_ids=invoice_ids,
    )
    rows = []
    documents = {}

    for item in legacy_items:
        sales_return = item.sales_return
        invoice = sales_return.invoice
        sales_item = item.sales_item
        gross = item.qty * sales_item.unit_price
        if invoice.invoice_total:
            returned_discount = money(
                invoice.discount_amount * gross / invoice.invoice_total
            )
            service = money(
                invoice.charge_amount * gross / invoice.invoice_total
            )
            tax = money(
                invoice.vat_amount * gross / invoice.invoice_total
            )
        else:
            returned_discount = service = tax = ZERO
        net = money(gross - returned_discount)
        total = money(item.line_total)
        key = f"sales-return-{sales_return.pk}"
        row = {
            "product": sales_item.product,
            "type": "Return",
            "user": sales_return.created_by,
            "branch": sales_return.branch,
            "time": sales_return.created_at,
            "quantity": item.qty,
            "net": net,
            "service": service,
            "tax": tax,
            "amount": total,
            "return_total": total,
            "operation_key": key,
            "operation_type": "return",
            "source": "legacy",
            "legacy_return": True,
            "order_number": invoice.invoice_no,
            "business_date": sales_return.till_session.business_date,
            "invoice": invoice,
            "sales_return": sales_return,
            "restaurant_order": None,
            "return_method": invoice.payment_type,
            "is_waste": False,
            "disposition": "",
            "waste_total": ZERO,
            "cost": ZERO,
            "reason": "",
        }
        rows.append(row)
        document = documents.setdefault(
            key,
            {
                "key": key,
                "source": "legacy",
                "invoice": invoice,
                "restaurant_order": None,
                "return_method": invoice.payment_type,
                "amount": ZERO,
                "quantity": ZERO,
                "business_date": sales_return.till_session.business_date,
            },
        )
        document["amount"] += total
        document["quantity"] += item.qty

    for item in restaurant_items:
        return_document = item.return_document
        order = return_document.order
        invoice = order.sales_invoice
        net = money(item.subtotal_amount - item.discount_amount)
        service = money(item.service_charge_amount)
        tax = money(item.tax_amount)
        total = money(item.refund_amount)
        key = f"restaurant-return-{return_document.pk}"
        row = {
            "product": item.order_item.menu_item.product,
            "type": "Return",
            "user": return_document.created_by,
            "branch": item.branch,
            "time": return_document.created_at,
            "quantity": item.quantity,
            "net": net,
            "service": service,
            "tax": tax,
            "amount": total,
            "return_total": total,
            "operation_key": key,
            "operation_type": "return",
            "source": "restaurant",
            "restaurant_return": True,
            "order_number": order.order_number,
            "business_date": return_document.till_session.business_date,
            "invoice": invoice,
            "sales_return": None,
            "restaurant_order": order,
            "return_document": return_document,
            "return_method": return_document.refund_method,
            "is_waste": (
                item.disposition == OrderReturnItem.Disposition.WASTE
            ),
            "disposition": item.disposition,
            "waste_total": (
                total
                if item.disposition == OrderReturnItem.Disposition.WASTE
                else ZERO
            ),
            "cost": ZERO,
            "reason": return_document.reason,
            "reason_details": "",
        }
        rows.append(row)
        document = documents.setdefault(
            key,
            {
                "key": key,
                "source": "restaurant",
                "invoice": invoice,
                "restaurant_order": order,
                "return_method": return_document.refund_method,
                "amount": ZERO,
                "quantity": ZERO,
                "business_date": return_document.till_session.business_date,
            },
        )
        document["amount"] += total
        document["quantity"] += item.quantity

    totals = {
        "return_count": len(documents),
        "return_document_count": len(documents),
        "returned_line_count": len(rows),
        "return_quantity": sum(
            (row["quantity"] for row in rows),
            ZERO,
        ),
        "return_net": sum((row["net"] for row in rows), ZERO),
        "return_service": sum((row["service"] for row in rows), ZERO),
        "return_tax": sum((row["tax"] for row in rows), ZERO),
        "return_total": sum((row["return_total"] for row in rows), ZERO),
        "waste_return_quantity": sum(
            (row["quantity"] for row in rows if row["is_waste"]),
            ZERO,
        ),
        "waste_return_net": sum(
            (row["net"] for row in rows if row["is_waste"]),
            ZERO,
        ),
        "waste_return_total": sum(
            (row["return_total"] for row in rows if row["is_waste"]),
            ZERO,
        ),
    }
    return {
        "rows": rows,
        "documents": list(documents.values()),
        "totals": totals,
    }


def _void_querysets(
    date_filters,
    legacy_items=None,
    restaurant_items=None,
    *,
    branch_ids=None,
    cashier_id=None,
):
    if legacy_items is None:
        legacy_items = (
            SalesVoidItem._base_manager
            if branch_ids is not None
            else SalesVoidItem.objects
        ).select_related(
            "created_by",
            "branch",
            "product__category__major_category",
        )
    if restaurant_items is None:
        restaurant_items = (
            RestaurantOrderItemVoid._base_manager
            if branch_ids is not None
            else RestaurantOrderItemVoid.objects
        ).select_related(
            "created_by",
            "branch",
            "order_item__menu_item__product__category__major_category",
            "order_item__order__sales_invoice",
            "order_item__order",
        ).prefetch_related(
            Prefetch(
                "order_item__order__items",
                queryset=RestaurantOrderItem.objects.select_related(
                    "menu_item__product__category__major_category",
                ),
            ),
        )
    if branch_ids is not None:
        legacy_items = legacy_items.filter(branch_id__in=branch_ids)
        restaurant_items = restaurant_items.filter(branch_id__in=branch_ids)
    legacy_items = legacy_items.none()
    if cashier_id is not None:
        legacy_items = legacy_items.filter(created_by_id=cashier_id)
        restaurant_items = restaurant_items.filter(
            Q(created_by_id=cashier_id)
            | Q(order_item__order__created_by_id=cashier_id)
            | Q(order_item__order__till_session__opened_by_id=cashier_id),
        )
    return (
        legacy_items,
        filter_report_hours(
            filter_business_dates(
                restaurant_items,
                "order_item__order__till_session",
                date_filters,
            ),
            "created_at",
            date_filters,
        ),
    )


def voids_summary(
    date_filters,
    legacy_items=None,
    restaurant_items=None,
    *,
    branch_ids=None,
    cashier_id=None,
):
    """Return source-specific void rows valued at net after discount.

    Legacy SalesVoidItem has no invoice/order link, so R1 cannot safely dedupe
    it against a restaurant void by guessing from product, amount, or time.
    """
    legacy_items, restaurant_items = _void_querysets(
        date_filters,
        legacy_items,
        restaurant_items,
        branch_ids=branch_ids,
        cashier_id=cashier_id,
    )
    rows = []
    for item in legacy_items:
        net = money(item.qty * item.unit_price)
        waste_cost_row = (
            InventoryMovement._base_manager
            .filter(
                branch_id=item.branch_id,
                movement_type="WASTE",
                reference_no=str(item.pk),
            )
            .aggregate(total=Sum("total_cost"))
        )
        waste_cost = (
            waste_cost_row["total"]
            if waste_cost_row["total"] is not None
            else None
        )
        rows.append({
            "product": item.product,
            "type": "Void",
            "user": item.created_by,
            "branch": item.branch,
            "time": item.created_at,
            "quantity": item.qty,
            "net": net,
            "amount": net,
            "void_net": net,
            "order_number": "",
            "reason": "",
            "reason_details": "",
            "sent_to_kitchen": False,
            "kitchen_status": "",
            "is_waste": False,
            "operation_key": f"sales-void-{item.pk}",
            "operation_type": "void",
            "source": "legacy",
            "restaurant_void": False,
            "cost": ZERO,
        })

    order_item_totals = {}
    for item in restaurant_items:
        order_item = item.order_item
        order = order_item.order
        invoice = order.sales_invoice
        waste_cost_row = (
            InventoryMovement._base_manager
            .filter(
                branch_id=item.branch_id,
                movement_type="WASTE",
                reference_no=str(item.pk),
            )
            .aggregate(total=Sum("total_cost"))
        )
        waste_cost = (
            waste_cost_row["total"]
            if waste_cost_row["total"] is not None
            else None
        )
        gross = item.quantity * item.unit_price
        if order.pk not in order_item_totals:
            order_item_totals[order.pk] = sum(
                (
                    row.quantity * row.unit_price
                    for row in order.items.all()
                ),
                ZERO,
            )
        order_gross = order_item_totals[order.pk]
        discount = (
            money(invoice.discount_amount * gross / order_gross)
            if invoice and order_gross
            else ZERO
        )
        net = money(gross - discount)
        rows.append({
            "product": order_item.menu_item.product,
            "type": "Void",
            "user": item.created_by,
            "branch": item.branch,
            "time": item.created_at,
            "quantity": item.quantity,
            "net": net,
            "amount": net,
            "void_net": net,
            "order_number": order.order_number,
            "reason": item.reason,
            "reason_details": item.reason_details,
            "sent_to_kitchen": item.sent_to_kitchen,
            "kitchen_status": item.kitchen_status,
            "is_waste": item.is_waste,
            "operation_key": f"restaurant-void-{item.pk}",
            "operation_type": "void",
            "source": "restaurant",
            "restaurant_void": True,
            "cost": waste_cost,
        })

    totals = {
        "void_count": len({row["operation_key"] for row in rows}),
        "voided_item_count": len(rows),
        "void_quantity": sum((row["quantity"] for row in rows), ZERO),
        "void_net": sum((row["void_net"] for row in rows), ZERO),
    }
    return {"rows": rows, "totals": totals}


def _sales_invoice_queryset(date_filters, *, branch_ids=None, cashier_id=None):
    invoices = (
        SalesInvoice._base_manager
        if branch_ids is not None
        else SalesInvoice.objects
    )
    invoices = invoices.filter(
            is_posted=True,
            is_cancelled=False,
            till_session__isnull=False,
        ).filter(
            Q(restaurant_order__isnull=True)
            | Q(restaurant_order__financial_status="paid")
        ).distinct()
    if branch_ids is not None:
        invoices = invoices.filter(branch_id__in=branch_ids)
    if cashier_id is not None:
        invoices = invoices.filter(
            Q(till_session__opened_by_id=cashier_id)
            | Q(restaurant_order__created_by_id=cashier_id)
            | Q(restaurant_order__till_session__opened_by_id=cashier_id)
        )
    if date_filters["valid"]:
        if date_filters["date_from"]:
            invoices = invoices.filter(
                till_session__business_date__gte=date_filters["date_from"]
            )
        if date_filters["date_to"]:
            invoices = invoices.filter(
                till_session__business_date__lte=date_filters["date_to"]
            )
        if date_filters.get("weekday"):
            invoices = invoices.filter(
                till_session__business_date__iso_week_day=int(
                    date_filters["weekday"]
                )
            )
        if date_filters.get("hour_from") or date_filters.get("hour_to"):
            latest_payment = (
                RestaurantPayment._base_manager.filter(
                    order_id=OuterRef("restaurant_order__pk"),
                )
                .order_by("-created_at")
                .values("created_at")[:1]
            )
            settlement_time = Coalesce(
                Subquery(latest_payment, output_field=DateTimeField()),
                F("invoice_date"),
                output_field=DateTimeField(),
            )
            invoices = invoices.annotate(
                _report_settlement_hour=ExtractHour(
                    settlement_time,
                    tzinfo=CAIRO_TIMEZONE,
                ),
            )
            if date_filters.get("hour_from"):
                invoices = invoices.filter(
                    _report_settlement_hour__gte=int(date_filters["hour_from"])
                )
            if date_filters.get("hour_to"):
                invoices = invoices.filter(
                    _report_settlement_hour__lte=int(date_filters["hour_to"])
                )
        if date_filters.get("method"):
            invoices = invoices.annotate(
                _has_restaurant_tenders=Exists(
                    RestaurantPaymentTender._base_manager.filter(
                        payment__order_id=OuterRef("restaurant_order__pk"),
                    )
                ),
            ).filter(
                Q(
                    _has_restaurant_tenders=True,
                    restaurant_order__payments__tenders__payment_type=(
                        date_filters["method"]
                    ),
                )
                | Q(
                    _has_restaurant_tenders=False,
                    payment_type=date_filters["method"],
                )
            ).distinct()
    else:
        invoices = invoices.none()
    return invoices


def discounts_summary(
    date_filters,
    *,
    branch_ids=None,
    cashier_id=None,
):
    """List posted restaurant order discounts and complimentary items."""
    invoices = _sales_invoice_queryset(
        {"date_from": None, "date_to": None, "valid": True},
        branch_ids=branch_ids,
        cashier_id=cashier_id,
    )
    invoices = filter_business_dates(
        invoices,
        "till_session",
        date_filters,
    ).select_related(
        "branch",
        "modified_discount",
        "discount_applied_by",
        "restaurant_order__created_by",
        "restaurant_order__discount_applied_by",
        "restaurant_order__discount_approved_by",
        "restaurant_order__modified_discount",
    ).order_by("invoice_date", "pk")
    invoices = list(invoices)
    if not invoices:
        return {"rows": [], "total": ZERO}

    invoice_orders = {
        invoice.pk: getattr(invoice, "restaurant_order", None)
        for invoice in invoices
    }
    order_ids = [
        order.pk for order in invoice_orders.values() if order is not None
    ]
    item_manager = (
        RestaurantOrderItem._base_manager
        if branch_ids is not None
        else RestaurantOrderItem.objects
    )
    item_discounts = list(
        item_manager.filter(
            order_id__in=order_ids,
            discount_percent__gt=0,
            is_comped=False,
            is_voided=False,
        ).select_related(
            "order",
            "modified_discount",
            "discount_applied_by",
            "discount_approved_by",
        )
    )
    item_discount_totals = defaultdict(lambda: ZERO)
    for item in item_discounts:
        item_discount_totals[item.order_id] += money(
            item.quantity
            * item.unit_price
            * item.discount_percent
            / Decimal("100")
        )
    audit_actors = {}
    for audit in (
        AuditLog._base_manager.filter(
            entity_type__in=("restaurant_order", "sales_invoice"),
            entity_id__in=(
                *order_ids,
                *(invoice.pk for invoice in invoices),
            ),
            action="discount",
        )
        .select_related("actor")
        .order_by("created_at", "pk")
    ):
        audit_actors[(audit.entity_type, audit.entity_id)] = audit.actor

    rows = []
    invoice_by_order = {
        order.pk: invoice
        for invoice in invoices
        if (order := invoice_orders[invoice.pk]) is not None
    }
    for invoice in invoices:
        order = invoice_orders[invoice.pk]
        amount = money(
            invoice.discount_amount
            - item_discount_totals[order.pk if order else None]
        )
        if amount <= ZERO:
            continue
        audit_key = (
            "restaurant_order" if order else "sales_invoice",
            order.pk if order else invoice.pk,
        )
        discount_name = (
            order.discount_name_snapshot
            if order
            else invoice.discount_name_snapshot
        )
        if not discount_name:
            if order and order.modified_discount_id:
                discount_name = order.modified_discount.name_en
            elif invoice.modified_discount_id:
                discount_name = invoice.modified_discount.name_en
            else:
                discount_name = "Legacy discount"
        actor = (
            invoice.discount_applied_by
            or audit_actors.get(audit_key)
            or (
                order.discount_applied_by or order.created_by
                if order
                else None
            )
        )
        rows.append({
            "time": invoice.invoice_date,
            "branch": invoice.branch,
            "order_number": (
                order.order_number if order else invoice.invoice_no
            ),
            "type": discount_name,
            "percentage": invoice.discount_percent,
            "amount": amount,
            "actor": actor,
            "approved_by": order.discount_approved_by if order else None,
        })

    for item in item_discounts:
        invoice = invoice_by_order[item.order_id]
        rows.append({
            "time": invoice.invoice_date,
            "branch": invoice.branch,
            "order_number": item.order.order_number,
            "type": (
                item.discount_name_snapshot
                or (
                    item.modified_discount.name_en
                    if item.modified_discount_id
                    else "Legacy item discount"
                )
            ) + f" - {item.item_name}",
            "percentage": item.discount_percent,
            "amount": money(
                item.quantity
                * item.unit_price
                * item.discount_percent
                / Decimal("100")
            ),
            "actor": item.discount_applied_by or item.order.created_by,
            "approved_by": item.discount_approved_by,
        })

    comp_items = item_manager.filter(
        order_id__in=order_ids,
        is_comped=True,
        is_voided=False,
    ).select_related("order", "comped_by", "comp_approved_by")
    for item in comp_items:
        invoice = invoice_by_order[item.order_id]
        rows.append({
            "time": invoice.invoice_date,
            "branch": invoice.branch,
            "order_number": item.order.order_number,
            "type": (
                f"Complimentary (100%) - {item.comp_reason}"
                if item.comp_reason
                else "Complimentary (100%)"
            ),
            "percentage": Decimal("100.00"),
            "amount": money(
                item.quantity
                * (item.comp_original_unit_price or item.unit_price)
            ),
            "actor": item.comped_by,
            "approved_by": item.comp_approved_by,
        })
    rows.sort(key=lambda row: (row["time"], row["order_number"], row["type"]))
    return {
        "rows": rows,
        "total": sum((row["amount"] for row in rows), ZERO),
    }


def sales_summary(
    date_filters,
    category_filters,
    can_view_costs=False,
    *,
    branch_ids=None,
    cashier_id=None,
    product_id=None,
    product_ids=None,
):
    invoices = list(
        _sales_invoice_queryset(
            date_filters,
            branch_ids=branch_ids,
            cashier_id=cashier_id,
        ).select_related("restaurant_order", "till_session")
    )
    invoice_ids = {invoice.pk for invoice in invoices}
    sales_items = list(
        (
            SalesItem._base_manager
            if branch_ids is not None
            else SalesItem.objects
        ).filter(invoice_id__in=invoice_ids)
        .select_related("product__category__major_category", "invoice")
    )
    invoices_with_items = {item.invoice_id for item in sales_items}
    selected_items = [
        item
        for item in sales_items
        if _category_match(item.product, category_filters)
        and (product_id is None or item.product_id == product_id)
        and (product_ids is None or item.product_id in product_ids)
    ]
    selected_invoice_ids = {item.invoice_id for item in selected_items}
    if not category_filters["active"]:
        selected_invoice_ids.update(invoice_ids - invoices_with_items)
    sale_invoices = [
        invoice for invoice in invoices
        if invoice.pk in selected_invoice_ids
    ]

    sales_by_invoice = defaultdict(lambda: ZERO)
    for item in selected_items:
        sales_by_invoice[item.invoice_id] += money(item.qty * item.unit_price)
    if not category_filters["active"]:
        # Retain posted totals only for legacy invoices with no detail rows.
        for invoice in invoices:
            if invoice.pk in selected_invoice_ids - invoices_with_items:
                sales_by_invoice[invoice.pk] = money(invoice.invoice_total)
    regular_gross = sum(sales_by_invoice.values(), ZERO)

    discounts = ZERO
    charges = ZERO
    taxes = ZERO
    for invoice in sale_invoices:
        selected_gross = sales_by_invoice[invoice.pk]
        if invoice.invoice_total:
            invoice_discount = money(
                invoice.discount_amount
                * selected_gross
                / invoice.invoice_total
            )
            invoice_charge = money(
                invoice.charge_amount
                * selected_gross
                / invoice.invoice_total
            )
            invoice_tax = money(
                invoice.vat_amount
                * selected_gross
                / invoice.invoice_total
            )
            discounts += invoice_discount
            charges += invoice_charge
            taxes += invoice_tax
        else:
            invoice_charge = invoice_tax = ZERO

    comp_items = (
        RestaurantOrderItem._base_manager
        if branch_ids is not None
        else RestaurantOrderItem.objects
    ).filter(
        order__sales_invoice_id__in=invoice_ids,
        is_comped=True,
        is_voided=False,
    ).select_related(
        "order",
        "menu_item__product__category__major_category",
    )
    comp_items = [
        item for item in comp_items
        if _category_match(item.menu_item.product, category_filters)
        and (
            product_id is None
            or item.menu_item.product_id == product_id
        )
        and (
            product_ids is None
            or item.menu_item.product_id in product_ids
        )
    ]
    comp_by_invoice = defaultdict(lambda: ZERO)
    for item in comp_items:
        comp_by_invoice[item.order.sales_invoice_id] += money(
            item.quantity
            * (item.comp_original_unit_price or item.unit_price)
        )
    comp_amount = sum(comp_by_invoice.values(), ZERO)
    gross_sales = regular_gross + comp_amount
    daily_components = defaultdict(
        lambda: {
            "gross_sales": ZERO,
            "discounts": ZERO,
            "comps": ZERO,
            "return_net": ZERO,
        },
    )
    for invoice in invoices:
        daily = daily_components[invoice.till_session.business_date]
        comp = comp_by_invoice.get(invoice.pk, ZERO)
        daily["gross_sales"] += sales_by_invoice[invoice.pk] + comp
        daily["comps"] += comp
    for invoice in sale_invoices:
        if invoice.invoice_total:
            daily_components[invoice.till_session.business_date][
                "discounts"
            ] += money(
                invoice.discount_amount
                * sales_by_invoice[invoice.pk]
                / invoice.invoice_total
            )

    returns = returns_summary(
        date_filters,
        branch_ids=branch_ids,
        cashier_id=cashier_id,
        invoice_ids=invoice_ids if date_filters.get("method") else None,
    )
    return_rows = [
        row for row in returns["rows"]
        if _category_match(row["product"], category_filters)
        and (product_id is None or row["product"].pk == product_id)
    ]
    return_totals = {
        "return_net": sum((row["net"] for row in return_rows), ZERO),
        "return_service": sum((row["service"] for row in return_rows), ZERO),
        "return_tax": sum((row["tax"] for row in return_rows), ZERO),
        "return_total": sum(
            (row["return_total"] for row in return_rows),
            ZERO,
        ),
        "return_quantity": sum(
            (row["quantity"] for row in return_rows),
            ZERO,
        ),
    }
    for row in return_rows:
        daily_components[row["business_date"]]["return_net"] += row["net"]
    daily_amounts = {
        business_date: canonical_financial_figures(
            gross_sales=daily["gross_sales"],
            discounts=daily["discounts"],
            comps=daily["comps"],
            return_net=daily["return_net"],
        )["net_sales"]
        for business_date, daily in daily_components.items()
    }
    daily_trend, daily_trend_summary = build_daily_trend(
        daily_amounts,
        date_filters,
        metric_label="Net sales before service and tax",
    )
    figures = canonical_financial_figures(
        gross_sales=gross_sales,
        discounts=discounts,
        comps=comp_amount,
        return_net=return_totals["return_net"],
        service=charges,
        return_service=return_totals["return_service"],
        taxes=taxes,
        return_taxes=return_totals["return_tax"],
    )
    voids = voids_summary(
        date_filters,
        branch_ids=branch_ids,
        cashier_id=cashier_id,
    )
    void_rows = [
        row for row in voids["rows"]
        if _category_match(row["product"], category_filters)
        and (product_id is None or row["product"].pk == product_id)
    ]
    void_amount = sum((row["void_net"] for row in void_rows), ZERO)
    void_quantity = sum(
        (row["quantity"] for row in void_rows),
        ZERO,
    )

    invoice_keys = {
        (invoice.branch_id, invoice.invoice_no): invoice.pk
        for invoice in sale_invoices
    }
    selected_item_counts = defaultdict(lambda: defaultdict(int))
    for item in selected_items:
        selected_item_counts[item.invoice_id][item.product_id] += 1
    sale_movements = (
        InventoryMovement._base_manager
        .filter(
            movement_type="SALE",
            branch_id__in={branch_id for branch_id, _ in invoice_keys},
            reference_no__in={reference for _, reference in invoice_keys},
        )
        .values("branch_id", "reference_no", "product_id")
        .annotate(
            movement_cost_total=Sum("total_cost"),
            movement_count=Count("pk"),
            costed_count=Count("unit_cost"),
            total_cost_count=Count(
                "pk",
                filter=Q(total_cost__isnull=False),
            ),
        )
    )
    sales_cost_by_invoice_product = defaultdict(
        lambda: [ZERO, 0, 0, 0],
    )
    for row in sale_movements:
        invoice_id = invoice_keys.get((row["branch_id"], row["reference_no"]))
        if invoice_id is not None:
            selected_products = selected_item_counts.get(invoice_id)
            if selected_products and row["product_id"] not in selected_products:
                continue
            costs = sales_cost_by_invoice_product[
                (invoice_id, row["product_id"])
            ]
            costs[0] += row["movement_cost_total"] or ZERO
            costs[1] += row["movement_count"]
            costs[2] += row["costed_count"]
            costs[3] += row["total_cost_count"]

    sales_cost_by_invoice = {}
    for invoice in sale_invoices:
        selected_products = selected_item_counts.get(invoice.pk)
        if selected_products:
            expected_movements = sum(selected_products.values())
            product_costs = [
                sales_cost_by_invoice_product.get(
                    (invoice.pk, product_id),
                    [ZERO, 0, 0, 0],
                )
                for product_id in selected_products
            ]
        else:
            expected_movements = None
            product_costs = [
                costs
                for (invoice_id, _), costs in sales_cost_by_invoice_product.items()
                if invoice_id == invoice.pk
            ]
        sales_cost_by_invoice[invoice.pk] = (
            sum((costs[0] for costs in product_costs), ZERO),
            sum(costs[1] for costs in product_costs),
            sum(costs[2] for costs in product_costs),
            sum(costs[3] for costs in product_costs),
            expected_movements,
        )

    cost_coverage_complete = bool(sale_invoices) and all(
        sales_cost_by_invoice[invoice.pk][1] > 0
        and sales_cost_by_invoice[invoice.pk][1]
        == sales_cost_by_invoice[invoice.pk][2]
        == sales_cost_by_invoice[invoice.pk][3]
        and (
            sales_cost_by_invoice[invoice.pk][4] is None
            or sales_cost_by_invoice[invoice.pk][1]
            == sales_cost_by_invoice[invoice.pk][4]
        )
        for invoice in sale_invoices
    )
    sales_cost = sum(
        (
            sales_cost_by_invoice[invoice.pk][0]
            for invoice in sale_invoices
        ),
        ZERO,
    )

    return_refs = set()
    for row in return_rows:
        if row["is_waste"]:
            continue
        if row["sales_return"] is not None:
            reference = row["sales_return"].return_no
        else:
            reference = row["return_document"].return_number
        return_refs.add((row["branch"].pk, reference))
    return_cost = ZERO
    if return_refs:
        return_cost_rows = (
            InventoryMovement._base_manager
            .filter(
                movement_type="RETURN",
                branch_id__in={branch_id for branch_id, _ in return_refs},
                reference_no__in={reference for _, reference in return_refs},
            )
            .values("branch_id", "reference_no")
            .annotate(total_cost=Sum("total_cost"))
        )
        return_cost = sum(
            (
                row["total_cost"] or ZERO
                for row in return_cost_rows
                if (row["branch_id"], row["reference_no"]) in return_refs
            ),
            ZERO,
        )
    cost = sales_cost - return_cost
    net_after_returns = figures["net_sales"]
    order_count = len(sale_invoices)
    average_order = (
        display_decimal(figures["net_sales"] / order_count, 2)
        if order_count
        else ZERO
    )
    return {
        "gross_sales": figures["gross_sales"],
        "discount_amount": figures["discounts"],
        "comp_amount": figures["comps"],
        "net_sales_before_returns": figures["net_sales_before_returns"],
        "net_sales": figures["net_sales"],
        "charge_amount": figures["service"],
        "taxes": figures["taxes"],
        "net_sales_with_tax": figures["total_with_tax"],
        "net_after_returns": money(net_after_returns),
        "total_after_returns": figures["total_with_tax"],
        "order_count": order_count,
        "average_order": average_order,
        "cost": money(cost) if can_view_costs else None,
        "cost_coverage_complete": cost_coverage_complete,
        "return_net": money(return_totals["return_net"]),
        "return_service": money(return_totals["return_service"]),
        "return_tax": money(return_totals["return_tax"]),
        "return_total": money(return_totals["return_total"]),
        "return_amount": money(return_totals["return_total"]),
        "return_quantity": return_totals["return_quantity"],
        "void_amount": money(void_amount),
        "void_quantity": void_quantity,
        "profit": (
            money(net_after_returns - cost)
            if can_view_costs and cost_coverage_complete
            else None
        ),
        "daily_trend": daily_trend,
        "daily_trend_summary": daily_trend_summary,
    }


def payments_summary(
    date_filters,
    *,
    branch_ids=None,
    cashier_id=None,
    product_id=None,
    product_ids=None,
):
    invoices = _sales_invoice_queryset(
        date_filters,
        branch_ids=branch_ids,
        cashier_id=cashier_id,
    )
    product_ratios = {}
    if product_ids is None and product_id is not None:
        product_ids = {product_id}
    if product_ids is not None:
        invoice_rows = list(invoices.values("pk", "invoice_total"))
        selected_items = (
            SalesItem._base_manager.filter(
                invoice_id__in=[row["pk"] for row in invoice_rows],
                product_id__in=product_ids,
            )
            .values("invoice_id", "qty", "unit_price")
        )
        selected_gross = defaultdict(lambda: ZERO)
        for item in selected_items:
            selected_gross[item["invoice_id"]] += (
                item["qty"] * item["unit_price"]
            )
        for invoice in invoice_rows:
            if invoice["invoice_total"]:
                ratio = min(
                    Decimal("1"),
                    selected_gross[invoice["pk"]] / invoice["invoice_total"],
                )
                if ratio:
                    product_ratios[invoice["pk"]] = ratio
        invoices = invoices.filter(pk__in=product_ratios)
    invoice_methods = dict(
        SalesInvoice._meta.get_field("payment_type").choices
    )
    invoice_manager = (
        SalesInvoice._base_manager
        if branch_ids is not None
        else SalesInvoice.objects
    )
    restaurant_invoice_ids = invoice_manager.filter(
        restaurant_order__isnull=False,
    ).values_list("pk", flat=True)
    restaurant_tender_invoice_ids = invoice_manager.filter(
        restaurant_order__payments__isnull=False,
        restaurant_order__payments__tenders__isnull=False,
    ).values_list("pk", flat=True)
    if branch_ids is not None:
        restaurant_invoice_ids = restaurant_invoice_ids.filter(
            branch_id__in=branch_ids,
        )
        restaurant_tender_invoice_ids = restaurant_tender_invoice_ids.filter(
            branch_id__in=branch_ids,
        )

    sales_by_method = defaultdict(
        lambda: {"amount": ZERO, "order_ids": set()},
    )
    daily_inflows = defaultdict(lambda: ZERO)
    daily_refunds = defaultdict(lambda: ZERO)
    legacy_sales = invoices.exclude(pk__in=restaurant_invoice_ids)
    for row in legacy_sales.values(
        "pk",
        "payment_type",
        "net_total",
        "till_session__business_date",
    ):
        sales = sales_by_method[row["payment_type"]]
        amount = row["net_total"] * product_ratios.get(
            row["pk"],
            Decimal("1"),
        )
        sales["amount"] += amount
        sales["order_ids"].add(("invoice", row["pk"]))
        daily_inflows[row["till_session__business_date"]] += amount

    eligible_tenders = (
        RestaurantPaymentTender._base_manager
        if branch_ids is not None
        else RestaurantPaymentTender.objects
    ).filter(
        payment__order__financial_status="paid",
        payment__order__sales_invoice__is_posted=True,
        payment__order__sales_invoice__is_cancelled=False,
    )
    if branch_ids is not None:
        eligible_tenders = eligible_tenders.filter(branch_id__in=branch_ids)
    if cashier_id is not None:
        eligible_tenders = eligible_tenders.filter(
            Q(payment__recorded_by_id=cashier_id)
            | Q(payment__till_session__opened_by_id=cashier_id)
            | Q(payment__order__created_by_id=cashier_id)
            | Q(payment__order__till_session__opened_by_id=cashier_id)
        )
    if product_ids is not None:
        eligible_tenders = eligible_tenders.filter(
            payment__order__sales_invoice_id__in=product_ratios,
        )
    period_tenders = filter_business_dates(
        eligible_tenders,
        "payment__order__till_session",
        date_filters,
    )
    period_tenders = filter_report_hours(
        period_tenders,
        "payment__created_at",
        date_filters,
    )
    if date_filters.get("method"):
        period_tenders = period_tenders.filter(
            payment_type=date_filters["method"]
        )
    tender_rows = list(
        period_tenders.values(
            "payment_type",
            "payment__order__sales_invoice_id",
            "payment__order_id",
            "payment__order__till_session__business_date",
            "amount",
        )
    )
    tender_amounts_by_method_order = defaultdict(
        lambda: {"amount": ZERO, "order_ids": set()},
    )
    paid_order_ids = set()
    for row in tender_rows:
        invoice_id = row["payment__order__sales_invoice_id"]
        order_id = row["payment__order_id"]
        order_key = ("invoice", invoice_id) if invoice_id else ("order", order_id)
        method = row["payment_type"]
        sales = sales_by_method[method]
        amount = row["amount"] * product_ratios.get(
            invoice_id,
            Decimal("1"),
        )
        sales["amount"] += amount
        sales["order_ids"].add(order_key)
        daily_inflows[
            row["payment__order__till_session__business_date"]
        ] += amount
        tender_amounts_by_method_order[(order_id, method)]["amount"] += amount
        tender_amounts_by_method_order[(order_id, method)]["order_ids"].add(order_key)
        paid_order_ids.add(order_key)

    # Restaurant invoices with no recorded tender retain the legacy invoice method.
    invoice_only_restaurant_sales = invoices.filter(
        restaurant_order__isnull=False,
    ).exclude(pk__in=restaurant_tender_invoice_ids)
    for row in invoice_only_restaurant_sales.values(
        "pk",
        "payment_type",
        "net_total",
        "till_session__business_date",
    ):
        amount = row["net_total"] * product_ratios.get(
            row["pk"],
            Decimal("1"),
        )
        sales_by_method[row["payment_type"]]["amount"] += amount
        sales_by_method[row["payment_type"]]["order_ids"].add(
            ("invoice", row["pk"])
        )
        daily_inflows[row["till_session__business_date"]] += amount

    all_original_tenders = (
        eligible_tenders.values(
            "payment__order_id",
            "payment_type",
        )
        .annotate(amount=Sum("amount"))
    )
    original_methods = defaultdict(dict)
    for row in all_original_tenders:
        original_methods[row["payment__order_id"]][row["payment_type"]] = (
            row["amount"]
        )

    returns = returns_summary(
        date_filters,
        branch_ids=branch_ids,
        cashier_id=cashier_id,
        product_ids=product_ids,
        invoice_ids=(
            invoices.values_list("pk", flat=True)
            if date_filters.get("method")
            else None
        ),
    )
    returns_by_method = defaultdict(
        lambda: {"amount": ZERO, "document_keys": set()},
    )
    for document in returns["documents"]:
        amount = document["amount"]
        if document["source"] == "legacy":
            allocations = {document["return_method"]: amount}
        elif document["return_method"] == "original":
            order_id = document["restaurant_order"].pk
            weights = original_methods.get(order_id, {})
            if not weights:
                fallback_method = document["invoice"].payment_type
                weights = (
                    {fallback_method: Decimal("1")}
                    if fallback_method in invoice_methods
                    and fallback_method != "mixed"
                    else {"unallocated": Decimal("1")}
                )
            weight_total = sum(weights.values(), ZERO)
            allocated = ZERO
            allocations = {}
            ordered_methods = sorted(weights.items())
            for index, (method, weight) in enumerate(ordered_methods):
                share = (
                    money(amount - allocated)
                    if index == len(ordered_methods) - 1
                    else money(amount * weight / weight_total)
                )
                allocated += share
                allocations[method] = share
        else:
            allocations = {document["return_method"]: amount}
        for method, allocation in allocations.items():
            if date_filters.get("method") and method != date_filters["method"]:
                continue
            returns_by_method[method]["amount"] += allocation
            if allocation:
                returns_by_method[method]["document_keys"].add(document["key"])
            daily_refunds[document["business_date"]] += allocation

    methods = set(sales_by_method) | set(returns_by_method)
    rows = []
    for method in sorted(methods):
        sales = sales_by_method[method]
        returns_for_method = returns_by_method[method]
        amount = sales["amount"]
        return_amount = returns_for_method["amount"]
        if amount <= 0 and return_amount <= 0:
            continue
        method_figures = canonical_financial_figures(
            payment_inflows=amount,
            refunds=return_amount,
        )
        rows.append({
            "method": method,
            "name": (
                "Unallocated (missing original tender details)"
                if method == "unallocated"
                else invoice_methods.get(method, method)
            ),
            "amount": money(amount),
            "count": len(sales["order_ids"]),
            "return_amount": money(return_amount),
            "return_count": len(returns_for_method["document_keys"]),
            "net_amount": method_figures["net_payments"],
        })

    financial_sales = sales_summary(
        date_filters,
        {"active": False, "valid": True},
        branch_ids=branch_ids,
        cashier_id=cashier_id,
        product_ids=product_ids,
    )
    selected_return_count = len({
        key
        for return_data in returns_by_method.values()
        for key in return_data["document_keys"]
    })
    daily_amounts = dict(daily_inflows)
    for business_date, refunds in daily_refunds.items():
        daily_amounts.setdefault(business_date, ZERO)
        daily_amounts[business_date] -= refunds
    daily_trend, daily_trend_summary = build_daily_trend(
        daily_amounts,
        date_filters,
        metric_label="Net collections including tax",
    )
    payment_figures = canonical_financial_figures(
        gross_sales=financial_sales["gross_sales"],
        discounts=financial_sales["discount_amount"],
        comps=financial_sales["comp_amount"],
        return_net=financial_sales["return_net"],
        service=financial_sales["charge_amount"]
        + financial_sales["return_service"],
        return_service=financial_sales["return_service"],
        taxes=financial_sales["taxes"] + financial_sales["return_tax"],
        return_taxes=financial_sales["return_tax"],
        payment_inflows=sum((row["amount"] for row in rows), ZERO),
        refunds=sum((row["return_amount"] for row in rows), ZERO),
    )
    totals = {
        "amount": sum((row["amount"] for row in rows), ZERO),
        "count": sum(row["count"] for row in rows),
        "distinct_paid_orders": len(paid_order_ids | {
            order_id
            for sales in sales_by_method.values()
            for order_id in sales["order_ids"]
        }),
        "return_amount": sum(
            (row["return_amount"] for row in rows),
            ZERO,
        ),
        "return_count": selected_return_count,
        "net_amount": payment_figures["net_payments"],
        "gross_sales": payment_figures["gross_sales"],
        "discount_amount": payment_figures["discounts"],
        "comp_amount": payment_figures["comps"],
        "net_sales": payment_figures["net_sales"],
        "service": payment_figures["service"],
        "taxes": payment_figures["taxes"],
        "total_with_tax": payment_figures["total_with_tax"],
    }
    return {
        "rows": rows,
        "totals": totals,
        "daily_trend": daily_trend,
        "daily_trend_summary": daily_trend_summary,
    }


def returns_and_voids_from_querysets(
    *,
    date_filters,
    legacy_returns,
    restaurant_returns,
    legacy_voids,
    restaurant_voids,
    reason_labels,
):
    return_data = returns_summary(
        date_filters,
        legacy_items=legacy_returns,
        restaurant_items=restaurant_returns,
    )
    void_data = voids_summary(
        date_filters,
        legacy_items=legacy_voids,
        restaurant_items=restaurant_voids,
    )
    rows = return_data["rows"] + void_data["rows"]
    for row in rows:
        if row.get("restaurant_void"):
            row["reason"] = reason_labels.get(row["reason"], row["reason"])
    rows.sort(key=lambda row: row["time"], reverse=True)

    return_totals = return_data["totals"]
    void_totals = void_data["totals"]
    totals = {
        **return_totals,
        **void_totals,
        "operation_count": (
            return_totals["return_count"] + void_totals["void_count"]
        ),
        "quantity": (
            return_totals["return_quantity"] + void_totals["void_quantity"]
        ),
    }

    summaries = {}
    for row in rows:
        key = row["user"].pk if row["user"] is not None else None
        summary = summaries.setdefault(
            key,
            {
                "user": row["user"],
                "operation_keys": set(),
                "return_keys": set(),
                "void_keys": set(),
                "return_net": ZERO,
                "return_service": ZERO,
                "return_tax": ZERO,
                "return_total": ZERO,
                "void_net": ZERO,
                "return_quantity": ZERO,
                "waste_return_quantity": ZERO,
                "waste_return_net": ZERO,
                "waste_return_total": ZERO,
                "void_quantity": ZERO,
            },
        )
        summary["operation_keys"].add(row["operation_key"])
        summary[f"{row['operation_type']}_keys"].add(row["operation_key"])
        if row["operation_type"] == "return":
            summary["return_net"] += row["net"]
            summary["return_service"] += row["service"]
            summary["return_tax"] += row["tax"]
            summary["return_total"] += row["return_total"]
            summary["return_quantity"] += row["quantity"]
            if row["is_waste"]:
                summary["waste_return_quantity"] += row["quantity"]
                summary["waste_return_net"] += row["net"]
                summary["waste_return_total"] += row["return_total"]
        else:
            summary["void_net"] += row["void_net"]
            summary["void_quantity"] += row["quantity"]

    cashier_summaries = [
        {
            "user": summary["user"],
            "operation_count": len(summary["operation_keys"]),
            "return_document_count": len(summary["return_keys"]),
            "voided_item_count": len(summary["void_keys"]),
            "return_quantity": summary["return_quantity"],
            "void_quantity": summary["void_quantity"],
            "return_net": summary["return_net"],
            "return_service": summary["return_service"],
            "return_tax": summary["return_tax"],
            "return_total": summary["return_total"],
            "waste_return_quantity": summary["waste_return_quantity"],
            "waste_return_net": summary["waste_return_net"],
            "waste_return_total": summary["waste_return_total"],
            "void_net": summary["void_net"],
        }
        for summary in summaries.values()
    ]
    cashier_summaries.sort(
        key=lambda summary: summary["operation_count"],
        reverse=True,
    )
    return {
        "rows": rows,
        "totals": totals,
        "cashier_summaries": cashier_summaries,
    }


def returns_and_voids_summary(
    *,
    date_filters,
    allowed_branch_ids,
    category_filters,
    reason="",
    cashier_id="",
    invalid_filters=False,
):
    legacy_returns = SalesReturnItem.objects.select_related(
        "sales_return__created_by",
        "sales_return__branch",
        "sales_item__product__category__major_category",
        "sales_item__invoice",
    ).filter(sales_return__branch_id__in=allowed_branch_ids)
    legacy_voids = SalesVoidItem.objects.select_related(
        "created_by",
        "branch",
        "product__category__major_category",
    ).filter(branch_id__in=allowed_branch_ids)
    restaurant_voids = RestaurantOrderItemVoid.objects.select_related(
        "created_by",
        "branch",
        "order_item__menu_item__product__category__major_category",
        "order_item__order__sales_invoice",
        "order_item__order",
    ).prefetch_related(
        Prefetch(
            "order_item__order__items",
            queryset=RestaurantOrderItem.objects.select_related(
                "menu_item__product__category__major_category",
            ),
        ),
    ).filter(branch_id__in=allowed_branch_ids)
    restaurant_returns = OrderReturnItem.objects.select_related(
        "branch",
        "return_document__created_by",
        "return_document__order__sales_invoice",
        "return_document__order",
        "order_item__menu_item__product__category__major_category",
    ).filter(branch_id__in=allowed_branch_ids)

    if category_filters["active"]:
        if not category_filters["valid"]:
            legacy_returns = legacy_returns.none()
            legacy_voids = legacy_voids.none()
            restaurant_voids = restaurant_voids.none()
            restaurant_returns = restaurant_returns.none()
        else:
            if category_filters["major"]:
                legacy_returns = legacy_returns.filter(
                    sales_item__product__category__major_category=(
                        category_filters["major"]
                    ),
                )
                legacy_voids = legacy_voids.filter(
                    product__category__major_category=category_filters["major"],
                )
                restaurant_voids = restaurant_voids.filter(
                    order_item__menu_item__product__category__major_category=(
                        category_filters["major"]
                    ),
                )
                restaurant_returns = restaurant_returns.filter(
                    order_item__menu_item__product__category__major_category=(
                        category_filters["major"]
                    ),
                )
            if category_filters["family"]:
                legacy_returns = legacy_returns.filter(
                    sales_item__product__category=category_filters["family"],
                )
                legacy_voids = legacy_voids.filter(
                    product__category=category_filters["family"],
                )
                restaurant_voids = restaurant_voids.filter(
                    order_item__menu_item__product__category=(
                        category_filters["family"]
                    ),
                )
                restaurant_returns = restaurant_returns.filter(
                    order_item__menu_item__product__category=(
                        category_filters["family"]
                    ),
                )

    if reason:
        legacy_returns = legacy_returns.none()
        legacy_voids = legacy_voids.none()
        restaurant_voids = restaurant_voids.filter(
            Q(reason__icontains=reason)
            | Q(reason_details__icontains=reason)
            | Q(order_item__void_reason__icontains=reason)
        )
        restaurant_returns = restaurant_returns.filter(
            return_document__reason__icontains=reason,
        )

    if invalid_filters:
        legacy_returns = legacy_returns.none()
        legacy_voids = legacy_voids.none()
        restaurant_voids = restaurant_voids.none()
        restaurant_returns = restaurant_returns.none()

    legacy_returns = filter_business_dates(
        legacy_returns,
        "sales_return__till_session",
        date_filters,
    )
    legacy_voids = filter_report_dates(
        legacy_voids,
        "created_at",
        date_filters,
    )
    restaurant_voids = filter_business_dates(
        restaurant_voids,
        "order_item__order__till_session",
        date_filters,
    )
    restaurant_returns = filter_business_dates(
        restaurant_returns,
        "return_document__till_session",
        date_filters,
    )

    cashier_ids = set(
        legacy_returns.exclude(
            sales_return__created_by__isnull=True,
        ).values_list("sales_return__created_by_id", flat=True)
    )
    cashier_ids.update(
        legacy_voids.exclude(created_by__isnull=True).values_list(
            "created_by_id",
            flat=True,
        )
    )
    cashier_ids.update(
        restaurant_voids.exclude(created_by__isnull=True).values_list(
            "created_by_id",
            flat=True,
        )
    )
    cashier_ids.update(
        restaurant_returns.exclude(
            return_document__created_by__isnull=True,
        ).values_list("return_document__created_by_id", flat=True)
    )
    cashiers = get_user_model().objects.filter(
        pk__in=cashier_ids,
    ).order_by("username")
    errors = []
    if cashier_id:
        selected_cashier_id = next(
            (
                cashier.pk for cashier in cashiers
                if str(cashier.pk) == str(cashier_id)
            ),
            None,
        )
        if selected_cashier_id is None:
            errors.append("Choose a valid cashier.")
            legacy_returns = legacy_returns.none()
            legacy_voids = legacy_voids.none()
            restaurant_voids = restaurant_voids.none()
            restaurant_returns = restaurant_returns.none()
        else:
            legacy_returns = legacy_returns.filter(
                sales_return__created_by_id=selected_cashier_id,
            )
            legacy_voids = legacy_voids.filter(
                created_by_id=selected_cashier_id,
            )
            restaurant_voids = restaurant_voids.filter(
                created_by_id=selected_cashier_id,
            )
            restaurant_returns = restaurant_returns.filter(
                return_document__created_by_id=selected_cashier_id,
            )

    report = returns_and_voids_from_querysets(
        date_filters=date_filters,
        legacy_returns=legacy_returns,
        restaurant_returns=restaurant_returns,
        legacy_voids=legacy_voids,
        restaurant_voids=restaurant_voids,
        reason_labels=dict(
            RestaurantVoidReason.objects.values_list("code", "label_en")
        ),
    )
    return {
        **report,
        "cashiers": cashiers,
        "errors": errors,
    }


def tills_summary(
    *,
    branch=None,
    branch_ids=None,
    date_from=None,
    date_to=None,
    valid=True,
):
    session_manager = (
        TillSession._base_manager if branch_ids is not None else TillSession.objects
    )
    sessions = session_manager.all()
    if branch_ids is not None:
        sessions = sessions.filter(branch_id__in=branch_ids)
    elif branch is not None:
        sessions = sessions.filter(branch=branch)
    sessions = sessions.select_related(
        "opened_by",
        "cashbox",
    )
    if not valid:
        sessions = sessions.none()
    else:
        if date_from:
            sessions = sessions.filter(business_date__gte=date_from)
        if date_to:
            sessions = sessions.filter(business_date__lte=date_to)
    sessions = list(sessions)
    session_ids = [session.pk for session in sessions]
    if not session_ids:
        return []

    tendered_invoice_ids = SalesInvoice._base_manager.filter(
        till_session_id__in=session_ids,
        restaurant_order__payments__till_session_id__in=session_ids,
        restaurant_order__payments__tenders__isnull=False,
        is_posted=True,
        is_cancelled=False,
    ).values_list("pk", flat=True)
    sales_by_till = {
        row["till_session_id"]: row["total"] or ZERO
        for row in SalesInvoice._base_manager.filter(
            till_session_id__in=session_ids,
            is_posted=True,
            is_cancelled=False,
            payment_type="cash",
        ).exclude(
            pk__in=tendered_invoice_ids,
        ).values("till_session_id").annotate(total=Sum("net_total"))
    }
    tender_sales_by_till = {
        row["payment__till_session_id"]: row["total"] or ZERO
        for row in RestaurantPaymentTender._base_manager.filter(
            payment__till_session_id__in=session_ids,
            payment__order__financial_status="paid",
            payment__order__sales_invoice__is_posted=True,
            payment__order__sales_invoice__is_cancelled=False,
            payment_type="cash",
        ).values("payment__till_session_id").annotate(total=Sum("amount"))
    }
    legacy_returns_by_till = {
        row["till_session_id"]: row["total"] or ZERO
        for row in SalesReturn._base_manager.filter(
            till_session_id__in=session_ids,
            invoice__payment_type="cash",
            invoice__restaurant_order__isnull=True,
        ).values("till_session_id").annotate(total=Sum("total_amount"))
    }
    restaurant_returns_by_till = {
        till_id: row["total"] or ZERO
        for row in OrderReturn._base_manager.filter(
            Q(till_session_id__in=session_ids)
            | Q(
                till_session__isnull=True,
                order__till_session_id__in=session_ids,
            ),
        ).values(
            "till_session_id",
            "order__till_session_id",
        ).annotate(
            total=Sum("cash_refund_amount"),
        )
        for till_id in (
            row["till_session_id"] or row["order__till_session_id"],
        )
    }
    operations = defaultdict(dict)
    for row in TillOperation._base_manager.filter(
        till_session_id__in=session_ids,
    ).values("till_session_id", "operation_type").annotate(
        total=Sum("amount"),
        count=Count("pk"),
    ):
        operations[row["till_session_id"]][row["operation_type"]] = {
            "amount": row["total"] or ZERO,
            "count": row["count"],
        }

    rows = []
    for session in sessions:
        cash_sales = (
            sales_by_till.get(session.pk, ZERO)
            + tender_sales_by_till.get(session.pk, ZERO)
        )
        cash_refunds = (
            legacy_returns_by_till.get(session.pk, ZERO)
            + restaurant_returns_by_till.get(session.pk, ZERO)
        )
        till_operations = operations.get(session.pk, {})
        pay_ins = till_operations.get("PAY_IN", {}).get("amount", ZERO)
        pay_outs = till_operations.get("PAY_OUT", {}).get("amount", ZERO)
        cash_drops = till_operations.get("CASH_DROP", {}).get("amount", ZERO)
        expected_amount = (
            session.opening_amount
            + cash_sales
            - cash_refunds
            + pay_ins
            - pay_outs
            - cash_drops
        )
        variance = (
            session.variance if session.status == "CLOSED" else None
        )
        detail = {
            "cash_sales": str(cash_sales),
            "cash_returns": str(cash_refunds),
            "pay_ins": str(pay_ins),
            "pay_outs": str(pay_outs),
            "cash_drops": str(cash_drops),
            "expected_amount": str(expected_amount),
            "variance": str(variance) if variance is not None else None,
        }
        rows.append({
            "session": session,
            "detail": detail,
            "cash_sales": cash_sales,
            "cash_refunds": cash_refunds,
            "net_cash_payment": cash_sales - cash_refunds,
            "total_pay_ins": pay_ins,
            "total_pay_outs": pay_outs,
            "total_cash_drops": cash_drops,
            "expected_amount": expected_amount,
            "variance": variance,
            "manual_drawer_opens": till_operations.get(
                "DRAWER_OPEN",
                {},
            ).get("count", 0),
        })
    return rows


def sales_by_item_summary(
    date_filters,
    category_filters,
    *,
    branch_ids,
    cashier_id=None,
    product_id=None,
    invoice_ids=None,
):
    invoices_queryset = _sales_invoice_queryset(
        date_filters,
        branch_ids=branch_ids,
        cashier_id=cashier_id,
    )
    if invoice_ids is not None:
        invoices_queryset = invoices_queryset.filter(pk__in=invoice_ids)
    invoices = list(
        invoices_queryset.select_related("restaurant_order")
    )
    invoice_map = {invoice.pk: invoice for invoice in invoices}
    invoice_ids = tuple(invoice_map)
    if not invoice_ids:
        return []

    products = {}
    quantity_by_product = defaultdict(lambda: ZERO)
    gross_by_product = defaultdict(lambda: ZERO)
    net_by_product = defaultdict(lambda: ZERO)
    sales_items = (
        SalesItem._base_manager.filter(invoice_id__in=invoice_ids)
        .select_related("product__category__major_category", "invoice")
        .exclude(invoice__restaurant_order__isnull=False)
    )
    if product_id:
        sales_items = sales_items.filter(product_id=product_id)
    for item in sales_items:
        product = item.product
        if not _category_match(product, category_filters):
            continue
        gross = money(item.qty * item.unit_price)
        discount = (
            money(item.invoice.discount_amount * gross / item.invoice.invoice_total)
            if item.invoice.invoice_total
            else ZERO
        )
        products[product.pk] = product
        quantity_by_product[product.pk] += item.qty
        gross_by_product[product.pk] += gross
        net_by_product[product.pk] += gross - discount

    restaurant_items = list(
        RestaurantOrderItem._base_manager.filter(
            order__sales_invoice_id__in=invoice_ids,
            is_voided=False,
        )
        .select_related("menu_item__product__category__major_category")
    )
    restaurant_items_by_order = defaultdict(list)
    for item in restaurant_items:
        restaurant_items_by_order[item.order_id].append(item)

    restaurant_item_net_by_id = {}
    for invoice in invoices:
        order = getattr(invoice, "restaurant_order", None)
        if order is None:
            continue
        order_items = restaurant_items_by_order[order.pk]
        discounted_items = [
            item for item in order_items
            if not item.is_comped and item.discount_percent
        ]
        line_discount_by_id = {
            item.pk: money(
                item.quantity
                * item.unit_price
                * item.discount_percent
                / Decimal("100")
            )
            for item in discounted_items
        }
        order_discount = money(
            invoice.discount_amount
            - sum(line_discount_by_id.values(), ZERO)
        )
        weighted_items = [
            (
                item,
                money(
                    item.quantity * item.unit_price
                    - line_discount_by_id.get(item.pk, ZERO)
                ),
            )
            for item in order_items
            if not item.is_comped
        ]
        remaining_discount = order_discount
        remaining_weight = sum(
            (weight for _, weight in weighted_items),
            ZERO,
        )
        for index, (item, weight) in enumerate(weighted_items):
            if index == len(weighted_items) - 1:
                allocated_order_discount = remaining_discount
            elif remaining_weight:
                allocated_order_discount = money(
                    remaining_discount * weight / remaining_weight
                )
            else:
                allocated_order_discount = ZERO
            restaurant_item_net_by_id[item.pk] = money(
                item.quantity * item.unit_price
                - line_discount_by_id.get(item.pk, ZERO)
                - allocated_order_discount
            )
            remaining_discount -= allocated_order_discount
            remaining_weight -= weight

    for item in restaurant_items:
        product = item.menu_item.product
        if product_id and product.pk != product_id:
            continue
        if not _category_match(product, category_filters):
            continue
        products[product.pk] = product
        quantity_by_product[product.pk] += item.quantity
        if item.is_comped:
            gross = money(
                item.quantity * (item.comp_original_unit_price or item.unit_price)
            )
            gross_by_product[product.pk] += gross
        else:
            gross = money(item.quantity * item.unit_price)
            gross_by_product[product.pk] += gross
            net_by_product[product.pk] += restaurant_item_net_by_id.get(
                item.pk,
                gross,
            )

    returns = returns_summary(
        date_filters,
        branch_ids=branch_ids,
        cashier_id=cashier_id,
        invoice_ids=invoice_ids if date_filters.get("method") else None,
    )
    for row in returns["rows"]:
        product = row["product"]
        if product_id and product.pk != product_id:
            continue
        if product.pk not in products or not _category_match(product, category_filters):
            continue
        quantity_by_product[product.pk] -= row["quantity"]
        net_by_product[product.pk] -= row["net"]

    total_net = sum(net_by_product.values(), ZERO)
    rows = []
    for product_id_value, product in products.items():
        net = money(net_by_product[product_id_value])
        rows.append({
            "product": product,
            "quantity_sold": quantity_by_product[product_id_value],
            "gross": money(gross_by_product[product_id_value]),
            "net": net,
            "contribution": (
                money(net * Decimal("100") / total_net)
                if total_net
                else ZERO
            ),
        })
    return sorted(rows, key=lambda row: (-row["net"], row["product"].name))


def stock_balance_summary(branch_ids, category_filters, *, product_id=None):
    from tenancy.models import Branch

    branches = list(
        Branch._base_manager.filter(pk__in=branch_ids, is_active=True)
        .select_related("company")
    )
    company_ids = {branch.company_id for branch in branches}
    products = Product._base_manager.filter(
        company_id__in=company_ids,
        is_active=True,
        is_stock_item=True,
        restaurant_menu_item__isnull=True,
    ).select_related("category__major_category")
    if product_id:
        products = products.filter(pk=product_id)
    if category_filters["active"]:
        products = [
            product for product in products
            if _category_match(product, category_filters)
        ]
    else:
        products = list(products)

    movement_totals = defaultdict(lambda: ZERO)
    for row in (
        InventoryMovement._base_manager.filter(branch_id__in=branch_ids)
        .values("branch_id", "product_id")
        .annotate(qty_in=Sum("qty_in"), qty_out=Sum("qty_out"))
    ):
        movement_totals[(row["branch_id"], row["product_id"])] = (
            (row["qty_in"] or ZERO) - (row["qty_out"] or ZERO)
        )

    valuations = {
        (row["branch_id"], row["product_id"]): row["average_cost"]
        for row in (
            InventoryValuation._base_manager
            .filter(branch_id__in=branch_ids)
            .values("branch_id", "product_id", "average_cost")
        )
    }

    rows = []
    for branch in branches:
        for product in products:
            quantity = movement_totals[(branch.pk, product.pk)]
            unit_cost = valuations.get((branch.pk, product.pk))
            cost_complete = quantity == ZERO or unit_cost is not None
            total_cost = (
                money(quantity * unit_cost)
                if unit_cost is not None
                else None
            )
            rows.append({
                "branch": branch,
                "product": product,
                "quantity": quantity,
                "minimum_stock": product.minimum_stock,
                "low_stock": quantity < product.minimum_stock,
                "unit_cost": (
                    unit_cost.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
                    if unit_cost is not None
                    else None
                ),
                "total_cost": total_cost,
                "cost_complete": cost_complete,
            })
    return sorted(rows, key=lambda row: (row["branch"].name, row["product"].name))


def reorder_alert_summary(branch_ids, category_filters, *, product_id=None):
    rows = stock_balance_summary(
        branch_ids,
        category_filters,
        product_id=product_id,
    )
    low_rows = [row for row in rows if row["quantity"] < row["minimum_stock"]]
    for row in low_rows:
        row["suggested_quantity"] = money(
            max(
                (row["minimum_stock"] * Decimal("2")) - row["quantity"],
                ZERO,
            )
        )
    return low_rows, len(low_rows)


def dashboard_inventory_kpis(branch_ids, can_view_costs):
    category_filters = {"active": False}
    stock_rows = stock_balance_summary(
        branch_ids,
        category_filters,
    )
    low_rows = [
        row for row in stock_rows
        if row["quantity"] < row["minimum_stock"]
    ]
    sku_count = len({
        row["product"].pk
        for row in stock_rows
    })
    if not can_view_costs:
        inventory_value = None
        inventory_value_complete = None
    else:
        inventory_value_complete = all(
            row["cost_complete"]
            for row in stock_rows
        )
        inventory_value = (
            sum(
                (
                    row["total_cost"] or ZERO
                    for row in stock_rows
                    if row["cost_complete"]
                ),
                ZERO,
            )
            if inventory_value_complete
            else None
        )
    return {
        "sku_count": sku_count,
        "low_stock_count": len(low_rows),
        "inventory_value": inventory_value,
        "inventory_value_complete": inventory_value_complete,
    }


def inventory_profitability_summary(
    *,
    date_filters,
    branch_ids,
    category_filters,
    product_id=None,
):
    sale_movements = InventoryMovement._base_manager.filter(
        movement_type="SALE",
        branch_id__in=branch_ids,
    )
    if date_filters.get("valid"):
        if date_filters.get("date_from"):
            sale_movements = sale_movements.filter(
                movement_date__date__gte=date_filters["date_from"]
            )
        if date_filters.get("date_to"):
            sale_movements = sale_movements.filter(
                movement_date__date__lte=date_filters["date_to"]
            )
    if product_id is not None:
        sale_movements = sale_movements.filter(product_id=product_id)

    sale_rows = list(
        sale_movements.values("branch_id", "product_id").annotate(
            quantity=Sum("qty_out"),
            cogs=Sum("total_cost"),
            costed_count=Sum(
                Case(
                    When(total_cost__isnull=False, then=Value(1)),
                    default=Value(0),
                    output_field=DecimalField(),
                )
            ),
        )
    )
    total_cogs = sum(
        (
            row["cogs"] or ZERO
            for row in sale_rows
            if row["cogs"] is not None
        ),
        ZERO,
    )
    incomplete_items = [
        row
        for row in sale_rows
        if row["cogs"] is None
    ]

    return_rows = InventoryMovement._base_manager.filter(
        movement_type="RETURN",
        branch_id__in=branch_ids,
    )
    if date_filters.get("valid"):
        if date_filters.get("date_from"):
            return_rows = return_rows.filter(
                movement_date__date__gte=date_filters["date_from"]
            )
        if date_filters.get("date_to"):
            return_rows = return_rows.filter(
                movement_date__date__lte=date_filters["date_to"]
            )
    restock_reduction = sum(
        (
            row or ZERO
            for row in return_rows.values_list("total_cost", flat=True)
        ),
        ZERO,
    )

    from inventory.models import WasteLog
    waste_rows = WasteLog.objects.filter(branch_id__in=branch_ids)
    if date_filters.get("valid"):
        if date_filters.get("date_from"):
            waste_rows = waste_rows.filter(created_at__date__gte=date_filters["date_from"])
        if date_filters.get("date_to"):
            waste_rows = waste_rows.filter(created_at__date__lte=date_filters["date_to"])
    waste_value = sum(
        (
            row or ZERO
            for row in waste_rows.values_list("total_cost", flat=True)
        ),
        ZERO,
    )

    stock_value = ZERO
    stock_complete = True
    for row in stock_balance_summary(
        branch_ids,
        category_filters,
        product_id=product_id,
    ):
        if not row["cost_complete"]:
            stock_complete = False
            continue
        stock_value += row["total_cost"] or ZERO

    return {
        "total_cogs": money(total_cogs - restock_reduction),
        "restock_reduction": money(restock_reduction),
        "waste_value": money(waste_value),
        "stock_value": money(stock_value) if stock_complete else None,
        "cost_coverage_complete": not incomplete_items and stock_complete,
        "incomplete_items": incomplete_items,
        "reconciliation": {
            "sales_cogs": money(total_cogs),
            "restock_reduction": money(restock_reduction),
            "waste_value": money(waste_value),
            "inventory_value": money(stock_value) if stock_complete else None,
        },
    }


def suspicious_operations_summary(
    date_filters,
    branch_ids,
    *,
    cashier_id=None,
    category_filters=None,
    product_id=None,
):
    printed_orders = RestaurantDocumentPrint._base_manager.filter(
        order_id=OuterRef("order_item__order_id"),
    )
    printed_return_orders = RestaurantDocumentPrint._base_manager.filter(
        order_id=OuterRef("return_document__order_id"),
    )
    kitchen_tickets = KitchenTicketItem._base_manager.filter(
        order_item__order_id=OuterRef("order_item__order_id"),
    )
    voids = (
        RestaurantOrderItemVoid._base_manager.filter(branch_id__in=branch_ids)
        .annotate(
            order_was_printed=Exists(printed_orders),
            order_was_sent=Exists(kitchen_tickets),
        )
        .select_related(
            "created_by",
            "branch",
            "order_item__menu_item__product",
            "order_item__order",
        )
    )
    returns = (
        OrderReturnItem._base_manager.filter(branch_id__in=branch_ids)
        .annotate(
            order_was_printed=Exists(printed_return_orders),
            order_was_sent=Exists(
                KitchenTicketItem._base_manager.filter(
                    order_item__order_id=OuterRef(
                        "return_document__order_id"
                    ),
                )
            ),
        )
        .select_related(
            "return_document__created_by",
            "return_document__approved_by",
            "return_document__order",
            "order_item__menu_item__product",
        )
    )
    if category_filters and category_filters.get("major"):
        voids = voids.filter(
            order_item__menu_item__product__category__major_category=(
                category_filters["major"]
            ),
        )
        returns = returns.filter(
            order_item__menu_item__product__category__major_category=(
                category_filters["major"]
            ),
        )
    if category_filters and category_filters.get("family"):
        voids = voids.filter(
            order_item__menu_item__product__category=category_filters["family"],
        )
        returns = returns.filter(
            order_item__menu_item__product__category=category_filters["family"],
        )
    if product_id is not None:
        voids = voids.filter(order_item__menu_item__product_id=product_id)
        returns = returns.filter(order_item__menu_item__product_id=product_id)
    if cashier_id is not None:
        voids = voids.filter(created_by_id=cashier_id)
        returns = returns.filter(return_document__created_by_id=cashier_id)
    voids = filter_business_dates(
        voids,
        "order_item__order__till_session",
        date_filters,
    )
    returns = filter_business_dates(
        returns,
        "return_document__till_session",
        date_filters,
    )
    return_ids = returns.values_list(
        "return_document_id",
        flat=True,
    ).distinct()
    late_approvals = {
        event.entity_id: event
        for event in AuditLog.objects.filter(
            action="RETURN_LATE_APPROVED",
            entity_type="restaurant_order_return",
            entity_id__in=return_ids,
        ).select_related("approved_by")
    }
    rows = []
    void_reason_labels = dict(RestaurantOrderItemVoid.Reason.choices)
    for item in voids:
        sent = item.sent_to_kitchen or item.order_was_sent
        rows.append({
            "type": "Void",
            "time": item.created_at,
            "branch": item.branch,
            "order_number": item.order_item.order.order_number,
            "product": item.item_name,
            "quantity": item.quantity,
            "amount": money(item.quantity * item.unit_price),
            "user": item.created_by,
            "reason": (
                item.reason_details
                or void_reason_labels.get(item.reason, item.reason)
                or "—"
            ),
            "sent_to_kitchen": sent,
            "printed": item.order_was_printed,
            "suspicious": sent or item.order_was_printed,
            "return_id": None,
            "late_approved": False,
            "approved_by": None,
            "approval_reason": "",
            "minutes_elapsed": None,
        })
    for item in returns:
        approval = late_approvals.get(item.return_document_id)
        sent = item.order_was_sent or (
            item.order_item.kitchen_status
            != RestaurantOrderItem.KitchenStatus.NEW
        )
        rows.append({
            "type": "Return",
            "time": item.return_document.created_at,
            "branch": item.branch,
            "order_number": item.return_document.order.order_number,
            "product": item.item_name,
            "quantity": item.quantity,
            "amount": money(item.refund_amount),
            "user": item.return_document.created_by,
            "reason": item.return_document.reason,
            "sent_to_kitchen": sent,
            "printed": item.order_was_printed,
            "suspicious": sent or item.order_was_printed,
            "return_id": item.return_document_id,
            "late_approved": approval is not None,
            "approved_by": approval.approved_by if approval else None,
            "approval_reason": approval.reason if approval else "",
            "minutes_elapsed": (
                approval.details.get("minutes_elapsed")
                if approval and isinstance(approval.details, dict)
                else None
            ),
        })
    return sorted(rows, key=lambda row: row["time"], reverse=True)


def average_check_summary(
    date_filters,
    category_filters,
    *,
    branch_ids,
    cashier_id=None,
    product_id=None,
):
    summary = sales_summary(
        date_filters,
        category_filters,
        branch_ids=branch_ids,
        cashier_id=cashier_id,
        product_id=product_id,
    )
    return {
        "average_check_value": (
            display_decimal(
                summary["net_sales"] / summary["order_count"],
                2,
            )
            if summary["order_count"]
            else ZERO
        ),
        "order_count": summary["order_count"],
        "net_sales": summary["net_sales"],
    }


class ReportingService:
    money = staticmethod(money)
    canonical_financial_figures = staticmethod(canonical_financial_figures)
    filter_report_dates = staticmethod(filter_report_dates)
    resolve_report_period = staticmethod(resolve_report_period)
    returns_summary = staticmethod(returns_summary)
    voids_summary = staticmethod(voids_summary)
    sales_summary = staticmethod(sales_summary)
    discounts_summary = staticmethod(discounts_summary)
    payments_summary = staticmethod(payments_summary)
    returns_and_voids_summary = staticmethod(returns_and_voids_summary)
    returns_and_voids_from_querysets = staticmethod(
        returns_and_voids_from_querysets
    )
    tills_summary = staticmethod(tills_summary)
    sales_by_item_summary = staticmethod(sales_by_item_summary)
    stock_balance_summary = staticmethod(stock_balance_summary)
    reorder_alert_summary = staticmethod(reorder_alert_summary)
    dashboard_inventory_kpis = staticmethod(dashboard_inventory_kpis)
    inventory_profitability_summary = staticmethod(
        inventory_profitability_summary
    )
    suspicious_operations_summary = staticmethod(suspicious_operations_summary)
    average_check_summary = staticmethod(average_check_summary)
