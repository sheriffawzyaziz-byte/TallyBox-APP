import sqlite3
import tempfile
import zipfile
from decimal import Decimal
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.utils import timezone
from django.utils import translation

from accounts.models import (
    Permission,
    Role,
    RolePermission,
    UserRole,
)
from core.forms import SystemSettingForm
from core.middleware import PrintLanguageMiddleware
from core.models import SystemSetting
from inventory.features import inventory_enabled
from purchases.models import PurchaseInvoice
from sales.models import SalesInvoice
from tenancy.models import Branch, BranchMembership


class PrintLanguageMiddlewareTests(TestCase):
    def test_financial_print_routes_use_configured_print_language(self):
        SystemSetting.objects.create(
            company_name="Print language test",
            print_language="ar",
        )
        observed_languages = []

        def capture_language(request):
            observed_languages.append(translation.get_language())
            return HttpResponse()

        middleware = PrintLanguageMiddleware(capture_language)
        paths = (
            "/reports/sales/?print=1",
            "/finance/till/12/receipt/",
            "/finance/till/operation/14/slip/",
            "/finance/till/12/report/",
            "/pos/end-of-day/9/",
            "/restaurant/orders/3/guest-check/",
            "/restaurant/orders/3/invoice/print/",
            "/restaurant/payments/4/receipt/",
            "/restaurant/returns/5/receipt/",
        )

        for path in paths:
            with self.subTest(path=path), translation.override("en"):
                request = RequestFactory().get(path)
                response = middleware(request)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(observed_languages[-1], "ar")
                self.assertEqual(request.LANGUAGE_CODE, "ar")
                self.assertEqual(translation.get_language(), "en")

    def test_report_screen_does_not_override_interface_language(self):
        SystemSetting.objects.create(
            company_name="Print language test",
            print_language="ar",
        )
        observed_languages = []
        middleware = PrintLanguageMiddleware(
            lambda request: observed_languages.append(
                translation.get_language(),
            ) or HttpResponse(),
        )

        with translation.override("en"):
            middleware(RequestFactory().get("/reports/sales/"))

        self.assertEqual(observed_languages, ["en"])

    def test_non_print_route_keeps_active_interface_language(self):
        observed_languages = []
        middleware = PrintLanguageMiddleware(
            lambda request: observed_languages.append(
                translation.get_language(),
            ) or HttpResponse(),
        )

        with translation.override("en"):
            middleware(RequestFactory().get("/manage/users/"))

        self.assertEqual(observed_languages, ["en"])


class DemoSeedDataTests(TestCase):
    def test_seed_command_requires_explicit_confirmation(self):
        with self.assertRaisesMessage(CommandError, "--confirm-demo"):
            call_command("seed_demo_data", stdout=StringIO())

        self.assertFalse(SystemSetting.objects.exists())

    def test_seed_command_refuses_non_demo_operational_data(self):
        SystemSetting.objects.create(company_name="Existing Store")

        with self.assertRaisesMessage(CommandError, "non-demo system settings"):
            call_command(
                "seed_demo_data",
                confirm_demo=True,
                stdout=StringIO(),
            )

        self.assertEqual(
            SystemSetting.objects.get().company_name,
            "Existing Store",
        )

    def test_seed_command_is_repeatable_and_posts_demo_transactions(self):
        call_command(
            "seed_demo_data",
            confirm_demo=True,
            stdout=StringIO(),
        )
        first_counts = self._demo_counts()

        call_command(
            "seed_demo_data",
            confirm_demo=True,
            stdout=StringIO(),
        )

        self.assertEqual(self._demo_counts(), first_counts)
        self.assertFalse(
            SalesInvoice.objects.filter(
                invoice_no="DEMO-SALE-001"
            ).exists()
        )
        self.assertTrue(
            PurchaseInvoice.objects.get(
                invoice_no="DEMO-PUR-001"
            ).is_posted
        )

    @staticmethod
    def _demo_counts():
        from finance.models import CashMovement
        from inventory.models import InventoryMovement
        from parties.models import Party
        from products.models import Product
        from purchases.models import PurchaseInvoice
        from sales.models import SalesInvoice

        return (
            Product.objects.filter(product_code__startswith="DEMO-").count(),
            Party.objects.filter(name__startswith="DEMO - ").count(),
            PurchaseInvoice.objects.filter(
                invoice_no__startswith="DEMO-"
            ).count(),
            SalesInvoice.objects.filter(
                invoice_no__startswith="DEMO-"
            ).count(),
            InventoryMovement.objects.filter(
                reference_no__startswith="DEMO-"
            ).count(),
            CashMovement.objects.filter(
                reference_no__startswith="DEMO-"
            ).count(),
        )


class SystemBrandTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_superuser(
            username="brand-admin",
            password="Complex-Admin-Password-937!",
        )
        self.client.force_login(user)

    def get_home_dashboard(self):
        response = self.client.get(reverse("home"), follow=True)
        self.assertEqual(
            response.redirect_chain,
            [(reverse("restaurant:dashboard"), 302)],
        )
        return response

    def test_dashboard_and_pos_are_linked_in_navigation(self):
        for route_name, navigation_route, label in (
            ("home", "restaurant:dashboard", "Dashboard"),
            ("restaurant:pos", "restaurant:pos", "Point of Sale"),
        ):
            response = (
                self.get_home_dashboard()
                if route_name == "home"
                else self.client.get(reverse(route_name))
            )
            self.assertEqual(response.status_code, 200)
            self.assertContains(
                response,
                f'href="{reverse(navigation_route)}"',
            )
            self.assertContains(response, label)

    def test_brand_name_setting_is_used_across_the_site(self):
        setting = SystemSetting.objects.create(
            brand_name="Northstar",
            company_name="Northstar Trading",
        )

        for url in (reverse("home"), reverse("settings")):
            response = (
                self.get_home_dashboard()
                if url == reverse("home")
                else self.client.get(url)
            )
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "Northstar")

        setting.brand_name = "Northstar Retail"
        setting.save(update_fields=["brand_name"])
        response = self.get_home_dashboard()
        self.assertContains(response, "Northstar Retail")
        self.assertNotContains(response, "MN&amp;MO")

    def test_settings_page_exposes_print_payment_and_timeout_controls(self):
        response = self.client.get(reverse("settings"))

        self.assertEqual(response.status_code, 200)
        for section in (
            "business",
            "sales-rules",
            "customer-ordering",
            "payments-print",
            "sessions-returns",
            "end-of-day",
            "inventory-settings",
            "cashbox-setup",
        ):
            self.assertContains(response, f'id="{section}"')
        self.assertContains(response, "Branch cash box")
        self.assertContains(response, "selected automatically when a till opens")
        self.assertContains(response, reverse("cashbox_management"))
        self.assertContains(response, "settings-nav")
        self.assertContains(response, "settings-savebar")
        self.assertContains(response, "settings-payment-methods")
        self.assertContains(response, "settings-payment-method-options")
        self.assertContains(response, "Enable VAT for all sales")
        self.assertContains(response, "Charge %")
        self.assertContains(response, "Enable Charge for all sales")
        self.assertContains(response, "Enable self-ordering")
        self.assertContains(
            response,
            "When disabled, the menu remains view-only.",
        )
        self.assertContains(
            response,
            "Applies to all new sales and restaurant orders for this company.",
        )
        self.assertContains(
            response,
            "Applies to all new sales; for restaurant orders, applies only to Dine in.",
        )
        self.assertContains(response, 'id="manual-backup-form"')
        self.assertContains(response, "Print Language")
        self.assertContains(response, "Receipt Header")
        self.assertContains(response, "Receipt Footer")
        self.assertContains(response, "Invoice Title")
        self.assertContains(response, "Inactive Users Logout")
        self.assertContains(response, "Limited Return Period")
        self.assertContains(response, "Max return time")
        self.assertContains(response, "MIN")
        return_window_field = response.context["form"]["return_window_minutes"]
        self.assertEqual(
            return_window_field.field.widget.attrs["type"],
            "number",
        )
        self.assertEqual(return_window_field.field.widget.attrs["min"], 1)
        self.assertEqual(return_window_field.field.widget.attrs["max"], 1440)
        self.assertContains(response, "Auto End of Day")
        self.assertContains(response, "Enable inventory management")
        self.assertNotContains(response, "Block sales below zero stock")
        self.assertNotIn(
            "inventory_block_negative_stock",
            SystemSettingForm().fields,
        )
        self.assertContains(response, "24-hour")
        self.assertContains(response, "multipart/form-data")

    def test_settings_form_saves_payment_print_and_timeout_values(self):
        response = self.client.post(
            reverse("settings"),
            {
                "brand_name": "Northstar",
                "company_name": "Northstar Trading",
                "address": "",
                "phone": "",
                "branch_name": "Main",
                "branch_reference": "MAIN",
                "currency": "EGP",
                "vat_rate": "14.00",
                "charge_rate": "12.00",
                "cashier_max_discount": "5.00",
                "manager_max_discount": "15.00",
                "minimum_profit_margin": "10.00",
                "default_vat_enabled": "on",
                "default_charge_enabled": "on",
                "default_language": "en",
                "enable_self_ordering": "on",
                "payment_methods": ["card"],
                "print_language": "ar",
                "receipt_header": "Welcome",
                "receipt_footer": "Thank you",
                "invoice_title": "Tax invoice",
                "inactive_users_logout_minutes": "15",
                "limited_return_period": "2",
                "limited_return_period_unit": "hours",
                "return_window_minutes": "30",
                "auto_end_of_day": "on",
                "auto_end_of_day_time": "23:30",
                "inventory_enabled": "on",
            },
        )

        self.assertRedirects(response, reverse("settings"))
        setting = SystemSetting.objects.get()
        self.assertEqual(setting.brand_name, "Northstar")
        self.assertEqual(setting.payment_methods, ["card"])
        self.assertEqual(setting.charge_rate, Decimal("12.00"))
        self.assertTrue(setting.default_charge_enabled)
        self.assertTrue(setting.enable_self_ordering)
        self.assertEqual(setting.default_language, "en")
        self.assertEqual(setting.print_language, "ar")
        self.assertEqual(setting.receipt_header, "Welcome")
        self.assertEqual(setting.receipt_footer, "Thank you")
        self.assertEqual(setting.invoice_title, "Tax invoice")
        self.assertEqual(setting.inactive_users_logout_minutes, 15)
        self.assertEqual(setting.limited_return_period, 2)
        self.assertEqual(setting.limited_return_period_unit, "hours")
        self.assertEqual(setting.return_window_minutes, 30)
        self.assertTrue(setting.auto_end_of_day)
        self.assertEqual(setting.auto_end_of_day_time.strftime("%H:%M"), "23:30")
        self.assertTrue(setting.inventory_enabled)
        self.assertTrue(setting.inventory_block_negative_stock)
        branch = Branch.objects.get()
        self.assertEqual(branch.name, "Main")
        self.assertEqual(branch.code, "MAIN")
        self.assertEqual(branch.company.name, "Northstar Trading")
        from restaurant.models import AuditLog

        audit_event = AuditLog.objects.get(
            action="RETURN_WINDOW_CHANGED",
            entity_id=setting.pk,
        )
        self.assertEqual(audit_event.actor.username, "brand-admin")
        self.assertEqual(audit_event.before["return_window_minutes"], 60)
        self.assertEqual(audit_event.after["return_window_minutes"], 30)
        self.assertTrue(audit_event.created_at)
        self.assertTrue(timezone.is_aware(audit_event.created_at))

    def test_return_window_setting_rejects_values_outside_1_to_1440(self):
        for value in ("0", "-5", "1441", "text"):
            with self.subTest(value=value):
                form = SystemSettingForm(data={
                    "return_window_minutes": value,
                })
                self.assertFalse(form.is_valid())
                self.assertIn("return_window_minutes", form.errors)
                self.assertEqual(
                    form.errors["return_window_minutes"],
                    ["Enter a whole number from 1 to 1440 minutes."],
                )

    def test_cashier_cannot_change_return_window_setting(self):
        branch = Branch.objects.first()
        setting = SystemSetting.objects.create(
            company=branch.company,
            company_name=branch.company.name,
            return_window_minutes=60,
        )
        cashier = get_user_model().objects.create_user(
            username="return-window-cashier",
            password="unused-test-password",
        )
        role = Role.objects.create(
            company=branch.company,
            code="casher",
            name_ar="Casher",
        )
        permission, _ = Permission.objects.get_or_create(
            code="pos.access",
            defaults={"name_ar": "Access POS", "module_name": "POS"},
        )
        RolePermission.objects.get_or_create(role=role, permission=permission)
        BranchMembership.objects.get_or_create(
            user=cashier,
            branch=branch,
            defaults={"is_default": True},
        )
        UserRole.objects.create(user=cashier, role=role, branch=branch)
        self.client.force_login(cashier)

        response = self.client.post(
            reverse("settings"),
            {"return_window_minutes": "30"},
        )
        self.assertEqual(response.status_code, 403)
        setting.refresh_from_db()
        self.assertEqual(setting.return_window_minutes, 60)
        setting.refresh_from_db()
        self.assertEqual(setting.return_window_minutes, 60)

    def test_inventory_switch_is_off_by_default_and_changes_on_next_request(self):
        self.assertFalse(inventory_enabled())
        setting = SystemSetting.objects.create(
            company_name="Northstar Trading",
            inventory_enabled=False,
        )
        data = {
            "brand_name": "Northstar",
            "company_name": "Northstar Trading",
            "address": "",
            "phone": "",
            "branch_name": "Main",
            "branch_reference": "MAIN",
            "currency": "EGP",
            "vat_rate": "14.00",
            "charge_rate": "0.00",
            "cashier_max_discount": "5.00",
            "manager_max_discount": "15.00",
            "minimum_profit_margin": "10.00",
            "default_language": "en",
            "payment_methods": ["cash"],
            "print_language": "en",
            "receipt_header": "",
            "receipt_footer": "",
            "invoice_title": "",
            "inactive_users_logout_minutes": "0",
            "limited_return_period": "0",
            "limited_return_period_unit": "days",
            "inventory_enabled": "on",
        }

        response = self.client.post(reverse("settings"), data)

        self.assertRedirects(response, reverse("settings"))
        setting.refresh_from_db()
        self.assertTrue(setting.inventory_enabled)
        self.assertTrue(inventory_enabled())
        response = self.get_home_dashboard()
        self.assertContains(response, f'href="{reverse("inventory")}"')
        self.assertContains(response, f'href="{reverse("purchases")}"')

        data.pop("inventory_enabled")
        response = self.client.post(reverse("settings"), data)
        self.assertRedirects(response, reverse("settings"))
        setting.refresh_from_db()
        self.assertFalse(setting.inventory_enabled)
        self.assertFalse(inventory_enabled())
        response = self.get_home_dashboard()
        self.assertNotContains(response, f'href="{reverse("inventory")}"')
        self.assertNotContains(response, f'href="{reverse("purchases")}"')

    def test_dashboard_reads_inventory_setting_once_per_request(self):
        SystemSetting.objects.create(
            company_name="Northstar Trading",
            inventory_enabled=True,
        )

        home_response = self.client.get(reverse("home"))
        self.assertEqual(home_response.status_code, 302)
        self.assertEqual(
            home_response["Location"],
            reverse("restaurant:dashboard"),
        )
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(home_response["Location"])

        self.assertEqual(response.status_code, 200)
        setting_queries = [
            query
            for query in queries
            if "core_systemsetting" in query["sql"].lower()
        ]
        helper_queries = [
            query
            for query in setting_queries
            if "limit 2" in query["sql"].lower()
        ]
        self.assertEqual(len(helper_queries), 1)
        self.assertEqual(len(setting_queries), 4)

    def test_inventory_navigation_and_dashboard_stock_alerts_are_hidden_when_off(self):
        SystemSetting.objects.create(
            company_name="Northstar Trading",
            inventory_enabled=False,
        )

        response = self.get_home_dashboard()

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'href="{reverse("products")}"')
        self.assertContains(response, "Ingredients")
        self.assertNotContains(response, reverse("inventory"))
        self.assertNotContains(response, reverse("inventory_report"))
        self.assertNotContains(response, reverse("cost_adjustment_history"))
        self.assertNotContains(response, "Stock alerts")

    def test_user_without_settings_permission_cannot_toggle_inventory(self):
        user = get_user_model().objects.create_user(
            username="no-settings-permission",
            password="h3-test-password",
        )
        branch = Branch.objects.first()
        role = Role.objects.create(
            code="settings-viewer",
            name_ar="Settings viewer",
            company=branch.company,
        )
        permission, _ = Permission.objects.get_or_create(
            code="manage.view_settings",
            defaults={
                "name_ar": "View settings",
                "module_name": "Manage",
            },
        )
        RolePermission.objects.create(role=role, permission=permission)
        BranchMembership.objects.get_or_create(
            user=user,
            branch=branch,
            defaults={"is_default": True},
        )
        UserRole.objects.create(user=user, role=role, branch=branch)
        setting = SystemSetting.objects.create(
            company_name="Northstar Trading",
            inventory_enabled=False,
            company=branch.company,
        )
        self.client.force_login(user)

        response = self.client.post(
            reverse("settings"),
            {"inventory_enabled": "on"},
        )

        self.assertEqual(response.status_code, 403)
        setting.refresh_from_db()
        self.assertFalse(setting.inventory_enabled)

    def test_auto_end_of_day_requires_a_time_when_enabled(self):
        response = self.client.post(
            reverse("settings"),
            {
                "brand_name": "Northstar",
                "company_name": "Northstar Trading",
                "address": "",
                "phone": "",
                "branch_name": "Main",
                "branch_reference": "MAIN",
                "currency": "EGP",
                "vat_rate": "14.00",
                "charge_rate": "12.00",
                "cashier_max_discount": "5.00",
                "manager_max_discount": "15.00",
                "minimum_profit_margin": "10.00",
                "default_vat_enabled": "on",
                "default_charge_enabled": "on",
                "default_language": "ar",
                "payment_methods": ["cash"],
                "print_language": "en",
                "receipt_header": "",
                "receipt_footer": "",
                "invoice_title": "",
                "inactive_users_logout_minutes": "0",
                "limited_return_period": "0",
                "limited_return_period_unit": "days",
                "auto_end_of_day": "on",
                "auto_end_of_day_time": "",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter the automatic end-of-day time in 24-hour format.")
        self.assertFalse(SystemSetting.objects.exists())

    def test_inactive_users_are_logged_out_after_configured_timeout(self):
        SystemSetting.objects.create(
            company_name="Northstar",
            inactive_users_logout_minutes=1,
        )
        session = self.client.session
        session["last_activity_timestamp"] = timezone.now().timestamp() - 61
        session.save()

        response = self.client.get(reverse("settings"))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "/accounts/login/")
        self.assertNotIn("_auth_user_id", self.client.session)


class ManualBackupTests(TransactionTestCase):
    def setUp(self):
        user = get_user_model().objects.create_superuser(
            username="backup-admin",
            password="test-password",
        )
        self.client.force_login(user)

    def test_manual_backup_downloads_unique_verified_archives(self):
        import subprocess
        from django.db import connection as default_connection

        db_vendor = default_connection.vendor
        with tempfile.TemporaryDirectory() as temp_dir:
            base_dir = Path(temp_dir)
            media_root = base_dir / "media"
            media_root.mkdir()
            (media_root / "logo.png").write_bytes(b"test-logo")

            with override_settings(BASE_DIR=base_dir, MEDIA_ROOT=media_root):
                first_response = self.client.post(reverse("manual_backup"))
                self.assertEqual(first_response.status_code, 200)
                first_filename = first_response.filename
                first_response.close()

                second_response = self.client.post(reverse("manual_backup"))
                self.assertEqual(second_response.status_code, 200)
                second_filename = second_response.filename
                second_response.close()

            self.assertNotEqual(first_filename, second_filename)
            for filename in (first_filename, second_filename):
                archive_path = base_dir / "backups" / "manual" / filename
                self.assertTrue(archive_path.is_file())
                with zipfile.ZipFile(archive_path) as archive:
                    self.assertIsNone(archive.testzip())
                    if db_vendor == "postgresql":
                        self.assertIn("db.dump", archive.namelist())
                        self.assertIn("media/logo.png", archive.namelist())
                        with tempfile.TemporaryDirectory() as verify_dir:
                            dump_path = Path(verify_dir) / "db.dump"
                            dump_path.write_bytes(archive.read("db.dump"))
                            self.assertGreater(dump_path.stat().st_size, 0)
                            result = subprocess.run(
                                ["pg_restore", "--list", str(dump_path)],
                                capture_output=True,
                                text=True,
                            )
                            self.assertEqual(result.returncode, 0, result.stderr)
                            self.assertIn("auth_user", result.stdout)
                        continue
                    self.assertIn("db.sqlite3", archive.namelist())
                    self.assertIn("media/logo.png", archive.namelist())
                    with tempfile.TemporaryDirectory() as verify_dir:
                        database_path = Path(verify_dir) / "db.sqlite3"
                        database_path.write_bytes(archive.read("db.sqlite3"))
                        connection = sqlite3.connect(database_path)
                        try:
                            self.assertEqual(
                                connection.execute(
                                    "PRAGMA integrity_check"
                                ).fetchone()[0],
                                "ok",
                            )
                        finally:
                            connection.close()


class ThemeShellTests(TestCase):
    def test_login_uses_local_theme_assets_and_app_shell_markup(self):
        response = self.client.get(reverse("login"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "css/tokens.css")
        self.assertContains(response, "css/bootstrap-icons.css")
        self.assertContains(response, "tb-shell")
        self.assertContains(response, "tb-topbar")
        self.assertNotContains(response, "tb-topbar-brand-name")
        self.assertContains(response, 'class="logo tb-brand"')
        self.assertContains(response, "tb-sidebar")
        self.assertContains(response, 'class="tb-theme-switch theme-toggle"')
        self.assertContains(response, "Light mode")
        self.assertContains(response, "Dark mode")
        self.assertNotContains(response, "fonts.googleapis.com")
        self.assertNotContains(response, "cdn.jsdelivr.net/npm/bootstrap-icons")
        self.assertNotContains(response, "css/language.css")

    def test_theme_tokens_include_approved_palettes_and_legacy_aliases(self):
        static_root = Path(__file__).resolve().parent.parent / "static"
        tokens = (static_root / "css" / "tokens.css").read_text()
        theme_css = (static_root / "css" / "theme.css").read_text()

        for token in (
            ':root[data-theme="dark"]',
            ':root[data-theme="light"]',
            "--tb-bg: #0B1020",
            "--tb-bg: #F3F5FB",
            "--tb-ac: #8B7CFF",
            "--tb-ac: #5340D6",
            "--primary: var(--tb-ac)",
            "--text: var(--tb-tx)",
            "--sidebar: var(--tb-s1)",
        ):
            self.assertIn(token, tokens)
        self.assertIn("--bs-primary: var(--tb-ac)", tokens)
        self.assertIn("--bs-btn-bg: var(--tb-ac)", theme_css)
        self.assertTrue(
            (static_root / "fonts" / "inter-latin-wght-normal.woff2").is_file()
        )
        self.assertIn("inter-latin-wght-normal.woff2", tokens)
        self.assertTrue(
            (static_root / "css" / "fonts" / "bootstrap-icons.woff2").is_file()
        )
        self.assertTrue(
            (static_root / "licenses" / "inter-LICENSE").is_file()
        )
        self.assertTrue(
            (static_root / "licenses" / "bootstrap-icons-LICENSE").is_file()
        )

    def test_theme_initialization_and_toggle_tolerate_unavailable_storage(self):
        template = self.client.get(reverse("login")).content.decode()
        theme_script = (
            Path(__file__).resolve().parent.parent
            / "static"
            / "js"
            / "theme.js"
        ).read_text()

        self.assertIn('prefers-color-scheme: dark', template)
        self.assertIn("window.matchMedia", template)
        self.assertGreaterEqual(template.count("try {"), 2)
        self.assertIn("localStorage.getItem", template)
        self.assertIn("try {", theme_script)
        self.assertIn("catch", theme_script)
        self.assertIn("localStorage.setItem", theme_script)
