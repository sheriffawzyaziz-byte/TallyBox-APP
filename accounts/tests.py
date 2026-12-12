from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.authorities import AUTHORITY_GROUPS
from accounts.forms import RoleCreateForm, UserUpdateForm
from accounts.models import Permission, Role, RolePermission, UserRole
from core.models import SystemSetting
from finance.models import CashBox, TillOperation, TillSession
from restaurant.models import RestaurantVoidApprovalPIN
from tenancy.models import Branch, BranchMembership, Company


class RoleManagementTests(TestCase):
    def setUp(self):
        self.staff_user = get_user_model().objects.create_user(
            username="role-manager",
            password="role-test-password",
            is_staff=True,
            is_superuser=True,
        )
        self.client.force_login(self.staff_user)
        SystemSetting.objects.create(
            company_name="Inventory enabled test",
            inventory_enabled=True,
        )

    def test_account_management_screens_render_in_arabic(self):
        role_list = self.client.get(
            reverse("role_list"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )
        self.assertContains(role_list, "الأدوار والصلاحيات")
        self.assertContains(role_list, "إنشاء دور")
        self.assertContains(role_list, "الاسم")
        self.assertContains(role_list, "الرمز")
        self.assertContains(role_list, "الصلاحيات")
        self.assertContains(role_list, "الإجراءات")

        role_create = self.client.get(
            reverse("role_create"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )
        self.assertContains(role_create, "إنشاء دور")
        self.assertContains(role_create, "اختر اسماً وراجع الصلاحيات المسندة لهذا الدور.")
        self.assertContains(role_create, "تبديل الكل")
        self.assertContains(role_create, "دخول نقطة البيع")
        self.assertContains(role_create, "إتمام المبيعات")
        self.assertContains(role_create, "عرض العملاء")
        self.assertContains(role_create, 'value="pos.access"')

        user_list = self.client.get(
            reverse("user_list"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )
        self.assertContains(user_list, "المستخدمون")
        self.assertContains(user_list, "عرض حسابات المستخدمين والأدوار المسندة إليها.")
        self.assertContains(user_list, "إنشاء مستخدم")

        Role.objects.create(
            code="cashier",
            name_ar="كاشير",
            is_active=True,
        )
        user_create = self.client.get(
            reverse("user_create"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )
        self.assertContains(user_create, "إنشاء مستخدم")
        self.assertContains(user_create, "إلغاء")
        self.assertContains(user_create, "الاسم")
        self.assertContains(user_create, "كلمة المرور")
        self.assertContains(user_create, "تأكيد كلمة المرور")
        self.assertContains(user_create, "رقم اعتماد إلغاء الإرسال")
        self.assertContains(user_create, "الأدوار")
        self.assertContains(user_create, "كاشير")

    def test_roles_screen_has_create_button_and_permission_groups(self):
        settings_response = self.client.get(reverse("settings"))
        self.assertContains(settings_response, "Roles")
        self.assertContains(settings_response, "Authorities")

        response = self.client.get(reverse("role_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Roles")
        self.assertContains(response, "Authorities")
        self.assertContains(response, "Create a role")
        self.assertContains(response, "Create Role")

        create_response = self.client.get(reverse("role_create"))

        self.assertEqual(create_response.status_code, 200)
        self.assertContains(create_response, "Create Role")
        self.assertEqual(
            len(create_response.context["groups"]),
            len(AUTHORITY_GROUPS),
        )
        dashboard_group = next(
            group
            for group in create_response.context["groups"]
            if group["key"] == "dashboard"
        )
        self.assertIn(
            "dashboard.view",
            {authority["code"] for authority in dashboard_group["permissions"]},
        )
        self.assertContains(create_response, "View dashboard")
        manage_group = next(
            group
            for group in create_response.context["groups"]
            if group["key"] == "manage"
        )
        self.assertIn(
            "manage.create_users",
            {authority["code"] for authority in manage_group["permissions"]},
        )
        self.assertContains(create_response, "Add user")
        pos_group = next(
            group
            for group in create_response.context["groups"]
            if group["key"] == "pos"
        )
        self.assertTrue(
            {
                "pos.reprint_guest_check",
                "pos.reprint_invoice",
            }.issubset(
                {authority["code"] for authority in pos_group["permissions"]}
            )
        )
        self.assertContains(create_response, "Reprint Guest Check")
        self.assertContains(create_response, "Reprint Invoice")
        restaurant_group = next(
            group
            for group in create_response.context["groups"]
            if group["key"] == "restaurant"
        )
        self.assertIn(
            "restaurant.assign_item_printers",
            {authority["code"] for authority in restaurant_group["permissions"]},
        )
        self.assertIn(
            "restaurant.manage_digital_menu",
            {authority["code"] for authority in restaurant_group["permissions"]},
        )
        self.assertContains(create_response, "Assign printers to menu items")
        self.assertContains(create_response, "Manage Digital Menu Studio")
        modified_discounts_group = next(
            group
            for group in create_response.context["groups"]
            if group["key"] == "modified_discounts"
        )
        self.assertEqual(
            {authority["code"] for authority in modified_discounts_group["permissions"]},
            {"restaurant.manage_modified_discounts"},
        )
        self.assertContains(
            create_response,
            "Open and manage Modified Discounts",
        )
        self.assertTrue(Permission.objects.exists())

    def test_create_role_can_assign_modified_discounts_access(self):
        response = self.client.post(
            reverse("role_create"),
            {
                "name": "Discount Manager",
                "permissions": ["restaurant.manage_modified_discounts"],
            },
        )

        self.assertRedirects(response, reverse("role_list"))
        role = Role.objects.get(code="discount-manager")
        self.assertTrue(
            RolePermission.objects.filter(
                role=role,
                permission__code="restaurant.manage_modified_discounts",
            ).exists()
        )

    def test_create_role_can_assign_digital_menu_studio_access(self):
        response = self.client.post(
            reverse("role_create"),
            {
                "name": "Digital Menu Manager",
                "permissions": ["restaurant.manage_digital_menu"],
            },
        )

        self.assertRedirects(response, reverse("role_list"))
        role = Role.objects.get(code="digital-menu-manager")
        self.assertTrue(
            RolePermission.objects.filter(
                role=role,
                permission__code="restaurant.manage_digital_menu",
            ).exists()
        )

    def test_inventory_permissions_are_hidden_from_role_editor_when_off(self):
        SystemSetting.objects.update(inventory_enabled=False)

        response = self.client.get(reverse("role_create"))

        self.assertEqual(response.status_code, 200)
        group_keys = {group["key"] for group in response.context["groups"]}
        self.assertNotIn("inventory", group_keys)
        report_group = next(
            group
            for group in response.context["groups"]
            if group["key"] == "reports"
        )
        report_codes = {
            authority["code"]
            for authority in report_group["permissions"]
        }
        self.assertNotIn("reports.view_inventory", report_codes)
        self.assertNotIn("reports.view_cost_adjustments", report_codes)

    def test_create_role_saves_dashboard_only_authority(self):
        response = self.client.post(
            reverse("role_create"),
            {
                "name": "Dashboard Observer",
                "permissions": ["dashboard.view"],
            },
        )

        self.assertRedirects(response, reverse("role_list"))
        role = Role.objects.get(name_ar="Dashboard Observer")
        self.assertSetEqual(
            set(
                RolePermission.objects
                .filter(role=role)
                .values_list("permission__code", flat=True)
            ),
            {"dashboard.view"},
        )

    def test_create_role_saves_add_user_authority(self):
        response = self.client.post(
            reverse("role_create"),
            {
                "name": "User Manager",
                "permissions": ["manage.create_users"],
            },
        )

        self.assertRedirects(response, reverse("role_list"))
        role = Role.objects.get(name_ar="User Manager")
        self.assertTrue(
            RolePermission.objects.filter(
                role=role,
                permission__code="manage.create_users",
            ).exists()
        )

    def test_create_role_saves_selected_authorities(self):
        response = self.client.post(
            reverse("role_create"),
            {
                "name": "Cashier",
                "permissions": ["pos.access", "pos.complete_sale"],
            },
        )
        self.assertRedirects(response, reverse("role_list"))
        role = Role.objects.get(name_ar="Cashier")
        self.assertEqual(role.code, "cashier")
        self.assertSetEqual(
            set(
                RolePermission.objects
                .filter(role=role)
                .values_list("permission__code", flat=True)
            ),
            {"pos.access", "pos.complete_sale"},
        )

    def test_role_form_rejects_purchase_or_stocktake_conflicts(self):
        for code in (
            "inventory.create_purchases",
            "inventory.post_purchases",
            "inventory.count_stocktakes",
            "inventory.approve_stocktake",
        ):
            Permission.objects.get_or_create(
                code=code,
                defaults={
                    "name_ar": code,
                    "module_name": "Inventory Authorities",
                },
            )

        purchase_form = RoleCreateForm(data={
            "name": "Purchase conflict",
            "permissions": [
                "inventory.create_purchases",
                "inventory.post_purchases",
            ],
        })
        self.assertFalse(purchase_form.is_valid())

        stocktake_form = RoleCreateForm(data={
            "name": "Stocktake conflict",
            "permissions": [
                "inventory.count_stocktakes",
                "inventory.approve_stocktake",
            ],
        })
        self.assertFalse(stocktake_form.is_valid())

    def test_each_role_has_an_edit_action(self):
        role = Role.objects.create(code="casher", name_ar="محاسب")

        response = self.client.get(reverse("role_list"))

        self.assertContains(response, "Cashier")
        self.assertNotContains(response, "محاسب")
        self.assertContains(response, reverse("role_edit", args=[role.pk]))

    def test_role_edit_and_user_role_choices_use_english_names(self):
        role = Role.objects.create(code="casher", name_ar="محاسب")
        user = get_user_model().objects.create_user(
            username="arabic-role-user",
            password="test-password",
        )
        UserRole.objects.create(user=user, role=role)

        edit_role_response = self.client.get(
            reverse("role_edit", args=[role.pk]),
        )
        self.assertContains(edit_role_response, 'value="Cashier"')
        self.assertNotContains(edit_role_response, "محاسب")

        form = UserUpdateForm(instance=user)
        self.assertEqual(
            form.fields["roles"].label_from_instance(role),
            "Cashier",
        )

    def test_edit_role_updates_its_name_and_permissions(self):
        self.client.get(reverse("role_create"))
        role = Role.objects.create(code="cashier", name_ar="Cashier")
        access = Permission.objects.get(code="pos.access")
        complete_sale = Permission.objects.get(code="pos.complete_sale")
        RolePermission.objects.create(role=role, permission=complete_sale)

        response = self.client.post(
            reverse("role_edit", args=[role.pk]),
            {
                "name": "Senior Cashier",
                "permissions": [access.code],
            },
        )

        self.assertRedirects(response, reverse("role_list"))
        role.refresh_from_db()
        self.assertEqual(role.name_ar, "Senior Cashier")
        self.assertSetEqual(
            set(
                role.rolepermission_set.values_list(
                    "permission__code",
                    flat=True,
                )
            ),
            {"pos.access"},
        )

    def test_role_name_is_required_and_unknown_permissions_are_rejected(self):
        response = self.client.post(
            reverse("role_create"),
            {"name": "", "permissions": ["unknown.permission"]},
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Role.objects.exists())

    def test_role_management_requires_admin_access(self):
        ordinary_user = get_user_model().objects.create_user(
            username="ordinary-user",
            password="ordinary-test-password",
        )
        ordinary_user.is_staff = True
        ordinary_user.save(update_fields=("is_staff",))
        self.client.force_login(ordinary_user)

        response = self.client.get(reverse("role_list"))

        self.assertEqual(response.status_code, 403)
        settings_response = self.client.get(reverse("settings"))
        self.assertEqual(settings_response.status_code, 403)

    def test_role_code_is_unique_for_repeated_role_names(self):
        Role.objects.create(code="cashier", name_ar="Existing cashier")

        response = self.client.post(
            reverse("role_create"),
            {"name": "Cashier"},
        )

        self.assertRedirects(response, reverse("role_list"))
        self.assertTrue(Role.objects.filter(code="cashier-2").exists())

    def test_create_user_assigns_selected_roles_and_hashes_password(self):
        role = Role.objects.create(code="cashier", name_ar="Cashier")
        response = self.client.post(
            reverse("user_create"),
            {
                "username": "new-cashier",
                "password1": "Strong-Unique-Password-927!",
                "password2": "Strong-Unique-Password-927!",
                "roles": [str(role.pk)],
            },
        )

        self.assertRedirects(response, reverse("user_list"))
        user = get_user_model().objects.get(username="new-cashier")
        self.assertTrue(user.check_password("Strong-Unique-Password-927!"))
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertTrue(UserRole.objects.filter(user=user, role=role).exists())

        list_response = self.client.get(reverse("user_list"))
        self.assertContains(list_response, "new-cashier")
        self.assertContains(list_response, "Cashier")
        self.assertContains(list_response, "Change password")
        self.assertContains(
            list_response,
            reverse("user_edit", args=[user.pk]),
        )
        self.assertContains(
            list_response,
            reverse("user_toggle_active", args=[user.pk]),
        )
        self.assertContains(
            list_response,
            reverse("user_delete", args=[user.pk]),
        )

    def test_admin_can_change_user_password(self):
        user = get_user_model().objects.create_user(
            username="password-change-user",
            password="Original-Password-123!",
        )
        password_change_url = reverse("user_change_password", args=[user.pk])

        page = self.client.get(password_change_url)

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "password-change-user")
        response = self.client.post(
            password_change_url,
            {
                "new_password1": "N3w!Very-Different-927",
                "new_password2": "N3w!Very-Different-927",
            },
        )

        self.assertRedirects(response, reverse("user_list"))
        user.refresh_from_db()
        self.assertTrue(user.check_password("N3w!Very-Different-927"))
        self.assertFalse(user.check_password("Original-Password-123!"))

    def test_user_creation_rejects_weak_password(self):
        role = Role.objects.create(code="cashier", name_ar="Cashier")
        response = self.client.post(
            reverse("user_create"),
            {
                "username": "weak-password-user",
                "password1": "123",
                "password2": "123",
                "roles": [str(role.pk)],
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            get_user_model().objects.filter(username="weak-password-user").exists()
        )

    def test_user_creation_requires_an_active_role(self):
        Role.objects.create(code="inactive", name_ar="Inactive", is_active=False)
        response = self.client.get(reverse("user_create"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Create an active role before adding a user.")

    def test_users_management_requires_admin_access(self):
        ordinary_user = get_user_model().objects.create_user(
            username="non-admin-user",
            password="ordinary-test-password-123",
        )
        self.client.force_login(ordinary_user)

        response = self.client.get(reverse("user_list"))

        self.assertEqual(response.status_code, 403)

    def test_role_authorities_restrict_screens_and_direct_operations(self):
        role = Role.objects.create(code="restricted-cashier", name_ar="Cashier")
        for code, name, module in (
            ("pos.access", "POS access", "POS Authorities"),
            ("pos.complete_sale", "Complete sales", "POS Authorities"),
            ("restaurant.manage_orders", "Manage orders", "Restaurant Authorities"),
            ("customers.view", "View customers", "Customer Authorities"),
        ):
            permission = Permission.objects.create(
                code=code,
                name_ar=name,
                module_name=module,
            )
            RolePermission.objects.create(role=role, permission=permission)
        cashier = get_user_model().objects.create_user(
            username="restricted-cashier-user",
            password="Strong-Unique-Password-927!",
        )
        UserRole.objects.create(user=cashier, role=role)
        self.client.force_login(cashier)

        self.assertEqual(self.client.get(reverse("restaurant:pos")).status_code, 200)
        self.assertEqual(
            self.client.get(reverse("parties") + "?type=customer").status_code,
            200,
        )
        for url in (
            reverse("products"),
            reverse("inventory"),
            reverse("payment_report"),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(
            self.client.get(reverse("till_management")).status_code,
            200,
        )
        operation_response = self.client.post(
            reverse("till_management"),
            {
                "action": "operation",
                "operation_type": "PAY_OUT",
                "amount": "1.00",
                "notes": "Unauthorized attempt",
            },
        )
        self.assertEqual(operation_response.status_code, 403)

    def test_sales_report_does_not_expose_legacy_sales_screen(self):
        user = get_user_model().objects.create_user(
            username="sales-report-user",
            password="Strong-Unique-Password-927!",
        )
        role = Role.objects.create(code="sales-report-only", name_ar="Sales report only")
        report_permission = Permission.objects.create(
            code="reports.view_sales",
            name_ar="عرض تقرير المبيعات",
            module_name="Reports Authorities",
        )
        RolePermission.objects.create(role=role, permission=report_permission)
        UserRole.objects.create(user=user, role=role)
        self.client.force_login(user)

        self.assertEqual(self.client.get(reverse("sales_report")).status_code, 200)
        self.assertEqual(self.client.get("/sales/").status_code, 404)

    def test_home_requires_restaurant_authority_instead_of_pos_authority(self):
        role = Role.objects.create(code="pos-only", name_ar="POS only")
        permission = Permission.objects.create(
            code="pos.access",
            name_ar="دخول نقطة البيع",
            module_name="POS Authorities",
        )
        RolePermission.objects.create(role=role, permission=permission)
        user = get_user_model().objects.create_user(
            username="pos-only-user",
            password="Strong-Unique-Password-927!",
        )
        UserRole.objects.create(user=user, role=role)

        response = self.client.post(
            reverse("login"),
            {
                "username": "pos-only-user",
                "password": "Strong-Unique-Password-927!",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("home"))
        home_response = self.client.get(reverse("home"))
        self.assertEqual(home_response.status_code, 403)
        dashboard_response = self.client.get(reverse("restaurant:dashboard"))
        self.assertEqual(dashboard_response.status_code, 403)

    def test_cashier_login_redirects_to_pos_without_dashboard_access(self):
        company = Company.objects.create(
            name="Cashier access company",
            slug="cashier-access-company",
        )
        branch = Branch.objects.create(
            company=company,
            code="MAIN",
            name="Main Branch",
        )
        role = Role.objects.create(
            company=company,
            code="cashier",
            name_ar="Cashier",
        )
        permissions = [
            Permission.objects.create(
                code=code,
                name_ar=code,
                module_name="POS Authorities",
            )
            for code in ("pos.access", "restaurant.manage_orders")
        ]
        RolePermission.objects.bulk_create([
            RolePermission(role=role, permission=permission)
            for permission in permissions
        ])
        cashier = get_user_model().objects.create_user(
            username="pos-cashier-login",
            password="Strong-Unique-Password-927!",
        )
        BranchMembership.objects.create(
            user=cashier,
            branch=branch,
            is_default=True,
        )
        UserRole.objects.create(
            user=cashier,
            role=role,
            branch=branch,
        )

        login_response = self.client.post(
            reverse("login"),
            {
                "username": "pos-cashier-login",
                "password": "Strong-Unique-Password-927!",
            },
        )

        self.assertRedirects(
            login_response,
            reverse("home"),
            fetch_redirect_response=False,
        )
        home_response = self.client.get(reverse("home"))
        self.assertRedirects(
            home_response,
            reverse("restaurant:pos"),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            self.client.get(reverse("restaurant:dashboard")).status_code,
            403,
        )
        pos_response = self.client.get(reverse("restaurant:pos"))
        self.assertEqual(pos_response.status_code, 200)
        self.assertNotContains(
            pos_response,
            f'href="{reverse("restaurant:dashboard")}"',
        )

    def test_dashboard_authority_keeps_home_redirect_on_dashboard(self):
        company = Company.objects.create(
            name="Dashboard access company",
            slug="dashboard-access-company",
        )
        branch = Branch.objects.create(
            company=company,
            code="MAIN",
            name="Main Branch",
        )
        role = Role.objects.create(
            company=company,
            code="dashboard-manager",
            name_ar="Dashboard manager",
        )
        permission = Permission.objects.create(
            code="dashboard.view",
            name_ar="View dashboard",
            module_name="Dashboard Authorities",
        )
        RolePermission.objects.create(role=role, permission=permission)
        manager = get_user_model().objects.create_user(
            username="dashboard-manager-login",
            password="Strong-Unique-Password-927!",
        )
        BranchMembership.objects.create(
            user=manager,
            branch=branch,
            is_default=True,
        )
        UserRole.objects.create(
            user=manager,
            role=role,
            branch=branch,
        )
        self.client.force_login(manager)

        response = self.client.get(reverse("home"))

        self.assertRedirects(
            response,
            reverse("restaurant:dashboard"),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            self.client.get(reverse("restaurant:dashboard")).status_code,
            200,
        )

    def test_restaurant_access_home_redirects_to_orders(self):
        company = Company.objects.create(
            name="Restaurant access company",
            slug="restaurant-access-company",
        )
        branch = Branch.objects.create(
            company=company,
            code="MAIN",
            name="Main Branch",
        )
        role = Role.objects.create(
            company=company,
            code="restaurant-user",
            name_ar="Restaurant user",
        )
        permission = Permission.objects.create(
            code="restaurant.access",
            name_ar="Access restaurant",
            module_name="Restaurant Authorities",
        )
        RolePermission.objects.create(role=role, permission=permission)
        restaurant_user = get_user_model().objects.create_user(
            username="restaurant-access-login",
            password="Strong-Unique-Password-927!",
        )
        BranchMembership.objects.create(
            user=restaurant_user,
            branch=branch,
            is_default=True,
        )
        UserRole.objects.create(
            user=restaurant_user,
            role=role,
            branch=branch,
        )
        self.client.force_login(restaurant_user)

        response = self.client.get(reverse("home"))

        self.assertRedirects(
            response,
            reverse("restaurant:orders"),
            fetch_redirect_response=False,
        )

    def test_home_denies_users_without_screen_authorities(self):
        user = get_user_model().objects.create_user(
            username="no-authorities-user",
            password="Strong-Unique-Password-927!",
        )
        self.client.force_login(user)

        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 403)

    def test_role_authorities_restrict_inventory_adjustment_posts(self):
        cashier = get_user_model().objects.create_user(
            username="no-inventory-authority",
            password="Strong-Unique-Password-927!",
        )
        self.client.force_login(cashier)

        response = self.client.post(
            reverse("inventory_spot_check"),
            {"actual_1": "100"},
        )

        self.assertEqual(response.status_code, 403)

    def test_role_manager_cannot_grant_authorities_they_do_not_have(self):
        role = Role.objects.create(code="limited-role-creator", name_ar="Role creator")
        for code in ("manage.create_roles", "inventory.view"):
            permission = Permission.objects.create(
                code=code,
                name_ar=code,
                module_name="Manage Authorities",
            )
            RolePermission.objects.create(role=role, permission=permission)
        user = get_user_model().objects.create_user(
            username="limited-role-creator-user",
            password="Strong-Unique-Password-927!",
        )
        UserRole.objects.create(user=user, role=role)
        self.client.force_login(user)

        page = self.client.get(reverse("role_create"))
        self.assertEqual(page.status_code, 200)
        available_codes = {
            code
            for code, _ in page.context["form"].fields["permissions"].choices
        }
        self.assertIn("inventory.view", available_codes)
        self.assertNotIn(
            "manage.edit_settings",
            available_codes,
        )
        response = self.client.post(
            reverse("role_create"),
            {
                "name": "Escalation attempt",
                "permissions": ["manage.edit_settings"],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Role.objects.filter(name_ar="Escalation attempt").exists())

    def test_edit_user_updates_roles_and_can_remove_all_authorities(self):
        role = Role.objects.create(
            code="cashier",
            name_ar="Cashier",
            is_active=False,
        )
        user = get_user_model().objects.create_user(
            username="editable-user",
            password="ordinary-test-password-123",
        )
        UserRole.objects.create(user=user, role=role)
        permission = Permission.objects.create(
            code="pos.access",
            name_ar="دخول نقطة البيع",
            module_name="POS Authorities",
        )
        RolePermission.objects.create(role=role, permission=permission)
        edit_page = self.client.get(reverse("user_edit", args=[user.pk]))
        self.assertContains(edit_page, "Access POS")
        self.assertContains(edit_page, "Manager approval PIN")
        self.assertContains(edit_page, "Leave blank to keep the current PIN")
        self.assertContains(edit_page, 'name="void_approval_pin"')
        self.assertContains(edit_page, 'type="password"')
        edit_page_ar = self.client.get(
            reverse("user_edit", args=[user.pk]),
            HTTP_ACCEPT_LANGUAGE="ar",
        )
        self.assertContains(edit_page_ar, "دخول نقطة البيع")
        self.assertContains(edit_page_ar, "صلاحيات نقطة البيع")
        self.assertIn(
            role,
            edit_page.context["form"].fields["roles"].queryset,
        )

        response = self.client.post(
            reverse("user_edit", args=[user.pk]),
            {
                "username": "editable-user-renamed",
                "is_active": "on",
                "void_approval_pin": "4826",
            },
        )

        self.assertRedirects(response, reverse("user_list"))
        user.refresh_from_db()
        self.assertEqual(user.username, "editable-user-renamed")
        self.assertEqual(user.role_assignments.count(), 0)
        approval_pin = RestaurantVoidApprovalPIN.objects.get(user=user)
        self.assertTrue(approval_pin.check_pin("4826"))
        self.assertNotEqual(approval_pin.pin_hash, "4826")

        approval_pin.failed_attempts = 3
        approval_pin.save(update_fields=("failed_attempts",))
        change_pin_response = self.client.post(
            reverse("user_edit", args=[user.pk]),
            {
                "username": "editable-user-renamed",
                "is_active": "on",
                "void_approval_pin": "7391",
            },
        )

        self.assertRedirects(change_pin_response, reverse("user_list"))
        approval_pin.refresh_from_db()
        self.assertFalse(approval_pin.check_pin("4826"))
        self.assertTrue(approval_pin.check_pin("7391"))
        self.assertEqual(approval_pin.failed_attempts, 0)
        self.assertIsNone(approval_pin.locked_until)
        edit_page = self.client.get(reverse("user_edit", args=[user.pk]))
        self.assertNotContains(edit_page, "7391")

        keep_pin_response = self.client.post(
            reverse("user_edit", args=[user.pk]),
            {
                "username": "editable-user-renamed",
                "is_active": "on",
                "void_approval_pin": "",
            },
        )
        self.assertRedirects(keep_pin_response, reverse("user_list"))
        approval_pin.refresh_from_db()
        self.assertTrue(approval_pin.check_pin("7391"))

    def test_user_can_be_frozen_and_reactivated_by_admin(self):
        user = get_user_model().objects.create_user(
            username="freeze-user",
            password="ordinary-test-password-123",
        )

        freeze_response = self.client.post(
            reverse("user_toggle_active", args=[user.pk]),
        )
        user.refresh_from_db()
        self.assertRedirects(freeze_response, reverse("user_list"))
        self.assertFalse(user.is_active)

        self.client.post(reverse("user_toggle_active", args=[user.pk]))
        user.refresh_from_db()
        self.assertTrue(user.is_active)

    def test_user_delete_preserves_till_audit_records(self):
        user = get_user_model().objects.create_user(
            username="deletable-user",
            password="ordinary-test-password-123",
        )
        cashbox = CashBox.objects.create(name="User deletion cashbox")
        session = TillSession.objects.create(
            cashbox=cashbox,
            branch_name="Audit branch",
            branch_reference="AUDIT",
            opened_by=user,
        )
        operation = TillOperation.objects.create(
            till_session=session,
            operation_type="DRAWER_OPEN",
            created_by=user,
        )

        response = self.client.post(reverse("user_delete", args=[user.pk]))

        self.assertRedirects(response, reverse("user_list"))
        self.assertFalse(get_user_model().objects.filter(pk=user.pk).exists())
        session.refresh_from_db()
        operation.refresh_from_db()
        self.assertIsNone(session.opened_by)
        self.assertIsNone(operation.created_by)
        self.assertIn("Deleted user", str(session))

    def test_user_delete_is_blocked_when_closed_till_needs_attribution(self):
        user = get_user_model().objects.create_user(
            username="closed-till-user",
            password="ordinary-test-password-123",
        )
        cashbox = CashBox.objects.create(name="Closed till attribution cashbox")
        session = TillSession.objects.create(
            cashbox=cashbox,
            branch_name="Audit branch",
            branch_reference="AUDIT",
            opened_by=user,
            closed_by=user,
            status="CLOSED",
            closing_amount=Decimal("10.00"),
            expected_amount=Decimal("10.00"),
            variance=Decimal("0.00"),
            closed_at=timezone.now(),
        )

        response = self.client.post(
            reverse("user_delete", args=[user.pk]),
            follow=True,
        )

        self.assertTrue(get_user_model().objects.filter(pk=user.pk).exists())
        session.refresh_from_db()
        self.assertEqual(session.opened_by, user)
        self.assertEqual(session.closed_by, user)
        self.assertContains(
            response,
            "This user is linked to closed operational records and cannot be deleted.",
        )

    def test_admin_cannot_freeze_or_delete_the_last_active_superuser(self):
        freeze_response = self.client.post(
            reverse("user_toggle_active", args=[self.staff_user.pk]),
        )
        delete_response = self.client.post(
            reverse("user_delete", args=[self.staff_user.pk]),
        )

        self.assertRedirects(freeze_response, reverse("user_list"))
        self.assertRedirects(delete_response, reverse("user_list"))
        self.assertTrue(
            get_user_model().objects.filter(
                pk=self.staff_user.pk,
                is_active=True,
            ).exists()
        )
