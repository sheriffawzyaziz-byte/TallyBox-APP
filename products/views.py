from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import (
    get_object_or_404,
    redirect,
    render,
)
from accounts.permissions import (
    has_authority,
    require_authority,
)
from inventory.features import inventory_enabled

from .category_filters import category_filter_state, filter_products_by_category
from .forms import ProductForm
from .models import Category, Product


def _family_category_options(include_id=None):
    categories = Category.objects.filter(is_active=True)
    if include_id is not None:
        categories |= Category.objects.filter(pk=include_id)
    return [
        {
            "id": category.pk,
            "major_id": category.major_category_id,
            "label": category.name_ar,
        }
        for category in categories.order_by(
            "display_order",
            "name_ar",
            "pk",
        )
    ]


@login_required
def products_list(request):
    module_enabled = inventory_enabled(
        getattr(request, "branch", None),
        request=request,
    )
    can_manage_products = has_authority(
        request.user,
        "inventory.manage_products",
    )
    can_view_inventory = has_authority(request.user, "inventory.view")
    can_manage_menu = has_authority(request.user, "restaurant.manage_menu")
    if (
        module_enabled and not (can_manage_products or can_view_inventory)
    ) or (
        not module_enabled and not can_manage_menu
        and not can_manage_products
    ):
        raise PermissionDenied
    category_filters = category_filter_state(request)
    products = filter_products_by_category(
        Product.objects.select_related(
            "category",
            "category__major_category",
        ).filter(
            is_stock_item=True,
            restaurant_menu_item__isnull=True,
        ),
        category_filters,
    )

    return render(
        request,
        "products/list.html",
        {
            "products": products.order_by("name", "pk"),
            "major_categories": category_filters["major_categories"],
            "family_categories": _family_category_options(),
            "filters": {
                "major_category": category_filters["major_id"],
                "family_category": category_filters["family_id"],
            },
            "can_view_costs": has_authority(
                request.user,
                "inventory.view_costs",
            ),
            "can_manage_products": has_authority(
                request.user,
                "inventory.manage_products",
            ),
            "inventory_enabled": module_enabled,
        }
    )


@require_authority("inventory.manage_products")
def product_create(request):

    if request.method == "POST":

        form = ProductForm(
            request.POST,
            request.FILES,
            can_view_costs=has_authority(request.user, "inventory.view_costs"),
        )

        if form.is_valid():

            form.save()

            return redirect("products")

    else:

        form = ProductForm(
            can_view_costs=has_authority(request.user, "inventory.view_costs"),
        )

    return render(
        request,
        "products/create.html",
        {
            "form": form,
            "family_categories": _family_category_options(),
        }
    )


@require_authority("inventory.manage_products")
def product_edit(
    request,
    product_id
):

    product = get_object_or_404(
        Product,
        id=product_id,
    )

    if request.method == "POST":

        form = ProductForm(
            request.POST,
            request.FILES,
            instance=product,
            can_view_costs=has_authority(request.user, "inventory.view_costs"),
        )

        if form.is_valid():

            form.save()

            return redirect(
                "products"
            )

    else:

        form = ProductForm(
            instance=product,
            can_view_costs=has_authority(request.user, "inventory.view_costs"),
        )

    return render(
        request,
        "products/edit.html",
        {
            "form": form,
            "product": product,
            "family_categories": _family_category_options(
                include_id=product.category_id,
            ),
        }
    )