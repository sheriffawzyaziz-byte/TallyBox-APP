import json
import uuid
import base64
from collections import defaultdict
from functools import wraps
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import BytesIO
from zoneinfo import ZoneInfo

import qrcode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core import signing
from django.core.signing import BadSignature, SignatureExpired
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.http import HttpResponse, JsonResponse
from django.db.models import (
    BooleanField,
    Case,
    Count,
    F,
    Max,
    Prefetch,
    Q,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.formats import date_format
from django.utils import timezone
from django.utils.translation import get_language, gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from openpyxl import Workbook

from accounts.models import UserRole
from accounts.permissions import has_authority, require_any_authority, require_authority
from core.models import PAYMENT_METHOD_CHOICES, SystemSetting
from finance.models import EndOfDay, OpenOfDay, TillSession
from finance.services import current_business_date
from inventory.features import inventory_enabled, inventory_module_required
from parties.models import Party
from products.models import Category, MajorCategory, Product
from sales.models import SalesInvoice, SalesItem, SalesReturn, SalesReturnItem
from reports.access import report_scope
from tenancy.context import reset_active_branch, set_active_branch

from .forms import (
    DigitalMenuStudioForm,
    FamilyCategoryForm,
    MajorCategoryForm,
    MenuModifierGroupForm,
    MenuModifierOptionForm,
    RecipeIngredientForm,
    RestaurantLinesForm,
    RestaurantOrderVoidForm,
    RestaurantItemVoidForm,
    RestaurantOrderItemCompForm,
    RestaurantOrderItemUpdateForm,
    RestaurantComboForm,
    RestaurantMenuProductImportForm,
    RestaurantMenuProductForm,
    RestaurantMenuItemForm,
    RestaurantMenuItemUpdateForm,
    RestaurantDeviceForm,
    RestaurantOrderForm,
    RestaurantOrderDiscountForm,
    RestaurantOrderItemDiscountForm,
    ModifiedDiscountForm,
    RestaurantOrderReturnForm,
    RestaurantPOSOrderForm,
    RestaurantPaymentForm,
    RestaurantSplitBillForm,
    RestaurantTableForm,
    RestaurantTableSectionForm,
    RestaurantTableSectionNameForm,
)
from .models import (
    AuditLog,
    KitchenTicket,
    KitchenTicketItem,
    KitchenPrintJob,
    MenuModifierGroup,
    MenuModifierOption,
    ModifiedDiscount,
    RecipeIngredient,
    RestaurantCombo,
    RestaurantDocumentPrint,
    RestaurantDevice,
    RestaurantCheck,
    RestaurantMenuItem,
    RestaurantOrder,
    RestaurantOrderItem,
    OrderReturn,
    OrderReturnItem,
    RestaurantPayment,
    RestaurantPaymentTender,
    RestaurantPaymentReceiptPrint,
    RestaurantTable,
    RestaurantTableSection,
    RestaurantVoidReason,
)

from .services import (
    RestaurantAuditService,
    RestaurantOrderService,
    RestaurantManagerApprovalService,
    RestaurantServiceError,
    RestaurantReturnService,
    money,
    record_no_open_till_rejection,
)
from .pos_colors import assign_pos_item_colors, major_category_color, readable_foreground
from .discounts import (
    active_modified_discounts,
    available_modified_discounts,
    modified_discount_requires_manager_approval,
)
from .menu_product_import import (
    MenuProductImportError,
    build_menu_products_template,
    import_menu_products,
)


OPEN_ORDER_STATUSES = (
    RestaurantOrder.Status.DRAFT,
    RestaurantOrder.Status.PLACED,
    RestaurantOrder.Status.READY,
)
CUSTOMER_ORDER_MAX_LINES = 50
CUSTOMER_ORDER_MAX_BODY_BYTES = 64 * 1024
DIGITAL_MENU_THEMES = frozenset({"classic", "modern", "elegant"})
DIGITAL_MENU_PREVIEW_SALT = "restaurant.digital-menu.preview"
DIGITAL_MENU_PREVIEW_MAX_AGE = 15 * 60


def _require_branch(request):
    if request.branch is None:
        raise PermissionDenied("An active branch is required.")
    return request.branch


def _has_authority_for_branches(user, code, branch_ids):
    branch_ids = set(branch_ids)
    if user.is_superuser:
        return True
    permitted_branch_ids = set(
        UserRole._base_manager.filter(
            user=user,
            branch_id__in=branch_ids,
            role__is_active=True,
            role__rolepermission__permission__code=code,
            role__rolepermission__permission__is_active=True,
        )
        .values_list("branch_id", flat=True)
        .distinct()
    )
    return branch_ids.issubset(permitted_branch_ids)


@login_required
@require_authority("restaurant.manage_modified_discounts")
def modified_discounts(request):
    branch = _require_branch(request)
    queryset = ModifiedDiscount.objects.filter(
        company=branch.company,
    ).prefetch_related("roles")

    if request.method == "POST":
        if request.POST.get("action") == "delete":
            try:
                with transaction.atomic():
                    discount = get_object_or_404(
                        queryset.select_for_update(),
                        pk=request.POST.get("discount_id"),
                    )
                    if (
                        discount.orders.exists()
                        or discount.order_items.exists()
                        or discount.sales_invoices.exists()
                    ):
                        in_use = True
                    else:
                        in_use = False
                        before = {
                            "name_en": discount.name_en,
                            "name_ar": discount.name_ar,
                            "percentage": str(discount.percentage),
                            "role_ids": list(
                                discount.roles.values_list("pk", flat=True)
                            ),
                            "is_active": discount.is_active,
                        }
                        RestaurantAuditService.record(
                            action="modified_discount_deleted",
                            entity_type="modified_discount",
                            entity_id=discount.pk,
                            branch=branch,
                            actor=request.user,
                            before=before,
                        )
                        discount.delete()
            except ProtectedError:
                in_use = True
            if in_use:
                messages.error(
                    request,
                    "This discount is used in sales records and cannot be deleted.",
                )
                return redirect("restaurant:modified_discounts")
            messages.success(request, "Discount deleted.")
            return redirect("restaurant:modified_discounts")

        if request.POST.get("action") in ("activate", "deactivate"):
            discount = get_object_or_404(
                queryset,
                pk=request.POST.get("discount_id"),
            )
            is_active = request.POST["action"] == "activate"
            if discount.is_active != is_active:
                before = {
                    "is_active": discount.is_active,
                    "name_en": discount.name_en,
                    "percentage": str(discount.percentage),
                }
                with transaction.atomic():
                    discount.is_active = is_active
                    discount.save(update_fields=("is_active",))
                    RestaurantAuditService.record(
                        action=(
                            "modified_discount_activated"
                            if is_active
                            else "modified_discount_deactivated"
                        ),
                        entity_type="modified_discount",
                        entity_id=discount.pk,
                        branch=branch,
                        actor=request.user,
                        before=before,
                        after={"is_active": is_active},
                    )
            messages.success(
                request,
                "Discount activated." if is_active else "Discount deactivated.",
            )
            return redirect("restaurant:modified_discounts")

        discount_id = request.POST.get("discount_id")
        instance = (
            get_object_or_404(queryset, pk=discount_id)
            if discount_id
            else None
        )
        before = (
            {
                "name_en": instance.name_en,
                "name_ar": instance.name_ar,
                "percentage": str(instance.percentage),
                "role_ids": list(instance.roles.values_list("pk", flat=True)),
            }
            if instance
            else {}
        )
        form = ModifiedDiscountForm(
            request.POST,
            instance=instance,
            company=branch.company,
        )
        if form.is_valid():
            with transaction.atomic():
                discount = form.save(commit=False)
                discount.company = branch.company
                discount.save()
                form.save_m2m()
                RestaurantAuditService.record(
                    action=(
                        "modified_discount_updated"
                        if instance
                        else "modified_discount_created"
                    ),
                    entity_type="modified_discount",
                    entity_id=discount.pk,
                    branch=branch,
                    actor=request.user,
                    before=before,
                    after={
                        "name_en": discount.name_en,
                        "name_ar": discount.name_ar,
                        "percentage": str(discount.percentage),
                        "role_ids": list(
                            discount.roles.values_list("pk", flat=True)
                        ),
                    },
                )
            messages.success(request, "Discount saved.")
            return redirect("restaurant:modified_discounts")
    else:
        edit_id = request.GET.get("edit")
        instance = (
            get_object_or_404(queryset, pk=edit_id)
            if edit_id
            else None
        )
        form = ModifiedDiscountForm(
            instance=instance,
            company=branch.company,
        )

    return render(
        request,
        "restaurant/modified_discounts.html",
        {
            "form": form,
            "editing_discount": instance,
            "discounts": queryset.order_by("-is_active", "display_order", "pk"),
        },
    )


def audit_permission_failure(action):
    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            try:
                return view(request, *args, **kwargs)
            except PermissionDenied:
                RestaurantAuditService.record(
                    action="permission_denied",
                    entity_type="restaurant_operation",
                    branch=getattr(request, "branch", None),
                    actor=(
                        request.user
                        if request.user.is_authenticated
                        else None
                    ),
                    ip_address=request.META.get("REMOTE_ADDR"),
                    details={
                        "attempted_action": action,
                        "path": request.path,
                        "order_id": kwargs.get("order_id"),
                        "item_id": kwargs.get("item_id"),
                    },
                )
                raise

        return wrapped

    return decorator


def _record_operation_failure(
    request,
    *,
    action,
    entity_type,
    entity_id=None,
    error,
    order_id=None,
    manager_username="",
    manager_pin="",
):
    RestaurantAuditService.record(
        action=f"{action}_failed",
        entity_type=entity_type,
        entity_id=entity_id,
        branch=getattr(request, "branch", None),
        actor=(
            request.user
            if request.user.is_authenticated
            else None
        ),
        ip_address=request.META.get("REMOTE_ADDR"),
        details={
            "order_id": order_id,
            "error": str(error),
        },
    )
    if (
        manager_username
        and manager_pin
        and any(
            marker in str(error).casefold()
            for marker in (
                "manager pin",
                "manager approval",
                "approval could not be verified",
            )
        )
    ):
        RestaurantManagerApprovalService.record_failed_attempt(
            manager_username=manager_username,
            branch=getattr(request, "branch", None),
            actor=(
                request.user
                if request.user.is_authenticated
                else None
            ),
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            ip_address=request.META.get("REMOTE_ADDR"),
        )


def _available_menu_items():
    return (
        RestaurantMenuItem.objects
        .filter(
            is_available=True,
            product__is_active=True,
            category__is_active=True,
        )
        .select_related("product", "category", "category__major_category")
        .prefetch_related(
            "modifier_groups__options",
        )
        .order_by("category__display_order", "display_order", "product__name")
    )


def _digital_menu_items(company):
    return list(
        RestaurantMenuItem._base_manager
        .filter(
            company=company,
            product__is_active=True,
            category__is_active=True,
            category__company=company,
        )
        .select_related("product", "category", "category__major_category")
        .order_by(
            "category__display_order",
            "display_order",
            "product__name",
            "pk",
        )
    )


def _configured_menu_categories(config):
    categories = config.get("categories", {})
    if not isinstance(categories, dict):
        raise ValidationError(_("The digital menu category configuration is invalid."))
    for category_id, order in categories.items():
        if (
            not isinstance(category_id, str)
            or not category_id.isdecimal()
            or isinstance(order, bool)
            or not isinstance(order, int)
            or order < 0
            or order > 2147483647
        ):
            raise ValidationError(_("The digital menu category configuration is invalid."))
    return categories


def _configured_menu_items(config):
    if (
        not isinstance(config, dict)
        or config.get("version") != 1
        or config.get("theme") not in DIGITAL_MENU_THEMES
        or not isinstance(config.get("items"), dict)
    ):
        raise ValidationError(_("The digital menu configuration is invalid."))
    _configured_menu_categories(config)
    for item_id, item_config in config["items"].items():
        if (
            not isinstance(item_id, str)
            or not item_id.isdecimal()
            or not isinstance(item_config, dict)
            or not isinstance(item_config.get("visible"), bool)
            or isinstance(item_config.get("order"), bool)
            or not isinstance(item_config.get("order"), int)
            or item_config["order"] < 0
        ):
            raise ValidationError(_("The digital menu item configuration is invalid."))
    return config["items"]


def _digital_menu_initial_config(setting, menu_items):
    source = (
        setting.digital_menu_draft_config
        if setting.digital_menu_draft_config is not None
        else setting.digital_menu_published_config
    )
    published_config = setting.digital_menu_published_config
    source_items = _configured_menu_items(source) if source is not None else {}
    published_items = (
        _configured_menu_items(published_config)
        if published_config is not None
        else {}
    )
    source_categories = (
        _configured_menu_categories(source)
        if source is not None
        else {}
    )
    published_categories = (
        _configured_menu_categories(published_config)
        if published_config is not None
        else {}
    )
    theme = source.get("theme", "classic") if isinstance(source, dict) else "classic"
    if theme not in DIGITAL_MENU_THEMES:
        raise ValidationError(_("The digital menu theme is invalid."))

    item_config = {}
    for menu_item in menu_items:
        item_id = str(menu_item.pk)
        saved = source_items.get(item_id) or published_items.get(item_id)
        if saved is not None:
            if (
                not isinstance(saved, dict)
                or not isinstance(saved.get("visible"), bool)
                or isinstance(saved.get("order"), bool)
                or not isinstance(saved.get("order"), int)
                or saved["order"] < 0
            ):
                raise ValidationError(_("The digital menu item configuration is invalid."))
            item_config[item_id] = {
                "visible": saved["visible"],
                "order": saved["order"],
            }
        else:
            item_config[item_id] = {
                "visible": menu_item.show_on_customer_menu,
                "order": max(menu_item.display_order, 0),
            }

    category_config = {}
    for menu_item in menu_items:
        category_id = str(menu_item.category_id)
        if category_id in category_config:
            continue
        saved_order = source_categories.get(category_id)
        if saved_order is None:
            saved_order = published_categories.get(category_id)
        category_config[category_id] = (
            saved_order
            if saved_order is not None
            else max(menu_item.category.display_order, 0)
        )
    return {
        "version": 1,
        "theme": theme,
        "categories": category_config,
        "items": item_config,
    }


def _menu_theme(config):
    return config["theme"] if config is not None else "classic"


def _customer_menu_data(table, config, preview=False):
    company = table.branch.company
    published_items = (
        _configured_menu_items(config)
        if config is not None
        else None
    )
    published_categories = (
        _configured_menu_categories(config)
        if config is not None
        else {}
    )
    menu_items_query = (
        RestaurantMenuItem._base_manager
        .filter(
            company=company,
            is_available=True,
            product__is_active=True,
            category__is_active=True,
            category__company=company,
        )
        .select_related("product", "category", "category__major_category")
        .prefetch_related(
            Prefetch(
                "modifier_groups",
                queryset=MenuModifierGroup._base_manager.filter(
                    is_active=True,
                ).prefetch_related(
                    Prefetch(
                        "options",
                        queryset=MenuModifierOption._base_manager.filter(
                            is_active=True,
                        ),
                    ),
                ),
            ),
        )
    )
    if published_items is None:
        menu_items = list(
            menu_items_query.filter(show_on_customer_menu=True).order_by(
                "category__display_order",
                "display_order",
                "product__name",
                "pk",
            )
        )
    else:
        visible_ids = {
            int(item_id)
            for item_id, item_config in published_items.items()
            if item_config.get("visible") is True
            and item_id.isdecimal()
        }
        menu_items = list(menu_items_query.filter(pk__in=visible_ids))
        menu_items.sort(
            key=lambda menu_item: (
                published_categories.get(
                    str(menu_item.category_id),
                    menu_item.category.display_order,
                ),
                published_items[str(menu_item.pk)]["order"],
                menu_item.product.name.casefold(),
                menu_item.pk,
            )
        )

    categories_by_id = {}
    for menu_item in menu_items:
        category_group = categories_by_id.setdefault(
            menu_item.category_id,
            {"category": menu_item.category, "items": []},
        )
        category_group["items"].append(menu_item)

    setting = SystemSetting._base_manager.filter(company=company).first()
    restaurant_name = (
        setting.brand_name.strip() or setting.company_name
        if setting
        else company.name
    )
    return {
        "table": table,
        "menu_items": menu_items,
        "menu_categories": list(categories_by_id.values()),
        "enable_self_ordering": bool(
            setting
            and setting.enable_self_ordering
            and not preview
        ),
        "restaurant_name": restaurant_name,
        "currency": setting.currency if setting else "EGP",
        "menu_theme": _menu_theme(config),
        "preview": preview,
    }


def _qr_code_data_uri(value):
    qr_image = qrcode.make(value)
    output = BytesIO()
    qr_image.save(output, format="PNG")
    return "data:image/png;base64," + base64.b64encode(
        output.getvalue(),
    ).decode("ascii")


@require_GET
def customer_menu_view(request, table_uuid):
    table = get_object_or_404(
        RestaurantTable._base_manager.select_related("branch__company"),
        qr_code_uuid=table_uuid,
    )
    setting = SystemSetting._base_manager.filter(
        company=table.branch.company,
    ).first()
    config = setting.digital_menu_published_config if setting else None
    return render(
        request,
        "restaurant/customer_menu.html",
        _customer_menu_data(table, config),
    )


@login_required
@require_authority("restaurant.manage_digital_menu")
@require_http_methods(["GET", "POST"])
def digital_menu_studio(request):
    branch = _require_branch(request)
    setting = SystemSetting.objects.filter(
        company=branch.company,
    ).order_by("pk").first()
    if setting is None:
        messages.error(request, _("Company settings are required to manage the digital menu."))
        return redirect("restaurant:menu")

    menu_items = _digital_menu_items(branch.company)
    tables = RestaurantTable.objects.filter(
        branch=branch,
        is_active=True,
    ).select_related("section").order_by(
        "section__display_order",
        "display_order",
        "name",
    )
    initial_config = _digital_menu_initial_config(setting, menu_items)

    initial = {"theme": initial_config["theme"]}
    first_table = tables.first()
    if first_table is not None:
        initial["table"] = first_table.pk
    form = DigitalMenuStudioForm(
        request.POST if request.method == "POST" else None,
        menu_items=menu_items,
        tables=tables,
        initial_config=initial_config,
        initial=initial,
    )
    preview_url = ""
    preview_qr = ""
    if request.method == "POST" and form.is_valid():
        action = request.POST.get("action", "")
        config = form.menu_config()
        selected_table = form.cleaned_data["table"]
        if action == "preview_draft" and selected_table is None:
            form.add_error("table", _("Choose a table to preview its QR code."))
        elif action not in {"save_draft", "preview_draft", "publish"}:
            form.add_error(None, _("Choose a valid menu action."))
        else:
            with transaction.atomic():
                locked_setting = (
                    SystemSetting.objects.select_for_update()
                    .get(pk=setting.pk, company=branch.company)
                )
                if action == "publish":
                    previous_config = locked_setting.digital_menu_published_config
                    locked_setting.digital_menu_draft_config = config
                    locked_setting.digital_menu_published_config = config
                    locked_setting.save(update_fields=(
                        "digital_menu_draft_config",
                        "digital_menu_published_config",
                    ))
                    AuditLog.objects.create(
                        branch=branch,
                        actor=request.user,
                        action="digital_menu_published",
                        entity_type="digital_menu",
                        entity_id=locked_setting.pk,
                        before=previous_config or {},
                        after=config,
                        ip_address=request.META.get("REMOTE_ADDR"),
                    )
                else:
                    locked_setting.digital_menu_draft_config = config
                    locked_setting.save(update_fields=(
                        "digital_menu_draft_config",
                    ))
                setting.digital_menu_draft_config = config
                if action == "publish":
                    setting.digital_menu_published_config = config

            if action == "publish":
                messages.success(request, _("Digital menu published."))
                return redirect("restaurant:digital_menu_studio")
            if action == "save_draft":
                messages.success(request, _("Digital menu draft saved."))
                return redirect("restaurant:digital_menu_studio")
            messages.success(request, _("Digital menu draft saved."))
            initial_config = config
            if action == "preview_draft":
                token = signing.dumps(
                    {
                        "table_uuid": str(selected_table.qr_code_uuid),
                        "company_id": str(branch.company_id),
                    },
                    salt=DIGITAL_MENU_PREVIEW_SALT,
                    compress=True,
                )
                preview_url = request.build_absolute_uri(
                    reverse(
                        "restaurant:digital_menu_preview",
                        kwargs={"token": token},
                    ),
                )
                preview_qr = _qr_code_data_uri(preview_url)

    menu_categories = []
    categories_by_id = {}
    for menu_item in menu_items:
        item_id = str(menu_item.pk)
        menu_item.studio_visible_field = form[f"visible_{item_id}"]
        menu_item.studio_order_field = form[f"order_{item_id}"]
        category_group = categories_by_id.setdefault(
            menu_item.category_id,
            {"category": menu_item.category, "items": []},
        )
        category_group["items"].append(menu_item)
    menu_categories = list(categories_by_id.values())
    for category_group in menu_categories:
        category_id = str(category_group["category"].pk)
        category_group["studio_order_field"] = form[
            f"category_order_{category_id}"
        ]
        category_group["items"].sort(
            key=lambda item: (
                (
                    form.cleaned_data[f"order_{item.pk}"]
                    if form.is_valid()
                    else initial_config["items"][str(item.pk)]["order"]
                ),
                item.product.name.casefold(),
                item.pk,
            ),
        )
    menu_categories.sort(
        key=lambda category_group: (
            (
                form.cleaned_data[
                    f"category_order_{category_group['category'].pk}"
                ]
                if form.is_valid()
                and form.cleaned_data[
                    f"category_order_{category_group['category'].pk}"
                ] is not None
                else initial_config["categories"][
                    str(category_group["category"].pk)
                ]
            ),
            category_group["category"].name_ar.casefold(),
            category_group["category"].pk,
        ),
    )
    major_category_filter_priority = {"food": 0, "beverages": 1}
    major_categories_by_id = {}
    for category_group in menu_categories:
        major_category = category_group["category"].major_category
        if (
            major_category
            and major_category.is_active
            and major_category.name.casefold() in major_category_filter_priority
        ):
            major_categories_by_id[major_category.pk] = major_category
    major_category_filters = sorted(
        major_categories_by_id.values(),
        key=lambda major_category: (
            major_category_filter_priority[major_category.name.casefold()],
            major_category.pk,
        ),
    )
    return render(
        request,
        "restaurant/digital_menu_studio.html",
        {
            "form": form,
            "menu_categories": menu_categories,
            "major_category_filters": major_category_filters,
            "preview_url": preview_url,
            "preview_qr": preview_qr,
            "published": setting.digital_menu_published_config is not None,
            "draft": (
                setting.digital_menu_draft_config is not None
                and setting.digital_menu_draft_config
                != setting.digital_menu_published_config
            ),
        },
    )


@require_GET
@never_cache
def digital_menu_preview(request, token):
    try:
        payload = signing.loads(
            token,
            salt=DIGITAL_MENU_PREVIEW_SALT,
            max_age=DIGITAL_MENU_PREVIEW_MAX_AGE,
        )
    except (BadSignature, SignatureExpired):
        raise PermissionDenied(_("This menu preview has expired or is invalid."))
    table = get_object_or_404(
        RestaurantTable._base_manager.select_related("branch__company"),
        qr_code_uuid=payload.get("table_uuid"),
        branch__company_id=payload.get("company_id"),
        is_active=True,
        branch__is_active=True,
        branch__company__is_active=True,
    )
    setting = SystemSetting._base_manager.filter(
        company_id=table.branch.company_id,
    ).first()
    if setting is None or setting.digital_menu_draft_config is None:
        raise PermissionDenied(_("There is no saved digital menu draft to preview."))
    response = render(
        request,
        "restaurant/customer_menu.html",
        _customer_menu_data(
            table,
            setting.digital_menu_draft_config,
            preview=True,
        ),
    )
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Referrer-Policy"] = "no-referrer"
    return response


def _customer_order_error(message, status):
    return JsonResponse({"error": message}, status=status)


def _positive_customer_order_id(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.isdecimal():
        parsed = int(value)
        return parsed if parsed > 0 else None
    return None


def _customer_order_tracking_data(order):
    items = list(order.items.all())
    active_items = [item for item in items if not item.is_voided]

    if (
        order.status in (
            RestaurantOrder.Status.CANCELLED,
            RestaurantOrder.Status.VOIDED,
        )
        or order.financial_status == RestaurantOrder.FinancialStatus.VOIDED
    ):
        status = "cancelled"
    elif (
        order.status == RestaurantOrder.Status.COMPLETED
        or (
            active_items
            and all(
                item.kitchen_status in (
                    RestaurantOrderItem.KitchenStatus.READY,
                    RestaurantOrderItem.KitchenStatus.SERVED,
                )
                for item in active_items
            )
        )
    ):
        status = "ready"
    elif (
        any(
            item.kitchen_status != RestaurantOrderItem.KitchenStatus.NEW
            for item in active_items
        )
        or any(
            ticket.status == KitchenTicket.Status.QUEUED
            and not ticket.is_void_ticket
            for ticket in order.kitchen_tickets.all()
        )
    ):
        status = "preparing"
    else:
        status = "pending_review"

    cancellation_reason = ""
    if status == "cancelled":
        reason = RestaurantVoidReason.objects.filter(
            code=order.void_reason,
            is_active=True,
        ).first()
        language = get_language() or "en"
        reason_label = (
            reason.label_ar
            if language.startswith("ar") and reason and reason.label_ar
            else reason.label_en
            if reason
            else order.void_reason
        )
        cancellation_reason = ": ".join(
            part
            for part in (reason_label, order.void_reason_details.strip())
            if part
        )

    status_labels = {
        "pending_review": _("Pending Review"),
        "preparing": _("Preparing / Kitchen"),
        "ready": _("Ready"),
        "cancelled": _("Cancelled / Voided"),
    }
    return {
        "order_number": order.order_number,
        "table_name": (
            order.table_name_snapshot
            or (order.table.name if order.table_id else "")
        ),
        "status": status,
        "status_label": status_labels[status],
        "items": [
            {
                "name": item.item_name,
                "quantity": format(item.quantity, "f"),
                "is_voided": item.is_voided,
            }
            for item in items
        ],
        "cancellation_reason": cancellation_reason,
        "is_terminal": status in ("ready", "cancelled"),
    }


def _get_customer_tracking_order(order_uuid):
    return get_object_or_404(
        RestaurantOrder._base_manager
        .select_related("table")
        .prefetch_related("items", "kitchen_tickets"),
        tracking_uuid=order_uuid,
        source=RestaurantOrder.Source.QR,
    )


@never_cache
@require_GET
def customer_order_status(request, order_uuid):
    order = _get_customer_tracking_order(order_uuid)
    return render(
        request,
        "restaurant/customer_order_status.html",
        {
            "tracking": _customer_order_tracking_data(order),
            "voided_label": _("Voided"),
            "status_api_url": reverse(
                "restaurant:api_customer_order_status",
                kwargs={"order_uuid": order.tracking_uuid},
            ),
        },
    )


@never_cache
@require_GET
def api_customer_order_status(request, order_uuid):
    order = _get_customer_tracking_order(order_uuid)
    return JsonResponse(_customer_order_tracking_data(order))


@login_required
@require_any_authority("restaurant.access", "restaurant.manage_orders")
@require_GET
def api_pending_qr_order_count(request):
    branch = _require_branch(request)
    pending_count = (
        RestaurantOrder._base_manager
        .filter(
            branch=branch,
            source=RestaurantOrder.Source.QR,
            status=RestaurantOrder.Status.DRAFT,
        )
        .count()
    )
    return JsonResponse({
        "pending_count": pending_count,
    })


def api_submit_order(request):
    if request.method != "POST":
        return _customer_order_error("POST requests are required.", 405)
    if request.content_type != "application/json":
        return _customer_order_error("Submit order data as JSON.", 415)
    if len(request.body) > CUSTOMER_ORDER_MAX_BODY_BYTES:
        return _customer_order_error("The order is too large.", 413)

    try:
        payload = json.loads(request.body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _customer_order_error("The order data is not valid JSON.", 400)
    if (
        not isinstance(payload, dict)
        or set(payload) != {"table_uuid", "items"}
        or not isinstance(payload["table_uuid"], str)
        or not isinstance(payload["items"], list)
        or not payload["items"]
        or len(payload["items"]) > CUSTOMER_ORDER_MAX_LINES
    ):
        return _customer_order_error("The order data is invalid.", 400)

    try:
        table_uuid = uuid.UUID(payload["table_uuid"])
    except (ValueError, TypeError, AttributeError):
        return _customer_order_error("The table is invalid.", 400)

    lines = []
    menu_item_ids = set()
    for submitted_line in payload["items"]:
        if not isinstance(submitted_line, dict) or set(submitted_line) - {
            "menu_item_id",
            "quantity",
            "modifier_option_ids",
            "notes",
        }:
            return _customer_order_error("An order item is invalid.", 400)
        menu_item_id = _positive_customer_order_id(
            submitted_line.get("menu_item_id"),
        )
        if menu_item_id is None:
            return _customer_order_error("A selected menu item is invalid.", 400)
        try:
            quantity = Decimal(str(submitted_line.get("quantity")))
        except (InvalidOperation, TypeError, ValueError):
            return _customer_order_error("An item quantity is invalid.", 400)
        if (
            not quantity.is_finite()
            or quantity <= 0
            or quantity.as_tuple().exponent < -2
        ):
            return _customer_order_error(
                "Item quantities must be positive and have at most two decimals.",
                400,
            )
        submitted_modifier_ids = submitted_line.get(
            "modifier_option_ids",
            [],
        )
        if not isinstance(submitted_modifier_ids, list):
            return _customer_order_error(
                "Modifier selections are invalid.",
                400,
            )
        modifier_option_ids = []
        for value in submitted_modifier_ids:
            option_id = _positive_customer_order_id(value)
            if option_id is None or option_id in modifier_option_ids:
                return _customer_order_error(
                    "Modifier selections are invalid.",
                    400,
                )
            modifier_option_ids.append(option_id)
        submitted_notes = submitted_line.get("notes", "")
        if not isinstance(submitted_notes, str):
            return _customer_order_error("Item notes are invalid.", 400)
        submitted_notes = submitted_notes.strip()
        if len(submitted_notes) > 500:
            return _customer_order_error(
                "Item notes must be 500 characters or fewer.",
                400,
            )
        lines.append({
            "menu_item_id": menu_item_id,
            "quantity": str(quantity),
            "modifier_option_ids": modifier_option_ids,
            "notes": submitted_notes,
        })
        menu_item_ids.add(menu_item_id)

    with transaction.atomic():
        try:
            table = (
                RestaurantTable._base_manager
                .select_related("branch__company")
                .get(
                    qr_code_uuid=table_uuid,
                    is_active=True,
                    branch__is_active=True,
                    branch__company__is_active=True,
                )
            )
        except RestaurantTable.DoesNotExist:
            return _customer_order_error("The table is not available.", 404)

        setting = SystemSetting._base_manager.select_for_update().filter(
            company_id=table.branch.company_id,
        ).first()
        if setting is None or not setting.enable_self_ordering:
            return _customer_order_error(
                "Self-ordering is not enabled.",
                403,
            )

        open_day = (
            OpenOfDay._base_manager
            .select_for_update()
            .filter(
                branch=table.branch,
                status="OPEN",
                business_date__isnull=False,
            )
            .order_by("-business_date", "-pk")
            .first()
        )
        if open_day is None:
            return _customer_order_error(
                "Ordering is unavailable while the business day is closed.",
                409,
            )
        open_till = (
            TillSession._base_manager
            .select_for_update()
            .filter(
                branch=table.branch,
                status="OPEN",
                business_date=open_day.business_date,
            )
            .order_by("opened_at", "pk")
            .first()
        )
        if open_till is None:
            return _customer_order_error(
                "Ordering is unavailable until a cashier opens a till.",
                409,
            )

        try:
            table = (
                RestaurantTable._base_manager
                .select_for_update()
                .select_related("branch__company")
                .get(
                    pk=table.pk,
                    qr_code_uuid=table_uuid,
                    is_active=True,
                    branch__is_active=True,
                    branch__company__is_active=True,
                )
            )
        except RestaurantTable.DoesNotExist:
            return _customer_order_error("The table is not available.", 404)

        if RestaurantOrder._base_manager.filter(
            branch=table.branch,
            table=table,
            status__in=OPEN_ORDER_STATUSES,
        ).exists():
            return _customer_order_error(
                _("You already have an open order. Please wait for the cashier."),
                409,
            )

        published_menu_items = (
            _configured_menu_items(setting.digital_menu_published_config)
            if setting.digital_menu_published_config is not None
            else None
        )
        menu_item_query = (
            RestaurantMenuItem._base_manager
            .select_for_update()
            .filter(
                company_id=table.branch.company_id,
                pk__in=menu_item_ids,
                is_available=True,
                product__is_active=True,
                category__is_active=True,
                category__company_id=table.branch.company_id,
            )
        )
        if published_menu_items is None:
            menu_item_query = menu_item_query.filter(
                show_on_customer_menu=True,
            )
        else:
            published_item_ids = {
                int(item_id)
                for item_id, item_config in published_menu_items.items()
                if item_config["visible"]
            }
            menu_item_query = menu_item_query.filter(
                pk__in=published_item_ids,
            )
        available_menu_item_ids = set(
            menu_item_query.values_list("pk", flat=True)
        )
        if available_menu_item_ids != menu_item_ids:
            return _customer_order_error(
                "One or more selected items are no longer available.",
                400,
            )

        branch_token = set_active_branch(table.branch)
        try:
            try:
                order = RestaurantOrderService.create_order(
                    order_type=RestaurantOrder.OrderType.DINE_IN,
                    table_id=table.pk,
                    lines=lines,
                    source=RestaurantOrder.Source.QR,
                    business_date=open_day.business_date,
                    ip_address=request.META.get("REMOTE_ADDR"),
                )
            except RestaurantServiceError as error:
                return _customer_order_error(str(error), 400)

            RestaurantAuditService.record(
                action="qr_order_submitted",
                entity_type="restaurant_order",
                entity_id=order.pk,
                branch=table.branch,
                ip_address=request.META.get("REMOTE_ADDR"),
                details={
                    "order_number": order.order_number,
                    "table_id": table.pk,
                    "business_date": open_day.business_date.isoformat(),
                    "item_count": len(lines),
                },
            )
        finally:
            reset_active_branch(branch_token)

    return JsonResponse(
        {
            "success": True,
            "message": "Your order was sent to the cashier for review.",
            "order_number": order.order_number,
            "order_uuid": str(order.tracking_uuid),
            "status_url": reverse(
                "restaurant:customer_order_status",
                kwargs={"order_uuid": order.tracking_uuid},
            ),
        },
        status=201,
    )


@login_required
@require_authority("dashboard.view")
def dashboard(request):
    branch = _require_branch(request)
    today = timezone.localdate()
    setting = SystemSetting.objects.filter(company=branch.company).first()

    dashboard_scope = report_scope(request, "dashboard.view")
    available_branches = [
        item
        for item in dashboard_scope["branches"]
        if item.company_id == branch.company_id
    ]
    requested_branch = request.GET.get("branch", "").strip()
    if requested_branch == "all":
        selected_branches = available_branches
        branch_value = "all"
    elif requested_branch:
        selected = next(
            (
                item
                for item in available_branches
                if str(item.pk) == requested_branch
            ),
            None,
        )
        if selected is None:
            raise PermissionDenied("You do not have permission to view this branch.")
        selected_branches = [selected]
        branch_value = selected.pk
    else:
        selected = next(
            (item for item in available_branches if item.pk == branch.pk),
            None,
        )
        if selected is None:
            raise PermissionDenied("You do not have permission to view this branch.")
        selected_branches = [selected]
        branch_value = selected.pk

    if not selected_branches:
        raise PermissionDenied("No authorized branches are available.")

    current_dates = {
        item.pk: current_business_date(item)
        for item in selected_branches
    }
    requested_start = request.GET.get("from", "")
    requested_end = request.GET.get("to", "")
    date_selection_explicit = False
    if requested_start or requested_end:
        try:
            start_date = date.fromisoformat(requested_start or requested_end)
            end_date = date.fromisoformat(requested_end or requested_start)
        except ValueError:
            messages.error(request, _("Select a valid calendar date."))
        else:
            date_selection_explicit = True
            if start_date > end_date:
                start_date, end_date = end_date, start_date
    if not date_selection_explicit:
        start_date = min(current_dates.values())
        end_date = max(current_dates.values())

    branch_date_scopes = [
        {
            "branch": item,
            "date_from": (
                start_date
                if date_selection_explicit
                else current_dates[item.pk]
            ),
            "date_to": (
                end_date
                if date_selection_explicit
                else current_dates[item.pk]
            ),
        }
        for item in selected_branches
    ]
    date_scope_query = Q()
    for date_scope in branch_date_scopes:
        date_scope_query |= Q(
            branch_id=date_scope["branch"].pk,
            till_session__business_date__range=(
                date_scope["date_from"],
                date_scope["date_to"],
            ),
        )

    restaurant_sales = SalesInvoice._base_manager.filter(
        branch_id__in=[item.pk for item in selected_branches],
        restaurant_order__isnull=False,
    )
    posted_sales = restaurant_sales.filter(
        is_posted=True,
        is_cancelled=False,
        restaurant_order__financial_status=RestaurantOrder.FinancialStatus.PAID,
    )
    period_sales = posted_sales.filter(
        till_session__isnull=False,
    ).filter(date_scope_query)
    period_sales_metrics = period_sales.aggregate(
        gross_sales=Sum("invoice_total"),
        discounts_total=Sum("discount_amount"),
        service_total=Sum("charge_amount"),
        taxes_total=Sum("vat_amount"),
        payment_inflows=Sum("net_total"),
    )
    comp_items = RestaurantOrderItem._base_manager.filter(
        order__sales_invoice__in=period_sales,
        is_comped=True,
        is_voided=False,
    )
    comp_amount = sum(
        (
            item.quantity
            * (item.comp_original_unit_price or item.unit_price)
            for item in comp_items
        ),
        Decimal("0.00"),
    )
    from reports.services import (
        ReportingService,
        canonical_financial_figures,
        display_decimal,
        returns_summary,
    )

    date_filters = {
        "date_from": start_date,
        "date_to": end_date,
        "valid": True,
    }
    discount_total = Decimal("0.00")
    return_rows = []
    return_totals = defaultdict(Decimal)
    for date_scope in branch_date_scopes:
        scope_filters = {
            "date_from": date_scope["date_from"],
            "date_to": date_scope["date_to"],
            "valid": True,
        }
        scope_branch_ids = (date_scope["branch"].pk,)
        discount_total += ReportingService.discounts_summary(
            scope_filters,
            branch_ids=scope_branch_ids,
        )["total"]
        scope_returns = returns_summary(
            scope_filters,
            branch_ids=scope_branch_ids,
        )
        return_rows.extend(scope_returns["rows"])
        for key, value in scope_returns["totals"].items():
            return_totals[key] += value
    return_data = {
        "rows": return_rows,
        "totals": dict(return_totals),
    }
    discount_summary = {"total": discount_total}
    returns_count = return_data["totals"]["return_count"]
    returns_total = return_data["totals"]["return_total"]
    returns_net = return_data["totals"]["return_net"]
    return_service = return_data["totals"]["return_service"]
    return_tax = return_data["totals"]["return_tax"]
    figures = canonical_financial_figures(
        gross_sales=(period_sales_metrics["gross_sales"] or Decimal("0.00"))
        + comp_amount,
        discounts=period_sales_metrics["discounts_total"],
        comps=comp_amount,
        return_net=returns_net,
        service=period_sales_metrics["service_total"],
        return_service=return_service,
        taxes=period_sales_metrics["taxes_total"],
        return_taxes=return_tax,
        payment_inflows=period_sales_metrics["payment_inflows"],
        refunds=returns_total,
    )
    selected_branch_ids = [item.pk for item in selected_branches]
    can_view_average_check = all(
        _has_authority_for_branches(request.user, permission, selected_branch_ids)
        for permission in ("reports.view_sales", "pos.view_till_variance")
    )
    average_check = None
    if can_view_average_check:
        average_check_order_count = 0
        average_check_net_sales = Decimal("0.00")
        for date_scope in branch_date_scopes:
            scope_summary = ReportingService.average_check_summary(
                {
                    "date_from": date_scope["date_from"],
                    "date_to": date_scope["date_to"],
                    "valid": True,
                },
                {"active": False, "valid": True},
                branch_ids=(date_scope["branch"].pk,),
            )
            average_check_order_count += scope_summary["order_count"]
            average_check_net_sales += scope_summary["net_sales"]
        average_check = {
            "order_count": average_check_order_count,
            "net_sales": average_check_net_sales,
            "average_check_value": display_decimal(
                average_check_net_sales / average_check_order_count
                if average_check_order_count
                else Decimal("0.00"),
                2,
            ),
        }
    net_sales_total = figures["net_sales"]
    net_payments_total = figures["net_payments"]
    taxes_total = figures["taxes"]
    service_total = figures["service"]
    hourly_totals = {
        hour: Decimal("0.00")
        for hour in range(24)
    }
    # Dashboard hourly sales use the settled invoice time.
    settled_invoice_rows = (
        period_sales
        .annotate(settlement_time=Max("restaurant_order__payments__created_at"))
        .values(
            "net_total",
            "charge_amount",
            "vat_amount",
            "settlement_time",
        )
    )
    cairo_timezone = ZoneInfo("Africa/Cairo")
    for row in settled_invoice_rows:
        if row["settlement_time"] is None:
            continue
        settlement_hour = timezone.localtime(
            row["settlement_time"],
            cairo_timezone,
        ).hour
        hourly_totals[settlement_hour] += (
            row["net_total"]
            - row["charge_amount"]
            - row["vat_amount"]
        )
    for row in return_data["rows"]:
        return_hour = timezone.localtime(
            row["time"],
            cairo_timezone,
        ).hour
        hourly_totals[return_hour] -= row["net"]
    can_view_voids = _has_authority_for_branches(
        request.user,
        "reports.view_voids_returns",
        selected_branch_ids,
    )
    voids_total = Decimal("0.00")
    voids_count = 0
    if can_view_voids:
        void_rows = []
        for date_scope in branch_date_scopes:
            void_rows.extend(
                ReportingService.voids_summary(
                    {
                        "date_from": date_scope["date_from"],
                        "date_to": date_scope["date_to"],
                        "valid": True,
                    },
                    branch_ids=(date_scope["branch"].pk,),
                )["rows"]
            )
        restaurant_voids = [
            row for row in void_rows if row["restaurant_void"]
        ]
        voids_total = sum(
            (row["void_net"] for row in restaurant_voids),
            Decimal("0.00"),
        )
        voids_count = len({
            row["operation_key"] for row in restaurant_voids
        })
    active_hourly_sales = [
        {
            "hour": hour,
            "label": f"{hour:02d}:00",
            "amount": amount,
        }
        for hour, amount in hourly_totals.items()
        if amount
    ]
    peak_hourly_sales = max(
        (row["amount"] for row in active_hourly_sales if row["amount"] > 0),
        default=Decimal("0.00"),
    )
    max_hourly_magnitude = max(
        (abs(row["amount"]) for row in active_hourly_sales),
        default=Decimal("0.00"),
    )
    for row in active_hourly_sales:
        row["is_peak"] = row["amount"] > 0 and row["amount"] == peak_hourly_sales
        row["is_negative"] = row["amount"] < 0
        row["bar_height"] = (
            max(
                6,
                int(abs(row["amount"]) * 100 / max_hourly_magnitude),
            )
            if max_hourly_magnitude
            else 0
        )
        row["amount_display"] = f"{row['amount'].quantize(Decimal('1'), rounding=ROUND_HALF_UP):,f}"
    payment_amounts = defaultdict(lambda: Decimal("0.00"))
    tender_invoice_ids = RestaurantPaymentTender._base_manager.filter(
        payment__order__sales_invoice__in=period_sales,
        payment__order__financial_status=RestaurantOrder.FinancialStatus.PAID,
    ).values_list(
        "payment__order__sales_invoice_id",
        flat=True,
    )
    for row in (
        RestaurantPaymentTender._base_manager
        .filter(
            payment__order__sales_invoice__in=period_sales,
            payment__order__financial_status=RestaurantOrder.FinancialStatus.PAID,
        )
        .values("payment_type")
        .annotate(amount=Sum("amount"))
    ):
        payment_amounts[row["payment_type"]] += row["amount"] or Decimal("0.00")
    legacy_payments = (
        period_sales.exclude(pk__in=tender_invoice_ids)
        .values("payment_type")
        .annotate(amount=Sum("payment_amount"))
    )
    for row in legacy_payments:
        method = row["payment_type"]
        if method == "mixed":
            method = "unallocated"
        payment_amounts[method] += row["amount"] or Decimal("0.00")
    all_payment_amount = sum(payment_amounts.values(), Decimal("0.00"))
    payment_labels = {
        "cash": "Cash",
        "card": "Card",
        "transfer": "Bank transfer",
        "installment": "Installment",
        "unallocated": "Unallocated",
    }
    top_payments = [
        {
            "label": payment_labels.get(method, method.replace("_", " ").title()),
            "method": method,
            "amount": amount,
            "percentage": display_decimal(
                amount * Decimal("100") / all_payment_amount
                if all_payment_amount
                else Decimal("0.0"),
                1,
            ),
        }
        for method, amount in sorted(
            payment_amounts.items(),
            key=lambda item: (-item[1], item[0]),
        )
    ]
    order_products = [
        {
            "product__name": row["product"].name,
            "sales_count": 0,
            "sold_qty": row["quantity_sold"],
            "net_sales": row["net"],
        }
        for row in ReportingService.sales_by_item_summary(
            date_filters,
            {"active": False, "valid": True},
            branch_ids=tuple(selected_branch_ids),
            invoice_ids=period_sales.values_list("pk", flat=True),
        )
        if row["net"] > 0
    ][:10]
    recent_sales = (
        period_sales
        .select_related(
            "customer",
            "restaurant_order",
            "restaurant_order__created_by",
        )
        .order_by("-invoice_date", "-id")[:6]
    )
    period_orders = RestaurantOrder._base_manager.filter(
        branch_id__in=selected_branch_ids,
        till_session__isnull=False,
    ).filter(date_scope_query)
    orders_count = period_sales.values("restaurant_order").distinct().count()
    order_type_counts = {
        row["order_type"]: row["order_count"]
        for row in (
            period_orders
            .exclude(
                status__in=(
                    RestaurantOrder.Status.CANCELLED,
                    RestaurantOrder.Status.VOIDED,
                )
            )
            .values("order_type")
            .annotate(order_count=Count("pk"))
        )
    }
    order_type_total_count = sum(order_type_counts.values())
    order_type_sales = {
        row["restaurant_order__order_type"]: row
        for row in (
            period_sales
            .values("restaurant_order__order_type")
            .annotate(
                invoice_count=Count("pk"),
                sales_total=Sum(
                    F("invoice_total") - F("discount_amount"),
                ),
            )
        )
    }
    for row in return_data["rows"]:
        order = row.get("restaurant_order")
        if order:
            order_type_row = order_type_sales.setdefault(
                order.order_type,
                {
                    "invoice_count": 0,
                    "sales_total": Decimal("0.00"),
                },
            )
            order_type_row["sales_total"] -= row["net"]
    order_type_total_sales = sum(
        (
            row["sales_total"] or Decimal("0.00")
            for row in order_type_sales.values()
        ),
        Decimal("0.00"),
    )
    order_type_analysis = []
    for order_type, label in RestaurantOrder.OrderType.choices:
        sales = order_type_sales.get(order_type, {})
        order_count = order_type_counts.get(order_type, 0)
        sales_total = sales.get("sales_total") or Decimal("0.00")
        invoice_count = sales.get("invoice_count", 0)
        order_type_analysis.append({
            "key": order_type,
            "label": label,
            "order_count": order_count,
            "orders_percentage": display_decimal(
                Decimal(order_count * 100) / order_type_total_count
                if order_type_total_count
                else Decimal("0.0"),
                1,
            ),
            "sales_total": sales_total,
            "sales_percentage": display_decimal(
                sales_total * Decimal("100") / order_type_total_sales
                if order_type_total_sales
                else Decimal("0.0"),
                1,
            ),
            "average_sale": display_decimal(
                sales_total / invoice_count
                if invoice_count
                else Decimal("0.00"),
                2,
            ),
        })
    if branch_value == "all" and not date_selection_explicit:
        period_label = _("Each branch's business date")
    elif start_date == end_date:
        period_label = date_format(start_date, "d M Y")
    else:
        period_label = _("%(start)s – %(end)s") % {
            "start": date_format(start_date, "d M Y"),
            "end": date_format(end_date, "d M Y"),
        }
    business_day = (
        OpenOfDay._base_manager.filter(
            branch=branch,
            status__in=("OPEN", "READY"),
        )
        .order_by("-opened_at", "-pk")
        .first()
        or OpenOfDay._base_manager.filter(branch=branch)
        .order_by("-business_date", "-pk")
        .first()
    )
    branch_business_day_details = []
    branch_day_states = {}
    for date_scope in branch_date_scopes:
        scope_branch = date_scope["branch"]
        scope_date = (
            current_dates[scope_branch.pk]
            if not date_selection_explicit
            else date_scope["date_from"]
            if date_scope["date_from"] == date_scope["date_to"]
            else None
        )
        if scope_date is None:
            branch_day_states[scope_branch.pk] = "SELECTED RANGE"
            continue
        open_day = OpenOfDay._base_manager.filter(
            branch=scope_branch,
            status="OPEN",
            business_date=scope_date,
        ).first()
        if open_day:
            state = "OPEN"
        elif EndOfDay._base_manager.filter(
            branch=scope_branch,
            business_date=scope_date,
        ).exists() or OpenOfDay._base_manager.filter(
            branch=scope_branch,
            status="CLOSED",
            business_date=scope_date,
        ).exists():
            state = "CLOSED"
        elif OpenOfDay._base_manager.filter(
            branch=scope_branch,
            status="READY",
            business_date=scope_date,
        ).exists():
            state = "READY"
        else:
            state = "BUSINESS DATE"
        branch_day_states[scope_branch.pk] = state
        if not date_selection_explicit and branch_value == "all":
            state_display = {
                "OPEN": _("open"),
                "CLOSED": _("closed"),
                "READY": _("ready"),
                "BUSINESS DATE": _("business date"),
            }.get(state, _(state))
            branch_business_day_details.append(
                _("%(branch)s: %(date)s (%(state)s)") % {
                    "branch": scope_branch.name,
                    "date": date_format(scope_date, "d M Y"),
                    "state": state_display,
                }
            )

    if branch_value == "all":
        if not date_selection_explicit:
            business_day_header = _(
                "All branches · each branch's business date"
            )
        else:
            business_day_header = _("All branches · business dates: %(period)s") % {
                "period": period_label,
            }
    elif not date_selection_explicit:
        selected_date = current_dates[selected_branches[0].pk]
        selected_state = branch_day_states[selected_branches[0].pk]
        if selected_state == "OPEN":
            business_day_header = _("Business day: %(date)s (%(state)s)") % {
                "date": date_format(selected_date, "d M Y"),
                "state": _("OPEN"),
            }
        elif selected_state == "CLOSED":
            business_day_header = _("Last closed day: %(date)s") % {
                "date": date_format(selected_date, "d M Y"),
            }
        elif selected_state == "READY":
            business_day_header = _("Business day: %(date)s (%(state)s)") % {
                "date": date_format(selected_date, "d M Y"),
                "state": _("READY"),
            }
        else:
            business_day_header = _("Business date: %(date)s") % {
                "date": date_format(selected_date, "d M Y"),
            }
    elif start_date == end_date:
        selected_state = branch_day_states[selected_branches[0].pk]
        business_day_header = _("Business date: %(date)s (%(state)s)") % {
            "date": date_format(start_date, "d M Y"),
            "state": _(selected_state),
        }
    else:
        business_day_header = _("Business dates: %(period)s") % {
            "period": period_label,
        }

    can_view_till_variance = _has_authority_for_branches(
        request.user,
        "pos.view_till_variance",
        selected_branch_ids,
    )
    cash_variances = []
    all_closed_tills = []
    cash_variance_count = 0
    if can_view_till_variance:
        till_summaries = []
        for date_scope in branch_date_scopes:
            till_summaries.extend(
                ReportingService.tills_summary(
                    branch_ids=(date_scope["branch"].pk,),
                    date_from=date_scope["date_from"],
                    date_to=date_scope["date_to"],
                    valid=True,
                )
            )
        all_closed_tills = [
            {
                "session": row["session"],
                "variance": row["variance"],
                "amount_display": (
                    f"{row['variance']:+,.2f}"
                    if row["variance"] is not None
                    else ""
                ),
                "direction": (
                    "NOT RECORDED"
                    if row["variance"] is None
                    else "OVER"
                    if row["variance"] > 0
                    else "SHORT"
                    if row["variance"] < 0
                    else "BALANCED"
                ),
            }
            for row in till_summaries
            if row["session"].status == "CLOSED"
        ]
        all_closed_tills.sort(
            key=lambda row: (
                row["session"].closed_at or row["session"].opened_at,
                row["session"].pk,
            ),
            reverse=True,
        )
        cash_variance_count = len(all_closed_tills)
        cash_variances = all_closed_tills[:5]
    cash_variance_total = sum(
        (
            row["variance"]
            for row in all_closed_tills
            if row["variance"] is not None
        ),
        Decimal("0.00"),
    )
    cash_variance_status = (
        "OVER"
        if cash_variance_total > 0
        else "SHORT"
        if cash_variance_total < 0
        else "BALANCED"
    )
    cash_variance_display = f"{cash_variance_total:+,.2f}"
    cash_variance_tone = (
        "neutral"
        if cash_variance_count == 0
        else "warning"
        if cash_variance_total
        else "positive"
    )
    voids_percentage = (
        display_decimal(
            voids_total * Decimal("100") / net_sales_total,
            1,
        )
        if net_sales_total > 0
        else Decimal("0.0")
    )
    payments_net_total = all_payment_amount - returns_total
    payment_reconciliation_difference = (
        payments_net_total - figures["total_with_tax"]
    )
    calendar_start_date = start_date
    calendar_end_date = end_date
    if branch_value == "all" and not date_selection_explicit:
        calendar_start_date = max(current_dates.values())
        calendar_end_date = calendar_start_date
    open_till_count = TillSession._base_manager.filter(
        branch_id__in=selected_branch_ids,
        status="OPEN",
    ).count()
    inventory_kpis = {
        "sku_count": 0,
        "low_stock_count": 0,
        "inventory_value": None,
        "inventory_value_complete": None,
    }
    can_view_inventory = has_authority(request.user, "inventory.view")
    can_view_inventory_costs = has_authority(
        request.user,
        "inventory.view_costs",
    )
    if can_view_inventory:
        from reports.services import dashboard_inventory_kpis
        inventory_kpis = dashboard_inventory_kpis(
            selected_branch_ids,
            can_view_inventory_costs,
        )
    return render(
        request,
        "restaurant/dashboard.html",
        {
            "company_name": (
                setting.brand_name.strip()
                if setting and setting.brand_name.strip()
                else branch.company.name
            ),
            "today": today,
            "business_day": business_day,
            "business_day_header": business_day_header,
            "business_day_details": branch_business_day_details,
            "selected_start_date": calendar_start_date,
            "selected_end_date": calendar_end_date,
            "selected_period_label": period_label,
            "date_selection_explicit": date_selection_explicit,
            "dashboard_branch_options": available_branches,
            "dashboard_branch_value": branch_value,
            "show_branch_selector": len(available_branches) > 1,
            "net_sales_total": net_sales_total,
            "net_payments_total": net_payments_total,
            "payments_received_total": all_payment_amount,
            "payment_refunds_total": returns_total,
            "payments_net_total": payments_net_total,
            "payment_reconciliation_difference": (
                payment_reconciliation_difference
            ),
            "gross_sales_total": figures["gross_sales"],
            "total_with_tax": figures["total_with_tax"],
            "today_sales_count": period_sales.count(),
            "orders_count": orders_count,
            "taxes_total": taxes_total,
            "service_total": service_total,
            "discounts_total": discount_summary["total"],
            "returns_count": returns_count,
            "returns_total": returns_total,
            "voids_count": voids_count,
            "voids_total": voids_total,
            "voids_percentage": voids_percentage,
            "can_view_voids": can_view_voids,
            "can_view_average_check": can_view_average_check,
            "average_check": average_check,
            "order_products": order_products,
            "order_type_analysis": order_type_analysis,
            "hourly_sales": active_hourly_sales,
            "top_payments": top_payments,
            "cash_variances": cash_variances,
            "cash_variance_count": cash_variance_count,
            "cash_variance_total": cash_variance_total,
            "cash_variance_status": cash_variance_status,
            "cash_variance_display": cash_variance_display,
            "cash_variance_tone": cash_variance_tone,
            "can_view_till_variance": can_view_till_variance,
            "payment_currency": setting.currency if setting else "",
            "recent_sales": recent_sales,
            "today_order_count": period_orders.count(),
            "open_order_count": RestaurantOrder._base_manager.filter(
                branch_id__in=selected_branch_ids,
                status__in=OPEN_ORDER_STATUSES,
            ).count(),
            "open_till_count": open_till_count,
            "can_view_inventory": can_view_inventory,
            "can_view_inventory_costs": can_view_inventory_costs,
            "inventory_sku_count": inventory_kpis["sku_count"],
            "inventory_low_stock_count": inventory_kpis["low_stock_count"],
            "inventory_value": inventory_kpis["inventory_value"],
            "inventory_value_complete": inventory_kpis["inventory_value_complete"],
            "active_table_count": RestaurantTable._base_manager.filter(
                branch_id__in=selected_branch_ids,
                is_active=True,
            ).count(),
        },
    )


@login_required
@require_any_authority("restaurant.access", "restaurant.manage_orders")
def order_list(request):
    orders, filters = _filtered_restaurant_orders(request)
    total_orders = orders.count()
    orders = list(orders[:100])
    _attach_lifecycle_statuses(orders)
    return render(
        request,
        "restaurant/orders.html",
        {
            "orders": orders,
            "total_orders": total_orders,
            "order_status_choices": (
                RestaurantOrder.LifecycleStatus.choices
                + RestaurantOrder.Status.choices
            ),
            "order_type_choices": RestaurantOrder.OrderType.choices,
            **filters,
        },
    )


def _attach_lifecycle_statuses(orders):
    invoice_ids = {
        order.sales_invoice_id
        for order in orders
        if order.sales_invoice_id
    }
    sold_quantities = dict(
        SalesItem.objects
        .filter(invoice_id__in=invoice_ids)
        .values("invoice_id")
        .annotate(total=Sum("qty"))
        .values_list("invoice_id", "total")
    )
    returned_quantities = dict(
        SalesReturnItem.objects
        .filter(sales_item__invoice_id__in=invoice_ids)
        .values("sales_item__invoice_id")
        .annotate(total=Sum("qty"))
        .values_list("sales_item__invoice_id", "total")
    )
    status_labels = dict(RestaurantOrder.LifecycleStatus.choices)
    for order in orders:
        lifecycle_status = order.financial_status
        if (
            order.financial_status == RestaurantOrder.FinancialStatus.PAID
            or order.sales_invoice_id
        ):
            lifecycle_status = RestaurantOrder.FinancialStatus.PAID
            sold = sold_quantities.get(order.sales_invoice_id, Decimal("0"))
            returned = returned_quantities.get(
                order.sales_invoice_id,
                Decimal("0"),
            )
            if sold > 0 and returned >= sold:
                lifecycle_status = RestaurantOrder.LifecycleStatus.RETURNED
            elif returned > 0:
                lifecycle_status = (
                    RestaurantOrder.LifecycleStatus.PARTIALLY_RETURNED
                )
        order.lifecycle_status_for_display = lifecycle_status
        order.lifecycle_status_label_for_display = status_labels[lifecycle_status]


def _filtered_restaurant_orders(request):
    branch = _require_branch(request)
    search_query = request.GET.get("q", "").strip()
    status_value = request.GET.get("status", "").strip()
    order_type_value = request.GET.get("order_type", "").strip()
    start_date_value = request.GET.get("start_date", "").strip()
    end_date_value = request.GET.get("end_date", "").strip()
    period = request.GET.get("period", "")
    start_date = None
    end_date = None
    filter_error = ""

    today = timezone.localdate()
    week_start = today - timedelta(days=today.weekday())
    month_start = date(today.year, today.month, 1)
    previous_month_end = month_start - timedelta(days=1)
    period_dates = {
        "today": (today, today),
        "yesterday": (today - timedelta(days=1), today - timedelta(days=1)),
        "this_week": (week_start, today),
        "last_week": (
            week_start - timedelta(days=7),
            week_start - timedelta(days=1),
        ),
        "this_month": (month_start, today),
        "last_month": (
            date(previous_month_end.year, previous_month_end.month, 1),
            previous_month_end,
        ),
    }

    if period:
        if period in period_dates:
            start_date, end_date = period_dates[period]
        else:
            filter_error = "Select a valid date period."
    else:
        try:
            start_date = (
                date.fromisoformat(start_date_value)
                if start_date_value
                else None
            )
            end_date = (
                date.fromisoformat(end_date_value)
                if end_date_value
                else None
            )
        except ValueError:
            filter_error = "Enter valid start and end dates."

    if not filter_error and start_date and end_date and start_date > end_date:
        filter_error = "The start date must be on or before the end date."

    lifecycle_statuses = {
        status for status, _label in RestaurantOrder.LifecycleStatus.choices
    }
    workflow_statuses = {
        status for status, _label in RestaurantOrder.Status.choices
    }
    valid_statuses = lifecycle_statuses | workflow_statuses
    if status_value and status_value not in valid_statuses:
        filter_error = "Select a valid order status."
    valid_order_types = {
        order_type for order_type, _label in RestaurantOrder.OrderType.choices
    }
    if order_type_value and order_type_value not in valid_order_types:
        filter_error = "Select a valid order type."

    orders = (
        RestaurantOrder.objects
        .filter(branch=branch)
        .select_related("table", "customer", "sales_invoice")
        .order_by("-created_at", "-pk")
    )
    if search_query:
        orders = orders.filter(
            Q(order_number__icontains=search_query)
            | Q(customer_name__icontains=search_query)
            | Q(customer__name__icontains=search_query)
        )
    if status_value in workflow_statuses:
        orders = orders.filter(status=status_value)
    elif status_value in lifecycle_statuses:
        if status_value in (
            RestaurantOrder.LifecycleStatus.OPEN,
            RestaurantOrder.LifecycleStatus.VOIDED,
        ):
            orders = orders.filter(financial_status=status_value)
        else:
            sold_quantities = dict(
                SalesItem.objects
                .filter(invoice__restaurant_order__branch=branch)
                .values("invoice_id")
                .annotate(total=Sum("qty"))
                .values_list("invoice_id", "total")
            )
            returned_quantities = dict(
                SalesReturnItem.objects
                .filter(sales_item__invoice__restaurant_order__branch=branch)
                .values("sales_item__invoice_id")
                .annotate(total=Sum("qty"))
                .values_list("sales_item__invoice_id", "total")
            )
            if status_value == RestaurantOrder.LifecycleStatus.PAID:
                orders = (
                    orders
                    .filter(
                        financial_status=RestaurantOrder.FinancialStatus.PAID,
                    )
                    .exclude(
                        sales_invoice_id__in=[
                            invoice_id
                            for invoice_id, returned
                            in returned_quantities.items()
                            if returned > 0
                        ],
                    )
                )
            elif status_value == RestaurantOrder.LifecycleStatus.PARTIALLY_RETURNED:
                matching_invoice_ids = [
                    invoice_id
                    for invoice_id, returned in returned_quantities.items()
                    if Decimal("0") < returned < sold_quantities.get(
                        invoice_id,
                        Decimal("0"),
                    )
                ]
            else:
                matching_invoice_ids = [
                    invoice_id
                    for invoice_id, returned in returned_quantities.items()
                    if sold_quantities.get(invoice_id, Decimal("0")) > 0
                    and returned >= sold_quantities[invoice_id]
                ]
            if status_value != RestaurantOrder.LifecycleStatus.PAID:
                orders = orders.filter(
                    financial_status=RestaurantOrder.FinancialStatus.PAID,
                    sales_invoice_id__in=matching_invoice_ids,
                )
    if order_type_value in valid_order_types:
        orders = orders.filter(order_type=order_type_value)
    if filter_error:
        orders = orders.none()
    else:
        if start_date:
            orders = orders.filter(created_at__date__gte=start_date)
        if end_date:
            orders = orders.filter(created_at__date__lte=end_date)

    if period:
        start_date_value = start_date.isoformat() if start_date else ""
        end_date_value = end_date.isoformat() if end_date else ""
    return orders, {
        "search_query": search_query,
        "status_value": status_value,
        "order_type_value": order_type_value,
        "start_date": start_date_value,
        "end_date": end_date_value,
        "filter_error": filter_error,
    }


def _order_export_value(value):
    value = "" if value is None else str(value)
    if value.startswith(("=", "+", "-", "@")):
        return f"'{value}"
    return value


@login_required
@require_any_authority("restaurant.access", "restaurant.manage_orders")
def order_export_excel(request):
    orders, _filters = _filtered_restaurant_orders(request)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Restaurant orders"
    sheet.append(("Order", "Customer", "Type", "Table", "Status", "Created"))
    for order in orders:
        table_name = order.table_name_snapshot or (
            order.table.name if order.table_id else ""
        )
        sheet.append(
            tuple(
                _order_export_value(value)
                for value in (
                    order.order_number,
                    order.customer_name or (
                        order.customer.name if order.customer_id else ""
                    ),
                    order.get_order_type_display(),
                    table_name,
                    order.get_status_display(),
                    timezone.localtime(order.created_at).strftime(
                        "%d %b %Y %H:%M"
                    ),
                )
            )
        )
    response = HttpResponse(
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        ),
    )
    response["Content-Disposition"] = 'attachment; filename="restaurant-orders.xlsx"'
    workbook.save(response)
    return response


@login_required
@require_any_authority("restaurant.access", "restaurant.manage_orders")
def order_export_pdf(request):
    orders, filters = _filtered_restaurant_orders(request)
    return render(
        request,
        "restaurant/orders_export_pdf.html",
        {
            "orders": orders,
            **filters,
        },
    )


@audit_permission_failure("order_create")
@login_required
@require_authority("restaurant.manage_orders")
def order_create(request):
    _require_branch(request)
    if request.method == "POST":
        form = RestaurantOrderForm(request.POST)
        if form.is_valid():
            try:
                order = RestaurantOrderService.create_order(
                    order_type=form.cleaned_data["order_type"],
                    table_id=(
                        form.cleaned_data["table"].pk
                        if form.cleaned_data["table"]
                        else None
                    ),
                    guest_count=form.cleaned_data.get("guest_count"),
                    lines=form.cleaned_data["lines_json"],
                    customer_name=form.cleaned_data["customer_name"],
                    customer_phone=form.cleaned_data["customer_phone"],
                    delivery_address=form.cleaned_data["delivery_address"],
                    notes=form.cleaned_data["notes"],
                    created_by=request.user,
                    ip_address=request.META.get("REMOTE_ADDR"),
                )
            except RestaurantServiceError as error:
                record_no_open_till_rejection(error)
                form.add_error(None, str(error))
            else:
                messages.success(request, f"Order {order.order_number} created.")
                return redirect("restaurant:order_detail", order_id=order.pk)
    else:
        initial = {"order_type": RestaurantOrder.OrderType.TAKEAWAY}
        if request.GET.get("table"):
            initial.update({
                "order_type": RestaurantOrder.OrderType.DINE_IN,
                "table": request.GET["table"],
            })
        form = RestaurantOrderForm(initial=initial)

    menu_items = list(_available_menu_items())
    assign_pos_item_colors(menu_items, [])
    all_items_color = major_category_color("All items")
    return render(
        request,
        "restaurant/order_form.html",
        {
            "form": form,
            "menu_items": menu_items,
            "pos_color_data": {
                "all_items_color": all_items_color,
                "all_items_foreground": readable_foreground(all_items_color),
            },
            "page_title": "New restaurant order",
            "submit_label": "Create order",
            "currency": (
                SystemSetting.objects.values_list("currency", flat=True).first()
                or "EGP"
            ),
        },
    )


@never_cache
@audit_permission_failure("pos_access")
@login_required
@require_authority("restaurant.manage_orders")
def point_of_sale(request):
    branch = _require_branch(request)
    setting = SystemSetting.objects.filter(company=branch.company).first()
    has_open_till = TillSession.objects.filter(
        branch=branch,
        opened_by=request.user,
        status="OPEN",
    ).exists()
    can_open_till = has_authority(request.user, "pos.open_till")
    discounts = active_modified_discounts(branch).order_by(
        "display_order",
        "percentage",
        "pk",
    )
    authorized_discount_ids = set(
        available_modified_discounts(request.user, branch)
        .values_list("pk", flat=True)
    )
    form_options = {
        "company": branch.company,
        "discounts": discounts,
    }
    if request.method == "POST":
        form = RestaurantPOSOrderForm(request.POST, **form_options)
        if form.is_valid():
            try:
                with transaction.atomic():
                    order = RestaurantOrderService.create_order(
                        order_type=form.cleaned_data["order_type"],
                        table_id=(
                            form.cleaned_data["table"].pk
                            if form.cleaned_data["table"]
                            else None
                        ),
                        guest_count=form.cleaned_data.get("guest_count"),
                        lines=form.cleaned_data["lines_json"],
                        customer=form.cleaned_data["customer"],
                        customer_name="",
                        customer_phone="",
                        discount=form.cleaned_data["discount"],
                        manager_username=form.cleaned_data.get(
                            "manager_username",
                            "",
                        ),
                        manager_pin=form.cleaned_data.get("manager_pin", ""),
                        is_vat_enabled=(
                            setting.default_vat_enabled if setting else True
                        ),
                        delivery_address=form.cleaned_data["delivery_address"],
                        notes=form.cleaned_data["notes"],
                        created_by=request.user,
                        ip_address=request.META.get("REMOTE_ADDR"),
                    )
                    ticket = RestaurantOrderService.send_to_kitchen(
                        order.pk,
                        request.user,
                    )
            except RestaurantServiceError as error:
                record_no_open_till_rejection(error)
                form.add_error(None, str(error))
                if form.cleaned_data.get("discount"):
                    _record_operation_failure(
                        request,
                        action="discount",
                        entity_type="restaurant_order",
                        error=error,
                        manager_username=form.cleaned_data.get(
                            "manager_username",
                            "",
                        ),
                        manager_pin=form.cleaned_data.get("manager_pin", ""),
                    )
            else:
                if ticket.print_jobs.exists():
                    messages.success(
                        request,
                        f"Order {order.order_number} queued for kitchen printing "
                        f"(ticket {ticket.ticket_number}).",
                    )
                else:
                    messages.warning(
                        request,
                        f"Order {order.order_number} was created, but no kitchen "
                        "printer is assigned to its items.",
                    )
                return redirect("restaurant:order_detail", order_id=order.pk)
        elif "discount" in form.errors:
            _record_operation_failure(
                request,
                action="discount",
                entity_type="restaurant_order",
                error="Invalid discount input.",
            )
    else:
        initial = {"order_type": RestaurantOrder.OrderType.TAKEAWAY}
        customers = Party.objects.filter(
            company=branch.company,
            is_active=True,
            party_type="CUSTOMER",
        ).order_by("name")
        default_customer = (
            customers.filter(name__iexact="Cash Customer").first()
            or customers.first()
        )
        if default_customer:
            initial["customer"] = default_customer.pk
        if request.GET.get("table"):
            initial.update({
                "order_type": RestaurantOrder.OrderType.DINE_IN,
                "table": request.GET["table"],
            })
        form = RestaurantPOSOrderForm(initial=initial, **form_options)

    menu_items, combos, pos_menu_data, pos_color_data = _pos_menu_context(branch)
    selected_discount_id = form["discount"].value()
    selected_discount = next(
        (
            discount
            for discount in discounts
            if str(discount.pk) == str(selected_discount_id)
        ),
        None,
    )
    return render(
        request,
        "restaurant/pos.html",
        {
            "form": form,
            "menu_items": menu_items,
            "combos": combos,
            "pos_menu_data": pos_menu_data,
            "pos_color_data": pos_color_data,
            "tables": RestaurantTable.objects.filter(is_active=True),
            "currency": setting.currency if setting else "EGP",
            "vat_rate": setting.vat_rate if setting else Decimal("14"),
            "modified_discounts": discounts,
            "requires_discount_manager_approval": (
                modified_discount_requires_manager_approval(
                    request.user,
                    branch,
                    selected_discount,
                )
            ),
            "has_open_till": has_open_till,
            "can_open_till": can_open_till,
            "vat_enabled": setting.default_vat_enabled if setting else True,
            "modified_discounts_data": [
                {
                    "id": discount.pk,
                    "percentage": str(discount.percentage),
                    "requires_manager_approval": (
                        discount.pk not in authorized_discount_ids
                        or discount.percentage == Decimal("100.00")
                    ),
                }
                for discount in discounts
            ],
            "pending_qr_order_count": (
                RestaurantOrder._base_manager
                .filter(
                    branch=branch,
                    source=RestaurantOrder.Source.QR,
                    status=RestaurantOrder.Status.DRAFT,
                )
                .count()
            ),
            "pending_qr_order_count_url": reverse(
                "restaurant:api_pending_qr_order_count",
            ),
        },
    )


def _pos_menu_context(branch):
    menu_items = list(_available_menu_items())
    combos = []
    for combo in (
        RestaurantCombo.objects
        .filter(company=branch.company, is_active=True)
        .prefetch_related(
            "items__product",
            "items__category",
            "items__modifier_groups",
        )
    ):
        items = list(combo.items.all())
        if len(items) >= 2 and all(
            item.is_available
            and item.product.is_active
            and item.category.is_active
            and not any(
                group.is_active and group.minimum_selections > 0
                for group in item.modifier_groups.all()
            )
            for item in items
        ):
            combos.append(combo)
    assign_pos_item_colors(menu_items, combos)
    pos_menu_data = [
        {
            "id": menu_item.pk,
            "groups": [
                {
                    "name": group.name,
                    "minimum": group.minimum_selections,
                    "maximum": group.maximum_selections,
                    "options": [
                        {
                            "id": option.pk,
                            "name": option.name,
                            "price": option.price_delta,
                        }
                        for option in group.options.all()
                        if option.is_active
                    ],
                }
                for group in menu_item.modifier_groups.all()
                if group.is_active
            ],
        }
        for menu_item in menu_items
    ]
    all_items_color = major_category_color("All items")
    return (
        menu_items,
        combos,
        pos_menu_data,
        {
            "all_items_color": all_items_color,
            "all_items_foreground": readable_foreground(all_items_color),
        },
    )


@login_required
@require_any_authority("restaurant.access", "restaurant.manage_orders")
def order_detail(request, order_id):
    branch = _require_branch(request)
    order = get_object_or_404(
        RestaurantOrder.objects
        .select_related("table", "sales_invoice")
        .prefetch_related(
            "items__selected_modifiers",
            "items__comped_by",
            "items__comp_approved_by",
            "items__voided_by",
            "items__voids__created_by",
            "items__voids__kitchen_ticket",
            "returns__created_by",
            "returns__approved_by",
            "returns__lines",
            "kitchen_tickets__items__order_item__selected_modifiers",
            "kitchen_tickets__items__printer_routes__printer",
            "kitchen_tickets__print_jobs__printer",
        ),
        pk=order_id,
        branch=branch,
    )
    for ticket in order.kitchen_tickets.all():
        ticket.printer_jobs = {
            job.printer_id: (job.printer, job)
            for job in ticket.print_jobs.all()
        }.values()
    setting = SystemSetting.objects.filter(
        company=order.branch.company,
    ).first()
    totals = _order_totals(order, setting)
    lifecycle_status = order.lifecycle_status
    can_manage_orders = has_authority(
        request.user,
        "restaurant.manage_orders",
    )
    order_is_voidable = (
        order.financial_status == RestaurantOrder.FinancialStatus.OPEN
        and not order.sales_invoice_id
        and order.status not in (
            RestaurantOrder.Status.COMPLETED,
            RestaurantOrder.Status.CANCELLED,
            RestaurantOrder.Status.VOIDED,
        )
        and not order.payments.exists()
    )
    can_access_restaurant = (
        has_authority(request.user, "restaurant.access")
        or can_manage_orders
    )
    can_void_sent_items = has_authority(
        request.user,
        "restaurant.can_void_sent_items",
    )
    item_discounts = active_modified_discounts(
        order.branch,
    ).order_by("display_order", "percentage", "pk")
    reason_labels = dict(
        RestaurantVoidReason.objects.values_list("code", "label_en")
    )
    order.void_reason_display = reason_labels.get(
        order.void_reason,
        order.void_reason,
    )
    can_void_items = order_is_voidable and can_access_restaurant
    active_items = list(order.items.filter(is_voided=False))
    can_void_order = (
        can_void_items
        and bool(active_items)
    )
    has_sent_items = any(
        item.kitchen_status != RestaurantOrderItem.KitchenStatus.NEW
        for item in active_items
    )
    returnable_quantities = RestaurantReturnService.returnable_quantities(order)
    can_process_returns = (
        lifecycle_status in (
            RestaurantOrder.LifecycleStatus.PAID,
            RestaurantOrder.LifecycleStatus.PARTIALLY_RETURNED,
        )
        and has_authority(request.user, "restaurant.access")
        and any(quantity > 0 for quantity in returnable_quantities.values())
    )
    for item in order.items.all():
        item.void_reason_display = reason_labels.get(
            item.void_reason,
            item.void_reason,
        )
        item.original_line_total = money(
            item.quantity
            * (
                item.comp_original_unit_price
                if item.is_comped and item.comp_original_unit_price is not None
                else item.unit_price
            )
        )
        item.discount_amount = RestaurantOrderService.item_discount_amount(item)
        item.line_total = (
            Decimal("0.00")
            if item.is_voided or item.is_comped
            else item.original_line_total - item.discount_amount
        )
        item.voided_quantity = sum(
            (void.quantity for void in item.voids.all()),
            Decimal("0"),
        )
        for void in item.voids.all():
            void.reason_label = reason_labels.get(
                void.reason,
                void.reason,
            )
        item.can_void = (
            can_void_items
            and not item.is_voided
            and not order.checks.exists()
        )
        item.can_apply_discount = (
            item.can_void
            and not item.is_comped
            and (can_manage_orders or can_access_restaurant)
        )
        item.requires_void_manager_approval = (
            item.can_void
            and item.kitchen_status != RestaurantOrderItem.KitchenStatus.NEW
            and not can_void_sent_items
        )
        if item.can_void:
            item.void_form = RestaurantItemVoidForm(order_item=item)
        if item.can_apply_discount:
            item.discount_form = RestaurantOrderItemDiscountForm(
                initial={"discount": item.modified_discount_id},
                discounts=item_discounts,
            )
            item.requires_discount_manager_approval = (
                modified_discount_requires_manager_approval(
                    request.user,
                    order.branch,
                    item.modified_discount,
                )
            )
        if (
            can_manage_orders
            and can_void_items
            and item.kitchen_status == RestaurantOrderItem.KitchenStatus.NEW
            and not item.is_voided
        ):
            item.update_form = RestaurantOrderItemUpdateForm(
                order_item=item,
            )
        next_statuses = {
            RestaurantOrderItem.KitchenStatus.SENT:
                RestaurantOrderItem.KitchenStatus.PREPARING,
            RestaurantOrderItem.KitchenStatus.PREPARING:
                RestaurantOrderItem.KitchenStatus.READY,
            RestaurantOrderItem.KitchenStatus.READY:
                RestaurantOrderItem.KitchenStatus.SERVED,
        }
        item.next_kitchen_status = (
            next_statuses.get(item.kitchen_status)
            if can_manage_orders
            and order.financial_status == RestaurantOrder.FinancialStatus.OPEN
            and not item.is_voided
            else None
        )

    return render(
        request,
        "restaurant/order_detail.html",
        {
            "order": order,
            **totals,
            "menu_items": _available_menu_items(),
            "lines_form": RestaurantLinesForm(),
            "currency": setting.currency if setting else "EGP",
            "has_pending_items": order.items.filter(
                kitchen_status=RestaurantOrderItem.KitchenStatus.NEW,
                is_voided=False,
            ).exists(),
            "lifecycle_status": lifecycle_status,
            "lifecycle_status_display": dict(
                RestaurantOrder.LifecycleStatus.choices
            )[lifecycle_status],
            "can_manage_orders": can_manage_orders,
            "modified_discounts": item_discounts,
            "discount_form": RestaurantOrderDiscountForm(initial={
                "discount": order.modified_discount_id,
            }, discounts=item_discounts),
            "requires_discount_manager_approval": (
                modified_discount_requires_manager_approval(
                    request.user,
                    order.branch,
                    order.modified_discount,
                )
            ),
            "can_void_items": any(item.can_void for item in order.items.all()),
            "can_void_order": can_void_order,
            "order_void_form": (
                RestaurantOrderVoidForm()
                if can_void_order
                else None
            ),
            "has_sent_items": has_sent_items,
            "can_void_sent_items": can_void_sent_items,
            "can_process_returns": can_process_returns,
            "can_print_receipts": has_authority(
                request.user,
                "pos.print_receipts",
            ),
            "can_reprint_guest_check": has_authority(
                request.user,
                "pos.reprint_guest_check",
            ),
            "can_reprint_invoice": has_authority(
                request.user,
                "pos.reprint_invoice",
            ),
            "can_reprint_payment_receipt": has_authority(
                request.user,
                "pos.reprint_payment_receipt",
            ),
            "payments": order.payments.prefetch_related(
                "tenders",
                "receipt_prints",
            ).all(),
            "checks": order.checks.all(),
            "guest_check_printed": order.document_prints.filter(
                document_type=RestaurantDocumentPrint.DocumentType.GUEST_CHECK,
                is_reprint=False,
            ).exists(),
            "invoice_printed": order.document_prints.filter(
                document_type=RestaurantDocumentPrint.DocumentType.INVOICE,
                is_reprint=False,
            ).exists(),
            "can_issue_guest_check": (
                order.financial_status == RestaurantOrder.FinancialStatus.OPEN
                and not order.sales_invoice_id
                and order.status == RestaurantOrder.Status.READY
            ),
        },
    )


@audit_permission_failure("process_return")
@login_required
@require_authority("restaurant.access")
def order_return_create(request, order_id):
    branch = _require_branch(request)
    order = get_object_or_404(
        RestaurantOrder.objects.select_related(
            "branch",
            "sales_invoice",
        ),
        pk=order_id,
        branch=branch,
    )
    items = list(
        order.items
        .filter(is_voided=False)
        .select_related("menu_item__product")
        .order_by("pk")
    )
    available_quantities = RestaurantReturnService.returnable_quantities(
        order,
        items,
    )
    if (
        order.lifecycle_status not in (
            RestaurantOrder.LifecycleStatus.PAID,
            RestaurantOrder.LifecycleStatus.PARTIALLY_RETURNED,
        )
        or not any(quantity > 0 for quantity in available_quantities.values())
    ):
        messages.error(request, "This order has no items available to return.")
        return redirect("restaurant:order_detail", order_id=order.pk)

    form = RestaurantOrderReturnForm(
        request.POST or None,
        order_items=items,
        available_quantities=available_quantities,
    )
    if request.method == "POST":
        if form.is_valid():
            lines = {
                item.pk: {
                    "quantity": form.cleaned_data.get(
                        f"quantity_{item.pk}",
                    ) or Decimal("0"),
                    "disposition": form.cleaned_data.get(
                        f"disposition_{item.pk}",
                    ),
                }
                for item in items
            }
            try:
                return_document = RestaurantReturnService.create_return(
                    order.pk,
                    lines,
                    refund_method=form.cleaned_data["refund_method"],
                    reason=form.cleaned_data["reason"],
                    note=form.cleaned_data.get("note", ""),
                    manager_username=form.cleaned_data.get(
                        "manager_username",
                        "",
                    ),
                    manager_pin=form.cleaned_data.get("manager_pin", ""),
                    user=request.user,
                    ip_address=request.META.get("REMOTE_ADDR"),
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
                _record_operation_failure(
                    request,
                    action="return",
                    entity_type="restaurant_order",
                    entity_id=order.pk,
                    error=error,
                    order_id=order.pk,
                    manager_username=form.cleaned_data.get(
                        "manager_username",
                        "",
                    ),
                    manager_pin=form.cleaned_data.get("manager_pin", ""),
                )
            else:
                messages.success(
                    request,
                    f"Return {return_document.return_number} recorded.",
                )
                return redirect(
                    "restaurant:return_receipt",
                    return_id=return_document.pk,
                )
        else:
            _record_operation_failure(
                request,
                action="return",
                entity_type="restaurant_order",
                entity_id=order.pk,
                error="; ".join(
                    message
                    for errors in form.errors.values()
                    for message in errors
                ),
                order_id=order.pk,
            )

    setting = SystemSetting.objects.filter(
        company=order.branch.company,
    ).first()
    return_window_minutes = (
        setting.return_window_minutes if setting else 60
    )
    return_is_late = (
        timezone.now() - order.sales_invoice.invoice_date
        > timedelta(minutes=return_window_minutes)
    )
    refund_previews = RestaurantReturnService.preview_return_amounts(
        order,
        items,
    )
    return_rows = [
        {
            "item": item,
            "available": available_quantities[item.pk],
            "quantity_field": form[f"quantity_{item.pk}"],
            "disposition_field": form[f"disposition_{item.pk}"],
            "refund_preview": refund_previews[item.pk],
        }
        for item in items
    ]
    return render(
        request,
        "restaurant/order_return_form.html",
        {
            "order": order,
            "return_rows": return_rows,
            "form": form,
            "available_quantities": available_quantities,
            "currency": setting.currency if setting else "EGP",
            "return_window_minutes": return_window_minutes,
            "return_requires_manager_approval": (
                return_is_late
                and not has_authority(
                    request.user,
                    "pos.approve_late_return",
                )
            ),
            "can_approve_late_return": has_authority(
                request.user,
                "pos.approve_late_return",
            ),
        },
    )


@audit_permission_failure("print_return_receipt")
@login_required
@require_authority("restaurant.access")
def return_receipt(request, return_id):
    branch = _require_branch(request)
    return_document = get_object_or_404(
        OrderReturn.objects
        .select_related(
            "order",
            "order__branch",
            "created_by",
            "approved_by",
        )
        .prefetch_related("lines"),
        pk=return_id,
        branch=branch,
    )
    return_document.receipt_printed_by = request.user
    return_document.receipt_printed_at = timezone.now()
    return_document.save(update_fields=(
        "receipt_printed_by",
        "receipt_printed_at",
    ))
    RestaurantAuditService.record(
        action="return_receipt_print",
        entity_type="restaurant_order_return",
        entity_id=return_document.pk,
        branch=branch,
        actor=request.user,
        details={
            "return_number": return_document.return_number,
            "order_id": return_document.order_id,
        },
    )
    setting = SystemSetting.objects.filter(
        company=branch.company,
    ).first()
    return render(
        request,
        "restaurant/return_receipt.html",
        {
            "return_document": return_document,
            "currency": setting.currency if setting else "EGP",
        },
    )


@audit_permission_failure("order_item_update")
@login_required
@require_authority("restaurant.manage_orders")
@require_POST
def order_item_update(request, order_id, item_id):
    branch = _require_branch(request)
    order_item = get_object_or_404(
        RestaurantOrderItem,
        pk=item_id,
        order_id=order_id,
        branch=branch,
    )
    form = RestaurantOrderItemUpdateForm(
        request.POST,
        order_item=order_item,
    )
    if not form.is_valid():
        error = "; ".join(
            error
            for errors in form.errors.values()
            for error in errors
        )
        _record_operation_failure(
            request,
            action="order_item_update",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            error=error,
            order_id=order_id,
        )
        messages.error(
            request,
            error,
        )
        return redirect("restaurant:order_detail", order_id=order_id)
    try:
        RestaurantOrderService.update_order_item(
            order_item.pk,
            quantity=form.cleaned_data["quantity"],
            notes=form.cleaned_data["notes"],
        )
    except RestaurantServiceError as error:
        _record_operation_failure(
            request,
            action="order_item_update",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            error=error,
            order_id=order_id,
        )
        messages.error(request, str(error))
    else:
        messages.success(request, "Order item updated.")
    return redirect("restaurant:order_detail", order_id=order_id)


@audit_permission_failure("order_item_status_update")
@login_required
@require_authority("restaurant.manage_orders")
@require_POST
def order_item_status_update(request, order_id, item_id):
    branch = _require_branch(request)
    order_item = get_object_or_404(
        RestaurantOrderItem,
        pk=item_id,
        order_id=order_id,
        branch=branch,
    )
    try:
        RestaurantOrderService.update_order_item_status(
            order_item.pk,
            request.POST.get("status", ""),
            user=request.user,
        )
    except RestaurantServiceError as error:
        _record_operation_failure(
            request,
            action="order_item_status_update",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            error=error,
            order_id=order_id,
        )
        messages.error(request, str(error))
    else:
        messages.success(request, "Order item status updated.")
    return redirect("restaurant:order_detail", order_id=order_id)


@audit_permission_failure("apply_discount")
@login_required
@require_any_authority("restaurant.access", "restaurant.manage_orders")
@require_POST
def order_item_discount(request, order_id, item_id):
    branch = _require_branch(request)
    order_item = get_object_or_404(
        RestaurantOrderItem,
        pk=item_id,
        order_id=order_id,
        branch=branch,
    )
    form = RestaurantOrderItemDiscountForm(
        request.POST,
        discounts=active_modified_discounts(branch),
    )
    if not form.is_valid():
        error = "; ".join(
            message
            for errors in form.errors.values()
            for message in errors
        )
        _record_operation_failure(
            request,
            action="discount",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            error=error or "Invalid item discount input.",
            order_id=order_id,
        )
        messages.error(request, error or "Choose a valid item discount.")
        return redirect("restaurant:order_detail", order_id=order_id)
    try:
        RestaurantOrderService.apply_item_discount(
            order_item.pk,
            discount=form.cleaned_data["discount"],
            user=request.user,
            manager_username=form.cleaned_data.get("manager_username", ""),
            manager_pin=form.cleaned_data.get("manager_pin", ""),
            ip_address=request.META.get("REMOTE_ADDR"),
        )
    except RestaurantServiceError as error:
        _record_operation_failure(
            request,
            action="discount",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            error=error,
            order_id=order_id,
            manager_username=form.cleaned_data.get("manager_username", ""),
            manager_pin=form.cleaned_data.get("manager_pin", ""),
        )
        messages.error(request, str(error))
    else:
        messages.success(
            request,
            f"Discount updated for {order_item.item_name}.",
        )
    return redirect("restaurant:order_detail", order_id=order_id)


@audit_permission_failure("comp")
@login_required
@require_authority("restaurant.access")
@require_POST
def order_item_comp(request, order_id, item_id):
    branch = _require_branch(request)
    order_item = get_object_or_404(
        RestaurantOrderItem,
        pk=item_id,
        order_id=order_id,
        branch=branch,
    )
    form = RestaurantOrderItemCompForm(request.POST)
    if not form.is_valid():
        error = "; ".join(
            error
            for errors in form.errors.values()
            for error in errors
        )
        _record_operation_failure(
            request,
            action="comp",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            error=error,
            order_id=order_id,
        )
        messages.error(
            request,
            error,
        )
        return redirect("restaurant:order_detail", order_id=order_id)
    try:
        RestaurantOrderService.comp_order_item(
            order_item.pk,
            reason=form.cleaned_data["reason"],
            manager_username=form.cleaned_data.get(
                "manager_username",
                "",
            ),
            manager_pin=form.cleaned_data.get("manager_pin", ""),
            user=request.user,
            ip_address=request.META.get("REMOTE_ADDR"),
        )
    except RestaurantServiceError as error:
        _record_operation_failure(
            request,
            action="comp",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            error=error,
            order_id=order_id,
            manager_username=form.cleaned_data.get(
                "manager_username",
                "",
            ),
            manager_pin=form.cleaned_data.get("manager_pin", ""),
        )
        messages.error(request, str(error))
    else:
        messages.success(
            request,
            f"{order_item.item_name} comped. Reason: {form.cleaned_data['reason']}",
        )
    return redirect("restaurant:order_detail", order_id=order_id)


@audit_permission_failure("void")
@login_required
@require_POST
def order_item_void(request, order_id, item_id):
    branch = _require_branch(request)
    order_item = get_object_or_404(
        RestaurantOrderItem.objects.select_related("order"),
        pk=item_id,
        order_id=order_id,
        branch=branch,
    )
    if not (
        has_authority(request.user, "restaurant.access")
        or has_authority(request.user, "restaurant.manage_orders")
    ):
        raise PermissionDenied
    form = RestaurantItemVoidForm(request.POST, order_item=order_item)
    if not form.is_valid():
        error = "; ".join(
            error
            for errors in form.errors.values()
            for error in errors
        )
        _record_operation_failure(
            request,
            action="void",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            error=error,
            order_id=order_id,
            manager_username=form.cleaned_data.get(
                "manager_username",
                "",
            ),
            manager_pin=form.cleaned_data.get("manager_pin", ""),
        )
        messages.error(
            request,
            error,
        )
        return redirect("restaurant:order_detail", order_id=order_id)

    try:
        void = RestaurantOrderService.void_order_item(
            order_item.pk,
            quantity=form.cleaned_data["quantity"],
            reason=form.cleaned_data["reason"],
            reason_details=form.cleaned_data["reason_details"],
            manager_username=form.cleaned_data["manager_username"],
            manager_pin=form.cleaned_data["manager_pin"],
            user=request.user,
            ip_address=request.META.get("REMOTE_ADDR"),
        )
    except RestaurantServiceError as error:
        _record_operation_failure(
            request,
            action="void",
            entity_type="restaurant_order_item",
            entity_id=order_item.pk,
            error=error,
            order_id=order_id,
            manager_username=form.cleaned_data.get(
                "manager_username",
                "",
            ),
            manager_pin=form.cleaned_data.get("manager_pin", ""),
        )
        messages.error(request, str(error))
    else:
        messages.success(request, f"{void.quantity} x {void.item_name} voided.")
        if void.kitchen_ticket_id and not void.kitchen_ticket.print_jobs.exists():
            messages.warning(
                request,
                "The Void Ticket was recorded, but no kitchen printer is assigned to this item.",
            )
    return redirect("restaurant:order_detail", order_id=order_id)


@audit_permission_failure("order_add_items")
@login_required
@require_authority("restaurant.manage_orders")
@require_http_methods(["GET", "POST"])
def order_add_items(request, order_id):
    branch = _require_branch(request)
    order = get_object_or_404(
        RestaurantOrder.objects.select_related("table"),
        pk=order_id,
        branch=branch,
    )
    if request.method == "POST":
        form = RestaurantLinesForm(request.POST)
        if form.is_valid():
            try:
                RestaurantOrderService.add_items(
                    order.pk,
                    form.cleaned_data["lines_json"],
                )
            except RestaurantServiceError as error:
                messages.error(request, str(error))
            else:
                messages.success(request, "Items added to the order.")
        else:
            messages.error(request, "Review the new order items and try again.")
        return redirect("restaurant:order_detail", order_id=order.pk)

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
        messages.error(request, "Items cannot be added to a closed order.")
        return redirect("restaurant:order_detail", order_id=order.pk)

    setting = SystemSetting.objects.filter(company=branch.company).first()
    menu_items, combos, pos_menu_data, pos_color_data = _pos_menu_context(branch)
    return render(
        request,
        "restaurant/pos.html",
        {
            "form": RestaurantLinesForm(),
            "menu_items": menu_items,
            "combos": combos,
            "pos_menu_data": pos_menu_data,
            "pos_color_data": pos_color_data,
            "currency": setting.currency if setting else "EGP",
            "vat_rate": setting.vat_rate if setting else Decimal("14"),
            "vat_enabled": setting.default_vat_enabled if setting else True,
            "is_adding_to_order": True,
            "current_order": order,
            "requires_discount_manager_approval": False,
            "can_apply_discount": True,
            "has_open_till": True,
            "can_open_till": False,
            "modified_discounts_data": [],
        },
    )


@audit_permission_failure("apply_discount")
@login_required
@require_any_authority("restaurant.access", "restaurant.manage_orders")
@require_POST
def order_discount(request, order_id):
    order = get_object_or_404(
        RestaurantOrder.objects.select_related("branch"),
        pk=order_id,
    )
    discounts = active_modified_discounts(order.branch)
    form = RestaurantOrderDiscountForm(request.POST, discounts=discounts)
    if not form.is_valid():
        error = "; ".join(
            message
            for errors in form.errors.values()
            for message in errors
        )
        _record_operation_failure(
            request,
            action="discount",
            entity_type="restaurant_order",
            entity_id=order_id,
            error=error or "Invalid discount input.",
            order_id=order_id,
        )
        messages.error(request, error or "Enter a valid discount.")
        return redirect("restaurant:order_detail", order_id=order_id)
    try:
        RestaurantOrderService.apply_discount(
            order_id,
            discount=form.cleaned_data["discount"],
            user=request.user,
            manager_username=form.cleaned_data.get("manager_username", ""),
            manager_pin=form.cleaned_data.get("manager_pin", ""),
            ip_address=request.META.get("REMOTE_ADDR"),
        )
    except RestaurantServiceError as error:
        _record_operation_failure(
            request,
            action="discount",
            entity_type="restaurant_order",
            entity_id=order_id,
            error=error,
            order_id=order_id,
            manager_username=form.cleaned_data.get("manager_username", ""),
            manager_pin=form.cleaned_data.get("manager_pin", ""),
        )
        messages.error(request, str(error))
    else:
        messages.success(request, "Order discount updated.")
    return redirect("restaurant:order_detail", order_id=order_id)


@audit_permission_failure("send_to_kitchen")
@login_required
@require_authority("restaurant.manage_orders")
@require_POST
def order_send_to_kitchen(request, order_id):
    try:
        ticket = RestaurantOrderService.send_to_kitchen(order_id, request.user)
    except RestaurantServiceError as error:
        messages.error(request, str(error))
        return redirect("restaurant:order_detail", order_id=order_id)
    if ticket.print_jobs.exists():
        messages.success(
            request,
            f"Kitchen ticket {ticket.ticket_number} queued for network printing.",
        )
    else:
        messages.warning(
            request,
            "No kitchen printer is assigned to the new items; nothing was printed.",
        )
    return redirect("restaurant:order_detail", order_id=order_id)


@audit_permission_failure("void_order")
@login_required
@require_POST
def order_cancel(request, order_id):
    branch = _require_branch(request)
    order = get_object_or_404(
        RestaurantOrder.objects.prefetch_related("items"),
        pk=order_id,
        branch=branch,
    )
    if not (
        has_authority(request.user, "restaurant.access")
        or has_authority(request.user, "restaurant.manage_orders")
    ):
        raise PermissionDenied
    form = RestaurantOrderVoidForm(request.POST)
    if not form.is_valid():
        error = "; ".join(
            error
            for errors in form.errors.values()
            for error in errors
        )
        _record_operation_failure(
            request,
            action="void",
            entity_type="restaurant_order",
            entity_id=order.pk,
            error=error,
            order_id=order.pk,
            manager_username=form.cleaned_data.get(
                "manager_username",
                "",
            ),
            manager_pin=form.cleaned_data.get("manager_pin", ""),
        )
        messages.error(request, error)
        return redirect("restaurant:order_detail", order_id=order.pk)
    try:
        RestaurantOrderService.cancel_order(
            order_id,
            reason=form.cleaned_data["reason"],
            reason_details=form.cleaned_data["reason_details"],
            manager_username=form.cleaned_data["manager_username"],
            manager_pin=form.cleaned_data["manager_pin"],
            user=request.user,
            ip_address=request.META.get("REMOTE_ADDR"),
        )
    except RestaurantServiceError as error:
        _record_operation_failure(
            request,
            action="void",
            entity_type="restaurant_order",
            entity_id=order.pk,
            error=error,
            order_id=order.pk,
            manager_username=form.cleaned_data["manager_username"],
            manager_pin=form.cleaned_data["manager_pin"],
        )
        messages.error(request, str(error))
    else:
        messages.success(request, "Order voided.")
        if not order.kitchen_tickets.filter(
            is_void_ticket=True,
            print_jobs__isnull=False,
        ).exists() and order.items.exclude(
            kitchen_status=RestaurantOrderItem.KitchenStatus.NEW,
        ).exists():
            messages.warning(
                request,
                "The order was voided, but no kitchen printer is assigned to the sent items.",
            )
    return redirect("restaurant:order_detail", order_id=order.pk)


@audit_permission_failure("take_payment")
@login_required
@require_authority("restaurant.manage_orders")
def order_payment(request, order_id):
    branch = _require_branch(request)
    order = get_object_or_404(
        RestaurantOrder.objects.select_related("branch", "branch__company"),
        pk=order_id,
        branch=branch,
    )
    setting = SystemSetting.objects.filter(
        company=order.branch.company,
    ).first()
    if order.sales_invoice_id:
        return redirect("restaurant:order_detail", order_id=order.pk)
    checks = list(
        order.checks.prefetch_related(
            "payments",
            "assigned_items__order_item",
        )
    )
    if request.method == "POST":
        form = RestaurantPaymentForm(request.POST, setting=setting, checks=checks)
        if form.is_valid():
            try:
                tenders = form.cleaned_data["tenders_json"]
                if not tenders:
                    summary = _order_totals(order, setting)
                    outstanding = summary["total"] - (
                        order.payments.aggregate(total=Sum("amount"))["total"]
                        or Decimal("0")
                    )
                    tender_amount = form.cleaned_data["received_amount"]
                    if tender_amount is None:
                        tender_amount = outstanding
                    elif (
                        form.cleaned_data["payment_type"] == "cash"
                        and tender_amount > outstanding
                    ):
                        tender_amount = outstanding
                    if (
                        form.cleaned_data.get("check_id")
                        and checks
                    ):
                        selected_check = next(
                            check
                            for check in checks
                            if str(check.pk) == form.cleaned_data["check_id"]
                        )
                        check_paid = selected_check.payments.aggregate(
                            total=Sum("amount"),
                        )["total"] or Decimal("0")
                        tender_amount = (
                            form.cleaned_data["received_amount"]
                            if form.cleaned_data["received_amount"] is not None
                            else selected_check.amount_due - check_paid
                        )
                        if (
                            form.cleaned_data["payment_type"] == "cash"
                            and tender_amount > selected_check.amount_due - check_paid
                        ):
                            tender_amount = selected_check.amount_due - check_paid
                    tenders = [{
                        "payment_type": form.cleaned_data["payment_type"],
                        "amount": str(tender_amount),
                    }]
                till_session = TillSession.objects.filter(
                    opened_by=request.user,
                    status="OPEN",
                    branch=order.branch,
                ).first()
                payment, invoice = RestaurantOrderService.record_payment(
                    order_id,
                    received_amount=form.cleaned_data["received_amount"],
                    tenders=tenders,
                    check_id=form.cleaned_data.get("check_id") or None,
                    recorded_by=request.user,
                    till_session_id=till_session.pk if till_session else None,
                )
            except RestaurantServiceError as error:
                record_no_open_till_rejection(error)
                form.add_error(None, str(error))
            else:
                messages.success(
                    request,
                    f"Payment {payment.payment_number} recorded.",
                )
                if invoice:
                    return redirect(
                        "restaurant:order_invoice_print",
                        order_id=order.pk,
                    )
                return redirect(
                    "restaurant:payment_receipt_print",
                    payment_id=payment.pk,
                )
    else:
        form = RestaurantPaymentForm(setting=setting, checks=checks)

    totals = _order_totals(order, setting)
    paid_total = order.payments.aggregate(total=Sum("amount"))["total"] or Decimal("0")
    remaining = money(totals["total"] - paid_total)
    check_balances = []
    for check in checks:
        check_paid = check.payments.aggregate(total=Sum("amount"))["total"] or Decimal("0")
        check_balances.append({
            "check": check,
            "paid": check_paid,
            "remaining": money(check.amount_due - check_paid),
        })
    return render(
        request,
        "restaurant/payment.html",
        {
            "order": order,
            "form": form,
            "split_form": RestaurantSplitBillForm(),
            **totals,
            "currency": setting.currency if setting else "EGP",
            "checks": checks,
            "check_balances": check_balances,
            "split_items": order.items.filter(is_voided=False),
            "paid_total": paid_total,
            "remaining": remaining,
            "payment_history": order.payments.prefetch_related("tenders"),
            "allowed_payment_methods": (
                [method for method, _ in PAYMENT_METHOD_CHOICES
                 if not setting or method in (setting.payment_methods or [])]
            ),
        },
    )


@audit_permission_failure("split_bill")
@login_required
@require_authority("restaurant.manage_orders")
@require_POST
def order_split_bill(request, order_id):
    branch = _require_branch(request)
    form = RestaurantSplitBillForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose a valid number of checks.")
        return redirect("restaurant:order_payment", order_id=order_id)
    order = get_object_or_404(RestaurantOrder, pk=order_id, branch=branch)
    try:
        checks = RestaurantOrderService.create_split_checks(
            order_id,
            form.cleaned_data["split_method"],
            count=form.cleaned_data["check_count"],
            percentages=form.cleaned_data.get("percentages_json"),
            item_assignments=form.cleaned_data.get("item_assignments_json"),
        )
    except RestaurantServiceError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, f"Bill split into {len(checks)} checks.")
    return redirect("restaurant:order_payment", order_id=order_id)


def _payment_receipt_response(request, payment, print_record):
    setting = SystemSetting.objects.filter(
        company=payment.order.branch.company,
    ).first()
    totals = RestaurantOrderService._calculate_order_totals(
        payment.order,
        setting,
    )
    paid_through_receipt = payment.order.payments.filter(
        Q(created_at__lt=payment.created_at)
        | Q(created_at=payment.created_at, pk__lte=payment.pk)
    ).aggregate(
        total=Sum("amount"),
    )["total"] or Decimal("0")
    return render(
        request,
        "restaurant/payment_receipt.html",
        {
            "payment": payment,
            "print_record": print_record,
            "currency": setting.currency if setting else "EGP",
            "company_name": (
                setting.company_name
                if setting
                else payment.order.branch.company.name
            ),
            "receipt_header": setting.receipt_header if setting else "",
            "receipt_footer": setting.receipt_footer if setting else "",
            "remaining": money(totals["net_total"] - paid_through_receipt),
            "tenders": payment.tenders.all(),
        },
    )


@audit_permission_failure("print_payment_receipt")
@login_required
@require_authority("restaurant.manage_orders")
def payment_receipt_print(request, payment_id):
    branch = _require_branch(request)
    if not has_authority(request.user, "pos.print_receipts"):
        RestaurantAuditService.record(
            action="permission_denied",
            entity_type="restaurant_operation",
            branch=branch,
            actor=request.user,
            details={
                "attempted_action": "print_payment_receipt",
                "payment_id": payment_id,
                "path": request.path,
            },
        )
        messages.error(request, "Your POS role does not allow printing receipts.")
        return redirect("restaurant:orders")
    with transaction.atomic():
        payment = get_object_or_404(
            RestaurantPayment.objects.select_for_update().select_related(
                "order",
                "order__branch",
                "order__branch__company",
            ).prefetch_related("tenders"),
            pk=payment_id,
            branch=branch,
        )
        if payment.is_final_payment:
            messages.info(
                request,
                "The final payment is documented by the Invoice.",
            )
            return redirect("restaurant:order_detail", order_id=payment.order_id)
        if payment.receipt_prints.filter(is_reprint=False).exists():
            messages.info(
                request,
                "This payment receipt has already been printed.",
            )
            return redirect("restaurant:order_detail", order_id=payment.order_id)
        print_record = RestaurantPaymentReceiptPrint.objects.create(
            branch=branch,
            payment=payment,
            printed_by=request.user,
        )
    return _payment_receipt_response(request, payment, print_record)


@audit_permission_failure("reprint_payment_receipt")
@login_required
@require_authority("restaurant.manage_orders")
@require_POST
def payment_receipt_reprint(request, payment_id):
    branch = _require_branch(request)
    if not has_authority(request.user, "pos.reprint_payment_receipt"):
        raise PermissionDenied
    with transaction.atomic():
        payment = get_object_or_404(
            RestaurantPayment.objects.select_for_update().select_related(
                "order",
                "order__branch",
                "order__branch__company",
            ).prefetch_related("tenders"),
            pk=payment_id,
            branch=branch,
        )
        if payment.is_final_payment:
            messages.info(
                request,
                "The final payment is documented by the Invoice.",
            )
            return redirect("restaurant:order_detail", order_id=payment.order_id)
        if not payment.receipt_prints.filter(is_reprint=False).exists():
            messages.error(
                request,
                "Print the original payment receipt before reprinting it.",
            )
            return redirect("restaurant:order_detail", order_id=payment.order_id)
        print_record = RestaurantPaymentReceiptPrint.objects.create(
            branch=branch,
            payment=payment,
            printed_by=request.user,
            is_reprint=True,
        )
    return _payment_receipt_response(request, payment, print_record)


def _restaurant_document_response(request, order, document_type, print_record):
    setting = SystemSetting.objects.filter(
        company=order.branch.company,
    ).first()
    items = list(
        order.items.filter(is_voided=False)
        .prefetch_related("selected_modifiers")
    )
    for item in items:
        item.print_line_total = money(item.quantity * item.unit_price)

    totals = _order_totals(order, setting)
    return render(
        request,
        "restaurant/document_print.html",
        {
            "order": order,
            "document_type": document_type,
            "print_record": print_record,
            "items": items,
            **totals,
            "currency": setting.currency if setting else "EGP",
            "company_name": (
                setting.company_name if setting else order.branch.company.name
            ),
            "receipt_header": setting.receipt_header if setting else "",
            "receipt_footer": setting.receipt_footer if setting else "",
            "invoice": order.sales_invoice,
        },
    )


def _initial_document_print(request, order_id, document_type):
    if not has_authority(request.user, "pos.print_receipts"):
        RestaurantAuditService.record(
            action="permission_denied",
            entity_type="restaurant_operation",
            branch=getattr(request, "branch", None),
            actor=request.user,
            details={
                "attempted_action": (
                    "print_invoice"
                    if document_type == RestaurantDocumentPrint.DocumentType.INVOICE
                    else "print_guest_check"
                ),
                "order_id": order_id,
                "path": request.path,
            },
        )
        messages.error(
            request,
            "Your POS role does not allow printing restaurant documents.",
        )
        return redirect("restaurant:order_detail", order_id=order_id)

    with transaction.atomic():
        order = get_object_or_404(
            RestaurantOrder.objects.select_for_update().select_related(
                "branch",
                "branch__company",
            ),
            pk=order_id,
        )
        if document_type == RestaurantDocumentPrint.DocumentType.GUEST_CHECK:
            if (
                order.sales_invoice_id
                or order.status != RestaurantOrder.Status.READY
            ):
                messages.error(
                    request,
                    "A Guest Check is available only for an unpaid order sent to the kitchen.",
                )
                return redirect("restaurant:order_detail", order_id=order.pk)
        elif (
            order.sales_invoice_id is None
            or order.sales_invoice.payment_status != "paid"
            or not order.sales_invoice.is_posted
            or order.sales_invoice.is_cancelled
        ):
            messages.error(request, "A paid Invoice is not available for this order.")
            return redirect("restaurant:order_detail", order_id=order.pk)

        previous_print = order.document_prints.filter(
            document_type=document_type,
            is_reprint=False,
        ).first()
        if previous_print:
            messages.info(
                request,
                "This document has already been printed. Reprinting requires the matching POS authority.",
            )
            return redirect("restaurant:order_detail", order_id=order.pk)

        print_record = RestaurantDocumentPrint.objects.create(
            branch=order.branch,
            order=order,
            document_type=document_type,
            printed_by=request.user,
        )

    return _restaurant_document_response(
        request,
        order,
        document_type,
        print_record,
    )


def _reprint_restaurant_document(request, order_id, document_type, authority):
    if not has_authority(request.user, authority):
        raise PermissionDenied

    with transaction.atomic():
        order = get_object_or_404(
            RestaurantOrder.objects.select_for_update().select_related(
                "branch",
                "branch__company",
            ),
            pk=order_id,
        )
        has_initial_print = order.document_prints.filter(
            document_type=document_type,
            is_reprint=False,
        ).exists()
        if not has_initial_print:
            messages.error(request, "Print the original document before reprinting it.")
            return redirect("restaurant:order_detail", order_id=order.pk)
        if (
            document_type == RestaurantDocumentPrint.DocumentType.INVOICE
            and (
                order.sales_invoice_id is None
                or order.sales_invoice.payment_status != "paid"
                or not order.sales_invoice.is_posted
                or order.sales_invoice.is_cancelled
            )
        ):
            messages.error(request, "A paid Invoice is not available for this order.")
            return redirect("restaurant:order_detail", order_id=order.pk)
        print_record = RestaurantDocumentPrint.objects.create(
            branch=order.branch,
            order=order,
            document_type=document_type,
            printed_by=request.user,
            is_reprint=True,
        )

    return _restaurant_document_response(
        request,
        order,
        document_type,
        print_record,
    )


@audit_permission_failure("print_guest_check")
@login_required
@require_authority("restaurant.manage_orders")
def order_guest_check_print(request, order_id):
    return _initial_document_print(
        request,
        order_id,
        RestaurantDocumentPrint.DocumentType.GUEST_CHECK,
    )


@audit_permission_failure("reprint_guest_check")
@login_required
@require_authority("restaurant.manage_orders")
@require_POST
def order_guest_check_reprint(request, order_id):
    return _reprint_restaurant_document(
        request,
        order_id,
        RestaurantDocumentPrint.DocumentType.GUEST_CHECK,
        "pos.reprint_guest_check",
    )


@audit_permission_failure("print_invoice")
@login_required
@require_authority("restaurant.manage_orders")
def order_invoice_print(request, order_id):
    return _initial_document_print(
        request,
        order_id,
        RestaurantDocumentPrint.DocumentType.INVOICE,
    )


@audit_permission_failure("reprint_invoice")
@login_required
@require_authority("restaurant.manage_orders")
@require_POST
def order_invoice_reprint(request, order_id):
    return _reprint_restaurant_document(
        request,
        order_id,
        RestaurantDocumentPrint.DocumentType.INVOICE,
        "pos.reprint_invoice",
    )


def _order_totals(order, setting):
    totals = RestaurantOrderService._calculate_order_totals(order, setting)
    paid_total = order.payments.aggregate(
        total=Sum("amount"),
    )["total"] or Decimal("0")
    return {
        "subtotal": totals["subtotal"],
        "discount_amount": totals["discount_amount"],
        "item_discount_amount": totals["item_discount_amount"],
        "order_discount_amount": (
            totals["discount_amount"] - totals["item_discount_amount"]
        ),
        "net_after_discount": totals["subtotal"] - totals["discount_amount"],
        "is_charge_enabled": totals["is_charge_enabled"],
        "charge_rate": totals["charge_rate"],
        "charge_amount": totals["charge_amount"],
        "net_before_vat": totals["taxable_amount"],
        "vat_amount": totals["vat_amount"],
        "vat_rate": totals["vat_rate"],
        "total": totals["net_total"],
        "paid_total": paid_total,
        "remaining": money(totals["net_total"] - paid_total),
    }


@login_required
@require_authority("restaurant.manage_orders")
def kitchen_ticket_printer_print(request, order_id, ticket_id, printer_id):
    branch = _require_branch(request)
    ticket = get_object_or_404(
        KitchenTicket.objects.select_related("order"),
        pk=ticket_id,
        order_id=order_id,
        branch=branch,
    )
    printer = get_object_or_404(
        RestaurantDevice,
        pk=printer_id,
        branch=branch,
        device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
        is_active=True,
    )
    routed_items = (
        KitchenTicketItem.objects
        .filter(
            ticket=ticket,
            printer_routes__printer=printer,
        )
        .select_related("order_item")
        .prefetch_related("order_item__selected_modifiers")
        .distinct()
    )
    if not routed_items.exists():
        raise PermissionDenied
    return render(
        request,
        "restaurant/kitchen_printer_print.html",
        {
            "ticket": ticket,
            "printer": printer,
            "ticket_items": routed_items,
        },
    )


@login_required
@require_authority("restaurant.manage_orders")
@require_POST
def retry_kitchen_print_job(request, order_id, job_id):
    branch = _require_branch(request)
    job = get_object_or_404(
        KitchenPrintJob.objects.select_related("ticket"),
        pk=job_id,
        branch=branch,
        ticket__order_id=order_id,
    )
    if job.status in (
        KitchenPrintJob.Status.PRINTED,
        KitchenPrintJob.Status.PRINTING,
    ):
        messages.error(request, "This printer job cannot be retried in its current state.")
    else:
        job.status = KitchenPrintJob.Status.QUEUED
        job.attempts = 0
        job.last_error = ""
        job.next_attempt_at = timezone.now()
        job.save(
            update_fields=(
                "status",
                "attempts",
                "last_error",
                "next_attempt_at",
                "updated_at",
            ),
        )
        messages.success(request, "Kitchen ticket queued for printing again.")
    return redirect("restaurant:order_detail", order_id=order_id)


@login_required
def home(request):
    if has_authority(request.user, "dashboard.view"):
        return redirect("restaurant:dashboard")
    if has_authority(request.user, "restaurant.manage_orders"):
        return redirect("restaurant:pos")
    if has_authority(request.user, "restaurant.access"):
        return redirect("restaurant:orders")
    raise PermissionDenied


@login_required
@require_any_authority("restaurant.access", "restaurant.manage_tables")
def tables(request):
    _require_branch(request)
    section_options = list(RestaurantTableSection.objects.all())
    requested_section_id = request.GET.get("section", "")
    selected_section = next(
        (
            section
            for section in section_options
            if str(section.pk) == requested_section_id
        ),
        None,
    )
    open_orders = (
        RestaurantOrder.objects
        .filter(
            status__in=OPEN_ORDER_STATUSES,
            table__isnull=False,
        )
        .select_related("table")
        .order_by("-created_at")
    )
    order_by_table = {}
    for order in open_orders:
        order_by_table.setdefault(order.table_id, order)
    selected_sections = (
        [selected_section]
        if selected_section
        else section_options
    )
    sections = []
    for section in selected_sections:
        section_tables = [
            table
            for table in section.tables.all()
            if table.is_active or table.pk in order_by_table
        ]
        table_rows = [
            (table, order_by_table.get(table.pk))
            for table in section_tables
        ]
        sections.append({
            "section": section,
            "table_rows": table_rows,
            "has_open_orders": any(order for _, order in table_rows),
        })
    unassigned_tables = [
        (table, order_by_table.get(table.pk))
        for table in RestaurantTable.objects.filter(
            section__isnull=True,
        )
        if table.is_active or table.pk in order_by_table
    ] if selected_section is None else []
    return render(
        request,
        "restaurant/tables.html",
        {
            "section_options": section_options,
            "selected_section": selected_section,
            "sections": sections,
            "unassigned_tables": unassigned_tables,
        },
    )


def _table_customer_menu_url(request, table):
    return request.build_absolute_uri(
        reverse(
            "restaurant:customer_menu_view",
            kwargs={"table_uuid": table.qr_code_uuid},
        ),
    )


def _generate_table_qr_png(menu_url):
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=16,
        border=4,
    )
    qr.add_data(menu_url)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _table_qr_print_context(branch, tables):
    setting = SystemSetting.objects.filter(company=branch.company).first()
    restaurant_name = branch.company.name
    if setting:
        restaurant_name = (
            setting.brand_name.strip()
            or setting.company_name
            or restaurant_name
        )
    return {
        "restaurant_name": restaurant_name,
        "branch_name": branch.name,
        "tables": tables,
    }


@never_cache
@login_required
@require_authority("restaurant.manage_tables")
@require_GET
def table_qr_image(request, table_id):
    branch = _require_branch(request)
    table = get_object_or_404(
        RestaurantTable.objects.select_related("section"),
        pk=table_id,
        branch=branch,
        is_active=True,
    )
    return HttpResponse(
        _generate_table_qr_png(_table_customer_menu_url(request, table)),
        content_type="image/png",
    )


@never_cache
@login_required
@require_authority("restaurant.manage_tables")
@require_GET
def table_qr_print(request, table_id):
    branch = _require_branch(request)
    table = get_object_or_404(
        RestaurantTable.objects.select_related("section"),
        pk=table_id,
        branch=branch,
        is_active=True,
    )
    return render(
        request,
        "restaurant/table_qr_print.html",
        _table_qr_print_context(branch, [table]),
    )


@never_cache
@login_required
@require_authority("restaurant.manage_tables")
@require_GET
def tables_qr_print_all(request):
    branch = _require_branch(request)
    tables = list(
        RestaurantTable.objects
        .filter(branch=branch, is_active=True)
        .select_related("section")
        .order_by(
            "section__display_order",
            "section__name",
            "display_order",
            "name",
        )
    )
    return render(
        request,
        "restaurant/table_qr_print.html",
        _table_qr_print_context(branch, tables),
    )


@login_required
@require_authority("restaurant.manage_tables")
def table_section_create(request):
    branch = _require_branch(request)
    if request.method == "POST":
        form = RestaurantTableSectionForm(request.POST)
        if form.is_valid():
            try:
                section = RestaurantOrderService.create_table_section(
                    branch,
                    form.cleaned_data["name"],
                    form.cleaned_data["number_of_tables"],
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(
                    request,
                    f"Section {section.name} created with "
                    f"{form.cleaned_data['number_of_tables']} tables.",
                )
                return redirect("restaurant:tables")
    else:
        form = RestaurantTableSectionForm()
    return render(
        request,
        "restaurant/table_section_form.html",
        {"form": form},
    )


@login_required
@require_authority("restaurant.manage_tables")
def section_table_create(request, section_id):
    branch = _require_branch(request)
    section = get_object_or_404(
        RestaurantTableSection.objects,
        pk=section_id,
        branch=branch,
    )
    next_number = 1
    existing_numbers = [
        int(name)
        for name in section.tables.values_list("name", flat=True)
        if name.isdigit()
    ]
    if existing_numbers:
        next_number = max(existing_numbers) + 1

    if request.method == "POST":
        form = RestaurantTableForm(request.POST)
        if form.is_valid():
            try:
                table = RestaurantOrderService.create_table(
                    branch,
                    section=section,
                    **form.cleaned_data,
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, f"Table {table.name} added.")
                return redirect("restaurant:tables")
    else:
        form = RestaurantTableForm(initial={"name": str(next_number)})
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": f"Add table to {section.name}",
            "submit_label": "Save table",
            "cancel_url": "restaurant:tables",
        },
    )


