from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from core.models import PAYMENT_METHOD_CHOICES, SystemSetting
from core.validators import validate_english_arabic_text
from parties.models import Party
from products.models import Category, MajorCategory, Product
from accounts.models import Role

from .models import (
    MenuModifierGroup,
    MenuModifierOption,
    ModifiedDiscount,
    RecipeIngredient,
    RestaurantCombo,
    RestaurantCheck,
    RestaurantDevice,
    RestaurantMenuItem,
    RestaurantOrder,
    RestaurantOrderItem,
    OrderReturnItem,
    RestaurantVoidReason,
    RestaurantTable,
    RestaurantTableSection,
)


class ProductChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, product):
        category = product.category
        major = (
            category.major_category.name
            if category and category.major_category_id
            else "Unassigned"
        )
        family = category.name_ar if category else "Unassigned"
        return f"{product.name} ({major} / {family})"


class RestaurantTableChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, table):
        if table.section_id:
            return f"{table.section.name} · {table.name}"
        return table.name


class DigitalMenuStudioForm(forms.Form):
    THEME_CHOICES = (
        ("classic", _("Classic")),
        ("modern", _("Modern")),
        ("elegant", _("Elegant")),
    )

    theme = forms.ChoiceField(
        label=_("Menu theme"),
        choices=THEME_CHOICES,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    table = RestaurantTableChoiceField(
        label=_("Preview table"),
        queryset=RestaurantTable.objects.none(),
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(
        self,
        *args,
        menu_items,
        tables,
        initial_config,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.fields["table"].queryset = tables
        self.fields["theme"].initial = initial_config["theme"]
        self.menu_item_ids = []
        self.menu_category_ids = []
        self.category_order_defaults = {}
        configured_items = initial_config["items"]
        for menu_item in menu_items:
            item_id = str(menu_item.pk)
            self.menu_item_ids.append(item_id)
            category_id = str(menu_item.category_id)
            if category_id not in self.category_order_defaults:
                self.menu_category_ids.append(category_id)
                self.category_order_defaults[category_id] = (
                    initial_config["categories"][category_id]
                )
                self.fields[f"category_order_{category_id}"] = (
                    forms.IntegerField(
                        required=False,
                        min_value=0,
                        max_value=2147483647,
                        initial=self.category_order_defaults[category_id],
                        widget=forms.HiddenInput(
                            attrs={"class": "digital-menu-category-order"},
                        ),
                    )
                )
            item_config = configured_items[item_id]
            self.fields[f"visible_{item_id}"] = forms.BooleanField(
                required=False,
                initial=item_config["visible"],
                widget=forms.CheckboxInput(attrs={
                    "class": "form-check-input",
                    "aria-label": _("Show item on the digital menu"),
                }),
            )
            self.fields[f"order_{item_id}"] = forms.IntegerField(
                min_value=0,
                max_value=9999,
                initial=item_config["order"],
                widget=forms.NumberInput(attrs={
                    "class": "form-control digital-menu-order",
                    "min": "0",
                    "max": "9999",
                    "inputmode": "numeric",
                }),
            )

    def menu_config(self):
        return {
            "version": 1,
            "theme": self.cleaned_data["theme"],
            "categories": {
                category_id: (
                    self.cleaned_data[f"category_order_{category_id}"]
                    if self.cleaned_data[f"category_order_{category_id}"] is not None
                    else self.category_order_defaults[category_id]
                )
                for category_id in self.menu_category_ids
            },
            "items": {
                item_id: {
                    "visible": self.cleaned_data[f"visible_{item_id}"],
                    "order": self.cleaned_data[f"order_{item_id}"],
                }
                for item_id in self.menu_item_ids
            },
        }


class RestaurantOrderForm(forms.Form):
    order_type = forms.ChoiceField(
        label="Order type",
        choices=RestaurantOrder.OrderType.choices,
    )
    table = RestaurantTableChoiceField(
        label="Table",
        queryset=RestaurantTable.objects.none(),
        required=False,
    )
    guest_count = forms.IntegerField(
        label="Guests",
        min_value=1,
        max_value=50,
        required=False,
        initial=2,
        widget=forms.NumberInput(attrs={
            "class": "form-control",
            "min": "1",
            "max": "50",
            "step": "1",
        }),
    )
    customer_name = forms.CharField(
        label="Customer name",
        max_length=200,
        required=False,
        validators=[validate_english_arabic_text],
    )
    customer_phone = forms.CharField(
        label="Customer phone",
        max_length=50,
        required=False,
    )
    delivery_address = forms.CharField(
        label="Delivery address",
        widget=forms.Textarea(attrs={"rows": 2}),
        required=False,
        validators=[validate_english_arabic_text],
    )
    notes = forms.CharField(
        label="Order notes",
        widget=forms.Textarea(attrs={"rows": 2}),
        required=False,
        validators=[validate_english_arabic_text],
    )
    lines_json = forms.JSONField(
        widget=forms.HiddenInput(attrs={"id": "order-lines"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["table"].queryset = RestaurantTable.objects.filter(
            is_active=True,
        ).select_related("section")
        for field in self.fields.values():
            widget = field.widget
            current_class = widget.attrs.get("class", "")
            if isinstance(widget, forms.Select):
                widget.attrs["class"] = f"{current_class} tb-select".strip()
            elif isinstance(
                widget,
                (forms.TextInput, forms.NumberInput, forms.Textarea),
            ):
                component_class = (
                    "tb-textarea"
                    if isinstance(widget, forms.Textarea)
                    else "tb-form-control"
                )
                widget.attrs["class"] = (
                    f"{current_class} {component_class}".strip()
                )

    def clean(self):
        cleaned_data = super().clean()
        order_type = cleaned_data.get("order_type")
        table = cleaned_data.get("table")
        address = cleaned_data.get("delivery_address", "").strip()

        if order_type == RestaurantOrder.OrderType.DINE_IN and table is None:
            self.add_error("table", "Choose a table for dine-in orders.")
        elif order_type != RestaurantOrder.OrderType.DINE_IN and table is not None:
            self.add_error("table", "Tables can only be selected for dine-in orders.")
        if order_type != RestaurantOrder.OrderType.DINE_IN:
            cleaned_data["guest_count"] = None
        if order_type == RestaurantOrder.OrderType.DELIVERY and not address:
            self.add_error("delivery_address", "Enter a delivery address.")
        return cleaned_data


class RestaurantPOSOrderForm(RestaurantOrderForm):
    customer = forms.ModelChoiceField(
        label="Customer",
        queryset=Party.objects.none(),
        required=False,
    )
    discount = forms.ModelChoiceField(
        label="Discount type",
        queryset=ModifiedDiscount.objects.none(),
        required=False,
        empty_label="No discount",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    manager_username = forms.CharField(
        label="Manager username",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={
            "class": "form-control tb-form-control",
            "autocomplete": "off",
        }),
    )
    manager_pin = forms.CharField(
        label="Manager PIN",
        max_length=8,
        required=False,
        widget=forms.PasswordInput(attrs={
            "class": "form-control tb-form-control",
            "inputmode": "numeric",
            "autocomplete": "off",
        }),
    )

    def __init__(self, *args, **kwargs):
        company = kwargs.pop("company", None)
        discounts = kwargs.pop("discounts", ModifiedDiscount.objects.none())
        super().__init__(*args, **kwargs)
        self.fields.pop("customer_name")
        self.fields.pop("customer_phone")
        self.fields["customer"].queryset = Party.objects.filter(
            company=company,
            is_active=True,
            party_type="CUSTOMER",
        ).order_by("name")
        self.fields["customer"].widget.attrs["class"] = "form-select"
        self.fields["discount"].queryset = discounts
        self.fields["customer"].widget.attrs["class"] += " tb-select"
        self.fields["discount"].widget.attrs["class"] += " tb-select"


class RestaurantOrderDiscountForm(forms.Form):
    discount = forms.ModelChoiceField(
        label="Discount type",
        queryset=ModifiedDiscount.objects.none(),
        required=False,
        empty_label="No discount",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    manager_username = forms.CharField(
        label="Manager username",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "autocomplete": "off",
        }),
    )
    manager_pin = forms.CharField(
        label="Manager PIN",
        max_length=8,
        required=False,
        widget=forms.PasswordInput(attrs={
            "class": "form-control",
            "inputmode": "numeric",
            "autocomplete": "off",
        }),
    )

    def __init__(self, *args, **kwargs):
        discounts = kwargs.pop("discounts", ModifiedDiscount.objects.none())
        super().__init__(*args, **kwargs)
        self.fields["discount"].queryset = discounts


class RestaurantOrderItemDiscountForm(forms.Form):
    discount = forms.ModelChoiceField(
        label="Discount type",
        queryset=ModifiedDiscount.objects.none(),
        required=False,
        empty_label="No discount",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    manager_username = forms.CharField(
        label="Manager username",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "autocomplete": "off",
        }),
    )
    manager_pin = forms.CharField(
        label="Manager PIN",
        max_length=8,
        required=False,
        widget=forms.PasswordInput(attrs={
            "class": "form-control",
            "inputmode": "numeric",
            "autocomplete": "off",
        }),
    )

    def __init__(self, *args, **kwargs):
        discounts = kwargs.pop("discounts", ModifiedDiscount.objects.none())
        super().__init__(*args, **kwargs)
        self.fields["discount"].queryset = discounts


class EnglishRoleModelChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        return obj.display_name_en


class ModifiedDiscountForm(forms.ModelForm):
    roles = EnglishRoleModelChoiceField(
        queryset=Role.objects.none(),
        required=False,
        widget=forms.SelectMultiple(attrs={"class": "form-select"}),
        help_text="Select the roles allowed to use this discount.",
    )

    class Meta:
        model = ModifiedDiscount
        fields = ("name_en", "percentage", "roles", "display_order")
        widgets = {
            "name_en": forms.TextInput(attrs={"class": "form-control"}),
            "percentage": forms.NumberInput(
                attrs={"class": "form-control", "min": "0.01", "max": "100", "step": "0.01"}
            ),
            "display_order": forms.NumberInput(
                attrs={"class": "form-control", "min": "0", "step": "1"}
            ),
        }
        labels = {
            "name_en": "Discount name (English)",
            "name_ar": "Discount name (Arabic)",
            "percentage": "Discount percentage",
            "display_order": "Display order",
        }

    def __init__(self, *args, **kwargs):
        company = kwargs.pop("company")
        super().__init__(*args, **kwargs)
        self.fields["roles"].queryset = Role.objects.filter(
            company=company,
            is_active=True,
        ).order_by("code")


class RestaurantLinesForm(forms.Form):
    lines_json = forms.JSONField(
        widget=forms.HiddenInput(attrs={"id": "order-lines"}),
    )


class RestaurantItemVoidForm(forms.Form):
    quantity = forms.DecimalField(
        label="Quantity to void",
        max_digits=18,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={
            "class": "form-control",
            "min": "0.01",
            "step": "0.01",
        }),
    )
    reason = forms.ChoiceField(
        label="Reason",
        widget=forms.Select(attrs={"class": "form-select"}),
        required=False,
    )
    reason_details = forms.CharField(
        label="Details",
        max_length=500,
        required=False,
        validators=[validate_english_arabic_text],
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "placeholder": "Required for Other",
        }),
    )
    manager_username = forms.CharField(
        label="Manager username",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "autocomplete": "off",
        }),
    )
    manager_pin = forms.CharField(
        label="Manager PIN",
        max_length=8,
        required=False,
        widget=forms.PasswordInput(attrs={
            "class": "form-control",
            "inputmode": "numeric",
            "autocomplete": "off",
        }),
    )

    def __init__(self, *args, **kwargs):
        order_item = kwargs.pop("order_item")
        super().__init__(*args, **kwargs)
        self.order_item = order_item
        self.sent_to_kitchen = (
            order_item.kitchen_status
            != RestaurantOrderItem.KitchenStatus.NEW
        )
        self.fields["reason"].required = self.sent_to_kitchen
        self.fields["reason"].choices = [
            ("", "---------"),
            *RestaurantVoidReason.objects.filter(
                is_active=True,
            ).values_list("code", "label_en"),
        ]
        self.fields["quantity"].initial = order_item.quantity

    def clean_quantity(self):
        quantity = self.cleaned_data["quantity"]
        if quantity > self.order_item.quantity:
            raise ValidationError(
                "The void quantity cannot exceed the remaining item quantity."
            )
        return quantity

    def clean(self):
        cleaned_data = super().clean()
        reason = cleaned_data.get("reason")
        reason_option = RestaurantVoidReason.objects.filter(
            code=reason,
            is_active=True,
        ).first() if reason else None
        if cleaned_data.get("reason_details", "").strip() and not reason_option:
            self.add_error(
                "reason_details",
                "Choose a void reason before entering details.",
            )
        if self.sent_to_kitchen and not reason_option:
            self.add_error("reason", "Choose a void reason.")
        if (
            reason_option
            and reason_option.requires_note
            and not cleaned_data.get("reason_details", "").strip()
        ):
            self.add_error(
                "reason_details",
                "Enter details for this void reason.",
            )
        if bool(cleaned_data.get("manager_username")) != bool(
            cleaned_data.get("manager_pin")
        ):
            self.add_error(
                "manager_pin",
                "Enter both the manager username and PIN.",
            )
        return cleaned_data


