from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TransactionTestCase
from django.utils import timezone

from core.models import SystemSetting
from finance.models import CashBox, TillSession
from products.models import Category, MajorCategory, Product
from tenancy.context import reset_active_branch, set_active_branch
from tenancy.models import Branch, Company

from restaurant.models import (
    AuditLog,
    RestaurantMenuItem,
    RestaurantOrder,
    RestaurantTable,
)
from restaurant.services import RestaurantOrderService, RestaurantServiceError


class TillGatedOrderServiceTests(TransactionTestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Cashier Cycle Restaurant",
            slug="cashier-cycle-restaurant",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="MAIN",
            name="Main Branch",
        )
        self.branch_token = set_active_branch(self.branch)
        major_category = MajorCategory.objects.create(
            company=self.company,
            name="Food",
        )
        category = Category.objects.create(
            company=self.company,
            name_ar="Main dishes",
            major_category=major_category,
        )
        product = Product.objects.create(
            company=self.company,
            product_code="CYCLE-ITEM",
            name="Sample dish",
            category=category,
            selling_price=Decimal("120.00"),
            is_stock_item=False,
        )
        self.menu_item = RestaurantMenuItem.objects.create(
            company=self.company,
            product=product,
            category=category,
        )
        self.table = RestaurantTable.objects.create(
            branch=self.branch,
            name="Table 1",
        )
        self.cashbox = CashBox.objects.create(
            branch=self.branch,
            name="Main cash box",
        )
        SystemSetting.objects.create(
            company=self.company,
            company_name=self.company.name,
            payment_methods=["cash"],
            default_vat_enabled=False,
        )
        self.cashier = get_user_model().objects.create_user(
            username="cycle-cashier",
            password="test-password",
        )

    def tearDown(self):
        reset_active_branch(self.branch_token)

    def _create_order(self):
        return RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.DINE_IN,
            table_id=self.table.pk,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
            created_by=self.cashier,
        )

    def _open_till(self):
        return TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=timezone.localdate(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=self.cashier,
            opening_amount=Decimal("20.00"),
        )

    def test_order_without_an_open_till_is_rejected_and_audited(self):
        with self.assertRaisesMessage(
            RestaurantServiceError,
            "No open till. Open a new till first.",
        ):
            self._create_order()

        self.assertTrue(
            AuditLog.objects.filter(
                action="SALE_REJECTED_NO_OPEN_TILL",
                actor=self.cashier,
                branch=self.branch,
            ).exists()
        )

    def test_order_and_payment_are_linked_to_the_open_till(self):
        till = self._open_till()

        order = self._create_order()
        self.assertEqual(order.till_session, till)
        RestaurantOrderService.send_to_kitchen(order.pk)
        payment, _ = RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "120.00"}],
            recorded_by=self.cashier,
        )

        self.assertEqual(payment.till_session, till)
        self.assertEqual(
            till.cash_movements.get().till_session_id,
            till.pk,
        )

    def test_payment_without_an_open_till_is_rejected_and_audited(self):
        till = self._open_till()
        order = self._create_order()
        RestaurantOrderService.send_to_kitchen(order.pk)
        till.status = "CLOSED"
        till.save(update_fields=("status",))

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "No open till. Open a new till first.",
        ):
            RestaurantOrderService.record_payment(
                order.pk,
                [{"payment_type": "cash", "amount": "120.00"}],
                recorded_by=self.cashier,
            )

        self.assertTrue(
            AuditLog.objects.filter(
                action="PAYMENT_REJECTED_NO_OPEN_TILL",
                actor=self.cashier,
                entity_id=order.pk,
            ).exists()
        )
