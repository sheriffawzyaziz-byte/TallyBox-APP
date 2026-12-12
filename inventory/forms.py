from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from products.models import Product
from .models import WasteLog


class InventorySpotCheckForm(forms.Form):

    def __init__(self, *args, products, **kwargs):
        super().__init__(*args, **kwargs)
        for product in products:
            self.fields[f"actual_{product.pk}"] = forms.DecimalField(
                required=False,
                min_value=0,
                max_digits=18,
                decimal_places=2,
                label="",
                widget=forms.NumberInput(
                    attrs={
                        "class": "form-control",
                        "min": "0",
                        "step": "0.01",
                        "placeholder": "—",
                    }
                ),
            )


class OpeningBalanceForm(forms.Form):
    product = forms.ModelChoiceField(
        queryset=Product.objects.none(),
        label=_("Product"),
    )
    quantity = forms.DecimalField(
        min_value=Decimal("0.000001"),
        max_digits=18,
        decimal_places=6,
        label=_("Opening quantity"),
    )
    unit_cost = forms.DecimalField(
        min_value=Decimal("0"),
        max_digits=22,
        decimal_places=6,
        label=_("Documented unit cost"),
    )
    notes = forms.CharField(
        required=False,
        label=_("Notes"),
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    def __init__(self, *args, branch, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.filter(
            company=branch.company,
            is_active=True,
            is_stock_item=True,
            restaurant_menu_item__isnull=True,
        ).order_by("name", "pk")
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select)
                else "form-control"
            )
        self.fields["quantity"].widget.attrs.update(
            min="0.000001",
            step="0.000001",
        )
        self.fields["unit_cost"].widget.attrs.update(
            min="0",
            step="0.000001",
        )


class OperationalWasteForm(forms.Form):
    product = forms.ModelChoiceField(
        queryset=Product.objects.none(),
        label=_("Raw material"),
    )
    quantity = forms.DecimalField(
        min_value=Decimal("0.000001"),
        max_digits=18,
        decimal_places=6,
        label=_("Waste quantity"),
    )
    reason = forms.ChoiceField(
        choices=WasteLog.Reason.choices,
        label=_("Waste reason"),
    )
    notes = forms.CharField(
        required=False,
        label=_("Notes"),
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    def __init__(self, *args, branch, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.filter(
            company=branch.company,
            is_active=True,
            is_stock_item=True,
            restaurant_menu_item__isnull=True,
        ).order_by("name", "pk")
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select"
                if isinstance(field.widget, forms.Select)
                else "form-control"
            )


class StocktakeCreateForm(forms.Form):
    notes = forms.CharField(
        required=False,
        label=_("Notes"),
        widget=forms.Textarea(attrs={"rows": 3, "class": "form-control"}),
    )


class StocktakeApprovalForm(forms.Form):
    reason = forms.CharField(
        label=_("Approval reason"),
        required=True,
        widget=forms.Textarea(attrs={"rows": 3, "class": "form-control"}),
    )


class InventoryTransferCreateForm(forms.Form):
    destination_branch = forms.ModelChoiceField(
        queryset=None,
        label=_("Destination branch"),
    )
    product = forms.ModelChoiceField(
        queryset=Product.objects.none(),
        label=_("Raw material"),
    )
    quantity = forms.DecimalField(
        min_value=Decimal("0.000001"),
        max_digits=18,
        decimal_places=6,
        label=_("Transfer quantity"),
    )
    notes = forms.CharField(
        required=False,
        label=_("Notes"),
        widget=forms.Textarea(attrs={"rows": 3, "class": "form-control"}),
    )

    def __init__(self, *args, source_branch, **kwargs):
        super().__init__(*args, **kwargs)
        from tenancy.models import Branch

        self.fields["destination_branch"].queryset = Branch.objects.filter(
            company=source_branch.company,
            is_active=True,
        ).exclude(pk=source_branch.pk)
        self.fields["product"].queryset = Product.objects.filter(
            company=source_branch.company,
            is_active=True,
            is_stock_item=True,
            restaurant_menu_item__isnull=True,
        ).order_by("name", "pk")
