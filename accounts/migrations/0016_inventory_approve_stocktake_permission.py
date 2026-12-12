from django.db import migrations


def register_stocktake_permission(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    Role = apps.get_model("accounts", "Role")
    RolePermission = apps.get_model("accounts", "RolePermission")
    database = schema_editor.connection.alias

    permission, _ = Permission.objects.using(database).get_or_create(
        code="inventory.approve_stocktake",
        defaults={
            "name_ar": "اعتماد الجرد",
            "module_name": "Inventory Authorities",
        },
    )
    for role in Role.objects.using(database).filter(code="accountant"):
        RolePermission.objects.using(database).get_or_create(
            role_id=role.pk,
            permission_id=permission.pk,
        )


def remove_stocktake_permission(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    RolePermission = apps.get_model("accounts", "RolePermission")
    database = schema_editor.connection.alias
    permission = Permission.objects.using(database).filter(
        code="inventory.approve_stocktake",
    ).first()
    if permission is not None:
        RolePermission.objects.using(database).filter(
            permission_id=permission.pk,
        ).delete()
        permission.delete(using=database)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0015_english_labels"),
    ]

    operations = [
        migrations.RunPython(
            register_stocktake_permission,
            remove_stocktake_permission,
        ),
    ]
