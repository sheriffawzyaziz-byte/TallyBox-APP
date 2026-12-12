from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import redirect, render
from django.utils.dateparse import parse_date
from django.utils import timezone
from django.utils.translation import gettext as _

from products.models import Product
from accounts.permissions import has_authority
from products.category_filters import (
    category_filter_state,
    filter_products_by_category,
)
from accounts.permissions import require_authority

from .features import inventory_module_required
from .forms import (
    InventorySpotCheckForm,
    OpeningBalanceForm,
    OperationalWasteForm,
    StocktakeCreateForm,
    StocktakeApprovalForm,
    InventoryTransferCreateForm,
)
from .models import (
    InventoryMovement,
    InventoryValuation,
    OpeningBalanceDocument,
    WasteLog,
    InventoryTransfer,
    InventoryTransferItem,
)
from .opening_balances import OpeningBalanceService
from .services import InventoryService
from .waste import WasteRecordingService
from .stocktake import StocktakeService
from .transfers import InventoryTransferService
from .models import StocktakeSession
from reports.exports import report_response
from tenancy.context import get_active_branch
from reports.access import report_scope


@inventory_module_required
@require_authority("inventory.view")
def inventory_list(request):
    category_filters = category_filter_state(request)
    scope = report_scope(request, "inventory.view")
    branch_ids = scope["branch_ids"]
    if scope["errors"]:
        branch_ids = set()
    date_from = parse_date(request.GET.get("date_from", "").strip()) or None
    date_to = parse_date(request.GET.get("date_to", "").strip()) or None
    product_id = request.GET.get("product", "").strip()
    movement_type = request.GET.get("movement_type", "").strip()
    source_reference = request.GET.get("source", "").strip()
    matching_products = filter_products_by_category(
        Product.objects.filter(
            is_stock_item=True,
            restaurant_menu_item__isnull=True,
        ),
        category_filters,
    )
    movements = (
        InventoryMovement.objects
        .filter(
            product__in=matching_products,
            branch_id__in=branch_ids,
        )
        .select_related(
            "product__category__major_category",
            "branch",
            "receiving_document_item",
            "opening_balance_item",
            "stocktake_item",
            "transfer_item",
        )
        .order_by("-id")
    )
    if date_from:
        movements = movements.filter(movement_date__date__gte=date_from)
    if date_to:
        movements = movements.filter(movement_date__date__lte=date_to)
    if product_id.isdecimal():
        movements = movements.filter(product_id=int(product_id))
    if movement_type in dict(InventoryMovement.MOVEMENT_TYPES):
        movements = movements.filter(movement_type=movement_type)
    if source_reference:
        movements = movements.filter(reference_no__icontains=source_reference)

    return render(
        request,
        "inventory/list.html",
        {
            "movements": movements,
            "category_filters": category_filters,
            "movement_types": InventoryMovement.MOVEMENT_TYPES,
            "branches": scope["branches"],
            "filters": {
                "date_from": request.GET.get("date_from", ""),
                "date_to": request.GET.get("date_to", ""),
                "product": product_id,
                "movement_type": movement_type,
                "source": source_reference,
                "branch": scope["branch_value"],
            },
            "can_create_opening_balance": has_authority(
                request.user,
                "inventory.spot_check",
            ),
        }
    )


@inventory_module_required
@require_authority("inventory.spot_check")
def opening_balance_create(request):
    branch = get_active_branch()
    if branch is None:
        messages.error(request, _("Select an active branch."))
        return redirect("inventory")

    form = OpeningBalanceForm(
        request.POST if request.method == "POST" else None,
        branch=branch,
    )
    if request.method == "POST" and form.is_valid():
        try:
            document = OpeningBalanceService.create_and_approve(
                branch=branch,
                actor=request.user,
                notes=form.cleaned_data["notes"],
                items=[{
                    "product": form.cleaned_data["product"],
                    "quantity": form.cleaned_data["quantity"],
                    "unit_cost": form.cleaned_data["unit_cost"],
                }],
            )
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(
                request,
                _("Opening balance %(reference)s approved and posted.") % {
                    "reference": document.reference_no,
                },
            )
            return redirect("opening_balance_create")

    documents = (
        OpeningBalanceDocument.objects
        .filter(branch=branch)
        .prefetch_related("items__product", "approved_by")
        .order_by("-created_at", "-pk")
    )
    return render(
        request,
        "inventory/opening_balance_create.html",
        {
            "form": form,
            "documents": documents,
        },
    )


