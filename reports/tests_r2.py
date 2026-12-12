from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from accounts.models import Permission, Role, RolePermission, UserRole
from core.models import SystemSetting
from finance.models import CashBox, EndOfDay, OpenOfDay, TillSession
from finance.services import current_business_date
from inventory.models import InventoryMovement
from parties.models import Party
from products.models import Category, MajorCategory, Product
from sales.models import SalesInvoice, SalesItem
from tenancy.models import Branch, BranchMembership, Company


class BusinessDateReportTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Business Date Company",
            slug="business-date-company",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="BD",
            name="Business Date Branch",
        )
        self.cashbox = CashBox.objects.create(
            branch=self.branch,
            name="Business Date Cash Box",
        )


    def test_current_business_date_uses_open_day(self):
        OpenOfDay.objects.create(
            branch=self.branch,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            business_date=date(2026, 11, 15),
            status="OPEN",
        )
        self.assertEqual(
            current_business_date(self.branch),
            date(2026, 11, 15),
        )

    def test_current_business_date_uses_ready_day_before_any_close(self):
        OpenOfDay.objects.create(
            branch=self.branch,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            business_date=date(2026, 11, 16),
            status="READY",
        )
        self.assertEqual(
            current_business_date(self.branch),
            date(2026, 11, 16),
        )

    def test_current_business_date_uses_last_closed_day_when_next_is_ready(self):
        OpenOfDay.objects.create(
            branch=self.branch,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            business_date=date(2026, 11, 16),
            status="READY",
        )
        EndOfDay.objects.create(
            branch=self.branch,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            business_date=date(2026, 11, 14),
        )
        self.assertEqual(
            current_business_date(self.branch),
            date(2026, 11, 14),
        )

    def test_current_business_date_is_resolved_per_branch(self):
        other_branch = Branch.objects.create(
            company=self.company,
            code="BD2",
            name="Other Business Date Branch",
        )
        OpenOfDay.objects.create(
            branch=self.branch,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            business_date=date(2026, 11, 15),
            status="OPEN",
        )
        OpenOfDay.objects.create(
            branch=other_branch,
            branch_name=other_branch.name,
            branch_reference=other_branch.code,
            business_date=date(2026, 11, 13),
            status="OPEN",
        )

        self.assertEqual(
            current_business_date(self.branch),
            date(2026, 11, 15),
        )
        self.assertEqual(
            current_business_date(other_branch),
            date(2026, 11, 13),
        )

    def test_report_month_preset_stops_at_open_business_date(self):
        from reports.services import resolve_report_period

        period = resolve_report_period(
            {},
            business_date=date(2026, 11, 15),
        )
        self.assertEqual(period["date_from"], date(2026, 11, 1))
        self.assertEqual(period["date_to"], date(2026, 11, 15))
        self.assertEqual(period["period"], "this_month")

    def test_saturday_week_starts_on_previous_saturday(self):
        from reports.services import resolve_report_period

        period = resolve_report_period(
            {"preset": "this_week"},
            business_date=date(2026, 11, 18),
        )
        self.assertEqual(period["date_from"], date(2026, 11, 14))
        self.assertEqual(period["date_to"], date(2026, 11, 18))

    def test_report_presets_resolve_inclusive_business_date_boundaries(self):
        from reports.services import resolve_report_period

        business_date = date(2026, 3, 1)
        expected = {
            "today": (date(2026, 3, 1), date(2026, 3, 1)),
            "yesterday": (date(2026, 2, 28), date(2026, 2, 28)),
            "last_7_days": (date(2026, 2, 23), date(2026, 3, 1)),
            "this_week": (date(2026, 2, 28), date(2026, 3, 1)),
            "this_month": (date(2026, 3, 1), date(2026, 3, 1)),
            "last_month": (date(2026, 2, 1), date(2026, 2, 28)),
        }
        for preset, (start, end) in expected.items():
            with self.subTest(preset=preset):
                period = resolve_report_period(
                    {"preset": preset},
                    business_date=business_date,
                )
                self.assertEqual((period["date_from"], period["date_to"]), (start, end))
                self.assertEqual(period["preset"], preset)

        default = resolve_report_period({}, business_date=business_date)
        self.assertEqual(default["preset"], "this_month")

    def test_report_period_keeps_legacy_period_query_alias(self):
        from reports.services import resolve_report_period

        period = resolve_report_period(
            {"period": "yesterday"},
            business_date=date(2026, 11, 18),
        )

        self.assertEqual(period["preset"], "yesterday")
        self.assertEqual(period["date_from"], date(2026, 11, 17))
        self.assertEqual(period["date_to"], date(2026, 11, 17))

    def test_invalid_custom_range_is_inline_and_not_applied(self):
        from reports.services import resolve_report_period

        period = resolve_report_period(
            {
                "preset": "custom",
                "date_from": "2026-11-20",
                "date_to": "2026-11-18",
            },
            business_date=date(2026, 11, 18),
        )
        self.assertFalse(period["valid"])
        self.assertIn(
            "The start date must not be after the end date.",
            period["errors"],
        )

    def test_custom_period_accepts_future_dates(self):
        from reports.services import resolve_report_period

        period = resolve_report_period(
            {
                "preset": "custom",
                "date_from": "2099-12-30",
                "date_to": "2100-01-02",
            },
            business_date=date(2026, 11, 18),
        )

        self.assertTrue(period["valid"])
        self.assertEqual(period["date_from"], date(2099, 12, 30))
        self.assertEqual(period["date_to"], date(2100, 1, 2))

    def test_sale_is_attributed_to_till_business_date_after_midnight(self):
        from reports.services import ReportingService

        party = Party.objects.create(
            company=self.company,
            party_type="CUSTOMER",
            name="After Midnight Customer",
        )
        major = MajorCategory.objects.create(
            company=self.company,
            name="After Midnight Food",
        )
        category = Category.objects.create(
            company=self.company,
            name_ar="After Midnight Meals",
            major_category=major,
        )
        product = Product.objects.create(
            company=self.company,
            product_code="BD-MIDNIGHT",
            name="After Midnight Item",
            category=category,
            selling_price=Decimal("100.00"),
        )
        till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            business_date=date(2026, 11, 15),
            opening_amount=Decimal("0.00"),
        )
        invoice = SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no="BD-AFTER-MIDNIGHT",
            customer=party,
            till_session=till,
            invoice_total=Decimal("100.00"),
            net_total=Decimal("100.00"),
            payment_type="cash",
            payment_amount=Decimal("100.00"),
            is_posted=True,
        )
        SalesItem.objects.create(
            branch=self.branch,
            invoice=invoice,
            product=product,
            qty=Decimal("1"),
            unit_price=Decimal("100.00"),
            line_total=Decimal("100.00"),
        )
        date_filters = {
            "date_from": date(2026, 11, 15),
            "date_to": date(2026, 11, 15),
            "valid": True,
        }
        summary = ReportingService.sales_summary(
            date_filters,
            {"active": False, "valid": True},
            branch_ids=(self.branch.pk,),
        )
        self.assertEqual(summary["gross_sales"], Decimal("100.00"))

        no_till = SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no="BD-NO-TILL",
            customer=party,
            invoice_total=Decimal("999.00"),
            net_total=Decimal("999.00"),
            payment_type="cash",
            payment_amount=Decimal("999.00"),
            is_posted=True,
        )
        no_till.created_at = no_till.created_at
        no_till.save(update_fields=("invoice_no",))
        summary = ReportingService.sales_summary(
            date_filters,
            {"active": False, "valid": True},
            branch_ids=(self.branch.pk,),
        )
        self.assertEqual(summary["gross_sales"], Decimal("100.00"))


