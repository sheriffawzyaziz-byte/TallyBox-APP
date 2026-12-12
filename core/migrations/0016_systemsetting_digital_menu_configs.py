from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0015_systemsetting_enable_self_ordering"),
    ]

    operations = [
        migrations.AddField(
            model_name="systemsetting",
            name="digital_menu_draft_config",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="systemsetting",
            name="digital_menu_published_config",
            field=models.JSONField(blank=True, null=True),
        ),
    ]