def _section_has_open_orders(section):
    return RestaurantOrder.objects.filter(
        table__section=section,
        status__in=OPEN_ORDER_STATUSES,
    ).exists()


@login_required
@require_authority("restaurant.manage_tables")
def table_section_edit(request, section_id):
    branch = _require_branch(request)
    section = get_object_or_404(
        RestaurantTableSection.objects,
        pk=section_id,
        branch=branch,
    )
    if request.method == "POST" and request.POST.get("action") == "delete":
        with transaction.atomic():
            section = RestaurantTableSection.objects.select_for_update().get(
                pk=section.pk,
                branch=branch,
            )
            section_tables = list(
                section.tables.select_for_update().order_by("pk")
            )
            if _section_has_open_orders(section):
                messages.error(
                    request,
                    "A section with occupied tables cannot be edited or deleted. "
                    "Close all open orders first.",
                )
                return redirect("restaurant:tables")

            section_name = section.name
            for table in section_tables:
                has_order_history = RestaurantOrder.objects.filter(
                    table=table,
                ).exists()
                if not has_order_history:
                    table.delete()
                    continue

                table.is_active = False
                table.section = None
                archived_name = f"Archived table {table.pk}"
                suffix = 2
                while RestaurantTable.objects.filter(
                    branch=branch,
                    section__isnull=True,
                    name=archived_name,
                ).exclude(pk=table.pk).exists():
                    archived_name = f"Archived table {table.pk} ({suffix})"
                    suffix += 1
                table.name = archived_name
                table.save(
                    update_fields=("is_active", "section", "name"),
                )
            section.delete()
        messages.success(
            request,
            f"Section {section_name} was deleted. Historical orders were preserved.",
        )
        return redirect("restaurant:tables")

    if _section_has_open_orders(section):
        messages.error(
            request,
            "A section with occupied tables cannot be edited or deleted. "
            "Close all open orders first.",
        )
        return redirect("restaurant:tables")

    if request.method == "POST":
        form = RestaurantTableSectionNameForm(
            request.POST,
            instance=section,
        )
        if form.is_valid():
            try:
                with transaction.atomic():
                    section = RestaurantTableSection.objects.select_for_update().get(
                        pk=section.pk,
                        branch=branch,
                    )
                    list(section.tables.select_for_update().order_by("pk"))
                    if _section_has_open_orders(section):
                        raise RestaurantServiceError(
                            "A section with occupied tables cannot be edited or deleted. "
                            "Close all open orders first."
                        )
                    section.name = form.cleaned_data["name"]
                    section.full_clean()
                    section.save(update_fields=("name",))
            except RestaurantServiceError as error:
                messages.error(request, str(error))
                return redirect("restaurant:tables")
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(request, f"Section {section.name} updated.")
                return redirect("restaurant:tables")
    else:
        form = RestaurantTableSectionNameForm(instance=section)
    return render(
        request,
        "restaurant/table_section_edit.html",
        {"form": form, "section": section},
    )


