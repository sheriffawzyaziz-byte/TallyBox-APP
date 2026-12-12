from django.db import models

from core.validators import validate_english_arabic_text
from tenancy.models import CompanyScopedModel


class Party(CompanyScopedModel):

    PARTY_TYPES = (
        ("CUSTOMER", "Customer"),
        ("SUPPLIER", "Supplier"),
    )

    party_type = models.CharField(
        max_length=20,
        choices=PARTY_TYPES
    )

    name = models.CharField(
        max_length=200,
        validators=[validate_english_arabic_text],
    )

    mobile = models.CharField(
        max_length=30,
        blank=True
    )

    address = models.TextField(
        blank=True,
        validators=[validate_english_arabic_text],
    )

    notes = models.TextField(
        blank=True,
        validators=[validate_english_arabic_text],
    )

    is_active = models.BooleanField(
        default=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:

        verbose_name = "Customer / supplier"

        verbose_name_plural = "Customers and suppliers"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(party_type__in=("CUSTOMER", "SUPPLIER")),
                name="party_type_customer_or_supplier",
            ),
        ]

    def __str__(self):
        return self.name