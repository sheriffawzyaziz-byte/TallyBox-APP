from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET

from accounts.permissions import (
    has_authority,
    require_all_authorities,
    require_authority,
)
from core.models import SystemSetting
from inventory.features import inventory_enabled, inventory_module_required
from inventory.models import InventoryMovement
from products.models import Category, MajorCategory, Product
from reports.access import report_scope
from reports.exports import report_response
from reports.filters import (
    REPORT_PRESETS,
    build_report_filter_context,
    validate_report_filter_values,
)
from reports.services import (
    ReportingService,
    resolve_report_period,
)
ZERO = Decimal("0.00")


def _date_filters(request):
    from finance.services import current_business_date

    branch = getattr(request, "branch", None)
    business_date = (
        current_business_date(branch)
        if branch is not None
        else timezone.localdate()
    )
    resolved = resolve_report_period(request.GET, business_date=business_date)
    resolved["period_choices"] = REPORT_PRESETS
    return validate_report_filter_values(resolved, request.GET)


def _filter_state(
    request,
    scope,
    *,
    category_applicable=True,
    item_applicable=True,
):
    company_ids = {branch.company_id for branch in scope["branches"]}
    major_id = (
        request.GET.get("major_category", "").strip()
        if category_applicable
        else ""
    )
    family_id = (
        request.GET.get("category", "").strip()
        or request.GET.get("family_category", "").strip()
    ) if category_applicable else ""
    product_id_value = (
        request.GET.get("item", "").strip()
        or request.GET.get("product", "").strip()
    ) if item_applicable else ""
    major = None
    family = None
    product = None
    if major_id.isdecimal():
        major = MajorCategory._base_manager.filter(
            pk=major_id,
            company_id__in=company_ids,
            is_active=True,
        ).first()
    if family_id.isdecimal():
        family = Category._base_manager.filter(
            pk=family_id,
            company_id__in=company_ids,
            is_active=True,
        ).select_related("major_category").first()
    if product_id_value.isdecimal():
        product = Product._base_manager.filter(
            pk=product_id_value,
            company_id__in=company_ids,
            is_active=True,
        ).first()
    valid = (
        (not major_id or major is not None)
        and (not family_id or family is not None)
        and (not product_id_value or product is not None)
        and not (
            major is not None
            and family is not None
            and family.major_category_id != major.pk
        )
    )
    cashier_id_value = request.GET.get("cashier", "").strip()
    cashier = None
    if cashier_id_value.isdecimal():
        from finance.models import TillSession
        cashier = (
            get_user_model()._base_manager
            .filter(
                pk=cashier_id_value,
                opened_till_sessions__branch_id__in=scope["branch_ids"],
            )
            .distinct()
            .first()
        )
    method = request.GET.get("method", "").strip()
    hour_from_value = request.GET.get("hour_from", "").strip()
    hour_to_value = request.GET.get("hour_to", "").strip()
    weekday = request.GET.get("weekday", "").strip()
    hour_from = int(hour_from_value) if hour_from_value.isdecimal() else None
    hour_to = int(hour_to_value) if hour_to_value.isdecimal() else None
    valid = valid and (
        not cashier_id_value or cashier is not None
    ) and (
        not hour_from_value
        or hour_from is not None and 0 <= hour_from <= 23
    ) and (
        not hour_to_value
        or hour_to is not None and 0 <= hour_to <= 23
    ) and (
        not weekday
        or weekday.isdecimal() and 1 <= int(weekday) <= 7
    ) and (
        not hour_from_value
        or not hour_to_value
        or hour_from <= hour_to
    )
    return {
        "major": major,
        "major_id": str(major.pk) if major else "",
        "family": family,
        "family_id": str(family.pk) if family else "",
        "category_id": str(family.pk) if family else "",
        "product": product,
        "product_id": str(product.pk) if product else "",
        "item_id": str(product.pk) if product else "",
        "cashier": cashier,
        "cashier_id": str(cashier.pk) if cashier else "",
        "effective_cashier_id": (
            scope["cashier_id"]
            if scope["is_cashier"]
            else cashier.pk if cashier else None
        ),
        "method": method,
        "hour_from": hour_from_value,
        "hour_to": hour_to_value,
        "weekday": weekday,
        "valid": valid,
        "active": bool(major_id or family_id),
        "major_categories": MajorCategory._base_manager.filter(
            company_id__in=company_ids,
            is_active=True,
        ),
        "family_categories": Category._base_manager.filter(
            company_id__in=company_ids,
            is_active=True,
        ).select_related("major_category"),
        "products": Product._base_manager.filter(
            company_id__in=company_ids,
            is_active=True,
        ).order_by("name"),
        "cashiers": get_user_model()._base_manager.filter(
            opened_till_sessions__branch_id__in=scope["branch_ids"],
        ).distinct().order_by("username"),
        "methods": (
            ("cash", "Cash"),
            ("card", "Card"),
            ("transfer", "Bank transfer"),
            ("installment", "Installment"),
        ),
    }


