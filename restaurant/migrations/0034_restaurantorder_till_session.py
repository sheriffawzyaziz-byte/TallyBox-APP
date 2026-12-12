import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("finance", "0010_alter_cashbox_name_alter_tilloperation_notes"),
        ("restaurant", "0033_restaurantorder_guest_count"),
    ]

    operations = [
        migrations.AddField(
            model_name="restaurantorder",
            name="till_session",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="restaurant_orders",
                to="finance.tillsession",
            ),
        ),
    ]