@inventory_module_required
@require_authority("inventory.spot_check")
def operational_waste_create(request):
    branch = get_active_branch()
    if branch is None:
        messages.error(request, _("Select an active branch."))
        return redirect("inventory")

    form = OperationalWasteForm(
        request.POST if request.method == "POST" else None,
        branch=branch,
    )
    if request.method == "POST" and form.is_valid():
        try:
            WasteRecordingService.record(
                branch=branch,
                product=form.cleaned_data["product"],
                quantity=form.cleaned_data["quantity"],
                reason=form.cleaned_data["reason"],
                recorded_by=request.user,
                notes=form.cleaned_data["notes"],
            )
        except (ValueError, ValidationError) as error:
            form.add_error(None, error)
        else:
            messages.success(request, _("Waste recorded and posted."))
            return redirect("operational_waste_create")

    records = (
        WasteLog.objects
        .filter(branch=branch)
        .select_related("product", "user", "inventory_movement")
        .order_by("-created_at", "-pk")
    )
    return render(
        request,
        "inventory/operational_waste.html",
        {
            "form": form,
            "records": records,
        },
    )


@inventory_module_required
@require_authority("inventory.view")
def inventory_transfer_list(request):
    branch = get_active_branch()
    if branch is None:
        return redirect("inventory")
    transfers = (
        InventoryTransfer.objects
        .filter(Q(source_branch=branch) | Q(destination_branch=branch))
        .select_related("source_branch", "destination_branch", "created_by")
        .prefetch_related("items__product")
        .distinct()
        .order_by("-created_at", "-pk")
    )
    return render(
        request,
        "inventory/transfer_list.html",
        {
            "transfers": transfers,
            "branch": branch,
            "can_create": has_authority(
                request.user,
                "inventory.create_transfers",
            ),
        },
    )


@inventory_module_required
@require_authority("inventory.create_transfers")
def inventory_transfer_create(request):
    branch = get_active_branch()
    if branch is None:
        messages.error(request, _("Select an active branch."))
        return redirect("inventory_transfer_list")
    form = InventoryTransferCreateForm(
        request.POST if request.method == "POST" else None,
        source_branch=branch,
    )
    if request.method == "POST" and form.is_valid():
        try:
            transfer = InventoryTransferService.create(
                source_branch=branch,
                destination_branch=form.cleaned_data["destination_branch"],
                actor=request.user,
                notes=form.cleaned_data["notes"],
                items=[{
                    "product": form.cleaned_data["product"],
                    "quantity": form.cleaned_data["quantity"],
                }],
            )
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, _("Transfer created."))
            return redirect("inventory_transfer_detail", transfer_id=transfer.pk)
    return render(
        request,
        "inventory/transfer_create.html",
        {"form": form},
    )


@inventory_module_required
@require_authority("inventory.view")
def inventory_transfer_detail(request, transfer_id):
    branch = get_active_branch()
    try:
        transfer = (
            InventoryTransfer.objects
            .select_related(
                "source_branch",
                "destination_branch",
                "created_by",
                "dispatched_by",
                "received_by",
                "cancelled_by",
            )
            .prefetch_related("items__product", "audit_events__actor")
            .get(
                pk=transfer_id,
            )
        )
    except InventoryTransfer.DoesNotExist:
        return redirect("inventory_transfer_list")
    if branch is None or branch not in (
        transfer.source_branch,
        transfer.destination_branch,
    ):
        return redirect("inventory_transfer_list")

    if request.method == "POST":
        action = request.POST.get("action")
        line_ids = request.POST.getlist("line_id")
        if action == "dispatch" and branch.pk == transfer.source_branch_id:
            if not has_authority(request.user, "inventory.dispatch_transfers"):
                raise PermissionDenied
            try:
                for line_id in line_ids:
                    InventoryTransferService.dispatch(
                        line_id=int(line_id),
                        actor=request.user,
                    )
            except (ValidationError, ValueError) as error:
                messages.error(request, str(error))
            else:
                messages.success(request, _("Transfer dispatched."))
                return redirect("inventory_transfer_detail", transfer_id=transfer.pk)
        elif action == "receive" and branch.pk == transfer.destination_branch_id:
            if not has_authority(request.user, "inventory.receive_transfers"):
                raise PermissionDenied
            try:
                for line_id in line_ids:
                    InventoryTransferService.receive(
                        line_id=int(line_id),
                        destination_branch=branch,
                        actor=request.user,
                    )
            except (ValidationError, ValueError) as error:
                messages.error(request, str(error))
            else:
                messages.success(request, _("Transfer received."))
                return redirect("inventory_transfer_detail", transfer_id=transfer.pk)
        elif action == "cancel":
            try:
                for line_id in line_ids:
                    InventoryTransferService.cancel(
                        line_id=int(line_id),
                        actor=request.user,
                        reason=request.POST.get("reason", ""),
                    )
            except (ValidationError, ValueError) as error:
                messages.error(request, str(error))

    return render(
        request,
        "inventory/transfer_detail.html",
        {
            "transfer": transfer,
            "branch": branch,
            "can_dispatch": has_authority(
                request.user,
                "inventory.dispatch_transfers",
            ),
            "can_receive": has_authority(
                request.user,
                "inventory.receive_transfers",
            ),
        },
    )


