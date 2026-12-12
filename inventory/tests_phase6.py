from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connections, connection, transaction
from django.test import TestCase, TransactionTestCase

from inventory.models import (
    InventoryMovement,
    InventoryTransfer,
    InventoryTransferAudit,
    InventoryTransferItem,
    InventoryValuation,
)
from inventory.opening_balances import OpeningBalanceService
from inventory.services import InventoryService
from inventory.transfers import InventoryTransferService
from products.models import Product
from tenancy.context import reset_active_branch, set_active_branch
from tenancy.models import Branch, Company


class InventoryTransferPhase6Tests(TestCase):
    def setUp(self):
        self.company_a = Company.objects.create(
            name="Transfer Company A",
            slug="transfer-company-a",
        )
        self.company_b = Company.objects.create(
            name="Transfer Company B",
            slug="transfer-company-b",
        )
        self.branch_a = Branch.objects.create(
            company=self.company_a,
            code="A",
            name="Branch A",
        )
        self.branch_b = Branch.objects.create(
            company=self.company_a,
            code="B",
            name="Branch B",
        )
        self.branch_c = Branch.objects.create(
            company=self.company_b,
            code="C",
            name="Branch C",
        )
        self.token = set_active_branch(self.branch_a)
        self.addCleanup(reset_active_branch, self.token)
        self.actor = get_user_model().objects.create_user(
            username="transfer-actor",
            password="test-password",
        )
        self.product = Product.objects.create(
            company=self.company_a,
            product_code="TRANSFER-P6",
            name="Transfer Flour",
            is_stock_item=True,
        )
        self.menu_product = Product.objects.create(
            company=self.company_a,
            product_code="TRANSFER-MENU-P6",
            name="Transfer Menu",
            is_stock_item=False,
        )
        OpeningBalanceService.create_and_approve(
            branch=self.branch_a,
            actor=self.actor,
            items=[{
                "product": self.product,
                "quantity": Decimal("10"),
                "unit_cost": Decimal("4"),
            }],
        )
        destination_token = set_active_branch(self.branch_b)
        try:
            OpeningBalanceService.create_and_approve(
                branch=self.branch_b,
                actor=self.actor,
                items=[{
                    "product": self.product,
                    "quantity": Decimal("6"),
                    "unit_cost": Decimal("8"),
                }],
            )
        finally:
            reset_active_branch(destination_token)

    def create_transfer(self, quantity="2.000000"):
        return InventoryTransferService.create(
            source_branch=self.branch_a,
            destination_branch=self.branch_b,
            actor=self.actor,
            items=[{
                "product": self.product,
                "quantity": Decimal(quantity),
            }],
        )

    def test_dispatch_snapshot_receipt_and_receipt_idempotency(self):
        transfer = self.create_transfer("2")
        line = transfer.items.get()
        dispatched = InventoryTransferService.dispatch(
            line_id=line.pk,
            actor=self.actor,
        )
        out = InventoryMovement.objects.get(
            movement_type="TRANSFER_OUT",
            transfer_item=line,
        )
        self.assertEqual(dispatched.status, InventoryTransferItem.Status.DISPATCHED)
        self.assertEqual(out.unit_cost, Decimal("4.000000"))
        self.assertEqual(out.total_cost, Decimal("8.000000"))

        destination_token = set_active_branch(self.branch_b)
        try:
            received = InventoryTransferService.receive(
                line_id=line.pk,
                destination_branch=self.branch_b,
                actor=self.actor,
            )
            second = InventoryTransferService.receive(
                line_id=line.pk,
                destination_branch=self.branch_b,
                actor=self.actor,
            )
        finally:
            reset_active_branch(destination_token)
        ins = InventoryMovement._base_manager.filter(
            movement_type="TRANSFER_IN",
            transfer_item=line,
        )
        self.assertEqual(received.status, InventoryTransferItem.Status.RECEIVED)
        self.assertEqual(second.status, InventoryTransferItem.Status.RECEIVED)
        self.assertEqual(ins.count(), 1)
        valuation = InventoryValuation._base_manager.get(
            branch=self.branch_b,
            product=self.product,
        )
        self.assertEqual(
            valuation.average_cost,
            Decimal("7.000000"),
        )

    def test_dispatch_negative_and_redispatch_are_blocked(self):
        transfer = self.create_transfer("11")
        line = transfer.items.get()
        with self.assertRaises(ValueError):
            InventoryTransferService.dispatch(line_id=line.pk, actor=self.actor)
        line.refresh_from_db()
        self.assertEqual(line.status, InventoryTransferItem.Status.DRAFT)

        valid = self.create_transfer("2")
        valid_line = valid.items.get()
        InventoryTransferService.dispatch(
            line_id=valid_line.pk,
            actor=self.actor,
        )
        with self.assertRaises(ValidationError):
            InventoryTransferService.dispatch(
                line_id=valid_line.pk,
                actor=self.actor,
            )

    def test_empty_destination_establishes_transfer_cost(self):
        empty_branch = Branch.objects.create(
            company=self.company_a,
            code="EMPTY",
            name="Empty Branch",
        )
        transfer = InventoryTransferService.create(
            source_branch=self.branch_a,
            destination_branch=empty_branch,
            actor=self.actor,
            items=[{"product": self.product, "quantity": Decimal("2")}],
        )
        line = transfer.items.get()
        InventoryTransferService.dispatch(line_id=line.pk, actor=self.actor)
        empty_token = set_active_branch(empty_branch)
        try:
            InventoryTransferService.receive(
                line_id=line.pk,
                destination_branch=empty_branch,
                actor=self.actor,
            )
        finally:
            reset_active_branch(empty_token)
        valuation = InventoryValuation._base_manager.get(
            branch=empty_branch,
            product=self.product,
        )
        self.assertEqual(valuation.average_cost, Decimal("4.000000"))

    def test_inflight_neither_branch_balance_and_scope_guards(self):
        transfer = self.create_transfer("3")
        line = transfer.items.get()
        InventoryTransferService.dispatch(line_id=line.pk, actor=self.actor)
        self.assertEqual(
            InventoryService.current_balance(self.product, self.branch_a),
            Decimal("7"),
        )
        self.assertEqual(
            InventoryService.current_balance(self.product, self.branch_b),
            Decimal("6"),
        )

        with self.assertRaises(ValidationError):
            InventoryTransferService.create(
                source_branch=self.branch_a,
                destination_branch=self.branch_a,
                actor=self.actor,
                items=[{"product": self.product, "quantity": Decimal("1")}],
            )
        with self.assertRaises(ValidationError):
            InventoryTransferService.create(
                source_branch=self.branch_a,
                destination_branch=self.branch_c,
                actor=self.actor,
                items=[{"product": self.product, "quantity": Decimal("1")}],
            )
        with self.assertRaises(ValidationError):
            InventoryTransferService.create(
                source_branch=self.branch_a,
                destination_branch=self.branch_b,
                actor=self.actor,
                items=[{"product": self.menu_product, "quantity": Decimal("1")}],
            )
        with self.assertRaises(ValidationError):
            InventoryTransferService.create(
                source_branch=self.branch_a,
                destination_branch=self.branch_b,
                actor=self.actor,
                items=[{"product": self.product, "quantity": Decimal("0")}],
            )

    def test_cancel_draft_only_and_audit_events(self):
        transfer = self.create_transfer("2")
        line = transfer.items.get()
        cancelled = InventoryTransferService.cancel(
            line_id=line.pk,
            actor=self.actor,
            reason="Cancelled before dispatch",
        )
        self.assertEqual(cancelled.status, InventoryTransferItem.Status.CANCELLED)
        self.assertTrue(
            InventoryTransferAudit.objects.filter(
                transfer=transfer,
                from_status=InventoryTransferItem.Status.DRAFT,
                to_status=InventoryTransferItem.Status.CANCELLED,
            ).exists()
        )

        dispatched = self.create_transfer("2")
        dispatched_line = dispatched.items.get()
        InventoryTransferService.dispatch(
            line_id=dispatched_line.pk,
            actor=self.actor,
        )
        with self.assertRaises(ValidationError):
            InventoryTransferService.cancel(
                line_id=dispatched_line.pk,
                actor=self.actor,
                reason="Recall",
            )

    def test_branch_isolation_and_six_decimal_precision(self):
        transfer = self.create_transfer("1.234567")
        line = transfer.items.get()
        InventoryTransferService.dispatch(
            line_id=line.pk,
            actor=self.actor,
        )
        destination_token = set_active_branch(self.branch_b)
        try:
            InventoryTransferService.receive(
                line_id=line.pk,
                destination_branch=self.branch_b,
                actor=self.actor,
            )
        finally:
            reset_active_branch(destination_token)

        source_balance = InventoryService.current_balance(
            self.product,
            self.branch_a,
        )
        destination_balance = InventoryService.current_balance(
            self.product,
            self.branch_b,
        )
        self.assertEqual(source_balance, Decimal("8.765433"))
        self.assertEqual(destination_balance, Decimal("7.234567"))
        out = InventoryMovement._base_manager.get(
            transfer_item=line,
            movement_type="TRANSFER_OUT",
        )
        ins = InventoryMovement._base_manager.get(
            transfer_item=line,
            movement_type="TRANSFER_IN",
        )
        self.assertEqual(out.qty_out, Decimal("1.234567"))
        self.assertEqual(ins.qty_in, Decimal("1.234567"))


