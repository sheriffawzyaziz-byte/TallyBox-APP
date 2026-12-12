from django import forms

from .models import Party


class PartyForm(forms.ModelForm):
    PARTY_TYPE_CHOICES = (
        ("", "---------"),
        ("CUSTOMER", "Customer"),
        ("SUPPLIER", "Supplier"),
    )

    class Meta:

        model = Party

        fields = [

            "party_type",

            "name",

            "mobile",

            "address",

            "notes",

            "is_active",
        ]

        labels = {
            "party_type": "Party Type",
            "name": "Name",
            "mobile": "Mobile",
            "address": "Address",
            "notes": "Notes",
            "is_active": "Active",
        }

        widgets = {

            "party_type": forms.Select(
                attrs={
                    "class": "form-select"
                }
            ),

            "name": forms.TextInput(
                attrs={
                    "class": "form-control"
                }
            ),

            "mobile": forms.TextInput(
                attrs={
                    "class": "form-control"
                }
            ),

            "address": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3
                }
            ),

            "notes": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        fixed_party_type = kwargs.pop("party_type", None)
        super().__init__(*args, **kwargs)
        self.fields["party_type"].choices = self.PARTY_TYPE_CHOICES
        if fixed_party_type is not None:
            if fixed_party_type not in {"CUSTOMER", "SUPPLIER"}:
                raise ValueError("Unsupported party type.")
            label = dict(self.PARTY_TYPE_CHOICES)[fixed_party_type]
            self.fields["party_type"].choices = ((fixed_party_type, label),)
            self.fields["party_type"].initial = fixed_party_type
            self.fields["party_type"].disabled = True