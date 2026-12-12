from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import FileResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from accounts.permissions import (
    has_authority,
    require_any_authority,
    require_authority,
)
from core.forms import SystemSettingForm
from core.models import SystemSetting
from finance.backups import create_manual_backup
from finance.models import CashBox


@require_any_authority("manage.view_settings", "manage.manage_till")
def system_settings(request):
    branch = getattr(request, "branch", None)
    settings = SystemSetting.objects.all()
    if branch:
        settings = settings.filter(company=branch.company)
    setting = settings.first()
    if setting is None and branch:
        setting = SystemSetting(
            company=branch.company,
            company_name=branch.company.name,
            brand_name=branch.company.name,
            branch_name=branch.name,
            branch_reference=branch.code,
        )

    if request.method == "POST":
        if not has_authority(request.user, "manage.edit_settings"):
            raise PermissionDenied

        previous_return_window = (
            setting.return_window_minutes if setting else 60
        )
        form = SystemSettingForm(
            request.POST,
            request.FILES,
            instance=setting,
        )

        if form.is_valid():
            previous_logo_name = (
                setting.logo.name if setting and setting.logo else ""
            )
            with transaction.atomic():
                setting = form.save()
                if previous_return_window != setting.return_window_minutes:
                    from restaurant.services import RestaurantAuditService

                    RestaurantAuditService.record(
                        action="return_window_changed",
                        entity_type="system_setting",
                        entity_id=setting.pk,
                        branch=branch,
                        actor=request.user,
                        before={
                            "return_window_minutes": previous_return_window,
                        },
                        after={
                            "return_window_minutes": setting.return_window_minutes,
                        },
                        details={
                            "old_value": previous_return_window,
                            "new_value": setting.return_window_minutes,
                            "changed_by_id": request.user.pk,
                        },
                    )
            if (
                previous_logo_name
                and previous_logo_name
                != (setting.logo.name if setting.logo else "")
            ):
                setting.logo.storage.delete(previous_logo_name)

            messages.success(request, "System settings saved.")
            return redirect("settings")
    else:
        form = SystemSettingForm(instance=setting)

    can_edit_settings = has_authority(request.user, "manage.edit_settings")
    can_view_system_settings = has_authority(
        request.user,
        "manage.view_settings",
    )
    can_manage_cashboxes = has_authority(
        request.user,
        "manage.manage_till",
    )
    if not can_edit_settings:
        for field in form.fields.values():
            field.disabled = True

    return render(
        request,
        "core/settings.html",
        {
            "form": form,
            "system_logo_url": (
                setting.logo.url if setting and setting.logo else ""
            ),
            "can_edit_settings": can_edit_settings,
            "can_view_system_settings": can_view_system_settings,
            "can_manage_cashboxes": can_manage_cashboxes,
            "cashboxes": (
                CashBox.objects.filter(branch=branch).order_by("name")
                if branch and can_manage_cashboxes
                else CashBox.objects.none()
            ),
        },
    )


@require_POST
@require_authority("manage.edit_settings")
def manual_backup(request):
    try:
        archive_path = create_manual_backup()
    except RuntimeError as error:
        messages.error(request, str(error))
        return redirect("settings")

    return FileResponse(
        archive_path.open("rb"),
        as_attachment=True,
        filename=archive_path.name,
    )
