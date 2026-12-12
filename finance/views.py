from functools import wraps
from decimal import Decimal, ROUND_HALF_UP
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Prefetch, Q, Sum
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.formats import date_format
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.translation import gettext
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from core.models import SystemSetting
from finance.services import (
    TillOperationError,
    current_business_date,
    record_till_cash_operation,
)
from products.category_filters import (
    category_filter_state,
    filter_products_by_category,
    product_matches_category,
)
from accounts.permissions import (
    has_authority,
    require_any_authority,
    require_authority,
)
from .forms import (
    CashBoxForm,
    EndOfDayCloseForm,
    TillAmountForm,
    TillCloseForm,
    TillOperationForm,
    TillTransferForm,
)
from purchases.models import PurchaseInvoice
from inventory.models import InventoryMovement
from inventory.features import inventory_module_required
from products.models import Product
from reports.services import (
    ReportingService,
    filter_business_dates,
    filter_report_dates,
    resolve_report_period,
)
from reports.access import report_scope
from reports.exports import report_response
from reports.filters import (
    REPORT_PRESETS,
    build_report_filter_context,
    validate_report_filter_values,
)
from sales.models import (
    SalesInvoice,
    SalesReturnItem,
    SalesVoidItem,
)
from accounts.permissions import require_authority
from accounts.permissions import require_all_authorities

from .models import (
    CashBox,
    CashMovement,
    TillOperation,
    TillSession,
    EndOfDay,
    OpenOfDay,
)
from .services import (
    EndOfDayError,
    EndOfDayService,
    build_end_of_day_report_data,
    business_day_is_closed,
    business_day_is_open,
    close_till_session,
    open_till,
    pending_invoices_for_business_day,
    current_business_day,
    next_business_date,
    transfer_restaurant_order,
    till_report_data,
    till_session_totals,
)
from .backups import create_end_of_day_backup
from tenancy.context import active_branch_identity
from tenancy.models import Branch


def _money(value):
    return Decimal(value).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )


def audit_permission_failure(action):
    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            try:
                return view(request, *args, **kwargs)
            except PermissionDenied:
                from restaurant.services import RestaurantAuditService

                user = request.user
                RestaurantAuditService.record(
                    action="permission_denied",
                    entity_type="finance_operation",
                    branch=getattr(request, "branch", None),
                    actor=user if user.is_authenticated else None,
                    ip_address=request.META.get("REMOTE_ADDR"),
                    details={
                        "attempted_action": action,
                        "path": request.path,
                    },
                )
                raise

        return wrapped

    return decorator


def _report_date_filters(request):
    branch = getattr(request, "branch", None)
    business_date = (
        current_business_date(branch)
        if branch is not None
        else timezone.localdate()
    )
    resolved = resolve_report_period(request.GET, business_date=business_date)
    resolved["period_choices"] = REPORT_PRESETS
    return validate_report_filter_values(resolved, request.GET)


def _filter_date_range(queryset, field, date_filters):
    return filter_report_dates(queryset, field, date_filters)


@require_authority("manage.manage_till")
def finance_dashboard(request):

    cashboxes = CashBox.objects.all()

    movements = (
        CashMovement.objects
        .all()
        .order_by("-id")[:20]
    )

    posted_sales = (
        SalesInvoice.objects.filter(
            is_posted=True
        )
    )

    posted_purchases = (
        PurchaseInvoice.objects.filter(
            is_posted=True
        )
    )

    sales_total = sum(
        posted_sales.values_list(
            "net_total",
            flat=True
        ),
        Decimal("0")
    )

    purchases_total = sum(
        posted_purchases.values_list(
            "invoice_total",
            flat=True
        ),
        Decimal("0")
    )

    net_profit = (
        sales_total -
        purchases_total
    )

    context = {
        "cashboxes": cashboxes,
        "movements": movements,
        "sales_total": sales_total,
        "purchases_total": purchases_total,
        "net_profit": net_profit,
        "posted_sales_count": posted_sales.count(),
        "posted_purchases_count": posted_purchases.count(),
    }

    return render(
        request,
        "finance/dashboard.html",
        context
    )


@require_authority("manage.manage_till")
def cashbox_management(request):
    if request.branch is None:
        raise PermissionDenied

    if request.method == "GET":
        return redirect(f"{reverse('settings')}#cashbox-setup")

    form = CashBoxForm()
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create":
            form = CashBoxForm(request.POST)
            form.instance.branch = request.branch
            if form.is_valid():
                try:
                    with transaction.atomic():
                        form.save()
                except IntegrityError:
                    form.add_error(
                        "name",
                        "A cash box with this name already exists in this branch.",
                    )
                else:
                    messages.success(request, "Cash box created.")
                    return redirect(f"{reverse('settings')}#cashbox-setup")
        elif action == "toggle":
            cashbox_id = request.POST.get("cashbox_id", "")
            if not cashbox_id.isdecimal():
                return HttpResponseBadRequest("Invalid cash box.")
            with transaction.atomic():
                cashbox = get_object_or_404(
                    CashBox.objects.select_for_update(),
                    pk=cashbox_id,
                )
                if (
                    cashbox.is_active
                    and TillSession.objects.filter(
                        cashbox=cashbox,
                        status="OPEN",
                    ).exists()
                ):
                    messages.error(
                        request,
                        "Close the open till before deactivating this cash box.",
                    )
                else:
                    cashbox.is_active = not cashbox.is_active
                    cashbox.save(update_fields=("is_active",))
                    messages.success(
                        request,
                        "Cash box status updated.",
                    )
            return redirect(f"{reverse('settings')}#cashbox-setup")
        else:
            return HttpResponseBadRequest("Invalid cash box action.")

    return HttpResponseBadRequest("Invalid cash box request.")


def _till_expected_amount(session):
    totals = till_session_totals(session)
    totals["manual_drawer_opens"] = session.operations.filter(
        operation_type="DRAWER_OPEN",
    ).count()
    return totals


def _report_print_entity_types(report_type):
    if report_type == "till_closing_report":
        return (
            "till_closing_report",
            "till_receipt",
            "till_full_report",
        )
    return (report_type,)


def _record_report_print(
    request,
    *,
    report_type,
    entity_id,
    print_details=None,
):
    from restaurant.models import AuditLog
    from restaurant.services import RestaurantAuditService

    previous_print = AuditLog.objects.filter(
        branch=request.branch,
        entity_type__in=_report_print_entity_types(report_type),
        entity_id=entity_id,
        action__in=("REPORT_PRINTED", "REPORT_REPRINTED"),
    ).exists()
    RestaurantAuditService.record(
        action="report_reprinted" if previous_print else "report_printed",
        entity_type=report_type,
        entity_id=entity_id,
        branch=request.branch,
        actor=request.user,
        details={"print_method": "browser", **(print_details or {})},
    )
    return previous_print


