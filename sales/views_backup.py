from decimal import Decimal

from django.contrib import messages

from django.shortcuts import (
    get_object_or_404,
    redirect,
    render,
)

from core.models import SystemSetting

from .forms import (
    SalesInvoiceForm,
    SalesItemForm,
)

from .models import (
    SalesInvoice,
    SalesItem,
)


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


def sales_details(
    request,
    invoice_id
):

    invoice = get_object_or_404(
        SalesInvoice,
        id=invoice_id
    )

    return render(
        request,
        "sales/details.html",
        {
            "invoice": invoice
        }
    )


def sales_create(request):

    if request.method == "POST":

        invoice_form = SalesInvoiceForm(
            request.POST
        )

        item_form = SalesItemForm(
            request.POST
        )

        if (
            invoice_form.is_valid()
            and
            item_form.is_valid()
        ):

            product = item_form.cleaned_data[
                "product"
            ]

            qty = item_form.cleaned_data[
                "qty"
            ]

            if product.stock_balance <= 0:

                messages.error(
                    request,
                    "Insufficient stock."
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

            unit_price = product.selling_price

            purchase_price = (
                product.purchase_price
            )

            line_total = (
                qty * unit_price
            )

            settings = (
                SystemSetting.objects.first()
            )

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
                    "The profit margin is not allowed."
                )

                return render(
                    request,
                    "sales/create.html",
                    {
                        "invoice_form": invoice_form,
                        "item_form": item_form,
                    }
                )

            invoice = invoice_form.save(
                commit=False
            )

            if settings:

                invoice.vat_rate = (
                    settings.vat_rate
                )

            if invoice.is_vat_enabled:

                invoice.vat_amount = (
                    line_total
                    *
                    invoice.vat_rate
                    /
                    Decimal("100")
                )

            else:

                invoice.vat_amount = (
                    Decimal("0")
                )

            invoice.invoice_total = (
                line_total
            )

            invoice.net_total = (
                invoice.invoice_total
                +
                invoice.vat_amount
            )

            invoice.save()

            SalesItem.objects.create(
                invoice=invoice,
                product=product,
                qty=qty,
                unit_price=unit_price,
                line_total=line_total
            )

            return redirect(
                "sales"
            )

    else:

        invoice_form = (
            SalesInvoiceForm()
        )

        item_form = (
            SalesItemForm()
        )

    return render(
        request,
        "sales/create.html",
        {
            "invoice_form": invoice_form,
            "item_form": item_form,
        }
    )