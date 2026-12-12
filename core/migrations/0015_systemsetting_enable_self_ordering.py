from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0014_english_labels"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsetting",
            name="enable_self_ordering",
            field=models.BooleanField(default=False),
        ),
    ]
