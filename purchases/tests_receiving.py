from datetime import date
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from finance.models import CashBox
from inventory.models import InventoryMovement, InventoryValuation
from inventory.services import InventoryService
from parties.models import Party
from products.models import Product
from purchases.models import (
    PurchaseInvoice,
    PurchaseItem,
    PurchaseOrder,
    PurchaseOrderItem,
    ReceivingDocument,
)
from purchases.services import PurchasePostingService, ReceivingService
from tenancy.context import reset_active_branch, set_active_branch
from tenancy.models import Branch, Company


class ReceivingServiceTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Receiving Test Company",
            slug="receiving-test-company",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="MAIN",
            name="Main Branch",
        )
        self.branch_token = set_active_branch(self.branch)
        self.addCleanup(reset_active_branch, self.branch_token)
        self.supplier = Party.objects.create(
            company=self.company,
            party_type="SUPPLIER",
            name="Receiving Supplier",
        )
        self.product = Product.objects.create(
            company=self.company,
            product_code="RECEIVE-1",
            name="Receiving Product",
            purchase_unit="each",
            purchase_to_stock_factor=Decimal("1"),
        )
        self.other_product = Product.objects.create(
            company=self.company,
            product_code="RECEIVE-2",
            name="Second Receiving Product",
            purchase_unit="each",
            purchase_to_stock_factor=Decimal("1"),
        )
        self.actor = get_user_model().objects.create_user(
            username="receiving-actor",
            password="test-password",
        )
        CashBox.objects.create(branch=self.branch, name="Receiving Cash Box")

    def receipt_items(self, product=None, quantity="5", cost="2"):
        return [{
            "product": product or self.product,
            "quantity_in": Decimal(quantity),
            "unit_cost": Decimal(cost),
            "unit_of_measure": "each",
            "purchase_to_stock_factor": Decimal("1"),
        }]

    def create_order(self, *, branch=None, quantity="5"):
        order = PurchaseOrder.objects.create(
            branch=branch or self.branch,
            supplier=self.supplier,
            status=PurchaseOrder.Status.DRAFT,
            due_date=date(2026, 12, 1),
        )
        PurchaseOrderItem.objects.create(
            branch=branch or self.branch,
            purchase_order=order,
            product=self.product,
            qty=Decimal(quantity),
            unit_price=Decimal("2"),
            purchase_unit="each",
            purchase_to_stock_factor=Decimal("1"),
        )
        return order

    def receive(self, *, purchase_order=None, items=None, **kwargs):
        return ReceivingService.create_and_post(
            supplier=kwargs.pop("supplier", self.supplier),
            branch=kwargs.pop("branch", self.branch),
            receiving_date=kwargs.pop("receiving_date", timezone.now()),
            receiving_user=kwargs.pop("receiving_user", self.actor),
            purchase_order=purchase_order,
            items=items or self.receipt_items(),
            **kwargs,
        )

    def test_purchase_order_can_exist_without_receipt_or_stock_movement(self):
        order = self.create_order()

        self.assertEqual(order.status, PurchaseOrder.Status.DRAFT)
        self.assertFalse(ReceivingDocument.objects.exists())
        self.assertFalse(InventoryMovement.objects.exists())

    def test_purchase_order_cannot_be_marked_posted_without_a_receipt(self):
        order = self.create_order()
        order.status = PurchaseOrder.Status.POSTED

        with self.assertRaises(ValidationError):
            order.save()

        order.refresh_from_db()
        self.assertEqual(order.status, PurchaseOrder.Status.DRAFT)

    def test_manual_receipt_without_purchase_order_posts_documented_stock(self):
        document = self.receive()

        movement = InventoryMovement.objects.get()
        self.assertEqual(document.status, ReceivingDocument.Status.POSTED)
        self.assertIsNone(document.purchase_order_id)
        self.assertEqual(movement.movement_type, "PURCHASE")
        self.assertEqual(movement.qty_in, Decimal("5"))

    def test_receipt_referencing_missing_purchase_order_fails(self):
        with self.assertRaises(ValidationError):
            self.receive(purchase_order=uuid4())

        self.assertFalse(ReceivingDocument.objects.exists())
        self.assertFalse(InventoryMovement.objects.exists())

    def test_receipt_for_already_posted_purchase_order_fails(self):
        order = self.create_order()
        self.receive(purchase_order=order)

        with self.assertRaises(ValidationError):
            self.receive(purchase_order=order)

        self.assertEqual(InventoryMovement.objects.count(), 1)

    def test_receipt_for_order_outside_active_branch_fails(self):
        other_branch = Branch.objects.create(
            company=self.company,
            code="OTHER",
            name="Other Branch",
        )
        token = set_active_branch(other_branch)
        try:
            order = self.create_order(branch=other_branch)
        finally:
            reset_active_branch(token)

        with self.assertRaises(ValidationError):
            self.receive(purchase_order=order)

        self.assertFalse(InventoryMovement.objects.exists())

    def test_zero_quantity_receipt_records_zero_cost_without_changing_wac(self):
        self.receive(items=self.receipt_items(quantity="5", cost="4"))
        valuation = InventoryValuation.objects.get(
            branch=self.branch,
            product=self.product,
        )
        original_cost = valuation.average_cost

        self.receive(items=self.receipt_items(quantity="0", cost="0"))

        zero_movement = InventoryMovement.objects.order_by("-pk").first()
        valuation.refresh_from_db()
        self.assertEqual(zero_movement.qty_in, Decimal("0"))
        self.assertEqual(zero_movement.unit_cost, Decimal("0"))
        self.assertEqual(valuation.average_cost, original_cost)

    def test_wac_uses_weighted_quantity_and_cost(self):
        reference_price = self.product.purchase_price
        self.receive(items=self.receipt_items(quantity="10", cost="2"))
        self.receive(items=self.receipt_items(quantity="10", cost="4"))

        valuation = InventoryValuation.objects.get(
            branch=self.branch,
            product=self.product,
        )
        self.assertEqual(
            ReceivingService._branch_balance(self.product, self.branch.pk),
            Decimal("20"),
        )
        self.assertEqual(valuation.average_cost, Decimal("3"))
        self.assertEqual(
            InventoryMovement.objects.order_by("-pk").first().unit_cost,
            Decimal("4"),
        )
        self.product.refresh_from_db()
        self.assertEqual(self.product.purchase_price, reference_price)

    def test_receipt_requires_a_valuation_baseline_for_existing_unvalued_stock(self):
        InventoryMovement.objects.create(
            branch=self.branch,
            product=self.product,
            movement_type="OPENING",
            qty_in=Decimal("3"),
            balance_after=Decimal("3"),
        )

        with self.assertRaises(ValidationError):
            self.receive(items=self.receipt_items(quantity="1", cost="2"))

        self.assertEqual(InventoryMovement.objects.count(), 1)

        self.receive(items=self.receipt_items(quantity="0", cost="0"))

        zero_movement = InventoryMovement.objects.order_by("-pk").first()
        self.assertEqual(zero_movement.qty_in, Decimal("0"))
        self.assertEqual(zero_movement.unit_cost, Decimal("0"))
        self.assertFalse(
            InventoryValuation.objects.filter(
                branch=self.branch,
                product=self.product,
            ).exists()
        )

    def test_wac_is_independent_for_the_same_product_in_another_branch(self):
        self.receive(items=self.receipt_items(quantity="10", cost="2"))
        other_branch = Branch.objects.create(
            company=self.company,
            code="OTHER",
            name="Other Branch",
        )
        token = set_active_branch(other_branch)
        try:
            ReceivingService.create_and_post(
                supplier=self.supplier,
                branch=other_branch,
                receiving_date=timezone.now(),
                receiving_user=self.actor,
                items=self.receipt_items(quantity="10", cost="8"),
            )
        finally:
            reset_active_branch(token)

        self.assertEqual(
            InventoryValuation._base_manager.get(
                branch=self.branch,
                product=self.product,
            ).average_cost,
            Decimal("2"),
        )
        self.assertEqual(
            InventoryValuation._base_manager.get(
                branch=other_branch,
                product=self.product,
            ).average_cost,
            Decimal("8"),
        )

    def test_multi_item_receipt_creates_one_movement_per_line(self):
        items = self.receipt_items()
        items.extend(self.receipt_items(
            product=self.other_product,
            quantity="3",
            cost="7",
        ))

        document = self.receive(items=items)

        self.assertEqual(document.items.count(), 2)
        self.assertEqual(InventoryMovement.objects.count(), 2)
        self.assertEqual(
            {movement.receiving_document_item.receiving_document_id
             for movement in InventoryMovement.objects.all()},
            {document.pk},
        )

    def test_posting_same_receipt_twice_does_not_duplicate_movement(self):
        document = self.receive()

        self.assertFalse(ReceivingService.post_document(document.pk, self.actor))
        self.assertEqual(InventoryMovement.objects.count(), 1)

    def test_posted_receipt_and_items_are_immutable(self):
        document = self.receive()
        document.notes = "Changed after posting"
        with self.assertRaises(ValidationError):
            document.save()

        item = document.items.get()
        item.quantity_in = Decimal("99")
        with self.assertRaises(ValidationError):
            item.save()

        self.assertEqual(
            InventoryMovement.objects.get().qty_in,
            Decimal("5.000000"),
        )

    def test_purchase_order_is_marked_posted_only_after_receipt(self):
        order = self.create_order()
        self.assertEqual(order.status, PurchaseOrder.Status.DRAFT)

        self.receive(purchase_order=order)

        order.refresh_from_db()
        self.assertEqual(order.status, PurchaseOrder.Status.POSTED)

    def test_partial_receipts_post_only_when_order_quantity_is_fulfilled(self):
        order = self.create_order(quantity="10")
        self.receive(
            purchase_order=order,
            items=self.receipt_items(quantity="4", cost="2"),
        )
        order.refresh_from_db()
        self.assertEqual(order.status, PurchaseOrder.Status.PARTIALLY_RECEIVED)

        self.receive(
            purchase_order=order,
            items=self.receipt_items(quantity="6", cost="3"),
        )
        order.refresh_from_db()
        self.assertEqual(order.status, PurchaseOrder.Status.POSTED)

    def test_partial_receipt_of_multi_item_order_keeps_remaining_lines_open(self):
        order = self.create_order()
        PurchaseOrderItem.objects.create(
            branch=self.branch,
            purchase_order=order,
            product=self.other_product,
            qty=Decimal("2"),
            unit_price=Decimal("7"),
            purchase_unit="each",
            purchase_to_stock_factor=Decimal("1"),
        )

        self.receive(
            purchase_order=order,
            items=self.receipt_items(quantity="5", cost="2"),
        )
        order.refresh_from_db()
        self.assertEqual(order.status, PurchaseOrder.Status.PARTIALLY_RECEIVED)

        self.receive(
            purchase_order=order,
            items=self.receipt_items(
                product=self.other_product,
                quantity="2",
                cost="7",
            ),
        )
        order.refresh_from_db()
        self.assertEqual(order.status, PurchaseOrder.Status.POSTED)

    def test_receipt_conversion_uses_stock_unit_quantity_and_cost(self):
        order = PurchaseOrder.objects.create(
            branch=self.branch,
            supplier=self.supplier,
        )
        PurchaseOrderItem.objects.create(
            branch=self.branch,
            purchase_order=order,
            product=self.product,
            qty=Decimal("3"),
            unit_price=Decimal("24"),
            purchase_unit="carton",
            purchase_to_stock_factor=Decimal("4"),
        )

        self.receive(
            purchase_order=order,
            items=self.receipt_items(quantity="2", cost="24"),
        )

        movement = InventoryMovement.objects.get()
        self.assertEqual(movement.qty_in, Decimal("8.000000"))
        self.assertEqual(movement.unit_cost, Decimal("6.000000"))
        self.assertEqual(
            InventoryValuation.objects.get(
                branch=self.branch,
                product=self.product,
            ).average_cost,
            Decimal("6.000000"),
        )

    def test_receipt_rejects_supplier_mismatch_with_purchase_order(self):
        other_supplier = Party.objects.create(
            company=self.company,
            party_type="SUPPLIER",
            name="Other supplier",
        )
        order = self.create_order()

        with self.assertRaises(ValidationError):
            self.receive(purchase_order=order, supplier=other_supplier)

        self.assertFalse(InventoryMovement.objects.exists())

    def test_receipt_cannot_exceed_purchase_order_quantity(self):
        order = self.create_order(quantity="5")

        with self.assertRaises(ValidationError):
            self.receive(
                purchase_order=order,
                items=self.receipt_items(quantity="6", cost="2"),
            )

        self.assertFalse(InventoryMovement.objects.exists())

    def test_inventory_service_rejects_purchase_without_receipt_source(self):
        with self.assertRaises(ValueError):
            InventoryService.add_stock(
                product=self.product,
                qty=Decimal("1"),
                movement_type="PURCHASE",
            )

        self.assertFalse(InventoryMovement.objects.exists())

    def test_legacy_invoice_posting_requires_a_separate_actual_receipt(self):
        invoice = PurchaseInvoice.objects.create(
            branch=self.branch,
            invoice_no="RECEIVING-LEGACY-1",
            supplier=self.supplier,
            invoice_total=Decimal("10"),
        )
        PurchaseItem.objects.create(
            branch=self.branch,
            invoice=invoice,
            product=self.product,
            qty=Decimal("5"),
            unit_price=Decimal("2"),
            line_total=Decimal("10"),
            purchase_unit="each",
            purchase_to_stock_factor=Decimal("1"),
        )

        self.assertTrue(PurchasePostingService.post_invoice(invoice.pk, self.actor))

        self.assertFalse(ReceivingDocument.objects.exists())
        self.assertFalse(InventoryMovement.objects.exists())

        document = self.receive(
            purchase_invoice=invoice,
            items=self.receipt_items(quantity="3", cost="2"),
        )
        movement = InventoryMovement.objects.get()
        self.assertEqual(movement.receiving_document_item.receiving_document, document)
        self.assertEqual(document.receiving_user, self.actor)
        self.assertEqual(document.items.get().quantity_in, Decimal("3"))
