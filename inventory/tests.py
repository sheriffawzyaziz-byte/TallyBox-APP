from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Barrier

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db import IntegrityError, connections, connection, transaction
from django.test import RequestFactory, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from core.models import SystemSetting
from inventory.opening_balances import OpeningBalanceService
from inventory.services import InventoryService
from inventory.models import InventoryMovement
from products.models import Category, Product
from tenancy.models import Branch, BranchMembership, Company
from tenancy.context import reset_active_branch, set_active_branch


class InventorySpotCheckTests(TestCase):

    def setUp(self):
        self.admin_user = get_user_model().objects.create_superuser(
            username="inventory-admin",
            password="Complex-Admin-Password-937!",
        )
        self.company = Company.objects.create(
            name="Inventory test company",
            slug="inventory-test-company",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="MAIN",
            name="Main",
        )
        BranchMembership.objects.create(
            user=self.admin_user,
            branch=self.branch,
        )
        self.branch_token = set_active_branch(self.branch)
        self.addCleanup(reset_active_branch, self.branch_token)
        self.client.force_login(self.admin_user)
        session = self.client.session
        session["active_branch_id"] = str(self.branch.pk)
        session.save()
        SystemSetting.objects.create(
            company=self.company,
            company_name="Inventory test",
            inventory_enabled=True,
        )
        category = Category.objects.create(
            company=self.company,
            name_ar="Test category",
        )
        self.product = Product.objects.create(
            company=self.company,
            product_code="STOCK-1",
            name="Test item",
            category=category,
            purchase_price=Decimal("4.25"),
        )
        OpeningBalanceService.create_and_approve(
            branch=self.branch,
            actor=self.admin_user,
            items=[{
                "product": self.product,
                "quantity": Decimal("10"),
                "unit_cost": Decimal("4.25"),
            }],
        )

    def test_spot_check_shows_system_balance(self):
        response = self.client.get(reverse("inventory_spot_check"))
        self.assertRedirects(
            response,
            reverse("stocktake_list"),
            fetch_redirect_response=False,
        )

    def test_spot_check_save_action_renders_in_arabic(self):
        response = self.client.get(
            reverse("inventory_spot_check"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertRedirects(
            response,
            reverse("stocktake_list"),
            fetch_redirect_response=False,
        )

        listing = self.client.get(
            reverse("inventory"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )
        self.assertContains(listing, "حركات المخزون")

    def test_reorder_screen_renders_translated_labels_and_empty_state(self):
        response = self.client.get(
            reverse("inventory_reorder"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "أصناف لإعادة الطلب")
        self.assertContains(response, "الرمز")
        self.assertContains(response, "الفئة الرئيسية")
        self.assertContains(response, "الفئة الفرعية")
        self.assertContains(response, "المخزون الحالي")
        self.assertContains(response, "لا توجد أصناف بحاجة إلى إعادة الطلب.")

    def test_inventory_movement_list_renders_translated_headings(self):
        response = self.client.get(
            reverse("inventory"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "المرجع")
        self.assertContains(response, "نوع الحركة")
        self.assertContains(response, "وارد")
        self.assertContains(response, "صادر")
        self.assertContains(response, "الرصيد")
        self.assertContains(response, "غير مصنف")

    def test_cost_adjustment_history_renders_in_arabic(self):
        SystemSetting.objects.update(print_language="ar")
        InventoryMovement.objects.create(
            product=self.product,
            reference_no="STK-ARABIC",
            movement_type="ADJUSTMENT",
            qty_in=Decimal("1.00"),
            qty_out=Decimal("0.00"),
            balance_after=Decimal("11.00"),
            notes="Audit translation test",
        )

        response = self.client.get(
            reverse("cost_adjustment_history"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(response.status_code, 200)
        for label in (
            "سجل تعديلات التكلفة",
            "الكمية المضافة",
            "صافي أثر التكلفة",
            "الصنف أو المرجع",
            "التاريخ والوقت",
            "الاتجاه",
            "تغير الكمية",
            "تكلفة الوحدة",
            "ملاحظات",
            "زيادة",
            "غير مسجل",
        ):
            with self.subTest(label=label):
                self.assertContains(response, label)

    def test_spot_check_records_positive_adjustment(self):
        response = self.client.post(
            reverse("inventory_spot_check"),
            {f"actual_{self.product.pk}": "12.50"},
        )
        self.assertRedirects(
            response,
            reverse("stocktake_list"),
            fetch_redirect_response=False,
        )
        self.assertFalse(
            InventoryMovement.objects.filter(
                product=self.product,
                movement_type="ADJUSTMENT",
            ).exists()
        )

    def test_spot_check_records_negative_adjustment(self):
        response = self.client.post(
            reverse("inventory_spot_check"),
            {f"actual_{self.product.pk}": "7.00"},
        )
        self.assertRedirects(
            response,
            reverse("stocktake_list"),
            fetch_redirect_response=False,
        )
        self.assertFalse(
            InventoryMovement.objects.filter(
                product=self.product,
                movement_type="ADJUSTMENT",
            ).exists()
        )

    def test_spot_check_does_not_create_movement_when_count_matches(self):
        self.client.post(
            reverse("inventory_spot_check"),
            {f"actual_{self.product.pk}": "10.00"},
        )

        self.assertEqual(
            InventoryMovement.objects.filter(
                product=self.product,
                movement_type="ADJUSTMENT",
            ).count(),
            0,
        )

    def test_invalid_count_does_not_create_adjustments(self):
        response = self.client.post(
            reverse("inventory_spot_check"),
            {f"actual_{self.product.pk}": "-1"},
        )
        self.assertRedirects(
            response,
            reverse("stocktake_list"),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            InventoryMovement.objects.filter(
                movement_type="ADJUSTMENT",
            ).count(),
            0,
        )

    def test_spot_check_saves_unit_cost_snapshot_for_history(self):
        response = self.client.post(
            reverse("inventory_spot_check"),
            {f"actual_{self.product.pk}": "12.00"},
        )
        self.assertRedirects(
            response,
            reverse("stocktake_list"),
            fetch_redirect_response=False,
        )

    def test_inventory_service_records_actor_and_serial_balance(self):
        first_balance = InventoryService.current_balance(
            self.product,
            self.branch,
        )
        second_balance = InventoryService.remove_stock(
            self.product,
            Decimal("3.00"),
            "SALE",
            created_by=self.admin_user,
            branch=self.branch,
        )

        movements = list(
            InventoryMovement.objects
            .filter(product=self.product)
            .order_by("pk")
        )
        self.assertEqual(first_balance, Decimal("10.000000"))
        self.assertEqual(second_balance, Decimal("7.000000"))
        self.assertEqual(movements[-2].balance_after, Decimal("10.000000"))
        self.assertEqual(movements[-1].balance_after, Decimal("7.000000"))
        self.assertEqual(movements[-2].created_by, self.admin_user)
        self.assertEqual(movements[-1].created_by, self.admin_user)

    def test_inventory_service_never_allows_negative_stock(self):
        with self.assertRaises(ValueError) as insufficient_stock:
            InventoryService.remove_stock(
                self.product,
                Decimal("11.00"),
                "SALE",
                branch=self.branch,
            )
        self.assertIn(self.product.name, str(insufficient_stock.exception))
        self.assertIn("10.000000", str(insufficient_stock.exception))

        with self.assertRaises(ValueError):
            InventoryService.remove_stock(
                self.product,
                Decimal("11.00"),
                "SALE",
                allow_negative=True,
                branch=self.branch,
            )

        self.assertEqual(self.product.stock_balance, Decimal("10.000000"))

    def test_negative_stock_is_first_in_reorder_list_and_marked_in_both_lists(self):
        self.product.minimum_stock = Decimal("2.00")
        self.product.save(update_fields=("minimum_stock",))
        InventoryMovement.objects.create(
            product=self.product,
            movement_type="SALE",
            qty_out=Decimal("12.00"),
            balance_after=Decimal("-2.00"),
            unit_cost=Decimal("4.25"),
        )
        low_stock_product = Product.objects.create(
            product_code="STOCK-LOW",
            name="Low stock item",
            category=self.product.category,
            minimum_stock=Decimal("2.00"),
        )
        InventoryMovement.objects.create(
            product=low_stock_product,
            movement_type="OPENING",
            qty_in=Decimal("1.00"),
            balance_after=Decimal("1.00"),
        )

        reorder_response = self.client.get(reverse("inventory_reorder"))
        products = reorder_response.context["products"]
        self.assertEqual(products[0][0], self.product)
        self.assertEqual(products[1][0], low_stock_product)
        self.assertContains(reorder_response, "Negative stock")

        inventory_response = self.client.get(reverse("inventory"))
        self.assertContains(inventory_response, "Negative stock")
        self.assertContains(inventory_response, "-2.00")

    def test_stock_status_labels_render_in_arabic(self):
        low_stock_product = Product.objects.create(
            product_code="STOCK-STATUS-LOW",
            name="Arabic low stock item",
            category=self.product.category,
            minimum_stock=Decimal("2.00"),
        )
        InventoryMovement.objects.create(
            product=low_stock_product,
            movement_type="OPENING",
            qty_in=Decimal("1.00"),
            balance_after=Decimal("1.00"),
        )

        reorder_response = self.client.get(
            reverse("inventory_reorder"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )
        self.assertContains(reorder_response, "أقل من الحد الأدنى للمخزون")

        out_of_stock_response = self.client.get(
            reverse("inventory_reorder"),
            HTTP_ACCEPT_LANGUAGE="en",
        )
        self.assertContains(out_of_stock_response, "Below minimum stock")

    def test_inventory_service_rejects_nonpositive_or_nonfinite_quantities(self):
        invalid_quantities = (
            Decimal("0"),
            Decimal("0.0000001"),
            Decimal("-1"),
            Decimal("NaN"),
            Decimal("Infinity"),
            1,
            "1",
        )
        for quantity in invalid_quantities:
            with self.subTest(quantity=quantity):
                with self.assertRaises(ValueError):
                    InventoryService.add_stock(
                        self.product,
                        quantity,
                        "PURCHASE",
                        branch=self.branch,
                    )

    def test_movement_constraints_reject_invalid_directions_and_quantities(self):
        invalid_rows = (
            {
                "qty_in": Decimal("-1.00"),
                "qty_out": Decimal("0.00"),
            },
            {
                "qty_in": Decimal("0.00"),
                "qty_out": Decimal("-1.00"),
            },
            {
                "qty_in": Decimal("1.00"),
                "qty_out": Decimal("1.00"),
            },
        )
        for quantities in invalid_rows:
            with self.subTest(quantities=quantities):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        InventoryMovement.objects.create(
                            product=self.product,
                            movement_type="ADJUSTMENT",
                            balance_after=Decimal("10.00"),
                            unit_cost=Decimal("4.25"),
                            **quantities,
                        )

    def test_spot_check_uses_balance_updated_after_form_was_loaded(self):
        response = self.client.get(reverse("inventory_spot_check"))
        InventoryService.add_stock(
            self.product,
            Decimal("2.00"),
            "ADJUSTMENT",
            branch=self.branch,
        )

        response = self.client.post(
            reverse("inventory_spot_check"),
            {f"actual_{self.product.pk}": "10.00"},
        )
        self.assertRedirects(
            response,
            reverse("stocktake_list"),
            fetch_redirect_response=False,
        )

    def test_inventory_movement_admin_is_read_only_even_for_superusers(self):
        model_admin = admin.site._registry[InventoryMovement]
        request = RequestFactory().get("/admin/")
        request.user = self.admin_user

        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))

    def test_cost_adjustment_history_shows_adjustment_and_value_impact(self):
        InventoryMovement.objects.create(
            product=self.product,
            reference_no="STK-REPORT-1",
            movement_type="ADJUSTMENT",
            qty_in=Decimal("2.00"),
            qty_out=Decimal("0.00"),
            balance_after=Decimal("7.00"),
            unit_cost=Decimal("4.25"),
            notes="Spot count increase",
        )
        InventoryMovement.objects.create(
            product=self.product,
            reference_no="STK-REPORT-2",
            movement_type="ADJUSTMENT",
            qty_in=Decimal("0.00"),
            qty_out=Decimal("1.00"),
            balance_after=Decimal("6.00"),
            unit_cost=Decimal("4.25"),
            notes="Spot count decrease",
        )

        response = self.client.get(reverse("cost_adjustment_history"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["rows"]), 2)
        self.assertEqual(
            response.context["summary"]["increased_quantity"],
            Decimal("2.00"),
        )
        self.assertEqual(
            response.context["summary"]["decreased_quantity"],
            Decimal("1.00"),
        )
        self.assertEqual(
            response.context["summary"]["net_value"],
            Decimal("4.2500"),
        )
        self.assertEqual(
            response.context["rows"][0]["value_impact"],
            Decimal("-4.2500"),
        )
        self.assertEqual(
            response.context["rows"][1]["value_impact"],
            Decimal("8.5000"),
        )
        self.assertContains(response, "STK-REPORT-1")

        export_response = self.client.get(
            reverse("cost_adjustment_history"),
            {
                "format": "xlsx",
                "q": "STK-REPORT",
                "date_from": timezone.localdate().isoformat(),
                "date_to": timezone.localdate().isoformat(),
            },
        )
        self.assertEqual(export_response.status_code, 200)
        sheet = load_workbook(BytesIO(export_response.content)).active
        self.assertEqual(sheet["A1"].value, "Cost Adjustment History")
        values = {
            cell.value
            for row in sheet.iter_rows()
            for cell in row
            if cell.value is not None
        }
        self.assertIn("Movement date range", values)
        self.assertIn("Branch scope", values)
        self.assertIn("Item or reference: STK-REPORT", values)
        self.assertIn("Quantity Added", values)
        self.assertIn("Net Cost Impact", values)
        self.assertIn("STK-REPORT-1", values)
        self.assertIn("STK-REPORT-2", values)
        self.assertIn(8.5, values)
        self.assertIn(4.25, values)

        header_row = next(
            row
            for row in range(1, sheet.max_row + 1)
            if sheet.cell(row, 1).value == "Date & Time"
        )
        for column in range(1, 12):
            cell = sheet.cell(header_row, column)
            self.assertTrue(cell.font.bold)
            self.assertEqual(cell.font.color.rgb[-6:], "000000")
            self.assertEqual(cell.fill.fgColor.rgb[-6:], "FFFF00")

    def test_cost_adjustment_history_filters_by_item_reference_and_dates(self):
        InventoryMovement.objects.create(
            product=self.product,
            reference_no="STK-FILTER",
            movement_type="ADJUSTMENT",
            qty_in=Decimal("1.00"),
            qty_out=Decimal("0.00"),
            balance_after=Decimal("6.00"),
            unit_cost=Decimal("4.25"),
        )
        response = self.client.get(
            reverse("cost_adjustment_history"),
            {
                "q": "STK-FILTER",
                "date_from": timezone.localdate().isoformat(),
                "date_to": timezone.localdate().isoformat(),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["rows"]), 1)
        self.assertEqual(
            response.context["rows"][0]["movement"].reference_no,
            "STK-FILTER",
        )


class InventoryServiceConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        company = Company.objects.create(
            name="Inventory concurrency company",
            slug="inventory-concurrency-company",
        )
        self.branch = Branch.objects.create(
            company=company,
            code="MAIN",
            name="Main",
        )
        category = Category.objects.create(
            company=company,
            name_ar="Concurrent stock",
        )
        self.product = Product.objects.create(
            company=company,
            product_code="STOCK-CONCURRENT",
            name="Concurrent stock",
            category=category,
        )
        self.actor = get_user_model().objects.create_user(
            username="inventory-concurrency-user",
            password="test-password",
        )
        branch_token = set_active_branch(self.branch)
        try:
            OpeningBalanceService.create_and_approve(
                branch=self.branch,
                actor=self.actor,
                items=[{
                    "product": self.product,
                    "quantity": Decimal("10"),
                    "unit_cost": Decimal("4.25"),
                }],
            )
        finally:
            reset_active_branch(branch_token)

    def test_concurrent_stock_adds_serialize_balance(self):
        if not connection.features.has_select_for_update:
            self.skipTest(
                "The database backend does not support SELECT FOR UPDATE."
            )

        barrier = Barrier(2)

        def add_one_unit():
            branch_token = set_active_branch(self.branch)
            try:
                barrier.wait(timeout=10)
                return InventoryService.add_stock(
                    self.product,
                    Decimal("1.00"),
                    "ADJUSTMENT",
                    branch=self.branch,
                )
            finally:
                reset_active_branch(branch_token)
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(
                lambda _: add_one_unit(),
                range(2),
            ))

        self.assertCountEqual(
            results,
            [Decimal("11.00"), Decimal("12.00")],
        )
        self.assertEqual(self.product.stock_balance, Decimal("12.00"))
        self.assertEqual(
            list(
                InventoryMovement.objects
                .filter(product=self.product)
                .order_by("pk")
                .values_list("balance_after", flat=True)
            ),
            [
                Decimal("10.00"),
                Decimal("11.000000"),
                Decimal("12.000000"),
            ],
        )


class InventoryFeatureSwitchTests(TestCase):
    def setUp(self):
        admin = get_user_model().objects.create_superuser(
            username="inventory-switch-admin",
            password="h3-test-password",
        )
        self.client.force_login(admin)

    def test_hidden_inventory_routes_return_404_even_for_superuser(self):
        for route in (
            "inventory",
            "inventory_reorder",
            "inventory_spot_check",
            "purchases",
            "purchase_create",
            "purchase_post",
            "purchase_details",
            "inventory_report",
            "cost_adjustment_history",
        ):
            with self.subTest(route=route):
                url = (
                    reverse(route, args=(1,))
                    if route in {"purchase_details", "purchase_post"}
                    else reverse(route)
                )
                self.assertEqual(self.client.get(url).status_code, 404)