class ReportsR2AccessAndExportTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.company = Company.objects.create(
            name="R2 Reports Company",
            slug="r2-reports-company",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="R2",
            name="R2 Reports Branch",
        )
        self.cashier = user_model.objects.create_user(
            username="r2-cashier",
            password="test-password",
        )
        self.manager = user_model.objects.create_user(
            username="r2-manager",
            password="test-password",
        )
        self.admin = user_model.objects.create_superuser(
            username="r2-admin",
            email="r2-admin@example.com",
            password="test-password",
        )
        for user in (self.cashier, self.manager, self.admin):
            BranchMembership.objects.create(
                user=user,
                branch=self.branch,
                is_default=True,
            )
        self._assign_authorities(
            self.cashier,
            ("reports.view_sales", "reports.view_inventory"),
            "r2-cashier-role",
        )
        self._assign_authorities(
            self.manager,
            (
                "reports.view_sales",
                "reports.view_inventory",
                "reports.view_voids_returns",
                "pos.view_till_variance",
            ),
            "r2-manager-role",
        )
        self.major = MajorCategory.objects.create(
            company=self.company,
            name="R2 Food",
        )
        self.category = Category.objects.create(
            company=self.company,
            name_ar="R2 Meals",
            major_category=self.major,
        )
        self.product = Product.objects.create(
            company=self.company,
            product_code="R2-ITEM",
            name="R2 Test Item",
            category=self.category,
            selling_price=Decimal("100.00"),
            minimum_stock=Decimal("5.00"),
        )
        self.customer = Party.objects.create(
            company=self.company,
            party_type="CUSTOMER",
            name="R2 Test Customer",
        )
        self.cashbox = CashBox.objects.create(
            branch=self.branch,
            name="R2 Test Till",
        )
        self.cashier_till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=self.cashier,
            opening_amount=Decimal("0.00"),
        )
        self.manager_till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=self.manager,
            opening_amount=Decimal("0.00"),
        )
        self._create_sale("R2-CASHIER", self.cashier_till, "100.00", "1.00")
        self._create_sale("R2-MANAGER", self.manager_till, "200.00", "2.00")
        self.settings = SystemSetting._base_manager.create(
            company=self.company,
            company_name="R2 Branded Company",
        )
        session = self.client.session
        session["active_branch_id"] = str(self.branch.pk)
        session.save()

    def _create_sale(
        self,
        invoice_no,
        till,
        total,
        quantity,
        *,
        branch=None,
        product=None,
    ):
        branch = branch or self.branch
        product = product or self.product
        invoice = SalesInvoice.objects.create(
            branch=branch,
            invoice_no=invoice_no,
            customer=self.customer,
            till_session=till,
            invoice_total=Decimal(total),
            net_total=Decimal(total),
            payment_type="cash",
            payment_amount=Decimal(total),
            is_posted=True,
        )
        SalesItem.objects.create(
            branch=branch,
            invoice=invoice,
            product=product,
            qty=Decimal(quantity),
            unit_price=product.selling_price,
            line_total=Decimal(total),
        )
        return invoice

    def _assign_authorities(self, user, codes, role_code, *, branch=None):
        branch = branch or self.branch
        role = Role._base_manager.create(
            company=self.company,
            code=role_code,
            name_ar=role_code,
        )
        UserRole._base_manager.create(
            user=user,
            role=role,
            branch=branch,
        )
        for code in codes:
            permission, _ = Permission._base_manager.get_or_create(
                code=code,
                defaults={
                    "name_ar": code,
                    "module_name": code.split(".", 1)[0],
                },
            )
            RolePermission._base_manager.create(
                role=role,
                permission=permission,
            )

    def test_cashier_cannot_open_manager_intelligence_report(self):
        self.client.force_login(self.cashier)

        for report_name in ("average_check_report",):
            with self.subTest(report=report_name):
                response = self.client.get(reverse(report_name))
                self.assertEqual(response.status_code, 403)
                export_response = self.client.get(
                    reverse(report_name),
                    {"format": "xlsx"},
                )
                self.assertEqual(export_response.status_code, 403)

    def test_cashier_xlsx_export_remains_scoped_to_own_sales(self):
        self.client.force_login(self.cashier)
        response = self.client.get(
            reverse("sales_by_item_report"),
            {"format": "xlsx", "period": "today"},
        )

        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(BytesIO(response.content)).active
        header_row = next(
            row
            for row in range(1, sheet.max_row + 1)
            if sheet.cell(row, 1).value == "Product"
            and sheet.cell(row, 2).value == "Qty Sold"
        )
        self.assertEqual(sheet.cell(header_row + 1, 1).value, self.product.name)
        self.assertEqual(sheet.cell(header_row + 1, 2).value, 1)
        self.assertEqual(sheet.cell(header_row + 1, 3).value, 100)
        total_row = next(
            row
            for row in range(header_row + 1, sheet.max_row + 1)
            if sheet.cell(row, 1).value == "Total"
        )
        self.assertEqual(sheet.cell(total_row, 3).value, 100)

    def test_manager_permission_grants_intelligence_report_access(self):
        self.client.force_login(self.manager)

        for report_name in ("average_check_report",):
            with self.subTest(report=report_name):
                response = self.client.get(reverse(report_name))
                self.assertEqual(response.status_code, 200)

    def test_inventory_reports_are_404_when_inventory_is_not_enabled(self):
        self.client.force_login(self.admin)
        for report_name in (
            "inventory_report",
            "stock_balance_report",
            "low_stock_report",
        ):
            with self.subTest(report=report_name):
                response = self.client.get(reverse(report_name))
                self.assertEqual(response.status_code, 404)

    def test_duplicate_report_screens_are_removed_and_primary_screens_remain(self):
        self.client.force_login(self.admin)

        self.assertEqual(self.client.get("/reports/").status_code, 404)
        self.assertEqual(
            self.client.get("/reports/suspicious-voids/").status_code,
            404,
        )
        self.assertEqual(self.client.get("/reports/peak-hours/").status_code, 404)
        main_dashboard = self.client.get(reverse("restaurant:dashboard"))
        self.assertEqual(main_dashboard.status_code, 200)
        self.assertContains(main_dashboard, "Sales by hour")
        self.assertEqual(main_dashboard.context["hourly_sales"], [])
        self.assertEqual(
            self.client.get(reverse("voids_returns_report")).status_code,
            200,
        )
        response = self.client.get(reverse("sales_report"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Intelligence Dashboard")
        self.assertNotContains(response, "Suspicious Voids")
        self.assertNotContains(response, "Peak Hours")
        self.assertNotContains(response, reverse("average_check_report"))
        self.assertContains(response, "Voids &amp; Returns Report")

    def test_surviving_dashboard_and_void_report_permissions(self):
        self.client.force_login(self.cashier)
        self.assertEqual(
            self.client.get(reverse("restaurant:dashboard")).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse("voids_returns_report")).status_code,
            403,
        )

        self.client.force_login(self.manager)
        self.assertEqual(
            self.client.get(reverse("voids_returns_report")).status_code,
            200,
        )

        dashboard_user = get_user_model().objects.create_user(
            username="r2-dashboard-viewer",
            password="test-password",
        )
        BranchMembership.objects.create(
            user=dashboard_user,
            branch=self.branch,
            is_default=True,
        )
        self._assign_authorities(
            dashboard_user,
            ("dashboard.view",),
            "r2-dashboard-viewer-role",
        )
        self.client.force_login(dashboard_user)
        self.assertEqual(
            self.client.get(reverse("restaurant:dashboard")).status_code,
            200,
        )

    def test_cashier_sales_are_scoped_to_their_own_till(self):
        self.client.force_login(self.cashier)

        response = self.client.get(reverse("sales_report"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["report"]["gross_sales"], Decimal("100.00"))
        self.assertEqual(response.context["report"]["order_count"], 1)

    def test_sales_by_item_and_product_mix_report_canonical_item_totals(self):
        popular_product = Product.objects.create(
            company=self.company,
            product_code="R2-POPULAR",
            name="R2 Popular Item",
            category=self.category,
            selling_price=Decimal("50.00"),
        )
        self._create_sale(
            "R2-POPULAR-SALE",
            self.manager_till,
            "200.00",
            "4.00",
            product=popular_product,
        )
        self.client.force_login(self.admin)

        by_item = self.client.get(reverse("sales_by_item_report"))
        product_mix = self.client.get(reverse("product_mix_report"))

        self.assertEqual(by_item.status_code, 200)
        self.assertEqual(product_mix.status_code, 200)
        by_item_rows = {
            row[0]: row
            for row in by_item.context["table_rows"]
        }
        self.assertEqual(
            by_item_rows,
            {
                "R2 Test Item": (
                    "R2 Test Item",
                    Decimal("3.00"),
                    Decimal("300.00"),
                    Decimal("300.00"),
                    Decimal("60.00"),
                ),
                "R2 Popular Item": (
                    "R2 Popular Item",
                    Decimal("4.00"),
                    Decimal("200.00"),
                    Decimal("200.00"),
                    Decimal("40.00"),
                ),
            },
        )
        self.assertEqual(
            product_mix.context["table_rows"],
            [
                (1, "R2 Popular Item", Decimal("4.00"), Decimal("200.00"), Decimal("200.00")),
                (2, "R2 Test Item", Decimal("3.00"), Decimal("300.00"), Decimal("300.00")),
            ],
        )

    def test_average_check_report_matches_known_sales_total_and_order_count(self):
        self.client.force_login(self.manager)

        response = self.client.get(reverse("average_check_report"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["table_rows"],
            [(2, Decimal("300.00"), Decimal("150.00"))],
        )

    def test_branch_filter_includes_only_branches_the_user_can_access(self):
        branch_b = Branch.objects.create(
            company=self.company,
            code="R2-B",
            name="R2 Branch B",
        )
        branch_c = Branch.objects.create(
            company=self.company,
            code="R2-C",
            name="R2 Branch C",
        )
        multi_branch_user = get_user_model().objects.create_user(
            username="r2-multi-branch",
            password="test-password",
        )
        for branch, is_default in (
            (self.branch, True),
            (branch_b, False),
        ):
            BranchMembership.objects.create(
                user=multi_branch_user,
                branch=branch,
                is_default=is_default,
            )
            self._assign_authorities(
                multi_branch_user,
                ("reports.view_sales", "pos.view_till_variance"),
                f"r2-multi-{branch.code}",
                branch=branch,
            )

        self._create_sale("R2-B-SALE", None, "75.00", "0.75", branch=branch_b)
        self._create_sale("R2-C-SALE", None, "999.00", "9.99", branch=branch_c)
        self.client.force_login(multi_branch_user)

        branch_a_response = self.client.get(
            reverse("sales_report"),
            {"branch": str(self.branch.pk)},
        )
        branch_b_response = self.client.get(
            reverse("sales_report"),
            {"branch": str(branch_b.pk)},
        )
        branch_c_response = self.client.get(
            reverse("sales_report"),
            {"branch": str(branch_c.pk)},
        )

        self.assertEqual(branch_a_response.status_code, 200)
        self.assertEqual(
            branch_a_response.context["report"]["gross_sales"],
            Decimal("300.00"),
        )
        self.assertEqual(branch_b_response.status_code, 200)
        self.assertEqual(
            branch_b_response.context["report"]["gross_sales"],
            Decimal("0.00"),
        )
        self.assertEqual(branch_c_response.status_code, 200)
        self.assertEqual(
            branch_c_response.context["report"]["gross_sales"],
            Decimal("0.00"),
        )
        self.assertTrue(branch_c_response.context["errors"])
        export_response = self.client.get(
            reverse("sales_report"),
            {"format": "xlsx", "branch": str(branch_c.pk)},
        )
        self.assertEqual(export_response.status_code, 200)
        export_sheet = load_workbook(BytesIO(export_response.content)).active
        branch_scope = next(
            export_sheet.cell(row, 2).value
            for row in range(1, export_sheet.max_row + 1)
            if export_sheet.cell(row, 1).value == "Branch scope"
        )
        self.assertIn(self.branch.name, branch_scope)
        self.assertIn(branch_b.name, branch_scope)
        self.assertNotIn(branch_c.name, branch_scope)

    def test_stock_balance_reports_negative_quantity_and_reorder_status(self):
        self.settings.inventory_enabled = True
        self.settings.save(update_fields=("inventory_enabled",))
        InventoryMovement.objects.create(
            branch=self.branch,
            product=self.product,
            movement_type="SALE",
            qty_out=Decimal("7.00"),
            balance_after=Decimal("-7.00"),
            unit_cost=Decimal("1.00"),
        )
        self.client.force_login(self.manager)

        response = self.client.get(reverse("low_stock_report"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["table_rows"][0][4], Decimal("-7.00"))
        self.assertEqual(
            response.context["table_rows"][0][6],
            "Negative stock — below reorder point",
        )

    def test_xlsx_export_uses_selected_columns_and_formats_headers(self):
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse("sales_by_item_report"),
            {"format": "xlsx"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ))
        self.assertIn(".xlsx", response["Content-Disposition"])
        sheet = load_workbook(BytesIO(response.content)).active
        self.assertEqual(sheet["A1"].value, "Sales by Item")
        self.assertTrue(sheet["A1"].font.bold)
        self.assertGreater(sheet["A1"].font.sz, 12)

        header_row = next(
            row
            for row in range(1, sheet.max_row + 1)
            if sheet.cell(row, 1).value == "Product"
            and sheet.cell(row, 2).value == "Qty Sold"
        )
        self.assertEqual(
            [sheet.cell(header_row, column).value for column in range(1, 6)],
            ["Product", "Qty Sold", "Gross", "Net", "Contribution %"],
        )
        for column in range(1, 6):
            cell = sheet.cell(header_row, column)
            self.assertTrue(cell.font.bold)
            self.assertEqual(cell.font.color.rgb[-6:], "000000")
            self.assertEqual(cell.fill.fgColor.rgb[-6:], "FFFF00")
        self.assertEqual(sheet.cell(header_row + 1, 1).value, self.product.name)
        self.assertEqual(sheet.cell(header_row + 1, 2).value, 3)
        self.assertEqual(sheet.cell(header_row + 1, 3).value, 300)
        total_row = next(
            row
            for row in range(header_row + 1, sheet.max_row + 1)
            if sheet.cell(row, 1).value == "Total"
        )
        self.assertEqual(sheet.cell(total_row, 2).value, 3)
        self.assertEqual(sheet.cell(total_row, 3).value, 300)
        self.assertEqual(sheet.cell(total_row, 4).value, 300)
        self.assertEqual(sheet.cell(total_row, 5).value, 100)

        metadata = {
            sheet.cell(row, 1).value: sheet.cell(row, 2).value
            for row in range(1, sheet.max_row + 1)
            if sheet.cell(row, 1).value
        }
        self.assertIn("Business-date range", metadata)
        self.assertIn(self.branch.name, metadata["Branch scope"])
        self.assertIn("Generated at", metadata)
        self.assertEqual(metadata["Generated by"], self.admin.username)
        self.assertEqual(metadata["Active filters"], "None")

    def test_xlsx_exports_cover_every_reports_page(self):
        self.client.force_login(self.admin)
        self.settings.inventory_enabled = True
        self.settings.save(update_fields=("inventory_enabled",))
        reports = (
            ("payment_report", "Payments Report", "Payment Method", "Cash"),
            ("sales_report", "Sales Report", "Gross Sales", 300),
            ("discounts_report", "Discounts", "Date and time", "Total discounts"),
            ("sales_by_item_report", "Sales by Item", "Product", "R2 Test Item"),
            ("product_mix_report", "Top Selling Items", "Rank", "R2 Test Item"),
            ("stock_balance_report", "Stock Balance", "Branch", "R2 Test Item"),
            ("low_stock_report", "Low Stock Alerts", "Branch", "R2 Test Item"),
            ("average_check_report", "Average Check Value", "Paid Orders", 150),
            ("inventory_report", "Inventory Report", "Branch", "R2 Test Item"),
            ("tills_report", "Tills Report", "Business Date", "r2-cashier"),
            (
                "voids_returns_report",
                "Voids & Returns Report",
                "Product",
                "No report data found.",
            ),
            (
                "cost_adjustment_history",
                "Cost Adjustment History",
                "Date & Time",
                "No report data found.",
            ),
        )
        for route_name, title, first_header, expected_value in reports:
            with self.subTest(report=route_name):
                response = self.client.get(
                    reverse(route_name),
                    {
                        "format": "xlsx",
                        "period": "today",
                        "branch": str(self.branch.pk),
                    },
                )
                self.assertEqual(response.status_code, 200)
                sheet = load_workbook(BytesIO(response.content)).active
                self.assertEqual(sheet["A1"].value, title)
                values = {
                    cell.value
                    for row in sheet.iter_rows()
                    for cell in row
                    if cell.value is not None
                }
                self.assertIn(
                    "Movement date range"
                    if route_name == "cost_adjustment_history"
                    else "Business-date range",
                    values,
                )
                self.assertIn("Branch scope", values)
                self.assertIn("Active filters", values)
                self.assertIn("Generated at", values)
                self.assertIn(expected_value, values)
                branch_scope = next(
                    sheet.cell(row, 2).value
                    for row in range(1, sheet.max_row + 1)
                    if sheet.cell(row, 1).value == "Branch scope"
                )
                self.assertIn(self.branch.name, branch_scope)

                header = next(
                    cell
                    for row in sheet.iter_rows()
                    for cell in row
                    if cell.value == first_header
                    and cell.fill.fgColor.rgb[-6:] == "FFFF00"
                )
                self.assertTrue(header.font.bold)
                self.assertEqual(header.font.color.rgb[-6:], "000000")

    def test_print_header_shows_branding_scope_filters_and_generation_user(self):
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse("sales_by_item_report"),
            {
                "period": "today",
                "major_category": str(self.major.pk),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "report-print-header")
        self.assertContains(response, "R2 Branded Company")
        self.assertContains(response, self.branch.name)
        self.assertContains(response, "Major Category: R2 Food")
        self.assertContains(response, "Generated")
        self.assertContains(response, "by r2-admin")
        self.assertContains(response, "report-total-row")
        self.assertEqual(
            response.context["report_total_row"],
            (
                "Total",
                Decimal("3.00"),
                Decimal("300.00"),
                Decimal("300.00"),
                Decimal("100.00"),
            ),
        )

    @patch("reports.views.ReportingService.sales_by_item_summary")
    def test_xlsx_stores_untrusted_text_as_text_and_keeps_negative_numbers(self, summary):
        self.client.force_login(self.admin)
        product = self.product
        product.name = "=-SUM(1,1)"
        summary.return_value = [{
            "product": product,
            "quantity_sold": Decimal("-2.00"),
            "gross": Decimal("-12.50"),
            "net": Decimal("-10.00"),
            "contribution": Decimal("-100.00"),
        }]

        response = self.client.get(
            reverse("sales_by_item_report"),
            {"format": "xlsx"},
        )

        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(BytesIO(response.content), data_only=False).active
        header_row = next(
            row
            for row in range(1, sheet.max_row + 1)
            if sheet.cell(row, 1).value == "Product"
            and sheet.cell(row, 2).value == "Qty Sold"
        )
        self.assertEqual(sheet.cell(header_row + 1, 1).value, "=-SUM(1,1)")
        self.assertEqual(sheet.cell(header_row + 1, 1).data_type, "s")
        self.assertEqual(sheet.cell(header_row + 1, 2).value, -2)
        self.assertNotEqual(sheet.cell(header_row + 1, 2).data_type, "f")
        self.assertEqual(sheet.cell(header_row + 1, 3).value, -12.5)
        self.assertIn("0.00", sheet.cell(header_row + 1, 3).number_format)

    def test_report_filter_visibility_matches_applicability_matrix(self):
        from reports.filters import REPORT_FILTER_APPLICABILITY, REPORT_PRESETS

        self.client.force_login(self.admin)
        report_profiles = (
            ("sales_report", "sales"),
            ("payment_report", "payments"),
            ("voids_returns_report", "voids"),
            ("sales_by_item_report", "sales_by_item"),
            ("product_mix_report", "product_mix"),
            ("average_check_report", "average_check"),
        )
        for route_name, profile in report_profiles:
            with self.subTest(report=route_name):
                response = self.client.get(reverse(route_name))

                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.context["report_filter_applicability"],
                    REPORT_FILTER_APPLICABILITY[profile],
                )
                self.assertEqual(
                    response.context["date_filters"]["period_choices"],
                    REPORT_PRESETS,
                )
                for filter_name in ("cashier", "method", "category", "item", "hour", "weekday"):
                    field_id = {
                        "cashier": "report-cashier",
                        "method": "report-method",
                        "category": "report-category",
                        "item": "report-item",
                        "hour": "report-hour-from",
                        "weekday": "report-weekday",
                    }[filter_name]
                    self.assertEqual(
                        field_id in response.content.decode(),
                        REPORT_FILTER_APPLICABILITY[profile][filter_name],
                    )

    def test_filter_options_are_scoped_to_report_scope(self):
        branch_b = Branch.objects.create(
            company=self.company,
            code="R2-ALLOWED",
            name="R2 Allowed Branch",
        )
        branch_outside = Branch.objects.create(
            company=self.company,
            code="R2-OUTSIDE",
            name="R2 Outside Branch",
        )
        user_model = get_user_model()
        scoped_user = user_model.objects.create_user(
            username="r2-scoped-manager",
            password="test-password",
        )
        for branch, is_default in (
            (self.branch, True),
            (branch_b, False),
        ):
            BranchMembership.objects.create(
                user=scoped_user,
                branch=branch,
                is_default=is_default,
            )
            self._assign_authorities(
                scoped_user,
                ("reports.view_sales", "pos.view_till_variance"),
                f"r2-scoped-{branch.code}",
                branch=branch,
            )

        outside_cashier = user_model.objects.create_user(
            username="r2-outside-cashier",
            password="test-password",
        )
        outside_cashbox = CashBox.objects.create(
            branch=branch_outside,
            name="Outside Branch Till",
        )
        TillSession.objects.create(
            branch=branch_outside,
            cashbox=outside_cashbox,
            branch_name=branch_outside.name,
            branch_reference=branch_outside.code,
            opened_by=outside_cashier,
            opening_amount=Decimal("0.00"),
        )

        self.client.force_login(scoped_user)
        response = self.client.get(reverse("sales_by_item_report"))

        self.assertEqual(response.status_code, 200)
        option_branch_ids = {
            branch.pk
            for branch in response.context["report_filter_options"]["branches"]
        }
        self.assertEqual(option_branch_ids, {self.branch.pk, branch_b.pk})
        option_cashier_ids = {
            cashier.pk
            for cashier in response.context["report_filter_options"]["cashiers"]
        }
        self.assertNotIn(outside_cashier.pk, option_cashier_ids)
        self.assertNotContains(response, "R2 Outside Branch")
        self.assertNotContains(response, outside_cashier.username)

    def test_filter_query_round_trip_xlsx_print_and_chip_removal(self):
        from django.urls import reverse

        self.client.force_login(self.admin)
        params = {
            "preset": "custom",
            "date_from": "2026-11-14",
            "date_to": "2026-11-15",
            "branch": str(self.branch.pk),
            "cashier": str(self.cashier.pk),
            "method": "cash",
            "category": str(self.category.pk),
            "item": str(self.product.pk),
            "hour_from": "10",
            "hour_to": "18",
            "weekday": "6",
        }
        report_url = reverse("sales_by_item_report")
        response = self.client.get(report_url, params)

        self.assertEqual(response.status_code, 200)
        xlsx_url = urlsplit(response.context["report_xlsx_url"])
        xlsx_params = parse_qs(xlsx_url.query)
        for name, value in params.items():
            self.assertEqual(xlsx_params[name], [value])
        self.assertEqual(xlsx_params["format"], ["xlsx"])
        print_params = parse_qs(
            urlsplit(response.wsgi_request.get_full_path()).query,
        )
        self.assertEqual(
            {name: values[0] for name, values in print_params.items()},
            params,
        )
        self.assertContains(response, "data-print-document")
        self.assertEqual(
            response.context["report_period"],
            "14 Nov - 15 Nov 2026 (business dates)",
        )
        active_filter_labels = {
            label for label, _ in response.context["report_active_filters"]
        }
        self.assertTrue({
            "Period",
            "Branch",
            "Cashier",
            "Payment method",
            "Category",
            "Item",
            "Hour",
            "Weekday",
        }.issubset(active_filter_labels))

        method_chip = next(
            chip for chip in response.context["active_filter_chips"]
            if chip["label"] == "Payment method"
        )
        removed_params = parse_qs(urlsplit(method_chip["remove_url"]).query)
        self.assertNotIn("method", removed_params)
        self.assertEqual(removed_params["item"], [str(self.product.pk)])
        self.assertEqual(removed_params["preset"], ["custom"])
        self.assertContains(response, f'href="{report_url}"')

        xlsx_response = self.client.get(response.context["report_xlsx_url"])
        self.assertEqual(xlsx_response.status_code, 200)
        self.assertTrue(xlsx_response["Content-Type"].startswith(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ))

    def test_custom_range_errors_inline_and_future_range_is_empty(self):
        self.client.force_login(self.admin)

        invalid_response = self.client.get(
            reverse("sales_by_item_report"),
            {
                "preset": "custom",
                "date_from": "2026-11-20",
                "date_to": "2026-11-18",
            },
        )
        self.assertEqual(invalid_response.status_code, 200)
        self.assertContains(
            invalid_response,
            "The start date must not be after the end date.",
        )
        self.assertContains(invalid_response, 'aria-invalid="true"')
        self.assertFalse(invalid_response.context["report_empty_state"])
        self.assertEqual(invalid_response.context["table_rows"], [])

        future_response = self.client.get(
            reverse("sales_by_item_report"),
            {
                "preset": "custom",
                "date_from": "2099-12-30",
                "date_to": "2100-01-02",
            },
        )
        self.assertEqual(future_response.status_code, 200)
        self.assertTrue(future_response.context["date_filters"]["valid"])
        self.assertEqual(future_response.context["errors"], [])
        self.assertEqual(future_response.context["table_rows"], [])
        self.assertTrue(future_response.context["report_empty_state"])
        self.assertContains(future_response, "No report activity found")
        self.assertContains(future_response, future_response.context["report_period"])
        self.assertContains(future_response, "Reset filters")
        empty_export = self.client.get(
            reverse("sales_by_item_report"),
            {
                "format": "xlsx",
                "preset": "custom",
                "date_from": "2099-12-30",
                "date_to": "2100-01-02",
            },
        )
        self.assertEqual(empty_export.status_code, 200)
        empty_sheet = load_workbook(BytesIO(empty_export.content)).active
        self.assertIn(
            "No report data found.",
            {
                cell.value
                for row in empty_sheet.iter_rows()
                for cell in row
            },
        )

    def test_six_business_date_reports_apply_filters_and_render_summaries(self):
        from reports.filters import REPORT_FILTER_APPLICABILITY

        self.client.force_login(self.admin)
        business_date = self.manager_till.business_date
        profiles = (
            ("sales_report", "sales"),
            ("payment_report", "payments"),
            ("voids_returns_report", "voids"),
            ("sales_by_item_report", "sales_by_item"),
            ("product_mix_report", "product_mix"),
            ("average_check_report", "average_check"),
        )
        expected_card_counts = {
            "sales": 5,
            "payments": 5,
            "voids": 5,
            "sales_by_item": 4,
            "product_mix": 4,
            "average_check": 3,
        }
        for route_name, profile in profiles:
            params = {
                "preset": "custom",
                "date_from": business_date.isoformat(),
                "date_to": business_date.isoformat(),
                "branch": str(self.branch.pk),
                "hour_from": "0",
                "hour_to": "23",
                "weekday": str(business_date.isoweekday()),
            }
            applicability = REPORT_FILTER_APPLICABILITY[profile]
            if applicability["cashier"]:
                params["cashier"] = str(self.manager.pk)
            if applicability["method"]:
                params["method"] = "cash"
            if applicability["category"]:
                params["category"] = str(self.category.pk)
            if applicability["item"]:
                params["item"] = str(self.product.pk)

            with self.subTest(report=route_name):
                response = self.client.get(reverse(route_name), params)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.context["date_filters"]["date_from"],
                    business_date,
                )
                self.assertEqual(
                    response.context["date_filters"]["date_to"],
                    business_date,
                )
                self.assertEqual(
                    len(response.context["summary_cards"]),
                    expected_card_counts[profile],
                )
                if route_name == "sales_report":
                    self.assertEqual(response.context["report"]["order_count"], 1)
                elif route_name == "payment_report":
                    self.assertEqual(
                        response.context["totals"]["distinct_paid_orders"],
                        1,
                    )
                elif route_name == "sales_by_item_report":
                    self.assertEqual(len(response.context["table_rows"]), 1)
                    self.assertEqual(
                        response.context["table_rows"][0][2],
                        Decimal("200.00"),
                    )
                elif route_name == "product_mix_report":
                    self.assertEqual(len(response.context["table_rows"]), 1)
                elif route_name == "average_check_report":
                    self.assertEqual(
                        response.context["table_rows"],
                        [(1, Decimal("200.00"), Decimal("200.00"))],
                    )

    def test_sales_and_payments_trends_share_business_date_scope(self):
        self.client.force_login(self.admin)
        business_date = self.manager_till.business_date
        params = {
            "preset": "custom",
            "date_from": business_date.isoformat(),
            "date_to": (business_date + timedelta(days=1)).isoformat(),
            "cashier": str(self.manager.pk),
            "method": "cash",
        }

        sales_response = self.client.get(reverse("sales_report"), params)
        payments_response = self.client.get(reverse("payment_report"), params)

        self.assertEqual(sales_response.status_code, 200)
        self.assertEqual(payments_response.status_code, 200)
        self.assertEqual(
            [point["date"] for point in sales_response.context["daily_trend"]],
            [business_date, business_date + timedelta(days=1)],
        )
        self.assertEqual(
            [point["amount"] for point in sales_response.context["daily_trend"]],
            [Decimal("200.00"), Decimal("0.00")],
        )
        self.assertEqual(
            [point["amount"] for point in payments_response.context["daily_trend"]],
            [Decimal("200.00"), Decimal("0.00")],
        )
        self.assertIn(
            "Net sales before service and tax",
            sales_response.context["daily_trend_summary"],
        )
        self.assertIn(
            "Net collections including tax",
            payments_response.context["daily_trend_summary"],
        )

    def test_xlsx_and_print_preserve_applicable_filters_for_all_six_reports(self):
        from reports.filters import REPORT_FILTER_APPLICABILITY

        self.client.force_login(self.admin)
        business_date = self.manager_till.business_date
        profiles = (
            ("sales_report", "sales"),
            ("payment_report", "payments"),
            ("voids_returns_report", "voids"),
            ("sales_by_item_report", "sales_by_item"),
            ("product_mix_report", "product_mix"),
            ("average_check_report", "average_check"),
        )
        for route_name, profile in profiles:
            params = {
                "preset": "custom",
                "date_from": business_date.isoformat(),
                "date_to": business_date.isoformat(),
                "branch": str(self.branch.pk),
                "hour_from": "0",
                "hour_to": "23",
                "weekday": str(business_date.isoweekday()),
            }
            applicability = REPORT_FILTER_APPLICABILITY[profile]
            if applicability["cashier"]:
                params["cashier"] = str(self.manager.pk)
            if applicability["method"]:
                params["method"] = "cash"
            if applicability["category"]:
                params["category"] = str(self.category.pk)
            if applicability["item"]:
                params["item"] = str(self.product.pk)

            with self.subTest(report=route_name):
                response = self.client.get(reverse(route_name), params)

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'data-print-root="true"')
                self.assertContains(response, "report-print-header")
                self.assertContains(response, "report-print-generated")
                self.assertContains(response, "Generated")
                self.assertContains(response, "Filters:")
                self.assertContains(response, "data-horizontal-overflow-cue")
                self.assertContains(response, 'scope="col"')
                xlsx_params = parse_qs(
                    urlsplit(response.context["report_xlsx_url"]).query,
                )
                for name, value in params.items():
                    self.assertEqual(xlsx_params[name], [value])
                self.assertEqual(xlsx_params["format"], ["xlsx"])
                xlsx_response = self.client.get(
                    response.context["report_xlsx_url"],
                )
                self.assertEqual(xlsx_response.status_code, 200)
                sheet = load_workbook(BytesIO(xlsx_response.content)).active
                active_filters = next(
                    sheet.cell(row, 2).value
                    for row in range(1, sheet.max_row + 1)
                    if sheet.cell(row, 1).value == "Active filters"
                )
                self.assertIn(f"Branch: {self.branch.name}", active_filters)
                if applicability["cashier"]:
                    self.assertIn(
                        f"Cashier: {self.manager.username}",
                        active_filters,
                    )
                if applicability["method"]:
                    self.assertIn("Payment method: Cash", active_filters)
                if applicability["category"]:
                    self.assertIn("Category: R2 Meals", active_filters)
                if applicability["item"]:
                    self.assertIn("Item: R2 Test Item", active_filters)
                print_params = parse_qs(
                    urlsplit(response.wsgi_request.get_full_path()).query,
                )
                self.assertEqual(
                    {name: values[0] for name, values in print_params.items()},
                    params,
                )

    def test_print_stylesheet_applies_page_layout_to_the_report_document(self):
        stylesheet = (
            Path(__file__).resolve().parent.parent
            / "static"
            / "css"
            / "reports-print.css"
        ).read_text()

        self.assertIn(
            'body > :not([data-print-root="true"]):not(.tb-shell)',
            stylesheet,
        )
        self.assertIn(
            "body:has(.report-print-root) {\n    page: report-a4;",
            stylesheet,
        )
        self.assertIn(
            "body:has(.report-print-root--wide) {\n    page: report-a4-wide;",
            stylesheet,
        )
        self.assertIn(
            "body:has(.report-print-root) .print-brand",
            stylesheet,
        )