class RestaurantOrderVoidForm(forms.Form):
    reason = forms.ChoiceField(
        label="Order void reason",
        choices=(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    reason_details = forms.CharField(
        label="Details",
        max_length=500,
        required=False,
        validators=[validate_english_arabic_text],
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "placeholder": "Required for Other",
        }),
    )
    manager_username = forms.CharField(
        label="Manager username",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "autocomplete": "off",
        }),
    )
    manager_pin = forms.CharField(
        label="Manager PIN",
        max_length=8,
        required=False,
        widget=forms.PasswordInput(attrs={
            "class": "form-control",
            "inputmode": "numeric",
            "autocomplete": "off",
        }),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["reason"].choices = [
            ("", "---------"),
            *RestaurantVoidReason.objects.filter(
                is_active=True,
            ).values_list("code", "label_en"),
        ]

    def clean(self):
        cleaned_data = super().clean()
        reason = cleaned_data.get("reason")
        reason_option = RestaurantVoidReason.objects.filter(
            code=reason,
            is_active=True,
        ).first() if reason else None
        if reason_option and reason_option.requires_note and not (
            cleaned_data.get("reason_details", "").strip()
        ):
            self.add_error(
                "reason_details",
                "Enter details for this void reason.",
            )
        if bool(cleaned_data.get("manager_username")) != bool(
            cleaned_data.get("manager_pin")
        ):
            self.add_error(
                "manager_pin",
                "Enter both the manager username and PIN.",
            )
        return cleaned_data


class RestaurantOrderReturnForm(forms.Form):
    REFUND_METHOD_CHOICES = (
        ("cash", "Cash"),
        ("card", "Card"),
        ("original", "Original method"),
    )

    refund_method = forms.ChoiceField(
        label="Refund method",
        choices=REFUND_METHOD_CHOICES,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    reason = forms.CharField(
        label="Reason",
        max_length=500,
        validators=[validate_english_arabic_text],
        widget=forms.Textarea(attrs={
            "class": "form-control",
            "rows": 2,
        }),
    )
    note = forms.CharField(
        label="Note",
        max_length=500,
        required=False,
        validators=[validate_english_arabic_text],
        widget=forms.Textarea(attrs={
            "class": "form-control",
            "rows": 2,
        }),
    )
    manager_username = forms.CharField(
        label="Manager username",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "autocomplete": "off",
        }),
    )
    manager_pin = forms.CharField(
        label="Manager PIN",
        max_length=8,
        required=False,
        widget=forms.PasswordInput(attrs={
            "class": "form-control",
            "inputmode": "numeric",
            "autocomplete": "off",
        }),
    )

    def __init__(
        self,
        *args,
        order_items,
        available_quantities,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.order_items = list(order_items)
        self.available_quantities = available_quantities
        for item in self.order_items:
            maximum = available_quantities.get(item.pk, Decimal("0"))
            self.fields[f"quantity_{item.pk}"] = forms.DecimalField(
                label=f"Quantity to return for {item.item_name}",
                max_digits=18,
                decimal_places=0,
                min_value=Decimal("0"),
                max_value=maximum,
                required=False,
                initial=Decimal("0"),
                error_messages={
                    "max_decimal_places": "Enter a whole-number quantity.",
                },
                widget=forms.NumberInput(attrs={
                    "class": "form-control",
                    "min": "0",
                    "max": str(maximum),
                    "step": "1",
                }),
            )
            self.fields[f"disposition_{item.pk}"] = forms.ChoiceField(
                label=f"Disposition for {item.item_name}",
                choices=OrderReturnItem.Disposition.choices,
                widget=forms.Select(attrs={"class": "form-select"}),
                required=False,
                initial=None,
            )

    def clean(self):
        cleaned_data = super().clean()
        selected = False
        for item in self.order_items:
            quantity = cleaned_data.get(f"quantity_{item.pk}") or Decimal("0")
            disposition = cleaned_data.get(f"disposition_{item.pk}")
            if quantity > 0:
                selected = True
                if not disposition:
                    self.add_error(
                        f"disposition_{item.pk}",
                        "Choose Return to stock or Waste.",
                    )
        if not selected:
            raise ValidationError("Select a quantity for at least one item.")
        if bool(cleaned_data.get("manager_username")) != bool(
            cleaned_data.get("manager_pin")
        ):
            self.add_error(
                "manager_pin",
                "Enter both the manager username and PIN.",
            )
        return cleaned_data


class RestaurantOrderItemUpdateForm(forms.Form):
    quantity = forms.DecimalField(
        label="Quantity",
        max_digits=18,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={
            "class": "form-control form-control-lg",
            "min": "0.01",
            "step": "0.01",
        }),
    )
    notes = forms.CharField(
        label="Item notes",
        max_length=2000,
        required=False,
        validators=[validate_english_arabic_text],
        widget=forms.Textarea(attrs={
            "class": "form-control",
            "rows": 2,
        }),
    )

    def __init__(self, *args, **kwargs):
        order_item = kwargs.pop("order_item")
        super().__init__(*args, **kwargs)
        self.order_item = order_item
        self.fields["quantity"].initial = order_item.quantity
        self.fields["notes"].initial = order_item.notes

