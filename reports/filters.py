from django.contrib.auth import get_user_model
from django.utils.translation import gettext

from products.models import Category, Product


REPORT_PRESETS = (
    ("today", "Today"),
    ("yesterday", "Yesterday"),
    ("last_7_days", "Last 7 days"),
    ("this_week", "This week"),
    ("this_month", "This month"),
    ("last_month", "Last month"),
    ("custom", "Custom"),
)

REPORT_FILTER_APPLICABILITY = {
    "sales": {
        "branch": True,
        "cashier": True,
        "method": True,
        "category": False,
        "item": False,
        "hour": True,
        "weekday": True,
        "reason": False,
    },
    "payments": {
        "branch": True,
        "cashier": True,
        "method": True,
        "category": False,
        "item": False,
        "hour": True,
        "weekday": True,
        "reason": False,
    },
    "voids": {
        "branch": True,
        "cashier": False,
        "method": False,
        "category": True,
        "item": True,
        "hour": True,
        "weekday": True,
        "reason": True,
    },
    "sales_by_item": {
        "branch": True,
        "cashier": True,
        "method": True,
        "category": True,
        "item": True,
        "hour": True,
        "weekday": True,
        "reason": False,
    },
    "product_mix": {
        "branch": True,
        "cashier": True,
        "method": True,
        "category": True,
        "item": True,
        "hour": True,
        "weekday": True,
        "reason": False,
    },
    "average_check": {
        "branch": True,
        "cashier": True,
        "method": True,
        "category": False,
        "item": False,
        "hour": True,
        "weekday": True,
        "reason": False,
    },
}

REPORT_METHODS = (
    ("cash", "Cash"),
    ("card", "Card"),
    ("transfer", "Bank transfer"),
    ("installment", "Installment"),
)

REPORT_WEEKDAYS = (
    ("1", "Monday"),
    ("2", "Tuesday"),
    ("3", "Wednesday"),
    ("4", "Thursday"),
    ("5", "Friday"),
    ("6", "Saturday"),
    ("7", "Sunday"),
)


def validate_report_filter_values(date_filters, params):
    """Keep malformed shared filters visible as errors instead of raising."""
    errors = list(date_filters["errors"])
    values = {
        "cashier": params.get("cashier", "").strip(),
        "method": params.get("method", "").strip(),
        "hour_from": params.get("hour_from", "").strip(),
        "hour_to": params.get("hour_to", "").strip(),
        "weekday": params.get("weekday", "").strip(),
    }

    hours = {}
    for field in ("hour_from", "hour_to"):
        value = values[field]
        if value and (not value.isdecimal() or not 0 <= int(value) <= 23):
            errors.append("Choose a valid hour range.")
        elif value:
            hours[field] = int(value)
    if (
        "hour_from" in hours
        and "hour_to" in hours
        and hours["hour_from"] > hours["hour_to"]
    ):
        errors.append("The start hour must not be after the end hour.")
    if values["weekday"] and (
        not values["weekday"].isdecimal()
        or not 1 <= int(values["weekday"]) <= 7
    ):
        errors.append("Choose a valid weekday.")
    if values["method"] and values["method"] not in dict(REPORT_METHODS):
        errors.append("Choose a valid payment method.")

    date_filters.update(values)
    date_filters["valid"] = date_filters["valid"] and not errors
    date_filters["errors"] = errors
    return date_filters


def canonical_report_query(params):
    """Return report filters using the public, shareable parameter names."""
    query = params.copy()
    if not query.get("preset") and query.get("period"):
        query["preset"] = query.get("period")
    query.pop("period", None)
    if not query.get("category") and query.get("family_category"):
        query["category"] = query.get("family_category")
    query.pop("family_category", None)
    if not query.get("item") and query.get("product"):
        query["item"] = query.get("product")
    query.pop("product", None)
    return query


def _remove_filter_url(request, names, *, reset_period=False):
    query = request.GET.copy()
    for name in names:
        query.pop(name, None)
    if reset_period:
        query.pop("period", None)
        query.pop("date_from", None)
        query.pop("date_to", None)
        query["preset"] = "this_month"
    elif {"date_from", "date_to"} & set(names):
        query.pop("period", None)
        query["preset"] = "custom"
    query = canonical_report_query(query)
    return f"{request.path}?{query.urlencode()}" if query else request.path


def _filter_chip(request, label, value, names, *, reset_period=False):
    return {
        "label": label,
        "value": str(value),
        "remove_url": _remove_filter_url(
            request,
            names,
            reset_period=reset_period,
        ),
    }


