from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils.crypto import get_random_string

from accounts.models import Permission, Role, RolePermission, UserRole
from tenancy.models import Branch, BranchMembership


MANAGER_PERMISSIONS = (
    "pos.open_till",
    "pos.close_till",
    "pos.print_till_report",
    "pos.transfer_orders",
    "pos.view_till_variance",
    "pos.access",
    "pos.open_day",
    "pos.end_of_day",
    "restaurant.manage_orders",
    "reports.view_tills",
    "restaurant.access",
    "manage.manage_till",
    "restaurant.can_process_returns",
)
ACCOUNTANT_PERMISSIONS = (
    "pos.print_till_report",
    "pos.view_till_variance",
    "reports.view_tills",
)


class Command(BaseCommand):
    help = "Dev-only POS cashier-cycle UAT data seeder; exclude from client delivery."

    def handle(self, *args, **options):
        branches = list(Branch.objects.filter(is_active=True).select_related("company"))
        if len(branches) != 1:
            raise CommandError(
                "Expected exactly one active branch; select the UAT branch explicitly."
            )
        branch = branches[0]
        if branch.code != "MAIN":
            raise CommandError("Expected the active UAT branch to be MAIN.")
        User = get_user_model()
        credentials = []

        with transaction.atomic():
            try:
                cashier_role = Role.objects.filter(
                    company=branch.company,
                    code__in=("cashier", "casher"),
                ).first()
                if cashier_role is None:
                    raise Role.DoesNotExist
            except Role.DoesNotExist as error:
                raise CommandError(
                    "The existing casher role is required for UAT accounts."
                ) from error

            manager_role, _ = Role.objects.get_or_create(
                company=branch.company,
                code="manager",
                defaults={"name_ar": "Manager"},
            )
            accountant_role, _ = Role.objects.get_or_create(
                company=branch.company,
                code="accountant",
                defaults={"name_ar": "Accountant"},
            )
            self._assign_permissions(manager_role, MANAGER_PERMISSIONS)
            self._assign_permissions(accountant_role, ACCOUNTANT_PERMISSIONS)

            for username, role in (
                ("cashier2", None),
                ("manager1", manager_role),
                ("accountant1", accountant_role),
                ("uat_cashier1", cashier_role),
                ("uat_cashier2", cashier_role),
            ):
                user, created = User.objects.get_or_create(
                    username=username,
                    defaults={"email": f"{username}@uat.invalid"},
                )
                if not created:
                    self.stdout.write(
                        f"Preserved existing user {username}; no changes made."
                    )
                    continue

                password = get_random_string(24)
                user.set_password(password)
                user.save(update_fields=("password",))
                BranchMembership.objects.get_or_create(
                    user=user,
                    branch=branch,
                    defaults={
                        "is_active": True,
                        "is_default": True,
                    },
                )
                if role is not None:
                    UserRole.objects.create(
                        user=user,
                        role=role,
                        branch=branch,
                    )
                credentials.append((username, password))

        for username, password in credentials:
            self.stdout.write(self.style.SUCCESS(f"{username}: {password}"))

    @staticmethod
    def _assign_permissions(role, permission_codes):
        for code in permission_codes:
            try:
                permission = Permission.objects.get(code=code, is_active=True)
            except Permission.DoesNotExist as error:
                raise CommandError(
                    f"Required permission {code} is missing or inactive."
                ) from error
            RolePermission.objects.get_or_create(
                role=role,
                permission=permission,
            )
