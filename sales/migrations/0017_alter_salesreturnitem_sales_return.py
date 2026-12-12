import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales", "0016_alter_salesinvoice_payment_type"),
    ]

    operations = [
        migrations.AlterField(
            model_name="salesreturnitem",
            name="sales_return",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="items",
                to="sales.salesreturn",
            ),
        ),
    ]
