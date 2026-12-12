from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0011_systemsetting_charge_rate_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsetting",
            name="inventory_enabled",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="systemsetting",
            name="inventory_block_negative_stock",
            field=models.BooleanField(default=False),
        ),
    ]
