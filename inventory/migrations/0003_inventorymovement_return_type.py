from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0002_inventorymovement_reference_no"),
    ]

    operations = [
        migrations.AlterField(
            model_name="inventorymovement",
            name="movement_type",
            field=models.CharField(
                choices=[
                    ("PURCHASE", "شراء"),
                    ("SALE", "بيع"),
                    ("RETURN", "مرتجع بيع"),
                    ("ADJUSTMENT", "تسوية"),
                    ("OPENING", "رصيد افتتاحي"),
                ],
                max_length=20,
            ),
        ),
    ]
