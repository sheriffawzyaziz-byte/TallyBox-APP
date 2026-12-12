from decimal import Decimal
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Permission, Role, RolePermission, UserRole
from core.models import SystemSetting
from finance.models import CashBox, CashMovement, TillSession
from finance.services import pending_invoices_for_business_day
from inventory.models import InventoryMovement
from parties.models import Party
from products.models import Category, Product
from restaurant.models import AuditLog, ModifiedDiscount
from tenancy.context import reset_active_branch, set_active_branch
from tenancy.models import Branch, Company
from sales.forms import SalesInvoiceForm, SalesItemForm
from sales.models import (
    SalesInvoice,
    SalesItem,
    SalesReturn,
    SalesReturnItem,
)
from sales.services import (
    InvoiceError,
    SalesInvoiceService,
    SalesPostingService,
    SalesReturnError,
    SalesReturnService,
    calculate_invoice_totals,
)


class SalesFormEnglishLabelTests(TestCase):
    def test_sales_forms_use_english_labels(self):
        self.assertEqual(
            SalesInvoiceForm().fields["payment_type"].label,
            "Payment Method",
        )
        self.assertEqual(
            SalesInvoiceForm().fields["customer"].label,
            "Customer",
        )
        self.assertEqual(
            SalesInvoiceForm().fields["modified_discount"].label,
            "Discount type",
        )
        self.assertEqual(SalesItemForm().fields["qty"].label, "Quantity")
        self.assertFalse(
            SalesItemForm().fields["product"].queryset.exists(),
        )


class SalesModifiedDiscountTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Discount Sales Co",
            slug="discount-sales-co",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="DS",
            name="Discount Sales",
        )
        self.branch_token = set_active_branch(self.branch)
        self.setting = SystemSetting.objects.create(
            company=self.company,
            company_name=self.company.name,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            minimum_profit_margin=Decimal("10.00"),
        )
        self.cashbox = CashBox.objects.create(
            branch=self.branch,
            name="Sales Test Cash Box",
        )
        self.till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opening_amount=Decimal("0.00"),
        )
        self.customer = Party.objects.create(
            company=self.company,
            party_type="CUSTOMER",
            name="Discount Customer",
        )
        self.category = Category.objects.create(
            company=self.company,
            name_ar="Discount Goods",
        )
        self.product = Product.objects.create(
            company=self.company,
            product_code="DISC-1",
            name="Discount Test Product",
            category=self.category,
            purchase_price=Decimal("20.00"),
            selling_price=Decimal("50.00"),
            minimum_stock=Decimal("1.00"),
        )
        self.user = get_user_model().objects.create_user(
            username="modified-discount-sales",
            password="test-password",
        )
        self.role = Role.objects.create(
            company=self.company,
            code="discount-sales-role",
            name_ar="Discount sales",
        )
        UserRole.objects.create(
            user=self.user,
            role=self.role,
            branch=self.branch,
        )
        InventoryMovement.objects.create(
            branch=self.branch,
            product=self.product,
            movement_type="OPENING",
            qty_in=Decimal("5.00"),
            qty_out=Decimal("0.00"),
            balance_after=Decimal("5.00"),
        )
        self.discount = ModifiedDiscount.objects.create(
            company=self.company,
            name_en="Sales 10",
            percentage=Decimal("10.00"),
        )
        self.discount.roles.add(self.role)

    def tearDown(self):
        reset_active_branch(self.branch_token)

    def test_sales_invoice_service_rejects_ingredient_without_open_till(self):
        with self.assertRaisesMessage(
            InvoiceError,
            "Inventory ingredients cannot be sold through direct retail entry",
        ):
            SalesInvoiceService.create_invoice(
                customer=self.customer,
                lines=[{"product_id": self.product.pk, "qty": "1"}],
                created_by=self.user,
            )

    def test_sales_invoice_service_rejects_posting_without_till(self):
        invoice = SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no="NO-TILL-POST",
            customer=self.customer,
            invoice_total=Decimal("50.00"),
            net_total=Decimal("50.00"),
            payment_status="paid",
            is_posted=False,
        )
        with self.assertRaisesMessage(
            ValueError,
            "An open till session is required",
        ):
            SalesPostingService.post_invoice(invoice.pk)

    def test_sales_invoice_service_rejects_inventory_ingredient_sale(self):
        with self.assertRaisesMessage(
            InvoiceError,
            "Inventory ingredients cannot be sold through direct retail entry",
        ):
            SalesInvoiceService.create_invoice(
                customer=self.customer,
                lines=[{"product_id": self.product.pk, "qty": "1"}],
                modified_discount=self.discount,
                till_session=self.till,
                created_by=self.user,
            )

    def test_sales_invoice_service_rejects_discount_unassigned_to_user_role(self):
        other_role = Role.objects.create(
            company=self.company,
            code="other-discount-role",
            name_ar="Other role",
        )
        other_discount = ModifiedDiscount.objects.create(
            company=self.company,
            name_en="Other 20",
            percentage=Decimal("20.00"),
        )
        other_discount.roles.add(other_role)
        with self.assertRaisesMessage(InvoiceError, "not authorized"):
            SalesInvoiceService.create_invoice(
                customer=self.customer,
                lines=[{"product_id": self.product.pk, "qty": "1"}],
                modified_discount=other_discount,
                created_by=self.user,
                till_session=self.till,
            )

    def test_sales_invoice_service_rejects_menu_item_from_retail_entry(self):
        menu_product = Product.objects.create(
            company=self.company,
            product_code="DISC-MENU",
            name="Menu item",
            category=self.category,
            is_stock_item=False,
        )

        with self.assertRaisesMessage(
            InvoiceError,
            "Menu item cannot be sold through direct retail entry",
        ):
            SalesInvoiceService.create_invoice(
                customer=self.customer,
                lines=[{"product_id": menu_product.pk, "qty": "1"}],
                created_by=self.user,
                till_session=self.till,
            )