class RestaurantOrderItemCompForm(forms.Form):
    reason = forms.CharField(
        label="Comp reason",
        max_length=200,
        validators=[validate_english_arabic_text],
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "placeholder": "Required",
        }),
    )
    manager_username = forms.CharField(
        label="Manager username",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "autocomplete": "off",
        }),
    )
    manager_pin = forms.CharField(
        label="Manager PIN",
        max_length=8,
        required=False,
        widget=forms.PasswordInput(attrs={
            "class": "form-control",
            "inputmode": "numeric",
            "autocomplete": "off",
        }),
    )


class RestaurantPaymentForm(forms.Form):
    payment_type = forms.ChoiceField(label="Payment method")
    received_amount = forms.DecimalField(
        label="Amount received",
        max_digits=18,
        decimal_places=2,
        min_value=Decimal("0"),
        required=False,
    )
    check_id = forms.ChoiceField(
        label="Split check",
        required=False,
    )
    tenders_json = forms.JSONField(
        required=False,
        widget=forms.HiddenInput(attrs={"id": "payment-tenders"}),
    )

    def __init__(self, *args, **kwargs):
        setting = kwargs.pop("setting", None)
        checks = kwargs.pop("checks", None)
        super().__init__(*args, **kwargs)
        allowed_methods = set(setting.payment_methods or []) if setting else {
            method for method, _ in PAYMENT_METHOD_CHOICES
        }
        self.fields["payment_type"].choices = [
            choice for choice in PAYMENT_METHOD_CHOICES
            if choice[0] in allowed_methods
        ]
        if checks is not None and not checks:
            self.fields.pop("check_id")
        elif checks is not None:
            self.fields["check_id"].choices = [
                (str(check.pk), f"{check.label} · {check.amount_due:.2f}")
                for check in checks
            ]
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control tb-form-control"
        self.fields["payment_type"].widget.attrs["class"] = (
            "form-select tb-select"
        )


