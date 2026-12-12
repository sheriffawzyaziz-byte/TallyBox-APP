from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("purchases", "0005_english_labels"),
    ]

    operations = [
        migrations.AddField(
            model_name="purchaseitem",
            name="purchase_to_stock_factor",
            field=models.DecimalField(
                decimal_places=6,
                default=1,
                max_digits=18,
            ),
        ),
        migrations.AddField(
            model_name="purchaseitem",
            name="purchase_unit",
            field=models.CharField(
                blank=True,
                default="",
                max_length=10,
            ),
        ),
    ]