def build_report_filter_context(
    request,
    scope,
    date_filters,
    *,
    profile,
    category_filters=None,
    products=None,
):
    """Build scoped option lists, selected values, and removable filter chips."""
    applicability = REPORT_FILTER_APPLICABILITY[profile]
    category_filters = category_filters or {}
    branches = scope["branches"]
    branch_ids = scope["branch_ids"]
    company_ids = {branch.company_id for branch in branches}

    categories = category_filters.get("family_categories")
    if categories is None:
        categories = Category._base_manager.filter(
            company_id__in=company_ids,
            is_active=True,
        ).select_related("major_category").order_by("name_ar", "pk")
    if products is None:
        products = category_filters.get("products")
    if products is None:
        products = Product._base_manager.filter(
            company_id__in=company_ids,
            is_active=True,
        ).order_by("name")

    user_manager = get_user_model()._base_manager
    cashiers = (
        user_manager.filter(
            opened_till_sessions__branch_id__in=branch_ids,
        ).distinct().order_by("username")
        if branch_ids
        else user_manager.none()
    )

    category_value = (
        request.GET.get("category", "").strip()
        or request.GET.get("family_category", "").strip()
    )
    item_value = (
        request.GET.get("item", "").strip()
        or request.GET.get("product", "").strip()
    )
    values = {
        "preset": date_filters["period"],
        "date_from": date_filters["date_from_value"],
        "date_to": date_filters["date_to_value"],
        "branch": scope["branch_value"],
        "cashier": request.GET.get("cashier", "").strip(),
        "method": request.GET.get("method", "").strip(),
        "category": category_value,
        "item": item_value,
        "hour_from": request.GET.get("hour_from", "").strip(),
        "hour_to": request.GET.get("hour_to", "").strip(),
        "weekday": request.GET.get("weekday", "").strip(),
        "reason": request.GET.get("reason", "").strip(),
    }
    options = {
        "branches": branches,
        "cashiers": cashiers,
        "methods": REPORT_METHODS,
        "categories": categories,
        "items": products,
        "weekdays": REPORT_WEEKDAYS,
    }

    chips = []
    if values["preset"] != "this_month":
        preset_label = dict(REPORT_PRESETS).get(values["preset"], values["preset"])
        if values["preset"] == "custom":
            start = date_filters["date_from"]
            end = date_filters["date_to"]
            if start and end:
                preset_label = (
                    f"{start.strftime('%d %b %Y')} - "
                    f"{end.strftime('%d %b %Y')}"
                )
            elif start:
                preset_label = (
                    f"{gettext('From')} {start.strftime('%d %b %Y')}"
                )
            elif end:
                preset_label = (
                    f"{gettext('Through')} {end.strftime('%d %b %Y')}"
                )
            else:
                preset_label = gettext("All dates")
        chips.append(_filter_chip(
            request,
            "Period",
            preset_label,
            ("preset", "period"),
            reset_period=True,
        ))

    if applicability["branch"] and request.GET.get("branch", "").strip():
        branch = next(
            (
                branch for branch in branches
                if str(branch.pk) == values["branch"]
            ),
            None,
        )
        if branch:
            chips.append(_filter_chip(
                request,
                "Branch",
                branch.name,
                ("branch",),
            ))

    if applicability["cashier"] and values["cashier"].isdecimal():
        cashier = cashiers.filter(pk=values["cashier"]).first()
        if cashier:
            chips.append(_filter_chip(
                request,
                "Cashier",
                cashier.get_username(),
                ("cashier",),
            ))

    if applicability["method"] and values["method"]:
        method_label = dict(REPORT_METHODS).get(
            values["method"],
            values["method"],
        )
        chips.append(_filter_chip(
            request,
            "Payment method",
            method_label,
            ("method",),
        ))

    if applicability["category"] and values["category"].isdecimal():
        category = categories.filter(pk=values["category"]).first()
        if category:
            chips.append(_filter_chip(
                request,
                "Category",
                category.name_ar,
                ("category", "family_category"),
            ))
    if applicability["category"] and request.GET.get("major_category"):
        major = category_filters.get("major")
        if major:
            chips.append(_filter_chip(
                request,
                "Major Category",
                major.name,
                ("major_category",),
            ))

    if applicability["item"] and values["item"].isdecimal():
        item = products.filter(pk=values["item"]).first()
        if item:
            chips.append(_filter_chip(
                request,
                "Item",
                item.name,
                ("item", "product"),
            ))

    if applicability["hour"] and (
        values["hour_from"] or values["hour_to"]
    ):
        start = values["hour_from"] or "0"
        end = values["hour_to"] or "23"
        chips.append(_filter_chip(
            request,
            "Hour",
            f"{start}:00 - {end}:59",
            ("hour_from", "hour_to"),
        ))

    if applicability["weekday"] and values["weekday"]:
        weekday_label = dict(REPORT_WEEKDAYS).get(
            values["weekday"],
            values["weekday"],
        )
        chips.append(_filter_chip(
            request,
            "Weekday",
            weekday_label,
            ("weekday",),
        ))

    if applicability["reason"] and values["reason"]:
        chips.append(_filter_chip(
            request,
            "Reason",
            values["reason"],
            ("reason",),
        ))

    return {
        "report_filter_profile": profile,
        "report_filter_applicability": applicability,
        "report_filter_values": values,
        "report_filter_options": options,
        "active_filter_chips": chips,
    }
