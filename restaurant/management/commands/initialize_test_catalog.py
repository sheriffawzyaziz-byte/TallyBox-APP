from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from products.models import Category, MajorCategory, Product
from restaurant.models import RestaurantMenuItem
from tenancy.models import Company


CLEAN_CATALOG = (
    ("CAT-ESPRESSO", "Espresso", "Hot Drinks", "Food", Decimal("25.00")),
    ("CAT-LATTE", "Latte", "Hot Drinks", "Food", Decimal("35.00")),
    ("CAT-WATER", "Bottled Water", "Cold Drinks", "Beverages", Decimal("12.00")),
    ("CAT-CROISSANT", "Croissant", "Bakery", "Food", Decimal("40.00")),
)


class Command(BaseCommand):
    help = (
        "Archive the old test menu catalog and initialize a clean "
        "four-item test catalog without deleting historical records."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm-test-catalog",
            action="store_true",
            help="Confirm this database is a test catalog environment.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        if not options["confirm_test_catalog"]:
            raise CommandError(
                "Pass --confirm-test-catalog to initialize the test catalog."
            )

        clean_codes = {code for code, *_ in CLEAN_CATALOG}
        old_company_ids = list(
            RestaurantMenuItem.objects.exclude(
                product__product_code__in=clean_codes,
            ).order_by("company_id").values_list(
                "company_id",
                flat=True,
            ).distinct()
        )
        clean_company_ids = list(
            RestaurantMenuItem.objects.filter(
                product__product_code__in=clean_codes,
            ).order_by("company_id").values_list(
                "company_id",
                flat=True,
            ).distinct()
        )
        menu_company_ids = old_company_ids or clean_company_ids
        if len(menu_company_ids) != 1:
            raise CommandError(
                "This command requires exactly one company for the "
                "old or clean test catalog."
            )

        company = Company.objects.get(pk=menu_company_ids[0])

        old_items = RestaurantMenuItem.objects.filter(
            company=company,
        ).exclude(product__product_code__in=clean_codes)
        archived_items = 0
        archived_products = 0

        for menu_item in old_items.select_related("product"):
            changed = False
            if menu_item.is_available:
                menu_item.is_available = False
                changed = True
            if menu_item.show_on_customer_menu:
                menu_item.show_on_customer_menu = False
                changed = True
            if changed:
                menu_item.save(
                    update_fields=("is_available", "show_on_customer_menu"),
                )
                archived_items += 1

            product = menu_item.product
            if product.is_active:
                product.is_active = False
                product.save(update_fields=("is_active",))
                archived_products += 1

        created_or_updated = 0
        for code, name, family_name, major_name, selling_price in CLEAN_CATALOG:
            major, _ = MajorCategory.objects.get_or_create(
                company=company,
                name=major_name,
                defaults={"is_active": True},
            )
            family, _ = Category.objects.get_or_create(
                company=company,
                name_ar=family_name,
                defaults={
                    "major_category": major,
                    "is_active": True,
                },
            )
            if family.major_category_id != major.pk:
                family.major_category = major
                family.save(update_fields=("major_category",))

            product, created = Product.objects.get_or_create(
                company=company,
                product_code=code,
                defaults={
                    "name": name,
                    "category": family,
                    "selling_price": selling_price,
                    "is_stock_item": False,
                    "is_active": True,
                },
            )
            if not created:
                product.name = name
                product.category = family
                product.selling_price = selling_price
                product.is_stock_item = False
                product.is_active = True
                product.save(
                    update_fields=(
                        "name",
                        "category",
                        "selling_price",
                        "is_stock_item",
                        "is_active",
                    ),
                )

            menu_item, created = RestaurantMenuItem.objects.get_or_create(
                company=company,
                product=product,
                defaults={
                    "category": family,
                    "tracks_inventory": False,
                    "is_available": True,
                    "show_on_customer_menu": True,
                },
            )
            if not created:
                menu_item.category = family
                menu_item.tracks_inventory = False
                menu_item.is_available = True
                menu_item.show_on_customer_menu = True
                menu_item.save(
                    update_fields=(
                        "category",
                        "tracks_inventory",
                        "is_available",
                        "show_on_customer_menu",
                    ),
                )
            created_or_updated += 1

        self.stdout.write(
            self.style.SUCCESS(
                "Test catalog initialized: "
                f"{archived_items} menu item(s) archived, "
                f"{archived_products} product(s) disabled, "
                f"{created_or_updated} clean menu item(s) available."
            )
        )
