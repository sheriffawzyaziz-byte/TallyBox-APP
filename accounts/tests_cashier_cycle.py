from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from accounts.models import Permission, Role, RolePermission, UserRole
from tenancy.models import Branch, BranchMembership


class POSCycleUATSeederTests(TestCase):
    def setUp(self):
        self.branch = Branch.objects.get(is_active=True)
        self.company = self.branch.company
        for code in (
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
        ):
            Permission.objects.get_or_create(
                code=code,
                defaults={
                    "name_ar": code,
                    "module_name": "POS Authorities",
                },
            )
        self.cashier_role, _ = Role.objects.get_or_create(
            company=self.company,
            code="casher",
            defaults={"name_ar": "كاشير"},
        )
        for code in (
            "pos.open_till",
            "pos.close_till",
            "pos.print_till_report",
            "pos.transfer_orders",
        ):
            RolePermission.objects.get_or_create(
                role=self.cashier_role,
                permission=Permission.objects.get(code=code),
            )

    def test_seeder_is_idempotent_and_leaves_cashier2_without_a_role(self):
        cashier_role = self.cashier_role
        original_casher_permissions = set(
            cashier_role.rolepermission_set.values_list(
                "permission__code",
                flat=True,
            )
        )
        first_output = StringIO()
        call_command("seed_pos_cycle_uat", stdout=first_output)

        User = get_user_model()
        cashier2 = User.objects.get(username="cashier2")
        self.assertTrue(
            BranchMembership.objects.filter(
                user=cashier2,
                branch=self.branch,
                is_active=True,
                is_default=True,
            ).exists()
        )
        self.assertFalse(UserRole.objects.filter(user=cashier2).exists())
        uat_cashiers = User.objects.filter(
            username__in=("uat_cashier1", "uat_cashier2"),
        )
        self.assertEqual(uat_cashiers.count(), 2)
        for cashier in uat_cashiers:
            self.assertTrue(
                BranchMembership.objects.filter(
                    user=cashier,
                    branch=self.branch,
                    is_active=True,
                    is_default=True,
                ).exists()
            )
            password = first_output.getvalue().split(
                f"{cashier.username}: ",
                1,
            )[1].splitlines()[0]
            self.assertTrue(cashier.check_password(password))
            self.assertTrue(
                UserRole.objects.filter(
                    user=cashier,
                    role=cashier_role,
                    branch=self.branch,
                ).exists()
            )
        self.assertFalse(
            cashier_role.rolepermission_set.filter(
                permission__code__in=(
                    "pos.view_till_variance",
                ),
            ).exists()
        )
        self.assertEqual(
            set(
                cashier_role.rolepermission_set.values_list(
                    "permission__code",
                    flat=True,
                )
            ),
            original_casher_permissions,
        )
        manager_role = Role.objects.get(company=self.company, code="manager")
        self.assertTrue(
            set(
                manager_role.rolepermission_set.values_list(
                    "permission__code",
                    flat=True,
                )
            ).issuperset({
                "restaurant.access",
                "manage.manage_till",
                "restaurant.can_process_returns",
            })
        )
        self.assertTrue(User.objects.get(username="manager1").check_password(
            first_output.getvalue().split("manager1: ", 1)[1].splitlines()[0],
        ))

        manager = Role.objects.get(company=self.company, code="manager")
        manager_permissions = set(
            manager.rolepermission_set.values_list(
                "permission__code",
                flat=True,
            )
        )
        self.assertTrue({
            "pos.open_till",
            "pos.close_till",
            "pos.print_till_report",
            "pos.transfer_orders",
            "pos.view_till_variance",
        }.issubset(manager_permissions))

        second_output = StringIO()
        call_command("seed_pos_cycle_uat", stdout=second_output)

        self.assertEqual(User.objects.filter(
            username__in=(
                "cashier2",
                "manager1",
                "accountant1",
                "uat_cashier1",
                "uat_cashier2",
            ),
        ).count(), 5)
        self.assertEqual(BranchMembership.objects.filter(
            user__username__in=(
                "cashier2",
                "manager1",
                "accountant1",
                "uat_cashier1",
                "uat_cashier2",
            ),
        ).count(), 5)
        self.assertIn("Preserved existing user cashier2", second_output.getvalue())
        self.assertNotIn("cashier2: ", second_output.getvalue())
        self.assertIn("Preserved existing user uat_cashier1", second_output.getvalue())
        self.assertNotIn("uat_cashier1: ", second_output.getvalue())
        self.assertNotIn("uat_cashier2: ", second_output.getvalue())

    def test_removed_reopen_permissions_are_not_seeded_or_assigned(self):
        self.assertFalse(
            Permission.objects.filter(
                code__in=("pos.reopen_till", "pos.reopen_day"),
            ).exists()
        )
        self.assertFalse(
            RolePermission.objects.filter(
                permission__code__in=("pos.reopen_till", "pos.reopen_day"),
            ).exists()
        )
