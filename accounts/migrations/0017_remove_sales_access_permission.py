from django.db import migrations


PERMISSION_CODES = ("sales.access",)


def remove_sales_access_permission(apps, schema_editor):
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
        ("accounts", "0016_inventory_approve_stocktake_permission"),
    ]

    operations = [
        migrations.RunPython(
            remove_sales_access_permission,
            migrations.RunPython.noop,
        ),
    ]
