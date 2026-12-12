from django.db import migrations


def deactivate_kitchen_authority(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    Permission.objects.filter(code="restaurant.manage_kitchen").update(
        is_active=False,
    )


def reactivate_kitchen_authority(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    Permission.objects.filter(code="restaurant.manage_kitchen").update(
        is_active=True,
    )


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0008_alter_role_name_ar"),
    ]

    operations = [
        migrations.RunPython(
            deactivate_kitchen_authority,
            reactivate_kitchen_authority,
        ),
    ]
