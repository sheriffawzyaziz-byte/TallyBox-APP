from django.db import migrations, models


def populate_display_order(apps, schema_editor):
    RestaurantTableSection = apps.get_model("restaurant", "RestaurantTableSection")
    RestaurantTable = apps.get_model("restaurant", "RestaurantTable")
    database = schema_editor.connection.alias

    for branch_id in (
        RestaurantTableSection.objects.using(database)
        .values_list("branch_id", flat=True)
        .distinct()
    ):
        sections = (
            RestaurantTableSection.objects.using(database)
            .filter(branch_id=branch_id)
            .order_by("name", "pk")
        )
        for position, section in enumerate(sections):
            RestaurantTableSection.objects.using(database).filter(
                pk=section.pk,
            ).update(display_order=position)

    branch_ids = (
        RestaurantTable.objects.using(database)
        .values_list("branch_id", flat=True)
        .distinct()
    )
    for branch_id in branch_ids:
        section_ids = (
            RestaurantTable.objects.using(database)
            .filter(branch_id=branch_id)
            .values_list("section_id", flat=True)
            .distinct()
        )
        for section_id in section_ids:
            tables = RestaurantTable.objects.using(database).filter(
                branch_id=branch_id,
                section_id=section_id,
            )
            if section_id is None:
                tables = tables.filter(section__isnull=True)
            for position, table in enumerate(tables.order_by("name", "pk")):
                RestaurantTable.objects.using(database).filter(
                    pk=table.pk,
                ).update(display_order=position)


class Migration(migrations.Migration):

    dependencies = [
        ("restaurant", "0009_restaurantorder_table_name_snapshot"),
    ]

    operations = [
        migrations.AddField(
            model_name="restauranttablesection",
            name="display_order",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="restauranttable",
            name="display_order",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AlterModelOptions(
            name="restauranttablesection",
            options={
                "ordering": ("display_order", "pk"),
                "verbose_name": "Restaurant table section",
                "verbose_name_plural": "Restaurant table sections",
            },
        ),
        migrations.AlterModelOptions(
            name="restauranttable",
            options={
                "ordering": ("section__display_order", "display_order", "pk"),
                "verbose_name": "Restaurant table",
                "verbose_name_plural": "Restaurant tables",
            },
        ),
        migrations.RunPython(populate_display_order, migrations.RunPython.noop),
    ]