@inventory_module_required
@require_authority("inventory.view")
def stocktake_list(request):
    branch = get_active_branch()
    if branch is None:
        return redirect("inventory")
    sessions = StocktakeSession.objects.filter(branch=branch).prefetch_related(
        "items__product",
        "approved_by",
        "created_by",
    ).order_by("-created_at", "-pk")
    return render(
        request,
        "inventory/stocktake_list.html",
        {
            "sessions": sessions,
            "can_count": has_authority(
                request.user,
                "inventory.count_stocktakes",
            ),
        },
    )


@inventory_module_required
@require_authority("inventory.count_stocktakes")
def stocktake_create(request):
    branch = get_active_branch()
    if branch is None:
        messages.error(request, _("Select an active branch."))
        return redirect("stocktake_list")
    form = StocktakeCreateForm(
        request.POST if request.method == "POST" else None,
    )
    if request.method == "POST" and form.is_valid():
        try:
            session = StocktakeService.create(
                branch=branch,
                created_by=request.user,
                notes=form.cleaned_data["notes"],
            )
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, _("Stocktake session created."))
            return redirect("stocktake_count", session_id=session.pk)
    return render(
        request,
        "inventory/stocktake_create.html",
        {"form": form},
    )


@inventory_module_required
@require_authority("inventory.count_stocktakes")
def stocktake_count(request, session_id):
    branch = get_active_branch()
    try:
        session = StocktakeSession.objects.select_related("branch").get(
            pk=session_id,
            branch=branch,
        )
    except StocktakeSession.DoesNotExist:
        return redirect("stocktake_list")
    if session.status not in (
        StocktakeSession.Status.OPEN,
        StocktakeSession.Status.COUNTED,
    ):
        return redirect("stocktake_detail", session_id=session.pk)

    items = list(session.items.select_related("product").order_by("product__name"))
    if request.method == "POST":
        for item in items:
            raw_value = request.POST.get(f"counted_{item.pk}", "").strip()
            if raw_value == "":
                counted_quantity = None
            else:
                try:
                    counted_quantity = Decimal(raw_value)
                except Exception:
                    messages.error(request, _("Enter a valid counted quantity."))
                    break
            try:
                StocktakeService.count_item(
                    session_id=session.pk,
                    product_id=item.product_id,
                    counted_quantity=counted_quantity,
                )
            except ValidationError as error:
                messages.error(request, str(error))
                break
        else:
            messages.success(request, _("Count saved. No stock movements were posted."))
            return redirect("stocktake_detail", session_id=session.pk)

    return render(
        request,
        "inventory/stocktake_count.html",
        {"session": session, "items": items},
    )


