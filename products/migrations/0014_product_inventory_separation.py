from decimal import Decimal

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("products", "0012_product_description"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="is_stock_item",
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name="product",
            name="purchase_to_stock_factor",
            field=models.DecimalField(
                decimal_places=6,
                default=Decimal("1"),
                max_digits=18,
            ),
        ),
        migrations.AddField(
            model_name="product",
            name="purchase_unit",
            field=models.CharField(
                choices=[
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
                ],
                default="each",
                max_length=10,
            ),
        ),
    ]
