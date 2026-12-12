import uuid

from django.db import migrations, models


def populate_table_qr_code_uuids(apps, schema_editor):
    RestaurantTable = apps.get_model("restaurant", "RestaurantTable")
    database = schema_editor.connection.alias
    for table in (
        RestaurantTable.objects.using(database)
        .filter(qr_code_uuid__isnull=True)
        .iterator()
    ):
        table.qr_code_uuid = uuid.uuid4()
        table.save(update_fields=("qr_code_uuid",), using=database)


class Migration(migrations.Migration):

    dependencies = [
        ("restaurant", "0037_restaurantorderitem_modified_discount"),
    ]

    operations = [
        migrations.AddField(
            model_name="restauranttable",
            name="qr_code_uuid",
            field=models.UUIDField(null=True),
        ),
        migrations.RunPython(
            populate_table_qr_code_uuids,
            migrations.RunPython.noop,
        ),
        migrations.AlterField(
            model_name="restauranttable",
            name="qr_code_uuid",
            field=models.UUIDField(
                default=uuid.uuid4,
                editable=False,
                unique=True,
            ),
        ),
    ]