@inventory_module_required
@require_authority("inventory.view")
def stocktake_detail(request, session_id):
    branch = get_active_branch()
    try:
        session = StocktakeSession.objects.select_related(
            "branch",
            "created_by",
            "approved_by",
            "closed_by",
        ).prefetch_related("items__product", "items__movement").get(
            pk=session_id,
            branch=branch,
        )
    except StocktakeSession.DoesNotExist:
        return redirect("stocktake_list")
    approval_form = StocktakeApprovalForm()
    if (
        request.method == "POST"
        and request.POST.get("action") == "close"
        and session.status in (
            StocktakeSession.Status.OPEN,
            StocktakeSession.Status.COUNTED,
        )
        and has_authority(request.user, "inventory.count_stocktakes")
    ):
        try:
            session = StocktakeService.close(
                session_id=session.pk,
                closed_by=request.user,
                reason=request.POST.get("notes", ""),
            )
        except ValidationError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, _("Stocktake closed."))
            return redirect("stocktake_detail", session_id=session.pk)
    if (
        request.method == "POST"
        and session.status == StocktakeSession.Status.COUNTED
        and has_authority(request.user, "inventory.approve_stocktake")
    ):
        approval_form = StocktakeApprovalForm(request.POST)
        if approval_form.is_valid():
            try:
                session = StocktakeService.approve(
                    session_id=session.pk,
                    approver=request.user,
                    reason=approval_form.cleaned_data["reason"],
                )
            except (ValidationError, PermissionDenied) as error:
                approval_form.add_error(None, str(error))
            else:
                messages.success(request, _("Stocktake approved and posted."))
                return redirect("stocktake_detail", session_id=session.pk)
    return render(
        request,
        "inventory/stocktake_detail.html",
        {
            "session": session,
            "approval_form": approval_form,
            "can_count": has_authority(
                request.user,
                "inventory.count_stocktakes",
            ),
            "can_approve": (
                session.status == StocktakeSession.Status.COUNTED
                and has_authority(request.user, "inventory.approve_stocktake")
            ),
        },
    )


@inventory_module_required
@require_authority("inventory.view")
def inventory_reorder(request):
    category_filters = category_filter_state(request)
    matching_products = filter_products_by_category(
        Product.objects.filter(
            is_active=True,
            is_stock_item=True,
            restaurant_menu_item__isnull=True,
        ).select_related("category", "category__major_category"),
        category_filters,
    )
    products_with_balance = [
        (product, product.stock_balance)
        for product in matching_products
    ]
    products = sorted(
        (
            (product, balance)
            for product, balance in products_with_balance
            if balance <= product.minimum_stock
        ),
        key=lambda item: (
            item[1] >= 0,
            item[1],
            item[0].name,
            item[0].pk,
        ),
    )

    return render(
        request,
        "inventory/reorder.html",
        {
            "products": products,
            "category_filters": category_filters,
        }
    )