def _has_report_print(request, *, report_type, entity_id):
    from restaurant.models import AuditLog

    return AuditLog.objects.filter(
        branch=request.branch,
        entity_type__in=_report_print_entity_types(report_type),
        entity_id=entity_id,
        action__in=("REPORT_PRINTED", "REPORT_REPRINTED"),
    ).exists()


def _first_report_print(request, *, report_type, entity_id):
    from restaurant.models import AuditLog

    return AuditLog.objects.filter(
        branch=request.branch,
        entity_type__in=_report_print_entity_types(report_type),
        entity_id=entity_id,
        action="REPORT_PRINTED",
    ).select_related(
        "actor",
    ).order_by(
        "created_at",
        "pk",
    ).first()


def _report_print_context(request):
    setting = SystemSetting.objects.first()
    return {
        "report_company_name": (
            setting.company_name if setting else request.branch.name
        ),
        "report_currency": setting.currency if setting else "EGP",
        "printed_by": request.user.get_username(),
        "printed_at": timezone.localtime(timezone.now()),
    }


def _till_closing_report_response(request, session):
    is_owner = session.opened_by_id == request.user.pk
    can_view_till_variance = has_authority(
        request.user,
        "pos.view_till_variance",
    )
    if not is_owner and not can_view_till_variance:
        raise PermissionDenied

    can_print = is_owner or has_authority(
        request.user,
        "pos.print_till_report",
    )
    layout = request.GET.get("layout")
    if layout not in {"80mm", "a4"}:
        layout = request.GET.get("paper", "80mm")
    if layout not in {"80mm", "a4"}:
        layout = "80mm"
    auto_print = request.GET.get("print") == "1"
    is_reprint = False
    reprint_footer = ""
    if auto_print:
        if not can_print:
            raise PermissionDenied
        if session.closing_report is not None:
            is_reprint = _record_report_print(
                request,
                report_type="till_closing_report",
                entity_id=session.pk,
                print_details={"layout": layout},
            )
            if is_reprint:
                reprint_time = timezone.localtime(
                    timezone.now(),
                ).strftime("%d %b %Y %H:%M")
                reprint_footer = (
                    f"REPRINT {reprint_time} by {request.user.get_username()}"
                )
    first_print = (
        _first_report_print(
            request,
            report_type="till_closing_report",
            entity_id=session.pk,
        )
        if session.closing_report is not None
        else None
    )
    printed_at = (
        timezone.localtime(first_print.created_at).strftime("%d %b %Y %H:%M")
        if first_print
        else ""
    )
    printed_by = (
        first_print.actor.get_username()
        if first_print and first_print.actor
        else ""
    )

    return render(
        request,
        (
            (
                "finance/till_closing_report_80mm.html"
                if layout == "80mm"
                else "finance/till_closing_report_a4.html"
            )
            if auto_print
            else "finance/till_closing_report_screen.html"
        ),
        {
            "session": session,
            "report": session.closing_report,
            "can_view_till_variance": can_view_till_variance,
            "can_print": can_print,
            "auto_print": auto_print and session.closing_report is not None,
            "is_reprint": is_reprint,
            "reprint_footer": reprint_footer,
            "printed_at": printed_at,
            "printed_by": printed_by,
            "layout": layout,
        },
    )


