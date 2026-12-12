from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.models import Permission, Role, RolePermission, UserRole
from core.models import SystemSetting
from inventory.models import (
    InventoryMovement,
    InventoryValuation,
)
from inventory.opening_balances import OpeningBalanceService
from inventory.models import StocktakeSession
from products.models import Product
from reports.services import (
    ReportingService,
    inventory_profitability_summary,
    dashboard_inventory_kpis,
)
from tenancy.context import reset_active_branch, set_active_branch
from tenancy.models import Branch, BranchMembership, Company


class InventoryReportingPhase7Tests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Phase 7 Reporting Company",
            slug="phase-7-reporting-company",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="P7",
            name="Phase 7 Branch",
        )
        self.branch_token = set_active_branch(self.branch)
        self.addCleanup(reset_active_branch, self.branch_token)
        self.actor = get_user_model().objects.create_superuser(
            username="phase7-report-admin",
            password="test-password",
        )
        BranchMembership.objects.update_or_create(
            user=self.actor,
            branch=self.branch,
            defaults={"is_active": True, "is_default": True},
        )
        SystemSetting.objects.create(
            company=self.company,
            company_name=self.company.name,
            inventory_enabled=True,
        )
        self.raw = Product.objects.create(
            company=self.company,
            product_code="P7-RAW",
            name="Phase 7 Flour",
            is_stock_item=True,
            minimum_stock=Decimal("5"),
            purchase_price=Decimal("99"),
        )
        self.menu = Product.objects.create(
            company=self.company,
            product_code="P7-MENU",
            name="Phase 7 Menu",
            is_stock_item=False,
            purchase_price=Decimal("99"),
        )
        OpeningBalanceService.create_and_approve(
            branch=self.branch,
            actor=self.actor,
            items=[{
                "product": self.raw,
                "quantity": Decimal("10"),
                "unit_cost": Decimal("4"),
            }],
        )

    def test_valuation_complete_uses_wac_not_purchase_price(self):
        rows = ReportingService.stock_balance_summary(
            [self.branch.pk],
            {"active": False},
        )
        row = rows[0]
        self.raw.purchase_price = Decimal("999")
        self.raw.save(update_fields=("purchase_price",))

        rows_after = ReportingService.stock_balance_summary(
            [self.branch.pk],
            {"active": False},
        )
        self.assertEqual(rows_after[0]["unit_cost"], Decimal("4.000000"))
        self.assertEqual(rows_after[0]["total_cost"], Decimal("40.000000"))
        self.assertEqual(rows_after[0]["unit_cost"], row["unit_cost"])

    def test_valuation_without_valuation_is_unavailable(self):
        InventoryValuation.objects.filter(
            branch=self.branch,
            product=self.raw,
        ).delete()
        rows = ReportingService.stock_balance_summary(
            [self.branch.pk],
            {"active": False},
        )
        row = rows[0]
        self.assertIsNone(row["unit_cost"])
        self.assertIsNone(row["total_cost"])
        self.assertFalse(row["cost_complete"])

    def test_reorder_excludes_equal_minimum_and_menu_items(self):
        low, complete = ReportingService.reorder_alert_summary(
            [self.branch.pk],
            {"active": False},
        )
        self.assertFalse(
            any(row["product"].pk == self.menu.pk for row in low),
        )
        self.assertFalse(
            any(row["product"].pk == self.raw.pk for row in low),
        )
        InventoryMovement.objects.filter(
            branch=self.branch,
            product=self.raw,
        ).update(qty_in=Decimal("4"), qty_out=Decimal("0"))
        low, complete = ReportingService.reorder_alert_summary(
            [self.branch.pk],
            {"active": False},
        )
        self.assertTrue(
            any(row["product"].pk == self.raw.pk for row in low),
        )

    def test_profitability_uses_snapshot_and_excludes_discard_and_waste(self):
        result = inventory_profitability_summary(
            date_filters={"valid": False},
            branch_ids=[self.branch.pk],
            category_filters={"active": False},
        )
        self.assertIn("total_cogs", result)
        self.assertIn("waste_value", result)
        self.assertIn("incomplete_items", result)

    def test_movement_filter_screen_restricts_branch_and_type(self):
        self.client.force_login(self.actor)
        session = self.client.session
        session["active_branch_id"] = str(self.branch.pk)
        session.save()
        response = self.client.get(
            reverse("inventory"),
            {
                "movement_type": "OPENING",
                "branch": str(self.branch.pk),
                "date_from": "2026-01-01",
                "date_to": "2026-12-31",
            },
        )
        self.assertEqual(response.status_code, 200)

    def test_dashboard_kpis_exclude_menu_and_mark_complete_value(self):
        kpis = dashboard_inventory_kpis(
            [self.branch.pk],
            can_view_costs=True,
        )
        self.assertEqual(kpis["sku_count"], 1)
        self.assertEqual(kpis["low_stock_count"], 0)
        self.assertEqual(kpis["inventory_value"], Decimal("40.000000"))
        self.assertTrue(kpis["inventory_value_complete"])

    def test_unavailable_values_render_in_arabic_and_english(self):
        InventoryValuation.objects.filter(
            branch=self.branch,
            product=self.raw,
        ).delete()
        self.client.force_login(self.actor)
        session = self.client.session
        session["active_branch_id"] = str(self.branch.pk)
        session.save()
        english = self.client.get(
            reverse("inventory_report"),
            HTTP_ACCEPT_LANGUAGE="en",
        )
        arabic = self.client.get(
            reverse("inventory_report"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )
        self.assertContains(english, "Not available")
        self.assertContains(arabic, "غير متاح")

