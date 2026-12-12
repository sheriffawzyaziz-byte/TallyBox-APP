from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("restaurant", "0032_rename_name_restaurantvoidreason_label_en_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="restaurantorder",
            name="guest_count",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
    ]
