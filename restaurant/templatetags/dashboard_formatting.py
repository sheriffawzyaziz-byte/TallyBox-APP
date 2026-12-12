from decimal import Decimal

from django import template

register = template.Library()


@register.filter
def quantity_display(value):
    quantity = Decimal(str(value))
    formatted = format(quantity, "f")
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return formatted
