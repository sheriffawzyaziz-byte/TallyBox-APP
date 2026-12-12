from django.db.models import F

from .context import reset_active_branch, set_active_branch
from .models import BranchMembership


class ActiveBranchMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.branch = None
        branch_token = None
        if request.user.is_authenticated:
            memberships = (
                BranchMembership.objects
                .filter(
                    user=request.user,
                    is_active=True,
                    branch__is_active=True,
                    branch__company__is_active=True,
                )
                .select_related("branch", "branch__company")
            )
            selected_id = request.session.get("active_branch_id")
            membership = memberships.filter(branch_id=selected_id).first()
            if membership is None:
                membership = (
                    memberships
                    .order_by(F("is_default").desc(), "branch__company__name", "branch__name")
                    .first()
                )
                if membership is not None:
                    request.session["active_branch_id"] = str(
                        membership.branch_id
                    )
            if membership is not None:
                request.branch = membership.branch

        branch_token = set_active_branch(request.branch)
        try:
            return self.get_response(request)
        finally:
            reset_active_branch(branch_token)
