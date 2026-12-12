from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import (
    get_object_or_404,
    redirect,
    render,
)
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.utils.translation import gettext as _

from accounts.permissions import require_any_authority, require_authority
from finance.models import CashBox, CashMovement
from finance.services import CashService
from inventory.features import inventory_module_required
from tenancy.context import get_active_branch

from .forms import (
    PurchaseInvoiceForm,
    PurchaseItemForm,
    PurchaseOrderForm,
    PurchaseOrderItemFormSet,
    ReceivingDocumentForm,
    ReceivingDocumentItemFormSet,
)

from .models import (
    PurchaseInvoice,
    PurchaseItem,
    PurchaseOrder,
    PurchaseOrderItem,
    ReceivingDocument,
)

from .services import (
    PurchasePostingService,
    ReceivingService,
)


@inventory_module_required
@require_authority("inventory.create_purchases")
def purchases_list(request):

    invoices = (
        PurchaseInvoice.objects
        .all()
        .order_by("-id")
    )

    return render(
        request,
        "purchases/list.html",
        {
            "invoices": invoices
        }
    )


@inventory_module_required
@require_authority("inventory.create_purchases")
def purchase_details(
    request,
    invoice_id
):

    invoice = get_object_or_404(
        PurchaseInvoice,
        id=invoice_id
    )
    if invoice.is_posted:
        payment = (
            CashMovement.objects
            .filter(
                branch=invoice.branch,
                reference_no=invoice.invoice_no,
                movement_type="PAYMENT",
            )
            .select_related("cashbox")
            .order_by("pk")
            .first()
        )
        paid_from = payment.cashbox if payment else None
    else:
        try:
            paid_from = CashService.get_default_cashbox()
        except CashBox.DoesNotExist:
            paid_from = None

    return render(
        request,
        "purchases/details.html",
        {
            "invoice": invoice,
            "paid_from": paid_from,
        }
    )


@inventory_module_required
@require_authority("inventory.post_purchases")
@require_POST
def purchase_post(
    request,
    invoice_id
):
    invoice = get_object_or_404(
        PurchaseInvoice,
        id=invoice_id
    )
    posted = PurchasePostingService.post_invoice(
        invoice.pk,
        actor=request.user,
    )
    if posted:
        messages.success(request, "Purchase invoice posted successfully.")
    else:
        messages.info(request, "This purchase invoice has already been posted.")

    return redirect(
        "purchase_details",
        invoice_id=invoice.id
    )


@inventory_module_required
@require_authority("inventory.create_purchases")
def purchase_create(request):

    if request.method == "POST":

        invoice_form = PurchaseInvoiceForm(
            request.POST
        )

        item_form = PurchaseItemForm(
            request.POST
        )

        if (
            invoice_form.is_valid()
            and
            item_form.is_valid()
        ):

            qty = item_form.cleaned_data[
                "qty"
            ]

            unit_price = item_form.cleaned_data[
                "unit_price"
            ]

            line_total = (
                qty * unit_price
            )

            invoice = invoice_form.save(
                commit=False
            )

            invoice.invoice_total = (
                line_total
            )

            invoice.save()

            PurchaseItem.objects.create(
                invoice=invoice,
                product=item_form.cleaned_data[
                    "product"
                ],
                qty=qty,
                unit_price=unit_price,
                line_total=line_total,
                purchase_unit=item_form.cleaned_data["product"].purchase_unit,
                purchase_to_stock_factor=(
                    item_form.cleaned_data["product"].purchase_to_stock_factor
                ),
            )

            return redirect(
                "purchases"
            )

    else:

        invoice_form = (
            PurchaseInvoiceForm()
        )

        item_form = (
            PurchaseItemForm()
        )

    return render(
        request,
        "purchases/create.html",
        {
            "invoice_form": invoice_form,
            "item_form": item_form,
        }
    )


@inventory_module_required
@require_authority("inventory.create_purchases")
def purchase_orders(request):
    orders = (
        PurchaseOrder.objects
        .select_related("supplier")
        .prefetch_related("items__product")
        .order_by("-issued_at", "-pk")
    )
    return render(
        request,
        "purchases/orders.html",
        {"orders": orders},
    )


