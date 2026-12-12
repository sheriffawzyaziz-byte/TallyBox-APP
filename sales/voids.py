import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import wraps

from accounts.permissions import require_all_authorities
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from restaurant.services import RestaurantAuditService

from .models import SalesVoidItem
from products.models import Product


def audit_pos_void_permission_failure(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except PermissionDenied as error:
            RestaurantAuditService.record(
                action="permission_denied",
                entity_type="sales_pos_void",
                actor=(
                    request.user
                    if request.user.is_authenticated
                    else None
                ),
                reason="POS void permission denied.",
                ip_address=request.META.get("REMOTE_ADDR"),
                details={
                    "error": str(error),
                    "path": request.path,
                    "required_authorities": [
                        "pos.access",
                        "pos.void_items",
                    ],
                },
            )
            raise

    return wrapped


@require_POST
@audit_pos_void_permission_failure
@require_all_authorities("pos.access", "pos.void_items")
def pos_void(request):
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            raise ValueError("Invalid void data.")
        items = data.get("items")
        if not isinstance(items, list) or not items:
            raise ValueError("Select at least one item to void.")

        prepared = []
        seen_product_ids = set()
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("Invalid void item data.")
            product_id = int(item["product_id"])
            qty = Decimal(str(item["qty"]))
            if (
                product_id <= 0
                or product_id in seen_product_ids
                or not qty.is_finite()
                or qty <= 0
            ):
                raise ValueError("Invalid void item data.")
            seen_product_ids.add(product_id)
            prepared.append((product_id, qty))

        with transaction.atomic():
            products = {
                product.pk: product
                for product in Product.objects
                .select_for_update()
                .filter(pk__in=seen_product_ids, is_active=True)
            }
            if len(products) != len(prepared):
                raise ValueError("The void contains an invalid item.")

            for product_id, qty in prepared:
                product = products[product_id]
                amount = (qty * product.selling_price).quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP,
                )
                void_item = SalesVoidItem.objects.create(
                    branch=getattr(request, "branch", None),
                    product=product,
                    qty=qty,
                    unit_price=product.selling_price,
                    created_by=request.user,
                )
                event_data = {
                    "product_id": product.pk,
                    "product_name": product.name,
                    "quantity": str(qty),
                    "unit_price": str(product.selling_price),
                    "amount": str(amount),
                }
                RestaurantAuditService.record(
                    action="void",
                    entity_type="sales_void_item",
                    entity_id=void_item.pk,
                    branch=void_item.branch,
                    actor=request.user,
                    ip_address=request.META.get("REMOTE_ADDR"),
                    after=event_data,
                    details=event_data,
                )

    except (
        json.JSONDecodeError,
        KeyError,
        TypeError,
        ValueError,
        InvalidOperation,
    ) as error:
        return JsonResponse(
            {"ok": False, "error": str(error) or "Invalid void data."},
            status=400,
        )

    return JsonResponse({"ok": True})
