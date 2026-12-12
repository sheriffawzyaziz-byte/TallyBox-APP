from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction

from tenancy.context import get_active_branch, has_active_branch_context
from tenancy.models import Branch
from .models import (
    PAYMENT_METHOD_CHOICES,
    SystemSetting,
)


class SystemSettingForm(forms.ModelForm):
    return_window_minutes = forms.IntegerField(
        required=False,
        min_value=1,
        max_value=1440,
        initial=60,
        label="Max return time",
        error_messages={
            "min_value": "Enter a whole number from 1 to 1440 minutes.",
            "max_value": "Enter a whole number from 1 to 1440 minutes.",
            "invalid": "Enter a whole number from 1 to 1440 minutes.",
        },
    )
    payment_methods = forms.MultipleChoiceField(
        choices=PAYMENT_METHOD_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        label="Payment methods",
        help_text="Select at least one payment method.",
    )

    class Meta:
        model = SystemSetting
        fields = [
            "brand_name",
            "company_name",
            "address",
            "phone",
            "branch_name",
            "branch_reference",
            "currency",
            "vat_rate",
            "charge_rate",
            "minimum_profit_margin",
            "default_vat_enabled",
            "default_charge_enabled",
            "default_language",
            "enable_self_ordering",
            "payment_methods",
            "print_language",
            "receipt_header",
            "receipt_footer",
            "invoice_title",
            "logo",
            "inactive_users_logout_minutes",
            "limited_return_period",
            "limited_return_period_unit",
            "return_window_minutes",
            "auto_end_of_day",
            "auto_end_of_day_time",
            "inventory_enabled",
        ]

        labels = {
            "brand_name": "Brand Name",
            "company_name": "Business Name",
            "address": "Address",
            "phone": "Phone",
            "branch_name": "Branch Name",
            "branch_reference": "Branch Reference",
            "currency": "Currency",
            "vat_rate": "VAT %",
            "charge_rate": "Charge %",
            "minimum_profit_margin": "Minimum profit margin %",
            "default_vat_enabled": "Enable VAT for all sales",
            "default_charge_enabled": "Enable Charge for all sales",
            "default_language": "Interface Language",
            "enable_self_ordering": "Enable self-ordering",
            "print_language": "Print Language",
            "receipt_header": "Receipt Header",
            "receipt_footer": "Receipt Footer",
            "invoice_title": "Invoice Title",
            "logo": "Business Logo",
            "inactive_users_logout_minutes": "Inactive Users Logout (Minutes)",
            "limited_return_period": "Limited Return Period",
            "limited_return_period_unit": "Return Period Unit",
            "return_window_minutes": "Max return time",
            "auto_end_of_day": "Auto End of Day",
            "auto_end_of_day_time": "Auto End of Day Time (24-hour)",
        }

        help_texts = {
            "logo": "Upload a logo image or select the clear option to remove it.",
            "default_vat_enabled": "Applies to all new sales and restaurant orders for this company.",
            "default_charge_enabled": "Applies to all new sales; for restaurant orders, applies only to Dine in.",
            "enable_self_ordering": "Allow customers to submit orders from their QR menu. When disabled, the menu remains view-only.",
            "inactive_users_logout_minutes": "Enter 0 to disable automatic logout.",
            "limited_return_period": "Enter 0 to allow returns without a time limit.",
            "return_window_minutes": "Returns are allowed within this many minutes of payment; late returns need manager approval.",
            "auto_end_of_day_time": "Closing is checked on each request after this time and waits for tills to close and pending invoices to be settled.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["inventory_enabled"].label = (
            "Enable inventory management"
        )
        self.fields["inventory_enabled"].help_text = (
            "Enable inventory, purchases, supplier management, and stock reports for this company."
        )
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.CheckboxInput):
                widget.attrs["class"] = "form-check-input"
            elif isinstance(widget, forms.CheckboxSelectMultiple):
                widget.attrs["class"] = "settings-payment-method-options"
            elif isinstance(widget, forms.Select):
                widget.attrs["class"] = "form-select"
            else:
                widget.attrs["class"] = "form-control"
        if not self.is_bound and self.instance and self.instance.pk:
            self.fields["payment_methods"].initial = (
                self.instance.payment_methods
            )
        self.fields["receipt_header"].widget.attrs.update(rows=3)
        self.fields["receipt_footer"].widget.attrs.update(rows=3)
        self.fields["inactive_users_logout_minutes"].widget.attrs.update(
            min=0,
        )
        self.fields["limited_return_period"].widget.attrs.update(min=0)
        self.fields["return_window_minutes"].widget.attrs.update(
            type="number",
            min=1,
            max=1440,
            step=1,
        )
        self.fields["auto_end_of_day_time"].widget.attrs.update(type="time")

    def clean(self):
        cleaned_data = super().clean()
        if (
            cleaned_data.get("auto_end_of_day")
            and not cleaned_data.get("auto_end_of_day_time")
        ):
            self.add_error(
                "auto_end_of_day_time",
                "Enter the automatic end-of-day time in 24-hour format.",
            )
        return cleaned_data

    def clean_payment_methods(self):
        methods = self.cleaned_data["payment_methods"]
        if not methods:
            raise forms.ValidationError("Select at least one payment method.")
        return methods

    def clean_return_window_minutes(self):
        value = self.cleaned_data.get("return_window_minutes")
        if value is None and "return_window_minutes" not in self.data:
            return (
                self.instance.return_window_minutes
                if self.instance and self.instance.pk
                else 60
            )
        if value is None:
            raise forms.ValidationError(
                "Enter a whole number from 1 to 1440 minutes."
            )
        return value

    def clean_branch_reference(self):
        code = self.cleaned_data["branch_reference"].strip()
        if has_active_branch_context():
            branch = get_active_branch()
            if branch is None:
                raise forms.ValidationError("Select an active branch.")
            if Branch.objects.filter(
                company_id=branch.company_id,
                code=code,
            ).exclude(pk=branch.pk).exists():
                raise forms.ValidationError(
                    "This branch reference is already used in the company."
                )
        return code

    def save(self, commit=True):
        setting = super().save(commit=False)
        setting.payment_methods = self.cleaned_data["payment_methods"]
        if not commit:
            return setting

        with transaction.atomic():
            if has_active_branch_context():
                branch = get_active_branch()
                if branch is None:
                    raise ValidationError("Select an active branch.")
                branch.name = setting.branch_name
                branch.code = setting.branch_reference
                branch.save(update_fields=("name", "code"))
                company = branch.company
                company.name = setting.company_name
                company.save(update_fields=("name",))
            setting.save()
            self.save_m2m()
            if has_active_branch_context():
                from finance.models import OpenOfDay, TillSession

                OpenOfDay.objects.filter(
                    branch=branch,
                ).exclude(
                    status="CLOSED",
                ).update(
                    branch_name=branch.name,
                    branch_reference=branch.code,
                )
                TillSession.objects.filter(
                    branch=branch,
                    status="OPEN",
                ).update(
                    branch_name=branch.name,
                    branch_reference=branch.code,
                )
        return setting