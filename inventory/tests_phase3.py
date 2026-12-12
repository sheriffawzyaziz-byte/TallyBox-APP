from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connections, connection
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils.translation import override

from core.models import SystemSetting
from inventory.models import InventoryMovement, InventoryValuation
from inventory.services import InventoryService
from inventory.opening_balances import OpeningBalanceService
from products.models import Product
from tenancy.context import reset_active_branch, set_active_branch
from tenancy.models import Branch, Company


class OpeningBalancePhase3Tests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Opening Balance Test Company",
            slug="opening-balance-test-company",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="MAIN",
            name="Main Branch",
        )
        self.branch_token = set_active_branch(self.branch)
        self.addCleanup(reset_active_branch, self.branch_token)
        self.product = Product.objects.create(
            company=self.company,
            product_code="OPENING-1",
            name="Opening Stock Item",
        )
        self.actor = get_user_model().objects.create_superuser(
            username="opening-approver",
            password="test-password",
        )
        SystemSetting.objects.create(
            company=self.company,
            company_name=self.company.name,
            inventory_enabled=True,
        )

    def create_opening(self, *, quantity="10", unit_cost="2.500000"):
        return OpeningBalanceService.create_and_approve(
            branch=self.branch,
            actor=self.actor,
            items=[{
                "product": self.product,
                "quantity": Decimal(quantity),
                "unit_cost": Decimal(unit_cost),
            }],
        )

    def test_opening_balance_screen_has_english_and_arabic_labels(self):
        self.client.force_login(self.actor)

        english = self.client.get(reverse("opening_balance_create"))
        arabic = self.client.get(
            reverse("opening_balance_create"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertContains(english, "Approved opening balance")
        self.assertContains(english, "Documented unit cost")
        self.assertContains(arabic, "الرصيد الافتتاحي المعتمد")
        self.assertContains(arabic, "تكلفة الوحدة الموثقة")

    def test_legacy_current_stock_field_is_read_only(self):
        field = Product._meta.get_field("current_stock")
        self.assertFalse(field.editable)
        self.assertIn("Deprecated", field.help_text)

    def test_approved_opening_document_creates_costed_opening_movement(self):
        document = self.create_opening()

        movement = InventoryMovement.objects.get(
            movement_type="OPENING",
            branch=self.branch,
            product=self.product,
        )
        valuation = InventoryValuation.objects.get(
            branch=self.branch,
            product=self.product,
        )
        self.assertEqual(document.status, document.Status.APPROVED)
        self.assertEqual(movement.opening_balance_item.document_id, document.pk)
        self.assertEqual(movement.qty_in, Decimal("10"))
        self.assertEqual(movement.unit_cost, Decimal("2.500000"))
        self.assertEqual(movement.total_cost, Decimal("25.000000"))
        self.assertEqual(valuation.average_cost, Decimal("2.500000"))

    def test_opening_document_rejects_missing_unit_cost(self):
        with self.assertRaises(ValidationError):
            OpeningBalanceService.create_and_approve(
                branch=self.branch,
                actor=self.actor,
                items=[{
                    "product": self.product,
                    "quantity": Decimal("10"),
                    "unit_cost": None,
                }],
            )

        self.assertFalse(InventoryMovement.objects.exists())

    def test_inventory_service_rejects_source_less_opening_stock(self):
        with self.assertRaisesMessage(ValueError, "approved opening document"):
            InventoryService.add_stock(
                product=self.product,
                branch=self.branch,
                qty=Decimal("10"),
                movement_type="OPENING",
                unit_cost=Decimal("2.500000"),
            )

    def test_service_rejects_stock_out_with_product_and_available_quantity(self):
        self.create_opening(quantity="3")

        with self.assertRaises(ValueError) as error:
            InventoryService.remove_stock(
                product=self.product,
                branch=self.branch,
                qty=Decimal("4"),
                movement_type="SALE",
            )

        self.assertIn(self.product.name, str(error.exception))
        self.assertIn("3.000000", str(error.exception))
        self.assertEqual(InventoryMovement.objects.filter(
            movement_type="SALE",
        ).count(), 0)

    def test_stock_rejection_message_is_translated_and_names_product_and_balance(self):
        self.create_opening(quantity="3")

        with override("ar"):
            with self.assertRaises(ValueError) as error:
                InventoryService.remove_stock(
                    product=self.product,
                    branch=self.branch,
                    qty=Decimal("4"),
                    movement_type="SALE",
                )

        self.assertIn("لا يتوفر مخزون كافٍ", str(error.exception))
        self.assertIn(self.product.name, str(error.exception))
        self.assertIn("3.000000", str(error.exception))

    def test_explicit_negative_override_cannot_bypass_stock_policy(self):
        self.create_opening(quantity="1")

        with self.assertRaises(ValueError):
            InventoryService.remove_stock(
                product=self.product,
                branch=self.branch,
                qty=Decimal("2"),
                movement_type="WASTE",
                allow_negative=True,
            )

        self.assertEqual(
            InventoryService.current_balance(self.product, self.branch),
            Decimal("1.000000"),
        )

    def test_sale_waste_transfer_and_adjustment_share_negative_stock_guard(self):
        self.create_opening(quantity="3")

        for movement_type in ("SALE", "WASTE", "TRANSFER_OUT", "ADJUSTMENT"):
            with self.subTest(movement_type=movement_type):
                with self.assertRaises(ValueError) as error:
                    InventoryService.remove_stock(
                        product=self.product,
                        branch=self.branch,
                        qty=Decimal("4"),
                        movement_type=movement_type,
                    )
                self.assertIn(self.product.name, str(error.exception))
                self.assertIn("3.000000", str(error.exception))

        self.assertFalse(
            InventoryMovement._base_manager.filter(
                branch=self.branch,
                product=self.product,
                movement_type__in=(
                    "SALE",
                    "WASTE",
                    "TRANSFER_OUT",
                    "ADJUSTMENT",
                ),
            ).exists()
        )

    def test_balance_and_valuation_are_isolated_by_branch(self):
        self.create_opening(quantity="10", unit_cost="2")
        other_branch = Branch.objects.create(
            company=self.company,
            code="OTHER",
            name="Other Branch",
        )
        other_token = set_active_branch(other_branch)
        try:
            OpeningBalanceService.create_and_approve(
                branch=other_branch,
                actor=self.actor,
                items=[{
                    "product": self.product,
                    "quantity": Decimal("4"),
                    "unit_cost": Decimal("8"),
                }],
            )
            InventoryService.remove_stock(
                product=self.product,
                branch=other_branch,
                qty=Decimal("1"),
                movement_type="SALE",
            )
        finally:
            reset_active_branch(other_token)

        self.assertEqual(
            InventoryService.current_balance(self.product, self.branch),
            Decimal("10.000000"),
        )
        self.assertEqual(
            InventoryService.current_balance(self.product, other_branch),
            Decimal("3.000000"),
        )
        self.assertEqual(
            InventoryValuation._base_manager.get(
                product=self.product,
                branch=self.branch,
            ).average_cost,
            Decimal("2.000000"),
        )
        self.assertEqual(
            InventoryValuation._base_manager.get(
                product=self.product,
                branch=other_branch,
            ).average_cost,
            Decimal("8.000000"),
        )
        self.assertTrue(
            InventoryMovement._base_manager.filter(
                product=self.product,
                branch=other_branch,
                movement_type="SALE",
                unit_cost=Decimal("8"),
                total_cost=Decimal("8"),
            ).exists()
        )


class NegativeStockConcurrencyPhase3Tests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.company = Company.objects.create(
            name="Negative Stock Concurrency Company",
            slug="negative-stock-concurrency-company",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="MAIN",
            name="Main Branch",
        )
        self.product = Product.objects.create(
            company=self.company,
            product_code="NEGATIVE-CONCURRENT",
            name="Concurrent Stock Item",
        )
        self.actor = get_user_model().objects.create_user(
            username="negative-stock-actor",
            password="test-password",
        )
        branch_token = set_active_branch(self.branch)
        try:
            OpeningBalanceService.create_and_approve(
                branch=self.branch,
                actor=self.actor,
                items=[{
                    "product": self.product,
                    "quantity": Decimal("10"),
                    "unit_cost": Decimal("4"),
                }],
            )
        finally:
            reset_active_branch(branch_token)

    def test_concurrent_stock_outs_cannot_both_pass_available_balance(self):
        if not connection.features.has_select_for_update:
            self.skipTest("Database backend does not support row locks.")

        barrier = Barrier(2)

        def remove_six():
            branch_token = set_active_branch(self.branch)
            try:
                barrier.wait(timeout=10)
                try:
                    return InventoryService.remove_stock(
                        product=self.product,
                        branch=self.branch,
                        qty=Decimal("6"),
                        movement_type="SALE",
                    )
                except ValueError:
                    return "rejected"
            finally:
                reset_active_branch(branch_token)
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: remove_six(), range(2)))

        self.assertCountEqual(results, [Decimal("4.000000"), "rejected"])
        self.assertEqual(
            InventoryService.current_balance(self.product, self.branch),
            Decimal("4.000000"),
        )
        self.assertEqual(
            InventoryMovement._base_manager.filter(
                branch=self.branch,
                product=self.product,
                movement_type="SALE",
            ).count(),
            1,
        )
