from functools import wraps

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth import login
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.text import slugify
from django.utils.translation import gettext as _
from django.contrib import messages
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from .authorities import AUTHORITY_GROUPS
from .cashier_auth import (
    authenticate_cashier_pin,
    record_cashier_pin_failure,
)
from .forms import (
    CashierPINLoginForm,
    RoleCreateForm,
    UserCreateForm,
    UserUpdateForm,
)
from .models import CashierLoginPIN, Permission, Role, RolePermission
from .permissions import has_authority, require_authority
from inventory.features import inventory_enabled


def _branch_users(request):
    user_model = get_user_model()
    if request.branch is None:
        return user_model.objects.none()
    return user_model.objects.filter(
        branch_memberships__branch=request.branch,
        branch_memberships__is_active=True,
    ).distinct()


def _role_manager_required(view):
    @login_required
    @wraps(view)
    def protected_view(request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return protected_view


def _ensure_authorities():
    for group in AUTHORITY_GROUPS:
        for code, _, name_ar, _, _ in group["permissions"]:
            Permission.objects.get_or_create(
                code=code,
                defaults={
                    "name_ar": name_ar,
                    "module_name": group["name_en"],
                },
            )


def _authority_names_en():
    return {
        code: name_en
        for group in AUTHORITY_GROUPS
        for code, name_en, _, _, _ in group["permissions"]
    }


def _record_cashier_pin_change(request, user, *, enabled):
    from restaurant.services import RestaurantAuditService

    action = "cashier_pin_configured" if enabled else "cashier_pin_removed"
    RestaurantAuditService.record(
        action=action,
        entity_type="cashier_login",
        entity_id=user.pk,
        branch=getattr(request, "branch", None),
        actor=request.user,
        reason=(
            "Cashier login PIN configured."
            if enabled
            else "Cashier login PIN removed."
        ),
        ip_address=request.META.get("REMOTE_ADDR"),
        details={"cashier_user_id": user.pk, "enabled": enabled},
    )


def _role_code(name):
    base = slugify(name, allow_unicode=False)[:45] or "role"
    code = base
    suffix = 2
    while Role.objects.filter(code=code).exists():
        code = f"{base[:45 - len(str(suffix))]}-{suffix}"
        suffix += 1
    return code


def _role_form_groups(role=None, allowed_codes=None, branch=None, request=None):
    selected_codes = set()
    if role is not None:
        selected_codes = set(
            role.rolepermission_set.values_list("permission__code", flat=True)
        )
    available_codes = set(
        Permission.objects.filter(is_active=True).values_list("code", flat=True)
    ) | selected_codes
    if allowed_codes is not None:
        available_codes &= allowed_codes | selected_codes
    groups = [
        {
            **group,
            "permissions": [
                {
                    "code": code,
                    "name_en": name_en,
                    "name_ar": name_ar,
                    "description_en": description_en,
                    "description_ar": description_ar,
                }
                for (
                    code,
                    name_en,
                    name_ar,
                    description_en,
                    description_ar,
                ) in group["permissions"]
                if code in available_codes
            ],
        }
        for group in AUTHORITY_GROUPS
    ]
    if not inventory_enabled(branch, request=request):
        inventory_report_codes = {
            "reports.view_inventory",
            "reports.view_cost_adjustments",
        }
        groups = [
            {
                **group,
                "permissions": [
                    permission
                    for permission in group["permissions"]
                    if permission["code"] not in inventory_report_codes
                ],
            }
            for group in groups
            if group["key"] != "inventory"
        ]
    return groups


@require_authority("manage.create_roles")
def role_list(request):
    _ensure_authorities()
    roles = Role.objects.annotate(
        authority_count=Count("rolepermission"),
    ).order_by("name_ar", "pk")
    if not request.user.is_superuser:
        allowed_codes = set(
            request.user.role_assignments.filter(
                role__is_active=True,
                role__rolepermission__permission__is_active=True,
            ).values_list(
                "role__rolepermission__permission__code",
                flat=True,
            )
        )
        roles = [
            role
            for role in roles
            if set(
                role.rolepermission_set.filter(
                    permission__is_active=True,
                ).values_list("permission__code", flat=True)
            ).issubset(allowed_codes)
        ]
    return render(request, "accounts/role_list.html", {"roles": roles})


@require_authority("manage.create_roles")
def role_create(request):
    _ensure_authorities()
    allowed_codes = None
    if not request.user.is_superuser:
        allowed_codes = set(
            request.user.role_assignments.filter(
                role__is_active=True,
                role__rolepermission__permission__is_active=True,
            ).values_list(
                "role__rolepermission__permission__code",
                flat=True,
            )
        )
    form = RoleCreateForm(
        request.POST or None,
        allowed_codes=allowed_codes,
    )
    selected_codes = (
        set(request.POST.getlist("permissions"))
        if request.method == "POST"
        else set()
    )
    groups = _role_form_groups(
        allowed_codes=allowed_codes,
        branch=getattr(request, "branch", None),
        request=request,
    )

    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            role = Role.objects.create(
                code=_role_code(form.cleaned_data["name"]),
                name_ar=form.cleaned_data["name"],
            )
            permissions = Permission.objects.filter(
                code__in=form.cleaned_data["permissions"],
                is_active=True,
            )
            RolePermission.objects.bulk_create([
                RolePermission(role=role, permission=permission)
                for permission in permissions
            ])
        messages.success(request, "Role created successfully.")
        return redirect("role_list")

    return render(
        request,
        "accounts/role_create.html",
        {
            "form": form,
            "groups": groups,
            "selected_codes": selected_codes,
        },
    )


@require_authority("manage.create_roles")
def role_edit(request, role_id):
    _ensure_authorities()
    role = get_object_or_404(Role, pk=role_id)
    allowed_codes = None
    if not request.user.is_superuser:
        allowed_codes = set(
            request.user.role_assignments.filter(
                role__is_active=True,
                role__rolepermission__permission__is_active=True,
            ).values_list(
                "role__rolepermission__permission__code",
                flat=True,
            )
        )
        assigned_codes = set(
            role.rolepermission_set.filter(
                permission__is_active=True,
            ).values_list("permission__code", flat=True)
        )
        if not assigned_codes.issubset(allowed_codes):
            raise PermissionDenied
    form = RoleCreateForm(
        request.POST or None,
        role=role,
        allowed_codes=allowed_codes,
    )
    selected_codes = (
        set(request.POST.getlist("permissions"))
        if request.method == "POST"
        else set(
            role.rolepermission_set.values_list("permission__code", flat=True)
        )
    )
    groups = _role_form_groups(
        role,
        allowed_codes=allowed_codes,
        branch=getattr(request, "branch", None),
        request=request,
    )

    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            role.name_ar = form.cleaned_data["name"]
            role.save(update_fields=("name_ar",))
            RolePermission.objects.filter(role=role).delete()
            permissions = Permission.objects.filter(
                code__in=form.cleaned_data["permissions"],
            )
            RolePermission.objects.bulk_create([
                RolePermission(role=role, permission=permission)
                for permission in permissions
            ])
        messages.success(request, "Role and authorities updated.")
        return redirect("role_list")

    return render(
        request,
        "accounts/role_create.html",
        {
            "form": form,
            "groups": groups,
            "selected_codes": selected_codes,
            "editing": True,
            "role": role,
        },
    )


@require_authority("manage.create_users")
def user_list(request):
    user_model = get_user_model()
    users = (
        _branch_users(request)
        .prefetch_related("role_assignments__role")
        .order_by(user_model.USERNAME_FIELD)
    )
    return render(request, "accounts/user_list.html", {"users": users})


@require_authority("manage.create_users")
def user_create(request):
    form = UserCreateForm(request.POST or None)
    if not request.user.is_superuser:
        granted_codes = set(
            request.user.role_assignments.filter(
                role__is_active=True,
                role__rolepermission__permission__is_active=True,
            ).values_list(
                "role__rolepermission__permission__code",
                flat=True,
            )
        )
        eligible_roles = []
        for role in form.fields["roles"].queryset:
            role_codes = set(
                role.rolepermission_set.filter(
                    permission__is_active=True,
                ).values_list("permission__code", flat=True)
            )
            if role_codes.issubset(granted_codes):
                eligible_roles.append(role.pk)
        form.fields["roles"].queryset = form.fields["roles"].queryset.filter(
            pk__in=eligible_roles,
        )
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            user = form.save(updated_by=request.user)
            if form.cleaned_data.get("cashier_login_pin"):
                _record_cashier_pin_change(request, user, enabled=True)
        return redirect("user_list")

    return render(
        request,
        "accounts/user_create.html",
        {"form": form},
    )


@_role_manager_required
def user_edit(request, user_id):
    user = get_object_or_404(
        _branch_users(request).prefetch_related(
            "role_assignments__role__rolepermission_set__permission",
        ),
        pk=user_id,
    )
    form = UserUpdateForm(request.POST or None, instance=user)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            had_pin = CashierLoginPIN.objects.filter(user=user).exists()
            pin_supplied = bool(form.cleaned_data.get("cashier_login_pin"))
            form.save(updated_by=request.user)
            has_pin = CashierLoginPIN.objects.filter(user=user).exists()
            if pin_supplied or had_pin != has_pin:
                _record_cashier_pin_change(
                    request,
                    user,
                    enabled=has_pin,
                )
        messages.success(request, "User details and assigned roles updated.")
        return redirect("user_list")

    authority_names_en = _authority_names_en()
    for assignment in user.role_assignments.all():
        for role_permission in assignment.role.rolepermission_set.all():
            role_permission.permission.display_name_en = authority_names_en.get(
                role_permission.permission.code,
                role_permission.permission.code.replace(".", " ").replace("_", " ").title(),
            )

    return render(
        request,
        "accounts/user_edit.html",
        {"form": form, "managed_user": user},
    )


@_role_manager_required
def user_change_password(request, user_id):
    user = get_object_or_404(_branch_users(request), pk=user_id)
    form = SetPasswordForm(user, request.POST or None)
    for field in form.fields.values():
        field.widget.attrs["class"] = "form-control"
    if request.method == "POST" and form.is_valid():
        form.save()
        message = f"Password changed for {user.get_username()}."
        messages.success(request, message)
        return redirect("user_list")

    return render(
        request,
        "accounts/user_change_password.html",
        {"form": form, "managed_user": user},
    )


@never_cache
@require_http_methods(["GET", "POST"])
def cashier_pin_login(request):
    form = CashierPINLoginForm(request.POST or None)
    if request.method == "POST":
        source_user = (
            request.user
            if request.user.is_authenticated
            else None
        )
        if form.is_valid():
            result = authenticate_cashier_pin(
                pin=form.cleaned_data["pin"],
                selected_branch_id=request.session.get("active_branch_id"),
                source_user=source_user,
                source_branch=getattr(request, "branch", None),
                ip_address=request.META.get("REMOTE_ADDR"),
            )
            if result is not None:
                cashier, branch = result
                request.session["active_branch_id"] = str(branch.pk)
                login(
                    request,
                    cashier,
                    backend=settings.AUTHENTICATION_BACKENDS[0],
                )
                return redirect("restaurant:pos")
        else:
            record_cashier_pin_failure(
                source_user=source_user,
                branch=getattr(request, "branch", None),
                ip_address=request.META.get("REMOTE_ADDR"),
            )
        form.add_error(None, _("Invalid PIN."))

    return render(
        request,
        "registration/login.html",
        {"form": form, "pin_login_mode": True},
    )


@_role_manager_required
@require_POST
def user_toggle_active(request, user_id):
    user = get_object_or_404(_branch_users(request), pk=user_id)
    if user.pk == request.user.pk and user.is_active:
        messages.error(request, "You cannot deactivate your own account while signed in.")
        return redirect("user_list")

    if user.is_superuser and user.is_active:
        remaining_admins = get_user_model().objects.filter(
            is_superuser=True,
            is_active=True,
        ).exclude(pk=user.pk)
        if not remaining_admins.exists():
            messages.error(request, "At least one active system administrator must remain.")
            return redirect("user_list")

    user.is_active = not user.is_active
    user.save(update_fields=("is_active",))
    messages.success(
        request,
        "User activated." if user.is_active else "User deactivated.",
    )
    return redirect("user_list")


@_role_manager_required
@require_POST
def user_delete(request, user_id):
    user = get_object_or_404(_branch_users(request), pk=user_id)
    if user.pk == request.user.pk:
        messages.error(request, "You cannot delete your current account.")
        return redirect("user_list")

    if user.is_superuser and not get_user_model().objects.filter(
        is_superuser=True,
        is_active=True,
    ).exclude(pk=user.pk).exists():
        messages.error(request, "The last active system administrator cannot be deleted.")
        return redirect("user_list")

    username = user.get_username()
    try:
        with transaction.atomic():
            from finance.models import OpenOfDay, TillSession

            TillSession.objects.filter(
                opened_by=user,
                status="OPEN",
            ).update(opened_by=None)
            OpenOfDay.objects.filter(
                opened_by=user,
            ).exclude(
                status="CLOSED",
            ).update(opened_by=None)
            user.delete()
    except ProtectedError:
        messages.error(
            request,
            "This user is linked to closed operational records and cannot be deleted.",
        )
        return redirect("user_list")

    messages.success(
        request,
        f"User {username} deleted. Historical operational records were retained.",
    )
    return redirect("user_list")
