from decimal import Decimal
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib import admin
from django.contrib.messages import SUCCESS
from django.contrib.messages.storage.cookie import CookieStorage
from django.http import HttpResponse
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models.deletion import ProtectedError
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils.formats import date_format
from django.utils import timezone
from django.utils.translation import gettext, override
from openpyxl import load_workbook
from unittest.mock import patch

from accounts.models import Permission, Role, RolePermission, UserRole
from core.models import SystemSetting
from finance import services as finance_services
from finance.forms import TillOperationForm
from finance.models import (
    CashBox,
    CashMovement,
    EndOfDay,
    OpenOfDay,
    TillOperation,
    TillSession,
)
from finance.templatetags.money_formatting import money_format
from finance.services import (
    EndOfDayService,
    TillOperationError,
    record_till_cash_operation,
    till_session_totals,
)
from inventory.models import InventoryMovement, InventoryValuation
from tenancy.models import Branch
from inventory.models import InventoryMovement
from parties.models import Party
from products.models import Category, MajorCategory, Product
from restaurant.models import (
    AuditLog,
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
from sales.services import InvoiceError, SalesInvoiceService
from sales.voids import pos_void
from tenancy.models import Branch, BranchMembership, Company
from tenancy.context import set_active_branch, reset_active_branch


class PaymentReportTests(TestCase):

    def setUp(self):
        admin_user = get_user_model().objects.create_superuser(
            username="payment-report-admin",
            password="Complex-Admin-Password-937!",
        )
        self.client.force_login(admin_user)
        company = Company.objects.create(name="Payment Report Company", slug="payment-report-company")
        branch = Branch.objects.create(company=company, code="PR", name="Payment Report Branch")
        cashbox = CashBox.objects.create(branch=branch, name="Payment Report Cashbox")
        self.branch = branch
        till = TillSession.objects.create(
            branch=branch,
            cashbox=cashbox,
            business_date=timezone.localdate(),
            branch_name=branch.name,
            branch_reference=branch.code,
            opened_by=admin_user,
            opening_amount=Decimal("0.00"),
        )
        self.till = till
        session = self.client.session
        session["active_branch_id"] = str(branch.pk)
        session.save()
        customer = Party.objects.create(
            company=company,
            party_type="CUSTOMER",
            name="Report customer",
        )
        cash_invoice = SalesInvoice.objects.create(
            branch=self.branch,
            till_session=self.till,
            invoice_no="REPORT-CASH-1",
            customer=customer,
            net_total=Decimal("100.00"),
            payment_type="cash",
            is_posted=True,
        )
        payment_category = Category.objects.create(
            company=company,
            name_ar="Payment report category",
        )
        payment_product = Product.objects.create(
            company=company,
            product_code="PAYMENT-REPORT-PRODUCT",
            name="Payment report product",
            category=payment_category,
        )
        payment_item = SalesItem.objects.create(
            branch=self.branch,
            invoice=cash_invoice,
            product=payment_product,
            qty=Decimal("2.00"),
            unit_price=Decimal("50.00"),
            line_total=Decimal("100.00"),
        )
        SalesInvoice.objects.create(
            branch=self.branch,
            till_session=self.till,
            invoice_no="REPORT-CARD-DRAFT",
            customer=customer,
            net_total=Decimal("500.00"),
            payment_type="card",
            is_posted=False,
        )
        SalesInvoice.objects.create(
            branch=self.branch,
            till_session=self.till,
            invoice_no="REPORT-CARD-POSTED",
            customer=customer,
            net_total=Decimal("40.00"),
            payment_type="card",
            is_posted=True,
        )
        SalesInvoice.objects.create(
            branch=self.branch,
            till_session=self.till,
            invoice_no="REPORT-INSTALLMENT-ZERO",
            customer=customer,
            net_total=Decimal("0.00"),
            payment_type="installment",
            is_posted=True,
        )
        sales_return = SalesReturn.objects.create(
            branch=self.branch,
            till_session=self.till,
            return_no="REPORT-RETURN-1",
            invoice=cash_invoice,
            total_amount=Decimal("25.00"),
        )
        SalesReturnItem.objects.create(
            branch=self.branch,
            sales_return=sales_return,
            sales_item=payment_item,
            qty=Decimal("0.50"),
            line_total=Decimal("25.00"),
        )

    def test_report_groups_posted_sales_and_returns_by_payment_method(self):
        response = self.client.get(reverse("payment_report"), {"print": "1"})

        self.assertEqual(response.status_code, 200)
        rows = {row["method"]: row for row in response.context["rows"]}

        self.assertEqual(rows["cash"]["amount"], Decimal("100.00"))
        self.assertEqual(rows["cash"]["count"], 1)
        self.assertEqual(rows["cash"]["return_amount"], Decimal("25.00"))
        self.assertEqual(rows["cash"]["return_count"], 1)
        self.assertEqual(rows["cash"]["net_amount"], Decimal("75.00"))

        self.assertEqual(rows["card"]["amount"], Decimal("40.00"))
        self.assertEqual(rows["card"]["count"], 1)
        self.assertEqual(rows["card"]["return_amount"], Decimal("0"))

        self.assertEqual(rows["card"]["net_amount"], Decimal("40.00"))
        self.assertNotIn("installment", rows)
        self.assertEqual(response.context["totals"]["amount"], Decimal("140.00"))
        self.assertEqual(
            response.context["totals"]["return_amount"],
            Decimal("25.00"),
        )
        self.assertEqual(response.context["totals"]["net_amount"], Decimal("115.00"))
        self.assertContains(response, "data-print-document")
        self.assertContains(response, "Print / Save as PDF")
        self.assertContains(response, "Export to XLSX")
        self.assertNotContains(response, "data-export-excel")

    def test_payment_report_uses_configured_print_language(self):
        SystemSetting.objects.create(
            company=self.branch.company,
            print_language="ar",
        )
        SystemSetting.objects.update(print_language="ar")
        BranchMembership.objects.get_or_create(
            user=get_user_model().objects.get(username="payment-report-admin"),
            branch=self.branch,
            defaults={"is_active": True},
        )

        self.assertEqual(
            SystemSetting.objects.only("print_language").first().print_language,
            "ar",
        )

        response = self.client.get(
            reverse("payment_report"),
            {"print": "1"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.wsgi_request.LANGUAGE_CODE, "ar")
        self.assertContains(response, "تقرير المدفوعات")
        self.assertNotContains(response, "Payments Report")

    def test_payment_report_screen_uses_interface_language(self):
        SystemSetting.objects.create(
            company=self.branch.company,
            print_language="en",
        )
        SystemSetting.objects.update(print_language="en")

        response = self.client.get(
            reverse("payment_report"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.wsgi_request.LANGUAGE_CODE, "ar")
        self.assertContains(response, "تقرير المدفوعات")
        self.assertContains(response, "data-print-language")

    def test_payment_report_arabic_money_uses_unambiguous_separators(self):
        self.assertEqual(money_format(Decimal("1.005")), "1.01")

        invoice = SalesInvoice.objects.get(invoice_no="REPORT-CASH-1")
        invoice.net_total = Decimal("28198.13")
        invoice.save(update_fields=("net_total",))

        response = self.client.get(
            reverse("payment_report"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "28,198.13")
        self.assertNotContains(response, "28,198,13")

    def test_payment_xlsx_contains_summary_breakdown_and_totals(self):
        response = self.client.get(
            reverse("payment_report"),
            {"format": "xlsx"},
        )

        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(BytesIO(response.content)).active
        values = {
            cell.value
            for row in sheet.iter_rows()
            for cell in row
            if cell.value is not None
        }
        self.assertIn("Net sales", values)
        self.assertIn("Collections", values)
        self.assertIn("Net collections", values)
        self.assertIn("Net collections by business date", values)
        self.assertIn("Total", values)
        amounts = {
            cell.value
            for row in sheet.iter_rows()
            for cell in row
            if isinstance(cell.value, (int, float))
        }
        self.assertIn(140, amounts)
        self.assertIn(115, amounts)
        self.assertIn(75, amounts)

    @override_settings(RETAIL_SALES_ENABLED=False)
    def test_shared_reports_have_no_links_to_hidden_retail_routes(self):
        for route_name in (
            "sales_report",
            "payment_report",
            "voids_returns_report",
        ):
            with self.subTest(report=route_name):
                response = self.client.get(reverse(route_name))
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, 'href="/sales/')

    def test_payment_report_filters_sales_and_returns_by_date(self):
        old_date = timezone.now() - timedelta(days=2)
        old_user = get_user_model().objects.create_user(username="old-payment-cashier")
        old_till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.till.cashbox,
            business_date=old_date.date(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=old_user,
            opening_amount=Decimal("0.00"),
        )
        SalesInvoice.objects.filter(
            invoice_no__in=(
                "REPORT-CASH-1",
                "REPORT-CARD-DRAFT",
                "REPORT-CARD-POSTED",
                "REPORT-INSTALLMENT-ZERO",
            )
        ).update(created_at=old_date, till_session=old_till)
        SalesReturn.objects.filter(return_no="REPORT-RETURN-1").update(
            created_at=old_date, till_session=old_till,
        )
        SalesInvoice.objects.create(
            branch=self.branch,
            till_session=self.till,
            invoice_no="REPORT-CARD-TODAY",
            customer=SalesInvoice.objects.get(
                invoice_no="REPORT-CASH-1"
            ).customer,
            net_total=Decimal("15.00"),
            payment_type="card",
            is_posted=True,
        )

        today = timezone.localdate().isoformat()
        response = self.client.get(
            reverse("payment_report"),
            {"date_from": today, "date_to": today},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["rows"]), 1)
        self.assertEqual(response.context["rows"][0]["method"], "card")
        self.assertEqual(
            response.context["rows"][0]["amount"],
            Decimal("15.00"),
        )
        self.assertEqual(response.context["totals"]["return_amount"], Decimal("0"))

    def test_payment_report_quick_period_sets_date_range(self):
        response = self.client.get(
            reverse("payment_report"),
            {"period": "today"},
        )

        today = timezone.localdate().isoformat()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["date_filters"]["date_from_value"], today)
        self.assertEqual(response.context["date_filters"]["date_to_value"], today)
        self.assertNotContains(response, 'id="report-date-from"')
        self.assertNotContains(response, 'id="report-date-to"')
        self.assertContains(response, 'name="preset"')
        self.assertContains(response, 'value="last_month"')

    def test_payment_report_includes_returns_when_original_sale_is_outside_range(self):
        old_date = timezone.now() - timedelta(days=2)
        old_user = get_user_model().objects.create_user(username="outside-payment-cashier")
        old_till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.till.cashbox,
            business_date=old_date.date(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=old_user,
            opening_amount=Decimal("0.00"),
        )
        SalesInvoice.objects.filter(
            invoice_no__in=(
                "REPORT-CASH-1",
                "REPORT-CARD-DRAFT",
                "REPORT-CARD-POSTED",
                "REPORT-INSTALLMENT-ZERO",
            )
        ).update(created_at=old_date, till_session=old_till)
        SalesReturn.objects.filter(return_no="REPORT-RETURN-1").update(
            created_at=old_date,
        )

        today = timezone.localdate().isoformat()
        response = self.client.get(
            reverse("payment_report"),
            {"date_from": today, "date_to": today},
        )

        self.assertEqual(response.status_code, 200)
        rows = {row["method"]: row for row in response.context["rows"]}
        self.assertEqual(rows["cash"]["amount"], Decimal("0"))
        self.assertEqual(rows["cash"]["return_amount"], Decimal("25.00"))
        self.assertEqual(rows["cash"]["net_amount"], Decimal("-25.00"))


class SalesReportTests(TestCase):

    def setUp(self):
        admin_user = get_user_model().objects.create_superuser(
            username="sales-report-admin",
            password="Complex-Admin-Password-937!",
        )
        self.client.force_login(admin_user)
        company = Company.objects.create(name="Sales Report Company", slug="sales-report-company")
        branch = Branch.objects.create(company=company, code="SR", name="Sales Report Branch")
        self.branch_token = set_active_branch(branch)
        cashbox = CashBox.objects.create(branch=branch, name="Sales Report Cashbox")
        till = TillSession.objects.create(
            branch=branch,
            cashbox=cashbox,
            business_date=timezone.localdate(),
            branch_name=branch.name,
            branch_reference=branch.code,
            opened_by=admin_user,
            opening_amount=Decimal("0.00"),
        )
        self.branch = branch
        self.till = till
        session = self.client.session
        session["active_branch_id"] = str(branch.pk)
        session.save()
        customer = Party.objects.create(
            company=company,
            party_type="CUSTOMER",
            name="Sales report customer",
        )
        major_category = MajorCategory.objects.create(company=company, name="Food", is_active=True)
        category = Category.objects.create(
            company=company,
            name_ar="Report category",
            major_category=major_category,
            is_active=True,
        )
        self.major_category = major_category
        self.category = category
        self.product = Product.objects.create(
            company=company,
            product_code="REPORT-PRODUCT",
            name="Report product",
            category=category,
            purchase_price=Decimal("20.00"),
            selling_price=Decimal("50.00"),
        )
        invoice = SalesInvoice.objects.create(
            branch=self.branch,
            till_session=self.till,
            invoice_no="REPORT-SALE-1",
            customer=customer,
            invoice_total=Decimal("100.00"),
            discount_amount=Decimal("10.00"),
            vat_amount=Decimal("12.00"),
            net_total=Decimal("102.00"),
            is_posted=True,
        )
        item = SalesItem.objects.create(
            branch=self.branch,
            invoice=invoice,
            product=self.product,
            qty=Decimal("2.00"),
            unit_price=Decimal("50.00"),
            line_total=Decimal("100.00"),
        )
        InventoryMovement.objects.create(
            branch=self.branch,
            product=self.product,
            movement_type="SALE",
            reference_no=invoice.invoice_no,
            qty_out=Decimal("2.00"),
            unit_cost=Decimal("20.00"),
        )
        sales_return = SalesReturn.objects.create(
            branch=self.branch,
            till_session=self.till,
            return_no="REPORT-SALE-RETURN",
            invoice=invoice,
            total_amount=Decimal("51.00"),
        )
        InventoryMovement.objects.create(
            branch=self.branch,
            product=self.product,
            movement_type="RETURN",
            reference_no=sales_return.return_no,
            qty_in=Decimal("1.00"),
            unit_cost=Decimal("20.00"),
        )
        SalesReturnItem.objects.create(
            branch=self.branch,
            sales_return=sales_return,
            sales_item=item,
            qty=Decimal("1.00"),
            line_total=Decimal("51.00"),
        )
        SalesVoidItem.objects.create(
            branch=self.branch,
            product=self.product,
            qty=Decimal("2.00"),
            unit_price=Decimal("50.00"),
        )

    def tearDown(self):
        reset_active_branch(self.branch_token)

    def test_sales_report_calculates_sales_returns_cost_and_voids(self):
        response = self.client.get(reverse("sales_report"))

        self.assertEqual(response.status_code, 200)
        report = response.context["report"]
        self.assertEqual(report["net_sales_with_tax"], Decimal("51.00"))
        self.assertEqual(report["taxes"], Decimal("6.00"))
        self.assertEqual(report["charge_amount"], Decimal("0.00"))
        self.assertEqual(report["discount_amount"], Decimal("10.00"))
        self.assertEqual(report["net_sales"], Decimal("45.00"))
        self.assertEqual(report["order_count"], 1)
        self.assertEqual(report["average_order"], Decimal("45.00"))
        self.assertEqual(report["cost"], Decimal("20.00"))
        self.assertEqual(report["return_amount"], Decimal("51.00"))
        self.assertEqual(report["return_net"], Decimal("45.00"))
        self.assertEqual(report["return_tax"], Decimal("6.00"))
        self.assertEqual(report["net_after_returns"], Decimal("45.00"))
        self.assertEqual(report["return_quantity"], Decimal("1.00"))
        self.assertEqual(report["void_amount"], Decimal("0.00"))
        self.assertEqual(report["void_quantity"], Decimal("0.00"))
        self.assertEqual(report["profit"], Decimal("25.00"))
        self.assertContains(response, "data-print-document")

    def test_sales_report_arabic_money_uses_grouped_decimal_format(self):
        invoice = SalesInvoice.objects.get(invoice_no="REPORT-SALE-1")
        invoice.invoice_total = Decimal("12345.67")
        invoice.net_total = Decimal("12345.67")
        invoice.save(update_fields=("invoice_total", "net_total"))
        item = SalesItem.objects.get(invoice=invoice)
        item.qty = Decimal("1.00")
        item.unit_price = Decimal("12345.67")
        item.line_total = Decimal("12345.67")
        item.save(update_fields=("qty", "unit_price", "line_total"))

        response = self.client.get(
            reverse("sales_report"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "12,345.67")
        self.assertNotContains(response, "12,345,67")

    def test_sales_xlsx_separates_net_sales_returns_and_tax(self):
        response = self.client.get(
            reverse("sales_report"),
            {"format": "xlsx"},
        )

        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(BytesIO(response.content)).active
        values = {
            cell.value
            for row in sheet.iter_rows()
            for cell in row
            if cell.value is not None
        }
        self.assertIn("Net sales", values)
        self.assertIn("Sales including tax", values)
        self.assertIn("Return Net", values)
        self.assertIn("Return Service", values)
        self.assertIn("Return Tax", values)
        self.assertIn("Returned quantity", values)
        self.assertIn(45, values)
        self.assertIn(51, values)
        self.assertIn(6, values)
        self.assertIn(1, values)

    def test_sales_report_filters_sales_returns_and_voids_by_date(self):
        old_date = timezone.now() - timedelta(days=2)
        old_user = get_user_model().objects.create_user(username="old-sales-cashier")
        old_till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.till.cashbox,
            business_date=old_date.date(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=old_user,
            opening_amount=Decimal("0.00"),
        )
        invoice = SalesInvoice.objects.get(invoice_no="REPORT-SALE-1")
        SalesInvoice.objects.filter(pk=invoice.pk).update(created_at=old_date, till_session=old_till)
        SalesReturn.objects.filter(
            return_no="REPORT-SALE-RETURN"
        ).update(created_at=old_date, till_session=old_till)
        SalesVoidItem.objects.filter(product=self.product).update(
            created_at=old_date,
        )

        today = timezone.localdate().isoformat()
        response = self.client.get(
            reverse("sales_report"),
            {"date_from": today, "date_to": today},
        )

        self.assertEqual(response.status_code, 200)
        report = response.context["report"]
        self.assertEqual(report["net_sales"], Decimal("0"))
        self.assertEqual(report["order_count"], 0)
        self.assertEqual(report["return_amount"], Decimal("0"))
        self.assertEqual(report["void_amount"], Decimal("0"))

    def test_sales_report_rejects_invalid_date_range_without_showing_totals(self):
        today = timezone.localdate().isoformat()
        yesterday = (timezone.localdate() - timedelta(days=1)).isoformat()
        response = self.client.get(
            reverse("sales_report"),
            {"date_from": today, "date_to": yesterday},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["report"]["order_count"], 0)
        self.assertTrue(response.context["date_filters"]["errors"])
        self.assertContains(response, 'id="report-date-from"')
        self.assertContains(response, "must not be after")

    def test_sales_report_includes_returns_when_original_sale_is_outside_range(self):
        old_date = timezone.now() - timedelta(days=2)
        old_user = get_user_model().objects.create_user(username="outside-sales-cashier")
        old_till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.till.cashbox,
            business_date=old_date.date(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=old_user,
            opening_amount=Decimal("0.00"),
        )
        invoice = SalesInvoice.objects.get(invoice_no="REPORT-SALE-1")
        SalesInvoice.objects.filter(pk=invoice.pk).update(
            created_at=old_date,
            till_session=old_till,
        )
        SalesReturn.objects.filter(invoice=invoice).update(
            created_at=old_date,
        )
        today = timezone.localdate().isoformat()

        response = self.client.get(
            reverse("sales_report"),
            {"date_from": today, "date_to": today},
        )

        self.assertEqual(response.status_code, 200)
        report = response.context["report"]
        self.assertEqual(report["order_count"], 0)
        self.assertEqual(report["net_sales"], Decimal("-45.00"))
        self.assertEqual(report["net_after_returns"], Decimal("-45.00"))
        self.assertEqual(report["return_amount"], Decimal("51.00"))
        self.assertEqual(report["void_amount"], Decimal("0.00"))

    def test_sales_report_separates_charge_from_vat_and_allocates_returns(self):
        invoice = SalesInvoice.objects.get(invoice_no="REPORT-SALE-1")
        invoice.charge_amount = Decimal("9.00")
        invoice.net_total = Decimal("111.00")
        invoice.save(update_fields=("charge_amount", "net_total"))
        sales_return = SalesReturn.objects.get(invoice=invoice)
        sales_return.total_amount = Decimal("55.50")
        sales_return.save(update_fields=("total_amount",))
        SalesReturnItem.objects.filter(sales_return=sales_return).update(
            line_total=Decimal("55.50"),
        )

        response = self.client.get(reverse("sales_report"))

        self.assertEqual(response.status_code, 200)
        report = response.context["report"]
        self.assertEqual(report["net_sales"], Decimal("45.00"))
        self.assertEqual(report["charge_amount"], Decimal("4.50"))
        self.assertEqual(report["taxes"], Decimal("6.00"))
        self.assertEqual(report["net_sales_with_tax"], Decimal("55.50"))
        self.assertEqual(report["net_after_returns"], Decimal("45.00"))
        self.assertEqual(report["return_service"], Decimal("4.50"))
        self.assertEqual(report["return_tax"], Decimal("6.00"))
        self.assertEqual(report["return_amount"], Decimal("55.50"))
        self.assertContains(response, "data-print-document")
        self.assertContains(response, "Export to XLSX")
        self.assertNotContains(response, "data-export-excel")

    def test_sales_report_filters_matching_lines_not_whole_invoices(self):
        other_category = Category.objects.create(
            company=self.product.company,
            name_ar="Other family",
            major_category=self.major_category,
        )
        other_product = Product.objects.create(
            company=self.product.company,
            product_code="REPORT-OTHER",
            name="Other report product",
            category=other_category,
            purchase_price=Decimal("5.00"),
        )
        invoice = SalesInvoice.objects.create(
            branch=self.branch,
            till_session=self.till,
            invoice_no="REPORT-SALE-MIXED",
            customer=Party.objects.create(
                company=self.branch.company,
                party_type="CUSTOMER",
                name="Mixed report customer",
            ),
            invoice_total=Decimal("150.00"),
            discount_amount=Decimal("15.00"),
            vat_amount=Decimal("18.00"),
            net_total=Decimal("153.00"),
            is_posted=True,
        )
        SalesItem.objects.create(
            branch=self.branch,
            invoice=invoice,
            product=self.product,
            qty=Decimal("2.00"),
            unit_price=Decimal("50.00"),
            line_total=Decimal("100.00"),
        )
        SalesItem.objects.create(
            branch=self.branch,
            invoice=invoice,
            product=other_product,
            qty=Decimal("1.00"),
            unit_price=Decimal("50.00"),
            line_total=Decimal("50.00"),
        )
        InventoryMovement.objects.create(
            branch=self.branch,
            product=self.product,
            movement_type="SALE",
            reference_no=invoice.invoice_no,
            qty_out=Decimal("2.00"),
            unit_cost=Decimal("20.00"),
        )
        InventoryMovement.objects.create(
            branch=self.branch,
            product=other_product,
            movement_type="SALE",
            reference_no=invoice.invoice_no,
            qty_out=Decimal("1.00"),
            unit_cost=Decimal("5.00"),
        )
        SalesVoidItem.objects.create(
            branch=self.branch,
            product=other_product,
            qty=Decimal("1.00"),
            unit_price=Decimal("80.00"),
        )

        response = self.client.get(
            reverse("sales_report"),
            {
                "major_category": self.major_category.pk,
                "family_category": self.category.pk,
            },
        )

        self.assertEqual(response.status_code, 200)
        report = response.context["report"]
        self.assertEqual(report["net_sales_with_tax"], Decimal("153.00"))
        self.assertEqual(report["taxes"], Decimal("18.00"))
        self.assertEqual(report["charge_amount"], Decimal("0.00"))
        self.assertEqual(report["discount_amount"], Decimal("20.00"))
        self.assertEqual(report["net_sales"], Decimal("135.00"))
        self.assertEqual(report["order_count"], 2)
        self.assertEqual(report["average_order"], Decimal("67.50"))
        self.assertEqual(report["cost"], Decimal("60.00"))
        self.assertEqual(report["return_amount"], Decimal("51.00"))
        self.assertEqual(report["return_quantity"], Decimal("1.00"))
        self.assertEqual(report["void_amount"], Decimal("0.00"))
        self.assertEqual(report["void_quantity"], Decimal("0.00"))
        self.assertEqual(report["profit"], Decimal("75.00"))

    def test_voids_returns_report_lists_item_details_and_operation_user(self):
        user = get_user_model().objects.create_user(
            username="void-return-cashier",
            password="report-test-password",
        )
        user.is_superuser = True
        user.save(update_fields=("is_superuser",))
        invoice = SalesInvoice.objects.create(
            branch=self.branch,
            till_session=self.till,
            invoice_no="VOID-RETURN-REPORT",
            invoice_total=Decimal("12345.67"),
            net_total=Decimal("12345.67"),
            customer=Party.objects.create(
                company=self.branch.company,
                party_type="CUSTOMER",
                name="Voids and returns report customer",
            ),
            is_posted=True,
        )
        sales_item = SalesItem.objects.create(
            branch=self.branch,
            invoice=invoice,
            product=self.product,
            qty=Decimal("1.00"),
            unit_price=Decimal("12345.67"),
            line_total=Decimal("12345.67"),
        )
        sales_return = SalesReturn.objects.create(
            branch=self.branch,
            till_session=self.till,
            return_no="VOID-RETURN-REPORT-RETURN",
            invoice=invoice,
            total_amount=Decimal("12345.67"),
            created_by=user,
        )
        SalesReturnItem.objects.create(
            branch=self.branch,
            sales_return=sales_return,
            sales_item=sales_item,
            qty=Decimal("0.25"),
            line_total=Decimal("12345.67"),
        )
        SalesVoidItem.objects.create(
            branch=self.branch,
            product=self.product,
            qty=Decimal("3.00"),
            unit_price=Decimal("7.50"),
            created_by=user,
        )
        self.client.force_login(user)

        response = self.client.get(
            reverse("voids_returns_report"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(response.status_code, 200)
        rows = response.context["rows"]
        return_row = next(row for row in rows if row["type"] == "Return")
        self.assertEqual(return_row["product"].name, "Report product")
        self.assertEqual(return_row["product"].product_code, "REPORT-PRODUCT")
        self.assertEqual(return_row["user"], user)
        self.assertEqual(return_row["quantity"], Decimal("0.25"))
        self.assertEqual(return_row["amount"], Decimal("12345.67"))
        self.assertFalse(any(row["type"] == "Void" for row in rows))
        self.assertContains(response, "تقرير الإلغاءات والمرتجعات")
        self.assertContains(response, "12,345.67")
        self.assertNotContains(response, "12,345,67")

        export_response = self.client.get(
            reverse("voids_returns_report"),
            {"format": "xlsx"},
        )
        self.assertEqual(export_response.status_code, 200)
        sheet = load_workbook(BytesIO(export_response.content)).active
        values = {
            cell.value
            for row in sheet.iter_rows()
            for cell in row
            if cell.value is not None
        }
        self.assertIn("Activity by cashier", values)
        self.assertIn("Voids and returns details", values)
        self.assertIn("Report product", values)
        self.assertIn("REPORT-PRODUCT", values)
        self.assertIn(user.username, values)
        exported_amounts = {
            Decimal(str(value))
            for value in values
            if isinstance(value, (int, float, Decimal))
        }
        self.assertIn(Decimal("12345.67"), exported_amounts)

    def test_voids_returns_report_requires_login(self):
        self.client.logout()
        response = self.client.get(reverse("voids_returns_report"))

        self.assertRedirects(
            response,
            f"{reverse('login')}?next={reverse('voids_returns_report')}",
        )

    def test_pos_void_endpoint_persists_voided_item_amount_and_quantity(self):
        user = get_user_model().objects.create_user(
            username="void-cashier",
            password="test-password",
        )
        user.is_superuser = True
        user.save(update_fields=("is_superuser",))
        request = RequestFactory().post(
            "/pos/void/",
            data='{"items":[{"product_id":%s,"qty":"1.50"}]}' % self.product.pk,
            content_type="application/json",
        )
        request.user = user
        request.branch = self.branch
        response = pos_void(request)

        self.assertEqual(response.status_code, 200)
        void_item = SalesVoidItem.objects.latest("pk")
        self.assertEqual(void_item.qty, Decimal("1.50"))
        self.assertEqual(void_item.unit_price, Decimal("50.00"))
        self.assertEqual(void_item.created_by, user)
        void_audit = AuditLog.objects.get(
            action="LINE_VOIDED",
            object_id=void_item.pk,
        )
        self.assertEqual(void_audit.actor, user)
        self.assertEqual(void_audit.object_type, "sales_void_item")
        self.assertEqual(void_audit.ip_address, "127.0.0.1")
        self.assertEqual(
            Decimal(void_audit.after["quantity"]),
            Decimal("1.50"),
        )

    def test_pos_void_permission_failure_is_audited(self):
        user = get_user_model().objects.create_user(
            username="unauthorized-void-cashier",
        )
        request = RequestFactory().post(
            "/pos/void/",
            data='{"items":[{"product_id":%s,"qty":"1.00"}]}' % self.product.pk,
            content_type="application/json",
        )
        request.user = user

        with self.assertRaises(PermissionDenied):
            pos_void(request)
        audit = AuditLog.objects.get(
            action="PERMISSION_DENIED",
            entity_type="sales_pos_void",
            actor=user,
        )
        self.assertEqual(audit.reason, "POS void permission denied.")
        self.assertEqual(audit.ip_address, "127.0.0.1")


class RestaurantReportsReconciliationTests(TestCase):

    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="restaurant-reports-admin",
            email="restaurant-reports@example.com",
            password="test-password",
        )
        self.client.force_login(self.user)
        self.company = Company.objects.create(
            name="Restaurant Reports Co",
            slug="restaurant-reports-co",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="REPORTS",
            name="Reports Branch",
        )
        BranchMembership.objects.get_or_create(
            user=self.user,
            branch=self.branch,
            defaults={"is_default": False},
        )
        cashbox = CashBox.objects.create(
            branch=self.branch,
            name="Restaurant Report Cashbox",
        )
        self.till = TillSession.objects.create(
            branch=self.branch,
            cashbox=cashbox,
            business_date=timezone.localdate(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=self.user,
            opening_amount=Decimal("0.00"),
        )
        session = self.client.session
        session["active_branch_id"] = str(self.branch.pk)
        session.save()
        major_category = MajorCategory.objects.create(
            company=self.company,
            name="Report Food",
        )
        self.category = Category.objects.create(
            company=self.company,
            name_ar="Report Dishes",
            major_category=major_category,
        )
        self.product = Product.objects.create(
            company=self.company,
            product_code="RESTAURANT-REPORT-ITEM",
            name="Restaurant report item",
            category=self.category,
            purchase_price=Decimal("0.00"),
            selling_price=Decimal("180.00"),
            is_stock_item=False,
        )
        self.menu_item = RestaurantMenuItem.objects.create(
            company=self.company,
            product=self.product,
            category=self.category,
        )
        self.table = RestaurantTable.objects.create(
            branch=self.branch,
            name="Report Table",
        )
        self.customer = Party.objects.create(
            party_type="CUSTOMER",
            name="Restaurant report customer",
            company=self.company,
        )
        self.orders = {}
        self.invoices = {}
        self._create_takeaway_with_original_split_return()
        self._create_dine_in_with_comp_and_allocated_return()
        self._create_kitchen_void_order()
        self._create_cancelled_invoice()

    def _create_order(self, key, order_type, subtotal, service, tax, total):
        invoice = SalesInvoice.objects.create(
            branch=self.branch,
            till_session=self.till,
            invoice_no=f"RESTAURANT-REPORT-{key}",
            customer=self.customer,
            invoice_total=subtotal,
            charge_amount=service,
            vat_amount=tax,
            net_total=total,
            payment_type="mixed",
            payment_amount=total,
            is_posted=True,
            payment_status="paid",
        )
        order = RestaurantOrder.objects.create(
            branch=self.branch,
            till_session=self.till,
            order_number=f"ORDER-REPORT-{key}",
            order_type=order_type,
            status=RestaurantOrder.Status.COMPLETED,
            financial_status=RestaurantOrder.FinancialStatus.PAID,
            table=self.table if order_type == RestaurantOrder.OrderType.DINE_IN else None,
            sales_invoice=invoice,
        )
        self.orders[key] = order
        self.invoices[key] = invoice
        return order, invoice

    def _create_item(self, order, invoice, name, quantity, unit_price,
                     line_total, is_comped=False, comp_original_price=None):
        order_item = RestaurantOrderItem.objects.create(
            branch=self.branch,
            order=order,
            menu_item=self.menu_item,
            item_name=name,
            quantity=quantity,
            unit_price=unit_price,
            is_comped=is_comped,
            comp_original_unit_price=comp_original_price,
        )
        sales_item = SalesItem.objects.create(
            branch=self.branch,
            invoice=invoice,
            product=self.product,
            qty=quantity,
            unit_price=unit_price,
            line_total=line_total,
        )
        return order_item, sales_item

    def _add_payment(self, key, order, total, tenders):
        payment = RestaurantPayment.objects.create(
            branch=self.branch,
            order=order,
            till_session=self.till,
            payment_number=f"PAYMENT-REPORT-{key}",
            amount=total,
            received_amount=total,
            is_final_payment=True,
        )
        for payment_type, amount in tenders:
            RestaurantPaymentTender.objects.create(
                branch=self.branch,
                payment=payment,
                payment_type=payment_type,
                amount=amount,
            )

    def _add_return(
        self,
        key,
        order,
        refund_method,
        amounts,
        line_components=None,
        disposition=OrderReturnItem.Disposition.STOCK,
    ):
        subtotal, service, tax, total = amounts
        return_document = OrderReturn.objects.create(
            branch=self.branch,
            order=order,
            till_session=self.till,
            return_number=f"RETURN-REPORT-{key}",
            refund_method=refund_method,
            reason="Customer request",
            subtotal=subtotal,
            service_charge=service,
            tax=tax,
            total_amount=total,
        )
        if line_components is None:
            line_components = (
                (
                    order.items.first(),
                    subtotal,
                    service,
                    tax,
                    total,
                ),
            )
        for order_item, line_subtotal, line_service, line_tax, line_total in line_components:
            OrderReturnItem.objects.create(
                branch=self.branch,
                return_document=return_document,
                order_item=order_item,
                item_name="Returned restaurant item",
                quantity=Decimal("1.00"),
                unit_price=line_subtotal,
                disposition=disposition,
                restock=(disposition == OrderReturnItem.Disposition.STOCK),
                waste=(disposition == OrderReturnItem.Disposition.WASTE),
                subtotal_amount=line_subtotal,
                discount_amount=Decimal("0.00"),
                service_charge_amount=line_service,
                tax_amount=line_tax,
                refund_amount=line_total,
            )
        return return_document

    def _create_takeaway_with_original_split_return(self):
        order, invoice = self._create_order(
            "TAKEAWAY",
            RestaurantOrder.OrderType.TAKEAWAY,
            Decimal("100.00"),
            Decimal("0.00"),
            Decimal("14.00"),
            Decimal("114.00"),
        )
        _, sales_item = self._create_item(
            order,
            invoice,
            "Takeaway",
            Decimal("1.00"),
            Decimal("100.00"),
            Decimal("100.00"),
        )
        self._add_payment(
            "TAKEAWAY",
            order,
            Decimal("114.00"),
            (
                ("cash", Decimal("80.00")),
                ("card", Decimal("34.00")),
            ),
        )
        self._add_return(
            "ORIGINAL",
            order,
            OrderReturn.RefundMethod.ORIGINAL,
            (
                Decimal("10.00"),
                Decimal("0.00"),
                Decimal("1.40"),
                Decimal("11.40"),
            ),
        )
        legacy_return = SalesReturn.objects.create(
            branch=self.branch,
            return_no="LEGACY-DUPLICATE-REPORT",
            invoice=invoice,
            total_amount=Decimal("2.00"),
        )
        SalesReturnItem.objects.create(
            branch=self.branch,
            sales_return=legacy_return,
            sales_item=sales_item,
            qty=Decimal("0.01"),
            line_total=Decimal("2.00"),
        )

    def _create_dine_in_with_comp_and_allocated_return(self):
        order, invoice = self._create_order(
            "DINE-IN",
            RestaurantOrder.OrderType.DINE_IN,
            Decimal("180.00"),
            Decimal("21.60"),
            Decimal("28.23"),
            Decimal("229.83"),
        )
        first_item, _ = self._create_item(
            order,
            invoice,
            "Dine-in item one",
            Decimal("1.00"),
            Decimal("90.00"),
            Decimal("90.00"),
        )
        second_item, _ = self._create_item(
            order,
            invoice,
            "Dine-in item two",
            Decimal("1.00"),
            Decimal("90.00"),
            Decimal("90.00"),
        )
        self._create_item(
            order,
            invoice,
            "Comped item",
            Decimal("1.00"),
            Decimal("0.00"),
            Decimal("0.00"),
            is_comped=True,
            comp_original_price=Decimal("20.00"),
        )
        self._add_payment(
            "DINE-IN",
            order,
            Decimal("229.83"),
            (("card", Decimal("229.83")),),
        )
        self._add_return(
            "ALLOCATED-CENTS",
            order,
            OrderReturn.RefundMethod.CASH,
            (
                Decimal("180.00"),
                Decimal("21.60"),
                Decimal("28.23"),
                Decimal("229.83"),
            ),
            line_components=(
                (
                    first_item,
                    Decimal("90.00"),
                    Decimal("10.80"),
                    Decimal("14.12"),
                    Decimal("114.92"),
                ),
                (
                    second_item,
                    Decimal("90.00"),
                    Decimal("10.80"),
                    Decimal("14.11"),
                    Decimal("114.91"),
                ),
            ),
            disposition=OrderReturnItem.Disposition.WASTE,
        )

    def _create_kitchen_void_order(self):
        order, invoice = self._create_order(
            "KITCHEN-VOID",
            RestaurantOrder.OrderType.TAKEAWAY,
            Decimal("50.00"),
            Decimal("0.00"),
            Decimal("7.00"),
            Decimal("57.00"),
        )
        self._create_item(
            order,
            invoice,
            "Sold item",
            Decimal("1.00"),
            Decimal("50.00"),
            Decimal("50.00"),
        )
        voided_item, _ = self._create_item(
            order,
            invoice,
            "Sent then voided",
            Decimal("1.00"),
            Decimal("0.00"),
            Decimal("0.00"),
        )
        voided_item.is_voided = True
        voided_item.save(update_fields=("is_voided",))
        RestaurantOrderItemVoid.objects.create(
            branch=self.branch,
            order_item=voided_item,
            item_name="Sent then voided",
            quantity=Decimal("1.00"),
            unit_price=Decimal("30.00"),
            reason=RestaurantOrderItemVoid.Reason.CUSTOMER_CHANGED_MIND,
            sent_to_kitchen=True,
            kitchen_status="sent",
        )
        self._add_payment(
            "KITCHEN-VOID",
            order,
            Decimal("57.00"),
            (("cash", Decimal("57.00")),),
        )

    def _create_cancelled_invoice(self):
        order, invoice = self._create_order(
            "CANCELLED",
            RestaurantOrder.OrderType.TAKEAWAY,
            Decimal("40.00"),
            Decimal("0.00"),
            Decimal("5.60"),
            Decimal("45.60"),
        )
        invoice.is_cancelled = True
        invoice.save(update_fields=("is_cancelled",))
        self._create_item(
            order,
            invoice,
            "Cancelled item",
            Decimal("1.00"),
            Decimal("40.00"),
            Decimal("40.00"),
        )
        self._add_payment(
            "CANCELLED",
            order,
            Decimal("45.60"),
            (("cash", Decimal("45.60")),),
        )

    def test_invoice_only_restaurant_order_is_counted_once(self):
        baseline_response = self.client.get(reverse("payment_report"))
        baseline = baseline_response.context["totals"]
        baseline_cash = next(
            row
            for row in baseline_response.context["rows"]
            if row["method"] == "cash"
        )
        order, invoice = self._create_order(
            "INVOICE-ONLY",
            RestaurantOrder.OrderType.TAKEAWAY,
            Decimal("100.00"),
            Decimal("0.00"),
            Decimal("14.00"),
            Decimal("114.00"),
        )
        invoice.payment_type = "cash"
        invoice.save(update_fields=("payment_type",))
        invoice.till_session = None
        invoice.save(update_fields=("till_session",))
        order.till_session = None
        order.save(update_fields=("till_session",))

        response = self.client.get(reverse("payment_report"))

        self.assertEqual(response.status_code, 200)
        cash_row = next(
            row
            for row in response.context["rows"]
            if row["method"] == "cash"
        )
        self.assertEqual(cash_row["amount"], baseline_cash["amount"])
        self.assertEqual(cash_row["count"], baseline_cash["count"])
        self.assertEqual(
            response.context["totals"]["amount"],
            baseline["amount"],
        )
        self.assertEqual(
            response.context["totals"]["count"],
            baseline["count"],
        )
        self.assertEqual(
            response.context["totals"]["distinct_paid_orders"],
            baseline["distinct_paid_orders"],
        )
        self.assertFalse(
            RestaurantPaymentTender.objects.filter(payment__order=order).exists()
        )

    def test_restaurant_reports_reconcile_and_use_canonical_return_sources(self):
        payments_response = self.client.get(reverse("payment_report"))
        sales_response = self.client.get(reverse("sales_report"))
        operations_response = self.client.get(reverse("voids_returns_report"))

        self.assertEqual(payments_response.status_code, 200)
        self.assertEqual(sales_response.status_code, 200)
        self.assertEqual(operations_response.status_code, 200)
        payments = payments_response.context["totals"]
        sales = sales_response.context["report"]
        operations = operations_response.context["totals"]

        self.assertEqual(
            payments["net_amount"],
            sales["net_sales_with_tax"],
        )
        self.assertEqual(
            payments["distinct_paid_orders"],
            sales["order_count"],
        )
        self.assertEqual(sales["order_count"], 3)
        self.assertEqual(sales["gross_sales"], Decimal("350.00"))
        self.assertEqual(sales["comp_amount"], Decimal("20.00"))
        self.assertEqual(sales["net_sales"], Decimal("140.00"))
        self.assertEqual(sales["net_sales_with_tax"], Decimal("159.60"))
        self.assertEqual(sales["return_net"], Decimal("190.00"))
        self.assertEqual(sales["return_service"], Decimal("21.60"))
        self.assertEqual(sales["return_tax"], Decimal("29.63"))
        self.assertEqual(sales["return_total"], Decimal("241.23"))
        self.assertEqual(sales["net_after_returns"], Decimal("140.00"))
        self.assertEqual(sales["void_amount"], Decimal("30.00"))
        self.assertEqual(sales["void_quantity"], Decimal("1.00"))
        self.assertEqual(payments["amount"], Decimal("400.83"))
        self.assertEqual(payments["return_amount"], Decimal("241.23"))
        self.assertEqual(payments["return_count"], 2)

        method_rows = {
            row["method"]: row
            for row in payments_response.context["rows"]
        }
        self.assertEqual(method_rows["cash"]["count"], 2)
        self.assertEqual(method_rows["card"]["count"], 2)
        self.assertEqual(method_rows["cash"]["return_amount"], Decimal("237.83"))
        self.assertEqual(method_rows["card"]["return_amount"], Decimal("3.40"))

        self.assertEqual(operations["return_net"], sales["return_net"])
        self.assertEqual(operations["return_service"], sales["return_service"])
        self.assertEqual(operations["return_tax"], sales["return_tax"])
        self.assertEqual(operations["return_total"], sales["return_total"])
        self.assertEqual(operations["void_net"], sales["void_amount"])
        self.assertEqual(operations["return_quantity"], Decimal("3.00"))
        self.assertEqual(operations["void_quantity"], Decimal("1.00"))
        self.assertEqual(
            operations["waste_return_quantity"],
            Decimal("2.00"),
        )
        self.assertEqual(
            operations["waste_return_net"],
            Decimal("180.00"),
        )
        self.assertEqual(
            operations["waste_return_total"],
            Decimal("229.83"),
        )
        waste_returns = [
            row for row in operations_response.context["rows"]
            if row["operation_type"] == "return" and row["is_waste"]
        ]
        self.assertEqual(len(waste_returns), 2)
        self.assertEqual(
            sum((row["waste_total"] for row in waste_returns), Decimal("0")),
            Decimal("229.83"),
        )
        self.assertContains(operations_response, "Waste return value")
        self.assertContains(operations_response, "Restocked")
        self.assertNotIn("amount", operations)
        void_row = next(
            row for row in operations_response.context["rows"]
            if row.get("restaurant_void")
        )
        self.assertTrue(void_row["sent_to_kitchen"])
        self.assertContains(operations_response, "largest-remainder")

        paid_invoices = [
            invoice
            for key, invoice in self.invoices.items()
            if key != "CANCELLED"
        ]
        for invoice in paid_invoices:
            self.assertEqual(
                invoice.net_total,
                invoice.invoice_total
                - invoice.discount_amount
                + invoice.charge_amount
                + invoice.vat_amount,
            )
        self.assertEqual(
            sales["net_sales_with_tax"],
            sum((invoice.net_total for invoice in paid_invoices), Decimal("0"))
            - sales["return_total"],
        )
        for order in self.orders.values():
            paid = sum(
                (
                    payment.amount
                    for payment in order.payments.all()
                ),
                Decimal("0"),
            )
            returned = sum(
                (
                    document.total_amount
                    for document in order.returns.all()
                ),
                Decimal("0"),
            )
            self.assertLessEqual(returned, paid)

    def test_sales_profit_is_unavailable_without_cost_coverage(self):
        response = self.client.get(reverse("sales_report"))

        self.assertEqual(response.status_code, 200)
        report = response.context["report"]
        self.assertIsNone(report["profit"])
        self.assertFalse(report["cost_coverage_complete"])
        self.assertContains(response, "N/A (no cost data)")
        self.assertContains(response, "Cost coverage")

    def test_report_labels_payment_counts_and_separate_operation_totals(self):
        payments_response = self.client.get(reverse("payment_report"))
        operations_response = self.client.get(reverse("voids_returns_report"))

        self.assertContains(payments_response, "Payments (order x method)")
        self.assertContains(payments_response, "Distinct paid orders")
        self.assertContains(operations_response, "Return documents")
        self.assertContains(operations_response, "Returned lines")
        self.assertContains(operations_response, "Voided items")
        self.assertContains(operations_response, "Returns total")
        self.assertContains(operations_response, "Voids total")


class InventoryReportTests(TestCase):

    def setUp(self):
        admin_user = get_user_model().objects.create_superuser(
            username="inventory-report-admin",
            password="Complex-Admin-Password-937!",
        )
        self.client.force_login(admin_user)
        SystemSetting.objects.create(
            company_name="Inventory report test",
            inventory_enabled=True,
        )
        major_category = MajorCategory.objects.create(name="Inventory")
        category = Category.objects.create(
            name_ar="Inventory report category",
            major_category=major_category,
        )
        self.category = category
        self.major_category = major_category
        self.product = Product.objects.create(
            product_code="INV-REPORT-1",
            barcode="123456789",
            name="Inventory report item",
            category=category,
            purchase_price=Decimal("12.50"),
        )
        default_branch = Branch.objects.first()
        if default_branch is not None:
            InventoryValuation.objects.create(
                branch=default_branch,
                product=self.product,
                average_cost=Decimal("12.500000"),
            )
        InventoryMovement.objects.create(
            product=self.product,
            movement_type="OPENING",
            qty_in=Decimal("10.00"),
            qty_out=Decimal("0.00"),
            balance_after=Decimal("10.00"),
        )
        InventoryMovement.objects.create(
            product=self.product,
            movement_type="SALE",
            qty_in=Decimal("0.00"),
            qty_out=Decimal("3.00"),
            balance_after=Decimal("7.00"),
            unit_cost=Decimal("12.50"),
        )

    def test_inventory_report_shows_balance_and_extended_stock_cost(self):
        response = self.client.get(reverse("inventory_report"))

        self.assertEqual(response.status_code, 200)
        row = response.context["rows"][0]
        self.assertEqual(row["name"], "Inventory report item")
        self.assertEqual(row["item_code"], "INV-REPORT-1")
        self.assertEqual(row["barcode"], "123456789")
        self.assertEqual(row["quantity"], Decimal("7.00"))
        self.assertEqual(row["cost_per_unit"], Decimal("12.50"))
        self.assertEqual(row["total_cost"], Decimal("87.5000"))
        self.assertEqual(response.context["totals"]["quantity"], Decimal("7.00"))
        self.assertEqual(response.context["totals"]["total_cost"], Decimal("87.5000"))
        self.assertContains(response, "data-print-document")
        self.assertContains(response, "Print / Save as PDF")
        self.assertContains(response, "Export to XLSX")
        self.assertNotContains(response, "data-export-excel")

        export_response = self.client.get(
            reverse("inventory_report"),
            {"format": "xlsx"},
        )
        self.assertEqual(export_response.status_code, 200)
        sheet = load_workbook(BytesIO(export_response.content)).active
        values = {
            cell.value
            for row in sheet.iter_rows()
            for cell in row
            if cell.value is not None
        }
        self.assertIn("Inventory report item", values)
        self.assertIn(7, values)
        self.assertIn(87.5, values)
        self.assertIn("Total", values)

    def test_inventory_report_handles_an_uncategorized_ingredient(self):
        product = Product.objects.create(
            product_code="INV-REPORT-NO-CATEGORY",
            name="Uncategorized ingredient",
            category=None,
        )
        InventoryMovement.objects.create(
            product=product,
            movement_type="OPENING",
            qty_in=Decimal("2.00"),
            balance_after=Decimal("2.00"),
        )

        response = self.client.get(reverse("inventory_report"))

        self.assertEqual(response.status_code, 200)
        row = next(
            row for row in response.context["rows"]
            if row["item_code"] == product.product_code
        )
        self.assertEqual(row["major_category"], "Unassigned")
        self.assertEqual(row["family_category"], "Unassigned")

        export_response = self.client.get(
            reverse("inventory_report"),
            {"format": "xlsx"},
        )
        self.assertEqual(export_response.status_code, 200)
        values = {
            cell.value
            for row in load_workbook(BytesIO(export_response.content)).active.iter_rows()
            for cell in row
            if cell.value is not None
        }
        self.assertIn("Uncategorized ingredient", values)
        self.assertIn("Unassigned", values)

    def test_inventory_report_arabic_costs_use_grouped_decimal_format(self):
        self.product.purchase_price = Decimal("12345.67")
        self.product.save(update_fields=("purchase_price",))

        response = self.client.get(
            reverse("inventory_report"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "12.50")
        self.assertContains(response, "87.50")
        self.assertNotContains(response, "12,345.67")

    def test_inventory_report_filters_by_major_and_family_category(self):
        other_major = MajorCategory.objects.create(
            company=self.product.company,
            name="Supplies",
        )
        other_category = Category.objects.create(
            company=self.product.company,
            name_ar="Other stock",
            major_category=other_major,
        )
        other_product = Product.objects.create(
            company=self.product.company,
            product_code="INV-REPORT-OTHER",
            name="Other inventory item",
            category=other_category,
            purchase_price=Decimal("10.00"),
        )
        InventoryMovement.objects.create(
            product=other_product,
            movement_type="OPENING",
            qty_in=Decimal("99.00"),
            balance_after=Decimal("99.00"),
        )

        response = self.client.get(
            reverse("inventory_report"),
            {
                "major_category": self.major_category.pk,
                "family_category": self.category.pk,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["rows"]), 1)
        self.assertEqual(response.context["rows"][0]["name"], "Inventory report item")


class TillWorkflowTests(TestCase):

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="cashier",
            password="test-password",
        )
        self.user.is_superuser = True
        self.user.save(update_fields=("is_superuser",))
        self.cashbox = CashBox.objects.create(name="Till cashbox")
        SystemSetting.objects.create(
            company_name="Till report test",
            branch_name="Test Branch",
            branch_reference="BR-01",
        )
        branch = Branch.objects.get()
        self.branch = branch
        branch.name = "Test Branch"
        branch.code = "BR-01"
        branch.save(update_fields=("name", "code"))
        OpenOfDay.objects.create(
            business_date=timezone.localdate(),
            branch_name="Test Branch",
            branch_reference="BR-01",
            opened_by=self.user,
        )
        self.client.force_login(self.user)

    def test_till_management_actions_render_in_arabic(self):
        TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=timezone.localdate(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=self.user,
            opening_amount=Decimal("10.00"),
        )

        response = self.client.get(
            reverse("till_management"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "إدارة الخزنة")
        self.assertContains(response, "إغلاق الخزنة")
        self.assertContains(response, "هل تريد إغلاق هذه الخزنة؟")

    def test_till_opening_guidance_and_amount_label_render_in_arabic(self):
        day = OpenOfDay.objects.get()
        day.business_date = timezone.localdate() - timedelta(days=1)
        day.save(update_fields=("business_date",))

        response = self.client.get(
            reverse("till_management"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "افتح خزنة قبل معالجة مبيعات نقاط البيع.")
        self.assertContains(response, "تُؤخذ تفاصيل الفرع من إعدادات النظام.")
        self.assertContains(
            response,
            "لا يزال يوم العمل مفتوحًا بعد تاريخه. لا يمنع هذا التحذير العمليات المعتادة.",
        )
        self.assertContains(response, "النقد عند الفتح")

    def test_till_management_amount_uses_grouped_decimal_format(self):
        TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=timezone.localdate(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=self.user,
            opening_amount=Decimal("12345.67"),
        )

        response = self.client.get(
            reverse("till_management"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "12,345.67")
        self.assertNotContains(response, "12,345,67")

    def test_tills_report_arabic_amount_uses_grouped_decimal_format(self):
        TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=timezone.localdate(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=self.user,
            opening_amount=Decimal("12345.67"),
            closing_amount=Decimal("12345.67"),
            expected_amount=Decimal("12345.67"),
            variance=Decimal("0.00"),
            status="CLOSED",
            closed_by=self.user,
            closed_at=timezone.now(),
        )

        response = self.client.get(
            reverse("tills_report"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "12,345.67")
        self.assertNotContains(response, "12,345,67")

    def test_finance_operational_screens_use_shared_tokens_and_screen_wrapper(self):
        day = OpenOfDay.objects.get()
        till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=timezone.localdate(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=self.user,
            opening_amount=Decimal("10.00"),
        )

        management = self.client.get(reverse("till_management"))
        self.assertEqual(management.status_code, 200)
        self.assertContains(management, "finance-ops finance-till-management")
        self.assertContains(management, "finance-till-actions")
        self.assertContains(management, "Expected cash")

        day.delete()
        open_day = self.client.get(reverse("open_of_day"))
        self.assertEqual(open_day.status_code, 200)
        self.assertContains(open_day, "finance-ops finance-open-day")
        self.assertContains(open_day, "Confirm Open of Day")

        OpenOfDay.objects.create(
            branch=self.branch,
            business_date=timezone.localdate(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=self.user,
        )
        end_of_day = self.client.get(reverse("end_of_day"))
        self.assertEqual(end_of_day.status_code, 200)
        self.assertContains(end_of_day, "finance-ops finance-end-of-day")
        self.assertContains(end_of_day, "Open tills to be reconciled")

        tills_report = self.client.get(reverse("tills_report"))
        self.assertEqual(tills_report.status_code, 200)
        self.assertContains(tills_report, "finance-ops finance-tills-report")
        self.assertContains(tills_report, "finance-tills-table")

        closed_till = finance_services.close_till_session(
            till_session_id=till.pk,
            cashier=self.user,
            closing_amount=Decimal("10.00"),
        )
        screen_report = self.client.get(
            reverse("till_receipt", args=(closed_till.pk,)),
        )
        self.assertEqual(screen_report.status_code, 200)
        self.assertTemplateUsed(
            screen_report,
            "finance/till_closing_report_screen.html",
        )
        self.assertContains(screen_report, "finance-report-screen")

        print_report = self.client.get(
            reverse("till_receipt", args=(closed_till.pk,)),
            {"print": "1"},
        )
        self.assertTemplateUsed(
            print_report,
            "finance/till_closing_report_80mm.html",
        )

        root = Path(__file__).resolve().parent.parent
        screen_templates = (
            root / "templates/finance/till_management.html",
            root / "templates/finance/open_of_day.html",
            root / "templates/finance/end_of_day.html",
            root / "templates/finance/tills_report.html",
            root / "templates/finance/till_closing_report_screen.html",
        )
        for template_path in screen_templates:
            source = template_path.read_text()
            self.assertNotIn("<style", source, str(template_path))
            self.assertNotRegex(
                source,
                r"\sstyle\s*=",
                str(template_path),
            )

        stylesheet = (
            root / "static/css/pages/finance-operations.css"
        ).read_text()
        self.assertIn("@media screen", stylesheet)
        self.assertNotIn("@media print", stylesheet)
        self.assertNotRegex(
            stylesheet,
            r"#[0-9a-fA-F]{3,8}\b|\b(?:rgb|hsl)a?\s*\(",
        )

    def test_user_can_open_till_and_snapshots_configured_branch(self):
        response = self.client.post(
            reverse("till_management"),
            {"action": "open", "opening_amount": "100.00"},
        )

        self.assertRedirects(response, reverse("till_management"))
        session = TillSession.objects.get(opened_by=self.user)
        self.assertEqual(session.opening_amount, Decimal("100.00"))
        self.assertEqual(session.branch_name, "Test Branch")
        self.assertEqual(session.branch_reference, "BR-01")
        self.assertEqual(session.status, "OPEN")

    def test_operations_and_close_calculate_variance_and_report(self):
        session = TillSession.objects.create(
            cashbox=self.cashbox,
            business_date=timezone.localdate(),
            branch_name="Test Branch",
            branch_reference="BR-01",
            opened_by=self.user,
            opening_amount=Decimal("100.00"),
        )
        cash_customer = Party.objects.create(
            party_type="CUSTOMER",
            name="Till customer",
        )
        SalesInvoice.objects.create(
            invoice_no="TILL-CASH-SALE",
            customer=cash_customer,
            till_session=session,
            payment_type="cash",
            net_total=Decimal("50.00"),
            is_posted=True,
        )
        SalesInvoice.objects.create(
            invoice_no="TILL-CARD-SALE",
            customer=cash_customer,
            till_session=session,
            payment_type="card",
            net_total=Decimal("300.00"),
            is_posted=True,
        )
        SalesReturn.objects.create(
            return_no="TILL-RETURN",
            invoice=SalesInvoice.objects.get(invoice_no="TILL-CASH-SALE"),
            till_session=session,
            total_amount=Decimal("10.00"),
        )
        for operation_type, amount in (
            ("PAY_IN", "5.00"),
            ("PAY_OUT", "3.00"),
            ("CASH_DROP", "7.00"),
            ("DRAWER_OPEN", None),
            ("DRAWER_OPEN", None),
        ):
            TillOperation.objects.create(
                till_session=session,
                operation_type=operation_type,
                amount=amount,
                created_by=self.user,
            )

        close_response = self.client.post(
            reverse("till_management"),
            {"action": "close", "closing_amount": "130.00"},
        )

        receipt_url = (
            f"{reverse('till_receipt', args=(session.pk,))}?print=1"
        )
        self.assertRedirects(close_response, receipt_url)
        session.refresh_from_db()
        self.assertEqual(session.expected_amount, Decimal("135.00"))
        self.assertEqual(session.variance, Decimal("-5.00"))
        self.assertEqual(session.status, "CLOSED")
        self.assertIsNotNone(session.closed_at)
        receipt_response = self.client.get(receipt_url)
        self.assertContains(
            receipt_response,
            'window.addEventListener("load", () => window.print());',
        )

        response = self.client.get(
            reverse("tills_report"),
            {
                "date_from": timezone.localdate().isoformat(),
                "date_to": timezone.localdate().isoformat(),
            },
        )
        self.assertEqual(response.status_code, 200)
        row = response.context["rows"][0]
        self.assertEqual(row["net_cash_payment"], Decimal("40.00"))
        self.assertEqual(row["total_pay_ins"], Decimal("5.00"))
        self.assertEqual(row["total_pay_outs"], Decimal("3.00"))
        self.assertEqual(row["total_cash_drops"], Decimal("7.00"))
        self.assertEqual(row["manual_drawer_opens"], 2)
        self.assertEqual(row["expected_amount"], Decimal("135.00"))
        self.assertEqual(row["variance"], Decimal("-5.00"))
        self.assertContains(response, "BR-01")
        self.assertContains(response, "cashier")
        self.assertContains(response, "data-print-document")
        self.assertContains(response, "Export to XLSX")
        self.assertNotContains(response, "data-export-excel")
        export_response = self.client.get(
            reverse("tills_report"),
            {
                "format": "xlsx",
                "date_from": timezone.localdate().isoformat(),
                "date_to": timezone.localdate().isoformat(),
            },
        )
        self.assertEqual(export_response.status_code, 200)
        sheet = load_workbook(BytesIO(export_response.content)).active
        values = {
            cell.value
            for row in sheet.iter_rows()
            for cell in row
            if cell.value is not None
        }
        self.assertIn("Branch Reference", values)
        self.assertIn("Manual Drawer Opens", values)
        self.assertIn("Variance Status", values)
        self.assertIn(Decimal("135.00"), values)
        self.assertIn("Shortage", values)

    def test_till_pages_require_login(self):
        self.client.logout()

        response = self.client.get(reverse("tills_report"))

        self.assertRedirects(
            response,
            f"{reverse('login')}?next={reverse('tills_report')}",
        )

    def test_till_forms_use_english_labels_and_choices(self):
        from finance.forms import TillAmountForm, TillOperationForm

        self.assertEqual(
            TillAmountForm().fields["opening_amount"].label,
            "Opening Cash",
        )
        operation_form = TillOperationForm()
        self.assertEqual(operation_form.fields["operation_type"].label, "Operation Type")
        self.assertEqual(
            [label for _, label in operation_form.fields["operation_type"].choices],
            ["Pay-in", "Pay-out", "Cash Drop", "Open Cash Drawer"],
        )
        self.assertEqual(operation_form.fields["notes"].label, "Reason")

    def test_till_rejects_pay_out_above_expected_cash(self):
        TillSession.objects.create(
            cashbox=self.cashbox,
            branch_name="Test Branch",
            branch_reference="BR-01",
            opened_by=self.user,
            opening_amount=Decimal("10.00"),
        )

        response = self.client.post(
            reverse("till_management"),
            {
                "action": "operation",
                "operation_type": "PAY_OUT",
                "amount": "11.00",
                "notes": "Overdraw attempt",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(TillOperation.objects.count(), 0)
        self.assertIn("amount", response.context["operation_form"].errors)
        self.assertContains(
            response,
            "The cash operation cannot be completed. Check the amount and try again.",
        )
        self.assertNotContains(response, "cash available")

    def test_cash_operations_are_audited_and_included_in_till_reports(self):
        session = TillSession.objects.create(
            cashbox=self.cashbox,
            branch_name="Test Branch",
            branch_reference="BR-01",
            opened_by=self.user,
            opening_amount=Decimal("100.00"),
        )
        for operation_type, amount, notes in (
            ("PAY_IN", "5.00", "Cash float top-up"),
            ("PAY_OUT", "3.00", "Small supply purchase"),
            ("CASH_DROP", "2.00", "Safe deposit"),
        ):
            response = self.client.post(
                reverse("till_management"),
                {
                    "action": "operation",
                    "operation_type": operation_type,
                    "amount": amount,
                    "notes": notes,
                },
            )
            operation = TillOperation.objects.get(
                till_session=session,
                operation_type=operation_type,
            )
            self.assertRedirects(
                response,
                f"{reverse('till_operation_slip', args=(operation.pk,))}?print=1",
            )

        operations = list(
            TillOperation.objects.filter(till_session=session).order_by(
                "created_at",
                "pk",
            )
        )
        self.assertEqual(
            [operation.operation_type for operation in operations],
            ["PAY_IN", "PAY_OUT", "CASH_DROP"],
        )
        self.assertTrue(all(operation.created_by == self.user for operation in operations))
        self.assertEqual(
            list(
                CashMovement.objects.filter(till_session=session)
                .order_by("created_at", "pk")
                .values_list("movement_type", flat=True)
            ),
            ["RECEIPT", "PAYMENT", "PAYMENT"],
        )
        for operation in operations:
            audit = AuditLog.objects.get(
                action="TILL_CASH_OPERATION_RECORDED",
                entity_type="till_operation",
                entity_id=operation.pk,
            )
            self.assertEqual(audit.actor, self.user)
            self.assertEqual(
                audit.after["operation_type"],
                operation.operation_type,
            )
            self.assertEqual(audit.after["amount"], str(operation.amount))
            self.assertEqual(audit.after["notes"], operation.notes)

        close_response = self.client.post(
            reverse("till_management"),
            {"action": "close", "closing_amount": "100.00"},
        )
        self.assertRedirects(
            close_response,
            f"{reverse('till_receipt', args=(session.pk,))}?print=1",
        )
        receipt_response = self.client.get(
            reverse("till_receipt", args=(session.pk,)),
        )
        self.assertContains(receipt_response, "Cash float top-up")
        self.assertContains(receipt_response, "Small supply purchase")
        self.assertContains(receipt_response, "Safe deposit")
        self.assertContains(receipt_response, "cashier")
        full_report_response = self.client.get(
            reverse("till_full_report", args=(session.pk,)),
        )
        self.assertContains(full_report_response, "Cash float top-up")
        self.assertContains(full_report_response, "Small supply purchase")
        self.assertContains(full_report_response, "Safe deposit")

    def test_cash_operation_service_requires_till_management_authority(self):
        unauthorized = get_user_model().objects.create_user(
            username="unauthorized-cash-operator",
        )
        session = TillSession.objects.create(
            cashbox=self.cashbox,
            branch_name="Test Branch",
            branch_reference="BR-01",
            opened_by=unauthorized,
        )

        with self.assertRaises(PermissionDenied):
            record_till_cash_operation(
                till_session_id=session.pk,
                actor=unauthorized,
                operation_type="PAY_IN",
                amount=Decimal("5.00"),
                notes="Not authorized",
            )

        self.assertFalse(
            TillOperation.objects.filter(till_session=session).exists(),
        )
        self.assertFalse(
            CashMovement.objects.filter(till_session=session).exists(),
        )

    def test_cash_operation_requires_a_reason_in_form_and_service(self):
        session = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            branch_name="Test Branch",
            branch_reference="BR-01",
            opened_by=self.user,
            opening_amount=Decimal("100.00"),
        )
        for operation_type in ("PAY_IN", "PAY_OUT", "CASH_DROP"):
            for notes in ("", "   "):
                with self.subTest(operation=operation_type, notes=repr(notes)):
                    form = TillOperationForm(
                        data={
                            "operation_type": operation_type,
                            "amount": "1.00",
                            "notes": notes,
                        },
                    )
                    self.assertFalse(form.is_valid())
                    self.assertIn("notes", form.errors)
                    with self.assertRaises(TillOperationError):
                        record_till_cash_operation(
                            till_session_id=session.pk,
                            actor=self.user,
                            operation_type=operation_type,
                            amount=Decimal("1.00"),
                            notes=notes,
                        )
        self.assertFalse(TillOperation.objects.exists())

    def test_cash_operation_rejects_nonpositive_and_overprecision_amounts(self):
        session = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            branch_name="Test Branch",
            branch_reference="BR-01",
            opened_by=self.user,
            opening_amount=Decimal("100.00"),
        )
        for amount in (
            Decimal("0"),
            Decimal("-1.00"),
            Decimal("1.234"),
        ):
            with self.subTest(amount=amount):
                with self.assertRaises(TillOperationError):
                    record_till_cash_operation(
                        till_session_id=session.pk,
                        actor=self.user,
                        operation_type="PAY_IN",
                        amount=amount,
                        notes="Valid reason",
                    )
        self.assertFalse(TillOperation.objects.exists())

    def test_cash_operation_rejects_closed_or_another_cashiers_till(self):
        closed_till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            branch_name="Test Branch",
            branch_reference="BR-01",
            opened_by=self.user,
            status="CLOSED",
            opening_amount=Decimal("100.00"),
            closing_amount=Decimal("100.00"),
            expected_amount=Decimal("100.00"),
            variance=Decimal("0.00"),
            closed_by=self.user,
            closed_at=timezone.now(),
        )
        with self.assertRaises(TillOperationError) as closed_error:
            record_till_cash_operation(
                till_session_id=closed_till.pk,
                actor=self.user,
                operation_type="PAY_IN",
                amount=Decimal("1.00"),
                notes="Closed till attempt",
            )
        self.assertTrue(closed_error.exception.page_level)

        other_cashier = get_user_model().objects.create_user(
            username="another-cashier-till",
        )
        other_till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            branch_name="Test Branch",
            branch_reference="BR-01",
            opened_by=other_cashier,
            opening_amount=Decimal("100.00"),
        )
        with self.assertRaises(TillOperationError):
            record_till_cash_operation(
                till_session_id=other_till.pk,
                actor=self.user,
                operation_type="PAY_IN",
                amount=Decimal("1.00"),
                notes="Other till attempt",
            )
        self.assertFalse(TillOperation.objects.exists())

    def test_cash_operation_slip_prints_without_variance_and_checks_access(self):
        session = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            branch_name="Test Branch",
            branch_reference="BR-01",
            opened_by=self.user,
            opening_amount=Decimal("100.00"),
        )
        operation = record_till_cash_operation(
            till_session_id=session.pk,
            actor=self.user,
            operation_type="PAY_IN",
            amount=Decimal("12345.67"),
            notes="Cash float refill",
        )
        SystemSetting.objects.update(print_language="ar")
        slip_url = reverse("till_operation_slip", args=(operation.pk,))
        self.client.force_login(self.user)
        owner_response = self.client.get(slip_url, {"print": "1"})
        self.assertEqual(owner_response.status_code, 200)
        self.assertContains(owner_response, "Test Branch")
        self.assertContains(owner_response, f"#{session.pk}")
        self.assertContains(owner_response, "cashier")
        self.assertContains(owner_response, "Cash float refill")
        self.assertContains(owner_response, "إيداع نقدي")
        self.assertContains(owner_response, "12,345.67")
        self.assertNotContains(owner_response, "12,345,67")
        self.assertContains(owner_response, "window.print()")
        self.assertNotContains(owner_response, "Expected cash")
        self.assertNotContains(owner_response, "Variance")

        report_user = get_user_model().objects.create_user(
            username="till-slip-report-user",
        )
        role = Role.objects.create(
            company=self.branch.company,
            code="till-slip-report-user",
            name_ar="Till slip report user",
        )
        permission, _ = Permission.objects.get_or_create(
            code="reports.view_tills",
            defaults={
                "name_ar": "View till reports",
                "module_name": "POS Authorities",
            },
        )
        RolePermission.objects.create(role=role, permission=permission)
        UserRole.objects.create(
            user=report_user,
            role=role,
            branch=self.branch,
        )
        self.client.force_login(report_user)
        self.assertEqual(self.client.get(slip_url).status_code, 200)

        unauthorized = get_user_model().objects.create_user(
            username="till-slip-unauthorized",
        )
        self.client.force_login(unauthorized)
        self.assertEqual(self.client.get(slip_url).status_code, 403)

    def test_closed_till_error_is_a_page_message_not_an_amount_error(self):
        session = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            branch_name="Test Branch",
            branch_reference="BR-01",
            opened_by=self.user,
            opening_amount=Decimal("100.00"),
        )
        with patch(
            "finance.views.record_till_cash_operation",
            side_effect=TillOperationError(
                "The till is closed; refresh the page.",
                page_level=True,
            ),
        ):
            response = self.client.post(
                reverse("till_management"),
                {
                    "action": "operation",
                    "operation_type": "PAY_IN",
                    "amount": "1.00",
                    "notes": "Race close",
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("amount", response.context["operation_form"].errors)
        self.assertContains(response, "The till is closed; refresh the page.")


class EndOfDayTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="end-of-day-admin",
            email="end-of-day-admin@example.com",
            password="Strong-pass-123",
        )
        self.other_cashier = get_user_model().objects.create_user(
            username="end-of-day-cashier",
            password="Strong-pass-123",
        )
        self.cashbox = CashBox.objects.create(name="End-of-day cashbox")
        self.setting = SystemSetting.objects.create(
            company_name="End-of-day test",
            branch_name="Test Branch",
            branch_reference="EOD-01",
        )
        branch = Branch.objects.get()
        self.branch = branch
        branch.name = "Test Branch"
        branch.code = "EOD-01"
        branch.save(update_fields=("name", "code"))
        self.open_day = OpenOfDay.objects.create(
            business_date=timezone.localdate(),
            branch_name="Test Branch",
            branch_reference="EOD-01",
            opened_by=self.user,
        )
        self.customer = Party.objects.create(
            party_type="CUSTOMER",
            name="End-of-day customer",
        )
        self.client.force_login(self.user)

    def test_closed_records_are_immutable_at_model_and_queryset_levels(self):
        till = self.make_till(user=self.user)
        till.status = "CLOSED"
        till.closed_by = self.user
        till.closed_at = timezone.now()
        till.closing_amount = Decimal("10.00")
        till.expected_amount = Decimal("10.00")
        till.variance = Decimal("0.00")
        till.save()

        till.opening_amount = Decimal("99.00")
        with self.assertRaises(ValidationError):
            till.save()
        till.refresh_from_db()
        self.assertEqual(till.opening_amount, Decimal("10.00"))
        with self.assertRaises(ValidationError):
            TillSession.objects.filter(pk=till.pk).update(
                opening_amount=Decimal("99.00"),
            )
        with self.assertRaises(ValidationError):
            TillSession.objects.bulk_update([till], ("opening_amount",))
        with self.assertRaises(ValidationError):
            TillSession.objects.filter(pk=till.pk).delete()
        with self.assertRaises(ValidationError):
            till.delete()

        day = self.open_day
        day.status = "CLOSED"
        day.save(update_fields=("status",))
        day.branch_name = "Changed after close"
        with self.assertRaises(ValidationError):
            day.save()
        with self.assertRaises(ValidationError):
            OpenOfDay.objects.filter(pk=day.pk).update(status="OPEN")
        with self.assertRaises(ValidationError):
            OpenOfDay.objects.filter(pk=day.pk).delete()
        with self.assertRaises(ValidationError):
            day.delete()

        snapshot = EndOfDay.objects.create(
            branch=self.branch,
            business_date=timezone.localdate(),
            branch_name="Test Branch",
            branch_reference="EOD-01",
            closed_by=self.user,
            summary={"immutable": True},
        )
        snapshot.summary = {"immutable": False}
        with self.assertRaises(ValidationError):
            snapshot.save()
        with self.assertRaises(ValidationError):
            EndOfDay.objects.filter(pk=snapshot.pk).update(summary={})
        with self.assertRaises(ValidationError):
            EndOfDay.objects.bulk_update([snapshot], ("summary",))
        with self.assertRaises(ValidationError):
            EndOfDay.objects.filter(pk=snapshot.pk).delete()
        with self.assertRaises(ValidationError):
            snapshot.delete()
        with self.assertRaises(ProtectedError):
            self.user.delete()

    def test_superuser_cannot_change_delete_or_bulk_delete_closed_records_in_admin(self):
        till = self.make_till(user=self.user, status="CLOSED")
        day = self.open_day
        day.status = "CLOSED"
        day.save(update_fields=("status",))
        snapshot = EndOfDay.objects.create(
            branch=self.branch,
            business_date=timezone.localdate(),
            branch_name="Test Branch",
            branch_reference="EOD-01",
            closed_by=self.user,
        )

        for model_name, record in (
            ("tillsession", till),
            ("openofday", day),
            ("endofday", snapshot),
        ):
            with self.subTest(model=model_name):
                admin_model = admin.site._registry[record.__class__]
                change_url = reverse(
                    f"admin:finance_{model_name}_change",
                    args=(record.pk,),
                )
                delete_url = reverse(
                    f"admin:finance_{model_name}_delete",
                    args=(record.pk,),
                )
                request = RequestFactory().get(change_url)
                request.user = self.user
                self.assertFalse(
                    admin_model.has_change_permission(request, record)
                )
                change_page = self.client.get(change_url)
                self.assertEqual(change_page.status_code, 200)
                self.assertNotContains(change_page, 'name="_save"')
                self.assertEqual(self.client.post(change_url, {}).status_code, 403)
                self.assertEqual(self.client.get(delete_url).status_code, 403)
                changelist = self.client.get(
                    reverse(f"admin:finance_{model_name}_changelist"),
                )
                self.assertEqual(changelist.status_code, 200)
                self.assertNotContains(changelist, 'value="delete_selected"')

    def make_till(self, *, user, status="OPEN"):
        return TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            branch_name="Test Branch",
            branch_reference="EOD-01",
            opened_by=user,
            opening_amount=Decimal("10.00"),
            status=status,
            **(
                {
                    "closing_amount": Decimal("10.00"),
                    "expected_amount": Decimal("10.00"),
                    "variance": Decimal("0.00"),
                    "closed_by": user,
                    "closed_at": timezone.now(),
                }
                if status == "CLOSED"
                else {}
            ),
        )

    def test_end_of_day_reconciles_cash_operations_across_two_tills(self):
        till_one = self.make_till(user=self.user)
        till_one.opening_amount = Decimal("100.00")
        till_one.save(update_fields=("opening_amount",))
        till_two = self.make_till(user=self.other_cashier)
        till_two.opening_amount = Decimal("200.00")
        till_two.save(update_fields=("opening_amount",))

        for operation, till, amount, notes in (
            ("PAY_IN", till_one, "5.00", "Float top-up"),
            ("PAY_OUT", till_one, "3.00", "Supply purchase"),
            ("CASH_DROP", till_one, "2.00", "Safe deposit"),
            ("PAY_IN", till_two, "10.00", "Float top-up"),
            ("PAY_OUT", till_two, "4.00", "Supply purchase"),
            ("CASH_DROP", till_two, "6.00", "Safe deposit"),
        ):
            TillOperation.objects.create(
                branch=self.branch,
                till_session=till,
                operation_type=operation,
                amount=Decimal(amount),
                notes=notes,
                created_by=till.opened_by,
            )

        invoice_one = SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no="EOD-CASH-TILL-1",
            customer=self.customer,
            till_session=till_one,
            payment_type="cash",
            net_total=Decimal("50.00"),
            is_posted=True,
        )
        invoice_two = SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no="EOD-CASH-TILL-2",
            customer=self.customer,
            till_session=till_two,
            payment_type="cash",
            net_total=Decimal("30.00"),
            is_posted=True,
        )
        SalesReturn.objects.create(
            branch=self.branch,
            return_no="EOD-CASH-RETURN-1",
            invoice=invoice_one,
            till_session=till_one,
            total_amount=Decimal("5.00"),
        )
        SalesReturn.objects.create(
            branch=self.branch,
            return_no="EOD-CASH-RETURN-2",
            invoice=invoice_two,
            till_session=till_two,
            total_amount=Decimal("10.00"),
        )
        for till in (till_one, till_two):
            expected_amount = till_session_totals(till)["expected_amount"]
            till.expected_amount = expected_amount
            till.closing_amount = expected_amount
            till.variance = Decimal("0.00")
            till.closed_by = till.opened_by
            till.closed_at = timezone.now()
            till.status = "CLOSED"
            till.save(update_fields=(
                "expected_amount",
                "closing_amount",
                "variance",
                "closed_by",
                "closed_at",
                "status",
            ))

        record = EndOfDayService.close_day(
            closed_by=self.user,
            business_date=timezone.localdate(),
        )
        till_summaries = {
            row["id"]: row
            for row in record.summary["tills"]
        }
        expected_by_till = {
            till_one.pk: (
                Decimal("100.00")
                + Decimal("50.00")
                - Decimal("5.00")
                + Decimal("5.00")
                - Decimal("3.00")
                - Decimal("2.00")
            ),
            till_two.pk: (
                Decimal("200.00")
                + Decimal("30.00")
                - Decimal("10.00")
                + Decimal("10.00")
                - Decimal("4.00")
                - Decimal("6.00")
            ),
        }
        for till_id, expected in expected_by_till.items():
            with self.subTest(till=till_id):
                summary = till_summaries[till_id]
                self.assertEqual(Decimal(summary["expected_amount"]), expected)
        self.assertEqual(
            sum(expected_by_till.values()),
            Decimal(record.summary["totals"]["expected_cash"]),
        )
        self.assertEqual(
            Decimal(record.summary["totals"]["pay_ins"]),
            Decimal("15.00"),
        )
        self.assertEqual(
            Decimal(record.summary["totals"]["pay_outs"]),
            Decimal("7.00"),
        )
        self.assertEqual(
            Decimal(record.summary["totals"]["cash_drops"]),
            Decimal("8.00"),
        )
        report_response = self.client.get(
            reverse("end_of_day_report", args=(record.pk,)),
        )
        self.assertEqual(report_response.status_code, 200)
        for expected in expected_by_till.values():
            self.assertContains(report_response, f"{expected:.2f}")
        self.assertTemplateUsed(
            report_response,
            "finance/end_of_day_report_80mm.html",
        )
        self.assertContains(report_response, "CASH RECONCILIATION")
        self.assertContains(report_response, "Pay-in")
        self.assertContains(report_response, "Pay-out")
        self.assertContains(report_response, "Cash drop")
        self.assertContains(report_response, "15.00")
        self.assertContains(report_response, "7.00")
        self.assertContains(report_response, "8.00")

    def test_end_of_day_builder_parses_business_date_and_builds_top_ten(self):
        record = EndOfDay.objects.create(
            branch=self.branch,
            business_date=date(2026, 3, 1),
            branch_name="Test Branch",
            branch_reference="EOD-01",
            closed_by=self.user,
            summary={
                "business_date": "",
                "first_transaction_at": "2026-03-01T22:30:45.123456+00:00",
                "last_transaction_at": "2026-03-01T22:45:12.987654+00:00",
                "sales_by_method": [
                    {"method": "cash", "amount": "1650.00", "count": 3},
                ],
                "tills": [
                    {
                        "id": 8,
                        "cashbox": "Main register",
                        "opened_by": "Cashier",
                        "opened_at": "2026-03-01T20:00:00+02:00",
                        "closed_at": "2026-03-01T22:45:12+02:00",
                        "opening_amount": "10.00",
                        "cash_sales": "20.00",
                        "cash_returns": "0.00",
                        "pay_ins": "0.00",
                        "pay_outs": "0.00",
                        "cash_drops": "0.00",
                        "expected_amount": "30.00",
                        "closing_amount": "30.00",
                        "variance": "0.00",
                        "variance_label": "BALANCED",
                        "return_net": "0.00",
                        "return_service": "0.00",
                        "return_tax": "0.00",
                        "service_total": "0.00",
                        "tax_total": "0.00",
                    },
                ],
                "totals": {
                    "gross_sales": "1670.00",
                    "discounts": "20.00",
                    "comps": "0.00",
                    "refunds": "0.00",
                    "refund_count": 0,
                    "voids": "0.00",
                    "void_count": 0,
                    "comp_count": 0,
                    "tax": "0.00",
                    "service": "0.00",
                    "net_sales": "1650.00",
                    "net_sales_with_tax": "1650.00",
                    "net_payments": "1650.00",
                    "expected_cash": "30.00",
                    "actual_cash": "30.00",
                    "pay_ins": "0.00",
                    "pay_outs": "0.00",
                    "cash_drops": "0.00",
                    "shortage": "0.00",
                    "overage": "0.00",
                    "net_variance": "0.00",
                    "order_status_counts": {
                        "completed": 2,
                        "cancelled": 1,
                    },
                },
                "item_sales": [
                    {
                        "product": f"Item {number:02}",
                        "sold_quantity": "1.00",
                        "returned_quantity": "0.00",
                        "net_quantity": "1.00",
                        "amount": f"{number * 100:.2f}",
                        "return_amount": f"{number * 5:.2f}",
                    }
                    for number in range(1, 12)
                ],
            },
        )

        with timezone.override("Africa/Cairo"):
            report = finance_services.build_end_of_day_report_data(
                record,
                can_view_till_variance=False,
            )

        self.assertEqual(report["business_date"], date(2026, 3, 2))
        self.assertEqual(report["orders_count"], 3)
        self.assertEqual(report["completed_orders_count"], 2)
        self.assertEqual(report["average_check"], Decimal("825.00"))
        self.assertEqual(
            report["formatted_figures"]["gross_sales"],
            "1,670.00",
        )
        self.assertEqual(len(report["top_items"]), 10)
        self.assertEqual(report["top_items"][0]["product"], "Item 11")
        self.assertEqual(
            report["top_items"][0]["net_amount"],
            Decimal("1045.00"),
        )
        self.assertNotIn("counted_cash", report["cash_reconciliation"])
        self.assertNotIn("variance", report["cash_reconciliation"])
        self.assertNotIn("variance", report["tills"][0])

        for variance, label, display in (
            (Decimal("119.00"), "OVER", "OVER +119.00"),
            (Decimal("-50.00"), "SHORT", "SHORT -50.00"),
            (Decimal("0.00"), "BALANCED", "BALANCED 0.00"),
        ):
            with self.subTest(variance=variance):
                summary = record.summary.copy()
                totals = summary["totals"].copy()
                totals["actual_cash"] = str(Decimal("30.00") + variance)
                totals["net_variance"] = str(variance)
                summary["totals"] = totals
                record.summary = summary
                report = finance_services.build_end_of_day_report_data(
                    record,
                    can_view_till_variance=True,
                )
                self.assertEqual(
                    report["cash_reconciliation"]["variance_label"],
                    label,
                )
                self.assertEqual(
                    report["cash_reconciliation"]["variance_display"],
                    display,
                )

    def test_end_of_day_vat_waterfall_uses_canonical_figures_and_layouts(self):
        till = self.make_till(user=self.user)
        till.opening_amount = Decimal("100.00")
        till.expected_amount = Decimal("654.04")
        till.closing_amount = Decimal("654.04")
        till.variance = Decimal("0.00")
        till.closed_by = self.user
        till.closed_at = timezone.now()
        till.status = "CLOSED"
        till.save(update_fields=(
            "opening_amount",
            "expected_amount",
            "closing_amount",
            "variance",
            "closed_by",
            "closed_at",
            "status",
        ))
        invoice = SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no="EOD-VAT-WATERFALL",
            customer=self.customer,
            till_session=till,
            invoice_total=Decimal("670.00"),
            discount_amount=Decimal("184.00"),
            is_vat_enabled=True,
            vat_rate=Decimal("14.00"),
            vat_amount=Decimal("68.04"),
            net_total=Decimal("554.04"),
            payment_type="cash",
            payment_status="paid",
            is_posted=True,
        )
        order = RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="EOD-VAT-WATERFALL-ORDER",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            status=RestaurantOrder.Status.COMPLETED,
            financial_status=RestaurantOrder.FinancialStatus.PAID,
            till_session=till,
            created_by=self.user,
            sales_invoice=invoice,
        )
        RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="EOD-VAT-CANCELLED-ORDER",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            status=RestaurantOrder.Status.CANCELLED,
            financial_status=RestaurantOrder.FinancialStatus.VOIDED,
            till_session=till,
            created_by=self.user,
        )
        category = Category.objects.create(name_ar="Waterfall category")
        product = Product.objects.create(
            product_code="EOD-VAT-ITEM",
            name="VAT waterfall item",
            category=category,
            purchase_price=Decimal("100.00"),
            selling_price=Decimal("670.00"),
        )
        SalesItem.objects.create(
            branch=self.branch,
            invoice=invoice,
            product=product,
            qty=Decimal("1.00"),
            unit_price=Decimal("670.00"),
            line_total=Decimal("486.00"),
        )

        record = EndOfDayService.close_day(
            closed_by=self.user,
            business_date=timezone.localdate(),
        )

        url = reverse("end_of_day_report", args=(record.pk,))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response,
            "finance/end_of_day_report_80mm.html",
        )
        report = response.context["report"]
        self.assertEqual(report["figures"]["gross_sales"], Decimal("670.00"))
        self.assertEqual(report["figures"]["discounts"], Decimal("184.00"))
        self.assertEqual(report["figures"]["net_sales"], Decimal("486.00"))
        self.assertEqual(report["figures"]["taxes"], Decimal("68.04"))
        self.assertEqual(
            report["figures"]["total_with_tax"],
            Decimal("554.04"),
        )
        self.assertEqual(report["orders_count"], 2)
        self.assertEqual(report["completed_orders_count"], 1)
        self.assertEqual(report["average_check"], Decimal("486.00"))
        self.assertContains(response, "Gross sales")
        self.assertContains(response, "-184.00")
        self.assertContains(response, "Returns (net)")
        self.assertContains(response, "486.00")
        self.assertContains(response, "68.04")
        self.assertContains(response, "554.04")
        self.assertContains(response, "BALANCED 0.00")
        self.assertContains(response, "Manager:")
        self.assertNotRegex(response.content.decode(), r"\d{4}-\d\d-\d\dT")
        self.assertNotRegex(response.content.decode(), r"\.\d{4,}")

        a4_response = self.client.get(url, {"layout": "a4"})
        self.assertTemplateUsed(
            a4_response,
            "finance/end_of_day_report_a4.html",
        )
        self.assertEqual(
            a4_response.context["report"]["figures"],
            report["figures"],
        )
        paper_alias_response = self.client.get(url, {"paper": "a4"})
        self.assertTemplateUsed(
            paper_alias_response,
            "finance/end_of_day_report_a4.html",
        )

    def test_end_of_day_print_contains_only_report_and_layout_page_rules(self):
        SystemSetting.objects.create(
            company=self.branch.company,
            print_language="ar",
        )
        SystemSetting.objects.update(print_language="ar")
        BranchMembership.objects.get_or_create(
            user=self.user,
            branch=self.branch,
            defaults={"is_active": True},
        )
        record = EndOfDay.objects.create(
            branch=self.branch,
            business_date=timezone.localdate(),
            branch_name="Test Branch",
            branch_reference="EOD-01",
            closed_by=self.user,
            summary={"tills": []},
        )
        url = reverse("end_of_day_report", args=(record.pk,))

        for layout, page_rule in (
            ("80mm", "@page { margin: 3mm;"),
            ("a4", "@page { size: A4;"),
        ):
            with self.subTest(layout=layout):
                request = RequestFactory().get("/")
                storage = CookieStorage(request)
                storage.add(SUCCESS, "Till closed successfully.")
                message_response = HttpResponse()
                storage.update(message_response)
                self.client.cookies.update(message_response.cookies)
                response = self.client.get(url, {"layout": layout})
                self.assertEqual(response.status_code, 200)
                html = response.content.decode()
                self.assertNotIn("Till closed successfully.", html)
                self.assertNotIn('class="sidebar"', html)
                self.assertNotIn('class="topbar"', html)
                self.assertNotIn('class="global-tools"', html)
                self.assertNotIn('class="print-brand"', html)
                self.assertEqual(html.count('data-print-root="true"'), 1)
                self.assertIn(page_rule, html)
                self.assertIn("تقرير نهاية اليوم", html)
                self.assertNotIn("END OF DAY REPORT", html)

        print_css = (
            Path(__file__).resolve().parent.parent
            / "static"
            / "css"
            / "reports-print.css"
        ).read_text()
        self.assertIn("@page {\n    size: auto;", print_css)
        self.assertIn(".eod-report--a4 {", print_css)
        self.assertIn("max-width: 170mm !important", print_css)
        self.assertIn("width: 170mm !important", print_css)
        self.assertIn("margin: 0 auto !important", print_css)
        self.assertIn("font-size: 10pt;", print_css)
        self.assertIn("break-before: auto", print_css)
        self.assertIn("break-after: auto", print_css)
        self.assertIn(".eod-report--a4 {", print_css)
        self.assertIn("break-inside: avoid !important", print_css)
        self.assertIn(".eod-report--80mm .eod-section", print_css)
        self.assertIn("page-break-inside: auto", print_css)

    def test_historical_end_of_day_without_totals_is_not_shown_as_zero(self):
        record = EndOfDay.objects.create(
            branch=self.branch,
            business_date=timezone.localdate() - timedelta(days=4),
            branch_name="Test Branch",
            branch_reference="EOD-01",
            closed_by=self.user,
            summary={"tills": []},
        )

        response = self.client.get(
            reverse("end_of_day_report", args=(record.pk,)),
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response,
            "finance/end_of_day_report_80mm.html",
        )
        self.assertFalse(response.context["has_consolidated_totals"])
        self.assertContains(
            response,
            "Consolidated totals are unavailable for this historical snapshot.",
        )
        self.assertNotContains(response, "Gross sales / discounts")

    @override_settings(RETAIL_SALES_ENABLED=False)
    def test_end_of_day_reports_branch_tills_and_prints_summary(self):
        first_till = self.make_till(user=self.user, status="CLOSED")
        second_till = self.make_till(user=self.other_cashier)
        second_till.closing_amount = Decimal("12.00")
        second_till.variance = Decimal("2.00")
        second_till.expected_amount = Decimal("10.00")
        second_till.closed_by = self.other_cashier
        second_till.closed_at = timezone.now()
        second_till.status = "CLOSED"
        second_till.save(update_fields=(
            "closing_amount",
            "variance",
            "expected_amount",
            "closed_by",
            "closed_at",
            "status",
        ))
        already_closed_till = self.make_till(
            user=get_user_model().objects.create_user(username="early-closer"),
            status="CLOSED",
        )
        invoice = SalesInvoice.objects.create(
            invoice_no="EOD-CARD-1",
            customer=self.customer,
            till_session=first_till,
            payment_type="card",
            net_total=Decimal("75.00"),
            is_posted=True,
        )
        category = Category.objects.create(name_ar="End-of-day category")
        product = Product.objects.create(
            product_code="EOD-PRODUCT",
            name="End-of-day product",
            category=category,
            purchase_price=Decimal("20.00"),
            selling_price=Decimal("75.00"),
        )
        SalesItem.objects.create(
            invoice=invoice,
            product=product,
            qty=Decimal("1.00"),
            unit_price=Decimal("75.00"),
            line_total=Decimal("75.00"),
        )

        response = self.client.post(
            reverse("end_of_day"),
            {
                "confirm_end_of_day": "on",
            },
        )

        self.assertEqual(response.status_code, 302)
        record = EndOfDay.objects.get(
            business_date=timezone.localdate(),
            branch_reference="EOD-01",
        )
        self.assertIn("print=1", response["Location"])
        first_till.refresh_from_db()
        second_till.refresh_from_db()
        self.assertEqual(first_till.status, "CLOSED")
        self.assertEqual(first_till.variance, Decimal("0.00"))
        self.assertEqual(second_till.status, "CLOSED")
        self.assertEqual(second_till.variance, Decimal("2.00"))
        self.assertEqual(len(record.summary["tills"]), 3)
        methods = {
            row["method"]: row
            for row in record.summary["sales_by_method"]
        }
        self.assertEqual(Decimal(methods["card"]["amount"]), Decimal("75.00"))
        self.assertEqual(record.summary["item_sales"][0]["product"], product.name)
        self.assertEqual(
            record.summary["tills"][-1]["id"],
            already_closed_till.pk,
        )

        report_response = self.client.get(
            reverse("end_of_day_report", args=(record.pk,)),
            {"print": "1"},
        )
        self.assertEqual(report_response.status_code, 200)
        self.assertContains(
            report_response,
            "Sales and Payments use the processing till's business date",
        )
        self.assertNotContains(
            report_response,
            "Sales and Payments reports filter by calendar date",
        )
        self.assertContains(
            report_response,
            'window.addEventListener("afterprint"',
        )
        self.assertContains(report_response, "window.print();")
        self.assertContains(report_response, "End-of-day product")
        self.assertContains(report_response, "Report #")
        self.assertNotContains(report_response, "Revision")
        self.assertNotContains(report_response, "SUPERSEDED SNAPSHOT")
        self.assertTemplateUsed(
            report_response,
            "finance/end_of_day_report_80mm.html",
        )

    def test_backup_is_created_after_print_and_is_idempotent(self):
        record = EndOfDay.objects.create(
            business_date=timezone.localdate(),
            branch_name="Test Branch",
            branch_reference="EOD-01",
            closed_by=self.user,
            summary={"sales_by_method": []},
        )
        report_response = self.client.get(
            reverse("end_of_day_report", args=(record.pk,)),
            {"print": "1"},
        )
        self.assertContains(
            report_response,
            reverse("end_of_day_backup", args=(record.pk,)),
        )
        self.assertContains(report_response, "afterprint")
        self.assertContains(report_response, 'id="backup-status"')
        self.assertContains(report_response, 'class="alert alert-info mt-3 no-print"')

        archive_path = Path(
            f"end_of_day_{record.business_date:%Y-%m-%d}_{record.pk}.zip"
        )
        with patch(
            "finance.views.create_end_of_day_backup",
            return_value=archive_path,
        ) as create_backup:
            url = reverse("end_of_day_backup", args=(record.pk,))
            response = self.client.post(url)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["success"])
            self.assertEqual(response.json()["filename"], archive_path.name)

            second_response = self.client.post(url)
            self.assertEqual(second_response.status_code, 200)
            self.assertEqual(create_backup.call_count, 2)

    def test_backup_endpoint_rejects_users_without_end_of_day_authority(self):
        record = EndOfDay.objects.create(
            business_date=timezone.localdate(),
            branch_name="Test Branch",
            branch_reference="EOD-01",
        )
        user = get_user_model().objects.create_user(
            username="backup-without-authority",
            password="Strong-pass-123",
        )
        self.client.force_login(user)

        response = self.client.post(
            reverse("end_of_day_backup", args=(record.pk,)),
        )

        self.assertEqual(response.status_code, 403)

    @override_settings(RETAIL_SALES_ENABLED=False)
    def test_pending_invoice_blocks_end_of_day_until_cancelled(self):
        till = self.make_till(user=self.user)
        invoice = SalesInvoice.objects.create(
            invoice_no="EOD-PENDING-1",
            customer=self.customer,
            till_session=till,
            payment_status="pending",
            is_posted=False,
        )

        response = self.client.post(
            reverse("end_of_day"),
            {
                "confirm_end_of_day": "on",
                f"closing_amount_{till.pk}": "10.00",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(
            response,
            f'href="/sales/{invoice.pk}/"',
        )
        self.assertFalse(EndOfDay.objects.exists())
        till.refresh_from_db()
        self.assertEqual(till.status, "OPEN")
        self.assertContains(response, invoice.invoice_no)
        self.assertContains(response, "disabled")

    def test_end_of_day_requires_both_pos_and_end_of_day_authorities(self):
        user = get_user_model().objects.create_user(
            username="no-end-of-day-authority",
            password="Strong-pass-123",
        )
        self.client.force_login(user)

        response = self.client.get(reverse("end_of_day"))

        self.assertEqual(response.status_code, 403)

    def test_closed_day_cannot_be_closed_twice_or_accept_new_sales_or_tills(self):
        record = EndOfDay.objects.create(
            business_date=timezone.localdate(),
            branch_name="Test Branch",
            branch_reference="EOD-01",
            closed_by=self.user,
        )
        self.open_day.status = "CLOSED"
        self.open_day.save(update_fields=("status",))
        OpenOfDay.objects.create(
            branch=self.open_day.branch,
            business_date=None,
            status="READY",
            branch_name="Test Branch",
            branch_reference="EOD-01",
        )

        duplicate_response = self.client.get(reverse("end_of_day"))

        self.assertRedirects(
            duplicate_response,
            reverse("end_of_day_report", args=(record.pk,)),
        )
        self.assertEqual(EndOfDay.objects.count(), 1)

        till_response = self.client.post(
            reverse("till_management"),
            {"action": "open", "opening_amount": "10.00"},
        )
        self.assertRedirects(till_response, reverse("till_management"))
        next_day_till = TillSession.objects.get(status="OPEN")
        self.assertEqual(
            next_day_till.business_date,
            timezone.localdate() + timedelta(days=1),
        )
        self.assertFalse(OpenOfDay.objects.filter(status="READY").exists())
        self.assertEqual(
            OpenOfDay.objects.get(status="OPEN").business_date,
            next_day_till.business_date,
        )

        with self.assertRaisesMessage(
            InvoiceError,
            "The business day is closed",
        ):
            SalesInvoiceService.create_invoice(
                customer=self.customer,
                lines=[],
                till_session=next_day_till,
            )

    def test_open_till_bootstraps_a_business_day_when_none_exists(self):
        self.open_day.delete()

        response = self.client.post(
            reverse("till_management"),
            {"action": "open", "opening_amount": "10.00"},
        )

        self.assertRedirects(response, reverse("till_management"))
        till = TillSession.objects.get(status="OPEN")
        day = OpenOfDay.objects.get(status="OPEN")
        self.assertEqual(till.business_date, timezone.localdate())
        self.assertEqual(day.business_date, timezone.localdate())
        self.assertTrue(
            AuditLog.objects.filter(
                action="BUSINESS_DAY_AUTO_OPENED",
                entity_id=day.pk,
            ).exists()
        )

    def test_open_of_day_is_authorized_and_only_created_once(self):
        self.open_day.delete()

        confirmation = self.client.get(reverse("open_of_day"))
        self.assertEqual(confirmation.status_code, 200)
        self.assertContains(confirmation, "Confirm Open of Day")

        response = self.client.post(reverse("open_of_day"))

        self.assertRedirects(response, reverse("restaurant:pos"))
        self.assertTrue(
            OpenOfDay.objects.filter(
                business_date=timezone.localdate(),
                branch_reference="EOD-01",
            ).exists()
        )
        duplicate_response = self.client.get(reverse("open_of_day"))
        self.assertRedirects(duplicate_response, reverse("restaurant:pos"))
        self.assertEqual(OpenOfDay.objects.count(), 1)

    def test_open_day_confirmation_follows_arabic_ui_language_and_date_format(self):
        self.open_day.delete()

        response = self.client.post(
            reverse("open_of_day"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertRedirects(response, reverse("restaurant:pos"))
        message = list(response.wsgi_request._messages)[0]
        with override("ar"):
            expected_date = date_format(timezone.localdate(), "DATE_FORMAT")
            expected_message = gettext("Business day opened for %(date)s.") % {
                "date": expected_date,
            }
        self.assertEqual(
            str(message),
            expected_message,
        )
        self.assertEqual(response.wsgi_request.LANGUAGE_CODE, "ar")

    def test_open_day_confirmation_remains_english_for_english_ui(self):
        self.open_day.delete()

        response = self.client.post(
            reverse("open_of_day"),
            HTTP_ACCEPT_LANGUAGE="en",
        )

        self.assertRedirects(response, reverse("restaurant:pos"))
        message = list(response.wsgi_request._messages)[0]
        with override("en"):
            expected_date = date_format(timezone.localdate(), "DATE_FORMAT")
            expected_message = gettext("Business day opened for %(date)s.") % {
                "date": expected_date,
            }
        self.assertEqual(str(message), expected_message)
        self.assertEqual(response.wsgi_request.LANGUAGE_CODE, "en")

    def test_open_of_day_requires_its_pos_authority(self):
        user = get_user_model().objects.create_user(
            username="no-open-day-authority",
            password="Strong-pass-123",
        )
        self.client.force_login(user)

        response = self.client.get(reverse("open_of_day"))

        self.assertEqual(response.status_code, 403)
        self.assertTrue(OpenOfDay.objects.filter(pk=self.open_day.pk).exists())

    def test_auto_end_of_day_waits_for_tills_to_close_then_closes_on_request(self):
        from datetime import time
        from unittest.mock import patch

        open_till = self.make_till(user=self.user)
        self.setting.auto_end_of_day = True
        self.setting.auto_end_of_day_time = time(0, 0)
        self.setting.save(update_fields=(
            "auto_end_of_day",
            "auto_end_of_day_time",
        ))
        business_date = timezone.localdate()

        with patch("core.middleware.timezone.localtime") as localtime:
            localtime.return_value = timezone.make_aware(
                timezone.datetime.combine(
                    business_date,
                    time(23, 0),
                )
            )
            self.client.get(reverse("restaurant:pos"))
            self.assertFalse(EndOfDay.objects.exists())

            open_till.status = "CLOSED"
            open_till.closing_amount = Decimal("10.00")
            open_till.expected_amount = Decimal("10.00")
            open_till.variance = Decimal("0.00")
            open_till.closed_at = timezone.now()
            open_till.closed_by = self.user
            open_till.save()

            self.client.get(reverse("restaurant:pos"))

        record = EndOfDay.objects.get(
            business_date=business_date,
            branch_reference="EOD-01",
        )
        self.assertIsNone(record.closed_by)


class CashBoxManagementTests(TestCase):

    def setUp(self):
        self.branch = Branch.objects.get()
        self.user = get_user_model().objects.create_superuser(
            username="cashbox-admin",
            email="cashbox-admin@example.com",
            password="test-password",
        )
        self.client.force_login(self.user)

    def test_user_can_create_branch_cashbox(self):
        response = self.client.post(
            reverse("cashbox_management"),
            {"action": "create", "name": "Main Cash Box"},
        )

        self.assertRedirects(
            response,
            f"{reverse('settings')}#cashbox-setup",
        )
        cashbox = CashBox._base_manager.get(
            branch=self.branch,
            name="Main Cash Box",
        )
        self.assertTrue(cashbox.is_active)

    def test_cashbox_screen_redirects_to_branch_settings(self):
        response = self.client.get(reverse("cashbox_management"))

        self.assertRedirects(
            response,
            f"{reverse('settings')}#cashbox-setup",
        )

    def test_till_manager_can_access_cashbox_setup_without_system_settings(self):
        manager = get_user_model().objects.create_user(
            username="cashbox-setup-manager",
            password="test-password",
        )
        role = Role.objects.create(
            company=self.branch.company,
            code="cashbox-setup-manager",
            name_ar="مدير الخزينة",
        )
        permission, _ = Permission.objects.get_or_create(
            code="manage.manage_till",
            defaults={
                "name_ar": "إدارة الخزينة",
                "module_name": "Manage Authorities",
            },
        )
        RolePermission.objects.create(role=role, permission=permission)
        UserRole.objects.create(
            user=manager,
            role=role,
            branch=self.branch,
        )
        self.client.force_login(manager)

        response = self.client.get(reverse("settings"))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["can_view_system_settings"])
        self.assertTrue(response.context["can_manage_cashboxes"])
        self.assertContains(response, "Branch Setup")
        self.assertContains(response, 'id="cashbox-setup"')
        self.assertNotContains(response, 'id="sales-rules"')

    def test_open_till_prevents_cashbox_deactivation(self):
        cashbox = CashBox.objects.create(
            branch=self.branch,
            name="Till Cash Box",
        )
        TillSession.objects.create(
            branch=self.branch,
            cashbox=cashbox,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=self.user,
        )

        response = self.client.post(
            reverse("cashbox_management"),
            {"action": "toggle", "cashbox_id": cashbox.pk},
        )

        self.assertRedirects(
            response,
            f"{reverse('settings')}#cashbox-setup",
        )
        cashbox.refresh_from_db()
        self.assertTrue(cashbox.is_active)
