from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales", "0018_salesinvoice_modified_discount"),
    ]

    operations = [
        migrations.AddField(
            model_name="salesreturn",
            name="reason",
            field=models.CharField(blank=True, default="", max_length=500),
        ),
    ]
