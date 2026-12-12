from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("products", "0011_product_image"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="description",
            field=models.TextField(blank=True, default=""),
        ),
    ]