def _parse_ordered_ids(raw_ids):
    if not isinstance(raw_ids, list) or any(
        not isinstance(value, int) or isinstance(value, bool)
        for value in raw_ids
    ):
        raise ValueError("Expected a list of integer IDs.")
    if len(raw_ids) != len(set(raw_ids)):
        raise ValueError("Duplicate IDs are not allowed.")
    return raw_ids


@login_required
@require_authority("restaurant.manage_tables")
@require_POST
def reorder_table_sections(request):
    branch = _require_branch(request)
    try:
        payload = json.loads(request.body)
        ordered_ids = _parse_ordered_ids(payload.get("section_ids"))
    except (json.JSONDecodeError, UnicodeDecodeError, AttributeError, ValueError):
        return JsonResponse({"error": "Invalid section order."}, status=400)

    with transaction.atomic():
        sections = list(
            RestaurantTableSection.objects.select_for_update()
            .filter(branch=branch)
            .order_by("display_order", "pk")
        )
        if set(ordered_ids) != {section.pk for section in sections}:
            return JsonResponse({"error": "Section list has changed."}, status=409)
        for position, section_id in enumerate(ordered_ids):
            RestaurantTableSection.objects.filter(
                pk=section_id,
                branch=branch,
            ).update(display_order=position)
    return JsonResponse({"saved": True})


