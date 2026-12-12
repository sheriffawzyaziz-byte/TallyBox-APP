import json
import uuid
from html.parser import HTMLParser
from io import BytesIO
from io import StringIO
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import models, transaction
from django.db.models import Sum
from django.test import Client, TestCase, override_settings
from django.urls import URLPattern, URLResolver, get_resolver, reverse
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from PIL import Image

from accounts.models import Permission, Role, RolePermission, UserRole
from core.models import SystemSetting
from core.validators import validate_english_arabic_text
from finance.models import CashBox, CashMovement, EndOfDay, OpenOfDay, TillSession
from finance.services import (
    EndOfDayService,
    build_end_of_day_report_data,
    close_till_session,
    till_report_data,
    till_session_totals,
)
from inventory.models import InventoryMovement
from inventory.opening_balances import OpeningBalanceService
from inventory.services import InventoryService
from parties.models import Party
from products.models import Category, MajorCategory, Product
from sales.models import (
    SalesInvoice,
    SalesItem,
    SalesReturn,
    SalesReturnItem,
)
from tenancy.context import reset_active_branch, set_active_branch
from tenancy.models import Branch, BranchMembership, Company

from restaurant.models import (
    AuditLog,
    MenuModifierGroup,
    MenuModifierOption,
    RecipeIngredient,
    RestaurantCombo,
    RestaurantCheckItem,
    RestaurantDevice,
    RestaurantDocumentPrint,
    KitchenPrintJob,
    KitchenTicketPrinterRoute,
    ModifiedDiscount,
    RestaurantMenuItem,
    RestaurantOrder,
    RestaurantOrderItem,
    RestaurantOrderItemVoid,
    OrderReturn,
    OrderReturnItem,
    RestaurantVoidApprovalPIN,
    RestaurantPayment,
    RestaurantPaymentTender,
    RestaurantPaymentReceiptPrint,
    RestaurantTable,
    RestaurantTableSection,
)
from restaurant.admin import RestaurantMenuItemAdmin
from restaurant import views as restaurant_views
from restaurant.forms import (
    RestaurantMenuItemAdminForm,
    RestaurantMenuItemForm,
    RestaurantMenuItemUpdateForm,
    RestaurantMenuProductForm,
    RecipeIngredientForm,
)
from restaurant.services import (
    RestaurantManagerApprovalService,
    RestaurantOrderService,
    RestaurantReturnService,
    RestaurantServiceError,
)
from restaurant.printer import render_kitchen_ticket
from restaurant.management.commands.run_kitchen_printer_worker import Command as KitchenPrinterWorker
from restaurant.menu_product_import import HEADERS


def _menu_product_upload(rows, headers=HEADERS):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Products"
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    output = BytesIO()
    workbook.save(output)
    return SimpleUploadedFile(
        "menu-products.xlsx",
        output.getvalue(),
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        ),
    )


class _HrefCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)


class _BalancedMarkupParser(HTMLParser):
    VOID_ELEMENTS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }

    def __init__(self):
        super().__init__()
        self.stack = []
        self.errors = []

    def handle_starttag(self, tag, attrs):
        if tag not in self.VOID_ELEMENTS:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"Unexpected closing tag: {tag}")
            return
        self.stack.pop()


def _parameterless_url_paths(patterns=None, prefix=""):
    patterns = get_resolver().url_patterns if patterns is None else patterns
    for pattern in patterns:
        route = f"{prefix}{pattern.pattern}"
        if isinstance(pattern, URLResolver):
            yield from _parameterless_url_paths(pattern.url_patterns, route)
        elif isinstance(pattern, URLPattern):
            if not getattr(pattern.pattern, "converters", {}) and "<" not in route:
                yield f"/{route}"


class CustomerMenuViewTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Customer Menu Company",
            slug="customer-menu-company",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="MAIN",
            name="Main Branch",
        )
        self.table = RestaurantTable.objects.create(
            branch=self.branch,
            name="Table 7",
        )
        self.setting = SystemSetting.objects.create(
            company=self.company,
            company_name="Customer Menu Restaurant",
            brand_name="Customer Menu",
        )
        self.category = Category.objects.create(
            company=self.company,
            name_ar="Salad",
        )
        product = Product.objects.create(
            company=self.company,
            product_code="SALAD-1",
            name="Garden Salad",
            description="Fresh greens with dressing.",
            category=self.category,
            selling_price=Decimal("125.00"),
            is_stock_item=False,
        )
        self.menu_item = RestaurantMenuItem.objects.create(
            company=self.company,
            product=product,
            category=self.category,
        )

    def _url(self):
        return reverse(
            "restaurant:customer_menu_view",
            args=(self.table.qr_code_uuid,),
        )

    def _menu_manager(
        self,
        permission_code="restaurant.manage_digital_menu",
        username="digital-menu-manager",
    ):
        role = Role.objects.create(
            company=self.company,
            code=username,
            name_ar="Digital menu manager",
        )
        permission, _ = Permission.objects.get_or_create(
            code=permission_code,
            defaults={
                "name_ar": "Manage digital menu",
                "module_name": "Restaurant",
            },
        )
        if not permission.is_active:
            permission.is_active = True
            permission.save(update_fields=("is_active",))
        RolePermission.objects.create(role=role, permission=permission)
        user = get_user_model().objects.create_user(
            username=username,
            password="test-password",
        )
        BranchMembership.objects.get_or_create(
            user=user,
            branch=self.branch,
            defaults={"is_default": True},
        )
        UserRole.objects.create(
            user=user,
            role=role,
            branch=self.branch,
        )
        return user

    def test_customer_menu_is_public_grouped_and_read_only_when_disabled(self):
        unavailable_product = Product.objects.create(
            company=self.company,
            product_code="SALAD-2",
            name="Unavailable salad",
            category=self.category,
            is_stock_item=False,
        )
        RestaurantMenuItem.objects.create(
            company=self.company,
            product=unavailable_product,
            category=self.category,
            is_available=False,
        )

        response = self.client.get(self._url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Customer Menu")
        self.assertContains(response, "Table 7")
        self.assertContains(response, "Salad")
        self.assertContains(response, "Garden Salad")
        self.assertContains(response, "Fresh greens with dressing.")
        self.assertContains(response, "125.00")
        self.assertNotContains(response, 'src="/media/products/')
        self.assertNotContains(response, "Unavailable salad")
        self.assertNotContains(response, "Add to order")
        self.assertNotContains(response, "Send order")

    def test_customer_menu_filters_food_and_beverages(self):
        food = MajorCategory.objects.create(
            company=self.company,
            name="Food",
        )
        beverages = MajorCategory.objects.create(
            company=self.company,
            name="Beverages",
        )
        self.category.major_category = food
        self.category.save(update_fields=("major_category",))
        beverage_category = Category.objects.create(
            company=self.company,
            name_ar="Drinks",
            major_category=beverages,
        )
        beverage_product = Product.objects.create(
            company=self.company,
            product_code="DRINK-1",
            name="Fresh Juice",
            category=beverage_category,
            selling_price=Decimal("50.00"),
            is_stock_item=False,
        )
        RestaurantMenuItem.objects.create(
            company=self.company,
            product=beverage_product,
            category=beverage_category,
        )

        response = self.client.get(self._url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-menu-filter="food"')
        self.assertContains(response, 'data-menu-filter="beverages"')
        self.assertContains(response, 'data-menu-major-category="food"')
        self.assertContains(response, 'data-menu-major-category="beverages"')
        self.assertContains(response, '.menu-filter-button[data-menu-filter="food"]')
        self.assertContains(
            response,
            '.menu-filter-button[data-menu-filter="beverages"]',
        )
        self.assertContains(response, "category.dataset.menuMajorCategory")

    def test_customer_menu_hides_modifiers_until_item_options_are_opened(self):
        self.setting.enable_self_ordering = True
        self.setting.save(update_fields=("enable_self_ordering",))
        modifier_group = MenuModifierGroup.objects.create(
            company=self.company,
            name="Dressing",
            minimum_selections=1,
            maximum_selections=1,
        )
        MenuModifierOption.objects.create(
            company=self.company,
            group=modifier_group,
            name="Lemon",
            price_delta=Decimal("5.00"),
        )
        self.menu_item.modifier_groups.add(modifier_group)

        response = self.client.get(self._url())

        self.assertEqual(response.status_code, 200)
        rendered = response.content.decode()
        self.assertIn('<details class="menu-item-selection">', rendered)
        self.assertIn("<summary>Choose options</summary>", rendered)
        self.assertIn('data-modifier-group', rendered)
        self.assertIn("Dressing", rendered)
        self.assertNotIn('<details class="menu-item-selection" open>', rendered)

    def test_customer_menu_uses_app_theme_and_exposes_mode_toggle(self):
        response = self.client.get(self._url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="/static/css/tokens.css"')
        self.assertContains(response, 'id="menu-theme-toggle"')
        self.assertContains(response, 'data-light-label="Light mode"')
        self.assertContains(response, 'data-dark-label="Dark mode"')
        self.assertContains(response, "menu-theme-icon-moon")
        self.assertContains(response, "menu-theme-icon-sun")
        self.assertContains(response, 'localStorage.setItem("store-theme"')

    def test_customer_menu_language_switcher_selects_arabic(self):
        response = self.client.post(
            reverse("set_language"),
            {"language": "ar", "next": self._url()},
        )

        self.assertRedirects(response, self._url())
        response = self.client.get(self._url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'lang="ar" dir="rtl"')
        self.assertContains(response, 'aria-pressed="true">AR</button>')
        self.assertContains(response, "الطاولة")

    def test_customer_menu_displays_uploaded_product_image(self):
        image_buffer = BytesIO()
        Image.new("RGB", (16, 16), color="green").save(
            image_buffer,
            format="PNG",
        )
        upload = SimpleUploadedFile(
            "garden-salad.png",
            image_buffer.getvalue(),
            content_type="image/png",
        )
        product = self.menu_item.product

        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                product.image.save("garden-salad.png", upload, save=True)
                response = self.client.get(self._url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="menu-item-image"')
        self.assertContains(response, 'src="/media/products/garden-salad.png"')
        self.assertContains(response, 'alt="Garden Salad"')
        self.assertContains(response, 'width="80"')
        self.assertContains(response, 'height="80"')
        self.assertContains(response, 'loading="lazy"')

    def test_customer_hidden_item_remains_available_to_the_pos(self):
        self.menu_item.show_on_customer_menu = False
        self.menu_item.save(update_fields=("show_on_customer_menu",))

        response = self.client.get(self._url())

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Garden Salad")
        self.menu_item.refresh_from_db()
        self.assertTrue(self.menu_item.is_available)

    def test_customer_menu_shows_order_controls_when_enabled(self):
        self.setting.enable_self_ordering = True
        self.setting.save(update_fields=("enable_self_ordering",))

        response = self.client.get(self._url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Add to order")
        self.assertContains(response, "Send order")
        self.assertContains(response, 'class="menu-button add-to-order"')
        self.assertContains(response, 'id="submit-customer-order"')
        self.assertContains(response, 'id="menu-cart-drawer"')
        rendered = response.content.decode()
        drawer_start = rendered.index('id="menu-cart-drawer"')
        drawer_end = rendered.index("</aside>", drawer_start)
        submit_start = rendered.index('id="submit-customer-order"')
        prices_end = rendered.index('id="menu-cart-total"')
        disclaimer_start = rendered.index(
            "All prices are exclusive of VAT and service charge.",
        )
        self.assertLess(drawer_start, prices_end)
        self.assertLess(prices_end, disclaimer_start)
        self.assertLess(disclaimer_start, submit_start)
        self.assertLess(submit_start, drawer_end)
        footer_start = rendered.index('<footer class="menu-footer">')
        footer_end = rendered.index("</footer>", footer_start)
        self.assertNotIn("Send order", rendered[footer_start:footer_end])
        self.assertContains(response, 'data-item-note')
        self.assertContains(response, "Add a note for the kitchen")
        self.assertContains(response, "window.location.assign(result.status_url)")

    def test_customer_menu_returns_404_for_unknown_table_uuid(self):
        response = self.client.get(
            reverse(
                "restaurant:customer_menu_view",
                args=(uuid.uuid4(),),
            )
        )

        self.assertEqual(response.status_code, 404)

    def test_digital_menu_draft_is_private_until_published(self):
        manager = self._menu_manager()
        self.client.force_login(manager)
        studio_url = reverse("restaurant:digital_menu_studio")
        payload = {
            "theme": "modern",
            "table": str(self.table.pk),
            f"order_{self.menu_item.pk}": "30",
            "action": "save_draft",
        }

        draft_response = self.client.post(studio_url, payload)

        self.assertEqual(draft_response.status_code, 302)
        self.setting.refresh_from_db()
        self.assertEqual(
            self.setting.digital_menu_draft_config["items"][
                str(self.menu_item.pk)
            ],
            {"visible": False, "order": 30},
        )
        self.assertIsNone(self.setting.digital_menu_published_config)
        self.assertContains(self.client.get(self._url()), "Garden Salad")

        payload["action"] = "publish"
        publish_response = self.client.post(studio_url, payload)

        self.assertEqual(publish_response.status_code, 302)
        self.setting.refresh_from_db()
        self.assertEqual(
            self.setting.digital_menu_published_config["theme"],
            "modern",
        )
        public_response = self.client.get(self._url())
        self.assertNotContains(public_response, "Garden Salad")
        self.assertContains(public_response, 'class="menu-theme-modern"')
        self.assertTrue(
            AuditLog.objects.filter(action="DIGITAL_MENU_PUBLISHED").exists()
        )

    def test_digital_menu_qr_preview_uses_draft_without_ordering(self):
        manager = self._menu_manager()
        self.client.force_login(manager)

        response = self.client.post(
            reverse("restaurant:digital_menu_studio"),
            {
                "theme": "elegant",
                "table": str(self.table.pk),
                f"visible_{self.menu_item.pk}": "on",
                f"order_{self.menu_item.pk}": "0",
                "action": "preview_draft",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Draft QR preview")
        preview_path = urlsplit(response.context["preview_url"]).path
        preview_response = self.client.get(preview_path)
        self.assertEqual(preview_response.status_code, 200)
        self.assertContains(preview_response, "Draft preview only")
        self.assertContains(preview_response, 'class="menu-theme-elegant"')
        self.assertNotContains(preview_response, "Add to order")
        self.assertNotContains(preview_response, "Send order")
        self.assertContains(self.client.get(self._url()), "Garden Salad")

    def test_digital_menu_studio_requires_digital_menu_permission(self):
        url = reverse("restaurant:digital_menu_studio")
        self.assertEqual(self.client.get(url).status_code, 302)
        old_menu_manager = self._menu_manager(
            permission_code="restaurant.manage_menu",
            username="old-menu-manager",
        )
        self.client.force_login(old_menu_manager)
        self.assertEqual(self.client.get(url).status_code, 403)
        menu_response = self.client.get(reverse("restaurant:menu"))
        self.assertEqual(menu_response.status_code, 200)
        self.assertNotContains(
            menu_response,
            reverse("restaurant:digital_menu_studio"),
        )

        user = get_user_model().objects.create_user(
            username="no-menu-permission",
            password="test-password",
        )
        self.client.force_login(user)
        self.assertEqual(self.client.get(url).status_code, 403)

        digital_menu_manager = self._menu_manager()
        self.client.force_login(digital_menu_manager)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("restaurant:digital_menu_studio"))
        self.assertContains(response, "Digital Menu Studio")
        self.assertNotContains(response, reverse("restaurant:menu"))

    def test_published_item_order_is_independent_of_pos_order(self):
        second_product = Product.objects.create(
            company=self.company,
            product_code="SALAD-2",
            name="Second Salad",
            category=self.category,
            is_stock_item=False,
        )
        second_item = RestaurantMenuItem.objects.create(
            company=self.company,
            product=second_product,
            category=self.category,
            display_order=0,
        )
        manager = self._menu_manager()
        self.client.force_login(manager)

        response = self.client.post(
            reverse("restaurant:digital_menu_studio"),
            {
                "theme": "classic",
                "table": str(self.table.pk),
                f"visible_{self.menu_item.pk}": "on",
                f"visible_{second_item.pk}": "on",
                f"order_{self.menu_item.pk}": "20",
                f"order_{second_item.pk}": "10",
                "action": "publish",
            },
        )

        self.assertEqual(response.status_code, 302)
        public_menu = self.client.get(self._url())
        self.assertLess(
            public_menu.content.index(b"Second Salad"),
            public_menu.content.index(b"Garden Salad"),
        )
        self.menu_item.refresh_from_db()
        second_item.refresh_from_db()
        self.assertEqual(self.menu_item.display_order, 0)
        self.assertEqual(second_item.display_order, 0)

    def test_published_family_category_order_is_independent_of_pos_order(self):
        food = MajorCategory.objects.create(
            company=self.company,
            name="Food",
        )
        self.category.major_category = food
        self.category.display_order = 5
        self.category.save(update_fields=("major_category", "display_order"))
        mains = Category.objects.create(
            company=self.company,
            name_ar="Mains",
            major_category=food,
            display_order=10,
        )
        product = Product.objects.create(
            company=self.company,
            product_code="MAIN-1",
            name="Main Dish",
            category=mains,
            is_stock_item=False,
        )
        main_item = RestaurantMenuItem.objects.create(
            company=self.company,
            product=product,
            category=mains,
        )
        manager = self._menu_manager()
        self.client.force_login(manager)

        response = self.client.post(
            reverse("restaurant:digital_menu_studio"),
            {
                "theme": "classic",
                "table": str(self.table.pk),
                f"visible_{self.menu_item.pk}": "on",
                f"order_{self.menu_item.pk}": "0",
                f"visible_{main_item.pk}": "on",
                f"order_{main_item.pk}": "0",
                f"category_order_{self.category.pk}": "20",
                f"category_order_{mains.pk}": "10",
                "action": "publish",
            },
        )

        self.assertEqual(response.status_code, 302)
        public_menu = self.client.get(self._url())
        self.assertLess(
            public_menu.content.index(b"Mains"),
            public_menu.content.index(b"Salad"),
        )
        self.category.refresh_from_db()
        mains.refresh_from_db()
        self.assertEqual(self.category.display_order, 5)
        self.assertEqual(mains.display_order, 10)

    def test_studio_filters_family_categories_by_food_and_beverages(self):
        food = MajorCategory.objects.create(
            company=self.company,
            name="Food",
        )
        beverages = MajorCategory.objects.create(
            company=self.company,
            name="Beverages",
        )
        retail = MajorCategory.objects.create(
            company=self.company,
            name="Retail",
        )
        self.category.major_category = food
        self.category.save(update_fields=("major_category",))
        category_specs = (
            (beverages, "Drinks", "DRINK-1", "Tea"),
            (retail, "Goods", "GOODS-1", "Mug"),
        )
        for major_category, category_name, product_code, product_name in category_specs:
            category = Category.objects.create(
                company=self.company,
                name_ar=category_name,
                major_category=major_category,
            )
            product = Product.objects.create(
                company=self.company,
                product_code=product_code,
                name=product_name,
                category=category,
                is_stock_item=False,
            )
            RestaurantMenuItem.objects.create(
                company=self.company,
                product=product,
                category=category,
            )

        self.client.force_login(self._menu_manager())
        response = self.client.get(reverse("restaurant:digital_menu_studio"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'data-major-category-filter="{food.pk}"',
        )
        self.assertContains(
            response,
            f'data-major-category-filter="{beverages.pk}"',
        )
        self.assertNotContains(
            response,
            f'data-major-category-filter="{retail.pk}"',
        )
        self.assertContains(
            response,
            f'data-major-category-id="{retail.pk}"',
        )

    def test_customer_menu_does_not_accept_order_submissions_yet(self):
        response = self.client.post(self._url())

        self.assertEqual(response.status_code, 405)


class RestaurantModelTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Restaurant Co",
            slug="restaurant-co",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="MAIN",
            name="Main Branch",
        )
        self.major_category = MajorCategory.objects.create(
            company=self.company,
            name="Food",
        )
        self.product_category = Category.objects.create(
            company=self.company,
            name_ar="Ingredients",
            major_category=self.major_category,
        )
        self.menu_category = self.product_category
        self.menu_product = Product.objects.create(
            company=self.company,
            product_code="MENU-1",
            name="Sample dish",
            category=self.product_category,
            selling_price=Decimal("120.00"),
            is_stock_item=False,
        )
        self.menu_item = RestaurantMenuItem.objects.create(
            company=self.company,
            product=self.menu_product,
            category=self.menu_category,
        )
        self.table = RestaurantTable.objects.create(
            branch=self.branch,
            name="Table 1",
            capacity=4,
        )
        self.ingredient = Product.objects.create(
            company=self.company,
            product_code="ING-1",
            name="Flour",
            category=self.product_category,
            stock_unit="kg",
        )

    def test_recipe_ingredient_rejects_menu_item_as_its_own_ingredient(self):
        ingredient = RecipeIngredient(
            company=self.company,
            menu_item=self.menu_item,
            ingredient=self.menu_product,
            quantity=Decimal("1.0000"),
        )

        with self.assertRaisesMessage(
            ValidationError,
            "A menu item cannot use itself as an ingredient.",
        ):
            ingredient.clean()

    def test_menu_item_requires_explicit_non_inventory_product(self):
        inventory_product = Product.objects.create(
            company=self.company,
            product_code="STOCK-AS-MENU",
            name="Stock ingredient",
            category=self.product_category,
        )

        with self.assertRaisesMessage(
            ValidationError,
            "inventory ingredients cannot be assigned to the restaurant menu",
        ):
            RestaurantMenuItem.objects.create(
                company=self.company,
                product=inventory_product,
                category=self.menu_category,
            )

        inventory_product.refresh_from_db()
        self.assertTrue(inventory_product.is_stock_item)
        self.assertFalse(
            RestaurantMenuItem.objects.filter(product=inventory_product).exists()
        )

    def test_menu_item_form_excludes_inventory_products(self):
        form = RestaurantMenuItemForm()

        self.assertNotIn(
            self.ingredient,
            form.fields["product"].queryset,
        )

    def test_inventory_service_and_ledger_reject_menu_products(self):
        with self.assertRaisesMessage(
            ValueError,
            "Inventory movements require an active raw-material item.",
        ):
            InventoryService.add_stock(
                self.menu_product,
                Decimal("1.0000"),
                "OPENING",
                branch=self.branch,
            )

        with self.assertRaisesMessage(
            ValidationError,
            "Inventory movements can only reference raw-material items.",
        ):
            InventoryMovement.objects.create(
                branch=self.branch,
                product=self.menu_product,
                movement_type="OPENING",
                qty_in=Decimal("1.0000"),
                balance_after=Decimal("1.0000"),
            )

    def test_inventory_balance_report_excludes_menu_products(self):
        from reports.services import ReportingService

        rows = ReportingService.stock_balance_summary(
            [self.branch.pk],
            {"active": False},
        )

        self.assertIn(
            self.ingredient,
            [row["product"] for row in rows],
        )
        self.assertNotIn(
            self.menu_product,
            [row["product"] for row in rows],
        )

    def test_recipe_ingredient_save_rejects_menu_products(self):
        with self.assertRaisesMessage(
            ValidationError,
            "Choose an active raw-material inventory item.",
        ):
            RecipeIngredient.objects.create(
                company=self.company,
                menu_item=self.menu_item,
                ingredient=self.menu_product,
                quantity=Decimal("1.0000"),
            )

    def test_recipe_quantity_uses_ingredient_stock_unit(self):
        ingredient = RecipeIngredient.objects.create(
            company=self.company,
            menu_item=self.menu_item,
            ingredient=self.ingredient,
            quantity=Decimal("0.2500"),
        )

        self.assertEqual(ingredient.ingredient.stock_unit, "kg")
        self.assertEqual(ingredient.quantity, Decimal("0.2500"))

    def test_tracked_menu_item_without_recipe_is_rejected_by_model_and_forms(self):
        self.menu_item.tracks_inventory = True
        with self.assertRaisesMessage(
            ValidationError,
            "Add at least one recipe ingredient before tracking inventory.",
        ):
            self.menu_item.full_clean()

        unassigned_product = Product.objects.create(
            company=self.company,
            product_code="MENU-2",
            name="Unassigned dish",
            category=self.menu_category,
        )
        item_data = {
            "category": str(self.menu_category.pk),
            "modifier_groups": [],
            "tracks_inventory": "on",
            "is_available": "on",
            "display_order": "0",
        }
        forms = (
            RestaurantMenuItemForm(
                {
                    **item_data,
                    "product": str(unassigned_product.pk),
                },
            ),
            RestaurantMenuItemUpdateForm(
                {
                    **item_data,
                    "selling_price": "120.00",
                },
                instance=self.menu_item,
            ),
            RestaurantMenuItemAdminForm(
                {
                    **item_data,
                    "company": str(self.company.pk),
                    "product": str(self.menu_product.pk),
                },
                instance=self.menu_item,
            ),
        )
        self.assertIs(
            RestaurantMenuItemAdmin.form,
            RestaurantMenuItemAdminForm,
        )
        for form in forms:
            with self.subTest(form=type(form).__name__):
                self.assertFalse(form.is_valid())
                self.assertIn("tracks_inventory", form.errors)

        product_form = RestaurantMenuProductForm(
            {
                "product_code": "MENU-3",
                "name": "New dish",
                "category": str(self.menu_category.pk),
                "selling_price": "25.00",
                "modifier_groups": [],
                "tracks_inventory": "on",
                "is_available": "on",
                "display_order": "0",
            },
            company=self.company,
        )
        self.assertFalse(product_form.is_valid())
        self.assertIn("tracks_inventory", product_form.errors)

    def test_check_command_lists_tracked_menu_items_without_recipes(self):
        RestaurantMenuItem.objects.filter(pk=self.menu_item.pk).update(
            tracks_inventory=True,
        )
        output = StringIO()

        call_command("check_tracked_menu_items", stdout=output)

        self.assertIn(self.menu_product.product_code, output.getvalue())
        self.assertIn(self.menu_product.name, output.getvalue())
        self.assertTrue(
            RestaurantMenuItem.objects.get(pk=self.menu_item.pk).tracks_inventory
        )

    def test_delivery_order_requires_an_address(self):
        order = RestaurantOrder(
            branch=self.branch,
            order_number="ORD-1",
            order_type=RestaurantOrder.OrderType.DELIVERY,
        )

        with self.assertRaisesMessage(
            ValidationError,
            "A delivery address is required.",
        ):
            order.clean()

    def test_dine_in_order_requires_a_table(self):
        order = RestaurantOrder(
            branch=self.branch,
            order_number="ORD-2",
            order_type=RestaurantOrder.OrderType.DINE_IN,
        )

        with self.assertRaises(ValidationError):
            order.full_clean()

    def test_order_table_must_belong_to_the_same_branch(self):
        other_branch = Branch.objects.create(
            company=self.company,
            code="SECOND",
            name="Second Branch",
        )
        order = RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="ORD-3",
            order_type=RestaurantOrder.OrderType.DINE_IN,
            table=self.table,
        )

        order.branch = other_branch
        with self.assertRaisesMessage(
            ValidationError,
            "Related records must belong to the same branch.",
        ):
            order.save()

    def test_menu_item_rejects_product_from_another_company(self):
        other_company = Company.objects.create(
            name="Other Co",
            slug="other-co",
        )
        other_category = Category.objects.create(
            company=other_company,
            name_ar="Other category",
        )
        other_product = Product.objects.create(
            company=other_company,
            product_code="OTHER-1",
            name="Other product",
            category=other_category,
            is_stock_item=False,
        )

        with self.assertRaisesMessage(
            ValidationError,
            "Related records must belong to the same company.",
        ):
            RestaurantMenuItem.objects.create(
                company=self.company,
                product=other_product,
                category=self.menu_category,
            )

    def test_menu_item_rejects_modifier_group_from_another_company(self):
        other_company = Company.objects.create(
            name="Other Co",
            slug="other-modifier-company",
        )
        other_group = MenuModifierGroup.objects.create(
            company=other_company,
            name="Other modifiers",
        )
        unassigned_product = Product.objects.create(
            company=self.company,
            product_code="MENU-2",
            name="Another dish",
            category=self.product_category,
            selling_price=Decimal("90.00"),
            is_stock_item=False,
        )

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "Modifier groups must belong to the active company.",
        ):
            RestaurantOrderService.create_menu_item(
                self.company,
                product=unassigned_product,
                category=self.menu_category,
                modifier_groups=[other_group],
            )

        self.assertFalse(
            RestaurantMenuItem.objects.filter(product=unassigned_product).exists()
        )

    def test_creating_menu_item_assigns_its_family_to_the_product(self):
        other_family = Category.objects.create(
            company=self.company,
            name_ar="Desserts",
            major_category=self.major_category,
        )
        product = Product.objects.create(
            company=self.company,
            product_code="MENU-3",
            name="Cake",
            category=self.product_category,
            selling_price=Decimal("70.00"),
            is_stock_item=False,
        )

        menu_item = RestaurantOrderService.create_menu_item(
            self.company,
            product=product,
            category=other_family,
        )

        product.refresh_from_db()
        self.assertEqual(menu_item.category_id, other_family.pk)
        self.assertEqual(product.category_id, other_family.pk)
        self.assertEqual(product.category.major_category_id, self.major_category.pk)


class RestaurantTextValidationTests(TestCase):
    def test_english_and_arabic_text_can_be_mixed(self):
        validate_english_arabic_text("Grilled \u0644\u062d\u0645 123")

    def test_non_english_and_non_arabic_letters_are_rejected(self):
        with self.assertRaisesMessage(
            ValidationError,
            "Use English or Arabic letters, numbers, spaces, and common punctuation only.",
        ):
            validate_english_arabic_text("Menu \u05e9\u05dc\u05d5\u05dd")


class RestaurantOrderWorkflowTests(TestCase):
    def setUp(self):
        company = Company.objects.create(
            name="Restaurant Co",
            slug="workflow-restaurant",
        )
        self.branch = Branch.objects.create(
            company=company,
            code="MAIN",
            name="Main Branch",
        )
        self.customer = Party.objects.create(
            company=company,
            party_type="CUSTOMER",
            name="Cash Customer",
        )
        self.branch_token = set_active_branch(self.branch)
        product_category = Category.objects.create(
            company=company,
            name_ar="Ingredients",
        )
        major_category = MajorCategory.objects.create(
            company=company,
            name="Food",
        )
        menu_category = Category.objects.create(
            company=company,
            name_ar="Main dishes",
            major_category=major_category,
        )
        menu_product = Product.objects.create(
            company=company,
            product_code="MENU-1",
            name="Sample dish",
            category=menu_category,
            selling_price=Decimal("120.00"),
            is_stock_item=False,
        )
        self.menu_item = RestaurantMenuItem.objects.create(
            company=company,
            product=menu_product,
            category=menu_category,
            tracks_inventory=True,
        )
        self.ingredient = Product.objects.create(
            company=company,
            product_code="ING-1",
            name="Flour",
            category=product_category,
            stock_unit="kg",
        )
        RecipeIngredient.objects.create(
            company=company,
            menu_item=self.menu_item,
            ingredient=self.ingredient,
            quantity=Decimal("0.2500"),
        )
        self.table = RestaurantTable.objects.create(
            branch=self.branch,
            name="Table 1",
        )
        self.cashbox = CashBox.objects.create(
            branch=self.branch,
            name="Main cash box",
        )
        self.open_day = OpenOfDay.objects.create(
            branch=self.branch,
            business_date=timezone.localdate(),
            status="OPEN",
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
        )
        self.default_user = get_user_model().objects.create_superuser(
            username="workflow-default-cashier",
            password="test-password",
        )
        self.default_till = self._create_open_till_for_user(self.default_user)
        SystemSetting.objects.create(
            company=company,
            company_name="Restaurant Co",
            payment_methods=["cash"],
            default_vat_enabled=False,
            inventory_enabled=True,
            return_window_minutes=60,
        )

    def tearDown(self):
        reset_active_branch(self.branch_token)

    def _create_open_till_for_user(self, user):
        return TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=timezone.localdate(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=user,
        )

    def _create_superuser_with_till(self, **kwargs):
        user = get_user_model().objects.create_superuser(**kwargs)
        self._create_open_till_for_user(user)
        return user

    def _create_user_with_till(self, **kwargs):
        user = get_user_model().objects.create_user(**kwargs)
        self._create_open_till_for_user(user)
        return user

    def _add_ingredient_stock(self, quantity):
        if InventoryMovement._base_manager.filter(
            branch=self.branch,
            product=self.ingredient,
        ).exists():
            InventoryService.add_stock(
                product=self.ingredient,
                branch=self.branch,
                qty=Decimal(quantity),
                movement_type="ADJUSTMENT",
                created_by=self.default_user,
            )
        else:
            OpeningBalanceService.create_and_approve(
                branch=self.branch,
                actor=self.default_user,
                items=[{
                    "product": self.ingredient,
                    "quantity": Decimal(quantity),
                    "unit_cost": Decimal("2.500000"),
                }],
            )

    def test_menu_product_is_not_inventory_item_and_recipe_rejects_it(self):
        self.assertFalse(self.menu_item.product.is_stock_item)
        self.assertTrue(self.ingredient.is_stock_item)

        form = RecipeIngredientForm()
        self.assertNotIn(
            self.menu_item.product,
            form.fields["ingredient"].queryset,
        )

        invalid_recipe = RecipeIngredient(
            company=self.branch.company,
            menu_item=self.menu_item,
            ingredient=self.menu_item.product,
            quantity=Decimal("1.0000"),
        )
        with self.assertRaises(ValidationError):
            invalid_recipe.full_clean()

    def test_prepared_void_records_ingredient_waste_once(self):
        self._add_ingredient_stock(Decimal("2.0000"))
        self._assign_kitchen_printer()
        order = self._create_ready_dine_in_order()
        item = order.items.get()
        item.kitchen_status = RestaurantOrderItem.KitchenStatus.PREPARING
        item.save(update_fields=("kitchen_status",))

        RestaurantOrderService.void_order_item(
            item.pk,
            quantity=Decimal("1"),
            reason=RestaurantOrderItemVoid.Reason.ITEM_UNAVAILABLE,
            approved_by=self.default_user,
            manager_username="",
            manager_pin="",
        )

        waste_movement = InventoryMovement.objects.get(
            product=self.ingredient,
            movement_type="WASTE",
        )
        self.assertEqual(waste_movement.qty_out, Decimal("0.2500"))
        self.assertEqual(self.ingredient.stock_balance, Decimal("1.7500"))
        from inventory.models import WasteLog
        self.assertEqual(WasteLog.objects.filter(
            product=self.ingredient,
            quantity=Decimal("0.2500"),
        ).count(), 1)

    def _create_ready_dine_in_order(self, quantity="1", guest_count=None):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.DINE_IN,
            created_by=self.default_user,
            table_id=self.table.pk,
            guest_count=guest_count,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": quantity,
                "modifier_option_ids": [],
            }],
        )
        till = TillSession.objects.filter(
            branch=self.branch,
            status="OPEN",
        ).first()
        if till:
            order.till_session = till
            order.save(update_fields=("till_session",))
        ticket = RestaurantOrderService.send_to_kitchen(order.pk)
        order.refresh_from_db()
        return order

    def _create_discount_comp_return_sale(self):
        SystemSetting.objects.filter(
            company=self.branch.company,
        ).update(
            default_vat_enabled=True,
            vat_rate=Decimal("14.00"),
            default_charge_enabled=True,
            charge_rate=Decimal("12.00"),
        )
        self._add_ingredient_stock(Decimal("2.0000"))
        user = self._create_superuser_with_till(
            username="dashboard-reconcile-admin",
            email="dashboard-reconcile@example.com",
        )
        manager, _ = self._create_user_with_authorities(
            "dashboard-reconcile-manager",
            ("restaurant.can_comp_items",),
        )
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.DINE_IN,
            table_id=self.table.pk,
            lines=[
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                }
                for _ in range(3)
            ],
        )
        order.discount_percent = Decimal("10.00")
        order.save(update_fields=("discount_percent",))
        items = list(order.items.order_by("pk"))
        RestaurantOrderService.comp_line(
            items[0],
            user,
            "Service recovery",
            approved_by=manager,
        )
        RestaurantOrderService.send_to_kitchen(order.pk)
        payment, invoice = RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "275.79"}],
            recorded_by=user,
        )
        RestaurantReturnService.create_return(
            order.pk,
            {
                items[1].pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.WASTE,
                },
            },
            refund_method=OrderReturn.RefundMethod.CASH,
            reason="Discount, service, and comp reconciliation test",
            user=user,
        )
        return user, order, invoice, payment

    def _assign_kitchen_printer(self):
        printer = RestaurantDevice.objects.create(
            branch=self.branch,
            name="Kitchen printer",
            device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
            ip_address="10.0.0.25",
            function_description="Kitchen tickets",
        )
        self.menu_item.kitchen_printers.add(
            printer,
            through_defaults={"branch": self.branch},
        )
        return printer

    def _login_as_superuser(self):
        user = get_user_model().objects.create_user(
            username="restaurant-admin",
            password="Strong-Unique-Password-927!",
            is_staff=True,
            is_superuser=True,
        )
        self._create_open_till_for_user(user)
        self.client.force_login(user)
        return user

    def _create_user_with_authorities(self, username, authorities):
        role = Role.objects.create(
            company=self.branch.company,
            code=username,
            name_ar="Restaurant cashier",
        )
        for code in authorities:
            permission, _ = Permission.objects.get_or_create(
                code=code,
                defaults={
                    "name_ar": code,
                    "module_name": "POS Authorities",
                },
            )
            RolePermission.objects.create(role=role, permission=permission)
        user = get_user_model().objects.create_user(
            username=username,
            password="test-password",
        )
        UserRole.objects.create(
            user=user,
            role=role,
            branch=self.branch,
        )
        self._create_open_till_for_user(user)
        return user, role

    def _create_user_without_till(self, username, authorities):
        role = Role.objects.create(
            company=self.branch.company,
            code=username,
            name_ar="Restaurant cashier",
        )
        for code in authorities:
            permission, _ = Permission.objects.get_or_create(
                code=code,
                defaults={
                    "name_ar": code,
                    "module_name": "POS Authorities",
                },
            )
            RolePermission.objects.create(role=role, permission=permission)
        user = get_user_model().objects.create_user(
            username=username,
            password="unused-test-password",
        )
        UserRole.objects.create(user=user, role=role, branch=self.branch)
        return user, role

    def _paid_order_for_return(self, cashier, *, quantity="1"):
        recipe_quantity = self.menu_item.recipe_ingredients.get(
            ingredient=self.ingredient,
        ).quantity
        self._add_ingredient_stock(Decimal(quantity) * recipe_quantity)
        order = self._create_ready_dine_in_order(quantity=quantity)
        original_till = TillSession.objects.get(
            opened_by=cashier,
            branch=self.branch,
            status="OPEN",
        )
        order.till_session = original_till
        order.save(update_fields=("till_session",))
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": str(Decimal(quantity) * 120)}],
            recorded_by=cashier,
        )
        order.refresh_from_db()
        return order, order.sales_invoice, order.items.order_by("pk").first()

    def test_dashboard_renders_arabic_labels_and_calendar_locale(self):
        observer, _ = self._create_user_without_till(
            "dashboard-arabic-observer",
            ("dashboard.view",),
        )
        BranchMembership.objects.update_or_create(
            user=observer,
            branch=self.branch,
            defaults={
                "is_active": True,
                "is_default": True,
            },
        )
        self.client.force_login(observer)

        response = self.client.get(
            reverse("restaurant:dashboard"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'lang="ar" dir="rtl"')
        self.assertContains(response, 'data-locale="ar"')
        for translated_label in (
            "لوحة التحكم",
            "نظرة واضحة على نشاط مطعمك",
            "المؤشرات الرئيسية",
            "الطلبات المفتوحة",
            "المدفوعات حسب الطريقة",
            "تحليل أنواع الطلبات",
        ):
            self.assertContains(response, translated_label)

    def test_dashboard_only_authority_can_view_dashboard_but_not_pos(self):
        observer, _ = self._create_user_with_authorities(
            "dashboard-observer",
            ("dashboard.view",),
        )
        BranchMembership.objects.update_or_create(
            user=observer,
            branch=self.branch,
            defaults={
                "is_active": True,
                "is_default": True,
            },
        )
        dine_order = self._create_ready_dine_in_order()
        takeaway_order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "2",
                "modifier_option_ids": [],
            }],
        )
        till = TillSession.objects.filter(
            branch=self.branch,
            status="OPEN",
        ).first()
        if till:
            dine_order.till_session = till
            dine_order.save(update_fields=("till_session",))
            takeaway_order.till_session = till
            takeaway_order.save(update_fields=("till_session",))
        self.client.force_login(observer)

        dashboard_response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(dashboard_response.status_code, 200)
        self.assertContains(dashboard_response, "Order type analysis")
        self.assertContains(dashboard_response, "Top products")
        self.assertContains(dashboard_response, "tb-page-header")
        self.assertContains(dashboard_response, "restaurant-dashboard__top")
        self.assertContains(dashboard_response, "tb-kpi-hero")
        self.assertContains(dashboard_response, "Live")
        self.assertNotContains(dashboard_response, "Needs attention")
        self.assertNotContains(dashboard_response, "vs yesterday")
        self.assertNotContains(dashboard_response, "Welcome to")
        self.assertNotContains(dashboard_response, "dashboard-sidebar-toggle")
        self.assertContains(dashboard_response, "restaurant-dashboard.js")
        self.assertContains(dashboard_response, "restaurant-dashboard.css")
        self.assertContains(dashboard_response, "tb-button--ghost")
        self.assertContains(dashboard_response, "Voided items")
        self.assertNotContains(dashboard_response, "Cash variance on closed tills")
        self.assertNotContains(dashboard_response, 'style="')
        self.assertNotContains(dashboard_response, "Point of Sale")
        self.assertNotContains(
            dashboard_response,
            reverse("voids_returns_report"),
        )
        dashboard_html = dashboard_response.content.decode()
        dashboard_rows = (
            "dashboard-live-strip",
            "dashboard-row-sales-payments",
            "dashboard-row-products-order-types-variance",
            "dashboard-row-recent-sales",
        )
        for row_id in dashboard_rows:
            self.assertIn(f'id="{row_id}"', dashboard_html)
        row_positions = [
            dashboard_html.index(f'id="{row_id}"')
            for row_id in dashboard_rows
        ]
        self.assertEqual(row_positions, sorted(row_positions))
        self.assertLessEqual(
            len(dashboard_response.context["order_products"]),
            10,
        )
        order_type_analysis = {
            row["key"]: row
            for row in dashboard_response.context["order_type_analysis"]
        }
        self.assertEqual(
            order_type_analysis[RestaurantOrder.OrderType.DINE_IN]["order_count"],
            1,
        )
        self.assertEqual(
            order_type_analysis[RestaurantOrder.OrderType.TAKEAWAY]["order_count"],
            1,
        )
        self.assertEqual(
            order_type_analysis[RestaurantOrder.OrderType.TAKEAWAY]["orders_percentage"],
            Decimal("50.0"),
        )
        self.assertEqual(
            self.client.get(reverse("restaurant:pos")).status_code,
            403,
        )

    def test_dashboard_layout_markup_and_currency_presentation(self):
        self._add_ingredient_stock(Decimal("2.0000"))
        user = self._login_as_superuser()
        business_date = timezone.localdate()
        for hour in (10, 15):
            order = self._create_ready_dine_in_order()
            payment, invoice = RestaurantOrderService.record_payment(
                order.pk,
                [{"payment_type": "cash", "amount": "120.00"}],
                recorded_by=user,
            )
            settled_at = timezone.make_aware(
                datetime.combine(business_date, time(hour=hour)),
                timezone.get_current_timezone(),
            )
            SalesInvoice.objects.filter(pk=invoice.pk).update(
                invoice_date=settled_at,
            )

        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        start = html.index('<main class="restaurant-dashboard">')
        end = html.index("</main>", start) + len("</main>")
        parser = _BalancedMarkupParser()
        parser.feed(html[start:end])
        self.assertEqual(parser.errors, [])
        self.assertEqual(parser.stack, [])
        self.assertContains(response, "restaurant-dashboard__top")
        self.assertContains(response, "restaurant-dashboard__kpis")
        self.assertContains(response, "tb-stacked-bar")
        self.assertContains(response, "Amounts in EGP")
        self.assertContains(response, "Business day:")
        self.assertEqual(html.count("EGP"), 1)
        dashboard_sections = (
            "dashboard-live-strip",
            "dashboard-row-sales-payments",
            "dashboard-row-products-order-types-variance",
            "dashboard-row-recent-sales",
        )
        section_positions = [
            html.index(f'id="{section_id}"')
            for section_id in dashboard_sections
        ]
        self.assertEqual(section_positions, sorted(section_positions))
        live_start = html.index('id="dashboard-live-strip"')
        live_end = html.index("</section>", live_start)
        live_html = html[live_start:live_end]
        live_item_positions = [
            live_html.index(label)
            for label in ("Open orders", "Open tills", "Active tables")
        ]
        self.assertEqual(live_item_positions, sorted(live_item_positions))
        dashboard_cards = (
            "dashboard-sales-by-hour",
            "dashboard-payments-by-method",
            "dashboard-top-products",
            "dashboard-order-types",
            "dashboard-till-variance",
            "dashboard-recent-sales",
        )
        card_positions = [
            html.index(f'id="{card_id}"')
            for card_id in dashboard_cards
        ]
        self.assertEqual(card_positions, sorted(card_positions))
        self.assertContains(response, 'id="dashboard-sales-sidebar"')
        self.assertContains(response, 'id="dashboard-products-sidebar"')
        self.assertNotContains(response, 'id="dashboard-needs-attention"')
        self.assertContains(response, "Received by method, before refunds")
        self.assertContains(response, "Open orders")
        self.assertContains(response, "Open tills")
        self.assertContains(response, "Active tables")

    def test_dashboard_orders_count_only_paid_non_void_orders(self):
        RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="DASHBOARD-OPEN-ORDER",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            status=RestaurantOrder.Status.READY,
            financial_status=RestaurantOrder.FinancialStatus.OPEN,
        )
        self._login_as_superuser()

        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["orders_count"], 0)

    def test_dashboard_payments_are_aggregated_from_tender_lines(self):
        user = self._login_as_superuser()
        till = TillSession.objects.get(opened_by=user, status="OPEN")
        amount = Decimal("1906.19")
        invoice = SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no="DASHBOARD-MIXED-TENDER",
            customer=self.customer,
            till_session=till,
            invoice_total=amount,
            net_total=amount,
            payment_type="mixed",
            payment_amount=amount,
            received_amount=amount,
            is_posted=True,
            payment_status="paid",
        )
        order = RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="DASHBOARD-MIXED-TENDER",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            status=RestaurantOrder.Status.COMPLETED,
            financial_status=RestaurantOrder.FinancialStatus.PAID,
            sales_invoice=invoice,
            till_session=till,
            created_by=user,
        )
        payment = RestaurantPayment.objects.create(
            branch=self.branch,
            order=order,
            payment_number="DASHBOARD-MIXED-TENDER-PAY",
            amount=amount,
            received_amount=amount,
            is_final_payment=True,
            recorded_by=user,
            till_session=till,
        )
        for method, tender_amount in (
            ("card", "860.70"),
            ("cash", "860.70"),
            ("card", "140.00"),
            ("cash", "44.79"),
        ):
            RestaurantPaymentTender.objects.create(
                branch=self.branch,
                payment=payment,
                payment_type=method,
                amount=Decimal(tender_amount),
            )

        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {
                row["label"]: (row["amount"], row["percentage"])
                for row in response.context["top_payments"]
            },
            {
                "Card": (Decimal("1000.70"), Decimal("52.5")),
                "Cash": (Decimal("905.49"), Decimal("47.5")),
            },
        )

    def test_dashboard_top_products_rank_by_net_sales_not_quantity(self):
        user = self._login_as_superuser()
        till = TillSession.objects.get(opened_by=user, status="OPEN")
        high_value_product = Product.objects.create(
            company=self.branch.company,
            product_code="DASHBOARD-HIGH-VALUE",
            name="High-value menu item with a long full name",
            category=self.menu_item.product.category,
            selling_price=Decimal("2000.00"),
            is_stock_item=False,
        )
        high_value_menu_item = RestaurantMenuItem.objects.create(
            company=self.branch.company,
            product=high_value_product,
            category=self.menu_item.category,
        )
        for suffix, product, menu_item, quantity in (
            ("HIGH", high_value_product, high_value_menu_item, Decimal("1.00")),
            ("QUANTITY", self.menu_item.product, self.menu_item, Decimal("10.00")),
        ):
            total = quantity * product.selling_price
            invoice = SalesInvoice.objects.create(
                branch=self.branch,
                till_session=till,
                invoice_no=f"DASHBOARD-TOP-{suffix}",
                customer=self.customer,
                invoice_total=total,
                net_total=total,
                payment_type="cash",
                payment_amount=total,
                received_amount=total,
                is_posted=True,
                payment_status="paid",
            )
            order = RestaurantOrder.objects.create(
                branch=self.branch,
                till_session=till,
                order_number=f"DASHBOARD-TOP-{suffix}",
                order_type=RestaurantOrder.OrderType.TAKEAWAY,
                status=RestaurantOrder.Status.COMPLETED,
                financial_status=RestaurantOrder.FinancialStatus.PAID,
                sales_invoice=invoice,
            )
            RestaurantOrderItem.objects.create(
                branch=self.branch,
                order=order,
                menu_item=menu_item,
                item_name=product.name,
                quantity=quantity,
                unit_price=product.selling_price,
            )
            SalesItem.objects.create(
                branch=self.branch,
                invoice=invoice,
                product=product,
                qty=quantity,
                unit_price=product.selling_price,
                line_total=total,
            )

        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["order_products"][0]["product__name"],
            "High-value menu item with a long full name",
        )
        self.assertEqual(
            response.context["order_products"][0]["net_sales"],
            Decimal("2000.00"),
        )

    def test_dashboard_shows_closed_till_variance_detail(self):
        user = self._login_as_superuser()
        till = TillSession.objects.get(opened_by=user, status="OPEN")
        close_till_session(
            till_session_id=till.pk,
            cashier=user,
            closing_amount=Decimal("10.00"),
        )

        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(row["session"].pk, row["variance"]) for row in response.context["cash_variances"]],
            [(till.pk, Decimal("10.00"))],
        )
        self.assertContains(response, "OVER +10.00")
        self.assertContains(response, "tb-kpi--warning")
        self.assertContains(response, "Showing 1 of 1")
        closed_at = timezone.localtime(till.closed_at).strftime(
            "Closed %d %b %H:%M",
        )
        self.assertContains(response, closed_at)

    def test_dashboard_variance_lists_five_latest_but_totals_all_closed_tills(self):
        user = self._login_as_superuser()
        till = TillSession.objects.get(opened_by=user, status="OPEN")
        closed_ids = []
        for index in range(11):
            if index:
                till = self._create_open_till_for_user(user)
            close_till_session(
                till_session_id=till.pk,
                cashier=user,
                closing_amount=Decimal(index + 1),
            )
            closed_ids.append(till.pk)

        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["cash_variance_count"], 11)
        self.assertEqual(response.context["cash_variance_total"], Decimal("66.00"))
        self.assertEqual(
            [row["session"].pk for row in response.context["cash_variances"]],
            list(reversed(closed_ids[-5:])),
        )
        self.assertContains(response, reverse("till_management"))
        self.assertContains(response, "View all tills")
        self.assertContains(response, "11 tills")
        self.assertContains(response, "Showing 5 of 11")

    def test_dashboard_empty_period_has_neutral_void_and_till_variance_states(self):
        self._login_as_superuser()

        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        void_card = html.split('id="dashboard-kpi-voids"', 1)[1].split(
            "</article>",
            1,
        )[0]
        variance_card = html.split(
            'id="dashboard-kpi-cash-variance"',
            1,
        )[1].split("</article>", 1)[0]
        self.assertNotIn("tb-kpi--negative", void_card)
        self.assertIn('class="tb-kpi tb-kpi--neutral"', variance_card)
        self.assertNotIn("tb-kpi--positive", variance_card)
        self.assertNotIn("BALANCED +0.00", variance_card)
        self.assertContains(response, "No closed tills in this period")

    def test_dashboard_zero_variance_is_green_only_for_a_closed_till(self):
        user = self._login_as_superuser()
        till = TillSession.objects.get(opened_by=user, status="OPEN")
        close_till_session(
            till_session_id=till.pk,
            cashier=user,
            closing_amount=Decimal("0.00"),
        )

        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["cash_variance_count"], 1)
        self.assertContains(response, "BALANCED +0.00")
        self.assertContains(response, "tb-kpi--positive")

    def test_orders_search_date_filter_and_exports_cover_all_matches(self):
        self._login_as_superuser()
        today = timezone.localdate()
        RestaurantOrder.objects.bulk_create([
            RestaurantOrder(
                branch=self.branch,
                order_number=f"ORDER-{index:03}",
                order_type=RestaurantOrder.OrderType.TAKEAWAY,
                customer_name="Ada Lovelace",
            )
            for index in range(101)
        ])
        RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="ORDER-OTHER",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            customer_name="Grace Hopper",
        )
        query = {
            "q": "Ada",
            "start_date": today.isoformat(),
            "end_date": today.isoformat(),
        }

        list_response = self.client.get(reverse("restaurant:orders"), query)

        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(list_response.context["total_orders"], 101)
        self.assertEqual(len(list_response.context["orders"]), 100)
        self.assertContains(list_response, "Showing the 100 most recent")
        self.assertNotContains(list_response, "ORDER-OTHER")

        excel_response = self.client.get(
            reverse("restaurant:order_export_excel"),
            query,
        )
        self.assertEqual(excel_response.status_code, 200)
        self.assertIn(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            excel_response["Content-Type"],
        )
        workbook = load_workbook(BytesIO(excel_response.content), read_only=True)
        worksheet = workbook.active
        self.assertEqual(worksheet.max_row, 102)
        exported_order_numbers = {
            row[0].value
            for row in worksheet.iter_rows(min_row=2)
        }
        self.assertIn("ORDER-000", exported_order_numbers)
        self.assertIn("ORDER-100", exported_order_numbers)
        workbook.close()

        pdf_response = self.client.get(
            reverse("restaurant:order_export_pdf"),
            query,
        )
        self.assertEqual(pdf_response.status_code, 200)
        self.assertContains(pdf_response, "ORDER-100")
        self.assertNotContains(pdf_response, "ORDER-OTHER")

    def test_order_list_quick_date_filter_and_invalid_range(self):
        today_order = RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="TODAY-ORDER",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            customer_name="Today Customer",
        )
        older_order = RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="OLDER-ORDER",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            customer_name="Older Customer",
        )
        RestaurantOrder.objects.filter(pk=older_order.pk).update(
            created_at=timezone.now() - timedelta(days=3),
        )
        self._login_as_superuser()

        today_response = self.client.get(
            reverse("restaurant:orders"),
            {"period": "today"},
        )
        self.assertEqual(today_response.status_code, 200)
        self.assertEqual(
            [order.pk for order in today_response.context["orders"]],
            [today_order.pk],
        )

        invalid_response = self.client.get(
            reverse("restaurant:orders"),
            {
                "start_date": (timezone.localdate() + timedelta(days=1)).isoformat(),
                "end_date": timezone.localdate().isoformat(),
            },
        )
        self.assertEqual(invalid_response.status_code, 200)
        self.assertContains(invalid_response, "start date must be on or before")
        self.assertEqual(invalid_response.context["total_orders"], 0)

    def test_order_status_filter_applies_to_list_and_exports(self):
        placed_order = RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="PLACED-ORDER",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            status=RestaurantOrder.Status.PLACED,
            customer_name="Status Customer",
        )
        RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="COMPLETED-ORDER",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            status=RestaurantOrder.Status.COMPLETED,
            customer_name="Status Customer",
        )
        self._login_as_superuser()
        query = {"status": RestaurantOrder.Status.PLACED}

        list_response = self.client.get(reverse("restaurant:orders"), query)

        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(list_response.context["total_orders"], 1)
        self.assertEqual(list_response.context["orders"][0].pk, placed_order.pk)
        self.assertContains(list_response, 'value="placed" selected')

        open_response = self.client.get(
            reverse("restaurant:orders"),
            {"status": RestaurantOrder.LifecycleStatus.OPEN},
        )
        self.assertEqual(open_response.context["total_orders"], 2)
        lifecycle_choice_values = {
            value for value, _label in open_response.context["order_status_choices"]
        }
        self.assertIn(
            RestaurantOrder.LifecycleStatus.PARTIALLY_RETURNED,
            lifecycle_choice_values,
        )

        excel_response = self.client.get(
            reverse("restaurant:order_export_excel"),
            query,
        )
        workbook = load_workbook(BytesIO(excel_response.content), read_only=True)
        worksheet = workbook.active
        self.assertEqual(worksheet.max_row, 2)
        self.assertEqual(worksheet["A2"].value, "PLACED-ORDER")
        workbook.close()

        pdf_response = self.client.get(
            reverse("restaurant:order_export_pdf"),
            query,
        )
        self.assertContains(pdf_response, "PLACED-ORDER")
        self.assertNotContains(pdf_response, "COMPLETED-ORDER")

    def test_order_type_filter_applies_to_list_and_exports(self):
        takeaway_order = RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="TAKEAWAY-ORDER",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            customer_name="Type Customer",
        )
        RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="DELIVERY-ORDER",
            order_type=RestaurantOrder.OrderType.DELIVERY,
            customer_name="Type Customer",
        )
        self._login_as_superuser()
        query = {"order_type": RestaurantOrder.OrderType.TAKEAWAY}

        list_response = self.client.get(reverse("restaurant:orders"), query)

        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(list_response.context["total_orders"], 1)
        self.assertEqual(list_response.context["orders"][0].pk, takeaway_order.pk)
        self.assertContains(list_response, 'value="takeaway" selected')

        excel_response = self.client.get(
            reverse("restaurant:order_export_excel"),
            query,
        )
        workbook = load_workbook(BytesIO(excel_response.content), read_only=True)
        worksheet = workbook.active
        self.assertEqual(worksheet.max_row, 2)
        self.assertEqual(worksheet["A2"].value, "TAKEAWAY-ORDER")
        workbook.close()

        pdf_response = self.client.get(
            reverse("restaurant:order_export_pdf"),
            query,
        )
        self.assertContains(pdf_response, "TAKEAWAY-ORDER")
        self.assertNotContains(pdf_response, "DELIVERY-ORDER")

    def test_device_registration_is_available_only_to_system_admin(self):
        ordinary_user, _ = self._create_user_with_authorities(
            "device-operator",
            ("restaurant.manage_menu",),
        )
        self.client.force_login(ordinary_user)
        denied = self.client.get(reverse("restaurant:device_list"))
        self.assertEqual(denied.status_code, 403)

        self._login_as_superuser()
        response = self.client.post(
            reverse("restaurant:device_create"),
            {
                "name": "Pizza Printer",
                "device_type": RestaurantDevice.DeviceType.KITCHEN_PRINTER,
                "ip_address": "192.168.1.22",
                "function_description": "Print pizza preparation tickets",
                "is_active": "on",
            },
        )

        self.assertRedirects(response, reverse("restaurant:device_list"))
        device = RestaurantDevice.objects.get()
        self.assertEqual(device.branch, self.branch)
        self.assertEqual(device.ip_address, "192.168.1.22")
        self.assertContains(
            self.client.get(reverse("restaurant:device_list")),
            "Print pizza preparation tickets",
        )

    def test_printer_assignment_permission_is_separate_from_menu_access(self):
        printer = RestaurantDevice.objects.create(
            branch=self.branch,
            name="Main Courses Printer",
            device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
            ip_address="192.168.1.21",
            function_description="Main courses",
        )
        operator, _ = self._create_user_with_authorities(
            "menu-operator",
            ("restaurant.manage_menu",),
        )
        self.client.force_login(operator)

        edit_url = reverse(
            "restaurant:menu_item_edit",
            args=(self.menu_item.pk,),
        )
        page = self.client.get(edit_url)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Kitchen printers")

        response = self.client.post(
            edit_url,
            {
                "category": self.menu_item.category_id,
                "selling_price": "120.00",
                "modifier_groups": [],
                "tracks_inventory": "",
                "is_available": "on",
                "display_order": "0",
                "kitchen_printers": [printer.pk],
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.menu_item.kitchen_printers.exists())

    def test_customer_menu_visibility_can_be_edited_independently_of_pos(self):
        manager, _ = self._create_user_with_authorities(
            "digital-menu-pos-manager",
            (
                "restaurant.manage_menu",
                "restaurant.manage_digital_menu",
                "restaurant.manage_orders",
            ),
        )
        self.client.force_login(manager)
        response = self.client.post(
            reverse("restaurant:digital_menu_studio"),
            {
                "theme": "classic",
                "table": str(self.table.pk),
                f"order_{self.menu_item.pk}": "0",
                "action": "publish",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.menu_item.refresh_from_db()
        self.assertTrue(self.menu_item.is_available)
        public_menu = self.client.get(
            reverse(
                "restaurant:customer_menu_view",
                args=(self.table.qr_code_uuid,),
            ),
        )
        self.assertNotContains(public_menu, self.menu_item.product.name)
        pos_response = self.client.get(reverse("restaurant:pos"))
        self.assertContains(pos_response, self.menu_item.product.name)

    def test_qr_order_is_saved_for_business_day_and_visible_for_cashier_review(self):
        setting = SystemSetting.objects.get(company=self.branch.company)
        setting.enable_self_ordering = True
        setting.save(update_fields=("enable_self_ordering",))

        response = self.client.post(
            reverse("restaurant:api_submit_order"),
            data=json.dumps({
                "table_uuid": str(self.table.qr_code_uuid),
                "items": [{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": 2,
                    "modifier_option_ids": [],
                    "notes": "No onions",
                }],
            }),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        order = RestaurantOrder.objects.get(order_number=response.json()["order_number"])
        self.assertEqual(
            response.json()["order_uuid"],
            str(order.tracking_uuid),
        )
        self.assertEqual(
            response.json()["status_url"],
            reverse(
                "restaurant:customer_order_status",
                args=(order.tracking_uuid,),
            ),
        )
        self.assertEqual(order.status, RestaurantOrder.Status.DRAFT)
        self.assertEqual(order.source, RestaurantOrder.Source.QR)
        self.assertEqual(order.table, self.table)
        self.assertEqual(order.business_date, self.open_day.business_date)
        self.assertIsNone(order.till_session)
        self.assertEqual(order.created_by, None)
        self.assertEqual(order.items.get().quantity, Decimal("2"))
        self.assertEqual(order.items.get().unit_price, Decimal("120.00"))
        self.assertEqual(order.items.get().notes, "No onions")
        self.assertTrue(
            AuditLog.objects.filter(
                action="QR_ORDER_SUBMITTED",
                entity_id=order.pk,
                actor__isnull=True,
            ).exists()
        )

        cashier, _role = self._create_user_with_authorities(
            "qr-review-cashier",
            ("restaurant.manage_orders",),
        )
        self.client.force_login(cashier)
        pending_response = self.client.get(
            reverse("restaurant:api_pending_qr_order_count"),
        )
        self.assertEqual(pending_response.status_code, 200)
        self.assertEqual(pending_response.json()["pending_count"], 1)
        pos_response = self.client.get(reverse("restaurant:pos"))
        self.assertContains(pos_response, 'id="pos-pending-qr-badge"')
        self.assertContains(pos_response, ">1</span>", html=False)
        order_list_response = self.client.get(reverse("restaurant:orders"))
        self.assertContains(order_list_response, order.order_number)
        self.assertContains(order_list_response, "QR order · Pending review")

        order.status = RestaurantOrder.Status.PLACED
        order.save(update_fields=("status",))
        sent_pending_response = self.client.get(
            reverse("restaurant:api_pending_qr_order_count"),
        )
        self.assertEqual(
            sent_pending_response.json()["pending_count"],
            0,
        )
        self.assertContains(
            self.client.get(
                reverse("restaurant:order_detail", args=(order.pk,)),
            ),
            "Send to kitchen",
        )

    def test_qr_order_rejects_items_missing_from_published_menu(self):
        setting = SystemSetting.objects.get(company=self.branch.company)
        setting.enable_self_ordering = True
        setting.digital_menu_published_config = {
            "version": 1,
            "theme": "classic",
            "items": {},
        }
        setting.save(update_fields=(
            "enable_self_ordering",
            "digital_menu_published_config",
        ))

        response = self.client.post(
            reverse("restaurant:api_submit_order"),
            data=json.dumps({
                "table_uuid": str(self.table.qr_code_uuid),
                "items": [{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": 1,
                    "modifier_option_ids": [],
                }],
            }),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            RestaurantOrder.objects.filter(
                source=RestaurantOrder.Source.QR,
            ).exists()
        )

    def _create_qr_tracking_order(self):
        return RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.DINE_IN,
            table_id=self.table.pk,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
            source=RestaurantOrder.Source.QR,
            business_date=self.open_day.business_date,
        )

    def _qr_tracking_api_url(self, order):
        return reverse(
            "restaurant:api_customer_order_status",
            args=(order.tracking_uuid,),
        )

    def test_qr_tracking_page_and_api_show_pending_review_and_safe_details(self):
        order = self._create_qr_tracking_order()

        page = self.client.get(
            reverse(
                "restaurant:customer_order_status",
                args=(order.tracking_uuid,),
            ),
        )

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, order.order_number)
        self.assertContains(page, "Table 1")
        self.assertContains(page, "Sample dish")
        self.assertContains(page, "Pending Review")
        self.assertIn("no-store", page.headers["Cache-Control"])

        response = self.client.get(self._qr_tracking_api_url(order))

        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(
            set(response.json()),
            {
                "order_number",
                "table_name",
                "status",
                "status_label",
                "items",
                "cancellation_reason",
                "is_terminal",
            },
        )
        self.assertEqual(response.json()["status"], "pending_review")
        self.assertEqual(response.json()["table_name"], "Table 1")
        self.assertEqual(
            response.json()["items"],
            [{
                "name": "Sample dish",
                "quantity": "1.00",
                "is_voided": False,
            }],
        )

    def test_qr_tracking_api_reports_preparing_then_ready(self):
        order = self._create_qr_tracking_order()
        item = order.items.get()

        RestaurantOrderService.send_to_kitchen(
            order.pk,
            user=self.default_user,
        )
        preparing = self.client.get(self._qr_tracking_api_url(order)).json()
        self.assertEqual(preparing["status"], "preparing")
        self.assertFalse(preparing["is_terminal"])

        item.refresh_from_db()
        item.kitchen_status = RestaurantOrderItem.KitchenStatus.READY
        item.save(update_fields=("kitchen_status",))
        ready = self.client.get(self._qr_tracking_api_url(order)).json()
        self.assertEqual(ready["status"], "ready")
        self.assertTrue(ready["is_terminal"])

    def test_qr_tracking_api_reports_cancellation_reason(self):
        order = self._create_qr_tracking_order()

        RestaurantOrderService.cancel_order(
            order.pk,
            reason="other",
            reason_details="Tracking acceptance test",
            user=self.default_user,
        )

        response = self.client.get(self._qr_tracking_api_url(order))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "cancelled")
        self.assertEqual(response.json()["status_label"], "Cancelled / Voided")
        self.assertEqual(
            response.json()["cancellation_reason"],
            "Other: Tracking acceptance test",
        )
        self.assertTrue(response.json()["is_terminal"])

    def test_qr_tracking_rejects_unknown_and_non_qr_orders(self):
        unknown_uuid = uuid.uuid4()
        unknown_page = self.client.get(
            reverse("restaurant:customer_order_status", args=(unknown_uuid,)),
        )
        unknown_api = self.client.get(
            reverse("restaurant:api_customer_order_status", args=(unknown_uuid,)),
        )
        self.assertEqual(unknown_page.status_code, 404)
        self.assertEqual(unknown_api.status_code, 404)

        pos_order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.DINE_IN,
            created_by=self.default_user,
            table_id=self.table.pk,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        self.assertEqual(
            self.client.get(
                reverse(
                    "restaurant:customer_order_status",
                    args=(pos_order.tracking_uuid,),
                ),
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(self._qr_tracking_api_url(pos_order)).status_code,
            404,
        )

    def test_qr_submission_rejects_disabled_self_ordering_and_missing_open_till(self):
        url = reverse("restaurant:api_submit_order")
        payload = {
            "table_uuid": str(self.table.qr_code_uuid),
            "items": [{
                "menu_item_id": self.menu_item.pk,
                "quantity": 1,
                "modifier_option_ids": [],
            }],
        }

        disabled_response = self.client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(disabled_response.status_code, 403)
        self.assertFalse(RestaurantOrder.objects.exists())

        SystemSetting.objects.filter(company=self.branch.company).update(
            enable_self_ordering=True,
        )
        TillSession.objects.filter(branch=self.branch).delete()
        no_till_response = self.client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(no_till_response.status_code, 409)
        self.assertFalse(RestaurantOrder.objects.exists())

    def test_qr_submission_rejects_invalid_quantity_and_duplicate_open_order(self):
        SystemSetting.objects.filter(company=self.branch.company).update(
            enable_self_ordering=True,
        )
        url = reverse("restaurant:api_submit_order")
        payload = {
            "table_uuid": str(self.table.qr_code_uuid),
            "items": [{
                "menu_item_id": self.menu_item.pk,
                "quantity": 0,
                "modifier_option_ids": [],
            }],
        }
        invalid_response = self.client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(invalid_response.status_code, 400)
        self.assertFalse(RestaurantOrder.objects.exists())

        existing_order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.DINE_IN,
            created_by=self.default_user,
            table_id=self.table.pk,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        duplicate_response = self.client.post(
            url,
            data=json.dumps({
                **payload,
                "items": [{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": 1,
                    "modifier_option_ids": [],
                }],
            }),
            content_type="application/json",
        )
        self.assertEqual(duplicate_response.status_code, 409)
        self.assertIn(
            "You already have an open order",
            duplicate_response.json()["error"],
        )
        self.assertEqual(
            RestaurantOrder.objects.filter(table=self.table).count(),
            1,
        )
        self.assertEqual(existing_order.status, RestaurantOrder.Status.DRAFT)

    def test_qr_submission_validates_required_modifier_selections(self):
        SystemSetting.objects.filter(company=self.branch.company).update(
            enable_self_ordering=True,
        )
        group = MenuModifierGroup.objects.create(
            company=self.branch.company,
            name="Choose a side",
            minimum_selections=1,
            maximum_selections=1,
        )
        option = MenuModifierOption.objects.create(
            company=self.branch.company,
            group=group,
            name="Fries",
            price_delta=Decimal("15.00"),
        )
        self.menu_item.modifier_groups.add(group)
        url = reverse("restaurant:api_submit_order")
        base_payload = {
            "table_uuid": str(self.table.qr_code_uuid),
            "items": [{
                "menu_item_id": self.menu_item.pk,
                "quantity": 1,
                "modifier_option_ids": [],
            }],
        }

        missing_option_response = self.client.post(
            url,
            data=json.dumps(base_payload),
            content_type="application/json",
        )
        self.assertEqual(missing_option_response.status_code, 400)
        self.assertFalse(RestaurantOrder.objects.exists())

        base_payload["items"][0]["modifier_option_ids"] = [option.pk]
        valid_response = self.client.post(
            url,
            data=json.dumps(base_payload),
            content_type="application/json",
        )
        self.assertEqual(valid_response.status_code, 201)
        order = RestaurantOrder.objects.get()
        self.assertEqual(
            order.items.get().selected_modifiers.get().price_delta,
            Decimal("15.00"),
        )

    def test_qr_order_submission_requires_csrf_protection(self):
        SystemSetting.objects.filter(company=self.branch.company).update(
            enable_self_ordering=True,
        )
        client = Client(enforce_csrf_checks=True)
        payload = {
            "table_uuid": str(self.table.qr_code_uuid),
            "items": [{
                "menu_item_id": self.menu_item.pk,
                "quantity": 1,
                "modifier_option_ids": [],
            }],
        }
        url = reverse("restaurant:api_submit_order")

        rejected = client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(rejected.status_code, 403)

        client.get(reverse("restaurant:customer_menu_view", args=(self.table.qr_code_uuid,)))
        csrf_token = client.cookies["csrftoken"].value
        accepted = client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(accepted.status_code, 201)

    def test_manage_menu_authority_can_open_ingredients_when_inventory_is_off(self):
        SystemSetting.objects.filter(company=self.branch.company).update(
            inventory_enabled=False,
        )
        operator, _ = self._create_user_with_authorities(
            "menu-ingredients-operator",
            ("restaurant.manage_menu",),
        )
        BranchMembership.objects.update_or_create(
            user=operator,
            branch=self.branch,
            defaults={"is_active": True, "is_default": True},
        )
        self.client.force_login(operator)

        response = self.client.get(reverse("products"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'href="{reverse("products")}"')
        self.assertContains(response, "Ingredients")

    def test_inventory_off_keeps_menu_routes_and_hides_recipe_controls(self):
        SystemSetting.objects.update(inventory_enabled=False)
        self._login_as_superuser()
        self.assertEqual(
            self.client.get(reverse("restaurant:menu")).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(reverse("restaurant:menu_products")).status_code,
            200,
        )
        for url in (
            reverse("restaurant:recipe_edit", args=(self.menu_item.pk,)),
            reverse(
                "restaurant:recipe_ingredient_delete",
                args=(
                    self.menu_item.pk,
                    self.menu_item.recipe_ingredients.get().pk,
                ),
            ),
        ):
            self.assertEqual(self.client.get(url).status_code, 404)

        edit_url = reverse("restaurant:menu_item_edit", args=(self.menu_item.pk,))
        for url in (
            reverse("restaurant:menu_item_create"),
            edit_url,
        ):
            page = self.client.get(url)
            self.assertNotIn("tracks_inventory", page.context["form"].fields)

        response = self.client.post(edit_url, {
            "category": self.menu_item.category_id,
            "selling_price": "120.00",
            "modifier_groups": [],
            "tracks_inventory": "on",
            "is_available": "on",
            "display_order": "0",
        })
        self.assertEqual(response.status_code, 302)
        self.menu_item.refresh_from_db()
        self.assertTrue(self.menu_item.tracks_inventory)

    @override_settings(RETAIL_SALES_ENABLED=False)
    def test_all_menu_management_get_routes_work_with_inventory_and_retail_off(self):
        SystemSetting.objects.filter(company=self.branch.company).update(
            inventory_enabled=False,
        )
        for route_name in ("restaurant:menu", "restaurant:menu_products"):
            with self.subTest(anonymous_route=route_name):
                response = self.client.get(reverse(route_name))
                self.assertEqual(response.status_code, 302)

        manager, _ = self._create_user_with_authorities(
            "menu-route-manager",
            ("restaurant.manage_menu",),
        )
        group = MenuModifierGroup.objects.create(
            company=self.branch.company,
            name="Menu route modifiers",
            minimum_selections=0,
            maximum_selections=1,
        )
        option = MenuModifierOption.objects.create(
            company=self.branch.company,
            group=group,
            name="Menu route option",
            price_delta=Decimal("0.00"),
        )
        self.client.force_login(manager)
        routes = (
            ("restaurant:menu", ()),
            ("restaurant:menu_products", ()),
            ("restaurant:menu_product_create", ()),
            ("restaurant:menu_products_import", ()),
            ("restaurant:menu_products_import_template", ()),
            ("restaurant:menu_modifiers", ()),
            ("restaurant:menu_combos", ()),
            ("restaurant:combo_create", ()),
            ("restaurant:menu_category_create", ()),
            ("restaurant:family_category_edit", (self.menu_item.category_id,)),
            ("restaurant:major_category_create", ()),
            ("restaurant:menu_item_create", ()),
            ("restaurant:menu_item_edit", (self.menu_item.pk,)),
            ("restaurant:modifier_group_create", ()),
            ("restaurant:modifier_group_edit", (group.pk,)),
            ("restaurant:modifier_option_create", ()),
            ("restaurant:modifier_option_edit", (option.pk,)),
        )
        for route_name, args in routes:
            with self.subTest(route=route_name):
                response = self.client.get(reverse(route_name, args=args))
                self.assertEqual(response.status_code, 200)

        template_response = self.client.get(
            reverse("restaurant:menu_products_import_template"),
        )
        workbook = load_workbook(
            BytesIO(template_response.content),
            read_only=True,
        )
        import_headers = next(
            workbook["Products"].iter_rows(values_only=True),
        )
        self.assertNotIn("Track inventory (Yes/No)", import_headers)
        self.assertEqual(
            self.client.get(
                reverse("restaurant:recipe_edit", args=(self.menu_item.pk,)),
            ).status_code,
            404,
        )

    @override_settings(RETAIL_SALES_ENABLED=False)
    def test_hidden_tracking_post_is_ignored_when_inventory_is_off(self):
        SystemSetting.objects.filter(company=self.branch.company).update(
            inventory_enabled=False,
        )
        manager, _ = self._create_user_with_authorities(
            "menu-tracking-manager",
            ("restaurant.manage_menu",),
        )
        self.client.force_login(manager)
        response = self.client.post(
            reverse("restaurant:menu_product_create"),
            {
                "product_code": "MENU-INVENTORY-OFF",
                "name": "Untracked menu product",
                "category": self.menu_item.category_id,
                "selling_price": "15.00",
                "tracks_inventory": "on",
                "is_available": "on",
                "display_order": "0",
            },
        )

        self.assertEqual(response.status_code, 302)
        created_item = RestaurantMenuItem.objects.get(
            product__product_code="MENU-INVENTORY-OFF",
        )
        self.assertFalse(created_item.tracks_inventory)

    @override_settings(RETAIL_SALES_ENABLED=False)
    def test_inventory_off_import_hides_and_rejects_tracking_column(self):
        SystemSetting.objects.filter(company=self.branch.company).update(
            inventory_enabled=False,
        )
        manager, _ = self._create_user_with_authorities(
            "menu-import-manager",
            ("restaurant.manage_menu",),
        )
        self.client.force_login(manager)
        headers_without_tracking = tuple(
            header
            for header in HEADERS
            if header != "Track inventory (Yes/No)"
        )
        response = self.client.post(
            reverse("restaurant:menu_products_import"),
            {
                "file": _menu_product_upload(
                    [[
                        "MENU-NO-TRACKING-COLUMN",
                        "Untracked imported dish",
                        "Food / Main dishes",
                        20,
                        "Yes",
                        0,
                        "",
                    ]],
                    headers=headers_without_tracking,
                ),
            },
        )

        self.assertRedirects(response, reverse("restaurant:menu_products"))
        imported_item = RestaurantMenuItem.objects.get(
            product__product_code="MENU-NO-TRACKING-COLUMN",
        )
        self.assertFalse(imported_item.tracks_inventory)

        response = self.client.post(
            reverse("restaurant:menu_products_import"),
            {
                "file": _menu_product_upload([[
                    "MENU-HIDDEN-TRACKING-POST",
                    "Tracking must be rejected",
                    "Food / Main dishes",
                    20,
                    "Yes",
                    "Yes",
                    0,
                    "",
                ]]),
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            Product.objects.filter(
                product_code="MENU-HIDDEN-TRACKING-POST",
            ).exists(),
        )

    @override_settings(RETAIL_SALES_ENABLED=False)
    def test_parameterless_get_routes_do_not_404_or_500_with_switches_off(self):
        SystemSetting.objects.filter(company=self.branch.company).update(
            inventory_enabled=False,
        )
        authorities = set(Permission.objects.values_list("code", flat=True))
        authorities.update({
            "dashboard.view",
            "restaurant.access",
            "restaurant.manage_orders",
            "restaurant.manage_menu",
        })
        manager, _ = self._create_user_with_authorities(
            "manager",
            authorities,
        )
        self.client.force_login(manager)
        allowed_404_prefixes = (
            "/inventory/",
            "/purchases/",
            "/reports/inventory/",
            "/reports/cost-adjustments/",
            "/reports/stock-balance/",
            "/reports/low-stock/",
            "/sales/",
        )

        for path in sorted(set(_parameterless_url_paths())):
            if path.startswith(allowed_404_prefixes):
                continue
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertNotIn(
                    response.status_code,
                    (404, 500),
                    f"Unexpected HTTP {response.status_code} for {path}",
                )

    @override_settings(RETAIL_SALES_ENABLED=False)
    def test_dashboard_and_navigation_links_work_with_switches_off(self):
        SystemSetting.objects.filter(company=self.branch.company).update(
            inventory_enabled=False,
        )
        authorities = set(Permission.objects.values_list("code", flat=True))
        authorities.update({
            "dashboard.view",
            "restaurant.access",
            "restaurant.manage_orders",
            "restaurant.manage_menu",
        })
        manager, _ = self._create_user_with_authorities(
            "manager",
            authorities,
        )
        self.client.force_login(manager)
        dashboard = self.client.get(reverse("restaurant:dashboard"))
        self.assertEqual(dashboard.status_code, 200)
        links = _HrefCollector()
        links.feed(dashboard.content.decode())

        paths = {
            urlsplit(href).path
            for href in links.hrefs
            if urlsplit(href).path.startswith("/")
        }
        allowed_404_prefixes = (
            "/inventory/",
            "/purchases/",
            "/reports/inventory/",
            "/reports/cost-adjustments/",
            "/reports/stock-balance/",
            "/reports/low-stock/",
            "/sales/",
        )
        for path in sorted(paths):
            if path.startswith(allowed_404_prefixes):
                continue
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertNotIn(
                    response.status_code,
                    (404, 500),
                    f"Unexpected HTTP {response.status_code} for dashboard/navigation link {path}",
                )

    def test_authorized_menu_item_can_route_to_multiple_printers(self):
        first_printer = RestaurantDevice.objects.create(
            branch=self.branch,
            name="Main Courses Printer",
            device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
            ip_address="192.168.1.21",
            function_description="Main courses",
        )
        second_printer = RestaurantDevice.objects.create(
            branch=self.branch,
            name="Pizza Printer",
            device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
            ip_address="192.168.1.22",
            function_description="Pizza",
        )
        section = RestaurantTableSection.objects.create(
            branch=self.branch,
            name="Sector 3",
        )
        self.table.section = section
        self.table.save(update_fields=("section",))
        self._login_as_superuser()

        edit_page = self.client.get(
            reverse("restaurant:menu_item_edit", args=(self.menu_item.pk,)),
        )
        self.assertContains(edit_page, 'id="id_kitchen_printers_0"')
        self.assertContains(edit_page, 'id="id_kitchen_printers_1"')
        self.assertNotContains(edit_page, '<select name="kitchen_printers"')

        response = self.client.post(
            reverse("restaurant:menu_item_edit", args=(self.menu_item.pk,)),
            {
                "category": self.menu_item.category_id,
                "selling_price": "120.00",
                "modifier_groups": [],
                "tracks_inventory": "",
                "is_available": "on",
                "display_order": "0",
                "kitchen_printers": [first_printer.pk, second_printer.pk],
            },
        )

        self.assertRedirects(response, reverse("restaurant:menu_products"))
        self.assertEqual(
            set(self.menu_item.kitchen_printers.values_list("pk", flat=True)),
            {first_printer.pk, second_printer.pk},
        )
        order = self._create_ready_dine_in_order()
        ticket = order.kitchen_tickets.first()
        routes = list(
            KitchenTicketPrinterRoute.objects.filter(
                ticket_item__ticket=ticket,
            ).select_related("printer")
        )
        self.assertEqual(
            {route.printer_id for route in routes},
            {first_printer.pk, second_printer.pk},
        )
        self.assertEqual(
            KitchenPrintJob.objects.filter(
                ticket=ticket,
                status=KitchenPrintJob.Status.QUEUED,
            ).count(),
            2,
        )
        order_detail = self.client.get(
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertContains(order_detail, "Reprint")
        self.assertContains(order_detail, first_printer.name)
        self.assertContains(order_detail, second_printer.name)

        print_response = self.client.get(
            reverse(
                "restaurant:kitchen_ticket_printer_print",
                args=(order.pk, ticket.pk, first_printer.pk),
            ),
        )
        self.assertEqual(print_response.status_code, 200)
        self.assertContains(print_response, "Main Courses Printer")
        self.assertContains(print_response, "192.168.1.21")
        self.assertContains(print_response, "Section: Sector 3")
        self.assertContains(print_response, "Table: Table 1")
        self.assertContains(print_response, self.menu_item.product.name)
        self.assertNotContains(print_response, "Pizza Printer")

    def test_printer_worker_sends_ticket_and_marks_job_printed(self):
        section = RestaurantTableSection.objects.create(
            branch=self.branch,
            name="Sector 3",
        )
        self.table.section = section
        self.table.save(update_fields=("section",))
        printer = RestaurantDevice.objects.create(
            branch=self.branch,
            name="Main Courses Printer",
            device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
            ip_address="192.168.1.21",
            printer_port=9100,
            function_description="Main courses",
        )
        RestaurantOrderService.update_menu_item(
            self.branch.company,
            self.menu_item,
            kitchen_printers=[printer],
        )
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.DINE_IN,
            table_id=self.table.pk,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "2",
                "modifier_option_ids": [],
            }],
        )
        self.assertEqual(order.table_section_name_snapshot, "Sector 3")
        self.assertEqual(order.table_name_snapshot, "Table 1")
        ticket = RestaurantOrderService.send_to_kitchen(order.pk)
        job = KitchenPrintJob.objects.get(
            ticket=ticket,
        )
        connection = type("FakeConnection", (), {
            "__enter__": lambda self: self,
            "__exit__": lambda self, *args: None,
            "sendall": lambda self, payload: setattr(self, "payload", payload),
        })()
        command = KitchenPrinterWorker(stdout=StringIO(), stderr=StringIO())

        with patch(
            "restaurant.printer.socket.create_connection",
            return_value=connection,
        ) as create_connection:
            self.assertTrue(command.process_one())

        create_connection.assert_called_once_with(("192.168.1.21", 9100), timeout=5)
        self.assertIn(b"KITCHEN ORDER", connection.payload)
        self.assertIn(b"Section: Sector 3", connection.payload)
        self.assertIn(b"Table: Table 1", connection.payload)
        self.assertIn(self.menu_item.product.name.encode("utf-8"), connection.payload)
        self.assertTrue(connection.payload.endswith(b"\x1d\x56\x01"))
        job.refresh_from_db()
        self.assertEqual(job.status, KitchenPrintJob.Status.PRINTED)
        self.assertEqual(job.attempts, 1)

    def test_printer_worker_records_connection_errors_for_retry(self):
        printer = RestaurantDevice.objects.create(
            branch=self.branch,
            name="Unreachable Printer",
            device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
            ip_address="192.168.1.29",
            function_description="Offline test printer",
        )
        RestaurantOrderService.update_menu_item(
            self.branch.company,
            self.menu_item,
            kitchen_printers=[printer],
        )
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        ticket = RestaurantOrderService.send_to_kitchen(order.pk)
        job = KitchenPrintJob.objects.get(ticket=ticket)
        command = KitchenPrinterWorker(stdout=StringIO(), stderr=StringIO())

        with patch(
            "restaurant.printer.socket.create_connection",
            side_effect=OSError("connection refused"),
        ):
            self.assertTrue(command.process_one())

        job.refresh_from_db()
        self.assertEqual(job.status, KitchenPrintJob.Status.FAILED)
        self.assertEqual(job.attempts, 1)
        self.assertIn("connection refused", job.last_error)
        self.assertGreater(job.next_attempt_at, timezone.now())

    def test_new_menu_product_can_be_assigned_to_a_kitchen_printer(self):
        first_printer = RestaurantDevice.objects.create(
            branch=self.branch,
            name="Dessert Printer",
            device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
            ip_address="192.168.1.23",
            function_description="Dessert tickets",
        )
        second_printer = RestaurantDevice.objects.create(
            branch=self.branch,
            name="Beverages Printer",
            device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
            ip_address="192.168.1.24",
            function_description="Beverage tickets",
        )
        self._login_as_superuser()

        create_page = self.client.get(
            reverse("restaurant:menu_product_create"),
        )
        self.assertContains(create_page, 'id="id_kitchen_printers_0"')
        self.assertContains(create_page, 'id="id_kitchen_printers_1"')

        response = self.client.post(
            reverse("restaurant:menu_product_create"),
            {
                "product_code": "DESSERT-001",
                "name": "Chocolate cake",
                "category": self.menu_item.category_id,
                "selling_price": "55.00",
                "modifier_groups": [],
                "tracks_inventory": "",
                "is_available": "on",
                "display_order": "0",
                "kitchen_printers": [first_printer.pk, second_printer.pk],
            },
        )

        self.assertRedirects(response, reverse("restaurant:menu_products"))
        menu_item = RestaurantMenuItem.objects.get(
            product__product_code="DESSERT-001",
        )
        self.assertEqual(
            set(menu_item.kitchen_printers.values_list("pk", flat=True)),
            {first_printer.pk, second_printer.pk},
        )

    def test_existing_inactive_printer_assignment_does_not_block_product_edits(self):
        printer = RestaurantDevice.objects.create(
            branch=self.branch,
            name="Inactive kitchen printer",
            device_type=RestaurantDevice.DeviceType.KITCHEN_PRINTER,
            ip_address="192.168.1.25",
            function_description="Temporarily offline",
        )
        RestaurantOrderService.update_menu_item(
            self.branch.company,
            self.menu_item,
            kitchen_printers=[printer],
        )
        printer.is_active = False
        printer.save(update_fields=("is_active",))
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:menu_item_edit", args=(self.menu_item.pk,)),
            {
                "category": self.menu_item.category_id,
                "selling_price": "125.00",
                "modifier_groups": [],
                "tracks_inventory": "",
                "is_available": "on",
                "display_order": "0",
                "kitchen_printers": [printer.pk],
            },
        )

        self.assertRedirects(response, reverse("restaurant:menu_products"))
        self.assertTrue(
            self.menu_item.kitchen_printers.filter(pk=printer.pk).exists(),
        )
        self.menu_item.product.refresh_from_db()
        self.assertEqual(self.menu_item.product.selling_price, Decimal("125.00"))

    def test_menu_item_remove_is_soft_and_preserves_order_history(self):
        order = self._create_ready_dine_in_order()
        self._login_as_superuser()
        response = self.client.post(
            reverse("restaurant:menu_item_remove", args=(self.menu_item.pk,)),
        )
        self.assertEqual(response.status_code, 302)
        self.menu_item.refresh_from_db()
        self.assertFalse(self.menu_item.is_available)
        self.assertTrue(order.items.filter(menu_item=self.menu_item).exists())

    def test_order_create_view_renders_in_english(self):
        section = RestaurantTableSection.objects.create(
            branch=self.branch,
            name="Outdoor",
        )
        self.table.name = "1"
        self.table.section = section
        self.table.save()
        self._login_as_superuser()

        response = self.client.get(reverse("restaurant:order_create"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "New restaurant order")
        self.assertContains(response, "Choose the service type and add items to the order.")
        self.assertContains(response, "Order type")
        self.assertContains(response, "Outdoor · 1")
        self.assertContains(response, 'id="order-guest-count-field"')
        self.assertContains(response, "css/pages/restaurant-pos.css")
        self.assertContains(response, 'id="pos-search"')
        self.assertContains(response, 'id="pos-categories"')
        self.assertContains(response, 'id="pos-family-sidebar"')
        self.assertContains(response, 'id="pos-family-categories"')
        self.assertContains(response, 'id="pos-menu-grid"')
        self.assertContains(response, 'data-family-color="#0F766E"')
        self.assertContains(response, "Items to add")
        self.assertContains(response, 'data-menu-total')
        self.assertContains(
            response,
            '<span class="pos-count" id="order-create-item-count">0 items</span>',
        )
        self.assertNotContains(response, "menu-category-tabs")

    def test_pos_cart_density_and_panes_use_theme_scrollbars(self):
        stylesheet = (
            Path(__file__).resolve().parent.parent
            / "static/css/pages/restaurant-pos.css"
        ).read_text()

        self.assertIn("grid-template-columns: repeat(4, minmax(0, 1fr))", stylesheet)
        self.assertIn(".pos-fields > .pos-customer", stylesheet)
        self.assertIn(".pos-fields > .pos-discount-field", stylesheet)
        self.assertIn(".pos-cart-empty[hidden]", stylesheet)
        self.assertIn(".pos-line-main", stylesheet)
        self.assertIn(".pos-line-detail", stylesheet)
        self.assertIn("min-height: 40px", stylesheet)
        self.assertIn(".pos-fields > .pos-order-type", stylesheet)
        self.assertIn("#pos-search:-webkit-autofill", stylesheet)
        self.assertNotIn("@media (min-width: 701px) and (max-height: 1040px)", stylesheet)
        self.assertIn("min-height: calc(100dvh - var(--tb-shell-topbar-height))", stylesheet)
        self.assertIn("height: auto;", stylesheet)
        self.assertIn("overflow: visible;", stylesheet)
        cart_lines_rules = stylesheet.split(".pos-cart-lines {", 1)[1].split("}", 1)[0]
        self.assertNotIn("max-height", cart_lines_rules)
        self.assertNotIn("overflow", cart_lines_rules)
        cart_rules = stylesheet.split(".pos-cart {", 1)[1].split("}", 1)[0]
        self.assertNotIn("overflow", cart_rules)
        for selector in (
            ".pos-menu-grid {",
            ".pos-family-categories {",
            ".pos-family-sidebar {",
        ):
            rules = stylesheet.split(selector, 1)[1].split("}", 1)[0]
            self.assertNotIn("overflow", rules)

        root = Path(__file__).resolve().parent.parent
        picker_template = (root / "templates/restaurant/_pos_menu_picker.html").read_text()
        self.assertIn('id="pos-search" type="search" autocomplete="off"', picker_template)
        name_rules = stylesheet.split(".pos-item-name {", 1)[1].split("}", 1)[0]
        self.assertNotIn("line-clamp", name_rules)
        self.assertNotIn("text-overflow", name_rules)
        pos_template = (root / "templates/restaurant/pos.html").read_text()
        self.assertIn("countNode.textContent = `${count} items`", pos_template)
        self.assertNotIn("|| currency", pos_template)
        self.assertIn('class="pos-cart-footer"', pos_template)
        self.assertIn('id="pos-submit"', pos_template)
        order_form = (root / "templates/restaurant/order_form.html").read_text()
        self.assertIn("count.textContent = `${itemCount} items`", order_form)
        self.assertIn('class="pos-cart-footer order-create-footer"', order_form)
        self.assertIn('id="order-create-submit"', order_form)

    def test_shared_header_scrolls_with_reserved_shell_space(self):
        stylesheet = (
            Path(__file__).resolve().parent.parent
            / "static/css/theme.css"
        ).read_text()
        shell_rules = stylesheet.split(".tb-shell {", 1)[1].split("}", 1)[0]
        topbar_rules = stylesheet.split(".topbar {", 1)[1].split("}", 1)[0]
        mobile_rules = stylesheet.split("@media (max-width: 700px)", 1)[1]
        mobile_content_rules = (
            mobile_rules.split(".content {", 1)[1].split("}", 1)[0]
        )

        self.assertIn("position: relative;", shell_rules)
        self.assertIn("padding-top: var(--tb-shell-topbar-height);", shell_rules)
        self.assertIn("position: absolute;", topbar_rules)
        self.assertNotIn("position: fixed;", topbar_rules)
        self.assertIn(
            "padding-top: var(--tb-shell-topbar-height);",
            mobile_content_rules,
        )

    def test_takeaway_order_can_be_created_with_arabic_customer_input(self):
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:order_create"),
            {
                "order_type": RestaurantOrder.OrderType.TAKEAWAY,
                "table": "",
                "customer_name": "\u0645\u062d\u0645\u062f",
                "customer_phone": "",
                "delivery_address": "",
                "notes": "No onions",
                "lines_json": json.dumps([{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                }]),
            },
        )

        order = RestaurantOrder.objects.get()
        self.assertRedirects(
            response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertEqual(order.customer_name, "\u0645\u062d\u0645\u062f")
        self.assertEqual(order.created_by.username, "restaurant-admin")
        self.assertEqual(order.items.count(), 1)

    def test_delivery_order_form_requires_a_delivery_address(self):
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:order_create"),
            {
                "order_type": RestaurantOrder.OrderType.DELIVERY,
                "table": "",
                "customer_name": "Customer",
                "customer_phone": "123456",
                "delivery_address": "",
                "notes": "",
                "lines_json": json.dumps([{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                }]),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a delivery address.")
        self.assertFalse(RestaurantOrder.objects.exists())

    def test_order_create_view_requires_manage_orders_authority(self):
        user = get_user_model().objects.create_user(
            username="unauthorized-restaurant-user",
            password="Strong-Unique-Password-927!",
        )
        self.client.force_login(user)

        response = self.client.get(reverse("restaurant:order_create"))

        self.assertEqual(response.status_code, 403)

    def test_restaurant_pos_displays_menu_and_requires_order_authority(self):
        self._login_as_superuser()

        response = self.client.get(reverse("restaurant:pos"))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["form"].fields["customer"].required)
        self.assertContains(response, "Point of Sale")
        self.assertNotContains(response, 'id="pos-sidebar-toggle"')
        self.assertNotContains(response, "Hide sidebar")
        self.assertContains(response, "Dark mode")
        self.assertContains(response, "tb-shell")
        self.assertContains(response, "tb-user")
        self.assertContains(response, "tb-logout")
        self.assertEqual(response.content.decode().count("theme-toggle"), 1)
        self.assertNotContains(response, "cashbox-topbar-button")
        self.assertNotContains(response, reverse("cashbox_management"))
        self.assertContains(response, "css/tokens.css")
        self.assertContains(response, "css/bootstrap-icons.css")
        self.assertContains(response, "css/restaurant-theme.css")
        self.assertContains(response, "css/pages/restaurant-pos.css")
        self.assertContains(response, "js/theme.js")
        self.assertContains(response, "restaurant-menu-picker.js")
        self.assertContains(response, "Sample dish")
        self.assertContains(response, 'id="pos-guest-count-field"')
        self.assertContains(response, "Select a major category")
        self.assertContains(response, "tb-button--primary")
        self.assertContains(response, "tb-button--secondary")
        self.assertContains(response, "tb-card")
        self.assertContains(response, 'id="pos-family-categories"')
        self.assertContains(response, 'id="pos-family-sidebar"')
        self.assertContains(response, 'aria-label="Major categories"')
        self.assertContains(response, 'aria-label="Family categories"')
        picker_script = (
            Path(__file__).resolve().parent.parent
            / "static/js/restaurant-menu-picker.js"
        ).read_text()
        self.assertIn("Select a family category", picker_script)
        self.assertIn("family-product-active", picker_script)
        self.assertIn("majorCategory.families.forEach", picker_script)
        self.assertIn("card.dataset.categoryId === activeFamilyCategory", picker_script)
        self.assertIn("— Products", picker_script)
        self.assertContains(response, f'href="{reverse("restaurant:orders")}"')
        self.assertContains(response, f'href="{reverse("restaurant:tables")}"')
        self.assertNotContains(
            response,
            f'class="btn btn-outline-secondary" href="{reverse("restaurant:dashboard")}"',
        )
        self.assertNotContains(response, 'id="pos-nav-back"')
        self.assertContains(response, 'data-major-category="Food"')
        self.assertContains(response, 'data-family-category="Main dishes"')
        self.assertContains(response, "order_type")
        self.assertContains(response, "customer")
        self.assertContains(response, "pos-search-field")
        self.assertContains(response, "pos-remove-selected")
        self.assertContains(
            response,
            '<span class="pos-count" id="pos-item-count">0 items</span>',
        )
        self.assertNotRegex(response.content.decode(), r"[\u0600-\u06FF]")
        self.assertNotContains(response, "Customer name")
        self.assertNotContains(response, "Customer phone")
        self.assertNotContains(response, 'href="/pos/"')

        self.client.logout()
        user = get_user_model().objects.create_user(
            username="restaurant-pos-viewer",
            password="test-password",
        )
        self.client.force_login(user)

        response = self.client.get(reverse("restaurant:pos"))

        self.assertEqual(response.status_code, 403)

    def test_restaurant_pos_switches_selected_labels_to_arabic(self):
        self._login_as_superuser()
        pos_url = reverse("restaurant:pos")

        switch_response = self.client.post(
            reverse("set_language"),
            {"language": "ar", "next": pos_url},
        )

        self.assertRedirects(switch_response, pos_url)
        response = self.client.get(pos_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-orders-label="الطلبات"')
        for translated_label in (
            "نقطة البيع",
            "الطلبات",
            "الطاولات",
            "الطلب الحالي",
            "لا توجد أصناف في الطلب حتى الآن.",
            "البحث في القائمة",
            "ابحث عن الأصناف...",
            "البحث حسب",
            "جميع الحقول",
            "الاسم",
            "الباركود",
            "الرمز",
            "المجموع الفرعي",
            "الخصم",
            "ضريبة القيمة المضافة",
            "الإجمالي",
            "إرسال الأصناف الجديدة إلى المطبخ",
        ):
            self.assertContains(response, translated_label)

    def test_restaurant_pos_displays_product_image_thumbnail(self):
        self.menu_item.product.image = "products/sample-dish.png"
        self.menu_item.product.save(update_fields=("image",))
        self._login_as_superuser()

        response = self.client.get(reverse("restaurant:pos"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'src="/media/products/sample-dish.png"')
        self.assertContains(response, 'class="pos-item-image"')

    def test_product_edit_uploads_image_for_pos(self):
        self._login_as_superuser()
        image_buffer = BytesIO()
        Image.new("RGB", (4, 4), color="blue").save(image_buffer, format="PNG")

        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                response = self.client.post(
                    reverse(
                        "product_edit",
                        args=(self.menu_item.product_id,),
                    ),
                    {
                        "product_code": "MENU-1",
                        "barcode": "",
                        "stock_unit": "each",
                        "name": "Sample dish",
                        "major_category": str(self.menu_item.category.major_category_id),
                        "category": str(self.menu_item.category_id),
                        "purchase_price": "0.00",
                        "selling_price": "120.00",
                        "minimum_stock": "0",
                        "is_active": "on",
                        "image": SimpleUploadedFile(
                            "sample-dish.png",
                            image_buffer.getvalue(),
                            content_type="image/png",
                        ),
                    },
                )

                self.assertEqual(response.status_code, 302)
                self.menu_item.product.refresh_from_db()
                self.assertEqual(
                    self.menu_item.product.image.name,
                    "products/sample-dish.png",
                )

                pos_response = self.client.get(reverse("restaurant:pos"))

                self.assertContains(
                    pos_response,
                    'src="/media/products/sample-dish.png"',
                )

    def test_pos_templates_use_shared_tokens_and_native_accessible_dialogs(self):
        self._login_as_superuser()
        response = self.client.get(reverse("restaurant:pos"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<dialog id="pos-modifier-config"',
        )
        self.assertContains(response, 'class="tb-dialog')
        self.assertContains(response, "aria-labelledby=")
        self.assertContains(response, 'id="pos-discount-manager-approval"')
        self.assertContains(response, 'for="id_manager_username"')
        self.assertContains(response, 'for="id_manager_pin"')
        self.assertContains(response, 'type="password"')
        self.assertContains(response, 'autocomplete="off"')
        self.assertContains(response, 'inputmode="numeric"')

        root = Path(__file__).resolve().parent.parent
        screen_templates = (
            root / "templates/restaurant/pos.html",
            root / "templates/restaurant/order_form.html",
            root / "templates/restaurant/_pos_menu_picker.html",
            root / "templates/restaurant/payment.html",
        )
        for template_path in screen_templates:
            source = template_path.read_text()
            self.assertNotIn("<style", source, str(template_path))
            self.assertNotRegex(
                source,
                r"\sstyle\s*=",
                str(template_path),
            )

        order_form = screen_templates[1].read_text()
        self.assertIn(
            'class="tb-alert tb-alert--danger menu-picker-error"',
            order_form,
        )

        menu_picker = screen_templates[2].read_text()
        self.assertIn('id="pos-menu-grid"', menu_picker)
        self.assertIn('id="pos-family-categories"', menu_picker)
        self.assertIn('<dialog class="tb-dialog menu-item-options"', menu_picker)
        self.assertIn('aria-label="Customize ', menu_picker)
        self.assertIn(
            'for="menu-item-quantity-{{ menu_item.pk }}"',
            menu_picker,
        )
        self.assertIn("autofocus", menu_picker)
        self.assertIn("tb-checkbox-label", menu_picker)
        self.assertIn("dialog.showModal()", order_form)
        self.assertIn('input.className = "tb-checkbox"', screen_templates[0].read_text())

        payment_template = screen_templates[3].read_text()
        self.assertIn(
            'row.className = "restaurant-payment__tender-row"',
            payment_template,
        )
        self.assertIn(
            "tb-form-control tender-amount restaurant-payment__amount",
            payment_template,
        )

        stylesheet = (
            root / "static/css/pages/restaurant-pos.css"
        ).read_text()
        self.assertIn(".pos-cart-lines:empty", stylesheet)
        self.assertIn(".restaurant-payment__payment-summary", stylesheet)
        self.assertIn(".restaurant-payment__tender-row > *", stylesheet)
        self.assertIn("min-height: 44px", stylesheet)
        self.assertNotRegex(
            stylesheet,
            r"#[0-9a-fA-F]{3,8}\b|\b(?:rgb|hsl)a?\s*\(",
        )
        self.assertNotRegex(
            stylesheet,
            r"font-size\s*:\s*[\d.]+(?:px|rem|em|%)\b|font\s*:[^;]*\b[\d.]+(?:px|rem|em|%)\b",
        )

    def test_pos_renders_user_entered_arabic_menu_name_with_auto_direction(self):
        self._login_as_superuser()
        product = self.menu_item.product
        product.name = "فلافل"
        product.selling_price = Decimal("1234.50")
        product.save(update_fields=["name", "selling_price"])

        response = self.client.get(reverse("restaurant:pos"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<span class="pos-item-name" dir="auto">فلافل</span>',
        )
        self.assertContains(response, "1,234.50")

    def test_cashbox_management_is_not_exposed_in_the_global_topbar(self):
        cashier, _ = self._create_user_with_authorities(
            "restaurant-cashier-no-till",
            ("restaurant.manage_orders", "restaurant.manage_tables"),
        )
        BranchMembership.objects.update_or_create(
            user=cashier,
            branch=self.branch,
            defaults={
                "is_active": True,
                "is_default": True,
            },
        )
        self.client.force_login(cashier)

        response = self.client.get(reverse("restaurant:pos"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "cashbox-topbar-button")
        self.assertNotContains(response, reverse("cashbox_management"))

    def test_add_table_section_creates_numbered_tables(self):
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:table_section_create"),
            {"name": "Outdoor", "number_of_tables": 20},
        )

        self.assertRedirects(response, reverse("restaurant:tables"))
        section = RestaurantTableSection.objects.get(
            branch=self.branch,
            name="Outdoor",
        )
        tables = list(section.tables.order_by("name"))
        self.assertEqual(len(tables), 20)
        self.assertEqual(
            sorted(int(table.name) for table in tables),
            list(range(1, 21)),
        )
        self.assertTrue(all(table.capacity == 2 for table in tables))

    def test_order_list_renders_orders_without_a_table(self):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        self._login_as_superuser()

        response = self.client.get(reverse("restaurant:orders"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, order.order_number)

    def test_operations_screens_render_shared_theme_layouts(self):
        self._login_as_superuser()

        pages = (
            (
                reverse("restaurant:orders"),
                ("ops-screen ops-orders", "ops-filter-form", "tb-table ops-orders-table"),
            ),
            (
                reverse("restaurant:tables"),
                ("ops-screen ops-tables-page", "table-grid", "tb-badge--success"),
            ),
            (
                reverse("restaurant:modified_discounts"),
                ("ops-screen ops-discounts", "ops-discounts-layout", "Discount definitions"),
            ),
            (
                reverse("restaurant:table_edit", args=(self.table.pk,)),
                ("ops-screen ops-form-layout", "Save changes", "Remove Table"),
            ),
            (
                reverse("restaurant:table_section_create"),
                ("ops-screen ops-form-layout", "Add section", "number_of_tables"),
            ),
        )
        for url, expected_content in pages:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                for content in expected_content:
                    self.assertContains(response, content)

        section = RestaurantTableSection.objects.create(
            branch=self.branch,
            name="Presentation section",
        )
        response = self.client.get(
            reverse("restaurant:table_section_edit", args=(section.pk,)),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "ops-form-layout")
        self.assertContains(response, "Rename or remove Presentation section.")
        self.assertContains(response, "Delete section")

    def test_section_cannot_be_renamed_or_deleted_while_a_table_is_occupied(self):
        section = RestaurantTableSection.objects.create(
            branch=self.branch,
            name="Patio",
        )
        self.table.section = section
        self.table.save()
        self._create_ready_dine_in_order()
        self._login_as_superuser()

        response = self.client.get(
            reverse("restaurant:table_section_edit", args=(section.pk,)),
        )
        self.assertRedirects(response, reverse("restaurant:tables"))
        response = self.client.post(
            reverse("restaurant:table_section_edit", args=(section.pk,)),
            {"name": "Renamed"},
        )
        self.assertRedirects(response, reverse("restaurant:tables"))
        response = self.client.post(
            reverse("restaurant:table_section_edit", args=(section.pk,)),
            {"action": "delete"},
        )
        self.assertRedirects(response, reverse("restaurant:tables"))

        section.refresh_from_db()
        self.table.refresh_from_db()
        self.assertEqual(section.name, "Patio")
        self.assertEqual(self.table.section_id, section.pk)
        self.assertTrue(self.table.is_active)

    def test_section_can_be_renamed_and_deleted_without_losing_order_history(self):
        section = RestaurantTableSection.objects.create(
            branch=self.branch,
            name="Patio",
        )
        self.table.section = section
        self.table.save()
        historical_table_name = self.table.name
        order = self._create_ready_dine_in_order()
        RestaurantOrder.objects.filter(pk=order.pk).update(
            status=RestaurantOrder.Status.COMPLETED,
        )
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:table_section_edit", args=(section.pk,)),
            {"name": "Terrace"},
        )
        self.assertRedirects(response, reverse("restaurant:tables"))
        section.refresh_from_db()
        self.assertEqual(section.name, "Terrace")

        response = self.client.post(
            reverse("restaurant:table_section_edit", args=(section.pk,)),
            {"action": "delete"},
        )
        self.assertRedirects(response, reverse("restaurant:tables"))

        self.table.refresh_from_db()
        order.refresh_from_db()
        self.assertFalse(RestaurantTableSection.objects.filter(pk=section.pk).exists())
        self.assertIsNone(self.table.section_id)
        self.assertFalse(self.table.is_active)
        self.assertEqual(order.table_id, self.table.pk)
        self.assertEqual(order.table_name_snapshot, historical_table_name)
        self.assertEqual(order.table_section_name_snapshot, "Patio")

    def test_section_and_table_order_can_be_rearranged(self):
        section_a = RestaurantTableSection.objects.create(
            branch=self.branch,
            name="A",
            display_order=0,
        )
        section_b = RestaurantTableSection.objects.create(
            branch=self.branch,
            name="B",
            display_order=1,
        )
        table_a = RestaurantTable.objects.create(
            branch=self.branch,
            section=section_a,
            name="A",
            display_order=0,
        )
        table_b = RestaurantTable.objects.create(
            branch=self.branch,
            section=section_a,
            name="B",
            display_order=1,
        )
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:reorder_table_sections"),
            data=json.dumps({"section_ids": [section_b.pk, section_a.pk]}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        section_a.refresh_from_db()
        section_b.refresh_from_db()
        self.assertEqual((section_b.display_order, section_a.display_order), (0, 1))

        response = self.client.post(
            reverse("restaurant:reorder_section_tables"),
            data=json.dumps({
                "section_id": section_a.pk,
                "table_ids": [table_b.pk, table_a.pk],
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        table_a.refresh_from_db()
        table_b.refresh_from_db()
        self.assertEqual((table_b.display_order, table_a.display_order), (0, 1))

        response = self.client.get(reverse("restaurant:tables"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [row[0].pk for row in response.context["sections"][1]["table_rows"]],
            [table_b.pk, table_a.pk],
        )
        self.assertEqual(
            [item.pk for item in response.context["section_options"]],
            [section_b.pk, section_a.pk],
        )
        self.assertContains(response, 'id="save-table-order"')
        self.assertContains(response, 'id="save-table-order" type="button" disabled')
        self.assertContains(response, "Save layout")

        response = self.client.post(
            reverse("restaurant:reorder_section_tables"),
            data=json.dumps({
                "section_id": section_a.pk,
                "table_ids": [table_a.pk],
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 409)

    def test_section_management_and_reordering_require_table_authority(self):
        user = get_user_model().objects.create_user(
            username="table-section-viewer",
            email="table-section-viewer@example.com",
            password="table-section-viewer-password",
        )
        self.client.force_login(user)

        edit_response = self.client.get(
            reverse("restaurant:table_section_edit", args=(1,)),
        )
        reorder_response = self.client.post(
            reverse("restaurant:reorder_table_sections"),
            data=json.dumps({"section_ids": []}),
            content_type="application/json",
        )

        self.assertEqual(edit_response.status_code, 403)
        self.assertEqual(reorder_response.status_code, 403)

    def test_add_edit_and_delete_table_in_a_section(self):
        section = RestaurantTableSection.objects.create(
            branch=self.branch,
            name="Patio",
        )
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:section_table_create", args=(section.pk,)),
            {"name": "1", "capacity": 4},
        )
        self.assertRedirects(response, reverse("restaurant:tables"))
        table = section.tables.get(name="1")

        response = self.client.post(
            reverse("restaurant:table_edit", args=(table.pk,)),
            {"name": "VIP", "capacity": 6},
        )
        self.assertRedirects(response, reverse("restaurant:tables"))
        table.refresh_from_db()
        self.assertEqual(table.name, "VIP")
        self.assertEqual(table.capacity, 6)

        response = self.client.post(
            reverse("restaurant:table_edit", args=(table.pk,)),
            {"action": "delete"},
        )
        self.assertRedirects(response, reverse("restaurant:tables"))
        table.refresh_from_db()
        self.assertFalse(table.is_active)

    def test_table_with_open_order_cannot_be_edited_or_removed(self):
        order = self._create_ready_dine_in_order()
        original_table_name = self.table.name
        original_capacity = self.table.capacity
        self._login_as_superuser()

        response = self.client.get(
            reverse("restaurant:table_edit", args=(self.table.pk,)),
        )
        self.assertRedirects(response, reverse("restaurant:tables"))

        response = self.client.post(
            reverse("restaurant:table_edit", args=(self.table.pk,)),
            {"name": "Changed", "capacity": 8},
        )
        self.assertRedirects(response, reverse("restaurant:tables"))
        self.table.refresh_from_db()
        self.assertEqual(self.table.name, original_table_name)
        self.assertEqual(self.table.capacity, original_capacity)

        response = self.client.post(
            reverse("restaurant:table_edit", args=(self.table.pk,)),
            {"action": "delete"},
        )

        self.assertRedirects(response, reverse("restaurant:tables"))
        self.assertTrue(RestaurantTable.objects.filter(pk=self.table.pk).exists())
        self.table.refresh_from_db()
        order.refresh_from_db()
        self.assertTrue(self.table.is_active)
        self.assertEqual(order.table_id, self.table.pk)
        self.assertEqual(order.table_name_snapshot, original_table_name)
        response = self.client.get(reverse("restaurant:tables"))
        self.assertContains(response, f"table-card is-occupied")
        self.assertIn(
            (self.table, order),
            response.context["unassigned_tables"],
        )
        self.assertNotContains(response, f'href="{reverse("restaurant:table_edit", args=(self.table.pk,))}"')

        RestaurantOrder.objects.filter(pk=order.pk).update(
            status=RestaurantOrder.Status.COMPLETED,
        )
        response = self.client.post(
            reverse("restaurant:table_edit", args=(self.table.pk,)),
            {"action": "delete"},
        )
        self.assertRedirects(response, reverse("restaurant:tables"))
        self.table.refresh_from_db()
        self.assertFalse(self.table.is_active)

        response = self.client.get(reverse("restaurant:tables"))
        self.assertEqual(response.context["unassigned_tables"], [])

    def test_renaming_table_preserves_existing_order_table_name(self):
        order = self._create_ready_dine_in_order()
        original_table_name = self.table.name
        RestaurantOrder.objects.filter(pk=order.pk).update(
            status=RestaurantOrder.Status.COMPLETED,
        )
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:table_edit", args=(self.table.pk,)),
            {"name": "Renamed table", "capacity": self.table.capacity},
        )

        self.assertRedirects(response, reverse("restaurant:tables"))
        self.table.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(self.table.name, "Renamed table")
        self.assertEqual(order.table_name_snapshot, original_table_name)

    def test_table_management_requires_add_and_edit_authority(self):
        user = get_user_model().objects.create_user(
            username="table-manager-without-authority",
            email="table-manager@example.com",
            password="test-password",
        )
        self.client.force_login(user)

        response = self.client.get(reverse("restaurant:table_section_create"))

        self.assertEqual(response.status_code, 403)

    def test_pos_defaults_to_all_items_and_first_family_for_selected_category(self):
        source = (
            Path(__file__).resolve().parent.parent
            / "static/js/restaurant-menu-picker.js"
        ).read_text()

        self.assertIn('let activeMajorCategory = "";', source)
        self.assertIn('let activeFamilyCategory = "";', source)
        self.assertIn(
            "activeFamilyCategory = category.families.keys().next().value || \"\";",
            source,
        )
        self.assertIn("No items in this category", source)

    def test_pos_data_colors_keep_reference_mapping_and_contrast(self):
        from restaurant.pos_colors import (
            FAMILY_COLOR_PALETTE,
            contrast_ratio,
            major_category_color,
            mix_hex_color,
            readable_foreground,
        )

        self.assertEqual(major_category_color("All items"), "#1D4ED8")
        self.assertEqual(major_category_color("Food"), "#C2410C")
        self.assertEqual(major_category_color("Beverages"), "#0E7490")
        self.assertIsNone(major_category_color("Retail"))
        self.assertEqual(readable_foreground("#2563EB"), "white")
        self.assertEqual(readable_foreground("#FDE68A"), "black")
        self.assertIsNone(readable_foreground("not-a-colour"))

        themes = (
            ("#101828", "#FFFFFF"),
            ("#EEF1FA", "#131A2E"),
        )
        ink = {"black": "#000000", "white": "#FFFFFF"}
        for color in FAMILY_COLOR_PALETTE:
            foreground = readable_foreground(color)
            self.assertIsNotNone(foreground)
            self.assertGreaterEqual(
                contrast_ratio(color, ink[foreground]),
                4.5,
            )
            for text, surface in themes:
                label_color = mix_hex_color(color, text, 0.55)
                surface_color = mix_hex_color(color, surface, 0.14)
                self.assertGreaterEqual(
                    contrast_ratio(label_color, surface_color),
                    4.5,
                )

    def test_pos_picker_uses_reference_colour_data_and_vertical_family_pane(self):
        self._login_as_superuser()
        response = self.client.get(reverse("restaurant:pos"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="pos-family-sidebar"')
        self.assertContains(response, 'id="pos-family-categories"')
        self.assertContains(response, 'data-family-color="#0F766E"')
        self.assertContains(response, 'data-major-color="#C2410C"')
        self.assertContains(response, 'data-family-foreground="white"')
        self.assertContains(response, 'data-major-foreground="white"')
        self.assertContains(response, "restaurant-menu-picker.js")
        self.assertContains(response, 'family-color-')

        root = Path(__file__).resolve().parent.parent
        stylesheet = (root / "static/css/pages/restaurant-pos.css").read_text()
        picker_script = (root / "static/js/restaurant-menu-picker.js").read_text()
        self.assertIn("grid-template-columns: minmax(0, 1fr) 200px", stylesheet)
        self.assertIn("min-height: 104px", stylesheet)
        self.assertNotIn("overflow-y: auto", stylesheet)
        self.assertNotIn("min-height: 780px", stylesheet)
        self.assertNotIn("@media (min-width: 701px) and (max-height: 1040px)", stylesheet)
        self.assertIn(".pos-cart-footer", stylesheet)
        self.assertIn("position: sticky;", stylesheet)
        self.assertIn("bottom: 0;", stylesheet)
        self.assertIn('style.setProperty("--item-color", color)', picker_script)
        template = (root / "templates/restaurant/pos.html").read_text()
        self.assertNotRegex(
            template,
            r'\sstyle\s*=\s*"(?!\s*--item-color:)',
        )

    def test_tables_page_filters_to_selected_section(self):
        patio = RestaurantTableSection.objects.create(
            branch=self.branch,
            name="Outdoor",
        )
        indoor = RestaurantTableSection.objects.create(
            branch=self.branch,
            name="Indoor",
        )
        RestaurantTable.objects.create(
            branch=self.branch,
            section=patio,
            name="Patio table",
        )
        RestaurantTable.objects.create(
            branch=self.branch,
            section=indoor,
            name="Indoor table",
        )
        self._login_as_superuser()

        response = self.client.get(
            reverse("restaurant:tables"),
            {"section": patio.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_section"], patio)
        self.assertContains(response, "Outdoor · Table Patio table")
        self.assertNotContains(response, "Indoor table")
        self.assertContains(
            response,
            f'href="{reverse("restaurant:tables")}?section={indoor.pk}"',
        )

    def test_table_qr_image_is_png_with_the_current_host_menu_url(self):
        manager, _ = self._create_user_with_authorities(
            "table-qr-image-manager",
            ("restaurant.manage_tables",),
        )
        self.client.force_login(manager)
        expected_menu_url = (
            f"http://testserver"
            f"{reverse('restaurant:customer_menu_view', args=(self.table.qr_code_uuid,))}"
        )

        with patch.object(
            restaurant_views,
            "_generate_table_qr_png",
            wraps=restaurant_views._generate_table_qr_png,
        ) as generate_qr:
            response = self.client.get(
                reverse("restaurant:table_qr_image", args=(self.table.pk,)),
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")
        image = Image.open(BytesIO(response.content))
        self.assertEqual(image.format, "PNG")
        image.verify()
        generate_qr.assert_called_once_with(expected_menu_url)

    def test_table_qr_pages_require_table_authority_and_branch_scope(self):
        viewer, _ = self._create_user_with_authorities(
            "table-qr-viewer",
            ("restaurant.access",),
        )
        self.client.force_login(viewer)

        image_response = self.client.get(
            reverse("restaurant:table_qr_image", args=(self.table.pk,)),
        )
        print_response = self.client.get(
            reverse("restaurant:table_qr_print", args=(self.table.pk,)),
        )
        viewer_tables_response = self.client.get(reverse("restaurant:tables"))

        self.assertEqual(image_response.status_code, 403)
        self.assertEqual(print_response.status_code, 403)
        self.assertEqual(viewer_tables_response.status_code, 200)
        self.assertNotContains(viewer_tables_response, "Print all table QR codes")
        self.assertNotContains(viewer_tables_response, "View QR")

        manager, _ = self._create_user_with_authorities(
            "table-qr-branch-manager",
            ("restaurant.manage_tables",),
        )
        other_branch = Branch.objects.create(
            company=self.branch.company,
            code="OTHER",
            name="Other Branch",
        )
        other_branch_token = set_active_branch(other_branch)
        try:
            other_table = RestaurantTable.objects.create(
                branch=other_branch,
                name="Other branch table",
            )
        finally:
            reset_active_branch(other_branch_token)
        self.client.force_login(manager)

        response = self.client.get(
            reverse("restaurant:table_qr_image", args=(other_table.pk,)),
        )

        self.assertEqual(response.status_code, 404)

    def test_table_qr_print_views_include_only_active_tables_in_current_branch(self):
        SystemSetting.objects.filter(company=self.branch.company).update(
            brand_name="QR Test Restaurant",
        )
        section = RestaurantTableSection.objects.create(
            branch=self.branch,
            name="Garden",
        )
        printed_table = RestaurantTable.objects.create(
            branch=self.branch,
            section=section,
            name="Garden 1",
        )
        inactive_table = RestaurantTable.objects.create(
            branch=self.branch,
            name="Retired table",
            is_active=False,
        )
        other_branch = Branch.objects.create(
            company=self.branch.company,
            code="PRINT-OTHER",
            name="Other Print Branch",
        )
        other_branch_token = set_active_branch(other_branch)
        try:
            other_table = RestaurantTable.objects.create(
                branch=other_branch,
                name="Other branch table",
            )
        finally:
            reset_active_branch(other_branch_token)
        manager, _ = self._create_user_with_authorities(
            "table-qr-print-manager",
            ("restaurant.manage_tables",),
        )
        self.client.force_login(manager)

        single_response = self.client.get(
            reverse("restaurant:table_qr_print", args=(printed_table.pk,)),
        )
        arabic_single_response = self.client.get(
            reverse("restaurant:table_qr_print", args=(printed_table.pk,)),
            HTTP_ACCEPT_LANGUAGE="ar",
        )
        bulk_response = self.client.get(
            reverse("restaurant:tables_qr_print_all"),
        )
        tables_response = self.client.get(reverse("restaurant:tables"))

        self.assertEqual(single_response.status_code, 200)
        self.assertContains(single_response, 'lang="en" dir="ltr"')
        self.assertContains(arabic_single_response, 'lang="ar" dir="rtl"')
        self.assertContains(arabic_single_response, "رموز QR للطاولات")
        self.assertContains(single_response, "QR Test Restaurant")
        self.assertContains(single_response, "Main Branch")
        self.assertContains(single_response, "Garden")
        self.assertContains(single_response, "Garden 1")
        self.assertContains(
            single_response,
            reverse("restaurant:table_qr_image", args=(printed_table.pk,)),
        )

        self.assertEqual(bulk_response.status_code, 200)
        self.assertContains(bulk_response, "Table 1")
        self.assertContains(bulk_response, "Garden 1")
        self.assertNotContains(bulk_response, "Retired table")
        self.assertNotContains(bulk_response, "Other branch table")
        self.assertContains(
            tables_response,
            reverse("restaurant:tables_qr_print_all"),
        )
        self.assertContains(
            tables_response,
            reverse("restaurant:table_qr_image", args=(printed_table.pk,)),
        )
        self.assertContains(
            tables_response,
            reverse("restaurant:table_qr_print", args=(printed_table.pk,)),
        )

    def test_table_color_tracks_open_check_until_order_is_completed(self):
        section = RestaurantTableSection.objects.create(
            branch=self.branch,
            name="Outdoor",
        )
        self.table.section = section
        self.table.save()
        order = self._create_ready_dine_in_order()
        self._login_as_superuser()

        response = self.client.get(
            reverse("restaurant:tables"),
            {"section": section.pk},
        )

        self.assertContains(response, "table-card is-occupied")
        self.assertContains(response, "Occupied — open check")

        RestaurantOrder.objects.filter(pk=order.pk).update(
            status=RestaurantOrder.Status.COMPLETED,
        )
        response = self.client.get(
            reverse("restaurant:tables"),
            {"section": section.pk},
        )

        self.assertContains(response, "table-card is-available")
        self.assertContains(response, "Available")

    def test_restaurant_pos_creates_order_through_restaurant_workflow(self):
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:pos"),
            {
                "order_type": RestaurantOrder.OrderType.TAKEAWAY,
                "table": "",
                "customer": self.customer.pk,
                "delivery_address": "",
                "notes": "",
                "is_vat_enabled": "on",
                "lines_json": json.dumps([{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "2",
                    "modifier_option_ids": [],
                }]),
            },
            follow=True,
        )

        order = RestaurantOrder.objects.get()
        self.assertRedirects(
            response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertContains(response, 'class="order-detail-layout"')
        self.assertContains(response, 'class="order-items-column"')
        self.assertContains(response, 'class="order-summary-column"')
        self.assertEqual(order.order_type, RestaurantOrder.OrderType.TAKEAWAY)
        self.assertEqual(order.customer, self.customer)
        self.assertEqual(order.customer_name, "")
        self.assertEqual(order.customer_phone, "")
        self.assertEqual(order.items.get().quantity, Decimal("2"))
        self.assertFalse(order.is_vat_enabled)
        self.assertEqual(order.status, RestaurantOrder.Status.READY)
        self.assertEqual(order.items.get().kitchen_status, "sent")
        self.assertEqual(order.kitchen_tickets.count(), 1)

    def test_restaurant_pos_creates_and_sends_order_without_customer(self):
        self._login_as_superuser()
        self.customer.delete()

        response = self.client.post(
            reverse("restaurant:pos"),
            {
                "order_type": RestaurantOrder.OrderType.TAKEAWAY,
                "table": "",
                "delivery_address": "",
                "notes": "",
                "lines_json": json.dumps([{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                }]),
            },
        )

        order = RestaurantOrder.objects.get()
        self.assertRedirects(
            response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertIsNone(order.customer)
        self.assertEqual(order.status, RestaurantOrder.Status.READY)
        self.assertEqual(order.items.get().kitchen_status, "sent")
        self.assertEqual(order.kitchen_tickets.count(), 1)

    def test_restaurant_pos_hides_per_order_vat_choice(self):
        self._login_as_superuser()

        response = self.client.get(reverse("restaurant:pos"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Apply VAT")
        self.assertNotContains(response, 'id="id_is_vat_enabled"')
        self.assertContains(response, "const vatEnabled = false;")
        self.assertContains(response, "Send new items to kitchen")
        self.assertNotContains(response, "Create order")

    def test_kitchen_screen_is_removed(self):
        self._login_as_superuser()

        response = self.client.get("/restaurant/kitchen/")

        self.assertEqual(response.status_code, 404)
        order = self._create_ready_dine_in_order()
        detail_response = self.client.get(
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertNotContains(detail_response, "Mark as served")

    def test_restaurant_pos_rejects_customer_from_another_company(self):
        other_company = Company.objects.create(
            name="Other Restaurant",
            slug="other-restaurant-customer",
        )
        other_branch = Branch.objects.create(
            company=other_company,
            code="MAIN",
            name="Other Branch",
        )
        reset_active_branch(self.branch_token)
        other_branch_token = set_active_branch(other_branch)
        other_customer = Party.objects.create(
            company=other_company,
            party_type="CUSTOMER",
            name="Other Customer",
        )
        reset_active_branch(other_branch_token)
        self.branch_token = set_active_branch(self.branch)
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:pos"),
            {
                "order_type": RestaurantOrder.OrderType.TAKEAWAY,
                "table": "",
                "customer": other_customer.pk,
                "delivery_address": "",
                "notes": "",
                "lines_json": json.dumps([{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                }]),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(RestaurantOrder.objects.exists())

    def test_pos_discount_and_vat_are_saved_and_applied_on_payment(self):
        self._login_as_superuser()
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Staff",
            percentage=Decimal("5.00"),
        )
        self.menu_item.tracks_inventory = False
        self.menu_item.save(update_fields=("tracks_inventory",))
        SystemSetting.objects.filter(
            company=self.branch.company,
        ).update(default_vat_enabled=True)

        response = self.client.post(
            reverse("restaurant:pos"),
            {
                "order_type": RestaurantOrder.OrderType.TAKEAWAY,
                "table": "",
                "customer": self.customer.pk,
                "discount": str(discount.pk),
                "delivery_address": "",
                "notes": "",
                "lines_json": json.dumps([{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                }]),
            },
        )
        order = RestaurantOrder.objects.get()
        self.assertRedirects(
            response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertEqual(order.discount_percent, Decimal("5.00"))
        self.assertTrue(order.is_vat_enabled)
        self.assertEqual(order.vat_rate, Decimal("14.00"))

        invoice = RestaurantOrderService.settle_order(
            order.pk,
            payment_type="cash",
        )

        self.assertEqual(invoice.customer, self.customer)
        self.assertEqual(invoice.discount_percent, Decimal("5.00"))
        self.assertEqual(invoice.discount_amount, Decimal("6.00"))
        self.assertEqual(invoice.vat_amount, Decimal("15.96"))
        self.assertEqual(invoice.net_total, Decimal("129.96"))
        self.assertIsNotNone(invoice.till_session)
        self.assertEqual(invoice.till_session, order.till_session)
        discount_audit = AuditLog.objects.get(action="DISCOUNT_APPLIED")
        self.assertEqual(discount_audit.entity_id, order.pk)
        self.assertEqual(discount_audit.details["discount_percent"], "5.00")
        self.assertEqual(discount_audit.details["discount_amount"], "6.00")

    def test_charge_is_calculated_after_discount_and_before_vat(self):
        self._login_as_superuser()
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Dining",
            percentage=Decimal("10.00"),
        )
        self.menu_item.tracks_inventory = False
        self.menu_item.save(update_fields=("tracks_inventory",))
        self.menu_item.product.selling_price = Decimal("1000.00")
        self.menu_item.product.save(update_fields=("selling_price",))
        SystemSetting.objects.filter(
            company=self.branch.company,
        ).update(
            default_vat_enabled=True,
            default_charge_enabled=True,
            charge_rate=Decimal("12.00"),
            vat_rate=Decimal("14.00"),
            cashier_max_discount=Decimal("10.00"),
        )

        response = self.client.post(
            reverse("restaurant:pos"),
            {
                "order_type": RestaurantOrder.OrderType.DINE_IN,
                "table": self.table.pk,
                "customer": self.customer.pk,
                "discount": str(discount.pk),
                "delivery_address": "",
                "notes": "",
                "lines_json": json.dumps([{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                }]),
            },
        )
        order = RestaurantOrder.objects.get()
        self.assertRedirects(
            response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertTrue(order.is_charge_enabled)
        self.assertEqual(order.charge_rate, Decimal("12.00"))

        invoice = RestaurantOrderService.settle_order(
            order.pk,
            payment_type="cash",
        )

        self.assertEqual(invoice.discount_amount, Decimal("100.00"))
        self.assertEqual(invoice.charge_amount, Decimal("108.00"))
        self.assertEqual(invoice.vat_amount, Decimal("141.12"))
        self.assertEqual(invoice.net_total, Decimal("1149.12"))

    def test_charge_is_not_applied_to_takeaway_or_delivery(self):
        self.menu_item.tracks_inventory = False
        self.menu_item.save(update_fields=("tracks_inventory",))
        SystemSetting.objects.filter(
            company=self.branch.company,
        ).update(
            default_charge_enabled=True,
            charge_rate=Decimal("12.00"),
        )

        for order_type, address in (
            (RestaurantOrder.OrderType.TAKEAWAY, ""),
            (RestaurantOrder.OrderType.DELIVERY, "10 Test Street"),
        ):
            order = RestaurantOrderService.create_order(
                order_type=order_type,
                created_by=self.default_user,
                table_id=None,
                delivery_address=address,
                lines=[{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                }],
            )
            self.assertFalse(order.is_charge_enabled)
            self.assertEqual(order.charge_rate, Decimal("0.00"))
            ticket = RestaurantOrderService.send_to_kitchen(order.pk)
            invoice = RestaurantOrderService.settle_order(
                order.pk,
                payment_type="cash",
            )

            self.assertFalse(invoice.is_charge_enabled)
            self.assertEqual(invoice.charge_rate, Decimal("0.00"))
            self.assertEqual(invoice.charge_amount, Decimal("0.00"))
            self.assertEqual(invoice.net_total, Decimal("120.00"))

    def test_menu_sections_render_for_menu_managers(self):
        self._login_as_superuser()

        for route in (
            "restaurant:menu",
            "restaurant:menu_products",
            "restaurant:menu_product_create",
            "restaurant:menu_modifiers",
            "restaurant:menu_combos",
        ):
            with self.subTest(route=route):
                response = self.client.get(reverse(route))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Dark mode")
                self.assertContains(response, "css/restaurant-theme.css")
                self.assertNotRegex(response.content.decode(), r"[\u0600-\u06FF]")

    def test_modifier_groups_and_options_can_be_edited(self):
        group = MenuModifierGroup.objects.create(
            company=self.branch.company,
            name="Choose a side",
            minimum_selections=0,
            maximum_selections=1,
        )
        option = MenuModifierOption.objects.create(
            company=self.branch.company,
            group=group,
            name="Fries",
            price_delta=Decimal("10.00"),
        )
        self._login_as_superuser()

        list_response = self.client.get(reverse("restaurant:menu_modifiers"))
        self.assertContains(
            list_response,
            reverse("restaurant:modifier_group_edit", args=(group.pk,)),
        )
        self.assertContains(
            list_response,
            reverse("restaurant:modifier_option_edit", args=(option.pk,)),
        )

        group_response = self.client.post(
            reverse("restaurant:modifier_group_edit", args=(group.pk,)),
            {
                "name": "Choose a side dish",
                "minimum_selections": "1",
                "maximum_selections": "2",
                "is_active": "on",
            },
        )
        self.assertRedirects(
            group_response,
            reverse("restaurant:menu_modifiers"),
        )
        group.refresh_from_db()
        self.assertEqual(group.name, "Choose a side dish")
        self.assertEqual(group.minimum_selections, 1)
        self.assertEqual(group.maximum_selections, 2)

        option_response = self.client.post(
            reverse("restaurant:modifier_option_edit", args=(option.pk,)),
            {
                "group": group.pk,
                "name": "Seasoned fries",
                "price_delta": "15.50",
                "is_active": "on",
            },
        )
        self.assertRedirects(
            option_response,
            reverse("restaurant:menu_modifiers"),
        )
        option.refresh_from_db()
        self.assertEqual(option.name, "Seasoned fries")
        self.assertEqual(option.price_delta, Decimal("15.50"))
        self.assertEqual(option.group_id, group.pk)

    def test_modifier_edits_are_limited_to_the_active_company(self):
        other_company = Company.objects.create(
            name="Other Modifier Co",
            slug="other-modifier-co",
        )
        other_branch = Branch.objects.create(
            company=other_company,
            code="OTHER",
            name="Other Branch",
        )
        other_branch_token = set_active_branch(other_branch)
        try:
            group = MenuModifierGroup.objects.create(
                company=other_company,
                name="Other side",
            )
            option = MenuModifierOption.objects.create(
                company=other_company,
                group=group,
                name="Other fries",
            )
        finally:
            reset_active_branch(other_branch_token)
        self._login_as_superuser()

        for route, object_id in (
            ("restaurant:modifier_group_edit", group.pk),
            ("restaurant:modifier_option_edit", option.pk),
        ):
            with self.subTest(route=route):
                response = self.client.get(reverse(route, args=(object_id,)))
                self.assertEqual(response.status_code, 404)

    def test_restaurant_menu_product_is_created_with_its_family_category(self):
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:menu_product_create"),
            {
                "product_code": "MENU-NEW",
                "name": "New menu dish",
                "category": self.menu_item.category_id,
                "selling_price": "95.00",
                "is_available": "on",
                "display_order": "0",
            },
        )

        menu_item = RestaurantMenuItem.objects.get(product__product_code="MENU-NEW")
        self.assertRedirects(response, reverse("restaurant:menu_products"))
        self.assertEqual(menu_item.product.name, "New menu dish")
        self.assertEqual(menu_item.category_id, self.menu_item.category_id)
        self.assertFalse(menu_item.tracks_inventory)

    def test_restaurant_menu_product_generates_code_when_left_blank(self):
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:menu_product_create"),
            {
                "product_code": "",
                "name": "Automatically coded dish",
                "category": self.menu_item.category_id,
                "selling_price": "75.00",
                "is_available": "on",
                "display_order": "0",
            },
        )

        product = Product.objects.get(name="Automatically coded dish")
        self.assertRedirects(response, reverse("restaurant:menu_products"))
        self.assertRegex(product.product_code, r"^MENU-[A-F0-9]{12}$")
        self.assertTrue(
            RestaurantMenuItem.objects.filter(product=product).exists()
        )

    def test_menu_product_import_template_contains_company_family_categories(self):
        self._login_as_superuser()
        group = MenuModifierGroup.objects.create(
            company=self.branch.company,
            name="Extras",
            maximum_selections=2,
        )
        MenuModifierOption.objects.create(
            company=self.branch.company,
            group=group,
            name="Extra cheese",
            price_delta=Decimal("5.00"),
        )

        response = self.client.get(
            reverse("restaurant:menu_products_import_template")
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            response["Content-Type"],
        )
        workbook = load_workbook(BytesIO(response.content), data_only=True)
        self.assertEqual(workbook["Products"]["A1"].value, HEADERS[0])
        self.assertEqual(
            workbook["Family Categories"]["A2"].value,
            "Food / Main dishes",
        )
        self.assertEqual(workbook["Products"]["H1"].value, HEADERS[7])
        self.assertEqual(
            tuple(workbook["Modifier Groups"].iter_rows(
                min_row=1,
                max_row=2,
                values_only=True,
            ))[1],
            ("Extras", 0, 2, "Extra cheese", Decimal("5.00")),
        )
        self.assertEqual(workbook["Products"].auto_filter.ref, "A1:H1")
        workbook.close()

    def test_menu_product_import_creates_products_and_menu_items(self):
        self._login_as_superuser()
        group = MenuModifierGroup.objects.create(
            company=self.branch.company,
            name="Extras",
        )
        second_group = MenuModifierGroup.objects.create(
            company=self.branch.company,
            name="Sauces",
        )

        response = self.client.post(
            reverse("restaurant:menu_products_import"),
            {
                "file": _menu_product_upload([[
                    "MENU-IMPORTED",
                    "Imported dish",
                    "Food / Main dishes",
                    42.50,
                    "No",
                    "No",
                    3,
                    " Extras | sauces ",
                ]]),
            },
        )

        menu_item = RestaurantMenuItem.objects.get(
            product__product_code="MENU-IMPORTED",
        )
        self.assertRedirects(response, reverse("restaurant:menu_products"))
        self.assertEqual(menu_item.product.name, "Imported dish")
        self.assertEqual(menu_item.product.selling_price, Decimal("42.50"))
        self.assertEqual(menu_item.category_id, self.menu_item.category_id)
        self.assertFalse(menu_item.tracks_inventory)
        self.assertFalse(menu_item.is_available)
        self.assertEqual(menu_item.display_order, 3)
        self.assertEqual(
            list(menu_item.modifier_groups.all()),
            [group, second_group],
        )

    def test_menu_product_import_rejects_inventory_tracking_without_recipe(self):
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:menu_products_import"),
            {
                "file": _menu_product_upload([[
                    "MENU-TRACKED-IMPORT",
                    "Tracked import dish",
                    "Food / Main dishes",
                    42.50,
                    "Yes",
                    "Yes",
                    0,
                    "",
                ]]),
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertContains(
            response,
            "Track inventory requires at least one recipe ingredient",
            status_code=400,
        )
        self.assertFalse(
            Product.objects.filter(product_code="MENU-TRACKED-IMPORT").exists()
        )

    def test_last_recipe_line_cannot_be_removed_while_item_is_tracked(self):
        self._login_as_superuser()
        recipe = self.menu_item.recipe_ingredients.get()
        recipe_edit_url = reverse(
            "restaurant:recipe_edit",
            args=(self.menu_item.pk,),
        )
        delete_url = reverse(
            "restaurant:recipe_ingredient_delete",
            args=(self.menu_item.pk, recipe.pk),
        )

        response = self.client.post(delete_url, follow=True)
        self.assertRedirects(response, recipe_edit_url)
        self.assertContains(
            response,
            "Untrack inventory before removing the last recipe ingredient.",
        )
        self.assertTrue(
            RecipeIngredient.objects.filter(pk=recipe.pk).exists()
        )
        with self.assertRaisesMessage(
            ValidationError,
            "Untrack inventory before removing the last recipe ingredient.",
        ):
            RecipeIngredient.objects.filter(pk=recipe.pk).delete()

        admin_delete_url = reverse(
            "admin:restaurant_recipeingredient_delete",
            args=(recipe.pk,),
        )
        admin_response = self.client.get(admin_delete_url, follow=True)
        self.assertRedirects(
            admin_response,
            reverse("admin:restaurant_recipeingredient_changelist"),
        )
        self.assertContains(
            admin_response,
            "Untrack inventory before removing the last recipe ingredient.",
        )

    def test_menu_product_import_rejects_unknown_modifier_groups(self):
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:menu_products_import"),
            {
                "file": _menu_product_upload([[
                    "MENU-UNKNOWN-MODIFIER",
                    "Dish with unknown modifier",
                    "Food / Main dishes",
                    42.50,
                    "No",
                    "Yes",
                    0,
                    "Not configured",
                ]]),
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.context["errors"],
            [
                "Row 2: modifier group 'Not configured' is not an active group for this company."
            ],
        )
        self.assertFalse(
            Product.objects.filter(
                product_code="MENU-UNKNOWN-MODIFIER",
            ).exists()
        )

    def test_menu_product_import_reports_row_errors_without_partial_import(self):
        self._login_as_superuser()
        initial_product_count = Product.objects.count()

        response = self.client.post(
            reverse("restaurant:menu_products_import"),
            {
                "file": _menu_product_upload([
                    [
                        "MENU-ATOMIC",
                        "First imported dish",
                        "Food / Main dishes",
                        42,
                        "No",
                        "Yes",
                        0,
                    ],
                    [
                        "MENU-BAD",
                        "Second imported dish",
                        "Unknown family",
                        12,
                        "No",
                        "Yes",
                        0,
                    ],
                ]),
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Row 3", status_code=400)
        self.assertContains(response, "Unknown family", status_code=400)
        self.assertEqual(Product.objects.count(), initial_product_count)
        self.assertFalse(
            Product.objects.filter(product_code="MENU-ATOMIC").exists()
        )

    def test_menu_product_import_rejects_duplicate_product_codes(self):
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:menu_products_import"),
            {
                "file": _menu_product_upload([[
                    "menu-1",
                    "Duplicate dish",
                    "Food / Main dishes",
                    42,
                    "No",
                    "Yes",
                    0,
                ]]),
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "already in use", status_code=400)
        self.assertFalse(Product.objects.filter(name="Duplicate dish").exists())

    def test_menu_product_import_rejects_invalid_workbooks(self):
        self._login_as_superuser()
        initial_product_count = Product.objects.count()

        response = self.client.post(
            reverse("restaurant:menu_products_import"),
            {
                "file": SimpleUploadedFile(
                    "broken.xlsx",
                    b"not an Excel workbook",
                    content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertContains(
            response,
            "not a valid .xlsx workbook",
            status_code=400,
        )
        self.assertEqual(Product.objects.count(), initial_product_count)

    def test_menu_product_import_requires_menu_management_authority(self):
        response = self.client.get(reverse("restaurant:menu_products_import"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_duplicate_menu_product_code_is_reported_and_not_saved(self):
        self._login_as_superuser()
        initial_product_count = Product.objects.count()

        response = self.client.post(
            reverse("restaurant:menu_product_create"),
            {
                "product_code": self.menu_item.product.product_code,
                "name": "Duplicate code dish",
                "category": self.menu_item.category_id,
                "selling_price": "75.00",
                "is_available": "on",
                "display_order": "0",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already in use")
        self.assertContains(response, "Product code:")
        self.assertContains(response, "The product was not saved")
        self.assertEqual(Product.objects.count(), initial_product_count)
        self.assertFalse(
            RestaurantMenuItem.objects.filter(
                product__name="Duplicate code dish",
            ).exists()
        )

    def test_menu_products_can_be_filtered_by_categories_and_searched(self):
        major_category = MajorCategory.objects.create(
            company=self.branch.company,
            name="Drinks",
        )
        family_category = Category.objects.create(
            company=self.branch.company,
            name_ar="Hot drinks",
            major_category=major_category,
        )
        product = Product.objects.create(
            company=self.branch.company,
            product_code="DRINK-1",
            name="Filtered tea",
            category=family_category,
            selling_price=Decimal("35.00"),
            is_stock_item=False,
        )
        menu_item = RestaurantMenuItem.objects.create(
            company=self.branch.company,
            product=product,
            category=family_category,
        )
        self._login_as_superuser()

        response = self.client.get(
            reverse("restaurant:menu_products"),
            {
                "major_category": major_category.pk,
                "family_category": family_category.pk,
                "q": "DRINK-1",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["menu_items"].values_list("pk", flat=True)),
            [menu_item.pk],
        )
        self.assertEqual(
            response.context["selected_major_category"],
            str(major_category.pk),
        )
        self.assertEqual(
            response.context["selected_family_category"],
            str(family_category.pk),
        )
        self.assertContains(response, "Search by name, code, or barcode")
        self.assertNotContains(response, self.menu_item.product.name)

        search_response = self.client.get(
            reverse("restaurant:menu_products"),
            {"q": "Filtered tea"},
        )
        self.assertEqual(
            list(search_response.context["menu_items"].values_list("pk", flat=True)),
            [menu_item.pk],
        )
        invalid_filter_response = self.client.get(
            reverse("restaurant:menu_products"),
            {"major_category": "not-a-number", "family_category": "-1"},
        )
        self.assertEqual(invalid_filter_response.status_code, 200)
        self.assertEqual(
            invalid_filter_response.context["menu_items"].count(),
            2,
        )

    def test_untracked_menu_item_exposes_recipe_editor(self):
        self.menu_item.tracks_inventory = False
        self.menu_item.save(update_fields=("tracks_inventory",))
        self._login_as_superuser()

        response = self.client.get(reverse("restaurant:menu_products"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Not tracked")
        self.assertContains(
            response,
            reverse("restaurant:recipe_edit", args=(self.menu_item.pk,)),
        )

    def test_existing_menu_product_can_be_linked_to_a_modifier_group(self):
        group = MenuModifierGroup.objects.create(
            company=self.branch.company,
            name="Choose a drink",
        )
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:menu_item_edit", args=(self.menu_item.pk,)),
            {
                "category": self.menu_item.category_id,
                "modifier_groups": [group.pk],
                "tracks_inventory": "on",
                "is_available": "on",
                "display_order": "0",
                "selling_price": "125.50",
            },
        )

        self.assertRedirects(response, reverse("restaurant:menu_products"))
        self.menu_item.product.refresh_from_db()
        self.assertEqual(
            self.menu_item.product.selling_price,
            Decimal("125.50"),
        )
        self.assertEqual(
            list(self.menu_item.modifier_groups.values_list("pk", flat=True)),
            [group.pk],
        )

    def test_pos_combo_uses_bundle_price_and_creates_component_lines(self):
        second_product = Product.objects.create(
            company=self.branch.company,
            product_code="MENU-2",
            name="Side dish",
            category=self.menu_item.category,
            selling_price=Decimal("80.00"),
            is_stock_item=False,
        )
        second_menu_item = RestaurantMenuItem.objects.create(
            company=self.branch.company,
            product=second_product,
            category=self.menu_item.category,
        )
        combo = RestaurantOrderService.create_combo(
            self.branch.company,
            name="Lunch combo",
            items=[self.menu_item, second_menu_item],
            price=Decimal("150.00"),
            is_active=True,
        )
        self._login_as_superuser()

        response = self.client.get(reverse("restaurant:pos"))
        self.assertContains(response, "Lunch combo")
        self.assertContains(response, f'data-combo-id="{combo.pk}"')

        response = self.client.post(
            reverse("restaurant:pos"),
            {
                "order_type": RestaurantOrder.OrderType.TAKEAWAY,
                "table": "",
                "customer": self.customer.pk,
                "customer_name": "",
                "customer_phone": "",
                "delivery_address": "",
                "notes": "",
                "lines_json": json.dumps([{
                    "combo_id": combo.pk,
                    "quantity": "1",
                }]),
            },
        )

        order = RestaurantOrder.objects.get()
        self.assertRedirects(
            response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        items = list(order.items.order_by("menu_item_id"))
        self.assertEqual(len(items), 2)
        self.assertEqual(
            sum((item.unit_price * item.quantity for item in items), Decimal("0")),
            Decimal("150.00"),
        )
        self.assertEqual({item.menu_item_id for item in items}, {
            self.menu_item.pk,
            second_menu_item.pk,
        })
        self.assertTrue(all(item.notes == "Combo: Lunch combo" for item in items))

        ticket = order.kitchen_tickets.get()
        self.assertEqual(ticket.items.count(), 2)

    def test_added_items_are_sent_to_kitchen_through_order_views(self):
        self._login_as_superuser()
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        detail_url = reverse("restaurant:order_detail", args=(order.pk,))

        self.client.post(
            reverse("set_language"),
            {"language": "ar", "next": detail_url},
        )
        detail_response = self.client.get(detail_url)
        self.assertContains(detail_response, "إرسال إلى المطبخ")

        add_response = self.client.post(
            reverse("restaurant:order_add_items", args=(order.pk,)),
            {
                "lines_json": json.dumps([{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "2",
                    "modifier_option_ids": [],
                }]),
            },
        )
        self.assertRedirects(add_response, detail_url)
        self.assertEqual(order.items.count(), 2)

        kitchen_response = self.client.post(
            reverse("restaurant:order_send_to_kitchen", args=(order.pk,)),
        )

        self.assertRedirects(kitchen_response, detail_url)
        order.refresh_from_db()
        self.assertEqual(order.kitchen_tickets.count(), 1)
        self.assertEqual(order.status, RestaurantOrder.Status.READY)
        self.assertEqual(
            order.items.filter(kitchen_status="sent").count(),
            2,
        )

    def test_payment_view_posts_payment_for_a_ready_order(self):
        self._add_ingredient_stock(Decimal("2.0000"))
        order = self._create_ready_dine_in_order()
        self._login_as_superuser()
        payment_url = reverse("restaurant:order_payment", args=(order.pk,))

        page = self.client.get(payment_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "First payment method")
        self.assertContains(page, "css/pages/restaurant-pos.css")
        self.assertContains(page, 'class="restaurant-payment"')
        self.assertContains(page, 'class="tb-button tb-button--primary"')
        self.assertContains(page, 'id="payment-status-summary"')
        self.assertContains(page, 'id="payment-amount-due"')
        self.assertContains(page, 'id="payment-paid-total"')
        self.assertContains(page, 'id="payment-balance-remaining"')
        self.assertContains(page, 'id="payment-change-preview"')

        response = self.client.post(
            payment_url,
            {"payment_type": "cash", "received_amount": ""},
        )

        self.assertRedirects(
            response,
            reverse("restaurant:order_invoice_print", args=(order.pk,)),
            fetch_redirect_response=False,
        )
        print_response = self.client.get(response.url)
        self.assertEqual(print_response.status_code, 200)
        self.assertContains(print_response, "Invoice")
        self.assertContains(print_response, "window.print()")
        order.refresh_from_db()
        self.assertTrue(order.sales_invoice.is_posted)
        initial_print = RestaurantDocumentPrint.objects.get(
            order=order,
            document_type=RestaurantDocumentPrint.DocumentType.INVOICE,
            is_reprint=False,
        )
        self.assertEqual(initial_print.printed_by.username, "restaurant-admin")

        repeated_response = self.client.get(response.url)
        self.assertRedirects(
            repeated_response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertEqual(
            order.document_prints.filter(
                document_type=RestaurantDocumentPrint.DocumentType.INVOICE,
            ).count(),
            1,
        )

        reprint_response = self.client.post(
            reverse("restaurant:order_invoice_reprint", args=(order.pk,)),
        )
        self.assertEqual(reprint_response.status_code, 200)
        self.assertEqual(
            order.document_prints.filter(
                document_type=RestaurantDocumentPrint.DocumentType.INVOICE,
                is_reprint=True,
            ).count(),
            1,
        )
        self.assertContains(reprint_response, "REPRINT")

    def test_partial_and_mixed_tender_payments_issue_receipts_and_one_invoice(self):
        self.menu_item.tracks_inventory = False
        self.menu_item.save(update_fields=("tracks_inventory",))
        order = self._create_ready_dine_in_order()
        self._login_as_superuser()
        SystemSetting.objects.filter(
            company=self.branch.company,
        ).update(payment_methods=["cash", "card", "transfer"])

        first_payment, invoice = RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "30.00"}],
            recorded_by=get_user_model().objects.get(username="restaurant-admin"),
        )
        self.assertIsNone(invoice)
        self.assertEqual(first_payment.amount, Decimal("30.00"))
        self.assertEqual(
            CashMovement.objects.filter(reference_no=first_payment.payment_number)
            .get().amount,
            Decimal("30.00"),
        )
        SystemSetting.objects.filter(
            company=self.branch.company,
        ).update(print_language="ar")
        SystemSetting.objects.update(print_language="ar")
        receipt_response = self.client.get(
            reverse("restaurant:payment_receipt_print", args=(first_payment.pk,)),
        )
        self.assertEqual(receipt_response.status_code, 200)
        self.assertContains(receipt_response, "إيصال الدفع")
        self.assertNotContains(receipt_response, "Payment Receipt")
        self.assertEqual(
            RestaurantPaymentReceiptPrint.objects.filter(
                payment=first_payment,
                is_reprint=False,
            ).count(),
            1,
        )
        guest_check = self.client.get(
            reverse("restaurant:order_guest_check_print", args=(order.pk,)),
        )
        self.assertEqual(guest_check.status_code, 200)
        self.assertContains(guest_check, "الرصيد المتبقي")
        self.assertNotContains(guest_check, "Balance remaining")
        self.assertContains(guest_check, "90,00")
        reprint_response = self.client.post(
            reverse(
                "restaurant:payment_receipt_reprint",
                args=(first_payment.pk,),
            ),
        )
        self.assertEqual(reprint_response.status_code, 200)
        self.assertContains(reprint_response, "إعادة الطباعة")

        second_payment, invoice = RestaurantOrderService.record_payment(
            order.pk,
            [
                {"payment_type": "card", "amount": "30.00"},
                {"payment_type": "transfer", "amount": "60.00"},
            ],
            recorded_by=get_user_model().objects.get(username="restaurant-admin"),
        )

        order.refresh_from_db()
        self.assertIsNotNone(invoice)
        self.assertEqual(invoice.net_total, Decimal("120.00"))
        self.assertEqual(invoice.payment_type, "mixed")
        invoice_print = self.client.get(
            reverse("restaurant:order_invoice_print", args=(order.pk,)),
        )
        self.assertEqual(invoice_print.status_code, 200)
        self.assertContains(invoice_print, "فاتورة")
        self.assertContains(invoice_print, "المبلغ المدفوع")
        self.assertNotContains(invoice_print, "Amount paid")
        self.assertEqual(order.payments.count(), 2)
        first_payment.refresh_from_db()
        second_payment.refresh_from_db()
        self.assertFalse(first_payment.is_final_payment)
        self.assertTrue(second_payment.is_final_payment)
        partial_receipt_reprint = self.client.post(
            reverse(
                "restaurant:payment_receipt_reprint",
                args=(first_payment.pk,),
            ),
        )
        self.assertEqual(partial_receipt_reprint.status_code, 200)
        self.assertContains(partial_receipt_reprint, "إعادة الطباعة")
        self.assertContains(partial_receipt_reprint, "90,00")
        self.assertEqual(
            CashMovement.objects.filter(
                reference_no__startswith="PAY-",
                movement_type="RECEIPT",
            ).aggregate(total=Sum("amount"))["total"],
            Decimal("30.00"),
        )
        self.assertEqual(
            SalesInvoice.objects.filter(restaurant_order=order).count(),
            1,
        )
        report_response = self.client.get(reverse("payment_report"))
        self.assertEqual(report_response.status_code, 200)
        report_rows = {
            row["method"]: row
            for row in report_response.context["rows"]
        }
        self.assertEqual(report_rows["cash"]["amount"], Decimal("30.00"))
        self.assertEqual(report_rows["card"]["amount"], Decimal("30.00"))
        self.assertEqual(report_rows["transfer"]["amount"], Decimal("60.00"))

    def test_equal_split_checks_accept_separate_partial_payments(self):
        self.menu_item.tracks_inventory = False
        self.menu_item.save(update_fields=("tracks_inventory",))
        order = self._create_ready_dine_in_order()
        SystemSetting.objects.filter(
            company=self.branch.company,
        ).update(payment_methods=["cash", "card"])
        checks = RestaurantOrderService.create_equal_checks(order.pk, 2)

        self.assertEqual(
            [check.amount_due for check in checks],
            [Decimal("60.00"), Decimal("60.00")],
        )
        first_payment, invoice = RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "30.00"}],
            check_id=checks[0].pk,
        )
        self.assertIsNone(invoice)
        payment, invoice = RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "card", "amount": "30.00"}],
            check_id=checks[0].pk,
        )
        self.assertIsNone(invoice)
        _, invoice = RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "60.00"}],
            check_id=checks[1].pk,
        )

        self.assertIsNotNone(invoice)
        self.assertEqual(invoice.net_total, Decimal("120.00"))
        self.assertEqual(order.payments.count(), 3)
        self.assertEqual(
            checks[0].payments.aggregate(total=Sum("amount"))["total"],
            Decimal("60.00"),
        )

    def test_percentage_split_from_payment_screen_allocates_exact_total(self):
        order = self._create_ready_dine_in_order()
        self._login_as_superuser()

        page = self.client.get(
            reverse("restaurant:order_payment", args=(order.pk,)),
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'value="percentage"')
        self.assertContains(page, 'value="items"')

        response = self.client.post(
            reverse("restaurant:order_split_bill", args=(order.pk,)),
            {
                "split_method": "percentage",
                "check_count": "2",
                "percentages_json": json.dumps(["25.00", "75.00"]),
                "item_assignments_json": "",
            },
        )

        self.assertEqual(response.status_code, 302)
        checks = list(order.checks.order_by("check_number"))
        self.assertEqual(
            [check.amount_due for check in checks],
            [Decimal("30.00"), Decimal("90.00")],
        )
        self.assertEqual(
            [check.percentage for check in checks],
            [Decimal("25.00"), Decimal("75.00")],
        )
        self.assertTrue(all(check.split_method == "percentage" for check in checks))

    def test_percentage_split_rejects_percentages_not_adding_to_one_hundred(self):
        order = self._create_ready_dine_in_order()

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "Check percentages must be positive and add up to 100%.",
        ):
            RestaurantOrderService.create_split_checks(
                order.pk,
                "percentage",
                count=2,
                percentages=["40", "40"],
            )

        self.assertFalse(order.checks.exists())

    def test_item_split_assigns_complete_order_lines_and_balances_rounding(self):
        SystemSetting.objects.filter(
            company=self.branch.company,
        ).update(
            default_vat_enabled=True,
            vat_rate=Decimal("14.00"),
            default_charge_enabled=True,
            charge_rate=Decimal("12.00"),
        )
        second_product = Product.objects.create(
            company=self.branch.company,
            product_code="MENU-SECOND",
            name="Second dish",
            category=self.menu_item.category,
            selling_price=Decimal("80.00"),
            is_stock_item=False,
        )
        second_item = RestaurantMenuItem.objects.create(
            company=self.branch.company,
            product=second_product,
            category=self.menu_item.category,
            tracks_inventory=False,
        )
        self.menu_item.tracks_inventory = False
        self.menu_item.save(update_fields=("tracks_inventory",))
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.DINE_IN,
            table_id=self.table.pk,
            lines=[
                {"menu_item_id": self.menu_item.pk, "quantity": "1"},
                {"menu_item_id": second_item.pk, "quantity": "1"},
            ],
        )
        RestaurantOrderService.send_to_kitchen(order.pk)
        order_items = list(order.items.order_by("pk"))

        checks = RestaurantOrderService.create_split_checks(
            order.pk,
            "items",
            count=2,
            item_assignments={
                str(order_items[0].pk): 1,
                str(order_items[1].pk): 2,
            },
        )

        self.assertEqual(
            [check.amount_due for check in checks],
            [Decimal("153.22"), Decimal("102.14")],
        )
        assigned_items = list(
            RestaurantCheckItem.objects.select_related(
                "restaurant_check",
                "order_item",
            ).order_by("restaurant_check__check_number")
        )
        self.assertEqual(len(assigned_items), 2)
        self.assertEqual(
            [assigned.order_item_id for assigned in assigned_items],
            [order_items[0].pk, order_items[1].pk],
        )
        self.assertEqual(
            sum((check.amount_due for check in checks), Decimal("0")),
            Decimal("255.36"),
        )

    def test_item_split_rejects_missing_or_invalid_assignments(self):
        order = self._create_ready_dine_in_order()
        item = order.items.get()

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "Assign every order item to exactly one valid check.",
        ):
            RestaurantOrderService.create_split_checks(
                order.pk,
                "items",
                count=2,
                item_assignments={str(item.pk): 3},
            )

        self.assertFalse(order.checks.exists())

    def test_mixed_payment_methods_are_counted_as_cash_only_for_cash_tender(self):
        self.menu_item.tracks_inventory = False
        self.menu_item.save(update_fields=("tracks_inventory",))
        order = self._create_ready_dine_in_order()
        user = get_user_model().objects.create_user(
            username="mixed-payment-cashier",
            password="test-pass",
        )
        till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=user,
        )
        SystemSetting.objects.filter(
            company=self.branch.company,
        ).update(payment_methods=["cash", "card"])

        payment, invoice = RestaurantOrderService.record_payment(
            order.pk,
            [
                {"payment_type": "cash", "amount": "30.00"},
                {"payment_type": "card", "amount": "90.00"},
            ],
            recorded_by=user,
            till_session_id=till.pk,
        )

        self.assertIsNotNone(invoice)
        self.assertEqual(invoice.payment_type, "mixed")
        self.assertEqual(
            till_session_totals(till)["cash_sales"],
            Decimal("30.00"),
        )
        self.assertEqual(
            CashMovement.objects.filter(
                till_session=till,
                reference_no=payment.payment_number,
            ).get().amount,
            Decimal("30.00"),
        )


    def test_guest_check_prints_once_and_authorized_reprint_is_logged(self):
        order = self._create_ready_dine_in_order()
        self._login_as_superuser()
        print_url = reverse("restaurant:order_guest_check_print", args=(order.pk,))

        response = self.client.get(print_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Guest Check")
        self.assertContains(response, "UNPAID")
        self.assertContains(response, "size: 80mm")
        self.assertContains(response, "Date &amp; time")
        initial_print = RestaurantDocumentPrint.objects.get(
            order=order,
            document_type=RestaurantDocumentPrint.DocumentType.GUEST_CHECK,
            is_reprint=False,
        )
        self.assertFalse(initial_print.is_reprint)

        repeated_response = self.client.get(print_url)
        self.assertRedirects(
            repeated_response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertEqual(
            order.document_prints.filter(
                document_type=RestaurantDocumentPrint.DocumentType.GUEST_CHECK,
            ).count(),
            1,
        )

        reprint_response = self.client.post(
            reverse("restaurant:order_guest_check_reprint", args=(order.pk,)),
        )
        self.assertEqual(reprint_response.status_code, 200)
        self.assertEqual(
            order.document_prints.filter(
                document_type=RestaurantDocumentPrint.DocumentType.GUEST_CHECK,
                is_reprint=True,
            ).count(),
            1,
        )

    def test_guest_check_reprint_requires_its_pos_authority(self):
        order = self._create_ready_dine_in_order()
        self._login_as_superuser()
        self.client.get(
            reverse("restaurant:order_guest_check_print", args=(order.pk,)),
        )
        cashier, role = self._create_user_with_authorities(
            "restaurant-cashier",
            ("restaurant.manage_orders", "pos.print_receipts"),
        )
        self.client.force_login(cashier)
        reprint_url = reverse(
            "restaurant:order_guest_check_reprint",
            args=(order.pk,),
        )

        denied_response = self.client.post(reprint_url)

        self.assertEqual(denied_response.status_code, 403)
        permission, _ = Permission.objects.get_or_create(
            code="pos.reprint_guest_check",
            defaults={
                "name_ar": "Reprint Guest Check",
                "module_name": "POS Authorities",
            },
        )
        RolePermission.objects.create(role=role, permission=permission)

        allowed_response = self.client.post(reprint_url)

        self.assertEqual(allowed_response.status_code, 200)
        self.assertEqual(
            order.document_prints.filter(
                document_type=RestaurantDocumentPrint.DocumentType.GUEST_CHECK,
                is_reprint=True,
            ).count(),
            1,
        )

    def test_recipe_stock_is_deducted_only_when_invoice_posts(self):
        self._add_ingredient_stock(Decimal("2.0000"))
        order = self._create_ready_dine_in_order(quantity="2")

        self.assertEqual(self.ingredient.stock_balance, Decimal("2.0000"))
        invoice = RestaurantOrderService.settle_order(
            order.pk,
            payment_type="cash",
        )

        self.assertTrue(invoice.is_posted)
        self.assertEqual(self.ingredient.stock_balance, Decimal("1.5000"))
        self.assertEqual(CashMovement.objects.count(), 1)
        self.assertEqual(
            RestaurantOrder.objects.get(pk=order.pk).status,
            RestaurantOrder.Status.COMPLETED,
        )
        self.assertEqual(
            RestaurantOrder.objects.get(pk=order.pk).financial_status,
            RestaurantOrder.FinancialStatus.PAID,
        )

    def test_recipe_consumption_blocks_negative_stock_by_default(self):
        order = self._create_ready_dine_in_order()

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "Flour",
        ):
            RestaurantOrderService.settle_order(
                order.pk,
                payment_type="cash",
            )

        order.refresh_from_db()
        self.assertIsNone(order.sales_invoice_id)
        self.assertEqual(self.ingredient.stock_balance, Decimal("0"))
        self.assertFalse(
            InventoryMovement.objects.filter(
                product=self.ingredient,
                movement_type="SALE",
            ).exists()
        )

    def test_fractional_recipe_consumption_persists_six_decimal_quantity_and_cost(self):
        recipe_line = self.menu_item.recipe_ingredients.get()
        recipe_line.quantity = Decimal("0.1234")
        recipe_line.save(update_fields=("quantity",))
        self._add_ingredient_stock(Decimal("2"))
        order = self._create_ready_dine_in_order(quantity="1.23")

        RestaurantOrderService.settle_order(
            order.pk,
            payment_type="cash",
        )

        movement = InventoryMovement.objects.get(
            product=self.ingredient,
            movement_type="SALE",
        )
        self.assertEqual(movement.qty_out, Decimal("0.151782"))
        self.assertEqual(movement.unit_cost, Decimal("2.500000"))
        self.assertEqual(movement.total_cost, Decimal("0.379455"))

    def test_prepared_item_waste_cannot_drive_stock_negative(self):
        self._assign_kitchen_printer()
        order = self._create_ready_dine_in_order()
        item = order.items.get()
        item.kitchen_status = RestaurantOrderItem.KitchenStatus.PREPARING
        item.save(update_fields=("kitchen_status",))

        with self.assertRaisesMessage(RestaurantServiceError, "Flour"):
            RestaurantOrderService.void_order_item(
                item.pk,
                quantity=Decimal("1"),
                reason=RestaurantOrderItemVoid.Reason.ITEM_UNAVAILABLE,
                approved_by=self.default_user,
                manager_username="",
                manager_pin="",
            )

        self.assertFalse(
            InventoryMovement.objects.filter(
                product=self.ingredient,
                movement_type="WASTE",
            ).exists()
        )

    def test_paid_order_lines_are_immutable_except_for_returns(self):
        self._add_ingredient_stock(Decimal("1.0000"))
        order = self._create_ready_dine_in_order()
        item = order.items.get()
        invoice = RestaurantOrderService.settle_order(
            order.pk,
            payment_type="cash",
        )
        order.refresh_from_db()

        self.assertEqual(order.financial_status, RestaurantOrder.FinancialStatus.PAID)
        with self.assertRaises(RestaurantServiceError):
            RestaurantOrderService.update_order_item(
                item.pk,
                quantity=Decimal("2"),
            )
        with self.assertRaises(RestaurantServiceError):
            RestaurantOrderService.void_order_item(
                item.pk,
                quantity=Decimal("1"),
                reason=RestaurantOrderItemVoid.Reason.ITEM_UNAVAILABLE,
            )
        with self.assertRaises(RestaurantServiceError):
            RestaurantOrderService.comp_order_item(
                item.pk,
                reason="Paid order",
            )
        with self.assertRaises(RestaurantServiceError):
            RestaurantOrderService.update_order_item_status(
                item.pk,
                RestaurantOrderItem.KitchenStatus.PREPARING,
            )
        with self.assertRaises(RestaurantServiceError):
            RestaurantOrderService.add_items(
                order.pk,
                [{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                }],
            )
        with self.assertRaises(RestaurantServiceError):
            RestaurantOrderService.cancel_order(
                order.pk,
                reason="customer_changed_mind",
            )

        order.refresh_from_db()
        self.assertEqual(order.sales_invoice_id, invoice.pk)
        item.refresh_from_db()
        self.assertEqual(item.quantity, Decimal("1.00"))
        self.assertFalse(item.is_voided)
        self.assertFalse(item.is_comped)

    def test_sale_succeeds_when_inventory_tracking_is_disabled_without_recipe(self):
        self.menu_item.tracks_inventory = False
        self.menu_item.save(update_fields=("tracks_inventory",))
        RecipeIngredient.objects.filter(menu_item=self.menu_item).delete()
        order = self._create_ready_dine_in_order()

        invoice = RestaurantOrderService.settle_order(
            order.pk,
            payment_type="cash",
        )

        self.assertTrue(invoice.is_posted)
        self.assertEqual(InventoryMovement.objects.count(), 0)
        self.assertEqual(CashMovement.objects.count(), 1)

    def test_sale_succeeds_without_inventory_tracking_even_when_stock_is_empty(self):
        self.menu_item.tracks_inventory = False
        self.menu_item.save(update_fields=("tracks_inventory",))
        order = self._create_ready_dine_in_order()

        invoice = RestaurantOrderService.settle_order(
            order.pk,
            payment_type="cash",
        )

        self.assertTrue(invoice.is_posted)
        self.assertEqual(self.ingredient.stock_balance, Decimal("0.00"))
        self.assertEqual(InventoryMovement.objects.count(), 0)
        self.assertEqual(CashMovement.objects.count(), 1)

    @override_settings(RETAIL_SALES_ENABLED=False)
    def test_inventory_off_and_retail_sales_disabled_allow_restaurant_sale_and_return(self):
        SystemSetting.objects.filter(company=self.branch.company).update(
            inventory_enabled=False,
        )
        order = self._create_ready_dine_in_order()
        item = order.items.get()
        user = self._create_user_with_till(
            username="inventory-off-return",
            password="h3-test-password",
            is_superuser=True,
        )

        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "120.00"}],
            recorded_by=user,
        )
        order.refresh_from_db()
        self.assertIsNotNone(order.sales_invoice_id)
        self.assertEqual(InventoryMovement.objects.count(), 0)

        RestaurantReturnService.create_return(
            order.pk,
            {
                item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.STOCK,
                },
            },
            refund_method=OrderReturn.RefundMethod.ORIGINAL,
            reason="Return while inventory is disabled",
            user=user,
        )

        self.assertEqual(InventoryMovement.objects.count(), 0)
        self.assertEqual(self.ingredient.stock_balance, Decimal("0.00"))

    def test_insufficient_recipe_stock_rolls_back_payment_and_invoice(self):
        SystemSetting.objects.filter(company=self.branch.company).update(
            inventory_block_negative_stock=True,
        )
        self._add_ingredient_stock(Decimal("0.1000"))
        order = self._create_ready_dine_in_order()

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "Insufficient stock for Flour",
        ):
            RestaurantOrderService.settle_order(
                order.pk,
                payment_type="cash",
            )

        order.refresh_from_db()
        self.assertIsNone(order.sales_invoice_id)
        self.assertEqual(order.status, RestaurantOrder.Status.READY)
        self.assertEqual(CashMovement.objects.count(), 0)
        self.assertEqual(self.ingredient.stock_balance, Decimal("0.1000"))
        self.assertFalse(
            InventoryMovement.objects.filter(
                product=self.ingredient,
                movement_type="SALE",
            ).exists()
        )

    def test_order_cannot_be_paid_before_sending_to_kitchen(self):
        self._add_ingredient_stock(Decimal("2.0000"))
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.DINE_IN,
            table_id=self.table.pk,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "The order must be sent to the kitchen before payment.",
        ):
            RestaurantOrderService.settle_order(order.pk, payment_type="cash")

    def test_dashboard_uses_restaurant_orders_and_sales(self):
        self._add_ingredient_stock(Decimal("2.0000"))
        order = self._create_ready_dine_in_order(quantity="2")
        self._login_as_superuser()
        user = get_user_model().objects.get(username="restaurant-admin")
        _, invoice = RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "240.00"}],
            recorded_by=user,
        )
        order_item = order.items.get()
        RestaurantReturnService.create_return(
            order.pk,
            {
                order_item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.WASTE,
                },
            },
            refund_method=OrderReturn.RefundMethod.CARD,
            reason="Dashboard return test",
            user=user,
        )
        RestaurantOrderItemVoid.objects.create(
            branch=self.branch,
            order_item=order_item,
            item_name=order_item.item_name,
            quantity=Decimal("0.25"),
            unit_price=Decimal("120.00"),
            reason=RestaurantOrderItemVoid.Reason.CUSTOMER_CHANGED_MIND,
            sent_to_kitchen=True,
            created_by=user,
        )

        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Dark mode")
        self.assertNotRegex(response.content.decode(), r"[\u0600-\u06FF]")
        self.assertNotContains(response, "Welcome to")
        self.assertContains(response, "Select dashboard date range")
        self.assertContains(response, "Double-click a day to view it")
        self.assertContains(response, "Net sales")
        self.assertContains(response, "Average check")
        self.assertContains(response, "Voided items (pre-tax)")
        self.assertContains(response, reverse("voids_returns_report"))
        self.assertContains(response, "Sales by hour")
        self.assertContains(response, "Payments by method")
        self.assertContains(response, "Order type analysis")
        self.assertContains(response, "Live")
        self.assertNotContains(response, "Needs attention")
        self.assertNotContains(response, "vs yesterday")
        self.assertContains(response, "static/css/components/components.css")
        self.assertContains(response, "static/css/pages/restaurant-dashboard.css")
        self.assertContains(response, "Orders")
        self.assertNotContains(response, "Sales for selected period")
        self.assertNotContains(response, "Cash balance")
        self.assertNotContains(response, "Menu items")
        self.assertNotContains(response, "Stock alerts")
        self.assertEqual(response.context["today_sales_count"], 1)
        self.assertEqual(response.context["average_check"]["order_count"], 1)
        self.assertEqual(
            response.context["average_check"]["net_sales"],
            Decimal("120.00"),
        )
        self.assertEqual(
            response.context["average_check"]["average_check_value"],
            Decimal("120.00"),
        )
        average_check_report = self.client.get(
            reverse("average_check_report"),
        )
        self.assertEqual(average_check_report.status_code, 200)
        self.assertEqual(
            average_check_report.context["table_rows"],
            [(
                response.context["average_check"]["order_count"],
                response.context["average_check"]["net_sales"],
                response.context["average_check"]["average_check_value"],
            )],
        )
        self.assertEqual(
            response.context["net_sales_total"],
            invoice.net_total + invoice.vat_amount
            - order.returns.get().total_amount,
        )
        self.assertEqual(
            response.context["net_payments_total"],
            invoice.net_total
            - order.returns.get().total_amount,
        )
        self.assertEqual(response.context["orders_count"], 1)
        self.assertEqual(response.context["returns_count"], 1)
        self.assertEqual(
            response.context["returns_total"],
            order.returns.get().total_amount,
        )
        self.assertEqual(response.context["voids_count"], 1)
        self.assertEqual(response.context["voids_total"], Decimal("30.00"))
        self.assertEqual(response.context["voids_percentage"], Decimal("25.0"))
        self.assertEqual(
            response.context["order_products"][0]["product__name"],
            "Sample dish",
        )
        self.assertEqual(response.context["order_products"][0]["sold_qty"], Decimal("1.00"))
        self.assertEqual(response.context["order_products"][0]["net_sales"], Decimal("120.00"))
        self.assertContains(response, "1 sold")
        self.assertEqual(len(response.context["hourly_sales"]), 1)
        self.assertEqual(
            sum(point["amount"] for point in response.context["hourly_sales"]),
            response.context["net_sales_total"],
        )
        self.assertContains(response, reverse("restaurant:order_detail", args=(order.pk,)))
        self.assertContains(response, "120.00")

        till = TillSession.objects.get(opened_by=user, status="OPEN")
        close_till_session(
            till_session_id=till.pk,
            cashier=user,
            closing_amount=till_session_totals(till)["expected_amount"],
        )
        default_till = TillSession.objects.get(
            opened_by=self.default_user,
            status="OPEN",
        )
        close_till_session(
            till_session_id=default_till.pk,
            cashier=self.default_user,
            closing_amount=till_session_totals(default_till)["expected_amount"],
        )
        end_of_day = EndOfDayService.close_day(closed_by=user)
        end_of_day_report = build_end_of_day_report_data(end_of_day)
        self.assertEqual(
            response.context["net_sales_total"],
            end_of_day_report["figures"]["net_sales"],
        )
        self.assertEqual(
            response.context["average_check"]["net_sales"],
            end_of_day_report["figures"]["net_sales"],
        )

    def test_dashboard_product_quantity_trims_trailing_zeroes(self):
        self._add_ingredient_stock(Decimal("3.0000"))
        user = self._login_as_superuser()
        order = self._create_ready_dine_in_order(quantity="2.5")
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "300.00"}],
            recorded_by=user,
        )

        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "2.5 sold")

    def test_dashboard_hourly_sales_uses_exact_settlement_hour_buckets(self):
        self._add_ingredient_stock(Decimal("1.0000"))
        user = self._login_as_superuser()
        business_date = timezone.localdate()
        expected = {
            hour: Decimal("0.00")
            for hour in range(24)
        }
        expected[10] = Decimal("240.00")
        expected[15] = Decimal("120.00")
        returned_order = None
        settlement_times = []

        for hour in (10, 10, 15):
            order = self._create_ready_dine_in_order()
            payment, invoice = RestaurantOrderService.record_payment(
                order.pk,
                [{"payment_type": "cash", "amount": "120.00"}],
                recorded_by=user,
            )
            if returned_order is None:
                returned_order = order
            settled_at = timezone.make_aware(
                datetime.combine(business_date, time(hour=hour)),
                timezone.get_current_timezone(),
            )
            settlement_times.append((payment.pk, settled_at))
        returned_item = returned_order.items.get()
        created_return = RestaurantReturnService.create_return(
            returned_order.pk,
            {
                returned_item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.WASTE,
                },
            },
            refund_method=OrderReturn.RefundMethod.CASH,
            reason="Negative dashboard hour test",
            user=user,
        )
        return_time = timezone.make_aware(
            datetime.combine(business_date, time(hour=23)),
            timezone.get_current_timezone(),
        )
        OrderReturn.objects.filter(pk=created_return.pk).update(
            created_at=return_time,
        )
        for payment_id, settled_at in settlement_times:
            RestaurantPayment.objects.filter(pk=payment_id).update(
                created_at=settled_at,
            )
        expected[23] = Decimal("-120.00")

        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [
                (point["hour"], point["amount"])
                for point in response.context["hourly_sales"]
            ],
            [
                (10, expected[10]),
                (15, expected[15]),
                (23, expected[23]),
            ],
        )
        self.assertEqual(
            [point["amount_display"] for point in response.context["hourly_sales"]],
            ["240", "120", "-120"],
        )
        self.assertEqual(
            [
                point["hour"]
                for point in response.context["hourly_sales"]
                if point["is_peak"]
            ],
            [10],
        )
        negative_point = response.context["hourly_sales"][-1]
        self.assertTrue(negative_point["is_negative"])
        self.assertFalse(negative_point["is_peak"])
        self.assertContains(response, "tb-hourly-bar--negative")

    def test_dashboard_vat_and_return_totals_reconcile(self):
        setting = SystemSetting.objects.get(company=self.branch.company)
        setting.default_vat_enabled = True
        setting.vat_rate = Decimal("14.00")
        setting.save(update_fields=("default_vat_enabled", "vat_rate"))
        self._add_ingredient_stock(Decimal("2.0000"))
        order = self._create_ready_dine_in_order(quantity="2")
        self._login_as_superuser()
        user = get_user_model().objects.get(username="restaurant-admin")
        _, invoice = RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "273.60"}],
            recorded_by=user,
        )
        order_item = order.items.get()
        RestaurantReturnService.create_return(
            order.pk,
            {
                order_item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.WASTE,
                },
            },
            refund_method=OrderReturn.RefundMethod.CASH,
            reason="VAT dashboard reconciliation test",
            user=user,
        )

        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(invoice.vat_amount, Decimal("33.60"))
        self.assertEqual(
            order.returns.get().lines.get().tax_amount,
            Decimal("16.80"),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["net_sales_total"], Decimal("120.00"))
        self.assertEqual(response.context["taxes_total"], Decimal("16.80"))
        self.assertEqual(response.context["net_payments_total"], Decimal("136.80"))
        self.assertEqual(
            sum(point["amount"] for point in response.context["hourly_sales"]),
            Decimal("120.00"),
        )

    def test_dashboard_reconciles_discount_service_comp_and_partial_return(self):
        user, order, invoice, _ = self._create_discount_comp_return_sale()
        self.client.force_login(user)

        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(invoice.invoice_total, Decimal("240.00"))
        self.assertEqual(invoice.discount_amount, Decimal("24.00"))
        self.assertEqual(invoice.charge_amount, Decimal("25.92"))
        self.assertEqual(invoice.vat_amount, Decimal("33.87"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["net_sales_total"], Decimal("108.00"))
        self.assertEqual(response.context["taxes_total"], Decimal("16.93"))
        self.assertEqual(response.context["service_total"], Decimal("12.96"))
        self.assertEqual(response.context["net_payments_total"], Decimal("137.89"))
        self.assertEqual(
            response.context["payments_received_total"]
            - response.context["payment_refunds_total"],
            response.context["total_with_tax"],
        )
        self.assertEqual(
            response.context["payment_reconciliation_difference"],
            Decimal("0.00"),
        )
        self.assertContains(response, "Payments received")
        self.assertContains(response, "Refunds")
        self.assertContains(response, "Net payments")
        self.assertContains(response, "Total (net + VAT + service)")
        self.assertEqual(
            sum(point["amount"] for point in response.context["hourly_sales"]),
            Decimal("108.00"),
        )

    def test_dashboard_eod_sales_and_payment_reports_reconcile(self):
        user, order, invoice, payment = self._create_discount_comp_return_sale()
        BranchMembership.objects.get_or_create(
            user=user,
            branch=self.branch,
            defaults={"is_default": True},
        )
        self.client.force_login(user)
        session = self.client.session
        session["active_branch_id"] = str(self.branch.pk)
        session.save()

        today = timezone.localdate()
        dashboard_response = self.client.get(
            reverse("restaurant:dashboard"),
            {"from": today.isoformat(), "to": today.isoformat()},
        )
        date_params = {
            "date_from": today.isoformat(),
            "date_to": today.isoformat(),
        }
        sales_response = self.client.get(
            reverse("sales_report"),
            date_params,
        )
        payments_response = self.client.get(
            reverse("payment_report"),
            date_params,
        )
        self.assertIsNotNone(payment.till_session_id)
        for till in TillSession.objects.filter(
            branch=self.branch,
            status="OPEN",
        ):
            expected_cash = till_session_totals(till)["expected_amount"]
            TillSession.objects.filter(pk=till.pk).update(
                status="CLOSED",
                closed_at=timezone.now(),
                closed_by=user,
                expected_amount=expected_cash,
                closing_amount=expected_cash,
                variance=Decimal("0.00"),
            )
        self.open_day.opened_by = user
        self.open_day.save(update_fields=("opened_by",))
        end_of_day = EndOfDayService.close_day(
            closed_by=user,
            business_date=today,
        )
        end_of_day_response = self.client.get(
            reverse("end_of_day_report", args=(end_of_day.pk,)),
        )
        if not OpenOfDay._base_manager.filter(
            branch=self.branch,
            status="READY",
        ).exists():
            OpenOfDay.objects.create(
                branch=self.branch,
                branch_name=self.branch.name,
                branch_reference=self.branch.code,
                business_date=today + timedelta(days=1),
                status="READY",
            )
        closed_dashboard_response = self.client.get(
            reverse("restaurant:dashboard"),
        )

        self.assertEqual(dashboard_response.status_code, 200)
        self.assertEqual(closed_dashboard_response.status_code, 200)
        self.assertEqual(sales_response.status_code, 200)
        self.assertEqual(payments_response.status_code, 200)
        self.assertEqual(end_of_day_response.status_code, 200)
        dashboard = dashboard_response.context
        closed_dashboard = closed_dashboard_response.context
        sales = sales_response.context["report"]
        payments = payments_response.context["totals"]
        end_of_day_totals = end_of_day.summary["totals"]
        end_of_day_report_totals = end_of_day_response.context["summary"]["totals"]
        self.assertEqual(dashboard["net_sales_total"], Decimal("108.00"))
        self.assertEqual(
            closed_dashboard["selected_start_date"],
            today,
        )
        self.assertEqual(
            closed_dashboard["net_sales_total"],
            Decimal(end_of_day_totals["net_sales"]),
        )
        self.assertContains(
            closed_dashboard_response,
            f"Last closed day: {today:%d %b %Y}",
        )
        self.assertEqual(
            sum(
                (row["sales_total"] for row in dashboard["order_type_analysis"]),
                Decimal("0.00"),
            ),
            dashboard["net_sales_total"],
        )
        dine_in = next(
            row for row in dashboard["order_type_analysis"]
            if row["key"] == RestaurantOrder.OrderType.DINE_IN
        )
        self.assertEqual(dine_in["sales_total"], Decimal("108.00"))
        self.assertEqual(dine_in["sales_percentage"], Decimal("100.0"))
        self.assertEqual(sales["net_sales"], dashboard["net_sales_total"])
        self.assertEqual(
            payments["net_sales"],
            dashboard["net_sales_total"],
        )
        self.assertEqual(
            Decimal(end_of_day_totals["net_sales"]),
            dashboard["net_sales_total"],
        )
        self.assertEqual(
            Decimal(end_of_day_report_totals["net_sales"]),
            dashboard["net_sales_total"],
        )
        self.assertEqual(sales["taxes"], dashboard["taxes_total"])
        self.assertEqual(payments["taxes"], dashboard["taxes_total"])
        self.assertEqual(
            Decimal(end_of_day_totals["tax"]),
            dashboard["taxes_total"],
        )
        self.assertEqual(
            Decimal(end_of_day_report_totals["tax"]),
            dashboard["taxes_total"],
        )
        self.assertEqual(sales["charge_amount"], dashboard["service_total"])
        self.assertEqual(payments["service"], dashboard["service_total"])
        self.assertEqual(
            Decimal(end_of_day_totals["service"]),
            dashboard["service_total"],
        )
        self.assertEqual(
            Decimal(end_of_day_report_totals["service"]),
            dashboard["service_total"],
        )
        self.assertEqual(
            payments["net_amount"],
            dashboard["net_payments_total"],
        )
        self.assertEqual(
            Decimal(end_of_day_totals["net_payments"]),
            dashboard["net_payments_total"],
        )
        self.assertEqual(
            Decimal(end_of_day_report_totals["net_payments"]),
            dashboard["net_payments_total"],
        )
        self.assertEqual(
            sales["total_after_returns"],
            dashboard["net_payments_total"],
        )
        item_summary = next(
            row for row in end_of_day.summary["item_sales"]
            if row["product_code"] == self.menu_item.product.product_code
        )
        self.assertEqual(
            Decimal(item_summary["returned_quantity"]),
            Decimal("1.00"),
        )
        self.assertEqual(
            Decimal(item_summary["return_amount"]),
            Decimal("137.90"),
        )
        order.refresh_from_db()
        self.assertEqual(order.sales_invoice_id, invoice.pk)

    def test_dashboard_uses_brand_name_and_filters_sales_by_selected_date(self):
        setting = SystemSetting.objects.get(company=self.branch.company)
        setting.brand_name = "Restaurant Brand"
        setting.save(update_fields=("brand_name",))
        self._add_ingredient_stock(Decimal("2.0000"))
        user = self._login_as_superuser()
        till = TillSession.objects.get(opened_by=user, status="OPEN")
        order = self._create_ready_dine_in_order()
        invoice = RestaurantOrderService.settle_order(
            order.pk,
            payment_type="cash",
        )
        order.till_session = till
        order.save(update_fields=("till_session",))
        invoice.till_session = till
        invoice.save(update_fields=("till_session",))
        yesterday = timezone.localdate() - timedelta(days=1)
        SalesInvoice.objects.filter(pk=invoice.pk).update(
            invoice_date=timezone.now() - timedelta(days=1),
        )

        response = self.client.get(reverse("restaurant:dashboard"), {
            "from": yesterday.isoformat(),
            "to": yesterday.isoformat(),
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Dashboard")
        self.assertNotContains(response, "Welcome to")
        self.assertEqual(response.context["company_name"], "Restaurant Brand")
        self.assertNotContains(response, "Restaurant Co</span>")
        self.assertEqual(response.context["today_sales_count"], 0)
        self.assertEqual(response.context["selected_start_date"], yesterday)
        self.assertEqual(response.context["selected_end_date"], yesterday)
        self.assertContains(response, f'data-selected-from="{yesterday.isoformat()}"')
        self.assertContains(response, f'data-selected-to="{yesterday.isoformat()}"')

        today = timezone.localdate()
        response = self.client.get(reverse("restaurant:dashboard"), {
            "from": today.isoformat(),
            "to": today.isoformat(),
        })
        self.assertEqual(response.context["today_sales_count"], 1)

    def test_dashboard_defaults_to_business_date_for_after_midnight_settlement(self):
        user = self._login_as_superuser()
        business_date = timezone.localdate() - timedelta(days=1)
        TillSession.objects.filter(
            branch=self.branch,
            status="OPEN",
        ).update(business_date=business_date)
        self.open_day.business_date = business_date
        self.open_day.save(update_fields=("business_date",))

        self._add_ingredient_stock(Decimal("0.2500"))
        order = self._create_ready_dine_in_order()
        payment, invoice = RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "120.00"}],
            recorded_by=user,
        )
        settlement_time = timezone.make_aware(
            datetime.combine(business_date + timedelta(days=1), time(0, 30)),
            ZoneInfo("Africa/Cairo"),
        )
        RestaurantPayment.objects.filter(pk=payment.pk).update(
            created_at=settlement_time,
        )
        SalesInvoice.objects.filter(pk=invoice.pk).update(
            invoice_date=settlement_time + timedelta(hours=2),
        )

        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["selected_start_date"],
            business_date,
        )
        self.assertContains(
            response,
            f"Business day: {business_date:%d %b %Y} (OPEN)",
        )
        self.assertEqual(response.context["net_sales_total"], Decimal("120.00"))
        self.assertEqual(
            [(point["hour"], point["amount"]) for point in response.context["hourly_sales"]],
            [(0, Decimal("120.00"))],
        )

    def test_all_branches_dashboard_uses_each_branch_business_date(self):
        user = self._login_as_superuser()
        self._add_ingredient_stock(Decimal("1.0000"))
        order = self._create_ready_dine_in_order()
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "120.00"}],
            recorded_by=user,
        )

        other_branch = Branch.objects.create(
            company=self.branch.company,
            code="SECOND",
            name="Second Branch",
        )
        other_business_date = timezone.localdate() - timedelta(days=1)
        branch_token = set_active_branch(other_branch)
        try:
            cashbox = CashBox.objects.create(
                branch=other_branch,
                name="Second branch cash box",
            )
            current_till = TillSession.objects.create(
                branch=other_branch,
                cashbox=cashbox,
                branch_name=other_branch.name,
                branch_reference=other_branch.code,
                business_date=other_business_date,
            )
            OpenOfDay.objects.create(
                branch=other_branch,
                branch_name=other_branch.name,
                branch_reference=other_branch.code,
                business_date=other_business_date,
                status="OPEN",
            )
            invoice = SalesInvoice.objects.create(
                branch=other_branch,
                invoice_no="SECOND-BRANCH-SALE",
                customer=self.customer,
                till_session=current_till,
                invoice_total=Decimal("200.00"),
                net_total=Decimal("200.00"),
                payment_type="cash",
                payment_amount=Decimal("200.00"),
                is_vat_enabled=False,
                vat_amount=Decimal("0.00"),
                is_posted=True,
            )
            RestaurantOrder.objects.create(
                branch=other_branch,
                order_number="SECOND-BRANCH-ORDER",
                order_type=RestaurantOrder.OrderType.TAKEAWAY,
                status=RestaurantOrder.Status.COMPLETED,
                financial_status=RestaurantOrder.FinancialStatus.PAID,
                till_session=current_till,
                sales_invoice=invoice,
            )

            next_day_till = TillSession.objects.create(
                branch=other_branch,
                cashbox=cashbox,
                branch_name=other_branch.name,
                branch_reference=other_branch.code,
                business_date=timezone.localdate(),
            )
            next_day_invoice = SalesInvoice.objects.create(
                branch=other_branch,
                invoice_no="SECOND-BRANCH-NEXT-DAY-SALE",
                customer=self.customer,
                till_session=next_day_till,
                invoice_total=Decimal("999.00"),
                net_total=Decimal("999.00"),
                payment_type="cash",
                payment_amount=Decimal("999.00"),
                is_vat_enabled=False,
                vat_amount=Decimal("0.00"),
                is_posted=True,
            )
            RestaurantOrder.objects.create(
                branch=other_branch,
                order_number="SECOND-BRANCH-NEXT-DAY-ORDER",
                order_type=RestaurantOrder.OrderType.TAKEAWAY,
                status=RestaurantOrder.Status.COMPLETED,
                financial_status=RestaurantOrder.FinancialStatus.PAID,
                till_session=next_day_till,
                sales_invoice=next_day_invoice,
            )
        finally:
            reset_active_branch(branch_token)

        response = self.client.get(
            reverse("restaurant:dashboard"),
            {"branch": "all"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["business_day_header"],
            "All branches · each branch's business date",
        )
        self.assertContains(
            response,
            f"Second Branch: {other_business_date:%d %b %Y} (open)",
        )
        self.assertEqual(response.context["today_sales_count"], 2)
        self.assertEqual(response.context["net_sales_total"], Decimal("320.00"))

    def test_dashboard_branch_scope_respects_branch_permissions(self):
        other_branch = Branch.objects.create(
            company=self.branch.company,
            code="RESTRICTED",
            name="Restricted Branch",
        )
        user, _ = self._create_user_without_till(
            "dashboard-limited-user",
            ("dashboard.view",),
        )
        BranchMembership.objects.create(
            user=user,
            branch=other_branch,
        )
        self.client.force_login(user)

        all_branches_response = self.client.get(
            reverse("restaurant:dashboard"),
            {"branch": "all"},
        )
        restricted_branch_response = self.client.get(
            reverse("restaurant:dashboard"),
            {"branch": str(other_branch.pk)},
        )

        self.assertEqual(all_branches_response.status_code, 200)
        self.assertEqual(
            [branch.pk for branch in all_branches_response.context["dashboard_branch_options"]],
            [self.branch.pk],
        )
        self.assertEqual(restricted_branch_response.status_code, 403)

    def test_modifier_selection_is_required_and_added_to_unit_price(self):
        group = MenuModifierGroup.objects.create(
            company=self.branch.company,
            name="Choose a side",
            minimum_selections=1,
            maximum_selections=1,
        )
        option = MenuModifierOption.objects.create(
            company=self.branch.company,
            group=group,
            name="Fries",
            price_delta=Decimal("15.00"),
        )
        self.menu_item.modifier_groups.add(group)

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "Select between 1 and 1 options for Choose a side.",
        ):
            RestaurantOrderService.create_order(
                order_type=RestaurantOrder.OrderType.DINE_IN,
                table_id=self.table.pk,
                lines=[{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                }],
            )

        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.DINE_IN,
            table_id=self.table.pk,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [option.pk],
            }],
        )
        item = order.items.get()

        self.assertEqual(item.unit_price, Decimal("135.00"))
        self.assertEqual(item.selected_modifiers.get().option_name, "Fries")

    def test_partial_void_before_kitchen_send_keeps_remaining_quantity(self):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "3",
                "modifier_option_ids": [],
            }],
        )
        item = order.items.get()

        void = RestaurantOrderService.void_order_item(
            item.pk,
            quantity=Decimal("1"),
            reason="",
        )

        item.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(item.quantity, Decimal("2.00"))
        self.assertEqual(item.kitchen_status, "new")
        self.assertFalse(item.is_voided)
        self.assertEqual(order.status, RestaurantOrder.Status.DRAFT)
        self.assertFalse(void.sent_to_kitchen)
        self.assertEqual(void.quantity, Decimal("1.00"))
        self.assertEqual(void.unit_price, Decimal("120.00"))
        self.assertEqual(void.reason, "")
        self.assertIsNone(void.kitchen_ticket_id)

    def test_cashier_can_void_new_item_without_reason(self):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                },
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                },
            ],
        )
        item = order.items.first()
        cashier, _ = self._create_user_with_authorities(
            "new-item-cashier",
            ("restaurant.access",),
        )
        self.client.force_login(cashier)

        response = self.client.post(
            reverse(
                "restaurant:order_item_void",
                args=(order.pk, item.pk),
            ),
            {"quantity": "1"},
        )

        self.assertRedirects(
            response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        void = RestaurantOrderItemVoid.objects.get(order_item=item)
        self.assertEqual(void.reason, "")
        self.assertFalse(void.sent_to_kitchen)
        self.assertEqual(void.created_by, cashier)
        self.assertTrue(
            AuditLog.objects.filter(
                action="LINE_VOIDED",
                entity_type="restaurant_order_item",
                entity_id=item.pk,
                actor=cashier,
            ).exists()
        )

    def test_sent_void_requires_reason_and_manager_pin_and_prints_same_printer(self):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "2",
                "modifier_option_ids": [],
            }],
        )
        printer = self._assign_kitchen_printer()
        original_ticket = RestaurantOrderService.send_to_kitchen(order.pk)
        item = order.items.get()
        RestaurantOrderService.update_order_item_status(
            item.pk,
            RestaurantOrderItem.KitchenStatus.PREPARING,
        )
        cashier, _ = self._create_user_with_authorities(
            "void-cashier",
            ("restaurant.access",),
        )
        manager, _ = self._create_user_with_authorities(
            "void-manager",
            ("restaurant.manage_orders",),
        )
        manager_pin = RestaurantVoidApprovalPIN(user=manager)
        manager_pin.set_pin("2468")
        manager_pin.save()

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "Manager approval PIN is required",
        ):
            RestaurantOrderService.void_order_item(
                item.pk,
                quantity=Decimal("1"),
                reason=RestaurantOrderItemVoid.Reason.ITEM_UNAVAILABLE,
                user=cashier,
            )
        with self.assertRaisesMessage(
            RestaurantServiceError,
            "Choose a valid void reason.",
        ):
            RestaurantOrderService.void_order_item(
                item.pk,
                quantity=Decimal("1"),
                reason="",
                manager_username=manager.username,
                manager_pin="2468",
                user=cashier,
            )
        self.client.force_login(cashier)
        failed_approval = self.client.post(
            reverse("restaurant:order_item_void", args=(order.pk, item.pk)),
            {
                "quantity": "1",
                "reason": RestaurantOrderItemVoid.Reason.ITEM_UNAVAILABLE,
                "manager_username": manager.username,
                "manager_pin": "0000",
            },
        )
        self.assertRedirects(
            failed_approval,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action="VOID_FAILED",
                entity_type="restaurant_order_item",
                entity_id=item.pk,
                actor=cashier,
            ).exists()
        )
        manager_pin.refresh_from_db()
        self.assertEqual(manager_pin.failed_attempts, 1)
        self.assertTrue(
            AuditLog.objects.filter(
                action="PIN_FAILED",
                actor=cashier,
            ).exists()
        )

        self._add_ingredient_stock(Decimal("0.2500"))
        void = RestaurantOrderService.void_order_item(
            item.pk,
            quantity=Decimal("1"),
            reason=RestaurantOrderItemVoid.Reason.ITEM_UNAVAILABLE,
            manager_username=manager.username,
            manager_pin="2468",
            user=cashier,
        )

        self.assertEqual(void.approved_by, manager)
        self.assertEqual(
            void.kitchen_status,
            RestaurantOrderItem.KitchenStatus.PREPARING,
        )
        self.assertTrue(void.is_waste)
        item.refresh_from_db()
        self.assertTrue(item.is_waste)
        self.assertEqual(item.void_reason, "item_unavailable")
        self.assertEqual(item.void_note, "")
        self.assertTrue(void.kitchen_ticket.is_void_ticket)
        self.assertTrue(
            void.kitchen_ticket.print_jobs.filter(printer=printer).exists()
        )
        self.assertTrue(
            KitchenTicketPrinterRoute.objects.filter(
                ticket_item__ticket=void.kitchen_ticket,
                printer=printer,
            ).exists()
        )
        printed_ticket = render_kitchen_ticket(
            void.kitchen_ticket,
            printer,
            void.kitchen_ticket.items.filter(
                printer_routes__printer=printer,
            ),
        )
        self.assertIn(b"VOID TICKET", printed_ticket)
        self.assertIn(b"Reason: Item unavailable", printed_ticket)
        self.assertTrue(original_ticket.items.exists())

    def test_void_sent_items_permission_skips_manager_pin_and_sent_is_not_waste(self):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        self._assign_kitchen_printer()
        RestaurantOrderService.send_to_kitchen(order.pk)
        item = order.items.get()
        cashier, _ = self._create_user_with_authorities(
            "authorized-void-cashier",
            (
                "restaurant.access",
                "restaurant.can_void_sent_items",
            ),
        )

        void = RestaurantOrderService.void_order_item(
            item.pk,
            quantity=Decimal("1"),
            reason=RestaurantOrderItemVoid.Reason.WRONG_ITEM_ENTERED,
            user=cashier,
        )

        self.assertTrue(void.sent_to_kitchen)
        self.assertFalse(void.is_waste)
        self.assertIsNone(void.approved_by_id)

    def test_sent_whole_order_void_requires_reason_and_keeps_void_ticket(self):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        printer = self._assign_kitchen_printer()
        original_ticket = RestaurantOrderService.send_to_kitchen(order.pk)
        item = order.items.get()
        cashier, _ = self._create_user_with_authorities(
            "whole-void-cashier",
            ("restaurant.access",),
        )
        manager, _ = self._create_user_with_authorities(
            "whole-void-manager",
            ("restaurant.manage_orders",),
        )
        manager_pin = RestaurantVoidApprovalPIN(user=manager)
        manager_pin.set_pin("1357")
        manager_pin.save()

        voided_order = RestaurantOrderService.cancel_order(
            order.pk,
            reason="customer_changed_mind",
            manager_username=manager.username,
            manager_pin="1357",
            user=cashier,
        )

        item.refresh_from_db()
        voided_order.refresh_from_db()
        void = RestaurantOrderItemVoid.objects.get(order_item=item)
        void_ticket = void.kitchen_ticket
        self.assertEqual(voided_order.status, RestaurantOrder.Status.VOIDED)
        self.assertEqual(voided_order.void_reason, "customer_changed_mind")
        self.assertEqual(voided_order.void_approved_by, manager)
        self.assertTrue(item.is_voided)
        self.assertEqual(void.approved_by, manager)
        self.assertEqual(void.reason, "customer_changed_mind")
        self.assertFalse(void.is_waste)
        self.assertTrue(void_ticket.is_void_ticket)
        self.assertTrue(void_ticket.print_jobs.filter(printer=printer).exists())
        original_ticket.refresh_from_db()
        self.assertEqual(original_ticket.status, "cancelled")

    def test_full_void_keeps_line_and_excludes_it_from_totals(self):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        item = order.items.get()

        RestaurantOrderService.void_order_item(
            item.pk,
            quantity=Decimal("1"),
            reason="",
        )

        item.refresh_from_db()
        order.refresh_from_db()
        self.assertTrue(item.is_voided)
        self.assertEqual(item.kitchen_status, RestaurantOrderItem.KitchenStatus.NEW)
        self.assertEqual(item.void_reason, "")
        self.assertIsNotNone(item.voided_at)
        self.assertEqual(order.financial_status, RestaurantOrder.FinancialStatus.VOIDED)
        self.assertEqual(order.items.count(), 1)
        setting = SystemSetting.objects.get(company=self.branch.company)
        self.assertEqual(
            RestaurantOrderService._calculate_order_totals(order, setting)["net_total"],
            Decimal("0.00"),
        )
        self.assertTrue(AuditLog.objects.filter(
            action="LINE_VOIDED",
            entity_type="restaurant_order_item",
            entity_id=item.pk,
        ).exists())
        self._login_as_superuser()
        response = self.client.get(
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertContains(response, "Voided")
        self.assertContains(response, "0.00")

    def test_service_api_void_line_and_order_validate_and_audit(self):
        user = get_user_model().objects.create_superuser(
            username="service-api-void-admin",
            email="service-api-void@example.com",
            password="test-pass-123",
        )
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "2",
                "modifier_option_ids": [],
            }],
        )
        item = order.items.get()

        updated_item = RestaurantOrderService.void_line(
            item,
            user,
            reason="",
            quantity=Decimal("1"),
        )

        self.assertFalse(updated_item.is_voided)
        self.assertEqual(updated_item.quantity, Decimal("1.000"))
        self.assertTrue(AuditLog.objects.filter(
            action="LINE_VOIDED",
            entity_id=item.pk,
        ).exists())

        second_order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        voided_order = RestaurantOrderService.void_order(
            second_order,
            user,
            RestaurantOrderItemVoid.Reason.CUSTOMER_CHANGED_MIND,
        )
        self.assertEqual(
            voided_order.status,
            RestaurantOrder.Status.VOIDED,
        )
        self.assertTrue(AuditLog.objects.filter(
            action="ORDER_VOIDED",
            entity_id=second_order.pk,
        ).exists())

    def test_service_api_comp_and_recalculate_totals(self):
        user, _ = self._create_user_with_authorities(
            "service-api-comp-cashier",
            ("restaurant.access",),
        )
        manager, _ = self._create_user_with_authorities(
            "service-api-comp-manager",
            ("restaurant.can_comp_items",),
        )
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                },
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                },
            ],
        )
        item = order.items.first()

        comped_item = RestaurantOrderService.comp_line(
            item,
            user,
            "Service recovery",
            approved_by=manager,
        )
        totals = RestaurantOrderService.recalculate_totals(order)

        self.assertTrue(comped_item.is_comped)
        self.assertEqual(comped_item.comped_by, user)
        self.assertEqual(comped_item.comp_approved_by, manager)
        self.assertEqual(comped_item.comp_reason, "Service recovery")
        self.assertEqual(totals["net_total"], Decimal("120.00"))
        self.assertTrue(AuditLog.objects.filter(
            action="COMP_APPLIED",
            entity_id=item.pk,
        ).exists())

    def test_service_api_return_accepts_order_and_actor_positionally(self):
        self._add_ingredient_stock(Decimal("1.0000"))
        user = self._create_superuser_with_till(
            username="service-api-return-admin",
            email="service-api-return@example.com",
            password="test-pass-123",
        )
        order = self._create_ready_dine_in_order()
        item = order.items.get()
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "120.00"}],
            recorded_by=user,
        )
        order.refresh_from_db()

        return_document = RestaurantReturnService.create_return(
            order,
            user,
            {
                item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.STOCK,
                },
            },
            OrderReturn.RefundMethod.CASH,
            "Service API return",
        )

        self.assertEqual(return_document.reason, "Service API return")
        self.assertEqual(return_document.created_by, user)
        self.assertEqual(return_document.total_amount, Decimal("120.00"))
        return_movement = InventoryMovement.objects.get(
            movement_type="RETURN",
        )
        self.assertEqual(return_movement.created_by, user)

    def test_order_item_kitchen_status_advances_one_step_and_is_audited(self):
        user = get_user_model().objects.create_user(
            username="kitchen-status-user",
            password="test-password",
        )
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        item = order.items.get()
        RestaurantOrderService.send_to_kitchen(order.pk, user=user)
        for status in (
            RestaurantOrderItem.KitchenStatus.PREPARING,
            RestaurantOrderItem.KitchenStatus.READY,
            RestaurantOrderItem.KitchenStatus.SERVED,
        ):
            item = RestaurantOrderService.update_order_item_status(
                item.pk,
                status,
                user=user,
            )
            self.assertEqual(item.kitchen_status, status)
        self.assertEqual(
            AuditLog.objects.filter(action="ORDER_ITEM_STATUS_CHANGED").count(),
            4,
        )
        with self.assertRaisesMessage(
            RestaurantServiceError,
            "Order item status must advance one step at a time.",
        ):
            RestaurantOrderService.update_order_item_status(
                item.pk,
                RestaurantOrderItem.KitchenStatus.PREPARING,
                user=user,
            )

    def test_order_cancellation_records_void_and_retains_line(self):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        item = order.items.get()

        RestaurantOrderService.cancel_order(
            order.pk,
            reason="customer_changed_mind",
        )

        order.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(order.financial_status, RestaurantOrder.FinancialStatus.VOIDED)
        self.assertEqual(order.status, RestaurantOrder.Status.VOIDED)
        self.assertTrue(item.is_voided)
        self.assertEqual(item.void_reason, "customer_changed_mind")
        self.assertTrue(AuditLog.objects.filter(
            action="ORDER_VOIDED",
            entity_type="restaurant_order",
            entity_id=order.pk,
        ).exists())

    def test_partial_void_after_kitchen_send_is_recorded_without_changing_ticket(self):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "2",
                "modifier_option_ids": [],
            }],
        )
        self._assign_kitchen_printer()
        ticket = RestaurantOrderService.send_to_kitchen(order.pk)
        ticket_item = ticket.items.get()
        item = order.items.get()

        self._login_as_superuser()
        user = get_user_model().objects.get(username="restaurant-admin")
        void = RestaurantOrderService.void_order_item(
            item.pk,
            quantity=Decimal("1"),
            reason=RestaurantOrderItemVoid.Reason.ITEM_UNAVAILABLE,
            user=user,
        )

        item.refresh_from_db()
        ticket_item.refresh_from_db()
        self.assertEqual(item.quantity, Decimal("1.00"))
        self.assertEqual(ticket_item.quantity, Decimal("2.00"))
        self.assertTrue(void.sent_to_kitchen)

    def test_void_rejects_excess_quantity_other_without_details_and_closed_order(self):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        item = order.items.get()

        with self.assertRaises(RestaurantServiceError):
            RestaurantOrderService.void_order_item(
                item.pk,
                quantity=Decimal("2"),
                reason=RestaurantOrderItemVoid.Reason.ITEM_UNAVAILABLE,
            )
        with self.assertRaisesMessage(
            RestaurantServiceError,
            "Enter details for this void reason.",
        ):
            RestaurantOrderService.void_order_item(
                item.pk,
                quantity=Decimal("1"),
                reason=RestaurantOrderItemVoid.Reason.OTHER,
            )
        self.assertFalse(RestaurantOrderItemVoid.objects.exists())

        order.status = RestaurantOrder.Status.COMPLETED
        order.save(update_fields=("status",))
        with self.assertRaisesMessage(
            RestaurantServiceError,
            "A paid or closed order cannot be voided.",
        ):
            RestaurantOrderService.void_order_item(
                item.pk,
                quantity=Decimal("1"),
                reason=RestaurantOrderItemVoid.Reason.ITEM_UNAVAILABLE,
            )

    def test_void_order_item_view_and_report_show_auditable_details(self):
        user = self._login_as_superuser()
        user = get_user_model().objects.get(username="restaurant-admin")
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "2",
                "modifier_option_ids": [],
            }],
        )
        till = TillSession.objects.filter(
            branch=self.branch,
            opened_by=user,
            status="OPEN",
        ).first()
        if till:
            order.till_session = till
            order.save(update_fields=("till_session",))
        item = order.items.get()

        response = self.client.post(
            reverse(
                "restaurant:order_item_void",
                args=(order.pk, item.pk),
            ),
            {
                "quantity": "1",
                "reason": RestaurantOrderItemVoid.Reason.OTHER,
                "reason_details": "Guest changed the order",
            },
        )

        self.assertRedirects(
            response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        void = RestaurantOrderItemVoid.objects.get()
        with self.assertRaises(ValidationError):
            void.delete()
        with self.assertRaises(ValidationError):
            RestaurantOrderItemVoid.objects.filter(pk=void.pk).delete()
        self.assertEqual(void.created_by, user)
        self.assertEqual(void.reason_details, "Guest changed the order")
        item.refresh_from_db()
        self.assertEqual(item.void_note, "Guest changed the order")
        void_audit = AuditLog.objects.get(action="LINE_VOIDED")
        self.assertEqual(void_audit.actor, user)
        self.assertEqual(void_audit.object_type, "restaurant_order_item")
        self.assertEqual(void_audit.object_id, item.pk)
        self.assertEqual(void_audit.reason, "Guest changed the order")
        self.assertEqual(void_audit.ip_address, "127.0.0.1")
        self.assertEqual(void_audit.before["quantity"], "2.00")
        self.assertEqual(
            Decimal(void_audit.after["quantity_voided"]),
            Decimal("1.00"),
        )
        self.assertEqual(
            Decimal(void_audit.details["quantity"]),
            Decimal("1.00"),
        )
        self.assertEqual(void_audit.details["sent_to_kitchen"], False)

        detail_response = self.client.get(
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertContains(detail_response, "Void history (1.00)")
        self.assertContains(detail_response, "Guest changed the order")

        report_response = self.client.get(reverse("voids_returns_report"))
        self.assertEqual(report_response.status_code, 200)
        report_row = next(
            row for row in report_response.context["rows"]
            if row.get("restaurant_void")
        )
        self.assertEqual(report_row["order_number"], order.order_number)
        self.assertEqual(report_row["reason"], "Other")
        self.assertFalse(report_row["sent_to_kitchen"])
        self.assertFalse(report_row["is_waste"])
        self.assertEqual(report_row["quantity"], Decimal("1.00"))
        self.assertEqual(report_row["amount"], Decimal("120.00"))
        filtered_report = self.client.get(
            reverse("voids_returns_report"),
            {
                "date_from": timezone.localdate().isoformat(),
                "date_to": timezone.localdate().isoformat(),
                "branch": str(self.branch.pk),
                "cashier": str(user.pk),
                "reason": "Guest changed",
            },
        )
        self.assertEqual(filtered_report.status_code, 200)
        self.assertEqual(len(filtered_report.context["rows"]), 1)
        self.assertEqual(
            filtered_report.context["totals"]["operation_count"],
            1,
        )
        self.assertEqual(
            filtered_report.context["totals"]["void_count"],
            1,
        )
        self.assertEqual(
            filtered_report.context["cashier_summaries"][0]["user"],
            user,
        )
        self.assertContains(filtered_report, "Activity by cashier")

    def test_pending_order_item_quantity_and_note_can_be_updated(self):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        item = order.items.get()

        updated = RestaurantOrderService.update_order_item(
            item.pk,
            quantity=Decimal("2.50"),
            notes="No onions",
        )

        self.assertEqual(updated.quantity, Decimal("2.50"))
        self.assertEqual(updated.notes, "No onions")
        sent_order = self._create_ready_dine_in_order()
        sent_item = sent_order.items.get()
        with self.assertRaisesMessage(
            RestaurantServiceError,
            "Sent items cannot be edited; void the quantity or add a new item.",
        ):
            RestaurantOrderService.update_order_item(
                sent_item.pk,
                quantity=Decimal("2"),
                notes="Changed after send",
            )

    def test_comp_sets_zero_price_and_keeps_audit_details(self):
        self._login_as_superuser()
        user = get_user_model().objects.get(username="restaurant-admin")
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "2",
                    "modifier_option_ids": [],
                },
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                },
            ],
        )
        item = order.items.first()

        response = self.client.post(
            reverse("restaurant:order_item_comp", args=(order.pk, item.pk)),
            {"reason": "Service recovery"},
        )

        self.assertRedirects(
            response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        item.refresh_from_db()
        self.assertTrue(item.is_comped)
        self.assertEqual(item.unit_price, Decimal("0.00"))
        self.assertEqual(item.comp_original_unit_price, Decimal("120.00"))
        self.assertEqual(item.comp_reason, "Service recovery")
        self.assertEqual(item.comped_by, user)
        self.assertEqual(item.comp_approved_by, user)
        self.assertIsNotNone(item.comped_at)
        comp_audit = AuditLog.objects.get(action="COMP_APPLIED")
        self.assertEqual(comp_audit.actor, user)
        self.assertEqual(comp_audit.details["comp_reason"], "Service recovery")

    def test_manager_pin_comp_approval_is_action_scoped_and_audited(self):
        cashier, _ = self._create_user_with_authorities(
            "comp-cashier",
            ("restaurant.access",),
        )
        manager, _ = self._create_user_with_authorities(
            "comp-manager",
            ("restaurant.can_comp_items",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=manager)
        approval_pin.set_pin("4826")
        approval_pin.save()
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                },
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                },
            ],
        )
        item = order.items.first()

        RestaurantOrderService.comp_order_item(
            item.pk,
            reason="Service recovery",
            manager_username=manager.username,
            manager_pin="4826",
            user=cashier,
        )

        item.refresh_from_db()
        self.assertEqual(item.comped_by, cashier)
        self.assertEqual(item.comp_approved_by, manager)
        self.assertFalse(
            cashier.role_assignments.filter(
                role__rolepermission__permission__code="restaurant.can_comp_items",
            ).exists()
        )
        approval_pin.refresh_from_db()
        self.assertNotIn("4826", approval_pin.pin_hash)
        self.assertEqual(
            AuditLog.objects.filter(action="COMP_APPLIED", actor=cashier).count(),
            1,
        )

    def test_service_api_manager_pin_returns_manager_and_audits_failure(self):
        cashier, _ = self._create_user_with_authorities(
            "service-pin-cashier",
            ("restaurant.access",),
        )
        manager, _ = self._create_user_with_authorities(
            "service-pin-manager",
            ("restaurant.can_comp_items",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=manager)
        approval_pin.set_pin("5824")
        approval_pin.save()
        context = {
            "manager_username": manager.username,
            "branch": self.branch,
            "permission_code": "restaurant.can_comp_items",
            "actor": cashier,
            "action": "comp",
            "entity_type": "restaurant_order_item",
            "entity_id": 42,
        }

        self.assertEqual(
            RestaurantOrderService.verify_manager_pin("5824", **context),
            manager,
        )
        self.assertIsNone(
            RestaurantOrderService.verify_manager_pin("0000", **context),
        )

        approval_pin.refresh_from_db()
        self.assertEqual(approval_pin.failed_attempts, 1)
        self.assertTrue(AuditLog.objects.filter(
            action="PIN_FAILED",
            actor=cashier,
            entity_id=42,
        ).exists())
        self.assertFalse(
            cashier.role_assignments.filter(
                role__rolepermission__permission__code="restaurant.can_comp_items",
            ).exists()
        )

    def test_manager_pin_locks_after_five_failures_and_resets_after_lockout(self):
        cashier, _ = self._create_user_with_authorities(
            "pin-cashier",
            ("restaurant.access",),
        )
        manager, _ = self._create_user_with_authorities(
            "pin-manager",
            ("restaurant.can_comp_items",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=manager)
        approval_pin.set_pin("4826")
        approval_pin.save()

        for _ in range(RestaurantManagerApprovalService.MAX_FAILED_ATTEMPTS):
            RestaurantManagerApprovalService.record_failed_attempt(
                manager_username=manager.username,
                branch=self.branch,
                actor=cashier,
                action="comp",
                entity_type="restaurant_order_item",
            )

        approval_pin.refresh_from_db()
        self.assertEqual(
            approval_pin.failed_attempts,
            RestaurantManagerApprovalService.MAX_FAILED_ATTEMPTS,
        )
        self.assertGreater(approval_pin.locked_until, timezone.now())
        self.assertEqual(
            AuditLog.objects.filter(action="PIN_FAILED").count(),
            RestaurantManagerApprovalService.MAX_FAILED_ATTEMPTS,
        )

        with transaction.atomic():
            with self.assertRaisesMessage(RestaurantServiceError, "locked"):
                RestaurantManagerApprovalService.authorize(
                    user=cashier,
                    branch=self.branch,
                    manager_username=manager.username,
                    manager_pin="4826",
                    permission_code="restaurant.can_comp_items",
                    manager_permission_code="restaurant.can_comp_items",
                )

        future = timezone.now() + timedelta(minutes=6)
        with patch("restaurant.services.timezone.now", return_value=future):
            with transaction.atomic():
                approved_by = RestaurantManagerApprovalService.authorize(
                    user=cashier,
                    branch=self.branch,
                    manager_username=manager.username,
                    manager_pin="4826",
                    permission_code="restaurant.can_comp_items",
                    manager_permission_code="restaurant.can_comp_items",
                )

        approval_pin.refresh_from_db()
        self.assertEqual(approved_by, manager)
        self.assertEqual(approval_pin.failed_attempts, 0)
        self.assertIsNone(approval_pin.locked_until)

    def test_failed_pin_does_not_lock_manager_without_action_authority(self):
        cashier, _ = self._create_user_with_authorities(
            "cross-action-pin-cashier",
            ("restaurant.access",),
        )
        return_manager, _ = self._create_user_with_authorities(
            "return-only-manager",
            ("restaurant.can_process_returns",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=return_manager)
        approval_pin.set_pin("4826")
        approval_pin.save()

        RestaurantManagerApprovalService.record_failed_attempt(
            manager_username=return_manager.username,
            branch=self.branch,
            actor=cashier,
            action="comp",
            entity_type="restaurant_order_item",
        )

        approval_pin.refresh_from_db()
        self.assertEqual(approval_pin.failed_attempts, 0)
        self.assertIsNone(approval_pin.locked_until)
        self.assertTrue(
            AuditLog.objects.filter(
                action="PIN_FAILED",
                actor=cashier,
            ).exists()
        )

    def test_comp_cannot_remove_the_last_chargeable_order_item(self):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        item = order.items.get()

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "At least one chargeable item must remain on the order.",
        ):
            RestaurantOrderService.comp_order_item(
                item.pk,
                reason="Service recovery",
            )

        item.refresh_from_db()
        self.assertFalse(item.is_comped)
        self.assertEqual(item.unit_price, Decimal("120.00"))

    def test_audit_logs_cannot_be_hard_deleted(self):
        audit = AuditLog.objects.create(
            action="test",
            entity_type="restaurant_order",
        )

        with self.assertRaises(ValidationError):
            audit.action = "changed"
            audit.save()
        with self.assertRaises(ValidationError):
            AuditLog.objects.filter(pk=audit.pk).update(action="changed")
        with self.assertRaises(ValidationError):
            audit.delete()
        with self.assertRaises(ValidationError):
            AuditLog.objects.filter(pk=audit.pk).delete()
        self.assertTrue(AuditLog.objects.filter(pk=audit.pk).exists())

    def test_orders_items_and_payments_cannot_be_hard_deleted(self):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        item = order.items.get()
        payment = RestaurantPayment.objects.create(
            branch=self.branch,
            order=order,
            payment_number="PAY-RETAINED-1",
            amount=Decimal("1.00"),
            received_amount=Decimal("1.00"),
            change_amount=Decimal("0.00"),
        )

        for record, queryset in (
            (order, RestaurantOrder.objects.filter(pk=order.pk)),
            (item, type(item).objects.filter(pk=item.pk)),
            (payment, RestaurantPayment.objects.filter(pk=payment.pk)),
        ):
            with self.assertRaises(ValidationError):
                record.delete()
            with self.assertRaises(ValidationError):
                queryset.delete()

        self.assertTrue(RestaurantOrder.objects.filter(pk=order.pk).exists())
        self.assertTrue(type(item).objects.filter(pk=item.pk).exists())
        self.assertTrue(
            RestaurantPayment.objects.filter(pk=payment.pk).exists()
        )

    def test_discount_without_permission_is_audited(self):
        user, _ = self._create_user_with_authorities(
            "restaurant-no-discount",
            ("restaurant.manage_orders",),
        )
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Restricted",
            percentage=Decimal("5.00"),
        )
        self.client.force_login(user)
        response = self.client.post(
            reverse("restaurant:pos"),
            {
                "order_type": RestaurantOrder.OrderType.TAKEAWAY,
                "table": "",
                "customer": self.customer.pk,
                "discount": str(discount.pk),
                "delivery_address": "",
                "notes": "",
                "lines_json": json.dumps([{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                }]),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(RestaurantOrder.objects.exists())
        audit = AuditLog.objects.get(action="DISCOUNT_FAILED")
        self.assertEqual(audit.actor, user)
        self.assertIn("discount", audit.details["error"].casefold())
        self.assertIn(
            "Manager approval is required",
            str(response.context["form"].errors),
        )

    def test_pos_lists_all_discounts_and_manager_can_approve_restricted_discount(self):
        cashier, _ = self._create_user_with_authorities(
            "restaurant-restricted-discount-cashier",
            ("restaurant.manage_orders",),
        )
        manager, _ = self._create_user_with_authorities(
            "restaurant-discount-approver",
            ("pos.approve_discount",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=manager)
        approval_pin.set_pin("4826")
        approval_pin.save()
        restricted_discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Restricted Discount",
            percentage=Decimal("5.00"),
        )
        ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Complimentary 100%",
            percentage=Decimal("100.00"),
        )
        self.client.force_login(cashier)

        page = self.client.get(reverse("restaurant:pos"))

        self.assertContains(page, "Restricted Discount")
        self.assertContains(page, "Complimentary 100%")
        response = self.client.post(
            reverse("restaurant:pos"),
            {
                "order_type": RestaurantOrder.OrderType.TAKEAWAY,
                "table": "",
                "customer": self.customer.pk,
                "discount": str(restricted_discount.pk),
                "manager_username": manager.username,
                "manager_pin": "4826",
                "delivery_address": "",
                "notes": "",
                "lines_json": json.dumps([{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                }]),
            },
        )

        order = RestaurantOrder.objects.get()
        self.assertRedirects(
            response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertEqual(order.modified_discount, restricted_discount)
        self.assertEqual(order.discount_approved_by, manager)
        self.assertTrue(AuditLog.objects.filter(
            action="DISCOUNT_APPLIED",
            actor=cashier,
            approved_by=manager,
            entity_id=order.pk,
        ).exists())

    def test_complimentary_discount_requires_manager_and_overrides_minimum_margin(self):
        cashier, cashier_role = self._create_user_with_authorities(
            "complimentary-discount-cashier",
            ("restaurant.access", "restaurant.manage_orders"),
        )
        manager, _ = self._create_user_with_authorities(
            "complimentary-discount-manager",
            ("pos.approve_discount",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=manager)
        approval_pin.set_pin("4826")
        approval_pin.save()
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Complimentary 100%",
            percentage=Decimal("100.00"),
        )
        discount.roles.add(cashier_role)
        self.menu_item.product.purchase_price = Decimal("80.00")
        self.menu_item.product.save(update_fields=("purchase_price",))
        SystemSetting.objects.filter(company=self.branch.company).update(
            minimum_profit_margin=Decimal("10.00"),
        )
        order = self._create_ready_dine_in_order()

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "Manager approval is required",
        ):
            RestaurantOrderService.apply_discount(
                order.pk,
                discount=discount,
                user=cashier,
            )

        RestaurantOrderService.apply_discount(
            order.pk,
            discount=discount,
            user=cashier,
            manager_username=manager.username,
            manager_pin="4826",
        )

        order.refresh_from_db()
        self.assertEqual(order.discount_percent, Decimal("100.00"))
        self.assertEqual(order.discount_approved_by, manager)
        self.assertTrue(AuditLog.objects.filter(
            action="DISCOUNT_APPLIED",
            actor=cashier,
            approved_by=manager,
            entity_id=order.pk,
        ).exists())

    def test_modified_discount_role_controls_cashier_choice(self):
        cashier, cashier_role = self._create_user_with_authorities(
            "restaurant-discount-cashier",
            ("restaurant.manage_orders",),
        )
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Role Discount",
            percentage=Decimal("5.00"),
        )
        discount.roles.add(cashier_role)
        self.client.force_login(cashier)

        response = self.client.post(
            reverse("restaurant:pos"),
            {
                "order_type": RestaurantOrder.OrderType.TAKEAWAY,
                "table": "",
                "customer": self.customer.pk,
                "discount": str(discount.pk),
                "delivery_address": "",
                "notes": "",
                "lines_json": json.dumps([{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                }]),
            },
        )

        order = RestaurantOrder.objects.get()
        self.assertRedirects(
            response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertIsNone(order.discount_approved_by)
        self.assertEqual(order.modified_discount, discount)
        self.assertEqual(order.discount_name_snapshot, "Role Discount")
        self.assertEqual(order.discount_percent, Decimal("5.00"))
        self.assertFalse(
            cashier.role_assignments.filter(
                role__rolepermission__permission__code="restaurant.can_apply_discount",
            ).exists()
        )
        self.assertEqual(
            AuditLog.objects.filter(
                action="DISCOUNT_APPLIED",
                actor=cashier,
                entity_id=order.pk,
            ).count(),
            1,
        )

    def test_modified_discount_management_requires_its_permission_and_audits(self):
        manager, _ = self._create_user_with_authorities(
            "discount-definition-manager",
            ("restaurant.manage_modified_discounts",),
        )
        cashier, _ = self._create_user_with_authorities(
            "discount-definition-cashier",
            ("restaurant.manage_orders",),
        )
        self.client.force_login(cashier)
        denied = self.client.get(reverse("restaurant:modified_discounts"))
        self.assertEqual(denied.status_code, 403)

        self.client.force_login(manager)
        response = self.client.post(
            reverse("restaurant:modified_discounts"),
            {
                "name_en": "Happy Hour",
                "name_ar": "",
                "percentage": "10.00",
                "roles": [manager.role_assignments.get().role_id],
                "display_order": "0",
            },
        )
        self.assertRedirects(response, reverse("restaurant:modified_discounts"))
        discount = ModifiedDiscount.objects.get(name_en="Happy Hour")
        audit = AuditLog.objects.get(
            action="MODIFIED_DISCOUNT_CREATED",
            entity_id=discount.pk,
        )
        self.assertEqual(audit.actor, manager)
        self.assertEqual(list(discount.roles.values_list("pk", flat=True)), [
            manager.role_assignments.get().role_id,
        ])

        response = self.client.post(
            reverse("restaurant:modified_discounts"),
            {"action": "deactivate", "discount_id": discount.pk},
        )
        self.assertRedirects(response, reverse("restaurant:modified_discounts"))
        discount.refresh_from_db()
        self.assertFalse(discount.is_active)
        self.assertTrue(
            AuditLog.objects.filter(
                action="MODIFIED_DISCOUNT_DEACTIVATED",
                entity_id=discount.pk,
                actor=manager,
            ).exists()
        )

    def test_modified_discount_page_uses_english_names_and_deletes_unused_definition(self):
        manager, _ = self._create_user_with_authorities(
            "discount-delete-manager",
            ("restaurant.manage_modified_discounts",),
        )
        cashier_role = Role.objects.create(
            company=self.branch.company,
            code="casher",
            name_ar="محاسب",
        )
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Unused discount",
            name_ar="",
            percentage=Decimal("5.00"),
        )
        discount.roles.add(cashier_role)
        self.client.force_login(manager)

        page = self.client.get(reverse("restaurant:modified_discounts"))

        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Discount name (Arabic)")
        self.assertContains(page, "Cashier")
        self.assertNotContains(page, "محاسب")
        self.assertContains(page, 'name="action" value="delete"')

        response = self.client.post(
            reverse("restaurant:modified_discounts"),
            {"action": "delete", "discount_id": discount.pk},
        )

        self.assertRedirects(response, reverse("restaurant:modified_discounts"))
        self.assertFalse(ModifiedDiscount.objects.filter(pk=discount.pk).exists())
        audit = AuditLog.objects.get(
            action="MODIFIED_DISCOUNT_DELETED",
            entity_id=discount.pk,
        )
        self.assertEqual(audit.actor, manager)
        self.assertEqual(audit.before["name_en"], "Unused discount")

    def test_modified_discount_in_use_cannot_be_deleted(self):
        manager, _ = self._create_user_with_authorities(
            "discount-in-use-manager",
            ("restaurant.manage_modified_discounts",),
        )
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Used discount",
            percentage=Decimal("5.00"),
        )
        order = self._create_ready_dine_in_order()
        order.modified_discount = discount
        order.save(update_fields=("modified_discount",))
        item = order.items.get()
        item.modified_discount = discount
        item.discount_percent = Decimal("5.00")
        item.save(update_fields=("modified_discount", "discount_percent"))
        self.client.force_login(manager)

        response = self.client.post(
            reverse("restaurant:modified_discounts"),
            {"action": "delete", "discount_id": discount.pk},
            follow=True,
        )

        self.assertTrue(ModifiedDiscount.objects.filter(pk=discount.pk).exists())
        self.assertContains(
            response,
            "This discount is used in sales records and cannot be deleted.",
        )
        self.assertFalse(
            AuditLog.objects.filter(
                action="MODIFIED_DISCOUNT_DELETED",
                entity_id=discount.pk,
            ).exists()
        )

    def test_modified_discount_margin_is_checked_when_cost_is_known(self):
        user = self._login_as_superuser()
        order = self._create_ready_dine_in_order()
        self.menu_item.product.purchase_price = Decimal("80.00")
        self.menu_item.product.save(update_fields=("purchase_price",))
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="High Discount",
            percentage=Decimal("50.00"),
        )
        SystemSetting.objects.filter(company=self.branch.company).update(
            minimum_profit_margin=Decimal("10.00"),
        )

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "below the minimum profit margin",
        ):
            RestaurantOrderService.apply_discount(
                order.pk,
                discount=discount,
                user=user,
            )

    def test_item_discount_is_included_in_totals_and_reports(self):
        self._add_ingredient_stock(Decimal("2.0000"))
        user = self._create_superuser_with_till(
            username="item-discount-cashier",
            email="item-discount-cashier@example.com",
            password="test-password",
        )
        order = self._create_ready_dine_in_order(quantity="2")
        item = order.items.get()
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Item Discount",
            percentage=Decimal("10.00"),
        )

        RestaurantOrderService.apply_item_discount(
            item.pk,
            discount=discount,
            user=user,
        )
        totals = RestaurantOrderService.recalculate_totals(order)

        self.assertEqual(totals["item_discount_amount"], Decimal("24.00"))
        self.assertEqual(totals["discount_amount"], Decimal("24.00"))
        self.assertTrue(AuditLog.objects.filter(
            action="DISCOUNT_APPLIED",
            entity_type="restaurant_order_item",
            entity_id=item.pk,
            after__discount_amount="24.00",
        ).exists())
        self.client.force_login(user)
        order_page = self.client.get(
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        self.assertContains(order_page, "Discount")
        self.assertContains(order_page, "Item Discount")
        self.assertContains(order_page, "Save item discount")
        discount_response = self.client.post(
            reverse(
                "restaurant:order_item_discount",
                args=(order.pk, item.pk),
            ),
            {"discount": discount.pk},
        )
        self.assertRedirects(
            discount_response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )

        RestaurantOrderService.apply_item_discount(
            item.pk,
            discount=None,
            user=user,
        )
        item.refresh_from_db()
        self.assertEqual(item.discount_percent, Decimal("0.00"))
        self.assertIsNone(item.modified_discount_id)
        RestaurantOrderService.apply_item_discount(
            item.pk,
            discount=discount,
            user=user,
        )
        totals = RestaurantOrderService.recalculate_totals(order)
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": str(totals["net_total"])}],
            recorded_by=user,
        )

        discounts_page = self.client.get(reverse("discounts_report"))
        self.assertContains(discounts_page, "Item Discount - Sample dish")
        sales_page = self.client.get(reverse("sales_by_item_report"))
        self.assertEqual(sales_page.status_code, 200)
        self.assertEqual(
            sales_page.context["report_total_row"][3],
            Decimal("216.00"),
        )

    def test_item_discount_requires_manager_approval_and_audits_approver(self):
        cashier, _ = self._create_user_with_authorities(
            "item-discount-restricted-cashier",
            ("restaurant.access", "restaurant.manage_orders"),
        )
        manager, _ = self._create_user_with_authorities(
            "item-discount-approver",
            ("pos.approve_discount",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=manager)
        approval_pin.set_pin("4826")
        approval_pin.save()
        self.menu_item.product.purchase_price = Decimal("130.00")
        self.menu_item.product.save(update_fields=("purchase_price",))
        order = self._create_ready_dine_in_order()
        item = order.items.get()
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Manager Item Discount",
            percentage=Decimal("100.00"),
        )

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "Manager approval is required",
        ):
            RestaurantOrderService.apply_item_discount(
                item.pk,
                discount=discount,
                user=cashier,
            )

        RestaurantOrderService.apply_item_discount(
            item.pk,
            discount=discount,
            user=cashier,
            manager_username=manager.username,
            manager_pin="4826",
        )

        item.refresh_from_db()
        self.assertEqual(item.discount_approved_by, manager)
        self.assertTrue(AuditLog.objects.filter(
            action="DISCOUNT_APPLIED",
            entity_type="restaurant_order_item",
            entity_id=item.pk,
            actor=cashier,
            approved_by=manager,
        ).exists())

    def test_discount_report_and_dashboard_include_modified_discounts_and_comps(self):
        self._add_ingredient_stock(Decimal("2.0000"))
        user = self._login_as_superuser()
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Staff Discount",
            percentage=Decimal("5.00"),
        )
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                },
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                },
            ],
            created_by=user,
        )
        RestaurantOrderService.apply_discount(
            order.pk,
            discount=discount,
            user=user,
        )
        items = list(order.items.order_by("pk"))
        comp_manager, _ = self._create_user_with_authorities(
            "discount-comp-manager",
            ("restaurant.manage_orders", "restaurant.can_comp_items"),
        )
        RestaurantOrderService.comp_line(
            items[0],
            user,
            "Service recovery",
            approved_by=comp_manager,
        )
        RestaurantOrderService.send_to_kitchen(order.pk)
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "114.00"}],
            recorded_by=user,
        )

        report = self.client.get(reverse("discounts_report"))
        self.assertEqual(report.status_code, 200)
        self.assertContains(report, "Staff Discount")
        self.assertContains(report, "Complimentary (100%)")
        self.assertEqual(
            report.context["report_total_row"][5],
            Decimal("126.00"),
        )
        dashboard = self.client.get(reverse("restaurant:dashboard"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertEqual(
            dashboard.context["discounts_total"],
            Decimal("126.00"),
        )

    def test_order_detail_has_tablet_controls_and_hides_non_delivery_fields(self):
        order = self._create_ready_dine_in_order(guest_count=2)
        order.customer_phone = "555-0100"
        order.delivery_address = "Hidden dine-in address"
        order.save(update_fields=("customer_phone", "delivery_address"))
        self._login_as_superuser()

        response = self.client.get(
            reverse("restaurant:order_detail", args=(order.pk,)),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Dine in")
        self.assertContains(response, "Table 1")
        self.assertContains(response, "2 guests")
        self.assertNotContains(response, "Guests not recorded")
        self.assertContains(response, "Waiter:")
        self.assertContains(response, "Ready")
        self.assertContains(response, "order-status-sent")
        self.assertContains(response, "order-items-table")
        self.assertContains(response, "Unit price")
        self.assertContains(response, "Actions")
        self.assertContains(response, "Mark preparing")
        self.assertContains(response, "order-item-primary-action")
        self.assertContains(response, "Total due")
        self.assertContains(response, "Taxable amount")
        self.assertContains(response, "Order summary")
        self.assertContains(response, 'class="card order-total-card order-summary-card mb-4"')
        self.assertContains(response, 'class="tb-button tb-button--primary order-summary-payment"')
        self.assertLess(
            response.content.index(b"Order summary"),
            response.content.index(b"Service details"),
        )
        self.assertContains(response, "Void")
        self.assertContains(response, "Comp")
        self.assertContains(
            response,
            reverse("restaurant:order_add_items", args=(order.pk,)),
        )
        self.assertNotContains(response, 'id="add-items-dialog"')
        self.assertContains(response, "order-void-dialog")
        self.assertContains(response, "data-reveal-manager")
        self.assertNotContains(response, '<dialog class="manager-approval-dialog" id="order-void-manager-dialog"')
        self.assertNotContains(response, "555-0100")
        self.assertNotContains(response, "Hidden dine-in address")
        self.assertContains(response, 'class="order-item-actions"')
        self.assertContains(response, 'class="bi bi-three-dots"')
        self.assertContains(response, 'aria-label="More actions for')
        self.assertNotContains(response, '>More</summary>')
        self.assertLess(
            response.content.index(b"Kitchen printer tickets"),
            response.content.index(b"Order summary"),
        )

        root = Path(__file__).resolve().parent.parent
        order_detail_template = (root / "templates/restaurant/order_detail.html").read_text()
        self.assertEqual(
            order_detail_template.count("<header"),
            order_detail_template.count("</header>"),
        )
        self.assertGreater(
            order_detail_template.index("</header>"),
            order_detail_template.index(">Back to orders</a>"),
        )
        self.assertLess(
            order_detail_template.index("</header>"),
            order_detail_template.index('class="order-detail-layout"'),
        )
        self.assertIn('class="ticket-actions"', order_detail_template)
        self.assertIn("itemActionMenus", order_detail_template)
        self.assertIn('event.key === "Escape"', order_detail_template)
        self.assertIn("closeItemActionMenus(menu)", order_detail_template)
        self.assertLess(
            order_detail_template.index('class="card mt-4 kitchen-ticket-card"'),
            order_detail_template.index("{% if payments %}"),
        )
        order_detail_css = (root / "static/css/restaurant-order-detail.css").read_text()
        self.assertIn('class="order-detail-layout"', order_detail_template)
        self.assertIn('class="order-items-column"', order_detail_template)
        self.assertIn('class="order-summary-column"', order_detail_template)
        self.assertIn(".order-detail .order-detail-layout {", order_detail_css)
        self.assertIn(
            "grid-template-columns: minmax(0, 2fr) minmax(280px, 1fr);",
            order_detail_css,
        )
        self.assertIn("@media (max-width: 1100px)", order_detail_css)
        self.assertIn(
            "grid-template-columns: minmax(0, 1fr);",
            order_detail_css,
        )
        self.assertIn(
            ".order-detail .order-items-table {\n        overflow-x: auto;",
            order_detail_css,
        )
        self.assertIn(
            ".order-detail .order-items-table table {\n        min-width: 760px;",
            order_detail_css,
        )
        self.assertIn(".order-item-actions", order_detail_css)
        self.assertIn(".ticket-actions", order_detail_css)
        self.assertIn(".item-action-menu:not([open]) > .item-action-list", order_detail_css)
        self.assertIn(".order-more-actions:not([open]) > .order-more-menu", order_detail_css)
        self.assertIn("position: fixed;", order_detail_css)
        self.assertIn("height: 40px;", order_detail_css)
        self.assertIn("var(--tb-font-13)", order_detail_css)
        self.assertIn(".order-summary-payment", order_detail_css)
        self.assertIn("position: sticky;", order_detail_css)
        self.assertIn("order-summary-card", order_detail_template)
        self.assertIn("order-summary-payment", order_detail_template)
        theme_css = (root / "static/css/theme.css").read_text()
        self.assertRegex(theme_css, r"\[hidden\]\s*\{\s*display:\s*none\s*!important;")

        pending_order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        pending_response = self.client.get(
            reverse("restaurant:order_detail", args=(pending_order.pk,)),
        )
        self.assertContains(pending_response, "Change quantity / Add note")

    def test_order_detail_formats_quantities_without_trailing_zeroes(self):
        order = self._create_ready_dine_in_order()
        item = order.items.get()
        item.quantity = Decimal("2.50")
        item.save(update_fields=("quantity",))
        self._login_as_superuser()

        response = self.client.get(
            reverse("restaurant:order_detail", args=(order.pk,)),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "2.5</td>")
        self.assertNotContains(response, "2.50</td>")

    def test_base_flash_messages_use_dismissible_toast_stack(self):
        order = self._create_ready_dine_in_order()
        self._login_as_superuser()

        response = self.client.get(
            reverse("restaurant:order_detail", args=(order.pk,)),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="tb-toast-stack"')
        self.assertContains(response, 'data-toast-stack')
        self.assertContains(response, 'data-dismiss-toast')
        self.assertContains(response, 'action="/i18n/setlang/"')
        self.assertContains(response, 'name="language" value="en"')
        self.assertContains(response, 'name="language" value="ar"')
        self.assertContains(response, 'lang="en" dir="ltr"')

    def test_language_switcher_activates_arabic_and_rtl_direction(self):
        order = self._create_ready_dine_in_order()
        self._login_as_superuser()
        order_url = reverse("restaurant:order_detail", args=(order.pk,))

        response = self.client.post(
            reverse("set_language"),
            {"language": "ar", "next": order_url},
        )

        self.assertRedirects(response, order_url)
        response = self.client.get(order_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'lang="ar" dir="rtl"')
        self.assertContains(response, 'aria-pressed="true">AR</button>')
        self.assertContains(response, "إدارة المطعم")

    def test_add_items_uses_pos_screen_for_an_existing_order(self):
        order = self._create_ready_dine_in_order()
        self._login_as_superuser()

        add_items_url = reverse("restaurant:order_add_items", args=(order.pk,))
        response = self.client.get(add_items_url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "restaurant/pos.html")
        self.assertContains(response, f"Add items to {order.order_number}")
        self.assertContains(response, 'id="pos-menu-grid"')
        self.assertContains(response, 'id="pos-family-categories"')
        self.assertContains(response, "Food")
        self.assertContains(response, "Main dishes")
        self.assertContains(response, "Items to add")
        self.assertContains(response, "Only the items in this basket will be added.")
        self.assertNotContains(response, 'id="id_order_type"')

        response = self.client.post(
            add_items_url,
            {
                "lines_json": json.dumps([{
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "2",
                    "modifier_option_ids": [],
                }]),
            },
        )

        self.assertRedirects(
            response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        order.refresh_from_db()
        self.assertEqual(RestaurantOrder.objects.count(), 1)
        self.assertEqual(
            order.items.filter(is_voided=False).aggregate(
                quantity=Sum("quantity"),
            )["quantity"],
            Decimal("3.00"),
        )

    def test_order_detail_shows_action_scoped_manager_approval_dialogs(self):
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            lines=[
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "2",
                    "modifier_option_ids": [],
                },
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": "1",
                    "modifier_option_ids": [],
                },
            ],
        )
        RestaurantOrderService.send_to_kitchen(order.pk)
        cashier, _ = self._create_user_with_authorities(
            "approval-dialog-cashier",
            ("restaurant.access",),
        )
        self.client.force_login(cashier)

        response = self.client.get(
            reverse("restaurant:order_detail", args=(order.pk,)),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "order-void-manager-dialog")
        self.assertContains(
            response,
            f"void-manager-dialog-{order.items.first().pk}",
        )
        self.assertContains(response, "Save item discount")
        self.assertNotContains(
            response,
            f"comp-manager-dialog-{order.items.first().pk}",
        )
        self.assertContains(response, "Manager approval is required")

    def test_denied_void_permission_is_audited(self):
        order = self._create_ready_dine_in_order()
        item = order.items.get()
        user = get_user_model().objects.create_user(
            username="no-void-permission",
            password="test-password",
        )
        self.client.force_login(user)

        response = self.client.post(
            reverse("restaurant:order_item_void", args=(order.pk, item.pk)),
            {
                "quantity": "1",
                "reason": RestaurantOrderItemVoid.Reason.ITEM_UNAVAILABLE,
            },
        )

        self.assertEqual(response.status_code, 403)
        audit = AuditLog.objects.get(action="PERMISSION_DENIED")
        self.assertEqual(audit.actor, user)
        self.assertEqual(audit.details["attempted_action"], "void")
        self.assertEqual(audit.details["item_id"], item.pk)

    def test_paid_order_detail_shows_restaurant_return_workflow(self):
        order = self._create_ready_dine_in_order()
        invoice = SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no="RETURN-ORDER-1",
            customer=self.customer,
            invoice_total=Decimal("120.00"),
            net_total=Decimal("120.00"),
            is_posted=True,
        )
        order.sales_invoice = invoice
        order.status = RestaurantOrder.Status.COMPLETED
        order.financial_status = RestaurantOrder.FinancialStatus.PAID
        order.save(update_fields=(
            "sales_invoice",
            "status",
            "financial_status",
        ))
        self._login_as_superuser()

        response = self.client.get(
            reverse("restaurant:order_detail", args=(order.pk,)),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Return")
        self.assertContains(
            response,
            reverse("restaurant:order_return_create", args=(order.pk,)),
        )
        self.assertNotContains(response, "/sales/")

    def test_return_form_shows_quantity_controls_and_exact_preview(self):
        self._add_ingredient_stock(Decimal("1.0000"))
        order = self._create_ready_dine_in_order()
        item = order.items.get()
        user = self._create_superuser_with_till(
            username="return-preview-admin",
            email="return-preview@example.com",
            password="test-pass-123",
        )
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "120.00"}],
            recorded_by=user,
        )
        self._login_as_superuser()

        response = self.client.get(
            reverse("restaurant:order_return_create", args=(order.pk,)),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Estimated refund total")
        self.assertContains(response, 'data-return-row')
        self.assertContains(response, 'data-available="1.00"')
        self.assertContains(response, "data-return-increment")
        self.assertContains(response, 'data-ordered-quantity="1.00"')
        self.assertContains(response, 'step="1"')
        self.assertNotContains(response, 'step="0.01"')

    def test_restaurant_return_form_rejects_fractional_quantity(self):
        self._add_ingredient_stock(Decimal("0.5000"))
        order = self._create_ready_dine_in_order(quantity="2")
        item = order.items.get()
        user = self._create_superuser_with_till(
            username="fractional-return-admin",
            email="fractional-return@example.com",
            password="test-pass-123",
        )
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "240.00"}],
            recorded_by=user,
        )
        self._login_as_superuser()

        response = self.client.post(
            reverse("restaurant:order_return_create", args=(order.pk,)),
            {
                f"quantity_{item.pk}": "0.5",
                f"disposition_{item.pk}": OrderReturnItem.Disposition.STOCK,
                "refund_method": OrderReturn.RefundMethod.CASH,
                "reason": "Fractional quantity test",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a whole-number quantity.")
        self.assertFalse(OrderReturn.objects.filter(order=order).exists())

    def test_restaurant_return_service_rejects_fractional_quantity(self):
        self._add_ingredient_stock(Decimal("0.5000"))
        order = self._create_ready_dine_in_order(quantity="2")
        item = order.items.get()
        user = self._create_superuser_with_till(
            username="fractional-service-admin",
            email="fractional-service@example.com",
            password="test-pass-123",
        )
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "240.00"}],
            recorded_by=user,
        )

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "Return quantities must be whole numbers.",
        ):
            RestaurantReturnService.create_return(
                order.pk,
                {
                    item.pk: {
                        "quantity": "0.5",
                        "disposition": OrderReturnItem.Disposition.STOCK,
                    },
                },
                refund_method=OrderReturn.RefundMethod.CASH,
                reason="Fractional quantity test",
                user=user,
            )
        self.assertFalse(OrderReturn.objects.filter(order=order).exists())

    def test_order_discount_action_updates_summary_and_audits(self):
        order = self._create_ready_dine_in_order()
        cashier, cashier_role = self._create_user_with_authorities(
            "order-discount-cashier",
            ("restaurant.access", "restaurant.manage_orders"),
        )
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Order Discount",
            percentage=Decimal("5.00"),
        )
        discount.roles.add(cashier_role)
        self.client.force_login(cashier)

        response = self.client.post(
            reverse("restaurant:order_discount", args=(order.pk,)),
            {"discount": str(discount.pk)},
        )

        self.assertRedirects(
            response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        order.refresh_from_db()
        self.assertEqual(order.discount_percent, Decimal("5.00"))
        self.assertTrue(AuditLog.objects.filter(
            action="DISCOUNT_APPLIED",
            actor=cashier,
            entity_id=order.pk,
            after__discount_percent="5.00",
        ).exists())

    def test_order_discount_lists_all_options_and_allows_manager_approval(self):
        order = self._create_ready_dine_in_order()
        cashier, _ = self._create_user_with_authorities(
            "order-restricted-discount-cashier",
            ("restaurant.access", "restaurant.manage_orders"),
        )
        manager, _ = self._create_user_with_authorities(
            "order-discount-manager-approver",
            ("pos.approve_discount",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=manager)
        approval_pin.set_pin("4826")
        approval_pin.save()
        restricted_discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Manager-only discount",
            percentage=Decimal("5.00"),
        )
        ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Complimentary 100%",
            percentage=Decimal("100.00"),
        )
        self.client.force_login(cashier)

        page = self.client.get(
            reverse("restaurant:order_detail", args=(order.pk,)),
        )

        self.assertContains(page, "Manager-only discount")
        self.assertContains(page, "Complimentary 100%")
        self.assertContains(page, "Manager username")
        response = self.client.post(
            reverse("restaurant:order_discount", args=(order.pk,)),
            {
                "discount": str(restricted_discount.pk),
                "manager_username": manager.username,
                "manager_pin": "4826",
            },
        )

        self.assertRedirects(
            response,
            reverse("restaurant:order_detail", args=(order.pk,)),
        )
        order.refresh_from_db()
        self.assertEqual(order.modified_discount, restricted_discount)
        self.assertEqual(order.discount_approved_by, manager)
        audit = AuditLog.objects.get(
            action="DISCOUNT_APPLIED",
            entity_type="restaurant_order",
            entity_id=order.pk,
        )
        self.assertEqual(audit.actor, cashier)
        self.assertEqual(audit.approved_by, manager)
        self.assertEqual(audit.after["discount_percent"], "5.00")
        self.assertEqual(audit.after["discount_amount"], "6.00")
        self.assertEqual(audit.details["order_number"], order.order_number)
        self.assertEqual(audit.reason, "Modified discount changed")

    def test_order_discount_rejects_manager_with_only_apply_without_pin_permission(self):
        order = self._create_ready_dine_in_order()
        cashier, _ = self._create_user_with_authorities(
            "discount-permission-check-cashier",
            ("restaurant.access", "restaurant.manage_orders"),
        )
        manager, _ = self._create_user_with_authorities(
            "discount-permission-check-manager",
            ("restaurant.can_apply_discount",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=manager)
        approval_pin.set_pin("4826")
        approval_pin.save()
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Permission check discount",
            percentage=Decimal("5.00"),
        )
        self.client.force_login(cashier)

        response = self.client.post(
            reverse("restaurant:order_discount", args=(order.pk,)),
            {
                "discount": str(discount.pk),
                "manager_username": manager.username,
                "manager_pin": "4826",
            },
            follow=True,
        )

        self.assertContains(response, "Manager approval could not be verified.")
        order.refresh_from_db()
        self.assertIsNone(order.modified_discount_id)

    def test_order_discount_rejects_wrong_manager_pin(self):
        order = self._create_ready_dine_in_order()
        cashier, _ = self._create_user_with_authorities(
            "discount-wrong-pin-cashier",
            ("restaurant.access", "restaurant.manage_orders"),
        )
        manager, _ = self._create_user_with_authorities(
            "discount-wrong-pin-manager",
            ("pos.approve_discount",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=manager)
        approval_pin.set_pin("4826")
        approval_pin.save()
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Wrong PIN discount",
            percentage=Decimal("5.00"),
        )
        self.client.force_login(cashier)

        response = self.client.post(
            reverse("restaurant:order_discount", args=(order.pk,)),
            {
                "discount": str(discount.pk),
                "manager_username": manager.username,
                "manager_pin": "0000",
            },
            follow=True,
        )

        self.assertContains(response, "Manager approval could not be verified.")
        order.refresh_from_db()
        self.assertIsNone(order.modified_discount_id)
        approval_pin.refresh_from_db()
        self.assertEqual(approval_pin.failed_attempts, 1)

    def test_order_discount_rejects_self_approval(self):
        order = self._create_ready_dine_in_order()
        cashier, _ = self._create_user_with_authorities(
            "discount-self-approval-cashier",
            (
                "restaurant.access",
                "restaurant.manage_orders",
                "pos.approve_discount",
            ),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=cashier)
        approval_pin.set_pin("4826")
        approval_pin.save()
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Self approval discount",
            percentage=Decimal("5.00"),
        )
        self.client.force_login(cashier)

        response = self.client.post(
            reverse("restaurant:order_discount", args=(order.pk,)),
            {
                "discount": str(discount.pk),
                "manager_username": cashier.username,
                "manager_pin": "4826",
            },
            follow=True,
        )

        self.assertContains(response, "Manager approval could not be verified.")
        order.refresh_from_db()
        self.assertIsNone(order.modified_discount_id)

    def test_cashier_without_approval_permission_cannot_approve_discount(self):
        order = self._create_ready_dine_in_order()
        cashier, _ = self._create_user_with_authorities(
            "discount-cashier-actor",
            ("restaurant.access", "restaurant.manage_orders"),
        )
        approving_cashier, _ = self._create_user_with_authorities(
            "discount-cashier-approver",
            ("restaurant.access", "restaurant.manage_orders"),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=approving_cashier)
        approval_pin.set_pin("4826")
        approval_pin.save()
        discount = ModifiedDiscount.objects.create(
            company=self.branch.company,
            name_en="Cashier approval discount",
            percentage=Decimal("5.00"),
        )
        self.client.force_login(cashier)

        response = self.client.post(
            reverse("restaurant:order_discount", args=(order.pk,)),
            {
                "discount": str(discount.pk),
                "manager_username": approving_cashier.username,
                "manager_pin": "4826",
            },
            follow=True,
        )

        self.assertContains(response, "Manager approval could not be verified.")
        order.refresh_from_db()
        self.assertIsNone(order.modified_discount_id)

    def test_return_records_document_prorates_stock_and_cash_without_changing_order(self):
        self._add_ingredient_stock(Decimal("1.0000"))
        order = self._create_ready_dine_in_order(quantity="2")
        item = order.items.get()
        user = self._create_user_with_till(
            username="return-admin",
            password="return-admin-password",
            is_superuser=True,
        )
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "240.00"}],
            recorded_by=user,
        )
        order.refresh_from_db()

        first_return = RestaurantReturnService.create_return(
            order.pk,
            {
                item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.STOCK,
                },
            },
            refund_method=OrderReturn.RefundMethod.ORIGINAL,
            reason="Customer returned one item",
            note="Packaging was unopened.",
            user=user,
        )

        self.assertEqual(first_return.total_amount, Decimal("120.00"))
        self.assertEqual(first_return.cash_refund_amount, Decimal("120.00"))
        self.assertEqual(first_return.note, "Packaging was unopened.")
        self.assertEqual(first_return.subtotal, Decimal("120.00"))
        self.assertEqual(first_return.service_charge, Decimal("0.00"))
        self.assertEqual(first_return.tax, Decimal("0.00"))
        self.assertRegex(
            first_return.return_number,
            r"^RET-\d{6}-\d+$",
        )
        self.assertEqual(first_return.lines.get().quantity, Decimal("1.00"))
        self.assertTrue(first_return.lines.get().restock)
        self.assertFalse(first_return.lines.get().waste)
        self.assertEqual(self.ingredient.stock_balance, Decimal("0.7500"))
        self.assertEqual(CashMovement.objects.count(), 2)
        order.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(
            order.lifecycle_status,
            RestaurantOrder.LifecycleStatus.PARTIALLY_RETURNED,
        )
        self.assertEqual(order.financial_status, RestaurantOrder.FinancialStatus.PAID)
        self.assertEqual(order.sales_invoice_id, order.sales_invoice.pk)
        self.assertEqual(item.quantity, Decimal("2.00"))
        self.assertFalse(item.is_voided)

        second_return = RestaurantReturnService.create_return(
            order.pk,
            {
                item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.WASTE,
                },
            },
            refund_method=OrderReturn.RefundMethod.CARD,
            reason="Customer returned remaining item",
            user=user,
        )
        self.assertEqual(second_return.total_amount, Decimal("120.00"))
        self.assertEqual(second_return.cash_refund_amount, Decimal("0.00"))
        self.assertFalse(second_return.lines.get().restock)
        self.assertTrue(second_return.lines.get().waste)
        self.assertEqual(self.ingredient.stock_balance, Decimal("0.7500"))
        self.assertEqual(
            OrderReturn.objects.filter(order=order).aggregate(
                total=Sum("total_amount"),
            )["total"],
            Decimal("240.00"),
        )
        order.refresh_from_db()
        self.assertEqual(
            order.lifecycle_status,
            RestaurantOrder.LifecycleStatus.RETURNED,
        )
        with self.assertRaises(ValidationError):
            first_return.delete()
        with self.assertRaises(ValidationError):
            first_return.lines.get().delete()

    def test_return_rounding_allocates_discount_service_and_tax_to_cents(self):
        self._add_ingredient_stock(Decimal("1.0000"))
        SystemSetting.objects.filter(company=self.branch.company).update(
            default_vat_enabled=True,
            vat_rate=Decimal("14.00"),
            default_charge_enabled=True,
            charge_rate=Decimal("12.00"),
        )
        order = self._create_ready_dine_in_order(quantity="2")
        order.discount_percent = Decimal("10.00")
        order.save(update_fields=("discount_percent",))
        item = order.items.get()
        user = self._create_user_with_till(
            username="rounding-admin",
            password="rounding-admin-password",
            is_superuser=True,
        )
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "275.79"}],
            recorded_by=user,
        )

        first_return = RestaurantReturnService.create_return(
            order.pk,
            {
                item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.WASTE,
                },
            },
            refund_method=OrderReturn.RefundMethod.CARD,
            reason="Partial return",
            user=user,
        )
        first_line = first_return.lines.get()
        self.assertEqual(first_line.subtotal_amount, Decimal("120.00"))
        self.assertEqual(first_line.discount_amount, Decimal("12.00"))
        self.assertEqual(first_line.service_charge_amount, Decimal("12.96"))
        self.assertEqual(first_line.tax_amount, Decimal("16.94"))
        self.assertEqual(first_line.refund_amount, Decimal("137.90"))

        second_return = RestaurantReturnService.create_return(
            order.pk,
            {
                item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.WASTE,
                },
            },
            refund_method=OrderReturn.RefundMethod.CARD,
            reason="Remaining quantity",
            user=user,
        )
        self.assertEqual(second_return.total_amount, Decimal("137.89"))
        self.assertEqual(
            first_return.total_amount + second_return.total_amount,
            Decimal("275.79"),
        )

    def test_return_cap_includes_legacy_sales_returns(self):
        self._add_ingredient_stock(Decimal("1.0000"))
        order = self._create_ready_dine_in_order(quantity="2")
        user = self._create_user_with_till(
            username="legacy-return-admin",
            password="legacy-return-password",
            is_superuser=True,
        )
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "240.00"}],
            recorded_by=user,
        )
        order.refresh_from_db()
        invoice = SalesInvoice.objects.get(pk=order.sales_invoice_id)
        sales_item = invoice.items.get()
        legacy_return = SalesReturn.objects.create(
            branch=self.branch,
            return_no="LEGACY-RESTAURANT-RETURN",
            invoice=invoice,
            total_amount=Decimal("240.00"),
        )
        SalesReturnItem.objects.create(
            branch=self.branch,
            sales_return=legacy_return,
            sales_item=sales_item,
            qty=Decimal("1.00"),
            line_total=Decimal("240.00"),
        )

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "cannot exceed the amount paid",
        ):
            RestaurantReturnService.create_return(
                order.pk,
                {
                    order.items.get().pk: {
                        "quantity": "1",
                        "disposition": OrderReturnItem.Disposition.WASTE,
                    },
                },
                refund_method=OrderReturn.RefundMethod.CARD,
                reason="Historical return already refunded the paid amount",
                user=user,
            )

        self.assertFalse(OrderReturn.objects.filter(order=order).exists())
        self.assertEqual(CashMovement.objects.count(), 1)

    def test_return_window_allows_59_and_60_minutes_but_requires_approval_at_61(self):
        cashier, _ = self._create_user_with_authorities(
            "return-window-cashier",
            ("restaurant.access",),
        )
        for minutes in (59, 60):
            with self.subTest(minutes=minutes):
                order, invoice, item = self._paid_order_for_return(cashier)
                now = timezone.now()
                invoice.invoice_date = now - timedelta(minutes=minutes)
                invoice.save(update_fields=("invoice_date",))
                with patch("django.utils.timezone.now", return_value=now):
                    returned = RestaurantReturnService.create_return(
                        order.pk,
                        {
                            item.pk: {
                                "quantity": "1",
                                "disposition": OrderReturnItem.Disposition.WASTE,
                            },
                        },
                        refund_method=OrderReturn.RefundMethod.CARD,
                        reason="Within the return window",
                        user=cashier,
                    )
                self.assertIsNone(returned.approved_by)

        order, invoice, item = self._paid_order_for_return(cashier)
        now = timezone.now()
        invoice.invoice_date = now - timedelta(minutes=61)
        invoice.save(update_fields=("invoice_date",))
        with patch("django.utils.timezone.now", return_value=now):
            with self.assertRaises(RestaurantServiceError) as error:
                RestaurantReturnService.create_return(
                    order.pk,
                    {
                        item.pk: {
                            "quantity": "1",
                            "disposition": OrderReturnItem.Disposition.WASTE,
                        },
                    },
                    refund_method=OrderReturn.RefundMethod.CARD,
                    reason="Late return",
                    user=cashier,
                )
        self.assertIn("60-minute return window", str(error.exception))
        self.assertIn("Manager approval is required", str(error.exception))

    def test_split_payment_window_uses_invoice_settlement_datetime(self):
        cashier, _ = self._create_user_with_authorities(
            "split-return-cashier",
            ("restaurant.access",),
        )
        self._add_ingredient_stock(Decimal("0.5000"))
        order = self._create_ready_dine_in_order(quantity="2")
        first_payment, _ = RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "120.00"}],
            recorded_by=cashier,
        )
        first_payment.created_at = timezone.now() - timedelta(hours=2)
        first_payment.save(update_fields=("created_at",))
        final_payment, invoice = RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "120.00"}],
            recorded_by=cashier,
        )
        self.assertIsInstance(
            invoice._meta.get_field("invoice_date"),
            models.DateTimeField,
        )
        invoice.invoice_date = timezone.now() - timedelta(minutes=59)
        invoice.save(update_fields=("invoice_date",))
        final_payment.created_at = invoice.invoice_date
        final_payment.save(update_fields=("created_at",))
        self.assertGreater(final_payment.created_at, first_payment.created_at)

        item = order.items.order_by("pk").first()
        returned = RestaurantReturnService.create_return(
            order.pk,
            {
                item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.WASTE,
                },
            },
            refund_method=OrderReturn.RefundMethod.CARD,
            reason="Split payment settlement time",
            user=cashier,
        )
        self.assertIsNone(returned.approved_by)

    def test_closed_business_day_return_rejected_even_with_manager_approval(self):
        cashier, _ = self._create_user_with_authorities(
            "closed-return-cashier",
            ("restaurant.access",),
        )
        manager, _ = self._create_user_with_authorities(
            "closed-return-manager",
            ("pos.approve_late_return",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=manager)
        approval_pin.set_pin("4826")
        approval_pin.save()
        order, invoice, item = self._paid_order_for_return(cashier)
        invoice.invoice_date = timezone.now() - timedelta(minutes=61)
        invoice.save(update_fields=("invoice_date",))
        EndOfDay.objects.create(
            branch=self.branch,
            business_date=order.till_session.business_date,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            closed_by=manager,
            summary={},
        )

        with self.assertRaisesMessage(RestaurantServiceError, "business day is closed"):
            RestaurantReturnService.create_return(
                order.pk,
                {
                    item.pk: {
                        "quantity": "1",
                        "disposition": OrderReturnItem.Disposition.WASTE,
                    },
                },
                refund_method=OrderReturn.RefundMethod.CARD,
                reason="Manager cannot override a closed day",
                manager_username=manager.username,
                manager_pin="4826",
                user=cashier,
            )
        self.assertFalse(OrderReturn.objects.filter(order=order).exists())

    def test_order_without_till_session_cannot_be_returned(self):
        cashier, _ = self._create_user_with_authorities(
            "unassigned-return-cashier",
            ("restaurant.access",),
        )
        order, _, item = self._paid_order_for_return(cashier)
        order.till_session = None
        order.save(update_fields=("till_session",))

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "business date cannot be verified",
        ):
            RestaurantReturnService.create_return(
                order.pk,
                {
                    item.pk: {
                        "quantity": "1",
                        "disposition": OrderReturnItem.Disposition.WASTE,
                    },
                },
                refund_method=OrderReturn.RefundMethod.CARD,
                reason="Unassigned order",
                user=cashier,
            )

    def test_card_refund_requires_acting_cashier_open_till(self):
        cashier, _ = self._create_user_with_authorities(
            "card-refund-sale-cashier",
            ("restaurant.access",),
        )
        return_actor, _ = self._create_user_without_till(
            "card-refund-no-till",
            ("restaurant.access",),
        )
        order, _, item = self._paid_order_for_return(cashier)

        with self.assertRaisesMessage(RestaurantServiceError, "open till"):
            RestaurantReturnService.create_return(
                order.pk,
                {
                    item.pk: {
                        "quantity": "1",
                        "disposition": OrderReturnItem.Disposition.WASTE,
                    },
                },
                refund_method=OrderReturn.RefundMethod.CARD,
                reason="Card refunds need an active till",
                user=return_actor,
            )

    def test_cash_refund_without_open_till_creates_no_return_or_movement(self):
        cashier, _ = self._create_user_with_authorities(
            "cash-refund-sale-cashier",
            ("restaurant.access",),
        )
        return_actor, _ = self._create_user_without_till(
            "cash-refund-no-till",
            ("restaurant.access",),
        )
        order, _, item = self._paid_order_for_return(cashier)
        movement_count = CashMovement.objects.count()

        with self.assertRaisesMessage(RestaurantServiceError, "open till"):
            RestaurantReturnService.create_return(
                order.pk,
                {
                    item.pk: {
                        "quantity": "1",
                        "disposition": OrderReturnItem.Disposition.WASTE,
                    },
                },
                refund_method=OrderReturn.RefundMethod.CASH,
                reason="Cash refunds need an active till",
                user=return_actor,
            )
        self.assertFalse(OrderReturn.objects.filter(order=order).exists())
        self.assertEqual(CashMovement.objects.count(), movement_count)

    def test_cash_refund_reduces_processing_till_not_original_till(self):
        original_cashier, _ = self._create_user_with_authorities(
            "original-till-cashier",
            ("restaurant.access", "pos.close_till"),
        )
        processing_cashier, _ = self._create_user_with_authorities(
            "processing-till-cashier",
            (
                "restaurant.access",
                "manage.manage_till",
                "pos.close_till",
                "pos.end_of_day",
                "pos.print_till_report",
                "pos.view_till_variance",
                "reports.view_tills",
            ),
        )
        order, _, item = self._paid_order_for_return(original_cashier)
        original_till = order.till_session
        processing_till = TillSession.objects.get(
            opened_by=processing_cashier,
            status="OPEN",
        )
        original_expected_before = till_session_totals(
            original_till,
        )["expected_amount"]
        processing_expected_before = till_session_totals(
            processing_till,
        )["expected_amount"]

        returned = RestaurantReturnService.create_return(
            order.pk,
            {
                item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.WASTE,
                },
            },
            refund_method=OrderReturn.RefundMethod.CASH,
            reason="Refund on a second till",
            user=processing_cashier,
        )

        self.assertEqual(returned.till_session, processing_till)
        self.assertEqual(
            till_session_totals(original_till)["cash_returns"],
            Decimal("0"),
        )
        self.assertEqual(
            till_session_totals(processing_till)["cash_returns"],
            returned.cash_refund_amount,
        )
        self.assertEqual(
            till_session_totals(original_till)["expected_amount"],
            original_expected_before,
        )
        self.assertEqual(
            till_session_totals(processing_till)["expected_amount"],
            processing_expected_before - returned.cash_refund_amount,
        )
        self.assertEqual(
            till_session_totals(processing_till)["expected_amount"],
            Decimal("-120.00"),
        )

        self.client.force_login(processing_cashier)
        management_response = self.client.get(reverse("till_management"))
        self.assertEqual(management_response.status_code, 200)
        self.assertContains(management_response, "-120.00")

        closed_processing_till = close_till_session(
            till_session_id=processing_till.pk,
            cashier=processing_cashier,
            closing_amount=Decimal("0.00"),
        )
        closed_original_till = close_till_session(
            till_session_id=original_till.pk,
            cashier=original_cashier,
            closing_amount=original_expected_before,
        )
        self.assertEqual(
            closed_processing_till.expected_amount,
            Decimal("-120.00"),
        )
        self.assertEqual(
            closed_original_till.expected_amount,
            original_expected_before,
        )

        default_till = TillSession.objects.get(
            opened_by=self.default_user,
            status="OPEN",
        )
        close_till_session(
            till_session_id=default_till.pk,
            cashier=self.default_user,
            closing_amount=till_session_totals(default_till)["expected_amount"],
        )
        end_of_day = EndOfDayService.close_day(
            closed_by=processing_cashier,
            business_date=processing_till.business_date,
        )
        end_of_day_report = build_end_of_day_report_data(end_of_day)
        processing_row = next(
            row for row in end_of_day_report["tills"]
            if row["id"] == processing_till.pk
        )
        self.assertEqual(processing_row["expected_display"], "-120.00")
        self.assertEqual(
            till_report_data(closed_processing_till)["expected_amount"],
            "-120.00",
        )

    def test_late_return_approval_audit_records_approver_cashier_reason_and_amount(self):
        cashier, _ = self._create_user_with_authorities(
            "late-return-cashier",
            ("restaurant.access",),
        )
        manager, _ = self._create_user_with_authorities(
            "late-return-manager",
            ("pos.approve_late_return",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=manager)
        approval_pin.set_pin("4826")
        approval_pin.save()
        order, invoice, item = self._paid_order_for_return(cashier)
        invoice.invoice_date = timezone.now() - timedelta(minutes=61)
        invoice.save(update_fields=("invoice_date",))

        returned = RestaurantReturnService.create_return(
            order.pk,
            {
                item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.WASTE,
                },
            },
            refund_method=OrderReturn.RefundMethod.CARD,
            reason="Late return approval reason",
            manager_username=manager.username,
            manager_pin="4826",
            user=cashier,
        )

        event = AuditLog.objects.get(
            action="RETURN_LATE_APPROVED",
            entity_id=returned.pk,
        )
        self.assertEqual(event.actor, cashier)
        self.assertEqual(event.approved_by, manager)
        self.assertEqual(event.reason, "Late return approval reason")
        self.assertEqual(Decimal(event.details["minutes_elapsed"]), Decimal("61"))
        self.assertEqual(event.details["order_id"], order.pk)
        self.assertEqual(
            Decimal(event.details["amount"]),
            returned.total_amount,
        )

    def test_each_partial_return_requires_late_approval_independently(self):
        cashier, _ = self._create_user_with_authorities(
            "repeated-late-return-cashier",
            ("restaurant.access",),
        )
        manager, _ = self._create_user_with_authorities(
            "repeated-late-return-manager",
            ("pos.approve_late_return",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=manager)
        approval_pin.set_pin("4826")
        approval_pin.save()
        order, invoice, item = self._paid_order_for_return(
            cashier,
            quantity="2",
        )
        invoice.invoice_date = timezone.now() - timedelta(minutes=61)
        invoice.save(update_fields=("invoice_date",))
        lines = {
            item.pk: {
                "quantity": "1",
                "disposition": OrderReturnItem.Disposition.WASTE,
            },
        }

        first_return = RestaurantReturnService.create_return(
            order.pk,
            lines,
            refund_method=OrderReturn.RefundMethod.CARD,
            reason="First partial late return",
            manager_username=manager.username,
            manager_pin="4826",
            user=cashier,
        )
        self.assertEqual(first_return.approved_by, manager)
        with self.assertRaisesMessage(
            RestaurantServiceError,
            "60-minute return window",
        ):
            RestaurantReturnService.create_return(
                order.pk,
                lines,
                refund_method=OrderReturn.RefundMethod.CARD,
                reason="Second partial needs separate approval",
                user=cashier,
            )
        second_return = RestaurantReturnService.create_return(
            order.pk,
            lines,
            refund_method=OrderReturn.RefundMethod.CARD,
            reason="Second partial late return",
            manager_username=manager.username,
            manager_pin="4826",
            user=cashier,
        )
        self.assertEqual(second_return.approved_by, manager)

    def test_late_approved_return_is_flagged_in_suspicious_operations(self):
        cashier, _ = self._create_user_with_authorities(
            "suspicious-late-return-cashier",
            ("restaurant.access",),
        )
        manager, _ = self._create_user_with_authorities(
            "suspicious-late-return-manager",
            ("pos.approve_late_return",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=manager)
        approval_pin.set_pin("4826")
        approval_pin.save()
        order, invoice, item = self._paid_order_for_return(cashier)
        invoice.invoice_date = timezone.now() - timedelta(minutes=61)
        invoice.save(update_fields=("invoice_date",))
        returned = RestaurantReturnService.create_return(
            order.pk,
            {
                item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.WASTE,
                },
            },
            refund_method=OrderReturn.RefundMethod.CARD,
            reason="Flag this late return",
            manager_username=manager.username,
            manager_pin="4826",
            user=cashier,
        )

        from reports.services import ReportingService

        rows = ReportingService.suspicious_operations_summary(
            {
                "date_from": timezone.localdate(),
                "date_to": timezone.localdate(),
                "valid": True,
            },
            (self.branch.pk,),
        )
        row = next(
            candidate
            for candidate in rows
            if candidate.get("return_id") == returned.pk
        )
        self.assertTrue(row["late_approved"])
        self.assertEqual(row["approved_by"], manager)
        self.assertEqual(row["approval_reason"], "Flag this late return")

    def test_closed_till_and_persisted_eod_snapshot_do_not_change_on_later_return(self):
        original_cashier, _ = self._create_user_with_authorities(
            "snapshot-original-cashier",
            ("restaurant.access", "pos.close_till"),
        )
        processing_cashier, _ = self._create_user_with_authorities(
            "snapshot-processing-manager",
            (
                "restaurant.access",
                "manage.manage_till",
                "pos.close_till",
                "pos.end_of_day",
                "pos.print_till_report",
                "pos.view_till_variance",
                "reports.view_tills",
            ),
        )
        order, _, item = self._paid_order_for_return(original_cashier)
        original_till = order.till_session
        original_expected = till_session_totals(original_till)["expected_amount"]
        original_till = close_till_session(
            till_session_id=original_till.pk,
            cashier=original_cashier,
            closing_amount=original_expected,
        )
        snapshot = EndOfDay.objects.create(
            branch=self.branch,
            business_date=original_till.business_date - timedelta(days=1),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            summary={"totals": {"expected_cash": str(original_expected)}},
        )

        returned = RestaurantReturnService.create_return(
            order.pk,
            {
                item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.WASTE,
                },
            },
            refund_method=OrderReturn.RefundMethod.CASH,
            reason="Return on another till after close",
            user=processing_cashier,
        )

        original_till.refresh_from_db()
        snapshot.refresh_from_db()
        processing_till = TillSession.objects.get(
            opened_by=processing_cashier,
            status="OPEN",
        )
        self.assertEqual(original_till.expected_amount, original_expected)
        self.assertEqual(original_till.closing_amount, original_expected)
        self.assertEqual(
            snapshot.summary,
            {"totals": {"expected_cash": str(original_expected)}},
        )
        self.assertEqual(returned.till_session, processing_till)

    def test_after_midnight_return_within_window_uses_open_business_day(self):
        cashier, _ = self._create_user_with_authorities(
            "midnight-return-cashier",
            ("restaurant.access",),
        )
        order, invoice, item = self._paid_order_for_return(cashier)
        business_date = order.till_session.business_date
        tz = timezone.get_current_timezone()
        paid_at = timezone.make_aware(
            datetime.combine(business_date + timedelta(days=1), time(0, 15)),
            tz,
        )
        returned_at = paid_at + timedelta(minutes=45)
        invoice.invoice_date = paid_at
        invoice.save(update_fields=("invoice_date",))

        with patch("django.utils.timezone.now", return_value=returned_at):
            returned = RestaurantReturnService.create_return(
                order.pk,
                {
                    item.pk: {
                        "quantity": "1",
                        "disposition": OrderReturnItem.Disposition.WASTE,
                    },
                },
                refund_method=OrderReturn.RefundMethod.CARD,
                reason="After midnight on same business day",
                user=cashier,
            )
        self.assertEqual(returned.till_session.business_date, business_date)

    def test_setting_change_applies_to_the_next_return(self):
        cashier, _ = self._create_user_with_authorities(
            "next-window-cashier",
            ("restaurant.access",),
        )
        first_order, first_invoice, first_item = self._paid_order_for_return(
            cashier,
        )
        first_invoice.invoice_date = timezone.now() - timedelta(minutes=30)
        first_invoice.save(update_fields=("invoice_date",))
        first_return = RestaurantReturnService.create_return(
            first_order.pk,
            {
                first_item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.WASTE,
                },
            },
            refund_method=OrderReturn.RefundMethod.CARD,
            reason="Allowed by prior window",
            user=cashier,
        )
        self.assertIsNotNone(first_return.pk)

        SystemSetting.objects.filter(company=self.branch.company).update(
            return_window_minutes=30,
        )
        second_order, second_invoice, second_item = self._paid_order_for_return(
            cashier,
        )
        second_invoice.invoice_date = timezone.now() - timedelta(minutes=31)
        second_invoice.save(update_fields=("invoice_date",))
        with self.assertRaisesMessage(
            RestaurantServiceError,
            "30-minute return window",
        ):
            RestaurantReturnService.create_return(
                second_order.pk,
                {
                    second_item.pk: {
                        "quantity": "1",
                        "disposition": OrderReturnItem.Disposition.WASTE,
                    },
                },
                refund_method=OrderReturn.RefundMethod.CARD,
                reason="Next return uses updated window",
                user=cashier,
            )

    def test_return_form_displays_current_payment_window(self):
        cashier, _ = self._create_user_with_authorities(
            "return-window-ui-cashier",
            ("restaurant.access",),
        )
        order, _, _ = self._paid_order_for_return(cashier)
        self.client.force_login(cashier)
        response = self.client.get(
            reverse("restaurant:order_return_create", args=(order.pk,)),
        )
        self.assertContains(
            response,
            "Returns allowed within 60 minutes of payment",
        )

    def test_return_requires_manager_pin_unless_permission_is_granted(self):
        self._add_ingredient_stock(Decimal("1.0000"))
        order = self._create_ready_dine_in_order()
        cashier, _ = self._create_user_with_authorities(
            "return-cashier",
            ("restaurant.access",),
        )
        manager, _ = self._create_user_with_authorities(
            "return-manager",
            ("restaurant.can_process_returns",),
        )
        approval_pin = RestaurantVoidApprovalPIN(user=manager)
        approval_pin.set_pin("4826")
        approval_pin.save()
        item = order.items.get()
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "120.00"}],
            recorded_by=cashier,
        )
        order.refresh_from_db()
        order.sales_invoice.invoice_date = timezone.now() - timedelta(minutes=61)
        order.sales_invoice.save(update_fields=("invoice_date",))
        manager_permission, _ = Permission.objects.get_or_create(
            code="pos.approve_late_return",
            defaults={
                "name_ar": "Approve late returns",
                "module_name": "POS Authorities",
            },
        )
        RolePermission.objects.get_or_create(
            role=manager.role_assignments.get().role,
            permission=manager_permission,
        )
        lines = {
            item.pk: {
                "quantity": "1",
                "disposition": OrderReturnItem.Disposition.WASTE,
            },
        }

        with self.assertRaisesMessage(
            RestaurantServiceError,
            "60-minute return window",
        ):
            RestaurantReturnService.create_return(
                order.pk,
                lines,
                refund_method=OrderReturn.RefundMethod.CARD,
                reason="No approval",
                user=cashier,
            )

        return_document = RestaurantReturnService.create_return(
            order.pk,
            lines,
            refund_method=OrderReturn.RefundMethod.CARD,
            reason="Manager approved",
            manager_username=manager.username,
            manager_pin="4826",
            user=cashier,
        )
        self.assertEqual(return_document.approved_by, manager)

    def test_return_permission_bypasses_manager_pin(self):
        self._add_ingredient_stock(Decimal("1.0000"))
        order = self._create_ready_dine_in_order()
        user, _ = self._create_user_with_authorities(
            "return-authorized",
            ("restaurant.can_process_returns",),
        )
        item = order.items.get()
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "120.00"}],
            recorded_by=user,
        )

        return_document = RestaurantReturnService.create_return(
            order.pk,
            {
                item.pk: {
                    "quantity": "1",
                    "disposition": OrderReturnItem.Disposition.WASTE,
                },
            },
            refund_method=OrderReturn.RefundMethod.CARD,
            reason="Authorized return",
            user=user,
        )

        self.assertIsNone(return_document.approved_by)

    @override_settings(RETAIL_SALES_ENABLED=True)
    def test_return_form_and_credit_note_are_available_only_for_paid_order(self):
        open_order = self._create_ready_dine_in_order()
        cashier = self._login_as_superuser()
        open_detail = self.client.get(
            reverse("restaurant:order_detail", args=(open_order.pk,)),
        )
        self.assertNotContains(open_detail, "Return items")

        self._add_ingredient_stock(Decimal("1.0000"))
        second_table = RestaurantTable.objects.create(
            branch=self.branch,
            name="Table 2",
        )
        paid_order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.DINE_IN,
            table_id=second_table.pk,
            lines=[{
                "menu_item_id": self.menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
        )
        RestaurantOrderService.send_to_kitchen(paid_order.pk)
        item = paid_order.items.get()
        RestaurantOrderService.record_payment(
            paid_order.pk,
            [{"payment_type": "cash", "amount": "120.00"}],
            recorded_by=cashier,
        )
        paid_order.refresh_from_db()
        sales_detail = self.client.get(
            reverse(
                "sales_details",
                args=(paid_order.sales_invoice_id,),
            ),
        )
        self.assertNotContains(sales_detail, "Return items")
        self.assertRedirects(
            self.client.get(
                reverse(
                    "sales_return_create",
                    args=(paid_order.sales_invoice_id,),
                ),
            ),
            reverse("restaurant:order_detail", args=(paid_order.pk,)),
        )
        form_url = reverse(
            "restaurant:order_return_create",
            args=(paid_order.pk,),
        )
        form_response = self.client.get(form_url)
        self.assertEqual(form_response.status_code, 200)
        self.assertContains(form_response, "ops-screen ops-return-form")
        self.assertContains(form_response, "ops-return-form__body")
        self.assertContains(form_response, "tb-button--danger")
        self.assertContains(form_response, "Return to stock")
        self.assertContains(form_response, "ROUND_HALF_UP")
        self.assertContains(form_response, 'name="note"')

        response = self.client.post(
            form_url,
            {
                "refund_method": "card",
                "reason": "Item returned",
                "note": "Original packaging included.",
                f"quantity_{item.pk}": "1",
                f"disposition_{item.pk}": "waste",
            },
        )
        self.assertEqual(response.status_code, 302)
        return_document = OrderReturn.objects.get(order=paid_order)
        self.assertEqual(return_document.note, "Original packaging included.")
        SystemSetting.objects.filter(
            company=self.branch.company,
        ).update(print_language="ar")
        SystemSetting.objects.update(print_language="ar")
        receipt = self.client.get(
            reverse(
                "restaurant:return_receipt",
                args=(return_document.pk,),
            ),
        )
        self.assertEqual(receipt.status_code, 200)
        self.assertContains(receipt, "ops-return-confirmation")
        self.assertContains(receipt, "طباعة إشعار دائن")
        self.assertContains(receipt, "@media print")
        self.assertContains(receipt, "إشعار دائن")
        self.assertNotContains(receipt, "Print credit note")
        self.assertContains(receipt, return_document.return_number)
        return_document.refresh_from_db()
        self.assertIsNotNone(return_document.receipt_printed_at)

    def test_return_form_shows_manager_approval_dialog_without_permission(self):
        self._add_ingredient_stock(Decimal("1.0000"))
        order = self._create_ready_dine_in_order()
        item = order.items.get()
        RestaurantOrderService.update_order_item_status(
            item.pk,
            RestaurantOrderItem.KitchenStatus.PREPARING,
        )
        RestaurantOrderService.update_order_item_status(
            item.pk,
            RestaurantOrderItem.KitchenStatus.READY,
        )
        cashier, _ = self._create_user_with_authorities(
            "return-dialog-cashier",
            ("restaurant.access",),
        )
        RestaurantOrderService.record_payment(
            order.pk,
            [{"payment_type": "cash", "amount": "120.00"}],
            recorded_by=cashier,
        )
        order.refresh_from_db()
        order.sales_invoice.invoice_date = timezone.now() - timedelta(minutes=61)
        order.sales_invoice.save(update_fields=("invoice_date",))
        self.client.force_login(cashier)

        response = self.client.get(
            reverse("restaurant:order_return_create", args=(order.pk,)),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Returns allowed within 60 minutes of payment")
        self.assertContains(response, "60 minutes")
        self.assertContains(response, "return-manager-dialog")
        self.assertContains(response, "Enter manager approval")
        self.assertContains(response, 'name="manager_pin"')

    def test_returned_order_lifecycle_is_derived_from_return_documents(self):
        order = self._create_ready_dine_in_order()
        invoice = SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no="RETURN-ORDER-STATUS",
            customer=self.customer,
            invoice_total=Decimal("240.00"),
            is_posted=True,
        )
        order.sales_invoice = invoice
        order.status = RestaurantOrder.Status.COMPLETED
        order.financial_status = RestaurantOrder.FinancialStatus.PAID
        order.save(update_fields=(
            "sales_invoice",
            "status",
            "financial_status",
        ))
        sales_item = SalesItem.objects.create(
            branch=self.branch,
            invoice=invoice,
            product=self.menu_item.product,
            qty=Decimal("2.00"),
            unit_price=Decimal("120.00"),
            line_total=Decimal("240.00"),
        )
        first_return = SalesReturn.objects.create(
            branch=self.branch,
            return_no="RETURN-STATUS-1",
            invoice=invoice,
            total_amount=Decimal("120.00"),
        )
        SalesReturnItem.objects.create(
            branch=self.branch,
            sales_return=first_return,
            sales_item=sales_item,
            qty=Decimal("1.00"),
            line_total=Decimal("120.00"),
        )
        self.assertEqual(
            order.lifecycle_status,
            RestaurantOrder.LifecycleStatus.PARTIALLY_RETURNED,
        )
        self._login_as_superuser()
        partial_response = self.client.get(
            reverse("restaurant:orders"),
            {"status": RestaurantOrder.LifecycleStatus.PARTIALLY_RETURNED},
        )
        self.assertEqual(partial_response.context["total_orders"], 1)
        self.assertEqual(partial_response.context["orders"][0].pk, order.pk)

        second_return = SalesReturn.objects.create(
            branch=self.branch,
            return_no="RETURN-STATUS-2",
            invoice=invoice,
            total_amount=Decimal("120.00"),
        )
        SalesReturnItem.objects.create(
            branch=self.branch,
            sales_return=second_return,
            sales_item=sales_item,
            qty=Decimal("1.00"),
            line_total=Decimal("120.00"),
        )
        self.assertEqual(
            order.lifecycle_status,
            RestaurantOrder.LifecycleStatus.RETURNED,
        )
        returned_response = self.client.get(
            reverse("restaurant:orders"),
            {"status": RestaurantOrder.LifecycleStatus.RETURNED},
        )
        self.assertEqual(returned_response.context["total_orders"], 1)
        self.assertEqual(returned_response.context["orders"][0].pk, order.pk)


class RestaurantReportsNavigationTests(TestCase):
    def setUp(self):
        company = Company.objects.create(
            name="Reports Co",
            slug="reports-co",
        )
        branch = Branch.objects.create(
            company=company,
            code="MAIN",
            name="Main Branch",
        )
        SystemSetting.objects.create(
            company=company,
            company_name=company.name,
            inventory_enabled=True,
        )
        user = get_user_model().objects.create_superuser(
            username="reports-admin",
            email="reports-admin@example.com",
            password="test-password",
        )
        BranchMembership.objects.get_or_create(
            user=user,
            branch=branch,
            defaults={"is_default": True},
        )
        self.client.force_login(user)

    def test_restaurant_reports_menu_links_all_existing_reports(self):
        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Reports")
        report_routes = (
            "payment_report",
            "sales_report",
            "voids_returns_report",
            "tills_report",
            "inventory_report",
            "cost_adjustment_history",
        )
        report_positions = []
        for route_name in report_routes:
            self.assertContains(response, f'href="{reverse(route_name)}"')
            report_positions.append(
                response.content.decode().index(f'href="{reverse(route_name)}"')
            )
        self.assertEqual(report_positions, sorted(report_positions))
        self.assertNotContains(response, "Treasury")
        self.assertNotContains(response, "/restaurant/reports/")

    def test_old_restaurant_reports_screen_is_removed(self):
        response = self.client.get("/restaurant/reports/")

        self.assertEqual(response.status_code, 404)

    def test_report_menu_destinations_load(self):
        for route_name in (
            "finance",
            "inventory_report",
            "cost_adjustment_history",
            "tills_report",
            "sales_report",
            "payment_report",
            "voids_returns_report",
        ):
            with self.subTest(route_name=route_name):
                response = self.client.get(reverse(route_name))

                self.assertEqual(response.status_code, 200)

    def test_store_system_dashboard_and_pos_are_not_exposed_or_linked(self):
        response = self.client.get(reverse("restaurant:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Dashboard")
        self.assertNotContains(response, "RESTAURANT OVERVIEW")
        self.assertContains(response, "Order type analysis")
        self.assertContains(response, 'href="/restaurant/pos/"')
        self.assertContains(response, 'href="/restaurant/orders/"')
        self.assertNotContains(response, 'href="/sales/"')
        self.assertNotContains(response, 'href="/pos/"')
        self.assertNotContains(response, 'href="/dashboard/"')
        self.assertEqual(self.client.get("/dashboard/").status_code, 404)
        self.assertEqual(self.client.get("/pos/").status_code, 404)