class InventoryTransferConcurrencyPhase6Tests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.company = Company.objects.create(
            name="Transfer Concurrency Company",
            slug="transfer-concurrency-company",
        )
        self.source = Branch.objects.create(
            company=self.company,
            code="SOURCE",
            name="Source",
        )
        self.destination = Branch.objects.create(
            company=self.company,
            code="DEST",
            name="Destination",
        )
        self.actor = get_user_model().objects.create_user(
            username="transfer-concurrency",
            password="test-password",
        )
        self.product = Product.objects.create(
            company=self.company,
            product_code="TRANSFER-CONCURRENT",
            name="Concurrent Transfer Product",
            is_stock_item=True,
        )
        source_token = set_active_branch(self.source)
        try:
            OpeningBalanceService.create_and_approve(
                branch=self.source,
                actor=self.actor,
                items=[{
                    "product": self.product,
                    "quantity": Decimal("5"),
                    "unit_cost": Decimal("3"),
                }],
            )
        finally:
            reset_active_branch(source_token)
        transfer = InventoryTransferService.create(
            source_branch=self.source,
            destination_branch=self.destination,
            actor=self.actor,
            items=[{"product": self.product, "quantity": Decimal("2")}],
        )
        self.line = transfer.items.get()
        InventoryTransferService.dispatch(
            line_id=self.line.pk,
            actor=self.actor,
        )

    def test_parallel_receipts_create_one_movement(self):
        if not connection.features.has_select_for_update:
            self.skipTest("Database backend does not support row locks.")

        barrier = Barrier(2)

        def receive_once():
            barrier.wait(timeout=10)
            destination_token = set_active_branch(self.destination)
            try:
                return InventoryTransferService.receive(
                    line_id=self.line.pk,
                    destination_branch=self.destination,
                    actor=self.actor,
                )
            finally:
                reset_active_branch(destination_token)
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: receive_once(), range(2)))

        self.assertEqual(
            InventoryMovement.objects.filter(
                transfer_item=self.line,
                movement_type="TRANSFER_IN",
            ).count(),
            1,
        )
