from decimal import Decimal, ROUND_HALF_UP

from django import template


register = template.Library()


@register.filter
def money_format(value):
    amount = Decimal(str(value)).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )
    return format(amount, ",.2f")