@audit_permission_failure("till_management")
@require_any_authority(
    "manage.manage_till",
    "pos.access",
    "pos.open_till",
)
def till_management(request):
    can_manage_till = has_authority(request.user, "manage.manage_till")
    can_open_till = has_authority(request.user, "pos.open_till")
    can_close_till = has_authority(request.user, "pos.close_till")
    can_view_till_variance = has_authority(
        request.user,
        "pos.view_till_variance",
    )
    active_till = (
        TillSession.objects
        .filter(
            branch=request.branch,
            opened_by=request.user,
            status="OPEN",
        )
        .select_related("cashbox")
        .first()
    )
    active_day = current_business_day(request.branch.code)
    open_form = TillAmountForm()
    operation_form = TillOperationForm()
    close_form = TillCloseForm()
    from restaurant.models import RestaurantOrder

    blocking_orders = []
    transfer_target_tills = TillSession.objects.filter(
        branch=request.branch,
        status="OPEN",
    )
    if active_till is not None:
        transfer_target_tills = transfer_target_tills.exclude(
            pk=active_till.pk,
        )
    transfer_target_tills = transfer_target_tills.select_related(
        "opened_by",
    ).order_by("opened_by__username", "pk")

    if request.method == "POST":
        action = request.POST.get("action")
        if action in {"operation", "drawer_open"} and not can_manage_till:
            raise PermissionDenied
        if action == "open" and not can_open_till:
            raise PermissionDenied
        if action == "close" and not can_close_till:
            raise PermissionDenied
        if action == "transfer" and not has_authority(
            request.user,
            "pos.transfer_orders",
        ):
            raise PermissionDenied
        if action == "open":
            open_form = TillAmountForm(request.POST)
            if open_form.is_valid():
                try:
                    active_till = open_till(
                        branch=request.branch,
                        cashier=request.user,
                        opening_amount=open_form.cleaned_data["opening_amount"],
                    )
                except EndOfDayError as error:
                    messages.error(request, str(error))
                else:
                    messages.success(request, "Till opened successfully.")
                    return redirect("till_management")

        elif active_till is None:
            messages.error(request, "There is no open till.")
        elif action == "transfer":
            transfer_form = TillTransferForm(
                request.POST,
                target_tills=transfer_target_tills,
            )
            if transfer_form.is_valid():
                try:
                    transfer_restaurant_order(
                        order_id=transfer_form.cleaned_data["order_id"],
                        target_till_id=transfer_form.cleaned_data[
                            "target_till"
                        ].pk,
                        actor=request.user,
                    )
                except EndOfDayError as error:
                    messages.error(request, str(error))
                else:
                    messages.success(request, "The order was transferred.")
                    return redirect("till_management")
        elif action == "operation":
            operation_form = TillOperationForm(request.POST)
            if operation_form.is_valid():
                try:
                    operation = record_till_cash_operation(
                        till_session_id=active_till.pk,
                        actor=request.user,
                        operation_type=operation_form.cleaned_data[
                            "operation_type"
                        ],
                        amount=operation_form.cleaned_data["amount"],
                        notes=operation_form.cleaned_data["notes"],
                        ip_address=request.META.get("REMOTE_ADDR"),
                    )
                except TillOperationError as error:
                    if error.page_level:
                        messages.error(request, str(error))
                    else:
                        operation_form.add_error("amount", str(error))
                else:
                    messages.success(request, "Till operation recorded.")
                    return redirect(
                        f"{reverse('till_operation_slip', args=(operation.pk,))}?print=1"
                    )

        elif action == "close":
            close_form = TillCloseForm(request.POST)
            if close_form.is_valid():
                try:
                    active_till = close_till_session(
                        till_session_id=active_till.pk,
                        cashier=request.user,
                        closing_amount=close_form.cleaned_data[
                            "closing_amount"
                        ],
                    )
                except EndOfDayError as error:
                    messages.error(request, str(error))
                    blocking_orders = error.pending_orders
                else:
                    messages.success(request, "Till closed successfully.")
                    return redirect(
                        f"{reverse('till_receipt', args=(active_till.pk,))}?print=1"
                    )

        elif action == "drawer_open":
            try:
                with transaction.atomic():
                    locked_till = TillSession.objects.select_for_update().get(
                        pk=active_till.pk,
                        status="OPEN",
                    )
                    TillOperation.objects.create(
                        till_session=locked_till,
                        operation_type="DRAWER_OPEN",
                        created_by=request.user,
                        notes=request.POST.get("notes", "").strip(),
                    )
            except TillSession.DoesNotExist:
                messages.error(request, "The till is already closed.")
                return redirect("till_management")
            messages.success(request, "Cash drawer opened.")
            return redirect("till_management")

    if active_till and not blocking_orders:
        blocking_orders = list(
            RestaurantOrder.objects.filter(
                till_session=active_till,
                financial_status=RestaurantOrder.FinancialStatus.OPEN,
                sales_invoice__isnull=True,
            ).exclude(
                status__in=(
                    RestaurantOrder.Status.CANCELLED,
                    RestaurantOrder.Status.VOIDED,
                ),
            ).order_by("created_at", "pk")
        )
    transfer_forms = [
        {
            "order": order,
            "form": TillTransferForm(
                initial={"order_id": order.pk},
                target_tills=transfer_target_tills,
            ),
        }
        for order in blocking_orders
    ]
    totals = (
        _till_expected_amount(active_till)
        if active_till and can_view_till_variance
        else None
    )
    active_till_report = (
        till_report_data(active_till)
        if active_till
        else None
    )
    return render(
        request,
        "finance/till_management.html",
        {
            "active_till": active_till,
            "totals": totals,
            "transaction_timestamps": (
                {
                    "first": active_till_report["first_transaction_at"],
                    "last": active_till_report["last_transaction_at"],
                }
                if active_till_report
                else None
            ),
            "open_form": open_form,
            "operation_form": operation_form,
            "close_form": close_form,
            "can_manage_till": can_manage_till,
            "can_open_till": can_open_till,
            "can_close_till": can_close_till,
            "can_view_till_variance": can_view_till_variance,
            "stale_open_day": (
                active_day is not None
                and active_day.business_date < timezone.localdate()
            ),
            "business_day_open": business_day_is_open(),
            "blocking_orders": blocking_orders,
            "transfer_forms": transfer_forms,
            "transfer_target_tills": transfer_target_tills,
            "manual_drawer_opens": (
                active_till.operations.filter(
                    operation_type="DRAWER_OPEN",
                ).count()
                if active_till
                else 0
            ),
            "can_transfer_orders": has_authority(
                request.user,
                "pos.transfer_orders",
            ),
        },
    )


@audit_permission_failure("till_receipt")
@require_any_authority(
    "manage.manage_till",
    "pos.access",
    "pos.print_till_report",
)
def till_receipt(request, session_id):
    session = get_object_or_404(
        TillSession.objects.select_related(
            "branch",
            "opened_by",
        ),
        pk=session_id,
        branch=request.branch,
        status="CLOSED",
    )
    return _till_closing_report_response(request, session)


@login_required
def till_operation_slip(request, operation_id):
    operation = get_object_or_404(
        TillOperation.objects.select_related(
            "branch",
            "till_session",
            "till_session__opened_by",
            "created_by",
        ),
        pk=operation_id,
        branch=request.branch,
    )
    if (
        operation.created_by_id != request.user.pk
        and not has_authority(request.user, "manage.manage_till")
        and not has_authority(request.user, "reports.view_tills")
    ):
        raise PermissionDenied

    return render(
        request,
        "finance/till_operation_slip.html",
        {
            "operation": operation,
            "session": operation.till_session,
            "printed_by": request.user.get_username(),
            "printed_at": timezone.localtime(timezone.now()),
            "auto_print": request.GET.get("print") == "1",
        },
    )


@audit_permission_failure("till_full_report")
@require_any_authority(
    "manage.manage_till",
    "reports.view_tills",
    "pos.end_of_day",
    "pos.access",
    "pos.print_till_report",
)
def till_full_report(request, session_id):
    session = get_object_or_404(
        TillSession.objects.select_related(
            "branch",
            "opened_by",
        ),
        pk=session_id,
        branch=request.branch,
        status="CLOSED",
    )
    return _till_closing_report_response(request, session)


