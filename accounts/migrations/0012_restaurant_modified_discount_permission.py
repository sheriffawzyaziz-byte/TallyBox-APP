from django.db import migrations


PERMISSION_CODE = "restaurant.manage_modified_discounts"


def register_modified_discount_permission(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    Permission.objects.using(schema_editor.connection.alias).get_or_create(
        code=PERMISSION_CODE,
        defaults={
            "name_ar": "إدارة الخصومات المعدلة",
            "module_name": "Restaurant Authorities",
        },
    )


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0011_pos_approve_late_return"),
    ]

    operations = [
        migrations.RunPython(
            register_modified_discount_permission,
            migrations.RunPython.noop,
        ),
    ]
