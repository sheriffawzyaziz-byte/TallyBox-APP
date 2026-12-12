from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from .models import CashBox, TillSession


class CashBoxForm(forms.ModelForm):
    class Meta:
        model = CashBox
        fields = ("name",)
        labels = {"name": "Cash box name"}
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
        }


class TillAmountForm(forms.Form):
    opening_amount = forms.DecimalField(
        min_value=0,
        max_digits=18,
        decimal_places=2,
        initial=Decimal("0.00"),
        label=_("Opening Cash"),
    )


class TillOperationForm(forms.Form):
    operation_type = forms.ChoiceField(
        choices=(
            ("PAY_IN", "Pay-in"),
            ("PAY_OUT", "Pay-out"),
            ("CASH_DROP", "Cash Drop"),
            ("DRAWER_OPEN", "Open Cash Drawer"),
        ),
        label="Operation Type",
    )
    amount = forms.DecimalField(
        required=False,
        min_value=Decimal("0.01"),
        max_digits=18,
        decimal_places=2,
        label="Amount",
    )
    notes = forms.CharField(
        required=False,
        strip=True,
        widget=forms.Textarea(attrs={"rows": 2}),
        label="Reason",
    )

    def clean(self):
        cleaned_data = super().clean()
        operation_type = cleaned_data.get("operation_type")
        amount = cleaned_data.get("amount")
        if operation_type == "DRAWER_OPEN":
            cleaned_data["amount"] = None
        elif amount is None:
            self.add_error("amount", "Enter a valid amount for this operation.")
        if operation_type in {"PAY_IN", "PAY_OUT", "CASH_DROP"}:
            if not cleaned_data.get("notes"):
                self.add_error("notes", "A reason is required.")
        return cleaned_data


class TillCloseForm(forms.Form):
    closing_amount = forms.DecimalField(
        min_value=0,
        max_digits=18,
        decimal_places=2,
        label="Actual Cash at Close",
        error_messages={
            "invalid": _("Enter a valid, non-negative cash amount."),
            "min_value": _("Enter a valid, non-negative cash amount."),
        },
        widget=forms.NumberInput(
            attrs={
                "min": "0",
                "step": "0.01",
            },
        ),
    )


class EndOfDayCloseForm(forms.Form):
    confirm_end_of_day = forms.BooleanField(
        required=True,
        label="I confirm closing all branch tills and ending the business day.",
    )
    zero_till_manager_override = forms.BooleanField(
        required=False,
        label="Confirm manager override to close a day with no tills",
    )
    zero_till_override_reason = forms.CharField(
        required=False,
        max_length=500,
        strip=True,
        widget=forms.Textarea(attrs={"rows": 3}),
        label="Reason for closing a day with no tills",
    )

    def __init__(self, *args, sessions, has_till_activity, **kwargs):
        super().__init__(*args, **kwargs)
        self.sessions = list(sessions)
        self.has_till_activity = has_till_activity

    def clean(self):
        cleaned_data = super().clean()
        if not self.has_till_activity:
            if not cleaned_data.get("zero_till_manager_override"):
                self.add_error(
                    "zero_till_manager_override",
                    "Manager approval is required to close a day with no tills.",
                )
            if not cleaned_data.get("zero_till_override_reason"):
                self.add_error(
                    "zero_till_override_reason",
                    "Enter a reason for closing a day with no tills.",
                )
        return cleaned_data


class TillTransferForm(forms.Form):
    order_id = forms.IntegerField(widget=forms.HiddenInput)
    target_till = forms.ModelChoiceField(
        queryset=TillSession.objects.none(),
        label="Transfer to cashier",
    )

    def __init__(self, *args, target_tills, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["target_till"].queryset = target_tills