def _report_context(request, scope, filters, date_filters):
    errors = [*scope["errors"], *date_filters["errors"]]
    if not filters["valid"]:
        errors.append("Choose valid report filters.")
    company_ids = {branch.company_id for branch in scope["branches"]}
    setting = (
        SystemSetting._base_manager.filter(company_id__in=company_ids)
        .order_by("pk")
        .first()
    )
    logo_url = ""
    if setting and setting.logo:
        try:
            logo_url = setting.logo.url
        except (NotImplementedError, ValueError):
            logo_url = ""
    return {
        "branches": scope["branches"],
        "filters": {
            "branch": scope["branch_value"],
            "date_from": date_filters["date_from_value"],
            "date_to": date_filters["date_to_value"],
            "period": date_filters["period"],
            "preset": date_filters["period"],
            "category": filters["family_id"],
            "item": filters["product_id"],
            "major_category": filters["major_id"],
            "family_category": filters["family_id"],
            "product": filters["product_id"],
            "cashier": filters["cashier_id"],
            "method": filters["method"],
            "hour_from": filters["hour_from"],
            "hour_to": filters["hour_to"],
            "weekday": filters["weekday"],
        },
        "category_filters": filters,
        "date_filters": date_filters,
        "errors": errors,
        "report_company_name": (
            setting.company_name
            if setting
            else (scope["branches"][0].company.name if scope["branches"] else "TallyBox")
        ),
        "report_logo_url": logo_url,
    }


def _report(
    request,
    *,
    permission,
    title,
    filename,
    columns,
    rows,
    template="reports/table_report.html",
    manager_only=False,
    inventory=False,
    category=True,
    filter_profile=None,
    total_row=None,
    extra_context=None,
):
    scope = report_scope(request, permission, manager_only=manager_only)
    date_filters = _date_filters(request)
    filters = _filter_state(request, scope)
    context = _report_context(request, scope, filters, date_filters)
    context.update({
        "title": title,
        "table_columns": [column for column, _ in columns],
        "table_rows": rows,
        "show_filters": True,
        "show_category_filters": category,
        "show_date_filters": not inventory,
        "show_business_date_filters": filter_profile is not None,
        "inventory_enabled": inventory_enabled(
            getattr(request, "branch", None),
            request=request,
        ),
        "can_view_costs": has_authority(request.user, "inventory.view_costs"),
        "report_total_row": total_row,
    })
    if filter_profile:
        context.update(build_report_filter_context(
            request,
            scope,
            date_filters,
            profile=filter_profile,
            category_filters=filters,
            products=filters["products"],
        ))
    if extra_context:
        context.update(extra_context)
    if context["errors"]:
        rows = []
        context["table_rows"] = []
        context["report_total_row"] = None
    context["report_empty_state"] = (
        bool(context.get("report_empty_state", not rows))
        and filter_profile is not None
        and not context["errors"]
    )
    return report_response(
        request,
        template,
        context,
        title=title,
        columns=columns,
        rows=rows,
        filename=filename,
    )