@inventory_module_required
@require_authority("inventory.create_purchases")
def purchase_order_create(request):
    if request.method == "POST":
        form = PurchaseOrderForm(request.POST)
        item_formset = PurchaseOrderItemFormSet(
            request.POST,
            prefix="items",
        )
        if form.is_valid() and item_formset.is_valid():
            lines = [
                line.cleaned_data
                for line in item_formset.forms
                if line.cleaned_data.get("product")
            ]
            product_ids = [line["product"].pk for line in lines]
            if len(product_ids) != len(set(product_ids)):
                item_formset.add_error(
                    None,
                    _("Each product can appear only once on a purchase order."),
                )
            else:
                try:
                    with transaction.atomic():
                        order = form.save()
                        for line in lines:
                            PurchaseOrderItem.objects.create(
                                purchase_order=order,
                                product=line["product"],
                                qty=line["qty"],
                                unit_price=line["unit_price"],
                                purchase_unit=line["purchase_unit"],
                                purchase_to_stock_factor=(
                                    line["purchase_to_stock_factor"]
                                ),
                            )
                except ValidationError as error:
                    form.add_error(None, error)
                else:
                    messages.success(request, _("Purchase order saved as draft."))
                    return redirect("purchase_order_details", order_id=order.pk)
    else:
        form = PurchaseOrderForm()
        item_formset = PurchaseOrderItemFormSet(prefix="items")

    return render(
        request,
        "purchases/order_create.html",
        {"form": form, "item_formset": item_formset},
    )


@inventory_module_required
@require_authority("inventory.create_purchases")
def purchase_order_details(request, order_id):
    order = get_object_or_404(
        PurchaseOrder.objects.select_related("supplier").prefetch_related(
            "items__product",
            "receiving_documents",
        ),
        pk=order_id,
    )
    return render(
        request,
        "purchases/order_details.html",
        {"order": order},
    )


@inventory_module_required
@require_any_authority(
    "inventory.create_purchases",
    "inventory.post_purchases",
)
def receiving_documents(request):
    documents = (
        ReceivingDocument.objects
        .select_related(
            "supplier",
            "purchase_order",
            "purchase_invoice",
            "receiving_user",
        )
        .order_by("-receiving_date", "-pk")
    )
    return render(
        request,
        "purchases/receiving_list.html",
        {"documents": documents},
    )


@inventory_module_required
@require_authority("inventory.post_purchases")
def receiving_create(request):
    if request.method == "POST":
        form = ReceivingDocumentForm(request.POST)
        item_formset = ReceivingDocumentItemFormSet(
            request.POST,
            prefix="items",
        )
        if form.is_valid() and item_formset.is_valid():
            lines = [
                line.cleaned_data
                for line in item_formset.forms
                if line.cleaned_data.get("product")
            ]
            product_ids = [line["product"].pk for line in lines]
            if len(product_ids) != len(set(product_ids)):
                item_formset.add_error(
                    None,
                    _("Each product can appear only once on a receiving document."),
                )
            else:
                try:
                    document = ReceivingService.create_and_post(
                        supplier=form.cleaned_data["supplier"],
                        branch=get_active_branch(),
                        purchase_order=form.cleaned_data["purchase_order"],
                        purchase_invoice=form.cleaned_data["purchase_invoice"],
                        receiving_date=form.cleaned_data["receiving_date"],
                        receiving_user=request.user,
                        notes=form.cleaned_data["notes"],
                        items=[
                            {
                                "product": line["product"],
                                "quantity_in": line["quantity_in"],
                                "unit_cost": line["unit_cost"],
                                "unit_of_measure": line["unit_of_measure"],
                                "purchase_to_stock_factor": (
                                    line["purchase_to_stock_factor"]
                                ),
                            }
                            for line in lines
                        ],
                    )
                except ValidationError as error:
                    form.add_error(None, error)
                else:
                    messages.success(request, _("Receiving document posted."))
                    return redirect(
                        "receiving_document_details",
                        document_id=document.pk,
                    )
    else:
        initial = {"receiving_date": timezone.localtime()}
        order_id = request.GET.get("purchase_order")
        if order_id and order_id.isdecimal():
            order = PurchaseOrder.objects.filter(pk=order_id).first()
            if order:
                initial.update({
                    "purchase_order": order,
                    "supplier": order.supplier,
                })
        invoice_id = request.GET.get("purchase_invoice")
        if invoice_id and invoice_id.isdecimal():
            invoice = PurchaseInvoice.objects.filter(pk=invoice_id).first()
            if invoice:
                initial.update({
                    "purchase_invoice": invoice,
                    "supplier": invoice.supplier,
                })
        form = ReceivingDocumentForm(initial=initial)
        item_formset = ReceivingDocumentItemFormSet(prefix="items")

    return render(
        request,
        "purchases/receiving_create.html",
        {"form": form, "item_formset": item_formset},
    )


@inventory_module_required
@require_any_authority(
    "inventory.create_purchases",
    "inventory.post_purchases",
)
def receiving_document_details(request, document_id):
    document = get_object_or_404(
        ReceivingDocument.objects.select_related(
            "supplier",
            "purchase_order",
            "purchase_invoice",
            "receiving_user",
        ).prefetch_related("items__product", "items__inventory_movements"),
        pk=document_id,
    )
    return render(
        request,
        "purchases/receiving_details.html",
        {"document": document},
    )