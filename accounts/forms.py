from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from core.validators import validate_english_arabic_text
from .authorities import AUTHORITY_CHOICES
from .models import CashierLoginPIN, Permission, Role, RolePermission, UserRole
from tenancy.context import get_active_branch, has_active_branch_context
from tenancy.models import BranchMembership
from restaurant.models import RestaurantVoidApprovalPIN
from .cashier_auth import (
    has_cashier_pin_eligibility_anywhere,
    roles_allow_cashier_pin,
    set_cashier_login_pin,
    validate_cashier_login_pin_available,
)


class EnglishRoleModelChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        known_names = {
            "casher": "Cashier",
            "cashier": "Cashier",
            "owner": "Owner",
            "accountant": "Accountant",
            "manager": "Manager",
            "admin": "Admin",
        }
        return known_names.get(obj.code, obj.display_name_en)


CONFLICTING_AUTHORITY_PAIRS = (
    ("inventory.create_purchases", "inventory.post_purchases"),
    ("inventory.count_stocktakes", "inventory.approve_stocktake"),
)


def conflicting_authorities(codes):
    selected = set(codes)
    return [
        pair
        for pair in CONFLICTING_AUTHORITY_PAIRS
        if pair[0] in selected and pair[1] in selected
    ]


class CashierPINLoginForm(forms.Form):
    pin = forms.RegexField(
        regex=r"^\d{6}$",
        label=_("Personal PIN"),
        widget=forms.PasswordInput(attrs={
            "class": "tb-pin-code",
            "inputmode": "none",
            "autocomplete": "off",
            "maxlength": "6",
            "pattern": r"\d{6}",
            "autofocus": True,
        }),
    )