@require_all_authorities("pos.access", "pos.end_of_day")
def end_of_day(request):
    branch_reference = request.branch.code
    active_day = current_business_day(branch_reference)
    if active_day is None:
        business_date = timezone.localdate()
    else:
        business_date = active_day.business_date
    closed_record = EndOfDay.objects.filter(
        branch=request.branch,
        business_date=business_date,
    ).first()
    if closed_record:
        return redirect("end_of_day_report", end_of_day_id=closed_record.pk)
    if active_day is None:
        messages.error(request, "Open the business day before closing it.")
        return redirect("restaurant:pos")

    sessions = list(
        TillSession.objects
        .select_related("opened_by", "cashbox")
        .filter(
            business_date=business_date,
            branch_reference=branch_reference,
            status="OPEN",
        )
        .order_by("opened_at", "pk")
    )
    pending_invoices = list(
        pending_invoices_for_business_day(business_date, branch_reference)
    )
    from restaurant.models import RestaurantOrder

    pending_orders = list(
        RestaurantOrder.objects.filter(
            branch=request.branch,
            financial_status=RestaurantOrder.FinancialStatus.OPEN,
            sales_invoice__isnull=True,
        ).filter(
            Q(till_session__business_date=business_date)
            | Q(till_session__isnull=True, created_at__date=business_date)
        ).exclude(
            status__in=(
                RestaurantOrder.Status.CANCELLED,
                RestaurantOrder.Status.VOIDED,
            ),
        ).order_by("created_at", "pk")
    )
    has_till_activity = TillSession.objects.filter(
        branch=request.branch,
        business_date=business_date,
    ).exists()
    form = EndOfDayCloseForm(
        request.POST or None,
        sessions=sessions,
        has_till_activity=has_till_activity,
    )
    error = ""

    if request.method == "POST" and form.is_valid():
        try:
            record = EndOfDayService.close_day(
                closed_by=request.user,
                business_date=business_date,
                zero_till_manager_override=(
                    form.cleaned_data["zero_till_manager_override"]
                ),
                zero_till_override_reason=(
                    form.cleaned_data["zero_till_override_reason"]
                ),
            )
        except EndOfDayError as exception:
            error = str(exception)
            if exception.pending_invoices:
                pending_invoices = exception.pending_invoices
            if exception.pending_orders:
                pending_orders = exception.pending_orders
            if exception.open_tills:
                sessions = exception.open_tills
        else:
            report_url = reverse("end_of_day_report", args=(record.pk,))
            if has_authority(request.user, "pos.print_till_report"):
                report_url = f"{report_url}?print=1"
            return redirect(report_url)

    return render(
        request,
        "finance/end_of_day.html",
        {
            "form": form,
            "sessions": sessions,
            "has_till_activity": has_till_activity,
            "pending_invoices": pending_invoices,
            "pending_orders": pending_orders,
            "business_date": business_date,
            "stale_open_day": (
                active_day is not None
                and active_day.business_date < timezone.localdate()
            ),
            "branch_name": request.branch.name,
            "closed_today": False,
            "error": error,
        },
    )


@require_all_authorities("pos.access", "pos.open_day")
def open_of_day(request):
    business_date = timezone.localdate()
    branch = request.branch
    branch_reference = branch.code
    existing = OpenOfDay.objects.filter(
        branch=branch,
        status="OPEN",
    ).first()
    if existing:
        messages.info(request, "The business day is already open.")
        return redirect("restaurant:pos")

    if request.method == "POST":
        try:
            with transaction.atomic():
                Branch.objects.select_for_update().get(pk=branch.pk)
                ready_day = OpenOfDay.objects.select_for_update().filter(
                    branch=branch,
                    status="READY",
                ).first()
                if ready_day:
                    ready_day.status = "OPEN"
                    ready_day.business_date = next_business_date(branch)
                    ready_day.branch_name = branch.name
                    ready_day.branch_reference = branch_reference
                    ready_day.opened_by = request.user
                    ready_day.opened_at = timezone.now()
                    ready_day.save(update_fields=(
                        "status",
                        "business_date",
                        "branch_name",
                        "branch_reference",
                        "opened_by",
                        "opened_at",
                    ))
                    opened_day = ready_day
                else:
                    if business_day_is_closed(
                        business_date,
                        branch_reference,
                    ):
                        messages.error(
                            request,
                            "The business day is closed and no next day is ready.",
                        )
                        return redirect("restaurant:pos")
                    opened_day = OpenOfDay.objects.create(
                        branch=branch,
                        business_date=business_date,
                        status="OPEN",
                        branch_name=branch.name,
                        branch_reference=branch_reference,
                        opened_by=request.user,
                    )
        except IntegrityError:
            if not OpenOfDay.objects.filter(
                branch=branch,
                status="OPEN",
            ).exists():
                raise
            messages.info(request, "The business day is already open.")
        else:
            opened_date = date_format(opened_day.business_date, "DATE_FORMAT")
            messages.success(
                request,
                gettext("Business day opened for %(date)s.") % {
                    "date": opened_date,
                },
            )
        return redirect("restaurant:pos")

    return render(
        request,
        "finance/open_of_day.html",
        {
            "business_date": business_date,
            "branch_name": request.branch.name,
        },
    )


@audit_permission_failure("end_of_day_report")
@login_required
def end_of_day_report(request, end_of_day_id):
    can_view_report = (
        has_authority(request.user, "pos.view_till_variance")
        and any(
            has_authority(request.user, permission)
            for permission in (
                "pos.end_of_day",
                "reports.view_tills",
                "manage.manage_till",
            )
        )
    )
    if not can_view_report:
        raise PermissionDenied
    record = get_object_or_404(
        EndOfDay,
        pk=end_of_day_id,
        branch=request.branch,
    )
    is_reprint = _has_report_print(
        request,
        report_type="end_of_day_report",
        entity_id=record.pk,
    )
    if request.GET.get("print") == "1":
        if not has_authority(request.user, "pos.print_till_report"):
            raise PermissionDenied
        is_reprint = _record_report_print(
            request,
            report_type="end_of_day_report",
            entity_id=record.pk,
        )
    layout = (
        request.GET.get("layout")
        or request.GET.get("paper")
        or "80mm"
    )
    if layout not in {"80mm", "a4"}:
        layout = "80mm"
    report = build_end_of_day_report_data(
        record,
        can_view_till_variance=has_authority(
            request.user,
            "pos.view_till_variance",
        ),
    )
    return render(
        request,
        f"finance/end_of_day_report_{layout}.html",
        {
            **_report_print_context(request),
            "end_of_day": record,
            "summary": record.summary,
            "report": report,
            "has_consolidated_totals": report["has_consolidated_totals"],
            "layout": layout,
            "auto_print": request.GET.get("print") == "1",
            "is_reprint": is_reprint,
            "create_backup_after_print": request.GET.get("print") == "1",
            "can_print": has_authority(
                request.user,
                "pos.print_till_report",
            ),
        },
    )


@require_POST
@audit_permission_failure("end_of_day_backup")
@require_all_authorities(
    "pos.access",
    "pos.end_of_day",
    "pos.view_till_variance",
)
def end_of_day_backup(request, end_of_day_id):
    record = get_object_or_404(EndOfDay, pk=end_of_day_id)
    archive_path = create_end_of_day_backup(record)
    return JsonResponse({
        "success": True,
        "filename": archive_path.name,
    })


