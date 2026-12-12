from django.db import migrations, models


def backfill_table_section_snapshots(apps, schema_editor):
    RestaurantOrder = apps.get_model("restaurant", "RestaurantOrder")
    orders = RestaurantOrder.objects.filter(
        table__isnull=False,
        table__section__isnull=False,
        table_section_name_snapshot="",
    ).exclude(table__section__name="")
    for order_id, section_name in orders.values_list(
        "pk",
        "table__section__name",
    ).iterator():
        RestaurantOrder.objects.filter(pk=order_id).update(
            table_section_name_snapshot=section_name,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("restaurant", "0018_restaurantdevice_printer_port_kitchenprintjob"),
    ]

    operations = [
        migrations.AddField(
            model_name="restaurantorder",
            name="table_section_name_snapshot",
            field=models.CharField(blank=True, max_length=80),
        ),
        migrations.RunPython(
            backfill_table_section_snapshots,
            migrations.RunPython.noop,
        ),
    ]