class RoleCreateForm(forms.Form):
    name = forms.CharField(
        max_length=100,
        label=_("Name"),
        widget=forms.TextInput(attrs={"class": "form-control", "autofocus": True}),
    )
    permissions = forms.MultipleChoiceField(
        required=False,
        choices=AUTHORITY_CHOICES,
        widget=forms.MultipleHiddenInput,
    )

    def __init__(self, *args, role=None, allowed_codes=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.role = role
        active_codes = Permission.objects.filter(is_active=True)
        if role is None:
            available_codes = set(active_codes.values_list("code", flat=True))
        else:
            assigned_codes = role.rolepermission_set.values_list(
                "permission__code",
                flat=True,
            )
            available_codes = set(
                Permission.objects.filter(
                    Q(is_active=True)
                    | Q(code__in=assigned_codes)
                ).values_list("code", flat=True)
            )
        self.fields["permissions"].choices = [
            choice
            for choice in AUTHORITY_CHOICES
            if choice[0] in available_codes
            and (allowed_codes is None or choice[0] in allowed_codes)
        ]
        if role is not None and not self.is_bound:
            self.fields["name"].initial = role.display_name_en
            self.fields["permissions"].initial = list(
                role.rolepermission_set.values_list(
                    "permission__code",
                    flat=True,
                )
            )

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if not name:
            raise forms.ValidationError("Enter a role name.")
        try:
            validate_english_arabic_text(name)
        except ValidationError as error:
            raise forms.ValidationError(error.messages[0]) from error
        existing_roles = Role.objects.filter(name_ar__iexact=name)
        if self.role is not None:
            existing_roles = existing_roles.exclude(pk=self.role.pk)
        if existing_roles.exists():
            raise forms.ValidationError("A role with this name already exists.")
        return name

    def clean_permissions(self):
        codes = self.cleaned_data["permissions"]
        conflicts = conflicting_authorities(codes)
        if conflicts:
            raise forms.ValidationError(
                "A role cannot combine creating and posting purchases, "
                "or counting and approving stocktakes."
            )
        return codes


class UserCreateForm(UserCreationForm):
    cashier_login_pin = forms.RegexField(
        regex=r"^\d{6}$",
        required=False,
        label=_("Cashier login PIN"),
        help_text=_("Optional 6-digit PIN for an eligible cashier to sign in at POS."),
        widget=forms.PasswordInput(attrs={
            "class": "form-control",
            "inputmode": "numeric",
            "autocomplete": "new-password",
        }),
    )
    void_approval_pin = forms.RegexField(
        regex=r"^\d{4,8}$",
        required=False,
        label=_("Void approval PIN"),
        help_text=_("Optional 4-8 digit PIN for approving sent-item voids."),
        widget=forms.PasswordInput(attrs={
            "class": "form-control",
            "inputmode": "numeric",
            "autocomplete": "new-password",
        }),
    )
    roles = EnglishRoleModelChoiceField(
        queryset=Role.objects.none(),
        required=True,
        label=_("Roles"),
        widget=forms.CheckboxSelectMultiple,
    )

    class Meta(UserCreationForm.Meta):
        model = get_user_model()
        fields = (get_user_model().USERNAME_FIELD,)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        username_field = get_user_model().USERNAME_FIELD
        self.fields[username_field].label = _("Name")
        self.fields[username_field].widget.attrs.update({
            "class": "form-control",
            "autofocus": True,
        })
        self.fields["password1"].label = _("Password")
        self.fields["password1"].widget.attrs["class"] = "form-control"
        self.fields["password2"].label = _("Confirm password")
        self.fields["password2"].widget.attrs["class"] = "form-control"
        self.fields["roles"].queryset = Role.objects.filter(
            is_active=True,
        ).order_by("name_ar", "pk")

    def clean_roles(self):
        roles = self.cleaned_data["roles"]
        codes = set(
            RolePermission.objects.filter(
                role__in=roles,
                permission__is_active=True,
            ).values_list("permission__code", flat=True)
        )
        if conflicting_authorities(codes):
            raise forms.ValidationError(
                "A user cannot combine creating and posting purchases, "
                "or counting and approving stocktakes."
            )
        return roles

    def clean(self):
        cleaned_data = super().clean()
        pin = cleaned_data.get("cashier_login_pin")
        roles = cleaned_data.get("roles")
        if pin and not roles_allow_cashier_pin(roles or ()):
            self.add_error(
                "cashier_login_pin",
                _("A cashier login PIN requires an eligible cashier role."),
            )
        elif pin:
            try:
                validate_cashier_login_pin_available(pin=pin)
            except ValidationError as error:
                self.add_error("cashier_login_pin", error)
        return cleaned_data

    def save(self, commit=True, *, updated_by=None):
        user = super().save(commit=commit)
        if commit:
            branch = (
                get_active_branch()
                if has_active_branch_context()
                else None
            )
            if branch is None:
                raise forms.ValidationError(
                    "A branch must be selected before assigning user roles."
                )
            BranchMembership.objects.get_or_create(
                user=user,
                branch=branch,
                defaults={"is_default": True},
            )
            UserRole.objects.bulk_create([
                UserRole(user=user, role=role, branch=branch)
                for role in self.cleaned_data["roles"]
            ])
            pin = self.cleaned_data.get("cashier_login_pin")
            if pin:
                set_cashier_login_pin(
                    user=user,
                    pin=pin,
                    updated_by=updated_by,
                )
            pin = self.cleaned_data.get("void_approval_pin")
            if pin:
                approval_pin = RestaurantVoidApprovalPIN(user=user)
                approval_pin.set_pin(pin)
                approval_pin.save()
        return user


class UserUpdateForm(forms.ModelForm):
    cashier_login_pin = forms.RegexField(
        regex=r"^\d{6}$",
        required=False,
        label=_("Cashier login PIN"),
        help_text=_("Leave blank to keep the current PIN. Enter 6 digits to set or change it."),
        widget=forms.PasswordInput(attrs={
            "class": "form-control",
            "inputmode": "numeric",
            "autocomplete": "new-password",
        }),
    )
    remove_cashier_login_pin = forms.BooleanField(
        required=False,
        label=_("Remove cashier login PIN"),
    )
    void_approval_pin = forms.RegexField(
        regex=r"^\d{4,8}$",
        required=False,
        label=_("Manager approval PIN"),
        help_text=_("Leave blank to keep the current PIN. Enter 4-8 digits to set or change it."),
        widget=forms.PasswordInput(attrs={
            "class": "form-control",
            "inputmode": "numeric",
            "autocomplete": "new-password",
        }),
    )
    roles = EnglishRoleModelChoiceField(
        queryset=Role.objects.none(),
        required=False,
        label=_("Roles"),
        widget=forms.CheckboxSelectMultiple,
    )

    class Meta:
        model = get_user_model()
        fields = (get_user_model().USERNAME_FIELD, "is_active")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        username_field = get_user_model().USERNAME_FIELD
        self.fields[username_field].label = _("Name")
        self.fields[username_field].widget.attrs["class"] = "form-control"
        self.fields["is_active"].label = _("Account active")
        branch = (
            get_active_branch()
            if has_active_branch_context()
            else None
        )
        assigned_role_ids = self.instance.role_assignments.filter(
            branch=branch,
        ).values("role_id")
        self.fields["roles"].queryset = (
            Role.objects
            .filter(Q(is_active=True) | Q(pk__in=assigned_role_ids))
            .distinct()
            .order_by("name_ar", "pk")
        )
        self.fields["roles"].initial = Role.objects.filter(
            user_assignments__user=self.instance,
            user_assignments__branch=branch,
        )

    def clean(self):
        cleaned_data = super().clean()
        if self.instance.is_superuser and not cleaned_data.get("is_active"):
            other_active_superusers = get_user_model().objects.filter(
                is_superuser=True,
                is_active=True,
            ).exclude(pk=self.instance.pk)
            if not other_active_superusers.exists():
                self.add_error(
                    "is_active",
                    "At least one active system administrator must remain.",
                )
        roles = cleaned_data.get("roles")
        if roles:
            codes = set(
                RolePermission.objects.filter(
                    role__in=roles,
                    permission__is_active=True,
                ).values_list("permission__code", flat=True)
            )
            if conflicting_authorities(codes):
                self.add_error(
                    "roles",
                    "A user cannot combine creating and posting purchases, "
                    "or counting and approving stocktakes.",
                )
        pin = cleaned_data.get("cashier_login_pin")
        remove_pin = cleaned_data.get("remove_cashier_login_pin")
        if pin and remove_pin:
            self.add_error(
                "remove_cashier_login_pin",
                _("Set a new PIN or remove the current PIN, not both."),
            )
        if pin and (
            self.instance.is_staff
            or self.instance.is_superuser
            or not roles_allow_cashier_pin(roles or ())
        ):
            self.add_error(
                "cashier_login_pin",
                _("A cashier login PIN requires an eligible cashier role."),
            )
        elif pin:
            try:
                validate_cashier_login_pin_available(
                    pin=pin,
                    user=self.instance,
                )
            except ValidationError as error:
                self.add_error("cashier_login_pin", error)
        return cleaned_data

    def save(self, commit=True, *, updated_by=None):
        user = super().save(commit=commit)
        if commit:
            branch = (
                get_active_branch()
                if has_active_branch_context()
                else None
            )
            if branch is None:
                raise forms.ValidationError(
                    "A branch must be selected before updating user roles."
                )
            UserRole.objects.filter(user=user, branch=branch).delete()
            UserRole.objects.bulk_create([
                UserRole(user=user, role=role, branch=branch)
                for role in self.cleaned_data["roles"]
            ])
            pin = self.cleaned_data.get("cashier_login_pin")
            if pin:
                set_cashier_login_pin(
                    user=user,
                    pin=pin,
                    updated_by=updated_by,
                )
            elif (
                self.cleaned_data.get("remove_cashier_login_pin")
                or not has_cashier_pin_eligibility_anywhere(user)
            ):
                CashierLoginPIN.objects.filter(user=user).delete()
            pin = self.cleaned_data.get("void_approval_pin")
            if pin:
                approval_pin, _ = RestaurantVoidApprovalPIN.objects.get_or_create(
                    user=user,
                    defaults={"pin_hash": ""},
                )
                approval_pin.set_pin(pin)
                approval_pin.failed_attempts = 0
                approval_pin.locked_until = None
                approval_pin.save(update_fields=(
                    "pin_hash",
                    "failed_attempts",
                    "locked_until",
                    "updated_at",
                ))
        return user
