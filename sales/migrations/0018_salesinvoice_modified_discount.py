import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("restaurant", "0036_modifieddiscount_and_order_discount_snapshot"),
        ("sales", "0017_alter_salesreturnitem_sales_return"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="salesinvoice",
            name="modified_discount",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="sales_invoices",
                to="restaurant.modifieddiscount",
            ),
        ),
        migrations.AddField(
            model_name="salesinvoice",
            name="discount_name_snapshot",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="salesinvoice",
            name="discount_applied_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="sales_discounts_applied",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]
