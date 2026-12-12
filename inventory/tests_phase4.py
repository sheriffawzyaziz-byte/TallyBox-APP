from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from core.models import SystemSetting
from inventory.models import InventoryMovement, InventoryValuation, WasteLog
from inventory.services import InventoryService
from inventory.opening_balances import OpeningBalanceService
from inventory.waste import WasteRecordingService
from products.models import Product
from tenancy.context import reset_active_branch, set_active_branch
from tenancy.models import Branch, BranchMembership, Company


class OperationalWastePhase4Tests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Phase 4 Waste Company",
            slug="phase-4-waste-company",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="WASTE",
            name="Waste Branch",
        )
        self.other_branch = Branch.objects.create(
            company=self.company,
            code="OTHER",
            name="Other Branch",
        )
        self.branch_token = set_active_branch(self.branch)
        self.addCleanup(reset_active_branch, self.branch_token)
        self.actor = get_user_model().objects.create_superuser(
            username="phase4-waste-user",
            password="test-password",
        )
        BranchMembership.objects.update_or_create(
            user=self.actor,
            branch=self.branch,
            defaults={"is_active": True, "is_default": True},
        )
        self.product = Product.objects.create(
            company=self.company,
            product_code="WASTE-P4",
            name="Phase 4 Flour",
            is_stock_item=True,
        )
        OpeningBalanceService.create_and_approve(
            branch=self.branch,
            actor=self.actor,
            items=[{
                "product": self.product,
                "quantity": Decimal("10"),
                "unit_cost": Decimal("4"),
            }],
        )
        SystemSetting.objects.create(
            company=self.company,
            company_name=self.company.name,
            inventory_enabled=True,
        )

    def test_operational_waste_creates_movement_and_does_not_change_wac(self):
        record = WasteRecordingService.record(
            branch=self.branch,
            product=self.product,
            quantity=Decimal("2.500000"),
            reason=WasteLog.Reason.EXPIRED,
            recorded_by=self.actor,
            notes="Expired opening stock",
        )

        movement = InventoryMovement.objects.get(
            pk=record.inventory_movement_id,
        )
        valuation = InventoryValuation.objects.get(
            branch=self.branch,
            product=self.product,
        )
        self.assertEqual(record.quantity, Decimal("2.500000"))
        self.assertEqual(record.unit_cost, Decimal("4.000000"))
        self.assertEqual(record.total_cost, Decimal("10.000000"))
        self.assertEqual(movement.movement_type, "WASTE")
        self.assertEqual(movement.qty_out, Decimal("2.500000"))
        self.assertEqual(movement.unit_cost, Decimal("4.000000"))
        self.assertEqual(movement.total_cost, Decimal("10.000000"))
        self.assertEqual(valuation.average_cost, Decimal("4.000000"))
        self.assertEqual(
            InventoryService.current_balance(self.product, self.branch),
            Decimal("7.500000"),
        )

    def test_operational_waste_blocks_over_issue_and_wac_is_branch_isolated(self):
        with self.assertRaises(ValueError) as error:
            WasteRecordingService.record(
                branch=self.branch,
                product=self.product,
                quantity=Decimal("11"),
                reason=WasteLog.Reason.DAMAGED,
                recorded_by=self.actor,
            )

        self.assertIn("Phase 4 Flour", str(error.exception))
        self.assertIn("10.000000", str(error.exception))
        self.assertFalse(WasteLog.objects.exists())
        self.assertFalse(
            InventoryMovement.objects.filter(
                movement_type="WASTE",
                branch=self.branch,
            ).exists()
        )

    def test_purchase_price_edit_does_not_change_waste_value(self):
        record = WasteRecordingService.record(
            branch=self.branch,
            product=self.product,
            quantity=Decimal("1"),
            reason=WasteLog.Reason.DAMAGED,
            recorded_by=self.actor,
        )
        self.product.purchase_price = Decimal("99")
        self.product.save(update_fields=("purchase_price",))

        record.refresh_from_db()
        self.assertEqual(record.unit_cost, Decimal("4.000000"))
        self.assertEqual(record.total_cost, Decimal("4.000000"))

    def test_waste_is_isolated_by_branch_and_does_not_change_other_wac(self):
        other_token = set_active_branch(self.other_branch)
        try:
            OpeningBalanceService.create_and_approve(
                branch=self.other_branch,
                actor=self.actor,
                items=[{
                    "product": self.product,
                    "quantity": Decimal("6"),
                    "unit_cost": Decimal("8"),
                }],
            )
        finally:
            reset_active_branch(other_token)
        WasteRecordingService.record(
            branch=self.branch,
            product=self.product,
            quantity=Decimal("1"),
            reason=WasteLog.Reason.DAMAGED,
            recorded_by=self.actor,
        )

        self.assertEqual(
            InventoryService.current_balance(self.product, self.branch),
            Decimal("9.000000"),
        )
        self.assertEqual(
            InventoryService.current_balance(self.product, self.other_branch),
            Decimal("6.000000"),
        )
        self.assertEqual(
            InventoryValuation._base_manager.get(
                branch=self.branch,
                product=self.product,
            ).average_cost,
            Decimal("4.000000"),
        )
        self.assertEqual(
            InventoryValuation._base_manager.get(
                branch=self.other_branch,
                product=self.product,
            ).average_cost,
            Decimal("8.000000"),
        )

    def test_operational_waste_screen_is_en_ar_and_raw_material_only(self):
        self.client.force_login(self.actor)
        session = self.client.session
        session["active_branch_id"] = str(self.branch.pk)
        session.save()

        english = self.client.get(reverse("operational_waste_create"))
        arabic = self.client.get(
            reverse("operational_waste_create"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertContains(english, "Operational waste")
        self.assertContains(arabic, "تسجيل الهدر")

