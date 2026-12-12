from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .models import BranchMembership


@login_required
@require_POST
def switch_branch(request):
    branch_id = request.POST.get("branch_id", "")
    membership = (
        BranchMembership.objects
        .filter(
            user=request.user,
            branch_id=branch_id,
            is_active=True,
            branch__is_active=True,
            branch__company__is_active=True,
        )
        .select_related("branch")
        .first()
    )
    if membership is None:
        messages.error(request, "You do not have permission to access this branch.")
        return redirect("home")

    request.session["active_branch_id"] = str(membership.branch_id)
    messages.success(
        request,
        f"Switched to branch {membership.branch.name}.",
    )
    next_url = request.POST.get("next", "")
    if url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(next_url)
    return redirect(reverse("home"))