@login_required
@require_authority("restaurant.manage_tables")
@require_POST
def reorder_section_tables(request):
    branch = _require_branch(request)
    try:
        payload = json.loads(request.body)
        ordered_ids = _parse_ordered_ids(payload.get("table_ids"))
        section_id = payload.get("section_id")
        if section_id is not None and (
            not isinstance(section_id, int) or isinstance(section_id, bool)
        ):
            raise ValueError("Invalid section ID.")
    except (json.JSONDecodeError, UnicodeDecodeError, AttributeError, ValueError):
        return JsonResponse({"error": "Invalid table order."}, status=400)

    section = None
    if section_id is not None:
        section = get_object_or_404(
            RestaurantTableSection.objects,
            pk=section_id,
            branch=branch,
        )
    with transaction.atomic():
        all_open_table_ids = set(
            RestaurantOrder.objects.filter(
                table__branch=branch,
                status__in=OPEN_ORDER_STATUSES,
            ).values_list("table_id", flat=True)
        )
        tables = RestaurantTable.objects.select_for_update().filter(branch=branch)
        if section is None:
            tables = tables.filter(section__isnull=True)
            displayable_ids = {
                table.pk
                for table in tables
                if table.is_active or table.pk in all_open_table_ids
            }
        else:
            tables = tables.filter(section=section)
            displayable_ids = {
                table.pk
                for table in tables
                if table.is_active or table.pk in all_open_table_ids
            }
        if set(ordered_ids) != displayable_ids:
            return JsonResponse({"error": "Table list has changed."}, status=409)
        for position, table_id in enumerate(ordered_ids):
            RestaurantTable.objects.filter(
                pk=table_id,
                branch=branch,
                section=section,
            ).update(display_order=position)
    return JsonResponse({"saved": True})


