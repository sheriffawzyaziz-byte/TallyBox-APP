from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Permission, Role, RolePermission, UserRole
from core.models import SystemSetting
from finance.models import CashBox, CashMovement
from inventory.models import InventoryMovement
from parties.models import Party
from products.models import Category, Product
from purchases.models import PurchaseInvoice, PurchaseItem, PurchaseOrder
from purchases.services import PurchasePostingService, ReceivingService
from restaurant.models import RestaurantMenuItem
from tenancy.context import reset_active_branch, set_active_branch
from tenancy.models import Branch, BranchMembership, Company


class PurchasePostingSafetyTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Purchase Test Company",
            slug="purchase-test-company",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="MAIN",
            name="Main Branch",
        )
        branch_token = set_active_branch(self.branch)
        self.addCleanup(reset_active_branch, branch_token)

        CashBox.objects.create(
            branch=self.branch,
            name="Main cash box",
        )
        SystemSetting.objects.create(
            company=self.company,
            company_name=self.company.name,
            inventory_enabled=True,
        )
        self.supplier = Party.objects.create(
            company=self.company,
            party_type="SUPPLIER",
            name="Test supplier",
        )
        category = Category.objects.create(
            company=self.company,
            name_ar="Test category",
        )
        self.product = Product.objects.create(
            company=self.company,
            category=category,
            product_code="PURCHASE-1",
            name="Test product",
            purchase_price=Decimal("3.00"),
        )
        self.invoice = PurchaseInvoice.objects.create(
            branch=self.branch,
            invoice_no="PURCHASE-TEST-1",
            supplier=self.supplier,
            invoice_total=Decimal("12.00"),
        )
        PurchaseItem.objects.create(
            branch=self.branch,
            invoice=self.invoice,
            product=self.product,
            qty=Decimal("4.00"),
            unit_price=Decimal("3.00"),
            line_total=Decimal("12.00"),
        )

        User = get_user_model()
        self.poster = User.objects.create_user(
            username="purchase-poster",
            password="test-password",
        )
        role = Role.objects.create(
            company=self.company,
            code="purchase-poster",
            name_ar="Purchase poster",
        )
        for code in (
            "inventory.create_purchases",
            "inventory.post_purchases",
        ):
            permission, _ = Permission.objects.get_or_create(
                code=code,
                defaults={
                    "name_ar": code,
                    "module_name": "Inventory",
                },
            )
            RolePermission.objects.create(role=role, permission=permission)
        UserRole.objects.create(
            user=self.poster,
            role=role,
            branch=self.branch,
        )

    def post_url(self):
        return reverse("purchase_post", args=(self.invoice.pk,))

    def test_get_does_not_post_purchase(self):
        self.client.force_login(self.poster)

        response = self.client.get(self.post_url())

        self.assertEqual(response.status_code, 405)
        self.invoice.refresh_from_db()
        self.assertFalse(self.invoice.is_posted)
        self.assertFalse(InventoryMovement.objects.exists())
        self.assertFalse(CashMovement.objects.exists())

    def test_purchase_details_uses_csrf_protected_post_form(self):
        self.client.force_login(self.poster)

        response = self.client.get(
            reverse("purchase_details", args=(self.invoice.pk,))
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'method="post"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, self.post_url())
        self.assertContains(response, "Supplier")
        self.assertContains(response, "Status")
        self.assertContains(response, "Post Invoice")
        self.assertContains(response, "Item")
        self.assertNotContains(response, "المورد")

    def test_purchase_actions_render_in_arabic(self):
        self.client.force_login(self.poster)

        details = self.client.get(
            reverse("purchase_details", args=(self.invoice.pk,)),
            HTTP_ACCEPT_LANGUAGE="ar",
        )
        self.assertContains(details, "فاتورة مشتريات")
        self.assertContains(details, "ترحيل الفاتورة")

        create = self.client.get(
            reverse("purchase_create"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )
        self.assertContains(create, "فاتورة مشتريات جديدة")
        self.assertContains(create, "حفظ الفاتورة")

        listing = self.client.get(
            reverse("purchases"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )
        self.assertContains(listing, "فواتير المشتريات")
        self.assertContains(listing, "فاتورة مشتريات جديدة")

    def test_purchase_create_form_labels_are_english(self):
        from purchases.forms import PurchaseInvoiceForm, PurchaseItemForm

        self.assertEqual(
            PurchaseInvoiceForm().fields["invoice_no"].label,
            "Invoice Number",
        )
        self.assertEqual(
            PurchaseInvoiceForm().fields["supplier"].label,
            "Supplier",
        )
        self.assertEqual(
            PurchaseItemForm().fields["qty"].label,
            "Quantity",
        )

    def test_purchase_item_form_only_offers_raw_material_products(self):
        from purchases.forms import PurchaseItemForm

        menu_product = Product.objects.create(
            company=self.company,
            category=self.product.category,
            product_code="PURCHASE-MENU",
            name="Menu product",
            is_stock_item=False,
        )
        RestaurantMenuItem.objects.create(
            company=self.company,
            product=menu_product,
            category=self.product.category,
        )
        form = PurchaseItemForm()
        queryset = form.fields["product"].queryset

        self.assertIn(self.product, queryset)
        self.assertNotIn(menu_product, queryset)

    def test_purchase_details_shows_cashbox_used_for_payment(self):
        self.client.force_login(self.poster)
        details_url = reverse(
            "purchase_details",
            args=(self.invoice.pk,),
        )

        response = self.client.get(details_url)

        self.assertContains(response, "Paid from:")
        self.assertContains(response, "Main cash box")

        self.client.post(self.post_url())

        response = self.client.get(details_url)

        self.assertContains(response, "Paid from:")
        self.assertContains(response, "Main cash box")

    def test_purchase_details_without_default_cashbox_shows_not_recorded(self):
        self.client.force_login(self.poster)
        details_url = reverse(
            "purchase_details",
            args=(self.invoice.pk,),
        )
        CashBox.objects.all().delete()

        with patch(
            "purchases.views.CashService.get_default_cashbox",
            return_value=None,
        ):
            response = self.client.get(details_url)
        self.assertContains(response, "Not recorded")

        with patch(
            "purchases.views.CashService.get_default_cashbox",
            side_effect=CashBox.DoesNotExist,
        ):
            response = self.client.get(details_url)
        self.assertContains(response, "Not recorded")

    def test_post_invoice_records_payment_but_requires_separate_receipt(self):
        self.client.force_login(self.poster)

        response = self.client.post(self.post_url())

        self.assertRedirects(
            response,
            reverse("purchase_details", args=(self.invoice.pk,)),
        )
        self.invoice.refresh_from_db()
        self.assertTrue(self.invoice.is_posted)
        self.assertFalse(
            InventoryMovement.objects.filter(
                product=self.product,
                movement_type="PURCHASE",
            ).exists()
        )
        self.assertFalse(self.invoice.receiving_documents.exists())
        self.assertEqual(
            CashMovement.objects.filter(
                reference_no=self.invoice.invoice_no,
                movement_type="PAYMENT",
            ).count(),
            1,
        )

    def test_carton_purchase_adds_pack_units_to_stock_balance(self):
        self.product.is_stock_item = True
        self.product.stock_unit = "each"
        self.product.purchase_unit = "carton"
        self.product.purchase_to_stock_factor = Decimal("12")
        self.product.save(update_fields=(
            "is_stock_item",
            "stock_unit",
            "purchase_unit",
            "purchase_to_stock_factor",
        ))
        item = self.invoice.items.get()
        item.purchase_unit = "carton"
        item.purchase_to_stock_factor = Decimal("12")
        item.save(update_fields=("purchase_unit", "purchase_to_stock_factor"))

        item = self.invoice.items.get()
        ReceivingService.create_and_post(
            supplier=self.supplier,
            branch=self.branch,
            receiving_date=timezone.now(),
            receiving_user=self.poster,
            purchase_invoice=self.invoice,
            items=[{
                "product": item.product,
                "quantity_in": item.qty,
                "unit_cost": item.unit_price,
                "unit_of_measure": item.purchase_unit,
                "purchase_to_stock_factor": item.purchase_to_stock_factor,
            }],
        )

        movement = InventoryMovement.objects.get(
            product=self.product,
            movement_type="PURCHASE",
        )
        self.assertEqual(movement.qty_in, Decimal("48.00"))
        self.assertEqual(self.product.stock_balance, Decimal("48.00"))

    def test_double_post_is_idempotent_and_shows_message(self):
        self.client.force_login(self.poster)

        first_response = self.client.post(self.post_url(), follow=True)
        self.assertContains(
            first_response,
            "Purchase invoice posted successfully.",
        )

        second_response = self.client.post(self.post_url(), follow=True)

        self.assertContains(
            second_response,
            "This purchase invoice has already been posted.",
        )
        self.assertFalse(
            InventoryMovement.objects.filter(
                product=self.product,
                movement_type="PURCHASE",
            ).exists()
        )
        self.assertEqual(
            CashMovement.objects.filter(
                reference_no=self.invoice.invoice_no,
                movement_type="PAYMENT",
            ).count(),
            1,
        )

    def test_payment_failure_rolls_back_invoice_posting(self):
        with patch(
            "purchases.services.CashService.payment",
            side_effect=RuntimeError("cash service unavailable"),
        ):
            with self.assertRaisesMessage(
                RuntimeError,
                "cash service unavailable",
            ):
                PurchasePostingService.post_invoice(
                    self.invoice.pk,
                    actor=self.poster,
                )

        self.invoice.refresh_from_db()
        self.assertFalse(self.invoice.is_posted)
        self.assertFalse(InventoryMovement.objects.exists())
        self.assertFalse(CashMovement.objects.exists())

    def test_posting_permission_remains_enforced(self):
        unauthorized = get_user_model().objects.create_user(
            username="purchase-no-permission",
            password="test-password",
        )
        self.client.force_login(unauthorized)

        response = self.client.post(self.post_url())

        self.assertEqual(response.status_code, 403)
        self.invoice.refresh_from_db()
        self.assertFalse(self.invoice.is_posted)
        self.assertFalse(InventoryMovement.objects.exists())
        self.assertFalse(CashMovement.objects.exists())

    def test_receiving_pages_render_with_english_and_arabic_labels(self):
        self.client.force_login(self.poster)

        english = self.client.get(reverse("receiving_create"))
        arabic = self.client.get(
            reverse("receiving_create"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(english.status_code, 200)
        self.assertContains(english, "Record actual receipt")
        self.assertContains(english, "Post receipt")
        self.assertEqual(arabic.status_code, 200)
        self.assertContains(arabic, "تسجيل الاستلام الفعلي")
        self.assertContains(arabic, "ترحيل الاستلام")

    def test_receipt_post_endpoint_creates_auditable_purchase_movement(self):
        self.client.force_login(self.poster)

        response = self.client.post(
            reverse("receiving_create"),
            {
                "supplier": self.supplier.pk,
                "purchase_order": "",
                "receiving_date": "2026-11-27T13:00",
                "notes": "Manual receiving test",
                "items-TOTAL_FORMS": "1",
                "items-INITIAL_FORMS": "0",
                "items-MIN_NUM_FORMS": "1",
                "items-MAX_NUM_FORMS": "1000",
                "items-0-product": self.product.pk,
                "items-0-quantity_in": "2.5",
                "items-0-unit_cost": "3.25",
                "items-0-unit_of_measure": "each",
                "items-0-purchase_to_stock_factor": "1",
            },
        )

        self.assertEqual(response.status_code, 302)
        movement = InventoryMovement.objects.get(
            movement_type="PURCHASE",
            product=self.product,
        )
        self.assertEqual(movement.qty_in, Decimal("2.500000"))
        self.assertEqual(movement.unit_cost, Decimal("3.250000"))
        self.assertEqual(movement.created_by, self.poster)
        self.assertIsNotNone(movement.receiving_document_item_id)

    def test_purchase_order_create_endpoint_keeps_order_draft_without_stock(self):
        self.client.force_login(self.poster)

        response = self.client.post(
            reverse("purchase_order_create"),
            {
                "supplier": self.supplier.pk,
                "due_date": "2026-12-01",
                "notes": "Awaiting delivery",
                "items-TOTAL_FORMS": "1",
                "items-INITIAL_FORMS": "0",
                "items-MIN_NUM_FORMS": "1",
                "items-MAX_NUM_FORMS": "1000",
                "items-0-product": self.product.pk,
                "items-0-qty": "4",
                "items-0-unit_price": "3.50",
                "items-0-purchase_unit": "each",
                "items-0-purchase_to_stock_factor": "1",
            },
        )

        self.assertEqual(response.status_code, 302)
        order = PurchaseOrder.objects.get()
        self.assertEqual(order.status, PurchaseOrder.Status.DRAFT)
        self.assertEqual(order.items.get().total, Decimal("14.00"))
        self.assertFalse(InventoryMovement.objects.exists())

    def test_receipt_posting_permission_remains_enforced(self):
        unauthorized = get_user_model().objects.create_user(
            username="receipt-no-permission",
            password="test-password",
        )
        self.client.force_login(unauthorized)

        response = self.client.post(reverse("receiving_create"), {})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(InventoryMovement.objects.exists())
