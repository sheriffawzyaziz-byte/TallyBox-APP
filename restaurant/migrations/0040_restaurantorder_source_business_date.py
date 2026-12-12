from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("restaurant", "0039_restaurantmenuitem_show_on_customer_menu"),
    ]

    operations = [
        migrations.AddField(
            model_name="restaurantorder",
            name="business_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="restaurantorder",
            name="source",
            field=models.CharField(
                choices=[("pos", "POS"), ("qr", "QR")],
                default="pos",
                max_length=10,
            ),
        ),
    ]
