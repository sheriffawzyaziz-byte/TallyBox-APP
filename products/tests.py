from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.utils import translation

from django.test import TestCase
from django.urls import reverse

from core.models import SystemSetting
from inventory.models import InventoryMovement
from products.forms import ProductForm
from products.models import Category, MajorCategory, Product
from restaurant.forms import ProductChoiceField
from restaurant.models import RecipeIngredient, RestaurantMenuItem
from tenancy.models import Branch, BranchMembership, Company


class ProductCategoryFormTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Category form company",
            slug="category-form-company",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="MAIN",
            name="Main Branch",
        )
        self.major = MajorCategory.objects.create(
            company=self.company,
            name="Food",
        )
        self.family = Category.objects.create(
            company=self.company,
            name_ar="Beverages",
            major_category=self.major,
        )
        self.other_major = MajorCategory.objects.create(
            company=self.company,
            name="Supplies",
        )
        self.other_family = Category.objects.create(
            company=self.company,
            name_ar="Cleaning",
            major_category=self.other_major,
        )

    def test_family_category_choices_are_limited_to_selected_major(self):
        form = ProductForm(data={
            "major_category": str(self.major.pk),
        })

        self.assertEqual(
            list(form.fields["category"].queryset),
            [self.family],
        )

    def test_product_form_rejects_family_from_another_major(self):
        form = ProductForm(data={
            "product_code": "P-1",
            "barcode": "",
            "stock_unit": "each",
            "name": "Water",
            "description": "Fresh drinking water",
            "major_category": str(self.major.pk),
            "category": str(self.other_family.pk),
            "purchase_price": "1.00",
            "selling_price": "2.00",
            "minimum_stock": "0",
            "is_active": "on",
        })

        self.assertFalse(form.is_valid())
        self.assertIn("category", form.errors)

    def test_selected_major_category_requires_a_family_category(self):
        form = ProductForm(data={
            "product_code": "P-1",
            "barcode": "",
            "stock_unit": "each",
            "name": "Water",
            "major_category": str(self.major.pk),
            "purchase_price": "1.00",
            "selling_price": "2.00",
            "minimum_stock": "0",
            "is_active": "on",
        })

        self.assertFalse(form.is_valid())
        self.assertIn("category", form.errors)

    def test_ingredient_can_be_saved_without_category_classification(self):
        form = ProductForm(data={
            "product_code": "P-UNCATEGORIZED",
            "barcode": "",
            "stock_unit": "each",
            "name": "Egg",
            "description": "",
            "minimum_stock": "0",
            "is_active": "on",
        })

        self.assertFalse(form.fields["major_category"].required)
        self.assertFalse(form.fields["category"].required)
        self.assertTrue(form.is_valid(), form.errors)
        product = form.save(commit=False)
        product.company = self.company
        product.save()

        self.assertIsNone(product.category_id)

    def test_uncategorized_ingredient_has_a_safe_recipe_choice_label(self):
        product = Product.objects.create(
            company=self.company,
            product_code="EGG-RECIPE",
            name="Egg",
            category=None,
        )

        field = ProductChoiceField(queryset=Product.objects.all())

        self.assertEqual(
            field.label_from_instance(product),
            "Egg (Unassigned / Unassigned)",
        )

    def test_product_form_labels_and_validation_error_are_translated(self):
        with translation.override("ar"):
            form = ProductForm(can_view_costs=True)

            self.assertEqual(form.fields["product_code"].label, "كود المنتج")
            self.assertEqual(form.fields["barcode"].label, "الباركود")
            self.assertEqual(form.fields["stock_unit"].label, "وحدة المخزون")
            self.assertEqual(form.fields["name"].label, "اسم المكوّن")
            self.assertEqual(form.fields["is_active"].label, "نشط")

            invalid_form = ProductForm(data={
                "product_code": "P-1",
                "barcode": "",
                "stock_unit": "each",
                "name": "Water",
                "description": "Fresh drinking water",
                "major_category": str(self.major.pk),
                "category": str(self.other_family.pk),
                "purchase_price": "1.00",
                "selling_price": "2.00",
                "minimum_stock": "0",
                "is_active": "on",
            })
            invalid_form.fields["category"].queryset = Category.objects.all()

            self.assertFalse(invalid_form.is_valid())
            self.assertIn(
                "اختر فئة فرعية تندرج ضمن الفئة الرئيسية المحددة.",
                invalid_form.errors["category"],
            )

    def test_product_list_and_create_screen_render_in_arabic(self):
        user = get_user_model().objects.create_superuser(
            username="product-translation-admin",
            password="test-password",
        )
        SystemSetting.objects.create(
            company=self.company,
            company_name=self.company.name,
            inventory_enabled=True,
        )
        BranchMembership.objects.get_or_create(
            user=user,
            branch=self.branch,
            is_default=True,
        )
        product = Product.objects.create(
            company=self.company,
            product_code="P-TRANSLATION",
            name="Translation product",
            category=self.family,
            purchase_price=Decimal("1.00"),
            selling_price=Decimal("2.00"),
        )
        uncategorized = Product.objects.create(
            company=self.company,
            product_code="P-UNCATEGORIZED",
            name="Uncategorized ingredient",
            category=None,
        )
        self.client.force_login(user)

        listing = self.client.get(
            reverse("products"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, "المكونات")
        self.assertContains(listing, "إضافة مكوّن")
        self.assertContains(listing, "الفئة الرئيسية")
        self.assertContains(listing, "كل الفئات الفرعية")
        self.assertNotContains(listing, "سعر البيع")
        self.assertContains(listing, product.product_code)
        self.assertContains(listing, uncategorized.product_code)
        self.assertContains(listing, "غير مصنف")

        create = self.client.get(
            reverse("product_create"),
            HTTP_ACCEPT_LANGUAGE="ar",
        )

        self.assertEqual(create.status_code, 200)
        self.assertContains(create, "كود المنتج")
        self.assertContains(create, "اسم المكوّن")
        self.assertContains(create, "اختياري")
        self.assertNotContains(create, "سعر البيع")
        self.assertNotContains(create, "صورة نقطة البيع")
        self.assertContains(create, "حفظ")

    def test_ingredient_form_ignores_sale_fields_and_creates_stock_item(self):
        data = {
            "product_code": "P-INGREDIENT",
            "barcode": "",
            "stock_unit": "each",
            "name": "Flour",
            "description": "Bread flour",
            "major_category": str(self.major.pk),
            "category": str(self.family.pk),
            "selling_price": "99.00",
            "is_stock_item": "",
            "minimum_stock": "0",
            "is_active": "on",
        }

        form = ProductForm(data=data)

        self.assertNotIn("selling_price", form.fields)
        self.assertNotIn("image", form.fields)
        self.assertNotIn("is_stock_item", form.fields)
        self.assertTrue(form.is_valid(), form.errors)
        product = form.save(commit=False)
        product.company = self.company
        product.save()

        self.assertTrue(product.is_stock_item)
        self.assertEqual(product.selling_price, Decimal("0.00"))
        self.assertFalse(product.image)

    def test_inventory_item_with_history_cannot_be_reclassified_as_menu_product(self):
        product = Product.objects.create(
            company=self.company,
            product_code="USED-INGREDIENT",
            name="Used ingredient",
            category=self.family,
        )
        InventoryMovement.objects.create(
            branch=self.branch,
            product=product,
            movement_type="OPENING",
            qty_in=Decimal("3.00"),
            balance_after=Decimal("3.00"),
        )
        product.is_stock_item = False

        with translation.override("en"):
            with self.assertRaisesMessage(
                ValidationError,
                "An inventory item with movements or recipe usage",
            ):
                product.save(update_fields=("is_stock_item",))

        product.refresh_from_db()
        self.assertTrue(product.is_stock_item)
        self.assertTrue(
            InventoryMovement.objects.filter(product=product).exists()
        )

    def test_recipe_ingredient_cannot_be_reclassified_as_menu_product(self):
        menu_product = Product.objects.create(
            company=self.company,
            product_code="RECIPE-MENU",
            name="Recipe menu product",
            category=self.family,
            is_stock_item=False,
        )
        menu_item = RestaurantMenuItem.objects.create(
            company=self.company,
            product=menu_product,
            category=self.family,
        )
        ingredient = Product.objects.create(
            company=self.company,
            product_code="RECIPE-INGREDIENT",
            name="Recipe ingredient",
            category=self.family,
        )
        RecipeIngredient.objects.create(
            company=self.company,
            menu_item=menu_item,
            ingredient=ingredient,
            quantity=Decimal("1.0000"),
        )
        ingredient.is_stock_item = False

        with translation.override("en"):
            with self.assertRaisesMessage(
                ValidationError,
                "An inventory item with movements or recipe usage",
            ):
                ingredient.save(update_fields=("is_stock_item",))

        ingredient.refresh_from_db()
        self.assertTrue(ingredient.is_stock_item)

    def test_menu_product_edit_keeps_selling_price_and_pos_image_fields(self):
        user = get_user_model().objects.create_superuser(
            username="ingredient-form-admin",
            password="test-password",
        )
        BranchMembership.objects.get_or_create(
            user=user,
            branch=self.branch,
            is_default=True,
        )
        menu_product = Product.objects.create(
            company=self.company,
            product_code="MENU-FORM",
            name="Menu product",
            category=self.family,
            is_stock_item=False,
        )
        self.client.force_login(user)

        response = self.client.get(
            reverse("product_edit", args=(menu_product.pk,)),
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("selling_price", response.context["form"].fields)
        self.assertIn("image", response.context["form"].fields)

    def test_stock_status_is_english_for_each_stock_level(self):
        product = Product.objects.create(
            company=self.company,
            product_code="STOCK-STATUS",
            name="Stock status test",
            category=self.family,
            minimum_stock=Decimal("2.00"),
        )

        self.assertEqual(product.stock_status, "❌ Out of stock")

        InventoryMovement.objects.create(
            branch=self.branch,
            product=product,
            movement_type="OPENING",
            qty_in="2.00",
        )
        self.assertEqual(product.stock_status, "⚠️ Below minimum stock")

        InventoryMovement.objects.create(
            branch=self.branch,
            product=product,
            movement_type="OPENING",
            qty_in="1.00",
        )
        self.assertEqual(product.stock_status, "✅ Normal")
