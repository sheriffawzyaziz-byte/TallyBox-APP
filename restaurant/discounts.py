from decimal import Decimal, ROUND_HALF_UP

from accounts.models import Role
from restaurant.models import ModifiedDiscount


class ModifiedDiscountError(Exception):
    pass


def _money(value):
    return Decimal(value).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )


def active_modified_discounts(branch):
    return ModifiedDiscount._base_manager.filter(
        company_id=branch.company_id,
        is_active=True,
    )


def has_modified_discount_access(user, branch, discount):
    if user.is_superuser:
        return True
    role_ids = Role._base_manager.filter(
        company_id=branch.company_id,
        is_active=True,
        user_assignments__user=user,
        user_assignments__branch=branch,
    ).values("pk")
    return discount.roles.filter(pk__in=role_ids).exists()


def modified_discount_requires_manager_approval(user, branch, discount):
    return bool(
        discount
        and (
            discount.percentage == Decimal("100.00")
            or not has_modified_discount_access(user, branch, discount)
        )
    )


def available_modified_discounts(user, branch):
    discounts = active_modified_discounts(branch)
    if user.is_superuser:
        return discounts
    role_ids = Role._base_manager.filter(
        company_id=branch.company_id,
        is_active=True,
        user_assignments__user=user,
        user_assignments__branch=branch,
    ).values("pk")
    return discounts.filter(roles__in=role_ids).distinct()


def resolve_modified_discount(user, branch, selection):
    if selection is None:
        return None
    if not user or not user.is_authenticated:
        raise ModifiedDiscountError(
            "An authenticated cashier is required to apply a discount."
        )
    try:
        discount = ModifiedDiscount._base_manager.get(
            pk=selection.pk,
            company_id=branch.company_id,
            is_active=True,
        )
    except (ModifiedDiscount.DoesNotExist, AttributeError) as error:
        raise ModifiedDiscountError(
            "Choose an active discount available to your account."
        ) from error
    if user.is_superuser:
        return discount
    if not has_modified_discount_access(user, branch, discount):
        raise ModifiedDiscountError(
            "You are not authorized to use this discount."
        )
    return discount


def validate_discount_margin(lines, percentage, minimum_margin):
    if not percentage or minimum_margin <= 0:
        return
    factor = (Decimal("100") - percentage) / Decimal("100")
    for label, unit_price, cost in lines:
        if cost <= 0:
            continue
        discounted_price = _money(unit_price * factor)
        if discounted_price <= 0:
            raise ModifiedDiscountError(
                f"The {percentage}% discount would put {label} below the "
                f"minimum profit margin of {minimum_margin}%."
            )
        margin = (
            (discounted_price - cost)
            / discounted_price
            * Decimal("100")
        )
        if margin < minimum_margin:
            raise ModifiedDiscountError(
                f"The {percentage}% discount would put {label} below the "
                f"minimum profit margin of {minimum_margin}%."
            )
