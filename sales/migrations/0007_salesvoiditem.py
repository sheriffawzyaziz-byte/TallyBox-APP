from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("products", "0003_product_barcode"),
        ("sales", "0006_salesreturn_models"),
    ]

    operations = [
        migrations.CreateModel(
            name="SalesVoidItem",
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
                ("qty", models.DecimalField(decimal_places=2, max_digits=18)),
                (
                    "unit_price",
                    models.DecimalField(decimal_places=2, max_digits=18),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "product",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="sales_voids",
                        to="products.product",
                    ),
                ),
            ],
            options={
                "verbose_name": "صنف ملغى",
                "verbose_name_plural": "الأصناف الملغاة",
            },
        ),
    ]
