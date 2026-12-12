from django.db import migrations


NEW_PERMISSIONS = {
    "inventory.count_stocktakes": ("عد الجرد", "Inventory Authorities"),
    "inventory.create_transfers": ("إنشاء تحويلات المخزون", "Inventory Authorities"),
    "inventory.dispatch_transfers": ("إرسال تحويلات المخزون", "Inventory Authorities"),
    "inventory.receive_transfers": ("استلام تحويلات المخزون", "Inventory Authorities"),
}


def separate_inventory_permissions(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    Role = apps.get_model("accounts", "Role")
    RolePermission = apps.get_model("accounts", "RolePermission")
    UserRole = apps.get_model("accounts", "UserRole")
    database = schema_editor.connection.alias

    permissions = {}
    for code, (name_ar, module_name) in NEW_PERMISSIONS.items():
        permission, _ = Permission.objects.using(database).get_or_create(
            code=code,
            defaults={
                "name_ar": name_ar,
                "module_name": module_name,
            },
        )
        permissions[code] = permission

    legacy_spot_check_roles = Role.objects.using(database).filter(
        rolepermission__permission__code="inventory.spot_check",
    ).distinct()
    for role in legacy_spot_check_roles:
        for code in (
            "inventory.count_stocktakes",
            "inventory.create_transfers",
            "inventory.dispatch_transfers",
            "inventory.receive_transfers",
        ):
            RolePermission.objects.using(database).get_or_create(
                role_id=role.pk,
                permission_id=permissions[code].pk,
            )

    company_ids = (
        Role.objects.using(database)
        .filter(code__in=("casher", "cashier"))
        .values_list("company_id", flat=True)
        .distinct()
    )
    for company_id in company_ids:
        casher_roles = list(
            Role.objects.using(database).filter(
                company_id=company_id,
                code="casher",
            )
        )
        if not casher_roles:
            continue
        cashier_role = (
            Role.objects.using(database)
            .filter(company_id=company_id, code="cashier")
            .first()
        )
        if cashier_role is None:
            cashier_role = casher_roles[0]
            cashier_role.code = "cashier"
            cashier_role.name_ar = "Cashier"
            cashier_role.save(
                using=database,
                update_fields=("code", "name_ar"),
            )
            casher_roles = casher_roles[1:]

        for casher_role in casher_roles:
            for role_permission in RolePermission.objects.using(database).filter(
                role_id=casher_role.pk,
            ):
                RolePermission.objects.using(database).get_or_create(
                    role_id=cashier_role.pk,
                    permission_id=role_permission.permission_id,
                )
            for assignment in UserRole.objects.using(database).filter(
                role_id=casher_role.pk,
            ):
                UserRole.objects.using(database).get_or_create(
                    user_id=assignment.user_id,
                    role_id=cashier_role.pk,
                    branch_id=assignment.branch_id,
                )
            casher_role.delete(using=database)

    cashier_roles = Role.objects.using(database).filter(code="cashier")
    for role in cashier_roles:
        for code in (
            "pos.open_till",
            "pos.close_till",
            "pos.print_till_report",
            "pos.transfer_orders",
        ):
            permission = Permission.objects.using(database).filter(code=code).first()
            if permission is not None:
                RolePermission.objects.using(database).get_or_create(
                    role_id=role.pk,
                    permission_id=permission.pk,
                )

    purchase_create = Permission.objects.using(database).filter(
        code="inventory.create_purchases",
    ).first()
    purchase_post = Permission.objects.using(database).filter(
        code="inventory.post_purchases",
    ).first()
    if purchase_create is not None and purchase_post is not None:
        for role_permission in RolePermission.objects.using(database).filter(
            role__rolepermission__permission=purchase_create,
            permission=purchase_post,
        ):
            role_permission.delete(using=database)

    count_permission = Permission.objects.using(database).filter(
        code="inventory.count_stocktakes",
    ).first()
    approve_permission = Permission.objects.using(database).filter(
        code="inventory.approve_stocktake",
    ).first()
    if count_permission is not None and approve_permission is not None:
        for role_permission in RolePermission.objects.using(database).filter(
            role__rolepermission__permission=approve_permission,
            permission=count_permission,
        ):
            role_permission.delete(using=database)


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0017_remove_sales_access_permission"),
    ]

    operations = [
        migrations.RunPython(
            separate_inventory_permissions,
            migrations.RunPython.noop,
        ),
    ]
