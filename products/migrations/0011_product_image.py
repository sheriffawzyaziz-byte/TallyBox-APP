from django.db import migrations, models
from django.utils.translation import gettext_lazy as _


class Migration(migrations.Migration):

    dependencies = [
        ("products", "0010_english_labels"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="image",
            field=models.ImageField(
                blank=True,
                default="",
                upload_to="products/",
                verbose_name=_("POS image"),
            ),
        ),
    ]
