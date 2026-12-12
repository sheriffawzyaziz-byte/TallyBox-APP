import uuid

from django.db import migrations, models


def populate_order_tracking_uuids(apps, schema_editor):
    RestaurantOrder = apps.get_model("restaurant", "RestaurantOrder")
    database = schema_editor.connection.alias
    for order in (
        RestaurantOrder.objects.using(database)
        .filter(tracking_uuid__isnull=True)
        .iterator()
    ):
        order.tracking_uuid = uuid.uuid4()
        order.save(update_fields=("tracking_uuid",), using=database)


class Migration(migrations.Migration):

    dependencies = [
        ("restaurant", "0040_restaurantorder_source_business_date"),
    ]

    operations = [
        migrations.AddField(
            model_name="restaurantorder",
            name="tracking_uuid",
            field=models.UUIDField(null=True),
        ),
        migrations.RunPython(
            populate_order_tracking_uuids,
            migrations.RunPython.noop,
        ),
        migrations.AlterField(
            model_name="restaurantorder",
            name="tracking_uuid",
            field=models.UUIDField(
                default=uuid.uuid4,
                editable=False,
                unique=True,
            ),
        ),
    ]