@inventory_module_required
@require_authority("inventory.spot_check")
def inventory_spot_check(request):
    # Legacy direct-posting spot check is replaced by the stocktake session flow.
    return redirect("stocktake_list")

    branch = get_active_branch()
    category_filters = category_filter_state(request)
    products = list(
        filter_products_by_category(
            Product.objects.filter(is_active=True).select_related(
                "category",
                "category__major_category",
            ).filter(
                is_stock_item=True,
                restaurant_menu_item__isnull=True,
            ),
            category_filters,
        ).order_by("name", "pk")
    )
    form = InventorySpotCheckForm(
        request.POST if request.method == "POST" else None,
        products=products,
    )

    if request.method == "POST" and form.is_valid():
        counted_products = [
            product
            for product in products
            if form.cleaned_data[f"actual_{product.pk}"] is not None
        ]

        if counted_products:
            with transaction.atomic():
                locked_products = {
                    product.pk: product
                    for product in Product.objects.select_for_update()
                    .filter(pk__in=sorted(
                        product.pk for product in counted_products
                    ))
                    .order_by("pk")
                }
                movements_by_product = {
                    row["product_id"]: row
                    for row in InventoryMovement._base_manager
                    .filter(branch_id=branch.pk)
                    .filter(product_id__in=locked_products)
                    .values("product_id")
                    .annotate(qty_in=Sum("qty_in"), qty_out=Sum("qty_out"))
                }
                reference_no = (
                    f"STK-{timezone.now():%Y%m%d-%H%M%S}"
                )
                adjustments = []

                for product in counted_products:
                    locked_product = locked_products[product.pk]
                    totals = movements_by_product.get(product.pk, {})
                    current_balance = (
                        totals.get("qty_in") or Decimal("0")
                    ) - (
                        totals.get("qty_out") or Decimal("0")
                    )
                    actual_balance = form.cleaned_data[
                        f"actual_{product.pk}"
                    ]
                    difference = actual_balance - current_balance

                    if difference == 0:
                        continue
                    valuation = (
                        InventoryValuation._base_manager.select_for_update()
                        .filter(
                            branch_id=branch.pk,
                            product_id=locked_product.pk,
                        )
                        .first()
                    )
                    if valuation is None:
                        form.add_error(
                            f"actual_{product.pk}",
                            _(
                                "A documented opening balance with cost is required "
                                "before adjusting this product."
                            ),
                        )
                        continue
                    adjustments.append(
                        (
                            locked_product,
                            current_balance,
                            actual_balance,
                            difference,
                        )
                    )

                if not form.errors:
                    for (
                        locked_product,
                        current_balance,
                        actual_balance,
                        difference,
                    ) in adjustments:
                        if difference == 0:
                            continue
                        movement_details = {
                            "product": locked_product,
                            "branch": branch,
                            "movement_type": "ADJUSTMENT",
                            "reference_no": reference_no,
                            "notes": (
                                f"Physical inventory adjustment: balance before "
                                f"count {current_balance}, counted quantity "
                                f"{actual_balance}, difference {difference}"
                            ),
                            "created_by": request.user,
                        }
                        if difference > 0:
                            InventoryService.add_stock(
                                qty=difference,
                                **movement_details,
                            )
                        else:
                            InventoryService.remove_stock(
                                qty=-difference,
                                **movement_details,
                            )

            if form.errors:
                current_balances = {
                    product_id: (
                        row.get("qty_in") or Decimal("0")
                    ) - (
                        row.get("qty_out") or Decimal("0")
                    )
                    for product_id, row in movements_by_product.items()
                }
                return render(
                    request,
                    "inventory/spot_check.html",
                    {
                        "form": form,
                        "rows": [
                            {
                                "product": product,
                                "system_balance": current_balances.get(
                                    product.pk,
                                    Decimal("0"),
                                ),
                                "actual_field": form[f"actual_{product.pk}"],
                            }
                            for product in products
                        ],
                        "category_filters": category_filters,
                    },
                )
            messages.success(
                request,
                f"Inventory count saved for {len(counted_products)} items.",
            )
        else:
            messages.info(request, "Enter an actual quantity for at least one item.")

        return redirect("inventory_spot_check")

    balances = {
        row["product_id"]: (
            row["qty_in"] or Decimal("0")
        ) - (
            row["qty_out"] or Decimal("0")
        )
        for row in InventoryMovement._base_manager
        .filter(branch_id=branch.pk)
        .values("product_id")
        .annotate(qty_in=Sum("qty_in"), qty_out=Sum("qty_out"))
    }
    rows = [
        {
            "product": product,
            "system_balance": balances.get(product.pk, Decimal("0")),
            "actual_field": form[f"actual_{product.pk}"],
        }
        for product in products
    ]

    return render(
        request,
        "inventory/spot_check.html",
        {
            "form": form,
            "rows": rows,
            "category_filters": category_filters,
        },
    )


