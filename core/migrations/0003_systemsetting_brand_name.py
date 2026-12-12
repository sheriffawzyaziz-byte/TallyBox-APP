from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0002_systemsetting_cashier_max_discount_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsetting",
            name="brand_name",
            field=models.CharField(default="TallyBox", max_length=100),
        ),
    ]
