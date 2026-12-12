from decimal import Decimal
from functools import wraps

from accounts.permissions import require_all_authorities, require_authority
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponseNotAllowed

from django.shortcuts import (
    get_object_or_404,
    redirect,
    render,
)
from django.utils import timezone

from core.models import SystemSetting
from finance.services import business_day_is_closed
from finance.models import TillSession
from restaurant.services import RestaurantAuditService
from tenancy.context import get_active_branch
from .features import retail_sales_required

from .forms import SalesReturnForm

from .models import (
    SalesInvoice,
    SalesItem,
)

from .services import (
    SalesPostingService,
    SalesReturnError,
    SalesReturnService,
    returnable_quantities,
)


def _audit_return_failure(request, invoice_id, error):
    invoice = SalesInvoice.objects.select_related("branch").filter(
        pk=invoice_id,
    ).first()
    RestaurantAuditService.record(
        action="return_failed",
        entity_type="sales_invoice",
        entity_id=invoice_id,
        branch=invoice.branch if invoice else getattr(request, "branch", None),
        actor=request.user if request.user.is_authenticated else None,
        reason=str(error),
        ip_address=request.META.get("REMOTE_ADDR"),
        details={"error": str(error), "path": request.path},
    )


def audit_return_permission_failure(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except PermissionDenied as error:
            _audit_return_failure(
                request,
                kwargs.get("invoice_id"),
                f"Permission denied: {error}",
            )
            raise

    return wrapped


@retail_sales_required
def sales_list(request):

    invoices = (
        SalesInvoice.objects
        .all()
        .order_by("-id")
    )

    return render(
        request,
        "sales/list.html",
        {
            "invoices": invoices
        }
    )


@retail_sales_required
def sales_details(
    request,
    invoice_id
):

    invoice = get_object_or_404(
        SalesInvoice.objects.prefetch_related(
            "items__product",
            "returns__items__sales_item__product",
        ),
        id=invoice_id
    )
    restaurant_order = getattr(invoice, "restaurant_order", None)

    return render(
        request,
        "sales/details.html",
        {
            "invoice": invoice,
            "restaurant_order": restaurant_order,
        }
    )


@retail_sales_required
@audit_return_permission_failure
@require_all_authorities("pos.access", "pos.process_returns")
def sales_return_create(request, invoice_id):
    invoice = get_object_or_404(
        SalesInvoice.objects.prefetch_related("items__product"),
        id=invoice_id,
    )
    restaurant_order = getattr(invoice, "restaurant_order", None)
    if restaurant_order is not None:
        messages.info(
            request,
            "Process this return from the restaurant order screen.",
        )
        return redirect(
            "restaurant:order_detail",
            order_id=restaurant_order.pk,
        )

    active_till = TillSession.objects.filter(
        opened_by=request.user,
        status="OPEN",
    ).first()
    if active_till is None:
        _audit_return_failure(request, invoice_id, "No open till session.")
        messages.error(request, "Open a till before recording a return.")
        return redirect("till_management")

    if not invoice.is_posted:
        _audit_return_failure(request, invoice_id, "Invoice is not posted.")
        messages.error(request, "Items cannot be returned from an unposted invoice.")
        return redirect("sales_details", invoice_id=invoice.id)

    invoice_items = list(invoice.items.all())
    available_quantities = returnable_quantities(invoice_items)
    form = SalesReturnForm(
        request.POST or None,
        invoice_items=invoice_items,
        available_quantities=available_quantities,
    )

    if request.method == "POST" and form.is_valid():
        quantities = {
            item.id: form.cleaned_data.get(f"item_{item.id}") or Decimal("0")
            for item in invoice_items
        }
        dispositions = {
            item.id: form.cleaned_data.get(f"disposition_{item.id}")
            for item in invoice_items
        }
        try:
            sales_return = SalesReturnService.create_return(
                invoice_id=invoice.id,
                quantities=quantities,
                dispositions=dispositions,
                reason=form.cleaned_data["reason"],
                till_session=active_till,
                created_by=request.user,
                ip_address=request.META.get("REMOTE_ADDR"),
            )
        except SalesReturnError as error:
            form.add_error(None, str(error))
        else:
            messages.success(
                request,
                f"Return {sales_return.return_no} recorded and "
                f"{sales_return.total_amount} paid.",
            )
            return redirect("sales_details", invoice_id=invoice.id)
    elif request.method == "POST":
        _audit_return_failure(
            request,
            invoice_id,
            "; ".join(
                message
                for errors in form.errors.values()
                for message in errors
            ),
        )

    return render(
        request,
        "sales/return.html",
        {
            "invoice": invoice,
            "form": form,
            "invoice_items": invoice_items,
            "available_quantities": available_quantities,
            "return_lines": [
                (
                    item,
                    available_quantities[item.id],
                    form[f"item_{item.id}"],
                    form[f"disposition_{item.id}"],
                )
                for item in invoice_items
            ],
        },
    )


@retail_sales_required
@require_authority("pos.complete_sale")
def sales_post(
    request,
    invoice_id
):
    if not business_day_is_open():
        messages.error(request, "Open the business day before posting an invoice.")
        return redirect("sales_details", invoice_id=invoice_id)
    if business_day_is_closed():
        messages.error(request, "The business day is closed; invoices cannot be posted.")
        return redirect("sales_details", invoice_id=invoice_id)
    active_till = TillSession.objects.filter(
        opened_by=request.user,
        status="OPEN",
    ).first()
    if active_till is None:
        messages.error(request, "Open a till before posting an invoice.")
        return redirect("till_management")

    invoice = get_object_or_404(
        SalesInvoice,
        id=invoice_id
    )

    if not invoice.is_posted:
        try:
            SalesPostingService.post_invoice(
                invoice.id,
                till_session=active_till,
                created_by=request.user,
            )
        except ValueError as error:
            messages.error(request, str(error))

    return redirect(
        "sales_details",
        invoice_id=invoice.id
    )


@retail_sales_required
@require_authority("pos.cancel_sales")
def sales_cancel(request, invoice_id):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    with transaction.atomic():
        invoice = get_object_or_404(
            SalesInvoice.objects.select_for_update(),
            pk=invoice_id,
        )
        if business_day_is_closed():
            messages.error(request, "The business day is closed; invoices cannot be cancelled.")
        elif invoice.is_posted:
            messages.error(request, "A posted invoice cannot be cancelled.")
        elif invoice.is_cancelled:
            messages.info(request, "The invoice is already cancelled.")
        else:
            invoice.is_cancelled = True
            invoice.cancelled_by = request.user
            invoice.cancelled_at = timezone.now()
            invoice.save(update_fields=(
                "is_cancelled",
                "cancelled_by",
                "cancelled_at",
            ))
            messages.success(request, "Invoice cancelled.")

    return redirect("sales_details", invoice_id=invoice_id)


@retail_sales_required
@require_authority("pos.complete_sale")
def sales_create(request):
    raise Http404
    if not business_day_is_open():
        messages.error(request, "Open the business day before creating sales invoices.")
        return redirect("sales")
    if business_day_is_closed():
        messages.error(request, "The business day is closed; new invoices cannot be created.")
        return redirect("sales")
    branch = get_active_branch()
    if branch is None:
        raise PermissionDenied("An active branch is required.")
    setting = SystemSetting.objects.filter(company=branch.company).first()
    available_payment_methods = (
        set(setting.payment_methods or [])
        if setting
        else {method for method, _ in PAYMENT_METHOD_CHOICES}
    )
    available_discounts = available_modified_discounts(
        request.user,
        branch,
    )
    form_options = {
        "available_payment_methods": available_payment_methods,
        "available_discounts": available_discounts,
    }

    if request.method == "POST":
        invoice_form = SalesInvoiceForm(request.POST, **form_options)
        item_form = SalesItemForm(request.POST)

        if (
            invoice_form.is_valid()
            and
            item_form.is_valid()
        ):

            product = item_form.cleaned_data[
                "product"
            ]

            if not product.is_stock_item:
                messages.error(request, "Menu items cannot be sold from direct retail entry.")
                return render(
                    request,
                    "sales/create.html",
                    {
                        "invoice_form": invoice_form,
                        "item_form": item_form,
                    },
                )

            qty = item_form.cleaned_data[
                "qty"
            ]

            if product.stock_balance <= 0:

                messages.error(
                    request,
                    "Out of stock"
                )

                return render(
                    request,
                    "sales/create.html",
                    {
                        "invoice_form": invoice_form,
                        "item_form": item_form,
                    }
                )

            if qty > product.stock_balance:

                messages.error(
                    request,
                    "The requested quantity exceeds the available stock."
                )

                return render(
                    request,
                    "sales/create.html",
                    {
                        "invoice_form": invoice_form,
                        "item_form": item_form,
                    }
                )

            unit_price = (
                product.selling_price
            )

            purchase_price = (
                product.purchase_price
            )

            line_total = (
                qty * unit_price
            )

            settings = setting

            minimum_margin = Decimal(
                "0"
            )

            if settings:

                minimum_margin = (
                    settings.minimum_profit_margin
                )

            if unit_price > 0:

                margin_percent = (
                    (
                        unit_price
                        -
                        purchase_price
                    )
                    /
                    unit_price
                ) * Decimal("100")

            else:

                margin_percent = Decimal(
                    "0"
                )

            if (
                margin_percent
                <
                minimum_margin
            ):

                messages.error(
                    request,
                    "The profit margin is below the permitted minimum."
                )

                return render(
                    request,
                    "sales/create.html",
                    {
                        "invoice_form": invoice_form,
                        "item_form": item_form,
                    }
                )

            try:
                selected_discount = resolve_modified_discount(
                    request.user,
                    branch,
                    invoice_form.cleaned_data["modified_discount"],
                )
                discount_percent = (
                    selected_discount.percentage
                    if selected_discount
                    else Decimal("0")
                )
                validate_discount_margin(
                    ((product.name, unit_price, purchase_price),),
                    discount_percent,
                    minimum_margin,
                )
            except ModifiedDiscountError as error:
                RestaurantAuditService.record(
                    action="discount_failed",
                    entity_type="sales_invoice",
                    branch=branch,
                    actor=request.user,
                    reason=str(error),
                    ip_address=request.META.get("REMOTE_ADDR"),
                    details={"attempted_action": "apply discount"},
                )
                messages.error(request, str(error))
                return render(
                    request,
                    "sales/create.html",
                    {
                        "invoice_form": invoice_form,
                        "item_form": item_form,
                    },
                )

            invoice = invoice_form.save(commit=False)
            invoice.payment_type = invoice_form.cleaned_data["payment_type"]
            invoice.modified_discount = selected_discount
            invoice.discount_percent = discount_percent
            invoice.discount_name_snapshot = (
                selected_discount.name_en if selected_discount else ""
            )
            invoice.discount_applied_by = (
                request.user if selected_discount else None
            )

            invoice.invoice_total = (
                line_total
            )
            invoice.vat_rate = settings.vat_rate if settings else Decimal("14")
            invoice.is_charge_enabled = (
                settings.default_charge_enabled if settings else False
            )
            invoice.charge_rate = settings.charge_rate if settings else Decimal("0")
            totals = calculate_invoice_totals(
                invoice.invoice_total,
                invoice.discount_percent,
                invoice.charge_rate,
                invoice.is_charge_enabled,
                invoice.vat_rate,
                invoice.is_vat_enabled,
            )
            invoice.discount_amount = totals["discount_amount"]
            invoice.charge_amount = totals["charge_amount"]
            invoice.vat_amount = totals["vat_amount"]
            invoice.net_total = totals["net_total"]
            invoice.payment_amount = invoice.net_total
            invoice.received_amount = invoice.net_total
            invoice.payment_status = "paid"

            with transaction.atomic():
                invoice.save()

                SalesItem.objects.create(
                    invoice=invoice,
                    product=product,
                    qty=qty,
                    unit_price=unit_price,
                    line_total=line_total,
                )
                if selected_discount:
                    RestaurantAuditService.record(
                        action="discount",
                        entity_type="sales_invoice",
                        entity_id=invoice.pk,
                        branch=invoice.branch,
                        actor=request.user,
                        reason="Modified discount applied",
                        ip_address=request.META.get("REMOTE_ADDR"),
                        after={
                            "discount_percent": str(discount_percent),
                            "discount_amount": str(invoice.discount_amount),
                        },
                        details={
                            "discount_name": selected_discount.name_en,
                            "modified_discount_id": selected_discount.pk,
                        },
                    )

            return redirect(
                "sales"
            )

    else:

        invoice_form = SalesInvoiceForm(**form_options)
        item_form = SalesItemForm()

    return render(
        request,
        "sales/create.html",
        {
            "invoice_form": invoice_form,
            "item_form": item_form,
        }
    )