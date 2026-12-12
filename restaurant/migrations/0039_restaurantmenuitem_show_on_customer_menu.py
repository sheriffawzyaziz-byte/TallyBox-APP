from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("restaurant", "0038_restauranttable_qr_code_uuid"),
    ]

    operations = [
        migrations.AddField(
            model_name="restaurantmenuitem",
            name="show_on_customer_menu",
            field=models.BooleanField(default=True),
        ),
    ]