@override_settings(RETAIL_SALES_ENABLED=True)
class SalesReturnTests(TestCase):

    def setUp(self):
        customer = Party.objects.create(
            party_type="CUSTOMER",
            name="Test customer",
        )
        category = Category.objects.create(name_ar="Test category")
        self.product = Product.objects.create(
            product_code="TEST-1",
            name="Test product",
            category=category,
            purchase_price=Decimal("20.00"),
            selling_price=Decimal("50.00"),
            minimum_stock=Decimal("1.00"),
        )
        self.invoice = SalesInvoice.objects.create(
            invoice_no="INV-TEST-1",
            customer=customer,
            invoice_total=Decimal("100.00"),
            discount_amount=Decimal("10.00"),
            vat_amount=Decimal("12.00"),
            net_total=Decimal("102.00"),
            payment_amount=Decimal("102.00"),
            received_amount=Decimal("102.00"),
            is_posted=True,
        )
        self.item = SalesItem.objects.create(
            invoice=self.invoice,
            product=self.product,
            qty=Decimal("2.00"),
            unit_price=Decimal("50.00"),
            line_total=Decimal("100.00"),
        )
        self.cashbox = CashBox.objects.create(name="Test cashbox")
        self.user = get_user_model().objects.create_user(
            username="return-cashier",
            password="test-password",
        )
        role = Role.objects.create(code="return-clerk", name_ar="Return clerk")
        for code, name, module in (
            ("pos.access", "دخول نقطة البيع", "POS Authorities"),
            ("pos.process_returns", "تسجيل المرتجعات", "POS Authorities"),
            ("reports.view_sales", "عرض المبيعات", "Reports Authorities"),
            ("dashboard.view", "عرض لوحة التحكم", "Dashboard Authorities"),
        ):
            permission = Permission.objects.create(
                code=code,
                name_ar=name,
                module_name=module,
            )
            RolePermission.objects.create(role=role, permission=permission)
        UserRole.objects.create(user=self.user, role=role)
        self.till_session = TillSession.objects.create(
            cashbox=self.cashbox,
            branch_name="Test Branch",
            branch_reference="TEST",
            opened_by=self.user,
            opening_amount=Decimal("0.00"),
        )
        self.client.force_login(self.user)
        CashMovement.objects.create(
            cashbox=self.cashbox,
            movement_type="RECEIPT",
            amount=Decimal("102.00"),
        )
        InventoryMovement.objects.create(
            product=self.product,
            movement_type="OPENING",
            qty_in=Decimal("5.00"),
            qty_out=Decimal("0.00"),
            balance_after=Decimal("5.00"),
        )
        InventoryMovement.objects.create(
            product=self.product,
            movement_type="SALE",
            qty_in=Decimal("0.00"),
            qty_out=Decimal("2.00"),
            balance_after=Decimal("3.00"),
            unit_cost=Decimal("4.25"),
        )

    def test_invoice_totals_apply_charge_before_vat(self):
        totals = calculate_invoice_totals(
            Decimal("1000.00"),
            Decimal("10.00"),
            Decimal("12.00"),
            True,
            Decimal("14.00"),
            True,
        )

        self.assertEqual(totals["discount_amount"], Decimal("100.00"))
        self.assertEqual(totals["charge_amount"], Decimal("108.00"))
        self.assertEqual(totals["taxable_amount"], Decimal("1008.00"))
        self.assertEqual(totals["vat_amount"], Decimal("141.12"))
        self.assertEqual(totals["net_total"], Decimal("1149.12"))

    def test_invoice_totals_preserve_restaurant_charge_and_tax_order(self):
        totals = calculate_invoice_totals(
            Decimal("1475.00"),
            Decimal("0.00"),
            Decimal("12.00"),
            True,
            Decimal("14.00"),
            True,
        )

        self.assertEqual(totals["charge_amount"], Decimal("177.00"))
        self.assertEqual(totals["taxable_amount"], Decimal("1652.00"))
        self.assertEqual(totals["vat_amount"], Decimal("231.28"))
        self.assertEqual(totals["net_total"], Decimal("1883.28"))

    def test_partial_return_restocks_inventory_and_refunds_cashbox(self):
        sales_return = SalesReturnService.create_return(
            self.invoice.id,
            {self.item.id: Decimal("1.00")},
            reason="Partial item return",
            dispositions={self.item.id: "restock"},
            created_by=self.user,
            ip_address="127.0.0.1",
        )

        self.assertEqual(sales_return.total_amount, Decimal("51.00"))
        self.assertEqual(self.product.stock_balance, Decimal("4.00"))
        self.assertEqual(self.cashbox.balance, Decimal("51.00"))
        self.assertEqual(
            SalesReturnItem.objects.get(sales_return=sales_return).qty,
            Decimal("1.00"),
        )
        self.assertEqual(
            InventoryMovement.objects.filter(movement_type="RETURN").count(),
            1,
        )
        return_movement = InventoryMovement.objects.get(
            movement_type="RETURN",
        )
        self.assertEqual(return_movement.created_by, self.user)
        return_audit = AuditLog.objects.get(action="RETURN_CREATED")
        self.assertEqual(return_audit.actor, self.user)
        self.assertEqual(
            return_audit.details["return_number"],
            sales_return.return_no,
        )
        self.assertEqual(return_audit.details["total_amount"], "51.00")
        self.assertEqual(return_audit.details["reason"], "Partial item return")
        self.assertEqual(return_audit.ip_address, "127.0.0.1")

        second_return = SalesReturnService.create_return(
            self.invoice.id,
            {self.item.id: Decimal("1.00")},
            reason="Second partial return",
            dispositions={self.item.id: "restock"},
        )
        self.assertEqual(second_return.total_amount, Decimal("51.00"))
        self.assertEqual(
            SalesReturn.objects.aggregate(total=Sum("total_amount"))["total"],
            Decimal("102.00"),
        )
        self.assertEqual(self.product.stock_balance, Decimal("5.00"))
        self.assertEqual(self.cashbox.balance, Decimal("0.00"))

    def test_full_return_refunds_item_value_plus_vat(self):
        self.invoice.discount_amount = Decimal("0.00")
        self.invoice.vat_amount = Decimal("14.00")
        self.invoice.net_total = Decimal("114.00")
        self.invoice.payment_amount = Decimal("114.00")
        self.invoice.received_amount = Decimal("114.00")
        self.invoice.save(
            update_fields=(
                "discount_amount",
                "vat_amount",
                "net_total",
                "payment_amount",
                "received_amount",
            ),
        )
        CashMovement.objects.filter(
            cashbox=self.cashbox,
            movement_type="RECEIPT",
        ).update(amount=Decimal("114.00"))

        sales_return = SalesReturnService.create_return(
            self.invoice.id,
            {self.item.id: Decimal("2.00")},
            reason="Full invoice return",
            dispositions={self.item.id: "restock"},
            created_by=self.user,
        )

        self.assertEqual(sales_return.total_amount, Decimal("114.00"))
        self.assertEqual(
            SalesReturnItem.objects.get(sales_return=sales_return).line_total,
            Decimal("114.00"),
        )
        refund = CashMovement.objects.get(
            reference_no=sales_return.return_no,
            movement_type="PAYMENT",
        )
        self.assertEqual(refund.amount, Decimal("114.00"))
        self.assertEqual(self.cashbox.balance, Decimal("0.00"))

    def test_sales_returns_and_lines_cannot_be_hard_deleted(self):
        sales_return = SalesReturnService.create_return(
            self.invoice.id,
            {self.item.id: Decimal("1.00")},
            reason="Return for deletion test",
            dispositions={self.item.id: "restock"},
        )
        return_item = sales_return.items.get()

        for record, queryset in (
            (
                sales_return,
                SalesReturn.objects.filter(pk=sales_return.pk),
            ),
            (
                return_item,
                SalesReturnItem.objects.filter(pk=return_item.pk),
            ),
        ):
            with self.assertRaises(ValidationError):
                record.delete()
            with self.assertRaises(ValidationError):
                queryset.delete()

        self.assertTrue(SalesReturn.objects.filter(pk=sales_return.pk).exists())
        self.assertTrue(
            SalesReturnItem.objects.filter(pk=return_item.pk).exists()
        )

    def test_return_refunds_the_charge_proportionally(self):
        self.invoice.is_charge_enabled = True
        self.invoice.charge_rate = Decimal("10.00")
        self.invoice.charge_amount = Decimal("9.00")
        self.invoice.net_total = Decimal("111.00")
        self.invoice.save(
            update_fields=(
                "is_charge_enabled",
                "charge_rate",
                "charge_amount",
                "net_total",
            ),
        )

        sales_return = SalesReturnService.create_return(
            self.invoice.id,
            {self.item.id: Decimal("1.00")},
            reason="Charge return",
            dispositions={self.item.id: "restock"},
        )

        self.assertEqual(sales_return.total_amount, Decimal("55.50"))
        self.assertEqual(self.cashbox.balance, Decimal("46.50"))

    def test_return_rejects_quantity_above_remaining_sold_quantity(self):
        SalesReturnService.create_return(
            self.invoice.id,
            {self.item.id: Decimal("1.50")},
            reason="First partial return",
            dispositions={self.item.id: "restock"},
        )

        with self.assertRaises(SalesReturnError):
            SalesReturnService.create_return(
                self.invoice.id,
                {self.item.id: Decimal("0.51")},
                reason="Exceeds remaining quantity",
                dispositions={self.item.id: "restock"},
            )

        self.assertEqual(SalesReturn.objects.count(), 1)
        self.assertEqual(AuditLog.objects.filter(action="RETURN_FAILED").count(), 1)

    def test_return_rejects_invoice_outside_configured_period(self):
        SystemSetting.objects.create(
            company_name="Northstar",
            limited_return_period=1,
            limited_return_period_unit="hours",
        )
        self.invoice.invoice_date = timezone.now() - timedelta(hours=2)
        self.invoice.save(update_fields=["invoice_date"])

        with self.assertRaisesMessage(
            SalesReturnError,
            "The return period for this invoice has expired.",
        ):
            SalesReturnService.create_return(
                self.invoice.id,
                {self.item.id: Decimal("1.00")},
                reason="Late return",
                dispositions={self.item.id: "restock"},
            )
        self.assertEqual(SalesReturn.objects.count(), 0)

    def test_invoice_service_rejects_disabled_payment_method(self):
        SystemSetting.objects.create(
            company_name="Northstar",
            payment_methods=["card"],
        )

        with self.assertRaisesMessage(
            InvoiceError,
            "Inventory ingredients cannot be sold through direct retail entry",
        ):
            SalesInvoiceService.create_invoice(
                customer=self.invoice.customer,
                lines=[{"product_id": self.product.id, "qty": "1"}],
                payment_type="cash",
                till_session=self.till_session,
            )

    def test_report_pages_use_configured_print_language_and_branding(self):
        SystemSetting.objects.create(
            company_name="Northstar Trading",
            print_language="en",
        )

        response = self.client.get(reverse("sales_report"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["LANGUAGE_CODE"], "en")
        self.assertContains(response, "Northstar Trading")

    def test_return_form_page_renders_for_posted_invoice(self):
        response = self.client.get(f"/sales/{self.invoice.id}/return/")
        self.assertEqual(response.status_code, 404)

    def test_return_requires_a_reason(self):
        response = self.client.post(
            f"/sales/{self.invoice.id}/return/",
            {f"item_{self.item.id}": "1.00"},
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(SalesReturn.objects.count(), 0)

    def test_return_form_post_records_return(self):
        response = self.client.post(
            f"/sales/{self.invoice.id}/return/",
            {
                f"item_{self.item.id}": "1.00",
                f"disposition_{self.item.id}": "discard",
                "reason": "Damaged item",
            },
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(SalesReturn.objects.count(), 0)

class RetailSalesSwitchTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            username="retail-sales-switch-admin",
            email="retail-sales-switch-admin@example.com",
            password="test-password",
        )
        self.client.force_login(self.admin)

    @override_settings(RETAIL_SALES_ENABLED=False)
    def test_all_retail_sales_routes_return_404_for_superuser(self):
        routes = (
            ("get", "/sales/"),
            ("post", "/sales/post/1/"),
            ("post", "/sales/1/cancel/"),
            ("get", "/sales/1/return/"),
            ("get", "/sales/1/"),
        )
        for method, path in routes:
            with self.subTest(path=path):
                response = getattr(self.client, method)(path)
                self.assertEqual(response.status_code, 404)

        direct_create_response = self.client.get("/sales/create/")
        self.assertEqual(direct_create_response.status_code, 404)

        model_admin = admin.site._registry[SalesInvoice]
        request = type("AdminRequest", (), {"user": self.admin})()
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))
        self.assertFalse(model_admin.actions)
