from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from finance.models import CashBox, TillSession
from inventory.opening_balances import OpeningBalanceService
from inventory.models import InventoryMovement
from parties.models import Party
from products.models import Product
from sales.models import SalesInvoice, SalesItem, SalesReturn
from sales.services import SalesReturnError, SalesReturnService
from tenancy.context import reset_active_branch, set_active_branch
from tenancy.models import Branch, Company


class SalesReturnDispositionPhase4Tests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Phase 4 Sales Return Company",
            slug="phase-4-sales-return-company",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="RET",
            name="Return Branch",
        )
        self.branch_token = set_active_branch(self.branch)
        self.addCleanup(reset_active_branch, self.branch_token)
        self.actor = get_user_model().objects.create_user(
            username="phase4-return-user",
            password="test-password",
        )
        self.cashbox = CashBox.objects.create(
            branch=self.branch,
            name="Phase 4 Return Cash Box",
        )
        self.till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=self.actor,
        )
        self.customer = Party.objects.create(
            company=self.company,
            party_type="CUSTOMER",
            name="Phase 4 Customer",
        )
        self.product = Product.objects.create(
            company=self.company,
            product_code="RETURN-P4",
            name="Phase 4 Return Item",
            is_stock_item=True,
            purchase_price=Decimal("2.00"),
        )
        OpeningBalanceService.create_and_approve(
            branch=self.branch,
            actor=self.actor,
            items=[{
                "product": self.product,
                "quantity": Decimal("10"),
                "unit_cost": Decimal("5"),
            }],
        )
        self.invoice = SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no="P4-RETURN-INVOICE",
            customer=self.customer,
            till_session=self.till,
            invoice_total=Decimal("20"),
            net_total=Decimal("20"),
            payment_amount=Decimal("20"),
            received_amount=Decimal("20"),
            payment_status="paid",
            is_posted=True,
        )
        self.item = SalesItem.objects.create(
            branch=self.branch,
            invoice=self.invoice,
            product=self.product,
            qty=Decimal("2"),
            unit_price=Decimal("10"),
            line_total=Decimal("20"),
        )
        InventoryMovement.objects.create(
            branch=self.branch,
            product=self.product,
            movement_type="SALE",
            reference_no=self.invoice.invoice_no,
            qty_out=Decimal("2"),
            unit_cost=Decimal("5"),
        )

    def test_restock_return_requires_explicit_disposition_and_snapshot_cost(self):
        sales_return = SalesReturnService.create_return(
            invoice_id=self.invoice.pk,
            quantities={self.item.pk: Decimal("1")},
            dispositions={self.item.pk: "restock"},
            reason="Restock test",
            till_session=self.till,
            created_by=self.actor,
        )

        line = sales_return.items.get()
        movement = InventoryMovement.objects.get(
            movement_type="RETURN",
            branch=self.branch,
            product=self.product,
        )
        self.assertEqual(line.disposition, "restock")
        self.assertEqual(line.unit_cost_snapshot, Decimal("5.000000"))
        self.assertEqual(line.total_cost_snapshot, Decimal("5.000000"))
        self.assertFalse(line.cost_source_incomplete)
        self.assertEqual(movement.qty_in, Decimal("1"))
        self.assertEqual(movement.unit_cost, Decimal("5.000000"))

    def test_discard_return_has_no_movement_and_auditable_line(self):
        sales_return = SalesReturnService.create_return(
            invoice_id=self.invoice.pk,
            quantities={self.item.pk: Decimal("1")},
            dispositions={self.item.pk: "discard"},
            reason="Damaged return",
            till_session=self.till,
            created_by=self.actor,
        )

        line = sales_return.items.get()
        self.assertEqual(line.disposition, "discard")
        self.assertFalse(
            InventoryMovement.objects.filter(
                movement_type="RETURN",
                branch=self.branch,
                product=self.product,
            ).exists()
        )

    def test_over_return_is_rejected_by_cumulative_quantity_lock(self):
        with self.assertRaises(SalesReturnError):
            SalesReturnService.create_return(
                invoice_id=self.invoice.pk,
                quantities={self.item.pk: Decimal("3")},
                dispositions={self.item.pk: "restock"},
                reason="Over return",
                till_session=self.till,
                created_by=self.actor,
            )

    def test_missing_original_snapshot_flags_return_cost_incomplete(self):
        InventoryMovement.objects.filter(
            branch=self.branch,
            product=self.product,
            movement_type="SALE",
            reference_no=self.invoice.invoice_no,
        ).delete()

        sales_return = SalesReturnService.create_return(
            invoice_id=self.invoice.pk,
            quantities={self.item.pk: Decimal("1")},
            dispositions={self.item.pk: "restock"},
            reason="Missing snapshot",
            till_session=self.till,
            created_by=self.actor,
        )

        line = sales_return.items.get()
        self.assertTrue(line.cost_source_incomplete)
        self.assertIsNone(line.unit_cost_snapshot)
        self.assertIsNone(line.total_cost_snapshot)
