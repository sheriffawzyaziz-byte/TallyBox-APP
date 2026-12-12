from tenancy.models import Branch, BranchMembership
from accounts.models import UserRole


def report_scope(request, permission, *, manager_only=False):
    user = request.user
    requested_branch = request.GET.get("branch", "").strip()
    if user.is_superuser:
        branches = Branch._base_manager.filter(
            is_active=True,
            company__is_active=True,
        ).select_related("company")
        allowed_ids = set(branches.values_list("pk", flat=True))
        manager_ids = allowed_ids
    else:
        membership_ids = BranchMembership._base_manager.filter(
            user=user,
            is_active=True,
            branch__is_active=True,
            branch__company__is_active=True,
        ).values_list("branch_id", flat=True)
        assignments = UserRole._base_manager.filter(
            user=user,
            branch_id__in=membership_ids,
            role__is_active=True,
            role__rolepermission__permission__code=permission,
            role__rolepermission__permission__is_active=True,
        )
        manager_assignments = UserRole._base_manager.filter(
            user=user,
            branch_id__in=membership_ids,
            role__is_active=True,
            role__rolepermission__permission__code="pos.view_till_variance",
            role__rolepermission__permission__is_active=True,
        )
        manager_ids = set(manager_assignments.values_list("branch_id", flat=True))
        if manager_only:
            allowed_ids = (
                set(assignments.values_list("branch_id", flat=True))
                & manager_ids
            )
        else:
            allowed_ids = set(assignments.values_list("branch_id", flat=True))
        branches = Branch._base_manager.filter(
            pk__in=allowed_ids,
            is_active=True,
            company__is_active=True,
        ).select_related("company")

    branches = list(branches.distinct())
    errors = []
    branch_ids = allowed_ids
    if requested_branch:
        selected = next(
            (branch for branch in branches if str(branch.pk) == requested_branch),
            None,
        )
        if selected is None:
            errors.append("Choose a branch you are authorized to view.")
            branch_ids = set()
        else:
            branch_ids = {selected.pk}
    elif not user.is_superuser and request.branch:
        if request.branch.pk in allowed_ids:
            branch_ids = {request.branch.pk}
    branch_value = requested_branch
    if not branch_value and not user.is_superuser and request.branch:
        if request.branch.pk in allowed_ids:
            branch_value = str(request.branch.pk)

    cashier_only = not user.is_superuser and (
        not branch_ids or not branch_ids.issubset(manager_ids)
    )
    return {
        "branches": branches,
        "branch_ids": branch_ids,
        "branch_value": branch_value,
        "cashier_id": user.pk if cashier_only else None,
        "is_cashier": cashier_only,
        "errors": errors,
    }