@login_required
@require_GET
@require_authority("reports.view_sales")
def sales_by_item_report(request):
    scope = report_scope(request, "reports.view_sales")
    filters = _filter_state(request, scope)
    date_filters = _date_filters(request)
    rows = ReportingService.sales_by_item_summary(
        date_filters,
        filters,
        branch_ids=scope["branch_ids"],
        cashier_id=filters["effective_cashier_id"],
        product_id=filters["product"].pk if filters["product"] else None,
    )
    data = [
        (
            row["product"].name,
            row["quantity_sold"],
            row["gross"],
            row["net"],
            row["contribution"],
        )
        for row in rows
    ]
    total_quantity = sum(
        (row["quantity_sold"] for row in rows),
        ZERO,
    )
    total_gross = sum((row["gross"] for row in rows), ZERO)
    total_net = sum((row["net"] for row in rows), ZERO)
    total_contribution = Decimal("100.00") if total_net else ZERO
    summary_cards = [
        {
            "label": "Net sales",
            "value": total_net,
            "note": "After returns, before service and tax",
            "format": "money",
        },
        {
            "label": "Gross sales",
            "value": total_gross,
            "note": "Before discounts and returns",
            "format": "money",
        },
        {
            "label": "Quantity sold",
            "value": total_quantity,
            "note": "Net of returned quantity",
            "format": "quantity",
        },
        {
            "label": "Items with activity",
            "value": len(rows),
            "note": "Distinct products",
            "format": "integer",
        },
    ]
    return _report(
        request,
        permission="reports.view_sales",
        title="Sales by Item",
        filename="sales-by-item",
        columns=(
            ("Product", "product"),
            ("Qty Sold", "quantity"),
            ("Gross", "gross"),
            ("Net", "net"),
            ("Contribution %", "contribution"),
        ),
        rows=data,
        total_row=(
            "Total",
            total_quantity,
            total_gross,
            total_net,
            total_contribution,
        ),
        filter_profile="sales_by_item",
        extra_context={
            "summary_cards": summary_cards,
            "report_amounts_currency": True,
        },
    )


@login_required
@require_GET
@require_authority("reports.view_sales")
def product_mix_report(request):
    scope = report_scope(request, "reports.view_sales")
    filters = _filter_state(request, scope)
    date_filters = _date_filters(request)
    rows = ReportingService.sales_by_item_summary(
        date_filters,
        filters,
        branch_ids=scope["branch_ids"],
        cashier_id=filters["effective_cashier_id"],
        product_id=filters["product"].pk if filters["product"] else None,
    )
    rows.sort(key=lambda row: (-row["quantity_sold"], -row["net"]))
    data = [
        (
            index,
            row["product"].name,
            row["quantity_sold"],
            row["gross"],
            row["net"],
        )
        for index, row in enumerate(rows, start=1)
    ]
    total_quantity = sum(
        (row["quantity_sold"] for row in rows),
        ZERO,
    )
    total_gross = sum((row["gross"] for row in rows), ZERO)
    total_net = sum((row["net"] for row in rows), ZERO)
    summary_cards = [
        {
            "label": "Net sales",
            "value": total_net,
            "note": "After returns, before service and tax",
            "format": "money",
        },
        {
            "label": "Gross sales",
            "value": total_gross,
            "note": "Before discounts and returns",
            "format": "money",
        },
        {
            "label": "Quantity sold",
            "value": total_quantity,
            "note": "Net of returned quantity",
            "format": "quantity",
        },
        {
            "label": "Items ranked",
            "value": len(rows),
            "note": "Products with activity",
            "format": "integer",
        },
    ]
    return _report(
        request,
        permission="reports.view_sales",
        title="Top Selling Items",
        filename="product-mix",
        columns=(
            ("Rank", "rank"),
            ("Product", "product"),
            ("Qty Sold", "quantity"),
            ("Gross", "gross"),
            ("Net", "net"),
        ),
        rows=data,
        total_row=("", "Total", total_quantity, total_gross, total_net),
        filter_profile="product_mix",
        extra_context={
            "summary_cards": summary_cards,
            "report_amounts_currency": True,
        },
    )


