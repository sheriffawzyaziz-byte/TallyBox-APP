from inventory.features import inventory_setting
from tenancy.models import BranchMembership


def user_authorities(request):
    branches = []
    if request.user.is_authenticated:
        branches = (
            BranchMembership.objects
            .filter(
                user=request.user,
                is_active=True,
                branch__is_active=True,
                branch__company__is_active=True,
            )
            .select_related("branch", "branch__company")
            .order_by("branch__company__name", "branch__name")
        )
    if not request.user.is_authenticated:
        return {"user_authorities": set(), "available_branches": []}
    if request.user.is_superuser:
        from accounts.authorities import AUTHORITY_CHOICES

        return {
            "user_authorities": {code for code, _ in AUTHORITY_CHOICES},
            "available_branches": [membership.branch for membership in branches],
        }
    codes = request.user.role_assignments.filter(
        role__is_active=True,
        role__rolepermission__permission__is_active=True,
    ).values_list(
        "role__rolepermission__permission__code",
        flat=True,
    ).distinct()
    return {
        "user_authorities": set(codes),
        "available_branches": [membership.branch for membership in branches],
    }


def system_brand(request):
    branch = getattr(request, "branch", None)
    setting = inventory_setting(branch, request=request)
    logo_url = ""
    if setting and setting.logo:
        logo_url = setting.logo.url
    return {
        "system_brand_name": (
            setting.brand_name.strip()
            if setting and setting.brand_name.strip()
            else "TallyBox"
        ),
        "system_company_name": (
            setting.company_name.strip()
            if setting and setting.company_name.strip()
            else "Store System"
        ),
        "system_invoice_title": (
            setting.invoice_title.strip()
            if setting and setting.invoice_title.strip()
            else ""
        ),
        "system_logo_url": logo_url,
        "inventory_enabled": bool(setting and setting.inventory_enabled),
    }