@inventory_module_required
@require_authority("reports.view_cost_adjustments")
@require_authority("inventory.view_costs")
def cost_adjustment_history(request):
    date_from_value = request.GET.get("date_from", "")
    date_to_value = request.GET.get("date_to", "")
    search = request.GET.get("q", "").strip()
    date_from = parse_date(date_from_value) if date_from_value else None
    date_to = parse_date(date_to_value) if date_to_value else None
    errors = []

    if date_from_value and date_from is None:
        errors.append("The start date is invalid.")
    if date_to_value and date_to is None:
        errors.append("The end date is invalid.")
    if date_from and date_to and date_from > date_to:
        errors.append("The start date must not be after the end date.")

    movements = (
        InventoryMovement.objects
        .filter(movement_type="ADJUSTMENT")
        .select_related("product")
    )
    if date_from:
        movements = movements.filter(movement_date__date__gte=date_from)
    if date_to:
        movements = movements.filter(movement_date__date__lte=date_to)
    if search:
        movements = movements.filter(
            Q(product__name__icontains=search)
            | Q(product__product_code__icontains=search)
            | Q(product__barcode__icontains=search)
            | Q(reference_no__icontains=search)
        )
    movements = movements.order_by("-movement_date", "-pk")

    rows = []
    increased_quantity = Decimal("0")
    decreased_quantity = Decimal("0")
    increased_value = Decimal("0")
    decreased_value = Decimal("0")
    for movement in movements:
        difference = movement.qty_in - movement.qty_out
        before_balance = movement.balance_after - difference
        value_impact = (
            difference * movement.unit_cost
            if movement.unit_cost is not None
            else None
        )
        increased_quantity += max(difference, Decimal("0"))
        decreased_quantity += max(-difference, Decimal("0"))
        if value_impact is not None:
            increased_value += max(value_impact, Decimal("0"))
            decreased_value += max(-value_impact, Decimal("0"))
        rows.append({
            "movement": movement,
            "difference": difference,
            "before_balance": before_balance,
            "value_impact": value_impact,
        })

    summary = {
        "increased_quantity": increased_quantity,
        "decreased_quantity": decreased_quantity,
        "net_quantity": increased_quantity - decreased_quantity,
        "increased_value": increased_value,
        "decreased_value": decreased_value,
        "net_value": increased_value - decreased_value,
    }
    filters = {
        "date_from": date_from_value,
        "date_to": date_to_value,
        "q": search,
        "branch": (
            str(request.branch.pk)
            if getattr(request, "branch", None)
            else ""
        ),
    }
    if date_from and date_to:
        movement_date_range = (
            f"{date_from.strftime('%d %b %Y')} - "
            f"{date_to.strftime('%d %b %Y')} (movement dates)"
        )
    elif date_from:
        movement_date_range = (
            f"From {date_from.strftime('%d %b %Y')} (movement dates)"
        )
    elif date_to:
        movement_date_range = (
            f"Through {date_to.strftime('%d %b %Y')} (movement dates)"
        )
    else:
        movement_date_range = "All movement dates"
    context = {
        "rows": rows,
        "errors": errors,
        "filters": filters,
        "branches": (
            [request.branch]
            if getattr(request, "branch", None)
            else []
        ),
        "active_filter_chips": (
            [{"label": "Item or reference", "value": search}]
            if search
            else []
        ),
        "report_date_range_label": "Movement date range",
        "report_date_range": movement_date_range,
        "report_detail_title": "Adjustment Entries",
        "summary": summary,
        "summary_cards": [
            {
                "label": "Quantity Added",
                "value": summary["increased_quantity"],
                "note": "Recorded adjustment quantity",
                "format": "quantity",
            },
            {
                "label": "Quantity Reduced",
                "value": summary["decreased_quantity"],
                "note": "Recorded adjustment quantity",
                "format": "quantity",
            },
            {
                "label": "Net Quantity Change",
                "value": summary["net_quantity"],
                "note": "Added less reduced quantity",
                "format": "quantity",
            },
            {
                "label": "Net Cost Impact",
                "value": summary["net_value"],
                "note": "Recorded unit costs only",
                "format": "money",
            },
        ],
    }
    columns = (
        ("Date & Time", "movement_date"),
        ("Reference", "reference"),
        ("Item", "item"),
        ("Item Code", "item_code"),
        ("Direction", "direction"),
        ("Quantity Change", "quantity"),
        ("Before", "before_balance"),
        ("After", "after_balance"),
        ("Unit Cost", "unit_cost"),
        ("Cost Impact", "cost_impact"),
        ("Notes", "notes"),
    )
    export_rows = [
        (
            row["movement"].movement_date,
            row["movement"].reference_no or "—",
            row["movement"].product.name,
            row["movement"].product.product_code,
            "Increase" if row["difference"] > 0 else "Decrease",
            row["difference"],
            row["before_balance"],
            row["movement"].balance_after,
            (
                row["movement"].unit_cost
                if row["movement"].unit_cost is not None
                else "Not recorded"
            ),
            row["value_impact"] if row["value_impact"] is not None else "—",
            row["movement"].notes or "—",
        )
        for row in rows
    ]
    return report_response(
        request,
        "inventory/cost_adjustment_history.html",
        context,
        title="Cost Adjustment History",
        columns=columns,
        rows=export_rows,
        filename="cost-adjustment-history",
    )