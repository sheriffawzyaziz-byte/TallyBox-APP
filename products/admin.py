from django.contrib import admin

from .models import (
    Category,
    MajorCategory,
    Product,
)


@admin.register(MajorCategory)
class MajorCategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "company", "is_active")
    list_filter = ("company", "is_active")
    search_fields = ("name",)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "name_ar",
        "major_category",
        "is_active",
    )
    list_filter = ("company", "major_category", "is_active")
    search_fields = ("name_ar",)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "product_code",
        "barcode",
        "name",
        "category",
        "selling_price",
        "stock_balance",
        "minimum_stock",
        "stock_status",
    )

    search_fields = (
        "product_code",
        "barcode",
        "name",
    )

    list_filter = (
        "category",
        "is_active",
    )