@audit_permission_failure("tills_report")
@require_any_authority(
    "reports.view_tills",
    "manage.manage_till",
    "pos.end_of_day",
)
def tills_report(request):
    if not has_authority(request.user, "pos.view_till_variance"):
        raise PermissionDenied
    scope = report_scope(
        request,
        "reports.view_tills",
        manager_only=True,
    )
    date_filters = _report_date_filters(request)
    date_from_value = date_filters["date_from_value"]
    date_to_value = date_filters["date_to_value"]
    date_from = date_filters["date_from"]
    date_to = date_filters["date_to"]
    errors = list(date_filters["errors"])

    report_rows = ReportingService.tills_summary(
        branch_ids=scope["branch_ids"],
        date_from=date_from,
        date_to=date_to,
        valid=not errors and not scope["errors"],
    )
    errors.extend(scope["errors"])
    context = {
        "rows": report_rows,
        "filters": {
            "date_from": date_from_value,
            "date_to": date_to_value,
            "branch": scope["branch_value"],
            "period": date_filters["period"],
        },
        "branches": scope["branches"],
        "errors": errors,
    }
    data = [
        (
            row["session"].business_date,
            row["session"].branch_name,
            row["session"].branch_reference or "—",
            row["session"].opened_by.get_username()
            if row["session"].opened_by
            else "—",
            row["session"].opened_at,
            row["session"].opening_amount,
            row["cash_sales"],
            row["cash_refunds"],
            row["total_pay_ins"],
            row["total_pay_outs"],
            row["total_cash_drops"],
            row["session"].closing_amount,
            row["expected_amount"],
            row["variance"],
            (
                "Open"
                if row["variance"] is None
                else "Balanced"
                if row["variance"] == 0
                else "Shortage"
                if row["variance"] < 0
                else "Overage"
            ),
            row["manual_drawer_opens"],
            row["session"].closed_at,
        )
        for row in report_rows
    ]
    return report_response(
        request,
        "finance/tills_report.html",
        context,
        title="Tills Report",
        filename="tills-report",
        columns=(
            ("Business Date", "business_date"),
            ("Branch", "branch"),
            ("Branch Reference", "branch_reference"),
            ("Cashier", "cashier"),
            ("Opened At", "opened_at"),
            ("Opening Float", "opening"),
            ("Cash Sales", "sales"),
            ("Cash Refunds", "refunds"),
            ("Pay-ins", "pay_ins"),
            ("Pay-outs", "pay_outs"),
            ("Cash Drops", "cash_drops"),
            ("Closing Amount", "closing_amount"),
            ("Expected Cash", "expected"),
            ("Variance", "variance"),
            ("Variance Status", "variance_status"),
            ("Manual Drawer Opens", "manual_drawer_opens"),
            ("Closed At", "closed_at"),
        ),
        rows=data,
    )


