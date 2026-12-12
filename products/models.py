from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from core.validators import validate_english_arabic_text
from tenancy.models import CompanyScopedModel


class MajorCategory(CompanyScopedModel):
    name = models.CharField(
        max_length=100,
        validators=[validate_english_arabic_text],
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("name", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("company", "name"),
                name="unique_major_category_per_company",
            ),
        ]
        verbose_name = "Major category"
        verbose_name_plural = "Major categories"

    def __str__(self):
        return self.name

class Category(CompanyScopedModel):

    name_ar = models.CharField(
        max_length=120,
        validators=[validate_english_arabic_text],
    )

    major_category = models.ForeignKey(
        MajorCategory,
        on_delete=models.PROTECT,
        related_name="family_categories",
        null=True,
        blank=True,
    )

    display_order = models.PositiveIntegerField(default=0)

    is_active = models.BooleanField(
        default=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("company", "name_ar"),
                name="unique_category_name_per_company",
            ),
        ]

        ordering = ("display_order", "name_ar", "pk")
        verbose_name = "Family category"
        verbose_name_plural = "Family categories"

    def __str__(self):
        if self.major_category_id:
            return f"{self.major_category.name} / {self.name_ar}"
        return self.name_ar


class Product(CompanyScopedModel):

    STOCK_UNITS = (
        ("each", "Each"),
        ("g", "Gram"),
        ("kg", "Kilogram"),
        ("ml", "Milliliter"),
        ("l", "Liter"),
    )
    PURCHASE_UNITS = (
        ("each", "Each"),
        ("carton", "Carton"),
        ("bottle", "Bottle"),
        ("can", "Can"),
        ("bag", "Bag"),
        ("box", "Box"),
        ("g", "Gram"),
        ("kg", "Kilogram"),
        ("ml", "Milliliter"),
        ("l", "Liter"),
    )

    product_code = models.CharField(
        max_length=50
    )

    barcode = models.CharField(
        max_length=100,
        blank=True,
        null=True
    )

    stock_unit = models.CharField(
        max_length=10,
        choices=STOCK_UNITS,
        default="each",
    )
    is_stock_item = models.BooleanField(default=True)
    purchase_unit = models.CharField(
        max_length=10,
        choices=PURCHASE_UNITS,
        default="each",
    )
    purchase_to_stock_factor = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        default=Decimal("1"),
    )

    name = models.CharField(
        max_length=200,
        validators=[validate_english_arabic_text],
    )

    description = models.TextField(blank=True, default="")

    image = models.ImageField(
        _("POS image"),
        upload_to="products/",
        blank=True,
        default="",
    )

    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )

    purchase_price = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0
    )

    selling_price = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0
    )

    current_stock = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0,
        editable=False,
        help_text="Deprecated legacy field. The inventory movement ledger is authoritative.",
    )

    minimum_stock = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0
    )

    is_active = models.BooleanField(
        default=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("company", "product_code"),
                name="unique_product_code_per_company",
            ),
            models.UniqueConstraint(
                fields=("company", "barcode"),
                condition=Q(barcode__isnull=False),
                name="unique_product_barcode_per_company",
            ),
        ]

        verbose_name = "Item"

        verbose_name_plural = "Items"

    @property
    def stock_balance(self):

        from inventory.models import (
            InventoryMovement
        )

        qty_in = sum(

            InventoryMovement.objects.filter(
                product=self
            ).values_list(
                "qty_in",
                flat=True
            ),

            Decimal("0")
        )

        qty_out = sum(

            InventoryMovement.objects.filter(
                product=self
            ).values_list(
                "qty_out",
                flat=True
            ),

            Decimal("0")
        )

        return qty_in - qty_out

    @property
    def stock_status(self):

        if self.stock_balance <= 0:

            return "❌ Out of stock"

        if self.stock_balance <= self.minimum_stock:

            return "⚠️ Below minimum stock"

        return "✅ Normal"

    @property
    def stock_status_key(self):
        if self.stock_balance <= 0:
            return "out_of_stock"
        if self.stock_balance <= self.minimum_stock:
            return "below_minimum"
        return "normal"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        if self.pk and (
            update_fields is None or "is_stock_item" in update_fields
        ):
            previous_is_stock_item = type(self)._base_manager.filter(
                pk=self.pk,
            ).values_list("is_stock_item", flat=True).first()
            if previous_is_stock_item is True and not self.is_stock_item:
                from inventory.models import InventoryMovement
                from restaurant.models import RecipeIngredient

                if (
                    InventoryMovement._base_manager.filter(
                        product_id=self.pk,
                    ).exists()
                    or RecipeIngredient._base_manager.filter(
                        ingredient_id=self.pk,
                    ).exists()
                ):
                    raise ValidationError({
                        "is_stock_item": _(
                            "An inventory item with movements or recipe usage "
                            "cannot be changed into a menu product."
                        ),
                    })
            elif previous_is_stock_item is False and self.is_stock_item:
                from restaurant.models import RestaurantMenuItem

                if RestaurantMenuItem._base_manager.filter(
                    product_id=self.pk,
                ).exists():
                    raise ValidationError({
                        "is_stock_item": _(
                            "A product assigned to the restaurant menu cannot "
                            "be changed into an inventory item."
                        ),
                    })
        super().save(*args, **kwargs)