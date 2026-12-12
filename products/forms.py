from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from .models import Category, MajorCategory, Product


class ProductForm(forms.ModelForm):

    major_category = forms.ModelChoiceField(
        label=_("Major category"),
        queryset=MajorCategory.objects.none(),
        required=False,
        help_text=_("Optional; used only to group and filter ingredients."),
    )
    purchase_unit = forms.ChoiceField(
        label=_("Purchase unit"),
        choices=Product.PURCHASE_UNITS,
        required=False,
        initial="each",
    )
    purchase_to_stock_factor = forms.DecimalField(
        label=_("Purchase to stock factor"),
        required=False,
        initial=Decimal("1"),
        min_value=Decimal("1"),
        max_digits=18,
        decimal_places=6,
    )

    barcode = forms.CharField(
        label=_("Barcode"),
        required=False,
        empty_value=None,
        max_length=100,
    )

    class Meta:

        model = Product

        fields = [

            "product_code",
            "barcode",
            "stock_unit",
            "purchase_unit",
            "purchase_to_stock_factor",
            "name",
            "description",
            "image",

            "major_category",
            "category",

            "purchase_price",
            "selling_price",

            "minimum_stock",

            "is_active",
        ]

        labels = {

            "product_code": _("Product code"),
            "barcode": _("Barcode"),

            "stock_unit": _("Stock unit"),
            "purchase_unit": _("Purchase unit"),
            "purchase_to_stock_factor": _("Purchase to stock factor"),
            "name": _("Ingredient name"),
            "description": _("Description"),
            "image": _("POS image"),

            "major_category": _("Major category"),
            "category": _("Family category"),

            "purchase_price": _("Reference cost per stock unit"),
            "selling_price": _("Selling price"),

            "minimum_stock": _("Minimum stock"),

            "is_active": _("Active"),
        }

        help_texts = {
            "category": _(
                "Optional; used only to group and filter ingredients."
            ),
            "purchase_price": _(
                "Enter actual costs on purchase invoices. This value is a "
                "reference cost for inventory adjustments."
            ),
        }

    def __init__(self, *args, can_view_costs=False, **kwargs):
        super().__init__(*args, **kwargs)
        major_categories = MajorCategory.objects.filter(
            is_active=True,
        )
        current_major_id = (
            self.instance.category.major_category_id
            if self.instance.pk and self.instance.category_id
            else None
        )
        if current_major_id:
            major_categories |= MajorCategory.objects.filter(
                pk=current_major_id,
            )
        self.fields["major_category"].queryset = major_categories
        selected_major_id = (
            self.data.get("major_category")
            if self.is_bound
            else current_major_id
        )
        categories = Category.objects.filter(
            is_active=True,
        ).select_related("major_category")
        if selected_major_id and str(selected_major_id).isdecimal():
            categories = categories.filter(
                major_category_id=int(selected_major_id),
            )
        else:
            categories = categories.filter(major_category__isnull=True)
        if self.instance.pk and self.instance.category_id and (
            not self.is_bound or selected_major_id == str(current_major_id)
        ):
            categories |= Category.objects.filter(
                pk=self.instance.category_id,
            ).select_related("major_category")
        self.fields["category"].queryset = categories
        if self.instance.is_stock_item:
            self.fields.pop("image")
            self.fields.pop("selling_price")
        else:
            self.fields["major_category"].required = True
            self.fields["category"].required = True
            self.fields["name"].label = _("Product name")
            self.fields["major_category"].help_text = _(
                "Required for products in the restaurant menu."
            )
            self.fields["category"].help_text = _(
                "Required for products in the restaurant menu."
            )
        if self.instance.pk and not self.is_bound:
            self.fields["major_category"].initial = current_major_id
        if (
            self.instance.pk
            and current_major_id is None
            and self.instance.category_id
        ):
            self.fields["category"].queryset |= Category.objects.filter(
                pk=self.instance.category_id,
            ).select_related("major_category")
        if not can_view_costs:
            self.fields.pop("purchase_price")

    def clean(self):
        cleaned_data = super().clean()
        cleaned_data["purchase_unit"] = (
            cleaned_data.get("purchase_unit") or "each"
        )
        cleaned_data["purchase_to_stock_factor"] = (
            cleaned_data.get("purchase_to_stock_factor") or Decimal("1")
        )
        major_category = cleaned_data.get("major_category")
        category = cleaned_data.get("category")
        if major_category and not category:
            self.add_error(
                "category",
                _("Choose a family category under the selected major category."),
            )
        elif category and category.major_category_id != (
            major_category.pk if major_category else None
        ):
            self.add_error(
                "category",
                _("Choose a family category under the selected major category."),
            )
        return cleaned_data