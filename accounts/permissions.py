from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

from tenancy.context import get_active_branch, has_active_branch_context


def has_authority(user, code):
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        if has_active_branch_context():
            branch = get_active_branch()
            return branch is not None and branch.company.is_active
        return True
    assignments = user.role_assignments
    if has_active_branch_context():
        branch = get_active_branch()
        if branch is None:
            return False
        assignments = assignments.filter(branch=branch)
    return assignments.filter(
        role__is_active=True,
        role__rolepermission__permission__code=code,
        role__rolepermission__permission__is_active=True,
    ).exists()


def require_authority(code):
    def decorator(view):
        @login_required
        @wraps(view)
        def protected_view(request, *args, **kwargs):
            if not has_authority(request.user, code):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return protected_view

    return decorator


def require_any_authority(*codes):
    def decorator(view):
        @login_required
        @wraps(view)
        def protected_view(request, *args, **kwargs):
            if not any(has_authority(request.user, code) for code in codes):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return protected_view

    return decorator


def require_all_authorities(*codes):
    def decorator(view):
        @login_required
        @wraps(view)
        def protected_view(request, *args, **kwargs):
            if not all(has_authority(request.user, code) for code in codes):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return protected_view

    return decorator
