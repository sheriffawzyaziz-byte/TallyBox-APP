from django.core.exceptions import PermissionDenied
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponseNotFound
from django.shortcuts import (
    get_object_or_404,
    redirect,
    render,
)
from django.urls import reverse

from .forms import PartyForm
from .models import Party
from accounts.permissions import has_authority
from inventory.features import inventory_enabled


def _can_access_party_type(user, party_type, action, branch=None, request=None):
    if party_type == "SUPPLIER":
        if not inventory_enabled(branch, request=request):
            return False
        return has_authority(user, "inventory.manage_suppliers")
    if party_type != "CUSTOMER":
        return False
    return has_authority(user, f"customers.{action}")


def _can_manage_party_status(user, party_type):
    if party_type == "SUPPLIER":
        return has_authority(user, "inventory.manage_suppliers")
    return has_authority(user, "customers.manage_status")


def _party_list_url(party_type):
    category = "supplier" if party_type == "SUPPLIER" else "customer"
    return f"{reverse('parties')}?type={category}"


@login_required
def parties_list(request):
    module_enabled = inventory_enabled(
        getattr(request, "branch", None),
        request=request,
    )
    party_type = request.GET.get("type")

    if party_type == "customer":
        if not has_authority(request.user, "customers.view"):
            raise PermissionDenied
        parties = Party.objects.filter(party_type="CUSTOMER")
    elif party_type == "supplier":
        if not module_enabled:
            return HttpResponseNotFound()
        if not has_authority(request.user, "inventory.manage_suppliers"):
            raise PermissionDenied
        parties = Party.objects.filter(party_type="SUPPLIER")
    else:
        if has_authority(request.user, "customers.view"):
            return redirect(f"{reverse('parties')}?type=customer")
        if module_enabled and has_authority(
            request.user, "inventory.manage_suppliers"
        ):
            return redirect(f"{reverse('parties')}?type=supplier")
        raise PermissionDenied

    return render(
        request,
        "parties/list.html",
        {
            "parties": parties,
            "party_type": party_type,
        }
    )


@login_required
def party_create(request):
    branch = getattr(request, "branch", None)
    party_type_key = request.GET.get("type")
    party_type = {
        "customer": "CUSTOMER",
        "supplier": "SUPPLIER",
    }.get(party_type_key)
    if party_type is None:
        return redirect("parties")
    if not _can_access_party_type(
        request.user,
        party_type,
        "create",
        branch,
        request,
    ):
        raise PermissionDenied

    if request.method == "POST":
        form = PartyForm(request.POST, party_type=party_type)

        if form.is_valid():
            if (
                not has_authority(request.user, "customers.manage_status")
                and party_type == "CUSTOMER"
                and not form.cleaned_data["is_active"]
            ):
                raise PermissionDenied

            party = form.save(commit=False)
            party.party_type = party_type
            party.save()
            return redirect(_party_list_url(party_type))

    else:
        form = PartyForm(party_type=party_type)

    return render(
        request,
        "parties/create.html",
        {
            "form": form,
            "party_type": party_type,
        }
    )


@login_required
def party_edit(
    request,
    party_id
):

    party = get_object_or_404(
        Party,
        id=party_id
    )
    branch = getattr(request, "branch", None)
    if not _can_access_party_type(
        request.user,
        party.party_type,
        "edit",
        branch,
        request,
    ):
        raise PermissionDenied

    if request.method == "POST":

        form = PartyForm(
            request.POST,
            instance=party,
            party_type=party.party_type,
        )

        if form.is_valid():
            if (
                party.is_active != form.cleaned_data["is_active"]
                and not _can_manage_party_status(
                    request.user,
                    party.party_type,
                )
            ):
                raise PermissionDenied

            form.save()
            return redirect(_party_list_url(party.party_type))

    else:

        form = PartyForm(
            instance=party,
            party_type=party.party_type,
        )

    return render(
        request,
        "parties/edit.html",
        {
            "form": form,
            "party": party
        }
    )