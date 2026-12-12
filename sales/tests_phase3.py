from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from finance.models import CashBox, TillSession
from inventory.opening_balances import OpeningBalanceService
from inventory.models import InventoryMovement
from products.models import Product
from parties.models import Party
from reports.services import sales_summary
from sales.models import SalesInvoice, SalesItem
from sales.services import SalesPostingService
from tenancy.context import reset_active_branch, set_active_branch
from tenancy.models import Branch, Company


class HistoricalSalesCostPhase3Tests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Historical Cost Test Company",
            slug="historical-cost-test-company",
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
            product_code="HIST-COST-1",
            name="Historical Cost Item",
            purchase_price=Decimal("2.00"),
        )
        self.customer = Party.objects.create(
            company=self.company,
            party_type="CUSTOMER",
            name="Historical Cost Customer",
        )
        self.actor = get_user_model().objects.create_user(
            username="historical-cost-cashier",
            password="test-password",
        )
        self.cashbox = CashBox.objects.create(
            branch=self.branch,
            name="Historical Cost Cash Box",
        )
        self.till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=self.actor,
            opening_amount=Decimal("0"),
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
            invoice_no="HIST-COST-INV",
            customer=self.customer,
            till_session=self.till,
            invoice_total=Decimal("20.00"),
            net_total=Decimal("20.00"),
            payment_amount=Decimal("20.00"),
            received_amount=Decimal("20.00"),
            payment_status="paid",
        )
        SalesItem.objects.create(
            branch=self.branch,
            invoice=self.invoice,
            product=self.product,
            qty=Decimal("2.00"),
            unit_price=Decimal("10.00"),
            line_total=Decimal("20.00"),
        )

    def test_sale_and_cogs_keep_cost_snapshot_after_product_price_change(self):
        SalesPostingService.post_invoice(
            self.invoice.pk,
            till_session=self.till,
            record_cash_receipt=False,
            created_by=self.actor,
        )
        sale_movement = InventoryMovement.objects.get(
            branch=self.branch,
            product=self.product,
            movement_type="SALE",
        )
        self.assertEqual(sale_movement.unit_cost, Decimal("5.000000"))
        self.assertEqual(sale_movement.total_cost, Decimal("10.000000"))

        self.product.purchase_price = Decimal("99.00")
        self.product.save(update_fields=("purchase_price",))

        summary = sales_summary(
            {"valid": True, "date_from": None, "date_to": None},
            {"active": False},
            can_view_costs=True,
            branch_ids=[self.branch.pk],
        )
        self.assertEqual(summary["order_count"], 1)
        self.assertTrue(summary["cost_coverage_complete"])
        self.assertEqual(summary["cost"], Decimal("10.00"))

    def test_retail_posting_rejects_quantity_above_branch_stock(self):
        item = self.invoice.items.get()
        item.qty = Decimal("11")
        item.line_total = Decimal("110")
        item.save(update_fields=("qty", "line_total"))

        with self.assertRaises(ValueError) as error:
            SalesPostingService.post_invoice(
                self.invoice.pk,
                till_session=self.till,
                record_cash_receipt=False,
                created_by=self.actor,
            )
        self.assertIn(self.product.name, str(error.exception))
        self.assertIn("10.000000", str(error.exception))

        self.invoice.refresh_from_db()
        self.assertFalse(self.invoice.is_posted)
        self.assertFalse(
            InventoryMovement.objects.filter(
                movement_type="SALE",
                branch=self.branch,
            ).exists()
        )