@login_required
@require_GET
@require_authority("reports.view_sales")
def discounts_report(request):
    scope = report_scope(request, "reports.view_sales")
    filters = _filter_state(request, scope)
    date_filters = _date_filters(request)
    summary = ReportingService.discounts_summary(
        date_filters,
        branch_ids=scope["branch_ids"],
        cashier_id=filters["effective_cashier_id"],
    )
    rows = [
        (
            row["time"],
            row["branch"].name,
            row["order_number"],
            row["type"],
            row["percentage"],
            row["amount"],
            (
                row["actor"].get_full_name() or row["actor"].get_username()
                if row["actor"]
                else "—"
            ),
            (
                row["approved_by"].get_full_name()
                or row["approved_by"].get_username()
                if row["approved_by"]
                else "—"
            ),
        )
        for row in summary["rows"]
    ]
    return _report(
        request,
        permission="reports.view_sales",
        title="Discounts",
        filename="discounts",
        columns=(
            ("Date and time", "time"),
            ("Branch", "branch"),
            ("Order", "order"),
            ("Discount type", "type"),
            ("Discount %", "percentage"),
            ("Amount", "amount"),
            ("Applied by", "actor"),
            ("Approved by", "approved_by"),
        ),
        rows=rows,
        category=False,
        total_row=("Total discounts", "", "", "", "", summary["total"], "", ""),
    )


@login_required
@require_GET
@inventory_module_required
@require_authority("reports.view_inventory")
def stock_balance_report(request):
    return _stock_report(request, low_only=False)


@login_required
@require_GET
@inventory_module_required
@require_authority("reports.view_inventory")
def low_stock_report(request):
    return _stock_report(request, low_only=True)


@login_required
@require_GET
@require_authority("inventory.view")
def inventory_movement_report(request):
    scope = report_scope(request, "inventory.view")
    movements = (
        InventoryMovement._base_manager
        .filter(branch_id__in=scope["branch_ids"])
        .select_related("branch", "product")
        .order_by("-movement_date", "-pk")
    )
    date_from = parse_date(request.GET.get("date_from", "").strip())
    date_to = parse_date(request.GET.get("date_to", "").strip())
    product_id = request.GET.get("product", "").strip()
    movement_type = request.GET.get("movement_type", "").strip()
    source = request.GET.get("source", "").strip()
    if date_from:
        movements = movements.filter(movement_date__date__gte=date_from)
    if date_to:
        movements = movements.filter(movement_date__date__lte=date_to)
    if product_id.isdecimal():
        movements = movements.filter(product_id=int(product_id))
    if movement_type:
        movements = movements.filter(movement_type=movement_type)
    if source:
        movements = movements.filter(reference_no__icontains=source)

    rows = [
        (
            movement.movement_date,
            movement.branch.name,
            movement.product.name,
            movement.movement_type,
            movement.reference_no,
            movement.qty_in,
            movement.qty_out,
            movement.unit_cost if movement.unit_cost is not None else "Not available",
            movement.total_cost if movement.total_cost is not None else "Not available",
        )
        for movement in movements
    ]
    return report_response(
        request,
        "reports/table_report.html",
        {
            "title": "Inventory Movements",
            "table_columns": [
                "Date",
                "Branch",
                "Product",
                "Type",
                "Source",
                "In",
                "Out",
                "Unit cost",
                "Total cost",
            ],
            "table_rows": rows,
            "branches": scope["branches"],
            "filters": {
                "branch": scope["branch_value"],
            },
            "errors": scope["errors"],
        },
        title="Inventory Movements",
        filename="inventory-movements",
        columns=[
            ("Date", "date"),
            ("Branch", "branch"),
            ("Product", "product"),
            ("Type", "type"),
            ("Source", "source"),
            ("In", "qty_in"),
            ("Out", "qty_out"),
            ("Unit cost", "unit_cost"),
            ("Total cost", "total_cost"),
        ],
        rows=rows,
    )


@login_required
@require_GET
@require_authority("inventory.view")
def inventory_cost_profit_report(request):
    scope = report_scope(request, "inventory.view")
    date_filters = _date_filters(request)
    summary = ReportingService.inventory_profitability_summary(
        date_filters={
            "valid": date_filters["valid"],
            "date_from": date_filters["date_from"],
            "date_to": date_filters["date_to"],
        },
        branch_ids=scope["branch_ids"],
        category_filters={"active": False},
    )
    rows = [
        (
            "Sale COGS",
            summary["reconciliation"]["sales_cogs"],
        ),
        (
            "Restock return reduction",
            summary["restock_reduction"],
        ),
        (
            "Waste value",
            summary["waste_value"],
        ),
        (
            "Ending inventory value",
            summary["stock_value"]
            if summary["stock_value"] is not None
            else "Not available",
        ),
    ]
    return report_response(
        request,
        "reports/table_report.html",
        {
            "title": "Cost and Profit",
            "table_columns": ["Metric", "Amount"],
            "table_rows": rows,
            "branches": scope["branches"],
            "filters": {
                "branch": scope["branch_value"],
            },
            "errors": scope["errors"],
        },
        title="Cost and Profit",
        filename="cost-profit",
        columns=[
            ("Metric", "metric"),
            ("Amount", "amount"),
        ],
        rows=rows,
    )


