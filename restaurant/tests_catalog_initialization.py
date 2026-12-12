from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from products.models import Category, MajorCategory, Product
from restaurant.models import RestaurantMenuItem
from tenancy.models import Branch, Company


class TestCatalogInitializationTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Catalog test company",
            slug="catalog-test-company",
        )
        Branch.objects.create(
            company=self.company,
            code="TEST",
            name="Test Branch",
        )
        major = MajorCategory.objects.create(
            company=self.company,
            name="Food",
        )
        family = Category.objects.create(
            company=self.company,
            name_ar="Old Test Items",
            major_category=major,
        )
        self.old_product = Product.objects.create(
            company=self.company,
            product_code="OLD-ITEM",
            name="Old test dish",
            category=family,
            selling_price=Decimal("100.00"),
            is_stock_item=False,
        )
        self.old_menu_item = RestaurantMenuItem.objects.create(
            company=self.company,
            product=self.old_product,
            category=family,
            tracks_inventory=False,
            is_available=True,
            show_on_customer_menu=True,
        )

    def test_confirmation_is_required(self):
        with self.assertRaisesMessage(
            CommandError,
            "Pass --confirm-test-catalog",
        ):
            call_command("initialize_test_catalog", stdout=StringIO())

    def test_archives_old_catalog_and_creates_four_clean_items(self):
        call_command(
            "initialize_test_catalog",
            confirm_test_catalog=True,
            stdout=StringIO(),
        )

        self.old_menu_item.refresh_from_db()
        self.old_product.refresh_from_db()
        self.assertFalse(self.old_menu_item.is_available)
        self.assertFalse(self.old_menu_item.show_on_customer_menu)
        self.assertFalse(self.old_product.is_active)
        self.assertTrue(
            RestaurantMenuItem.objects.filter(
                pk=self.old_menu_item.pk,
            ).exists(),
            "Historical menu-item rows must be retained.",
        )

        clean_codes = {
            "CAT-ESPRESSO",
            "CAT-LATTE",
            "CAT-WATER",
            "CAT-CROISSANT",
        }
        clean_items = RestaurantMenuItem.objects.filter(
            company=self.company,
            product__product_code__in=clean_codes,
        )
        self.assertEqual(clean_items.count(), 4)
        self.assertTrue(
            all(
                item.is_available
                and item.show_on_customer_menu
                and not item.tracks_inventory
                and not item.product.is_stock_item
                for item in clean_items.select_related("product")
            )
        )

    def test_command_is_idempotent_and_does_not_rearchive_clean_items(self):
        stdout = StringIO()
        call_command(
            "initialize_test_catalog",
            confirm_test_catalog=True,
            stdout=stdout,
        )
        call_command(
            "initialize_test_catalog",
            confirm_test_catalog=True,
            stdout=stdout,
        )

        self.assertEqual(
            RestaurantMenuItem.objects.filter(
                company=self.company,
                product__product_code__in={
                    "CAT-ESPRESSO",
                    "CAT-LATTE",
                    "CAT-WATER",
                    "CAT-CROISSANT",
                },
            ).count(),
            4,
        )
        self.assertEqual(
            Product.objects.filter(
                company=self.company,
                product_code__startswith="CAT-",
            ).count(),
            4,
        )