@login_required
@require_authority("restaurant.manage_tables")
def table_edit(request, table_id):
    branch = _require_branch(request)
    table = get_object_or_404(
        RestaurantTable.objects,
        pk=table_id,
        branch=branch,
    )
    if request.method == "POST" and request.POST.get("action") == "delete":
        with transaction.atomic():
            table = RestaurantTable.objects.select_for_update().get(
                pk=table.pk,
                branch=branch,
            )
            if RestaurantOrder.objects.filter(
                table=table,
                status__in=OPEN_ORDER_STATUSES,
            ).exists():
                messages.error(
                    request,
                    "An occupied table cannot be edited or removed. "
                    "Close its open orders first.",
                )
                return redirect("restaurant:tables")
            table_name = table.name
            table.is_active = False
            table.save(update_fields=("is_active",))
        messages.success(
            request,
            f"Table {table_name} was removed from active tables. "
            "Its order history has been preserved.",
        )
        return redirect("restaurant:tables")

    if RestaurantOrder.objects.filter(
        table=table,
        status__in=OPEN_ORDER_STATUSES,
    ).exists():
        messages.error(
            request,
            "An occupied table cannot be edited or removed. "
            "Close its open orders first.",
        )
        return redirect("restaurant:tables")

    if request.method == "POST":
        form = RestaurantTableForm(request.POST, instance=table)
        if form.is_valid():
            try:
                with transaction.atomic():
                    updated_table = RestaurantTable.objects.select_for_update().get(
                        pk=table.pk,
                        branch=branch,
                    )
                    if RestaurantOrder.objects.filter(
                        table=updated_table,
                        status__in=OPEN_ORDER_STATUSES,
                    ).exists():
                        raise RestaurantServiceError(
                            "An occupied table cannot be edited or removed. "
                            "Close its open orders first."
                        )
                    updated_table.name = form.cleaned_data["name"]
                    updated_table.capacity = form.cleaned_data["capacity"]
                    updated_table.full_clean()
                    updated_table.save()
            except RestaurantServiceError as error:
                messages.error(request, str(error))
                return redirect("restaurant:tables")
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(request, f"Table {updated_table.name} updated.")
                return redirect("restaurant:tables")
    else:
        form = RestaurantTableForm(instance=table)
    form.fields["name"].label = "Edit Table Name"
    form.fields["capacity"].label = "Edit Number Of Seats"
    return render(
        request,
        "restaurant/table_edit.html",
        {"form": form, "table": table},
    )


