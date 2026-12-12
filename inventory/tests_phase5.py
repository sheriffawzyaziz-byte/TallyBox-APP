from decimal import Decimal
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.utils import timezone
from django.urls import reverse

from accounts.models import Permission, Role, RolePermission, UserRole
from core.models import SystemSetting
from inventory.models import InventoryMovement, StocktakeSession
from inventory.opening_balances import OpeningBalanceService
from inventory.services import InventoryService
from inventory.stocktake import StocktakeService
from products.models import Product
from tenancy.context import reset_active_branch, set_active_branch
from tenancy.models import Branch, Company


class StocktakePhase5Tests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Phase 5 Stocktake Company",
            slug="phase-5-stocktake-company",
        )
        self.branch_a = Branch.objects.create(
            company=self.company,
            code="A",
            name="Branch A",
        )
        self.branch_b = Branch.objects.create(
            company=self.company,
            code="B",
            name="Branch B",
        )
        self.token = set_active_branch(self.branch_a)
        self.addCleanup(reset_active_branch, self.token)
        self.actor = get_user_model().objects.create_user(
            username="stocktake-counter",
            password="test-password",
        )
        self.accountant = get_user_model().objects.create_user(
            username="stocktake-accountant",
            password="test-password",
        )
        accountant_role = Role.objects.create(
            company=self.company,
            code="accountant",
            name_ar="Accountant",
        )
        permission, _ = Permission.objects.get_or_create(
            code="inventory.approve_stocktake",
            defaults={
                "name_ar": "اعتماد الجرد",
                "module_name": "Inventory Authorities",
            },
        )
        RolePermission.objects.create(
            role=accountant_role,
            permission=permission,
        )
        UserRole.objects.create(
            user=self.accountant,
            role=accountant_role,
            branch=self.branch_a,
        )
        counter_role = Role.objects.create(
            company=self.company,
            code="stocktake-counter",
            name_ar="Stocktake counter",
        )
        counter_permission, _ = Permission.objects.get_or_create(
            code="inventory.count_stocktakes",
            defaults={
                "name_ar": "عد الجرد",
                "module_name": "Inventory Authorities",
            },
        )
        RolePermission.objects.create(
            role=counter_role,
            permission=counter_permission,
        )
        UserRole.objects.create(
            user=self.actor,
            role=counter_role,
            branch=self.branch_a,
        )
        self.product = Product.objects.create(
            company=self.company,
            product_code="STOCKTAKE-1",
            name="Stocktake Flour",
            is_stock_item=True,
        )
        self.menu_product = Product.objects.create(
            company=self.company,
            product_code="STOCKTAKE-MENU",
            name="Stocktake Menu Item",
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
        SystemSetting.objects.create(
            company=self.company,
            company_name=self.company.name,
            inventory_enabled=True,
        )

    def test_session_creation_captures_expected_snapshot(self):
        session = StocktakeService.create(
            branch=self.branch_a,
            created_by=self.actor,
            product_ids=[self.product.pk],
        )
        item = session.items.get()

        InventoryService.add_stock(
            product=self.product,
            branch=self.branch_a,
            qty=Decimal("3"),
            movement_type="ADJUSTMENT",
            created_by=self.actor,
        )
        item.refresh_from_db()
        self.assertEqual(item.expected_quantity, Decimal("10"))

    def test_counting_changes_no_movement_or_valuation(self):
        session = StocktakeService.create(
            branch=self.branch_a,
            created_by=self.actor,
            product_ids=[self.product.pk],
        )
        before = InventoryMovement.objects.filter(branch=self.branch_a).count()

        item = StocktakeService.count_item(
            session_id=session.pk,
            product_id=self.product.pk,
            counted_quantity=Decimal("10"),
        )

        self.assertEqual(item.variance, Decimal("0"))
        self.assertEqual(
            InventoryMovement.objects.filter(branch=self.branch_a).count(),
            before,
        )

    def test_zero_variance_posts_no_movement(self):
        session = StocktakeService.create(
            branch=self.branch_a,
            created_by=self.actor,
            product_ids=[self.product.pk],
        )
        StocktakeService.count_item(
            session_id=session.pk,
            product_id=self.product.pk,
            counted_quantity=Decimal("10"),
        )
        before = InventoryMovement.objects.filter(branch=self.branch_a).count()

        posted = StocktakeService.approve(
            session_id=session.pk,
            approver=self.accountant,
            reason="Count matched",
        )

        self.assertEqual(posted.status, StocktakeSession.Status.POSTED)
        self.assertEqual(
            InventoryMovement.objects.filter(branch=self.branch_a).count(),
            before,
        )

    def test_nonzero_variance_requires_accountant_approval_and_posts_adjustment(self):
        session = StocktakeService.create(
            branch=self.branch_a,
            created_by=self.actor,
            product_ids=[self.product.pk],
        )
        StocktakeService.count_item(
            session_id=session.pk,
            product_id=self.product.pk,
            counted_quantity=Decimal("12"),
        )

        with self.assertRaises(PermissionDenied):
            StocktakeService.approve(
                session_id=session.pk,
                approver=self.actor,
                reason="Unauthorized",
            )

        posted = StocktakeService.approve(
            session_id=session.pk,
            approver=self.accountant,
            reason="Verified positive variance",
        )
        adjustment = InventoryMovement.objects.get(
            branch=self.branch_a,
            movement_type="ADJUSTMENT",
            stocktake_item__session=posted,
        )
        self.assertEqual(adjustment.qty_in, Decimal("2"))
        self.assertEqual(adjustment.qty_out, Decimal("0"))
        self.assertEqual(adjustment.unit_cost, Decimal("4"))

    def test_reapproval_and_negative_variance_are_blocked(self):
        session = StocktakeService.create(
            branch=self.branch_a,
            created_by=self.actor,
            product_ids=[self.product.pk],
        )
        StocktakeService.count_item(
            session_id=session.pk,
            product_id=self.product.pk,
            counted_quantity=Decimal("12"),
        )
        StocktakeService.approve(
            session_id=session.pk,
            approver=self.accountant,
            reason="Approved",
        )
        with self.assertRaises(ValidationError):
            StocktakeService.approve(
                session_id=session.pk,
                approver=self.accountant,
                reason="Duplicate",
            )

        negative = StocktakeService.create(
            branch=self.branch_a,
            created_by=self.actor,
            product_ids=[self.product.pk],
        )
        InventoryService.remove_stock(
            product=self.product,
            branch=self.branch_a,
            qty=Decimal("11"),
            movement_type="SALE",
            created_by=self.actor,
        )
        StocktakeService.count_item(
            session_id=negative.pk,
            product_id=self.product.pk,
            counted_quantity=Decimal("0"),
        )
        with self.assertRaises(ValueError):
            StocktakeService.approve(
                session_id=negative.pk,
                approver=self.accountant,
                reason="Negative variance",
            )

    def test_partial_count_duplicate_open_and_stale_guard(self):
        session = StocktakeService.create(
            branch=self.branch_a,
            created_by=self.actor,
            product_ids=[self.product.pk],
        )
        with self.assertRaises(ValidationError):
            StocktakeService.create(
                branch=self.branch_a,
                created_by=self.actor,
                product_ids=[self.product.pk],
            )

        second = StocktakeService.count_item(
            session_id=session.pk,
            product_id=self.product.pk,
            counted_quantity=None,
        )
        self.assertIsNone(second.variance)
        StocktakeService.close(session_id=session.pk, closed_by=self.actor)

        stale = StocktakeService.create(
            branch=self.branch_a,
            created_by=self.actor,
            product_ids=[self.product.pk],
        )
        StocktakeService.count_item(
            session_id=stale.pk,
            product_id=self.product.pk,
            counted_quantity=Decimal("10"),
        )
        StocktakeSession.objects.filter(pk=stale.pk).update(
            created_at=timezone.now() - timedelta(hours=25),
        )
        stale.refresh_from_db()
        with self.assertRaises(ValidationError):
            StocktakeService.approve(
                session_id=stale.pk,
                approver=self.accountant,
                reason="Too old",
            )

    def test_menu_item_rejected_and_branch_isolated(self):
        with self.assertRaises(ValidationError):
            StocktakeService.create(
                branch=self.branch_a,
                created_by=self.actor,
                product_ids=[self.menu_product.pk],
            )

        session = StocktakeService.create(
            branch=self.branch_a,
            created_by=self.actor,
            product_ids=[self.product.pk],
        )
        item = session.items.get()
        self.assertEqual(item.branch_id, self.branch_a.pk)

    def test_old_spot_check_is_rerouted_to_stocktake_flow(self):
        self.client.force_login(self.actor)
        session = self.client.get(reverse("inventory_spot_check"))
        self.assertRedirects(
            session,
            reverse("stocktake_list"),
            fetch_redirect_response=False,
        )