def _stock_report(request, *, low_only):
    scope = report_scope(request, "reports.view_inventory")
    if scope["is_cashier"]:
        raise PermissionDenied
    filters = _filter_state(request, scope)
    stock_rows = ReportingService.stock_balance_summary(
        scope["branch_ids"],
        filters,
        product_id=filters["product"].pk if filters["product"] else None,
    )
    if low_only:
        stock_rows = [row for row in stock_rows if row["low_stock"]]
    can_view_costs = has_authority(request.user, "inventory.view_costs")
    data = []
    for row in stock_rows:
        product = row["product"]
        data.append((
            row["branch"].name,
            product.name,
            product.category.major_category.name
            if product.category_id and product.category.major_category_id
            else "Unassigned",
            product.category.name_ar if product.category_id else "Unassigned",
            row["quantity"],
            row["minimum_stock"],
            (
                "Negative stock — below reorder point"
                if row["quantity"] < ZERO
                else "Below reorder point" if row["low_stock"] else "OK"
            ),
            (
                row["unit_cost"]
                if can_view_costs and row["cost_complete"]
                else "Not available"
                if can_view_costs
                else ""
            ),
            (
                row["total_cost"]
                if can_view_costs and row["cost_complete"]
                else "Not available"
                if can_view_costs
                else ""
            ),
        ))
    columns = [
        ("Branch", "branch"),
        ("Product", "product"),
        ("Major Category", "major_category"),
        ("Family Category", "family_category"),
        ("Quantity", "quantity"),
        ("Reorder Point", "minimum_stock"),
        ("Status", "status"),
    ]
    if can_view_costs:
        columns.extend((("Unit Cost", "unit_cost"), ("Total Cost", "total_cost")))
    return _report(
        request,
        permission="reports.view_inventory",
        title="Low Stock Alerts" if low_only else "Stock Balance",
        filename="low-stock-alerts" if low_only else "stock-balance",
        columns=columns,
        rows=data,
        inventory=True,
    )


@login_required
@require_GET
@require_all_authorities("reports.view_sales", "pos.view_till_variance")
def average_check_report(request):
    scope = report_scope(request, "reports.view_sales", manager_only=True)
    filters = _filter_state(
        request,
        scope,
        category_applicable=False,
        item_applicable=False,
    )
    date_filters = _date_filters(request)
    summary = ReportingService.average_check_summary(
        date_filters,
        {"active": False, "valid": True},
        branch_ids=scope["branch_ids"],
        cashier_id=filters["effective_cashier_id"],
    )
    data = [(
        summary["order_count"],
        summary["net_sales"],
        summary["average_check_value"],
    )]
    summary_cards = [
        {
            "label": "Paid orders",
            "value": summary["order_count"],
            "note": "Posted and uncancelled",
            "format": "integer",
        },
        {
            "label": "Net sales",
            "value": summary["net_sales"],
            "note": "Before service and tax",
            "format": "money",
        },
        {
            "label": "Average check",
            "value": summary["average_check_value"],
            "note": "Net sales per paid order",
            "format": "money",
        },
    ]
    return _report(
        request,
        permission="reports.view_sales",
        title="Average Check Value",
        filename="average-check-value",
        columns=(
            ("Paid Orders", "orders"),
            ("Net Sales", "net"),
            ("Average Check Value", "average"),
        ),
        rows=data,
        manager_only=True,
        filter_profile="average_check",
        extra_context={
            "summary_cards": summary_cards,
            "report_amounts_currency": True,
            "report_empty_state": summary["order_count"] == 0,
        },
    )