@login_required
@require_authority("restaurant.manage_tables")
def table_create(request):
    branch = _require_branch(request)
    if request.method == "POST":
        form = RestaurantTableForm(request.POST)
        if form.is_valid():
            try:
                table = RestaurantOrderService.create_table(
                    branch,
                    **form.cleaned_data,
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, f"Table {table.name} created.")
                return redirect("restaurant:tables")
    else:
        form = RestaurantTableForm()
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": "Add restaurant table",
            "submit_label": "Save table",
            "cancel_url": "restaurant:tables",
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
def menu(request):
    _require_branch(request)
    major_categories = MajorCategory.objects.prefetch_related(
        "family_categories__menu_items",
    )
    family_categories = Category.objects.filter(
        is_active=True,
        major_category__isnull=False,
    )
    return render(
        request,
        "restaurant/menu.html",
        {
            "major_categories": major_categories,
            "has_major_categories": major_categories.exists(),
            "has_family_categories": family_categories.exists(),
            "unassigned_family_categories": (
                Category.objects.filter(major_category__isnull=True)
                .prefetch_related("menu_items")
            ),
        },
    )


def _require_system_admin(request):
    if not request.user.is_superuser:
        raise PermissionDenied


@login_required
def device_list(request):
    _require_system_admin(request)
    branch = _require_branch(request)
    devices = RestaurantDevice.objects.filter(branch=branch)
    return render(
        request,
        "restaurant/device_list.html",
        {"devices": devices, "branch": branch},
    )


