from decimal import Decimal

import django.core.validators
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

import core.validators


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0011_pos_approve_late_return"),
        ("restaurant", "0035_orderreturn_processing_till_session"),
        ("tenancy", "0004_alter_branch_name_alter_company_name"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ModifiedDiscount",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "name_en",
                    models.CharField(
                        max_length=100,
                        validators=[core.validators.validate_english_arabic_text],
                    ),
                ),
                (
                    "name_ar",
                    models.CharField(
                        blank=True,
                        max_length=100,
                        validators=[core.validators.validate_english_arabic_text],
                    ),
                ),
                (
                    "percentage",
                    models.DecimalField(
                        decimal_places=2,
                        max_digits=5,
                        validators=[
                            django.core.validators.MinValueValidator(
                                Decimal("0.01")
                            ),
                            django.core.validators.MaxValueValidator(
                                Decimal("100.00")
                            ),
                        ],
                    ),
                ),
                ("is_active", models.BooleanField(default=True)),
                ("display_order", models.PositiveSmallIntegerField(default=0)),
                (
                    "company",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="%(app_label)s_%(class)s_records",
                        to="tenancy.company",
                    ),
                ),
                (
                    "roles",
                    models.ManyToManyField(
                        blank=True,
                        related_name="restaurant_modified_discounts",
                        to="accounts.role",
                    ),
                ),
            ],
            options={
                "verbose_name": "Modified discount",
                "verbose_name_plural": "Modified discounts",
                "ordering": ("display_order", "percentage", "pk"),
            },
        ),
        migrations.AddConstraint(
            model_name="modifieddiscount",
            constraint=models.UniqueConstraint(
                fields=("company", "name_en"),
                name="unique_modified_discount_name_per_company",
            ),
        ),
        migrations.AddField(
            model_name="restaurantorder",
            name="modified_discount",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="orders",
                to="restaurant.modifieddiscount",
            ),
        ),
        migrations.AddField(
            model_name="restaurantorder",
            name="discount_name_snapshot",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="restaurantorder",
            name="discount_applied_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="restaurant_discounts_applied",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]
