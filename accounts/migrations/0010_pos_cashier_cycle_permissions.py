from django.db import migrations


PERMISSIONS = {
    "pos.open_till": "فتح وردية",
    "pos.close_till": "إغلاق الوردية",
    "pos.print_till_report": "طباعة تقرير الوردية",
    "pos.transfer_orders": "نقل الطلبات المفتوحة",
    "pos.view_till_variance": "عرض فروقات الوردية",
    "pos.reopen_till": "إعادة فتح الوردية",
    "pos.reopen_day": "إعادة فتح يوم العمل",
}


def seed_pos_cashier_cycle_permissions(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    Role = apps.get_model("accounts", "Role")
    RolePermission = apps.get_model("accounts", "RolePermission")
    database = schema_editor.connection.alias

    permissions = {}
    for code, name_ar in PERMISSIONS.items():
        permission, _ = Permission.objects.using(database).get_or_create(
            code=code,
            defaults={
                "name_ar": name_ar,
                "module_name": "POS Authorities",
            },
        )
        permissions[code] = permission

    role_codes = {
        "casher": (
            "pos.open_till",
            "pos.close_till",
            "pos.print_till_report",
            "pos.transfer_orders",
        ),
    }
    management_role_ids = (
        Role.objects.using(database)
        .filter(
            rolepermission__permission__code="manage.manage_till",
        )
        .values_list("pk", flat=True)
        .distinct()
    )
    for role in Role.objects.using(database).filter(code="casher"):
        for code in role_codes["casher"]:
            RolePermission.objects.using(database).get_or_create(
                role_id=role.pk,
                permission_id=permissions[code].pk,
            )

    management_permissions = (
        "pos.open_till",
        "pos.close_till",
        "pos.print_till_report",
    )
    for role_id in management_role_ids:
        for code in management_permissions:
            RolePermission.objects.using(database).get_or_create(
                role_id=role_id,
                permission_id=permissions[code].pk,
            )


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0009_deactivate_restaurant_kitchen_authority"),
    ]

    operations = [
        migrations.RunPython(
            seed_pos_cashier_cycle_permissions,
            migrations.RunPython.noop,
        ),
    ]