@login_required
def device_create(request):
    _require_system_admin(request)
    branch = _require_branch(request)
    if request.method == "POST":
        form = RestaurantDeviceForm(request.POST, branch=branch)
        if form.is_valid():
            device = form.save(commit=False)
            device.branch = branch
            try:
                device.full_clean()
                device.save()
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(request, f"Device {device.name} registered.")
                return redirect("restaurant:device_list")
    else:
        form = RestaurantDeviceForm(branch=branch)
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": "Register network device",
            "submit_label": "Register device",
            "cancel_url": "restaurant:device_list",
        },
    )


@login_required
def device_edit(request, device_id):
    _require_system_admin(request)
    branch = _require_branch(request)
    device = get_object_or_404(
        RestaurantDevice,
        pk=device_id,
        branch=branch,
    )
    if request.method == "POST":
        form = RestaurantDeviceForm(
            request.POST,
            instance=device,
            branch=branch,
        )
        if form.is_valid():
            updated_device = form.save(commit=False)
            updated_device.branch = branch
            try:
                updated_device.full_clean()
                updated_device.save()
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(
                    request,
                    f"Device {updated_device.name} updated.",
                )
                return redirect("restaurant:device_list")
    else:
        form = RestaurantDeviceForm(instance=device, branch=branch)
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": f"Edit device: {device.name}",
            "submit_label": "Save device",
            "cancel_url": "restaurant:device_list",
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
def menu_products(request):
    branch = _require_branch(request)
    major_categories = MajorCategory.objects.filter(
        company=branch.company,
    )
    family_categories = Category.objects.filter(
        company=branch.company,
        major_category__isnull=False,
    )
    major_category_id = request.GET.get("major_category", "").strip()
    family_category_id = request.GET.get("family_category", "").strip()
    query = request.GET.get("q", "").strip()[:100]

    if (
        major_category_id.isdecimal()
        and major_categories.filter(pk=major_category_id).exists()
    ):
        family_categories = family_categories.filter(
            major_category_id=major_category_id,
        )
    else:
        major_category_id = ""

    menu_items = (
        RestaurantMenuItem.objects
        .select_related(
            "product",
            "category",
            "category__major_category",
        )
        .prefetch_related(
            "modifier_groups",
            "recipe_ingredients__ingredient__category__major_category",
            Prefetch(
                "kitchen_printers",
                queryset=RestaurantDevice.objects.filter(
                    branch=branch,
                    device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
                ),
            ),
        )
    )
    if major_category_id:
        menu_items = menu_items.filter(
            category__major_category_id=major_category_id,
        )
    if (
        family_category_id.isdecimal()
        and family_categories.filter(pk=family_category_id).exists()
    ):
        menu_items = menu_items.filter(category_id=family_category_id)
    else:
        family_category_id = ""
    if query:
        menu_items = menu_items.filter(
            Q(product__name__icontains=query)
            | Q(product__product_code__icontains=query)
            | Q(product__barcode__icontains=query)
        )

    setting = SystemSetting.objects.filter(
        company=branch.company,
    ).order_by("pk").first()
    if setting and setting.digital_menu_published_config is not None:
        published_items = _configured_menu_items(
            setting.digital_menu_published_config,
        )
        visible_ids = {
            int(item_id)
            for item_id, item_config in published_items.items()
            if item_config["visible"]
        }
        menu_items = menu_items.annotate(
            digital_menu_visible=Case(
                When(pk__in=visible_ids, then=Value(True)),
                default=Value(False),
                output_field=BooleanField(),
            )
        )
    else:
        menu_items = menu_items.annotate(
            digital_menu_visible=F("show_on_customer_menu"),
        )

    return render(
        request,
        "restaurant/menu_products.html",
        {
            "menu_items": menu_items,
            "major_categories": major_categories,
            "family_categories": family_categories,
            "selected_major_category": major_category_id,
            "selected_family_category": family_category_id,
            "product_query": query,
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
def menu_product_create(request):
    branch = _require_branch(request)
    inventory_is_enabled = inventory_enabled(branch, request=request)
    if not Category.objects.filter(
        company=branch.company,
        is_active=True,
        major_category__company=branch.company,
        major_category__is_active=True,
    ).exists():
        messages.error(
            request,
            "Create a major category and family category before adding menu products.",
        )
        return redirect("restaurant:menu")
    if request.method == "POST":
        can_assign_printers = has_authority(
            request.user,
            "restaurant.assign_item_printers",
        )
        form = RestaurantMenuProductForm(
            request.POST,
            company=branch.company,
            branch=branch,
            inventory_enabled=inventory_is_enabled,
            allow_printer_assignment=can_assign_printers,
        )
        if form.is_valid():
            try:
                RestaurantOrderService.create_menu_product(
                    branch.company,
                    **form.cleaned_data,
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Menu product created.")
                return redirect("restaurant:menu_products")
        else:
            messages.error(
                request,
                "The product was not saved. Review the highlighted fields and try again.",
            )
    else:
        form = RestaurantMenuProductForm(
            company=branch.company,
            branch=branch,
            inventory_enabled=inventory_is_enabled,
            allow_printer_assignment=has_authority(
                request.user,
                "restaurant.assign_item_printers",
            ),
        )
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": "Add menu product",
            "submit_label": "Save menu product",
            "cancel_url": "restaurant:menu_products",
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
def menu_products_import_template(request):
    branch = _require_branch(request)
    return build_menu_products_template(
        branch.company,
        inventory_enabled=inventory_enabled(branch, request=request),
    )


@login_required
@require_authority("restaurant.manage_menu")
def menu_products_import(request):
    branch = _require_branch(request)
    inventory_is_enabled = inventory_enabled(branch, request=request)
    errors = []
    if request.method == "POST":
        form = RestaurantMenuProductImportForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                imported_count = import_menu_products(
                    branch.company,
                    form.cleaned_data["file"],
                    inventory_enabled=inventory_is_enabled,
                )
            except MenuProductImportError as error:
                errors = error.errors
            else:
                messages.success(
                    request,
                    f"Successfully imported {imported_count} menu product(s).",
                )
                return redirect("restaurant:menu_products")
    else:
        form = RestaurantMenuProductImportForm()
    return render(
        request,
        "restaurant/menu_products_import.html",
        {
            "form": form,
            "errors": errors,
            "inventory_enabled": inventory_is_enabled,
        },
        status=400 if errors else 200,
    )


@login_required
@require_authority("restaurant.manage_menu")
def menu_modifiers(request):
    _require_branch(request)
    return render(
        request,
        "restaurant/menu_modifiers.html",
        {
            "modifier_groups": (
                MenuModifierGroup.objects
                .prefetch_related("options", "menu_items__product")
            ),
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
def menu_combos(request):
    _require_branch(request)
    return render(
        request,
        "restaurant/menu_combos.html",
        {
            "combos": RestaurantCombo.objects.prefetch_related(
                "items__product",
                "items__category",
            ),
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
def menu_category_create(request):
    branch = _require_branch(request)
    if not MajorCategory.objects.exists():
        messages.error(request, "Create a major category before adding a family category.")
        return redirect("restaurant:menu")
    if request.method == "POST":
        form = FamilyCategoryForm(request.POST)
        if form.is_valid():
            try:
                RestaurantOrderService.create_family_category(
                    branch.company,
                    **form.cleaned_data,
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Family category created.")
                return redirect("restaurant:menu")
    else:
        form = FamilyCategoryForm()
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": "Add family category",
            "submit_label": "Save family category",
            "cancel_url": "restaurant:menu",
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
def major_category_create(request):
    branch = _require_branch(request)
    if request.method == "POST":
        form = MajorCategoryForm(request.POST)
        if form.is_valid():
            try:
                RestaurantOrderService.create_major_category(
                    branch.company,
                    **form.cleaned_data,
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Major category created.")
                return redirect("restaurant:menu")
    else:
        form = MajorCategoryForm()
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": "Add major category",
            "submit_label": "Save major category",
            "cancel_url": "restaurant:menu",
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
def family_category_edit(request, category_id):
    branch = _require_branch(request)
    category = get_object_or_404(Category, pk=category_id)
    if request.method == "POST":
        form = FamilyCategoryForm(request.POST, instance=category)
        if form.is_valid():
            try:
                RestaurantOrderService.update_family_category(
                    branch.company,
                    category,
                    **form.cleaned_data,
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Family category updated.")
                return redirect("restaurant:menu")
    else:
        form = FamilyCategoryForm(instance=category)
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": "Edit family category",
            "submit_label": "Save changes",
            "cancel_url": "restaurant:menu",
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
def menu_item_create(request):
    branch = _require_branch(request)
    inventory_is_enabled = inventory_enabled(branch, request=request)
    can_assign_printers = has_authority(
        request.user,
        "restaurant.assign_item_printers",
    )
    if not Category.objects.filter(
        is_active=True,
        major_category__isnull=False,
    ).exists():
        messages.error(request, "Create a major category and family category before adding menu items.")
        return redirect("restaurant:menu")
    if request.method == "POST":
        form = RestaurantMenuItemForm(
            request.POST,
            branch=branch,
            inventory_enabled=inventory_is_enabled,
            allow_printer_assignment=can_assign_printers,
        )
        if form.is_valid():
            values = {
                name: value
                for name, value in form.cleaned_data.items()
                if name != "modifier_groups"
            }
            try:
                RestaurantOrderService.create_menu_item(
                    branch.company,
                    modifier_groups=form.cleaned_data["modifier_groups"],
                    **values,
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Menu item created.")
                return redirect("restaurant:menu_products")
    else:
        form = RestaurantMenuItemForm(
            branch=branch,
            inventory_enabled=inventory_is_enabled,
            allow_printer_assignment=can_assign_printers,
        )
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": "Add menu item",
            "submit_label": "Save menu item",
            "cancel_url": "restaurant:menu_products",
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
def menu_item_edit(request, menu_item_id):
    branch = _require_branch(request)
    inventory_is_enabled = inventory_enabled(branch, request=request)
    can_assign_printers = has_authority(
        request.user,
        "restaurant.assign_item_printers",
    )
    menu_item = get_object_or_404(
        RestaurantMenuItem.objects.select_related("product"),
        pk=menu_item_id,
        company=branch.company,
    )
    if request.method == "POST":
        form = RestaurantMenuItemUpdateForm(
            request.POST,
            instance=menu_item,
            initial={"selling_price": menu_item.product.selling_price},
            branch=branch,
            inventory_enabled=inventory_is_enabled,
            allow_printer_assignment=can_assign_printers,
        )
        if form.is_valid():
            values = {
                name: value
                for name, value in form.cleaned_data.items()
                if name != "modifier_groups"
            }
            try:
                RestaurantOrderService.update_menu_item(
                    branch.company,
                    menu_item,
                    modifier_groups=form.cleaned_data["modifier_groups"],
                    **values,
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Menu item updated.")
                return redirect("restaurant:menu_products")
    else:
        form = RestaurantMenuItemUpdateForm(
            instance=menu_item,
            initial={"selling_price": menu_item.product.selling_price},
            branch=branch,
            inventory_enabled=inventory_is_enabled,
            allow_printer_assignment=can_assign_printers,
        )
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": f"Edit {menu_item.product.name}",
            "submit_label": "Save changes",
            "cancel_url": "restaurant:menu_products",
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
@require_POST
def menu_item_remove(request, menu_item_id):
    branch = _require_branch(request)
    menu_item = get_object_or_404(
        RestaurantMenuItem,
        pk=menu_item_id,
        company=branch.company,
    )
    menu_item.is_available = False
    menu_item.save(update_fields=("is_available",))
    messages.success(
        request,
        f"{menu_item.product.name} was removed from the active menu. "
        "Order history has been preserved.",
    )
    return redirect("restaurant:menu_products")


@login_required
@require_authority("restaurant.manage_menu")
def modifier_group_create(request):
    branch = _require_branch(request)
    if request.method == "POST":
        form = MenuModifierGroupForm(request.POST)
        if form.is_valid():
            try:
                RestaurantOrderService.create_modifier_group(
                    branch.company,
                    **form.cleaned_data,
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Modifier group created.")
                return redirect("restaurant:menu_modifiers")
    else:
        form = MenuModifierGroupForm()
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": "Add modifier group",
            "submit_label": "Save modifier group",
            "cancel_url": "restaurant:menu_modifiers",
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
def modifier_group_edit(request, group_id):
    branch = _require_branch(request)
    group = get_object_or_404(
        MenuModifierGroup,
        pk=group_id,
        company=branch.company,
    )
    if request.method == "POST":
        form = MenuModifierGroupForm(request.POST, instance=group)
        if form.is_valid():
            try:
                RestaurantOrderService.update_modifier_group(
                    branch.company,
                    group,
                    **form.cleaned_data,
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Modifier group updated.")
                return redirect("restaurant:menu_modifiers")
    else:
        form = MenuModifierGroupForm(instance=group)
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": "Edit modifier group",
            "submit_label": "Save changes",
            "cancel_url": "restaurant:menu_modifiers",
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
def modifier_option_edit(request, option_id):
    branch = _require_branch(request)
    option = get_object_or_404(
        MenuModifierOption,
        pk=option_id,
        company=branch.company,
    )
    if request.method == "POST":
        form = MenuModifierOptionForm(
            request.POST,
            instance=option,
            company=branch.company,
        )
        if form.is_valid():
            try:
                RestaurantOrderService.update_modifier_option(
                    branch.company,
                    option,
                    **form.cleaned_data,
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Modifier option updated.")
                return redirect("restaurant:menu_modifiers")
    else:
        form = MenuModifierOptionForm(
            instance=option,
            company=branch.company,
        )
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": "Edit modifier option",
            "submit_label": "Save changes",
            "cancel_url": "restaurant:menu_modifiers",
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
def modifier_option_create(request):
    branch = _require_branch(request)
    if request.method == "POST":
        form = MenuModifierOptionForm(request.POST, company=branch.company)
        if form.is_valid():
            try:
                RestaurantOrderService.create_modifier_option(
                    branch.company,
                    **form.cleaned_data,
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Modifier option created.")
                return redirect("restaurant:menu_modifiers")
    else:
        form = MenuModifierOptionForm(company=branch.company)
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": "Add modifier option",
            "submit_label": "Save modifier option",
            "cancel_url": "restaurant:menu_modifiers",
        },
    )


@login_required
@require_authority("restaurant.manage_menu")
def combo_create(request):
    branch = _require_branch(request)
    if request.method == "POST":
        form = RestaurantComboForm(request.POST)
        if form.is_valid():
            try:
                RestaurantOrderService.create_combo(
                    branch.company,
                    name=form.cleaned_data["name"],
                    items=form.cleaned_data["items"],
                    price=form.cleaned_data["price"],
                    is_active=form.cleaned_data["is_active"],
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Combo created.")
                return redirect("restaurant:menu_combos")
    else:
        form = RestaurantComboForm()
    return render(
        request,
        "restaurant/simple_form.html",
        {
            "form": form,
            "page_title": "Add combo",
            "submit_label": "Save combo",
            "cancel_url": "restaurant:menu_combos",
        },
    )


@inventory_module_required
@login_required
@require_authority("restaurant.manage_menu")
def recipe_edit(request, menu_item_id):
    branch = _require_branch(request)
    menu_item = get_object_or_404(
        RestaurantMenuItem.objects.select_related("product"),
        pk=menu_item_id,
    )
    if request.method == "POST":
        form = RecipeIngredientForm(request.POST)
        if form.is_valid():
            try:
                RestaurantOrderService.add_recipe_ingredient(
                    branch.company,
                    menu_item,
                    **form.cleaned_data,
                )
            except RestaurantServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Recipe ingredient added.")
                return redirect("restaurant:recipe_edit", menu_item_id=menu_item.pk)
    else:
        form = RecipeIngredientForm()
    return render(
        request,
        "restaurant/recipe.html",
        {
            "form": form,
            "menu_item": menu_item,
            "recipe_lines": menu_item.recipe_ingredients.select_related(
                "ingredient__category__major_category",
            ),
        },
    )


@inventory_module_required
@login_required
@require_authority("restaurant.manage_menu")
@require_POST
def recipe_ingredient_delete(request, menu_item_id, ingredient_id):
    branch = _require_branch(request)
    menu_item = get_object_or_404(
        RestaurantMenuItem.objects,
        pk=menu_item_id,
        company=branch.company,
    )
    ingredient = get_object_or_404(
        RecipeIngredient.objects,
        pk=ingredient_id,
        menu_item=menu_item,
    )
    try:
        RestaurantOrderService.remove_recipe_ingredient(
            branch.company,
            ingredient,
        )
    except RestaurantServiceError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, "Recipe ingredient removed.")
    return redirect("restaurant:recipe_edit", menu_item_id=menu_item.pk)