class RestaurantSplitBillForm(forms.Form):
    split_method = forms.ChoiceField(
        label="Split method",
        choices=RestaurantCheck.SplitMethod.choices,
        initial=RestaurantCheck.SplitMethod.EQUAL,
    )
    check_count = forms.IntegerField(
        label="Number of checks",
        min_value=2,
        max_value=20,
        initial=2,
    )
    percentages_json = forms.JSONField(required=False)
    item_assignments_json = forms.JSONField(required=False)

    def clean(self):
        cleaned_data = super().clean()
        split_method = cleaned_data.get("split_method")
        count = cleaned_data.get("check_count")
        percentages = cleaned_data.get("percentages_json")
        assignments = cleaned_data.get("item_assignments_json")
        if split_method == RestaurantCheck.SplitMethod.PERCENTAGE:
            if not isinstance(percentages, list) or (
                count is not None and len(percentages) != count
            ):
                self.add_error(
                    "percentages_json",
                    "Enter a percentage for every check.",
                )
        if split_method == RestaurantCheck.SplitMethod.ITEMS:
            if not isinstance(assignments, dict):
                self.add_error(
                    "item_assignments_json",
                    "Assign every order item to a check.",
                )
        return cleaned_data


class MajorCategoryForm(forms.ModelForm):
    class Meta:
        model = MajorCategory
        fields = ("name", "is_active")
        widgets = {
            "name": forms.TextInput(attrs={"autofocus": True}),
        }


class FamilyCategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ("major_category", "name_ar", "display_order", "is_active")
        labels = {
            "major_category": "Major category",
            "name_ar": "Family category",
            "display_order": "Display order",
            "is_active": "Active",
        }
        widgets = {
            "name_ar": forms.TextInput(attrs={"autofocus": True}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        major_categories = MajorCategory.objects.filter(
            is_active=True,
        )
        if self.instance.pk and self.instance.major_category_id:
            major_categories |= MajorCategory.objects.filter(
                pk=self.instance.major_category_id,
            )
        self.fields["major_category"].queryset = major_categories
        self.fields["major_category"].required = True


TRACKING_RECIPE_ERROR = (
    "Add at least one recipe ingredient before tracking inventory."
)


class RecipeTrackingModelFormMixin:
    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("tracks_inventory") and (
            self.instance._state.adding
            or not self.instance.recipe_ingredients.exists()
        ):
            self.add_error("tracks_inventory", TRACKING_RECIPE_ERROR)
        return cleaned_data


class RestaurantMenuProductForm(forms.Form):
    product_code = forms.CharField(
        label="Product code",
        max_length=50,
        required=False,
        help_text="Leave blank to generate a product code automatically.",
    )
    name = forms.CharField(
        label="Product name",
        max_length=200,
        validators=[validate_english_arabic_text],
        widget=forms.TextInput(attrs={"autofocus": True}),
    )
    category = forms.ModelChoiceField(
        label="Family category",
        queryset=Category.objects.none(),
    )
    selling_price = forms.DecimalField(
        label="Selling price",
        min_value=0,
        max_digits=18,
        decimal_places=2,
    )
    modifier_groups = forms.ModelMultipleChoiceField(
        label="Modifier groups",
        queryset=MenuModifierGroup.objects.none(),
        required=False,
    )
    tracks_inventory = forms.BooleanField(
        label="Track inventory",
        required=False,
        initial=False,
        help_text="Add at least one recipe ingredient before enabling tracking.",
    )
    is_available = forms.BooleanField(label="Available", required=False, initial=True)
    display_order = forms.IntegerField(label="Display order", min_value=0, initial=0)

    def __init__(self, *args, **kwargs):
        company = kwargs.pop("company", None)
        branch = kwargs.pop("branch", None)
        inventory_enabled = kwargs.pop("inventory_enabled", True)
        allow_printer_assignment = kwargs.pop(
            "allow_printer_assignment",
            False,
        )
        super().__init__(*args, **kwargs)
        self.company = company
        if not inventory_enabled:
            self.fields.pop("tracks_inventory")
        self.fields["category"].queryset = (
            Category.objects
            .filter(
                company=company,
                is_active=True,
                major_category__is_active=True,
                major_category__company=company,
            )
            .select_related("major_category")
        )
        self.fields["modifier_groups"].queryset = MenuModifierGroup.objects.filter(
            company=company,
            is_active=True,
        )
        if allow_printer_assignment:
            self.fields["kitchen_printers"] = forms.ModelMultipleChoiceField(
                label="Kitchen printers",
                queryset=RestaurantDevice.objects.none(),
                required=False,
                help_text=(
                    "Route this item to one or more kitchen printers. "
                    "Items without a printer assignment will not be sent automatically."
                ),
                widget=forms.CheckboxSelectMultiple(
                    attrs={"class": "form-check-input"},
                ),
            )
            if branch is not None:
                self.fields["kitchen_printers"].queryset = (
                    RestaurantDevice.objects.filter(
                        branch=branch,
                        device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
                        is_active=True,
                    ).order_by("name")
                )

    def clean_product_code(self):
        product_code = self.cleaned_data["product_code"].strip()
        if product_code and Product.objects.filter(
            company=self.company,
            product_code__iexact=product_code,
        ).exists():
            raise ValidationError(
                "This product code is already in use. Enter a unique code or leave it blank for automatic generation."
            )
        return product_code

    def clean_tracks_inventory(self):
        tracks_inventory = self.cleaned_data["tracks_inventory"]
        if tracks_inventory:
            raise ValidationError(TRACKING_RECIPE_ERROR)
        return tracks_inventory


class RestaurantMenuProductImportForm(forms.Form):
    file = forms.FileField(
        label="Excel workbook",
        help_text="Upload the completed .xlsx template. Maximum file size is 5 MB.",
        widget=forms.ClearableFileInput(attrs={"class": "form-control"}),
    )

    def clean_file(self):
        uploaded_file = self.cleaned_data["file"]
        if not uploaded_file.name.lower().endswith(".xlsx"):
            raise ValidationError("Upload an Excel .xlsx file.")
        if uploaded_file.size > 5 * 1024 * 1024:
            raise ValidationError("The Excel file must not exceed 5 MB.")
        return uploaded_file


class RestaurantMenuItemForm(RecipeTrackingModelFormMixin, forms.ModelForm):
    product = ProductChoiceField(
        label="Menu item product",
        queryset=Product.objects.none(),
    )

    class Meta:
        model = RestaurantMenuItem
        fields = (
            "category",
            "product",
            "modifier_groups",
            "tracks_inventory",
            "is_available",
            "display_order",
        )
        labels = {
            "tracks_inventory": "Track inventory",
        }
        help_texts = {
            "tracks_inventory": (
                "Add at least one recipe ingredient before enabling tracking."
            ),
        }

    def __init__(self, *args, **kwargs):
        branch = kwargs.pop("branch", None)
        inventory_enabled = kwargs.pop("inventory_enabled", True)
        allow_printer_assignment = kwargs.pop(
            "allow_printer_assignment",
            False,
        )
        super().__init__(*args, **kwargs)
        if not inventory_enabled:
            self.fields.pop("tracks_inventory")
        self.fields["product"].queryset = Product.objects.filter(
            is_active=True,
            is_stock_item=False,
            restaurant_menu_item__isnull=True,
        ).select_related("category__major_category")
        self.fields["category"].queryset = Category.objects.filter(
            is_active=True,
            major_category__isnull=False,
        ).select_related("major_category")
        self.fields["modifier_groups"].queryset = MenuModifierGroup.objects.filter(
            is_active=True,
        )
        if allow_printer_assignment:
            self.fields["kitchen_printers"] = forms.ModelMultipleChoiceField(
                label="Kitchen printers",
                queryset=RestaurantDevice.objects.none(),
                required=False,
                help_text=(
                    "Route this item to one or more kitchen printers. "
                    "Items without a printer assignment will not be sent automatically."
                ),
                widget=forms.CheckboxSelectMultiple(
                    attrs={"class": "form-check-input"},
                ),
            )
            if branch is not None:
                self.fields["kitchen_printers"].queryset = (
                    RestaurantDevice.objects.filter(
                        branch=branch,
                        device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
                        is_active=True,
                    ).order_by("name")
                )


class RestaurantMenuItemUpdateForm(
    RecipeTrackingModelFormMixin,
    forms.ModelForm,
):
    selling_price = forms.DecimalField(
        label="Selling price",
        min_value=0,
        max_digits=18,
        decimal_places=2,
    )

    class Meta:
        model = RestaurantMenuItem
        fields = (
            "category",
            "modifier_groups",
            "tracks_inventory",
            "is_available",
            "display_order",
        )
        labels = {
            "tracks_inventory": "Track inventory",
        }
        help_texts = {
            "tracks_inventory": (
                "Add at least one recipe ingredient before enabling tracking."
            ),
        }

    def __init__(self, *args, **kwargs):
        branch = kwargs.pop("branch", None)
        inventory_enabled = kwargs.pop("inventory_enabled", True)
        allow_printer_assignment = kwargs.pop(
            "allow_printer_assignment",
            False,
        )
        super().__init__(*args, **kwargs)
        if not inventory_enabled:
            self.fields.pop("tracks_inventory")
        categories = Category.objects.filter(
            is_active=True,
            major_category__is_active=True,
        )
        if self.instance.pk:
            categories |= Category.objects.filter(pk=self.instance.category_id)
        self.fields["category"].queryset = categories.select_related(
            "major_category",
        )
        groups = MenuModifierGroup.objects.filter(is_active=True)
        if self.instance.pk:
            groups |= self.instance.modifier_groups.all()
        self.fields["modifier_groups"].queryset = groups
        if allow_printer_assignment:
            printers = RestaurantDevice.objects.filter(
                branch=branch,
                device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
                is_active=True,
            )
            if self.instance.pk:
                assigned_printer_ids = self.instance.printer_assignments.filter(
                    branch=branch,
                ).values_list("printer_id", flat=True)
                printers |= RestaurantDevice.objects.filter(
                    pk__in=assigned_printer_ids,
                )
            self.fields["kitchen_printers"] = forms.ModelMultipleChoiceField(
                label="Kitchen printers",
                queryset=printers.order_by("name").distinct(),
                required=False,
                help_text=(
                    "Select every kitchen printer that should receive this item."
                ),
                widget=forms.CheckboxSelectMultiple(
                    attrs={"class": "form-check-input"},
                ),
            )
            if self.instance.pk:
                self.fields["kitchen_printers"].initial = (
                    RestaurantDevice.objects.filter(
                        pk__in=self.instance.printer_assignments.filter(
                            branch=branch,
                        ).values_list("printer_id", flat=True),
                    )
                )


class RestaurantMenuItemAdminForm(
    RecipeTrackingModelFormMixin,
    forms.ModelForm,
):
    class Meta:
        model = RestaurantMenuItem
        exclude = ("show_on_customer_menu",)


class RestaurantDeviceForm(forms.ModelForm):
    class Meta:
        model = RestaurantDevice
        fields = (
            "name",
            "device_type",
            "ip_address",
            "printer_port",
            "function_description",
            "is_active",
        )
        help_texts = {
            "printer_port": (
                "Raw ESC/POS TCP port used for automatic kitchen printing "
                "(commonly 9100)."
            ),
        }
        widgets = {
            "function_description": forms.TextInput(),
        }

    def __init__(self, *args, **kwargs):
        self.branch = kwargs.pop("branch", None)
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"
        self.fields["printer_port"].required = False
        self.fields["device_type"].widget.attrs["class"] = "form-select"
        self.fields["is_active"].widget.attrs["class"] = "form-check-input"

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        duplicates = RestaurantDevice.objects.filter(
            branch=self.branch,
            name__iexact=name,
        )
        if self.instance.pk:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise ValidationError("A device with this name already exists in this branch.")
        return name

    def clean_ip_address(self):
        ip_address = self.cleaned_data["ip_address"]
        duplicates = RestaurantDevice.objects.filter(
            branch=self.branch,
            ip_address=ip_address,
        )
        if self.instance.pk:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise ValidationError("This IP address is already registered in this branch.")
        return ip_address

    def clean_device_type(self):
        device_type = self.cleaned_data["device_type"]
        if (
            self.instance.pk
            and self.instance.device_type
            == RestaurantDevice.DeviceType.KITCHEN_PRINTER
            and device_type != RestaurantDevice.DeviceType.KITCHEN_PRINTER
            and (
                self.instance.menu_item_printer_assignments.exists()
                or self.instance.kitchen_ticket_routes.exists()
            )
        ):
            raise ValidationError(
                "A kitchen printer already used for menu or ticket routing cannot be changed to another device type."
            )
        return device_type


class MenuModifierGroupForm(forms.ModelForm):
    class Meta:
        model = MenuModifierGroup
        fields = ("name", "minimum_selections", "maximum_selections", "is_active")

    def clean(self):
        cleaned_data = super().clean()
        minimum = cleaned_data.get("minimum_selections")
        maximum = cleaned_data.get("maximum_selections")
        if minimum is not None and maximum is not None and maximum < minimum:
            self.add_error(
                "maximum_selections",
                "Maximum selections cannot be less than minimum selections.",
            )
        return cleaned_data


class MenuModifierOptionForm(forms.ModelForm):
    class Meta:
        model = MenuModifierOption
        fields = ("group", "name", "price_delta", "is_active")

    def __init__(self, *args, **kwargs):
        company = kwargs.pop("company", None)
        super().__init__(*args, **kwargs)
        groups = MenuModifierGroup.objects.filter(is_active=True)
        if company is not None:
            groups = groups.filter(company=company)
        if self.instance.pk and self.instance.group_id:
            groups = groups.filter(
                Q(is_active=True) | Q(pk=self.instance.group_id),
            )
        self.fields["group"].queryset = groups


class RestaurantComboForm(forms.ModelForm):
    class Meta:
        model = RestaurantCombo
        fields = ("name", "items", "price", "is_active")
        labels = {
            "name": "Combo name",
            "items": "Menu items",
            "price": "Combo price",
            "is_active": "Active",
        }
        widgets = {
            "name": forms.TextInput(attrs={"autofocus": True}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["items"].queryset = (
            RestaurantMenuItem.objects
            .filter(
                is_available=True,
                product__is_active=True,
                category__is_active=True,
            )
            .select_related("product", "category")
        )
        self.fields["items"].help_text = "Select at least two menu items."
        self.fields["items"].widget = forms.CheckboxSelectMultiple()

    def clean_items(self):
        items = self.cleaned_data["items"]
        if items.count() < 2:
            raise forms.ValidationError("A combo must contain at least two menu items.")
        return items


class RecipeIngredientForm(forms.ModelForm):
    ingredient = ProductChoiceField(
        queryset=Product.objects.none(),
    )

    class Meta:
        model = RecipeIngredient
        fields = ("ingredient", "quantity")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["ingredient"].queryset = Product.objects.filter(
            is_active=True,
            is_stock_item=True,
            restaurant_menu_item__isnull=True,
        ).select_related("category__major_category")


class RestaurantTableForm(forms.ModelForm):
    class Meta:
        model = RestaurantTable
        fields = ("name", "capacity")


class RestaurantTableSectionForm(forms.ModelForm):
    number_of_tables = forms.IntegerField(
        label="Number of Tables",
        min_value=1,
        max_value=500,
        initial=1,
        help_text="Create between 1 and 500 numbered tables in this section.",
    )

    class Meta:
        model = RestaurantTableSection
        fields = ("name",)


class RestaurantTableSectionNameForm(forms.ModelForm):
    class Meta:
        model = RestaurantTableSection
        fields = ("name",)
