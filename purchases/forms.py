from django import forms
from django.forms import formset_factory
from django.utils.translation import gettext_lazy as _

from .models import (
    PurchaseInvoice,
    PurchaseItem,
    PurchaseOrder,
    PurchaseOrderItem,
    ReceivingDocument,
)


class PurchaseInvoiceForm(forms.ModelForm):

    class Meta:

        model = PurchaseInvoice

        fields = [
            "invoice_no",
            "supplier",
        ]

        labels = {
            "invoice_no": "Invoice Number",
            "supplier": "Supplier",
        }


class PurchaseItemForm(forms.ModelForm):

    class Meta:

        model = PurchaseItem

        fields = [
            "product",
            "qty",
            "unit_price",
        ]

        labels = {
            "product": "Item",
            "qty": "Quantity",
            "unit_price": "Purchase Price",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = self.fields["product"].queryset.filter(
            is_active=True,
            is_stock_item=True,
            restaurant_menu_item__isnull=True,
        )


class PurchaseOrderForm(forms.ModelForm):
    class Meta:
        model = PurchaseOrder
        fields = ("supplier", "due_date", "notes")
        labels = {
            "supplier": _("Supplier"),
            "due_date": _("Due date"),
            "notes": _("Notes"),
        }
        widgets = {
            "due_date": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["supplier"].queryset = self.fields["supplier"].queryset.filter(
            party_type="SUPPLIER",
            is_active=True,
        )


class PurchaseOrderItemForm(forms.Form):
    product = forms.ModelChoiceField(
        queryset=None,
        label=_("Item"),
    )
    qty = forms.DecimalField(
        min_value=0,
        decimal_places=6,
        label=_("Quantity"),
    )
    unit_price = forms.DecimalField(
        min_value=0,
        decimal_places=6,
        label=_("Unit price"),
    )
    purchase_unit = forms.CharField(
        max_length=20,
        label=_("Purchase unit"),
    )
    purchase_to_stock_factor = forms.DecimalField(
        min_value=0,
        decimal_places=6,
        label=_("Stock conversion factor"),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from products.models import Product

        self.fields["product"].queryset = Product.objects.filter(
            is_active=True,
            is_stock_item=True,
            restaurant_menu_item__isnull=True,
        )

    def clean_qty(self):
        qty = self.cleaned_data["qty"]
        if qty <= 0:
            raise forms.ValidationError(_("Quantity must be greater than zero."))
        return qty

    def clean_purchase_to_stock_factor(self):
        factor = self.cleaned_data["purchase_to_stock_factor"]
        if factor <= 0:
            raise forms.ValidationError(
                _("Stock conversion factor must be greater than zero.")
            )
        return factor


PurchaseOrderItemFormSet = formset_factory(
    PurchaseOrderItemForm,
    extra=1,
    min_num=1,
    validate_min=True,
)


class ReceivingDocumentForm(forms.ModelForm):
    class Meta:
        model = ReceivingDocument
        fields = (
            "supplier",
            "purchase_order",
            "purchase_invoice",
            "receiving_date",
            "notes",
        )
        labels = {
            "supplier": _("Supplier"),
            "purchase_order": _("Purchase order (optional)"),
            "purchase_invoice": _("Purchase invoice (optional)"),
            "receiving_date": _("Receiving date"),
            "notes": _("Notes"),
        }
        widgets = {
            "receiving_date": forms.DateTimeInput(
                attrs={"type": "datetime-local"},
                format="%Y-%m-%dT%H:%M",
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["supplier"].queryset = self.fields["supplier"].queryset.filter(
            party_type="SUPPLIER",
            is_active=True,
        )
        self.fields["purchase_order"].queryset = (
            self.fields["purchase_order"].queryset.filter(
                status__in=(
                    PurchaseOrder.Status.DRAFT,
                    PurchaseOrder.Status.PARTIALLY_RECEIVED,
                )
            )
        )


class ReceivingDocumentItemForm(forms.Form):
    product = forms.ModelChoiceField(
        queryset=None,
        label=_("Item"),
    )
    quantity_in = forms.DecimalField(
        min_value=0,
        decimal_places=6,
        label=_("Quantity received"),
    )
    unit_cost = forms.DecimalField(
        min_value=0,
        decimal_places=6,
        label=_("Unit cost"),
    )
    unit_of_measure = forms.CharField(
        max_length=20,
        label=_("Purchase unit"),
    )
    purchase_to_stock_factor = forms.DecimalField(
        min_value=0,
        decimal_places=6,
        label=_("Stock conversion factor"),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from products.models import Product

        self.fields["product"].queryset = Product.objects.filter(
            is_active=True,
            is_stock_item=True,
            restaurant_menu_item__isnull=True,
        )

    def clean_purchase_to_stock_factor(self):
        factor = self.cleaned_data["purchase_to_stock_factor"]
        if factor <= 0:
            raise forms.ValidationError(
                _("Stock conversion factor must be greater than zero.")
            )
        return factor


ReceivingDocumentItemFormSet = formset_factory(
    ReceivingDocumentItemForm,
    extra=1,
    min_num=1,
    validate_min=True,
)