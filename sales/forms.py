from django import forms

from restaurant.models import ModifiedDiscount
from core.models import PAYMENT_METHOD_CHOICES

from products.models import Product
from .models import (
    SalesInvoice,
    SalesItem,
)


class SalesInvoiceForm(forms.ModelForm):
    modified_discount = forms.ModelChoiceField(
        label="Discount type",
        queryset=ModifiedDiscount.objects.none(),
        required=False,
        empty_label="No discount",
    )
    payment_type = forms.ChoiceField(
        choices=PAYMENT_METHOD_CHOICES,
        label="Payment Method",
    )

    def __init__(
        self,
        *args,
        available_payment_methods=None,
        available_discounts=None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        if available_discounts is not None:
            self.fields["modified_discount"].queryset = available_discounts
        if available_payment_methods is not None:
            self.fields["payment_type"].choices = [
                choice for choice in PAYMENT_METHOD_CHOICES
                if choice[0] in available_payment_methods
            ]
            if self.fields["payment_type"].choices:
                self.fields["payment_type"].initial = (
                    self.fields["payment_type"].choices[0][0]
                )

    class Meta:

        model = SalesInvoice

        fields = [
            "invoice_no",
            "customer",
            "is_vat_enabled",
            "modified_discount",
            "payment_type",
        ]

        labels = {
            "invoice_no": "Invoice Number",
            "customer": "Customer",
            "is_vat_enabled": "VAT",
            "modified_discount": "Discount type",
        }


class SalesItemForm(forms.ModelForm):

    class Meta:

        model = SalesItem

        fields = [
            "product",
            "qty",
        ]

        labels = {
            "product": "Item",
            "qty": "Quantity",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.none()


class SalesReturnForm(forms.Form):
    reason = forms.CharField(
        label="Return reason",
        max_length=500,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )

    def __init__(self, *args, invoice_items, available_quantities, **kwargs):
        super().__init__(*args, **kwargs)
        self.invoice_items = list(invoice_items)

        for item in self.invoice_items:
            self.fields[f"item_{item.id}"] = forms.DecimalField(
                label=item.product.name,
                required=False,
                min_value=0,
                max_value=available_quantities[item.id],
                decimal_places=2,
                max_digits=18,
                initial=0,
            )
            self.fields[f"disposition_{item.id}"] = forms.ChoiceField(
                label=f"Disposition for {item.product.name}",
                choices=(
                    ("restock", "Restock"),
                    ("discard", "Discard"),
                ),
                required=False,
                widget=forms.Select(attrs={"class": "form-select"}),
            )

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data and not any(
            cleaned_data.get(f"item_{item.id}") or 0
            for item in self.invoice_items
        ):
            raise forms.ValidationError(
                "Select at least one item quantity to return."
            )
        for item in self.invoice_items:
            quantity = cleaned_data.get(f"item_{item.id}") or Decimal("0")
            if quantity > 0 and not cleaned_data.get(f"disposition_{item.id}"):
                raise forms.ValidationError(
                    f"Choose Restock or Discard for {item.product.name}.")
        return cleaned_data