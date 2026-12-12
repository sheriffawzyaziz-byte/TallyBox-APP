from django.db import migrations


PERMISSION_CODE = "pos.approve_discount"


def register_discount_approval(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    Role = apps.get_model("accounts", "Role")
    RolePermission = apps.get_model("accounts", "RolePermission")
    database = schema_editor.connection.alias

    permission, _ = Permission.objects.using(database).get_or_create(
        code=PERMISSION_CODE,
        defaults={
            "name_ar": "اعتماد الخصومات",
            "module_name": "POS Authorities",
        },
    )
    manager_roles = Role.objects.using(database).filter(code="manager")
    for role in manager_roles:
        RolePermission.objects.using(database).get_or_create(
            role_id=role.pk,
            permission_id=permission.pk,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0012_restaurant_modified_discount_permission"),
    ]

    operations = [
        migrations.RunPython(
            register_discount_approval,
            migrations.RunPython.noop,
        ),
    ]