@require_authority("reports.view_voids_returns")
def voids_returns_report(request):
    from restaurant.models import (
        OrderReturnItem,
        RestaurantOrderItemVoid,
        RestaurantVoidReason,
    )

    scope = report_scope(request, "reports.view_voids_returns")
    company_ids = {branch.company_id for branch in scope["branches"]}
    category_filters = category_filter_state(request, company_ids)
    category_filters["products"] = Product._base_manager.filter(
        company_id__in=company_ids,
        is_active=True,
    ).order_by("name")
    date_filters = _report_date_filters(request)
    date_from_value = date_filters["date_from_value"]
    date_to_value = date_filters["date_to_value"]
    branch_value = scope["branch_value"]
    reason_value = request.GET.get("reason", "").strip()
    product_value = (
        request.GET.get("item", "").strip()
        or request.GET.get("product", "").strip()
    )
    selected_product = (
        Product._base_manager.filter(
            pk=product_value,
            company_id__in=company_ids,
            is_active=True,
        ).first()
        if product_value.isdecimal()
        else None
    )
    errors = list(date_filters["errors"])
    date_basis_note = (
        "Returns use their processing till business date. Restaurant voids use "
        "the order's till business date. Legacy returns and voids without a "
        "processing till are excluded."
    )

    branches = scope["branches"]
    selected_branch = None
    if branch_value:
        selected_branch = next(
            (branch for branch in branches if str(branch.pk) == branch_value),
            None,
        )
        if selected_branch is None:
            errors.append("Choose a valid branch.")
    allowed_branch_ids = scope["branch_ids"]
    if selected_branch:
        allowed_branch_ids = {selected_branch.pk}
    elif branch_value:
        allowed_branch_ids = set()
    errors.extend(scope["errors"])

    return_items = SalesReturnItem._base_manager.select_related(
        "sales_return__created_by",
        "sales_return__branch",
        "sales_return__invoice",
        "sales_return__till_session",
        "sales_item__product",
        "sales_item__product__category__major_category",
    )
    void_items = SalesVoidItem._base_manager.none()
    restaurant_voids = RestaurantOrderItemVoid._base_manager.select_related(
        "created_by",
        "branch",
        "order_item__menu_item__product__category__major_category",
        "order_item__order",
        "order_item__order__sales_invoice",
        "order_item__order__till_session",
    ).prefetch_related(
        "order_item__order__items",
    )
    restaurant_returns = OrderReturnItem._base_manager.select_related(
        "branch",
        "return_document__created_by",
        "return_document__order",
        "return_document__order__sales_invoice",
        "return_document__order__till_session",
        "return_document__till_session",
        "order_item__menu_item__product__category__major_category",
    )
    return_items = return_items.filter(
        sales_return__branch_id__in=allowed_branch_ids,
    )
    void_items = void_items.filter(branch_id__in=allowed_branch_ids)
    restaurant_voids = restaurant_voids.filter(
        branch_id__in=allowed_branch_ids,
    )
    restaurant_returns = restaurant_returns.filter(
        branch_id__in=allowed_branch_ids,
    )
    if scope["cashier_id"] is not None:
        return_items = return_items.filter(
            sales_return__created_by_id=scope["cashier_id"],
        )
        void_items = void_items.filter(created_by_id=scope["cashier_id"])
        restaurant_voids = restaurant_voids.filter(
            created_by_id=scope["cashier_id"],
        )
        restaurant_returns = restaurant_returns.filter(
            return_document__created_by_id=scope["cashier_id"],
        )
    reason_labels = dict(
        RestaurantVoidReason.objects.values_list("code", "label_en")
    )
    if category_filters["active"]:
        if not category_filters["valid"]:
            return_items = return_items.none()
            void_items = void_items.none()
            restaurant_voids = restaurant_voids.none()
            restaurant_returns = restaurant_returns.none()
        else:
            if category_filters["major"]:
                return_items = return_items.filter(
                    sales_item__product__category__major_category=category_filters["major"],
                )
                void_items = void_items.filter(
                    product__category__major_category=category_filters["major"],
                )
            if category_filters["family"]:
                return_items = return_items.filter(
                    sales_item__product__category=category_filters["family"],
                )
                void_items = void_items.filter(
                    product__category=category_filters["family"],
                )
            if category_filters["major"]:
                restaurant_voids = restaurant_voids.filter(
                    order_item__menu_item__product__category__major_category=category_filters["major"],
                )
                restaurant_returns = restaurant_returns.filter(
                    order_item__menu_item__product__category__major_category=category_filters["major"],
                )
            if category_filters["family"]:
                restaurant_voids = restaurant_voids.filter(
                    order_item__menu_item__product__category=category_filters["family"],
                )
                restaurant_returns = restaurant_returns.filter(
                    order_item__menu_item__product__category=category_filters["family"],
                )
    if reason_value:
        return_items = return_items.none()
        void_items = void_items.none()
        restaurant_voids = restaurant_voids.filter(
            Q(reason__icontains=reason_value)
            | Q(reason_details__icontains=reason_value)
            | Q(order_item__void_reason__icontains=reason_value),
        )
        restaurant_returns = restaurant_returns.filter(
            return_document__reason__icontains=reason_value,
        )
    if product_value and selected_product is None:
        errors.append("Choose a valid product.")
    if selected_product:
        return_items = return_items.filter(
            sales_item__product_id=selected_product.pk,
        )
        void_items = void_items.filter(product_id=selected_product.pk)
        restaurant_voids = restaurant_voids.filter(
            order_item__menu_item__product_id=selected_product.pk,
        )
        restaurant_returns = restaurant_returns.filter(
            order_item__menu_item__product_id=selected_product.pk,
        )
    if errors:
        return_items = return_items.none()
        void_items = void_items.none()
        restaurant_voids = restaurant_voids.none()
        restaurant_returns = restaurant_returns.none()

    return_items = filter_business_dates(
        return_items,
        "sales_return__till_session",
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
    cashier_ids = set(return_items.exclude(
        sales_return__created_by__isnull=True,
    ).values_list("sales_return__created_by_id", flat=True))
    cashier_ids.update(
        void_items.exclude(created_by__isnull=True).values_list(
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
    report = ReportingService.returns_and_voids_from_querysets(
        date_filters=date_filters,
        legacy_returns=return_items,
        restaurant_returns=restaurant_returns,
        legacy_voids=void_items,
        restaurant_voids=restaurant_voids,
        reason_labels=reason_labels,
    )

    context = {
            "rows": report["rows"],
            "filters": {
                "date_from": date_from_value,
                "date_to": date_to_value,
                "branch": branch_value,
                "cashier": "",
                "reason": reason_value,
                "major_category": category_filters["major_id"],
                "family_category": category_filters["family_id"],
                "product": selected_product.pk if selected_product else "",
            },
            "category_filters": category_filters,
            "branches": branches,
            "cashiers": cashiers,
            "date_filters": date_filters,
            "cashier_summaries": report["cashier_summaries"],
            "totals": report["totals"],
            "report_empty_state": not report["rows"],
            "summary_cards": [
                {
                    "label": "Return documents",
                    "value": report["totals"]["return_document_count"],
                    "note": "Processed in the selected business dates",
                    "format": "integer",
                },
                {
                    "label": "Returns total",
                    "value": report["totals"]["return_total"],
                    "note": "Including service and tax",
                    "format": "money",
                },
                {
                    "label": "Voided items",
                    "value": report["totals"]["voided_item_count"],
                    "note": "Recorded void lines",
                    "format": "integer",
                },
                {
                    "label": "Voids total",
                    "value": report["totals"]["void_net"],
                    "note": "Net after allocated discounts",
                    "format": "money",
                },
                {
                    "label": "Operations",
                    "value": report["totals"]["operation_count"],
                    "note": "Returns and void operations",
                    "format": "integer",
                },
            ],
            "report_amounts_currency": True,
            "errors": errors,
            "date_basis_note": date_basis_note,
        }
    context.update(build_report_filter_context(
        request,
        scope,
        date_filters,
        profile="voids",
        category_filters=category_filters,
        products=category_filters["products"],
    ))
    cashier_columns = (
        ("Cashier", "cashier"),
        ("Return documents", "return_document_count"),
        ("Returned lines", "returned_line_count"),
        ("Voided items", "voided_item_count"),
        ("Returns total", "return_total"),
        ("Waste return quantity", "waste_return_quantity"),
        ("Waste return value", "waste_return_total"),
        ("Voids net", "void_net"),
    )
    returned_lines_by_cashier = {}
    for row in report["rows"]:
        if row["operation_type"] == "return":
            cashier_id = row["user"].pk if row["user"] else None
            returned_lines_by_cashier[cashier_id] = (
                returned_lines_by_cashier.get(cashier_id, 0) + 1
            )
    cashier_rows = [
        (
            summary["user"].get_username() if summary["user"] else "—",
            summary["return_document_count"],
            returned_lines_by_cashier.get(
                summary["user"].pk if summary["user"] else None,
                0,
            ),
            summary["voided_item_count"],
            summary["return_total"],
            summary["waste_return_quantity"],
            summary["waste_return_total"],
            summary["void_net"],
        )
        for summary in report["cashier_summaries"]
    ]
    cashier_total_row = (
        "Total",
        report["totals"]["return_document_count"],
        report["totals"]["returned_line_count"],
        report["totals"]["voided_item_count"],
        report["totals"]["return_total"],
        report["totals"]["waste_return_quantity"],
        report["totals"]["waste_return_total"],
        report["totals"]["void_net"],
    )
    export_columns = (
        ("Product", "product"),
        ("Major category", "major_category"),
        ("Family category", "family_category"),
        ("Type", "type"),
        ("Branch", "branch"),
        ("Order", "order"),
        ("Reason", "reason"),
        ("Kitchen status", "kitchen_status"),
        ("Waste", "waste"),
        ("User", "user"),
        ("Item Code", "item_code"),
        ("Time", "time"),
        ("Quantity", "quantity"),
        ("Return Net", "return_net"),
        ("Return Service", "return_service"),
        ("Return Tax", "return_tax"),
        ("Return Total", "return_total"),
        ("Void Net", "void_net"),
    )
    export_rows = []
    for row in report["rows"]:
        product = row.get("product")
        category = getattr(product, "category", None)
        major_category = getattr(category, "major_category", None)
        restaurant_void = row.get("restaurant_void")
        if restaurant_void:
            kitchen_status = (
                "After sent to kitchen"
                if row.get("sent_to_kitchen")
                else "Before sent to kitchen"
            )
            if row.get("sent_to_kitchen") and row.get("kitchen_status"):
                kitchen_status += f" · {row['kitchen_status'].title()}"
        else:
            kitchen_status = "—"
        operation_type = row.get("operation_type")
        if operation_type == "return" and row.get("restaurant_return"):
            waste = "Waste" if row.get("is_waste") else "Restocked"
        elif restaurant_void:
            waste = "Waste" if row.get("is_waste") else "Non-waste"
        else:
            waste = "—"
        is_return = operation_type == "return"
        export_rows.append((
            getattr(product, "name", "—"),
            getattr(major_category, "name", "Unassigned"),
            getattr(category, "name_ar", "—"),
            row.get("type", "—"),
            getattr(row.get("branch"), "name", "—"),
            row.get("order_number") or "—",
            (
                f"{row['reason']}: {row['reason_details']}"
                if row.get("reason") and row.get("reason_details")
                else row.get("reason") or "—"
            ),
            kitchen_status,
            waste,
            getattr(row.get("user"), "username", "—"),
            getattr(product, "product_code", ""),
            row.get("time"),
            row.get("quantity"),
            row.get("net") if is_return else "—",
            row.get("service") if is_return else "—",
            row.get("tax") if is_return else "—",
            row.get("return_total") if is_return else "—",
            row.get("void_net") if not is_return else "—",
        ))
    context["report_sections"] = [{
        "title": "Activity by cashier",
        "columns": cashier_columns,
        "rows": cashier_rows,
        "total_row": cashier_total_row,
    }]
    context["report_detail_title"] = "Voids and returns details"
    return report_response(
        request,
        "finance/voids_returns_report.html",
        context,
        title="Voids & Returns Report",
        filename="voids-returns",
        columns=export_columns,
        rows=export_rows,
    )


@require_authority("reports.view_payments")
def payment_report(request):
    date_filters = _report_date_filters(request)
    scope = report_scope(request, "reports.view_payments")
    company_ids = {branch.company_id for branch in scope["branches"]}
    category_filters = category_filter_state(request, company_ids)
    category_filters["products"] = Product._base_manager.filter(
        company_id__in=company_ids,
        is_active=True,
    ).order_by("name")
    summary = ReportingService.payments_summary(
        date_filters,
        branch_ids=scope["branch_ids"],
        cashier_id=(
            scope["cashier_id"]
            or (
                int(date_filters["cashier"])
                if date_filters["cashier"].isdecimal()
                else None
            )
        ),
    )
    status_rule = (
        "Sales include posted, uncancelled invoices. Restaurant tender rows "
        "are included only for paid orders linked to posted, uncancelled "
        "invoices; invoices without restaurant tenders use the invoice method. "
        "Payment totals use actual tender lines. Date filters use the processing "
        "till business date; invoices and returns without a till are excluded."
    )

    context = {
            "rows": summary["rows"],
            "totals": summary["totals"],
            "summary_cards": [
                {
                    "label": "Net sales",
                    "value": summary["totals"]["net_sales"],
                    "note": "Before service and tax",
                    "format": "money",
                },
                {
                    "label": "Collections",
                    "value": summary["totals"]["amount"],
                    "note": "Actual tenders, including tax",
                    "format": "money",
                },
                {
                    "label": "Refunds",
                    "value": summary["totals"]["return_amount"],
                    "note": "Return amounts by tender method",
                    "format": "money",
                },
                {
                    "label": "Net collections",
                    "value": summary["totals"]["net_amount"],
                    "note": "After refunds, including tax",
                    "format": "money",
                },
                {
                    "label": "Distinct paid orders",
                    "value": summary["totals"]["distinct_paid_orders"],
                    "note": "Distinct orders with a payment",
                    "format": "integer",
                },
            ],
            "report_total_row": (
                "Total",
                summary["totals"]["amount"],
                summary["totals"]["count"],
                summary["totals"]["return_amount"],
                summary["totals"]["return_count"],
                summary["totals"]["net_amount"],
            ),
            "daily_trend": summary["daily_trend"],
            "daily_trend_summary": summary["daily_trend_summary"],
            "daily_trend_title": "Net collections by business date",
            "report_amounts_currency": True,
            "date_filters": date_filters,
            "category_filters": category_filters,
            "status_rule": status_rule,
            "branches": scope["branches"],
            "filters": {
                "branch": scope["branch_value"],
            },
            "errors": [*scope["errors"], *date_filters["errors"]],
            "report_empty_state": not summary["rows"],
        }
    context.update(build_report_filter_context(
        request,
        scope,
        date_filters,
        profile="payments",
        category_filters=category_filters,
        products=category_filters["products"],
    ))
    export_rows = [
        (
            row["name"],
            row["amount"],
            row["count"],
            row["return_amount"],
            row["return_count"],
            row["net_amount"],
        )
        for row in summary["rows"]
    ]
    return report_response(
        request,
        "finance/payment_report.html",
        context,
        title="Payments Report",
        filename="payments-report",
        columns=(
            ("Payment Method", "method"),
            ("Amount", "amount"),
            ("Payments (order x method)", "count"),
            ("Return Amount", "return_amount"),
            ("Return Documents", "return_count"),
            ("Net Amount", "net_amount"),
        ),
        rows=export_rows,
    )


@require_authority("reports.view_sales")
def sales_report(request):
    can_view_costs = has_authority(request.user, "inventory.view_costs")
    scope = report_scope(request, "reports.view_sales")
    company_ids = {branch.company_id for branch in scope["branches"]}
    category_filters = category_filter_state(request, company_ids)
    date_filters = _report_date_filters(request)
    category_filters["products"] = Product._base_manager.filter(
        company_id__in=company_ids,
        is_active=True,
    ).order_by("name")
    report = ReportingService.sales_summary(
        date_filters,
        category_filters,
        can_view_costs=can_view_costs,
        branch_ids=scope["branch_ids"],
        cashier_id=(
            scope["cashier_id"]
            or (
                int(date_filters["cashier"])
                if date_filters["cashier"].isdecimal()
                else None
            )
        ),
    )
    date_basis_note = (
        "Sales, returns, and restaurant voids are attributed to the till "
        "business date. Invoices without a till and legacy voids without a "
        "processing till are excluded."
    )

    context = {
            "report": report,
            "summary_cards": [
                {
                    "label": "Net sales",
                    "value": report["net_sales"],
                    "note": "Before service and tax",
                    "format": "money",
                },
                {
                    "label": "Sales including tax",
                    "value": report["net_sales_with_tax"],
                    "note": "After returns",
                    "format": "money",
                },
                {
                    "label": "Paid orders",
                    "value": report["order_count"],
                    "note": "Posted and uncancelled",
                    "format": "integer",
                },
                {
                    "label": "Average order",
                    "value": report["average_order"],
                    "note": "Net sales per paid order",
                    "format": "money",
                },
                {
                    "label": "Returns",
                    "value": report["return_total"],
                    "note": "Including service and tax",
                    "format": "money",
                },
            ],
            "daily_trend": report["daily_trend"],
            "daily_trend_summary": report["daily_trend_summary"],
            "daily_trend_title": "Net sales by business date",
            "report_amounts_currency": True,
            "can_view_costs": can_view_costs,
            "category_filters": category_filters,
            "date_filters": date_filters,
            "date_basis_note": date_basis_note,
            "branches": scope["branches"],
            "filters": {
                "branch": scope["branch_value"],
            },
            "errors": [*scope["errors"], *date_filters["errors"]],
            "report_empty_state": not (
                report["order_count"]
                or report["return_quantity"]
                or report["void_quantity"]
            ),
        }
    context.update(build_report_filter_context(
        request,
        scope,
        date_filters,
        profile="sales",
        category_filters=category_filters,
        products=category_filters["products"],
    ))
    export_rows = [(
        report["gross_sales"],
        report["discount_amount"],
        report["comp_amount"],
        report["net_sales"],
        report["charge_amount"],
        report["taxes"],
        report["net_sales_with_tax"],
        report["net_sales_before_returns"],
        report["order_count"],
        report["average_order"],
        *((report["cost"],) if can_view_costs else ()),
        report["return_net"],
        report["return_service"],
        report["return_tax"],
        report["return_total"],
        report["return_quantity"],
        report["void_amount"],
        report["void_quantity"],
        *(("N/A (no cost data)",) if can_view_costs else ()),
    )]
    return report_response(
        request,
        "finance/sales_report.html",
        context,
        title="Sales Report",
        filename="sales-report",
        columns=(
            ("Gross Sales", "gross"),
            ("Discounts", "discount"),
            ("Comps", "comps"),
            ("Net Sales", "net"),
            ("Service Charge", "service"),
            ("VAT", "tax"),
            ("Total with Tax", "total"),
            ("Net before Returns", "before_returns"),
            ("Orders", "orders"),
            ("Average Order", "average"),
            *(
                (("Cost", "cost"),)
                if can_view_costs
                else ()
            ),
            ("Return Net", "return_net"),
            ("Return Service", "return_service"),
            ("Return Tax", "return_tax"),
            ("Return Total", "returns"),
            ("Returned quantity", "return_quantity"),
            ("Void Net", "voids"),
            ("Voided quantity", "void_quantity"),
            *((
                ("Profit", "profit"),
            ) if can_view_costs else ()),
        ),
        rows=export_rows,
    )


@inventory_module_required
@require_authority("reports.view_inventory")
def inventory_report(request):
    can_view_costs = has_authority(request.user, "inventory.view_costs")
    category_filters = category_filter_state(request)
    scope = report_scope(request, "reports.view_inventory")
    if scope["is_cashier"]:
        raise PermissionDenied
    filters = category_filters
    category_filters["products"] = Product._base_manager.filter(
        company_id__in={branch.company_id for branch in scope["branches"]},
        is_active=True,
        is_stock_item=True,
        restaurant_menu_item__isnull=True,
    ).order_by("name")
    product_value = request.GET.get("product", "").strip()
    product = (
        Product._base_manager.filter(
            pk=product_value,
            company_id__in={branch.company_id for branch in scope["branches"]},
            is_active=True,
            is_stock_item=True,
            restaurant_menu_item__isnull=True,
        ).first()
        if product_value.isdecimal()
        else None
    )
    stock_rows = ReportingService.stock_balance_summary(
        scope["branch_ids"],
        category_filters,
        product_id=product.pk if product else None,
    )
    rows = [{
        "branch": item["branch"].name,
        "name": item["product"].name,
        "item_code": item["product"].product_code,
        "barcode": item["product"].barcode or "",
        "major_category": (
            item["product"].category.major_category.name
            if (
                item["product"].category_id
                and item["product"].category.major_category_id
            )
            else "Unassigned"
        ),
        "family_category": (
            item["product"].category.name_ar
            if item["product"].category_id
            else "Unassigned"
        ),
        "quantity": item["quantity"],
        "status": (
            "Negative stock"
            if item["quantity"] < 0
            else "Below reorder point"
            if item["low_stock"]
            else "OK"
        ),
        "cost_per_unit": (
            item["unit_cost"] if can_view_costs and item["cost_complete"] else (
                None if can_view_costs else None
            )
        ),
        "total_cost": (
            item["total_cost"] if can_view_costs and item["cost_complete"] else None
        ),
        "cost_complete": item["cost_complete"],
    } for item in stock_rows]
    totals = {
        "quantity": sum(
            (row["quantity"] for row in rows),
            Decimal("0"),
        ),
        "total_cost": (
            sum(
                (
                    row["total_cost"]
                    for row in rows
                    if row["cost_complete"] and row["total_cost"] is not None
                ),
                Decimal("0"),
            )
            if all(row["cost_complete"] for row in rows)
            else None
        ),
    }
    context = {
            "rows": rows,
            "totals": totals,
            "can_view_costs": can_view_costs,
            "category_filters": category_filters,
            "branches": scope["branches"],
            "filters": {
                "branch": scope["branch_value"],
                "major_category": category_filters["major_id"],
                "family_category": category_filters["family_id"],
                "product": str(product.pk) if product else "",
            },
            "errors": scope["errors"] + (
                ["Choose a valid product."]
                if product_value and product is None
                else []
            ),
        }
    if context["errors"]:
        context["rows"] = []
    if context["rows"]:
        context["report_total_row"] = (
            "Total",
            "",
            "",
            "",
            "",
            "",
            totals["quantity"],
            "",
            *(
                ("", totals["total_cost"])
                if can_view_costs
                else ()
            ),
        )
    else:
        context["report_total_row"] = None
    return report_response(
        request,
        "finance/inventory_report.html",
        context,
        title="Inventory Report",
        filename="inventory-report",
        columns=(
            ("Branch", "branch"),
            ("Product", "name"),
            ("Item Code", "item_code"),
            ("Barcode", "barcode"),
            ("Major Category", "major_category"),
            ("Family Category", "family_category"),
            ("Quantity", "quantity"),
            ("Status", "status"),
            *(
                (("Unit Cost", "cost_per_unit"), ("Total Cost", "total_cost"))
                if can_view_costs
                else ()
            ),
        ),
        rows=[
            (
                row["branch"],
                row["name"],
                row["item_code"],
                row["barcode"],
                row["major_category"],
                row["family_category"],
                row["quantity"],
                row["status"],
                *(
                    (row["cost_per_unit"], row["total_cost"])
                    if can_view_costs
                    else ()
                ),
            )
            for row in context["rows"]
        ],
    )