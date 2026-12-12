from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from finance.models import CashBox, TillOperation, TillSession
from parties.models import Party
from products.models import Category, MajorCategory, Product
from restaurant.models import (
    OrderReturn,
    OrderReturnItem,
    RestaurantMenuItem,
    RestaurantOrder,
    RestaurantOrderItem,
    RestaurantOrderItemVoid,
    RestaurantPayment,
    RestaurantPaymentTender,
    RestaurantTable,
)
from sales.models import (
    SalesInvoice,
    SalesItem,
    SalesReturn,
    SalesReturnItem,
    SalesVoidItem,
)
from reports.services import average_check_summary, display_decimal
from tenancy.models import Branch, BranchMembership, Company


class ReportsR1ReconciliationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="reports-r1-admin",
            email="reports-r1@example.com",
            password="test-password",
        )
        self.company = Company.objects.create(
            name="Reports R1 Company",
            slug="reports-r1-company",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="R1",
            name="Reports R1 Branch",
        )
        BranchMembership.objects.create(
            user=self.user,
            branch=self.branch,
            is_default=False,
        )
        session = self.client.session
        session["active_branch_id"] = str(self.branch.pk)
        session.save()
        self.client.force_login(self.user)

        self.category = Category.objects.create(
            company=self.company,
            name_ar="Reports R1 Category",
            major_category=MajorCategory.objects.create(
                company=self.company,
                name="Reports R1 Major",
            ),
        )
        self.product = Product.objects.create(
            company=self.company,
            product_code="REPORTS-R1-ITEM",
            name="Reports R1 Item",
            category=self.category,
            purchase_price=Decimal("10.00"),
            selling_price=Decimal("100.00"),
            is_stock_item=False,
        )
        self.menu_item = RestaurantMenuItem.objects.create(
            company=self.company,
            product=self.product,
            category=self.category,
        )
        self.table = RestaurantTable.objects.create(
            branch=self.branch,
            name="Reports R1 Table",
        )
        self.customer = Party.objects.create(
            company=self.company,
            party_type="CUSTOMER",
            name="Reports R1 Customer",
        )
        self.cashbox = CashBox.objects.create(
            branch=self.branch,
            name="Reports R1 Business Cash Box",
        )
        self.till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=timezone.localdate(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=self.user,
            opening_amount=Decimal("0.00"),
        )
        self._seed_legacy_sale_and_return()
        self._seed_takeaway_split_and_partial_return()
        self._seed_dine_in_comp_and_partial_return()
        self._seed_restaurant_void()

    def _create_invoice(
        self,
        key,
        *,
        gross,
        discount="0.00",
        service="0.00",
        tax="0.00",
        total,
        payment_type="mixed",
        till_session=None,
    ):
        if till_session is None:
            till_session = getattr(self, "till", None)
        return SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no=f"REPORTS-R1-{key}",
            customer=self.customer,
            till_session=till_session,
            invoice_total=Decimal(gross),
            discount_amount=Decimal(discount),
            charge_amount=Decimal(service),
            vat_amount=Decimal(tax),
            net_total=Decimal(total),
            payment_type=payment_type,
            payment_amount=Decimal(total),
            is_posted=True,
            payment_status="paid",
        )

    def _create_order(self, key, order_type, invoice):
        return RestaurantOrder.objects.create(
            branch=self.branch,
            order_number=f"REPORTS-R1-{key}",
            order_type=order_type,
            status=RestaurantOrder.Status.COMPLETED,
            financial_status=RestaurantOrder.FinancialStatus.PAID,
            table=(
                self.table
                if order_type == RestaurantOrder.OrderType.DINE_IN
                else None
            ),
            sales_invoice=invoice,
            till_session=getattr(self, "till", None),
            created_by=self.user,
        )

    def _create_item(
        self,
        key,
        order,
        invoice,
        *,
        quantity,
        unit_price,
        comped=False,
        comp_original_price=None,
        voided=False,
    ):
        order_item = RestaurantOrderItem.objects.create(
            branch=self.branch,
            order=order,
            menu_item=self.menu_item,
            item_name=key,
            quantity=Decimal(quantity),
            unit_price=Decimal(unit_price),
            is_comped=comped,
            comp_original_unit_price=(
                Decimal(comp_original_price)
                if comp_original_price is not None
                else None
            ),
            is_voided=voided,
        )
        SalesItem.objects.create(
            branch=self.branch,
            invoice=invoice,
            product=self.product,
            qty=Decimal(quantity),
            unit_price=Decimal(unit_price),
            line_total=Decimal(quantity) * Decimal(unit_price),
        )
        return order_item

    def _add_tenders(self, key, order, total, tenders, till_session=None):
        if till_session is None:
            till_session = getattr(self, "till", None)
        payment = RestaurantPayment.objects.create(
            branch=self.branch,
            order=order,
            payment_number=f"REPORTS-R1-PAY-{key}",
            amount=Decimal(total),
            received_amount=Decimal(total),
            is_final_payment=True,
            recorded_by=self.user,
            till_session=till_session,
        )
        for payment_type, amount in tenders:
            RestaurantPaymentTender.objects.create(
                branch=self.branch,
                payment=payment,
                payment_type=payment_type,
                amount=Decimal(amount),
            )

    def _add_return(
        self,
        key,
        order,
        order_item,
        *,
        till_session=None,
        method,
        quantity,
        subtotal,
        discount,
        service,
        tax,
        total,
        cash_refund="0.00",
    ):
        if till_session is None:
            till_session = getattr(self, "till", None)
        document = OrderReturn.objects.create(
            branch=self.branch,
            order=order,
            till_session=till_session,
            return_number=f"REPORTS-R1-RETURN-{key}",
            refund_method=method,
            reason="Customer request",
            subtotal=Decimal(subtotal),
            service_charge=Decimal(service),
            tax=Decimal(tax),
            total_amount=Decimal(total),
            cash_refund_amount=Decimal(cash_refund),
            created_by=self.user,
        )
        OrderReturnItem.objects.create(
            branch=self.branch,
            return_document=document,
            order_item=order_item,
            item_name=order_item.item_name,
            quantity=Decimal(quantity),
            unit_price=order_item.unit_price,
            disposition=OrderReturnItem.Disposition.STOCK,
            subtotal_amount=Decimal(subtotal),
            discount_amount=Decimal(discount),
            service_charge_amount=Decimal(service),
            tax_amount=Decimal(tax),
            refund_amount=Decimal(total),
        )

    def _seed_legacy_sale_and_return(self):
        invoice = self._create_invoice(
            "LEGACY",
            gross="50.00",
            tax="7.00",
            total="57.00",
            payment_type="cash",
        )
        item = SalesItem.objects.create(
            branch=self.branch,
            invoice=invoice,
            product=self.product,
            qty=Decimal("1.00"),
            unit_price=Decimal("50.00"),
            line_total=Decimal("50.00"),
        )
        sales_return = SalesReturn.objects.create(
            branch=self.branch,
            return_no="REPORTS-R1-LEGACY-RETURN",
            invoice=invoice,
            till_session=getattr(self, "till", None),
            total_amount=Decimal("11.40"),
            created_by=self.user,
        )
        SalesReturnItem.objects.create(
            branch=self.branch,
            sales_return=sales_return,
            sales_item=item,
            qty=Decimal("0.20"),
            line_total=Decimal("11.40"),
        )
        SalesVoidItem.objects.create(
            branch=self.branch,
            product=self.product,
            qty=Decimal("0.25"),
            unit_price=Decimal("50.00"),
            created_by=self.user,
        )

    def _seed_takeaway_split_and_partial_return(self):
        invoice = self._create_invoice(
            "TAKEAWAY",
            gross="100.00",
            tax="14.00",
            total="114.00",
        )
        order = self._create_order(
            "TAKEAWAY",
            RestaurantOrder.OrderType.TAKEAWAY,
            invoice,
        )
        item = self._create_item(
            "Takeaway item",
            order,
            invoice,
            quantity="1.00",
            unit_price="100.00",
        )
        self._add_tenders(
            "TAKEAWAY",
            order,
            "114.00",
            (("cash", "80.00"), ("card", "34.00")),
        )
        self._add_return(
            "TAKEAWAY",
            order,
            item,
            method=OrderReturn.RefundMethod.ORIGINAL,
            quantity="0.20",
            subtotal="20.00",
            discount="0.00",
            service="0.00",
            tax="2.80",
            total="22.80",
            cash_refund="16.00",
        )

    def _seed_dine_in_comp_and_partial_return(self):
        invoice = self._create_invoice(
            "DINE-IN",
            gross="200.00",
            discount="20.00",
            service="18.00",
            tax="27.72",
            total="225.72",
        )
        order = self._create_order(
            "DINE-IN",
            RestaurantOrder.OrderType.DINE_IN,
            invoice,
        )
        first_item = self._create_item(
            "Dine-in item one",
            order,
            invoice,
            quantity="1.00",
            unit_price="100.00",
        )
        self._create_item(
            "Dine-in item two",
            order,
            invoice,
            quantity="1.00",
            unit_price="100.00",
        )
        self._create_item(
            "Comped item",
            order,
            invoice,
            quantity="1.00",
            unit_price="0.00",
            comped=True,
            comp_original_price="20.00",
        )
        self._add_tenders(
            "DINE-IN",
            order,
            "225.72",
            (("cash", "50.00"), ("card", "175.72")),
        )
        self._add_return(
            "DINE-IN",
            order,
            first_item,
            method=OrderReturn.RefundMethod.CASH,
            quantity="0.50",
            subtotal="50.00",
            discount="5.00",
            service="4.50",
            tax="6.93",
            total="56.43",
            cash_refund="56.43",
        )

    def _seed_restaurant_void(self):
        invoice = self._create_invoice(
            "VOID",
            gross="50.00",
            tax="7.00",
            total="57.00",
        )
        order = self._create_order(
            "VOID",
            RestaurantOrder.OrderType.TAKEAWAY,
            invoice,
        )
        self._create_item(
            "Void order sale",
            order,
            invoice,
            quantity="1.00",
            unit_price="50.00",
        )
        voided_item = self._create_item(
            "Voided item",
            order,
            invoice,
            quantity="1.00",
            unit_price="0.00",
            voided=True,
        )
        RestaurantOrderItemVoid.objects.create(
            branch=self.branch,
            order_item=voided_item,
            item_name=voided_item.item_name,
            quantity=Decimal("1.00"),
            unit_price=Decimal("30.00"),
            reason=RestaurantOrderItemVoid.Reason.KITCHEN_ERROR,
            reason_details="Incorrect preparation",
            sent_to_kitchen=True,
            kitchen_status="sent",
            created_by=self.user,
        )
        self._add_tenders(
            "VOID",
            order,
            "57.00",
            (("cash", "57.00"),),
        )

    def test_sales_and_payment_reports_reconcile_after_all_partial_returns(self):
        sales_response = self.client.get(reverse("sales_report"))
        payments_response = self.client.get(reverse("payment_report"))

        self.assertEqual(sales_response.status_code, 200)
        self.assertEqual(payments_response.status_code, 200)
        sales = sales_response.context["report"]
        payments = payments_response.context["totals"]

        self.assertEqual(sales["gross_sales"], Decimal("420.00"))
        self.assertEqual(sales["discount_amount"], Decimal("20.00"))
        self.assertEqual(sales["comp_amount"], Decimal("20.00"))
        self.assertEqual(sales["net_sales"], Decimal("305.00"))
        self.assertEqual(sales["net_sales_with_tax"], Decimal("363.09"))
        self.assertEqual(sales["order_count"], 4)
        self.assertEqual(sales["return_net"], Decimal("75.00"))
        self.assertEqual(sales["net_after_returns"], Decimal("305.00"))
        self.assertEqual(sales["return_total"], Decimal("90.63"))
        self.assertEqual(sales["total_after_returns"], Decimal("363.09"))
        self.assertEqual(payments["amount"], Decimal("453.72"))
        self.assertEqual(payments["return_amount"], Decimal("90.63"))
        self.assertEqual(payments["net_amount"], Decimal("363.09"))
        self.assertEqual(payments["distinct_paid_orders"], 4)
        self.assertEqual(sales["total_after_returns"], payments["net_amount"])
        payment_rows = {
            row["method"]: row
            for row in payments_response.context["rows"]
        }
        self.assertEqual(payment_rows["cash"]["amount"], Decimal("244.00"))
        self.assertEqual(payment_rows["cash"]["net_amount"], Decimal("160.17"))
        self.assertEqual(payment_rows["card"]["amount"], Decimal("209.72"))
        self.assertEqual(payment_rows["card"]["net_amount"], Decimal("202.92"))

    def test_average_check_uses_pre_tax_net_sales_per_paid_order(self):
        response = self.client.get(reverse("average_check_report"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["table_rows"],
            [(4, Decimal("305.00"), Decimal("76.25"))],
        )

    def test_display_shares_and_report_averages_round_half_up(self):
        self.assertEqual(
            display_decimal(Decimal("81.25"), 1),
            Decimal("81.3"),
        )
        self.assertEqual(
            display_decimal(Decimal("6.25"), 1),
            Decimal("6.3"),
        )
        self.assertEqual(
            display_decimal(Decimal("816.405"), 2),
            Decimal("816.41"),
        )
        with patch(
            "reports.services.sales_summary",
            return_value={
                "net_sales": Decimal("1632.81"),
                "order_count": 2,
            },
        ):
            summary = average_check_summary(
                {},
                {},
                branch_ids=(self.branch.pk,),
            )
        self.assertEqual(
            summary["average_check_value"],
            Decimal("816.41"),
        )

    def test_returns_and_voids_report_includes_both_restaurant_and_legacy_rows(self):
        response = self.client.get(reverse("voids_returns_report"))

        self.assertEqual(response.status_code, 200)
        totals = response.context["totals"]
        self.assertEqual(totals["return_count"], 3)
        self.assertEqual(totals["return_total"], Decimal("90.63"))
        self.assertEqual(
            sum(
                row.get("source") == "restaurant"
                for row in response.context["rows"]
                if row["type"] == "Return"
            ),
            2,
        )
        self.assertEqual(totals["void_count"], 1)
        self.assertEqual(totals["void_net"], Decimal("30.00"))
        self.assertEqual(totals["operation_count"], 4)
        restaurant_void = next(
            row for row in response.context["rows"]
            if row.get("restaurant_void")
        )
        self.assertEqual(restaurant_void["reason"], "Kitchen error")
        self.assertEqual(restaurant_void["reason_details"], "Incorrect preparation")
        self.assertEqual(restaurant_void["amount"], Decimal("30.00"))
        self.assertTrue(restaurant_void["sent_to_kitchen"])
        self.assertEqual(restaurant_void["kitchen_status"], "sent")
        self.assertContains(response, "After sent to kitchen")

    def test_tills_report_uses_restaurant_cash_tenders_and_cash_refund_allocation(self):
        self.till.status = "CLOSED"
        self.till.save(update_fields=("status",))
        cashbox = CashBox.objects.create(
            branch=self.branch,
            name="Reports R1 Till",
        )
        till = TillSession.objects.create(
            branch=self.branch,
            cashbox=cashbox,
            business_date=timezone.localdate(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=self.user,
            opening_amount=Decimal("100.00"),
        )
        invoice = self._create_invoice(
            "TILL-RECONCILIATION",
            gross="100.00",
            tax="14.00",
            total="114.00",
            till_session=till,
        )
        order = self._create_order(
            "TILL-RECONCILIATION",
            RestaurantOrder.OrderType.TAKEAWAY,
            invoice,
        )
        order.till_session = till
        order.save(update_fields=("till_session",))
        item = self._create_item(
            "Till reconciliation item",
            order,
            invoice,
            quantity="1.00",
            unit_price="100.00",
        )
        self._add_tenders(
            "TILL-RECONCILIATION",
            order,
            "114.00",
            (("cash", "80.00"), ("card", "34.00")),
            till_session=till,
        )
        self._add_return(
            "TILL-RECONCILIATION",
            order,
            item,
            till_session=till,
            method=OrderReturn.RefundMethod.ORIGINAL,
            quantity="0.20",
            subtotal="20.00",
            discount="0.00",
            service="0.00",
            tax="2.80",
            total="22.80",
            cash_refund="16.00",
        )
        for operation_type, amount in (
            ("PAY_IN", "5.00"),
            ("PAY_OUT", "3.00"),
            ("CASH_DROP", "2.00"),
        ):
            TillOperation.objects.create(
                branch=self.branch,
                till_session=till,
                operation_type=operation_type,
                amount=Decimal(amount),
                created_by=self.user,
            )

        response = self.client.get(reverse("tills_report"))

        self.assertEqual(response.status_code, 200)
        row = next(
            row for row in response.context["rows"]
            if row["session"].pk == till.pk
        )
        self.assertEqual(row["cash_sales"], Decimal("80.00"))
        self.assertEqual(row["cash_refunds"], Decimal("16.00"))
        self.assertEqual(row["expected_amount"], Decimal("164.00"))
