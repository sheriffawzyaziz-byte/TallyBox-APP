import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("restaurant", "0022_auditlog"),
    ]

    operations = [
        migrations.AlterField(
            model_name="restaurantorderitem",
            name="order",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="items",
                to="restaurant.restaurantorder",
            ),
        ),
    ]
