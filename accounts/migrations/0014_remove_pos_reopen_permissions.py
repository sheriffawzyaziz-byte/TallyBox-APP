from django.db import migrations


PERMISSION_CODES = ("pos.reopen_till", "pos.reopen_day")


def remove_reopen_permissions(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    RolePermission = apps.get_model("accounts", "RolePermission")
    database = schema_editor.connection.alias

    RolePermission.objects.using(database).filter(
        permission__code__in=PERMISSION_CODES,
    ).delete()
    Permission.objects.using(database).filter(
        code__in=PERMISSION_CODES,
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0013_pos_approve_discount"),
    ]

    operations = [
        migrations.RunPython(
            remove_reopen_permissions,
            migrations.RunPython.noop,
        ),
    ]
