import uuid

from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import Q, Sum
from django.utils.translation import gettext_lazy as _

from core.models import PAYMENT_METHOD_CHOICES
from core.validators import validate_english_arabic_text
from parties.models import Party
from products.models import Category, Product
from sales.models import SalesInvoice
from tenancy.models import Branch, BranchScopedModel, CompanyScopedModel


class RestaurantTableSection(BranchScopedModel):
    name = models.CharField(
        max_length=80,
        validators=[validate_english_arabic_text],
    )
    display_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("display_order", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("branch", "name"),
                name="unique_restaurant_table_section_per_branch",
            ),
        ]
        verbose_name = "Restaurant table section"
        verbose_name_plural = "Restaurant table sections"

    def __str__(self):
        return self.name


class RestaurantTable(BranchScopedModel):
    qr_code_uuid = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
    )
    section = models.ForeignKey(
        RestaurantTableSection,
        on_delete=models.PROTECT,
        related_name="tables",
        null=True,
        blank=True,
    )
    name = models.CharField(
        max_length=80,
        validators=[validate_english_arabic_text],
    )
    capacity = models.PositiveSmallIntegerField(default=2)
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("section__display_order", "display_order", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("branch", "name"),
                condition=Q(section__isnull=True),
                name="unique_restaurant_table_per_branch",
            ),
            models.UniqueConstraint(
                fields=("branch", "section", "name"),
                condition=Q(section__isnull=False),
                name="unique_restaurant_table_name_per_section",
            ),
            models.CheckConstraint(
                condition=Q(capacity__gte=1),
                name="restaurant_table_capacity_positive",
            ),
        ]
        verbose_name = "Restaurant table"
        verbose_name_plural = "Restaurant tables"

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if (
            self.section_id
            and self.branch_id
            and self.section.branch_id != self.branch_id
        ):
            raise ValidationError(
                {"section": "The section must belong to the table branch."}
            )


class RestaurantDevice(BranchScopedModel):
    class DeviceType(models.TextChoices):
        CASHIER_TERMINAL = "cashier_terminal", "Cashier terminal"
        WAITER_TERMINAL = "waiter_terminal", "Waiter terminal"
        RECEIPT_PRINTER = "receipt_printer", "Receipt printer"
        KITCHEN_PRINTER = "kitchen_printer", "Kitchen printer"
        KITCHEN_DISPLAY = "kitchen_display", "Kitchen display"

    name = models.CharField(max_length=100)
    device_type = models.CharField(max_length=30, choices=DeviceType.choices)
    ip_address = models.GenericIPAddressField(protocol="IPv4")
    printer_port = models.PositiveIntegerField(
        default=9100,
        validators=[MinValueValidator(1), MaxValueValidator(65535)],
    )
    function_description = models.CharField(max_length=240)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("device_type", "name", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("branch", "name"),
                name="unique_restaurant_device_name_per_branch",
            ),
            models.UniqueConstraint(
                fields=("branch", "ip_address"),
                name="unique_restaurant_device_ip_per_branch",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.ip_address})"


class MenuModifierGroup(CompanyScopedModel):
    name = models.CharField(
        max_length=120,
        validators=[validate_english_arabic_text],
    )
    minimum_selections = models.PositiveSmallIntegerField(default=0)
    maximum_selections = models.PositiveSmallIntegerField(default=1)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("name", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("company", "name"),
                name="unique_modifier_group_per_company",
            ),
            models.CheckConstraint(
                condition=Q(maximum_selections__gte=models.F("minimum_selections")),
                name="modifier_group_max_gte_min",
            ),
        ]
        verbose_name = "Menu modifier group"
        verbose_name_plural = "Menu modifier groups"

    def __str__(self):
        return self.name


class MenuModifierOption(CompanyScopedModel):
    group = models.ForeignKey(
        MenuModifierGroup,
        on_delete=models.CASCADE,
        related_name="options",
    )
    name = models.CharField(
        max_length=120,
        validators=[validate_english_arabic_text],
    )
    price_delta = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("name", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("group", "name"),
                name="unique_modifier_option_per_group",
            ),
            models.CheckConstraint(
                condition=Q(price_delta__gte=0),
                name="modifier_option_price_nonnegative",
            ),
        ]
        verbose_name = "Menu modifier option"
        verbose_name_plural = "Menu modifier options"

    def __str__(self):
        return self.name


class RestaurantMenuItem(CompanyScopedModel):
    product = models.OneToOneField(
        Product,
        on_delete=models.PROTECT,
        related_name="restaurant_menu_item",
    )
    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        related_name="menu_items",
    )
    modifier_groups = models.ManyToManyField(
        MenuModifierGroup,
        blank=True,
        related_name="menu_items",
    )
    kitchen_printers = models.ManyToManyField(
        RestaurantDevice,
        blank=True,
        related_name="routed_menu_items",
        limit_choices_to={"device_type": RestaurantDevice.DeviceType.KITCHEN_PRINTER},
        through="RestaurantMenuItemPrinter",
    )
    tracks_inventory = models.BooleanField(default=False)
    is_available = models.BooleanField(default=True)
    show_on_customer_menu = models.BooleanField(default=True)
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("display_order", "product__name", "pk")
        verbose_name = "Restaurant menu item"
        verbose_name_plural = "Restaurant menu items"

    def save(self, *args, **kwargs):
        if self.product_id and self.product.is_stock_item:
            raise ValidationError({
                "product": _(
                    "Choose a menu product; inventory ingredients cannot be "
                    "assigned to the restaurant menu."
                ),
            })
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.product_id and self.product.is_stock_item:
            raise ValidationError({
                "product": _(
                    "Choose a menu product; inventory ingredients cannot be "
                    "assigned to the restaurant menu."
                ),
            })
        if self.tracks_inventory and (
            self._state.adding or not self.recipe_ingredients.exists()
        ):
            raise ValidationError({
                "tracks_inventory": (
                    "Add at least one recipe ingredient before tracking inventory."
                ),
            })
        if (
            self.product_id
            and self.category_id
            and self.product.category_id != self.category_id
        ):
            raise ValidationError(
                {"category": "Menu item family category must match its product."}
            )

    def __str__(self):
        return self.product.name


class ModifiedDiscount(CompanyScopedModel):
    name_en = models.CharField(
        max_length=100,
        validators=[validate_english_arabic_text],
    )
    name_ar = models.CharField(
        max_length=100,
        blank=True,
        validators=[validate_english_arabic_text],
    )
    percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=(
            MinValueValidator(Decimal("0.01")),
            MaxValueValidator(Decimal("100.00")),
        ),
    )
    roles = models.ManyToManyField(
        "accounts.Role",
        blank=True,
        related_name="restaurant_modified_discounts",
    )
    is_active = models.BooleanField(default=True)
    display_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ("display_order", "percentage", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("company", "name_en"),
                name="unique_modified_discount_name_per_company",
            ),
        ]
        verbose_name = "Modified discount"
        verbose_name_plural = "Modified discounts"

    def clean(self):
        super().clean()
        if self.pk and self.roles.exclude(company_id=self.company_id).exists():
            raise ValidationError(
                {"roles": "Discount roles must belong to the same company."}
            )

    def __str__(self):
        return f"{self.name_en} ({self.percentage}%)"


class RestaurantMenuItemPrinter(BranchScopedModel):
    menu_item = models.ForeignKey(
        RestaurantMenuItem,
        on_delete=models.CASCADE,
        related_name="printer_assignments",
    )
    printer = models.ForeignKey(
        RestaurantDevice,
        on_delete=models.PROTECT,
        related_name="menu_item_printer_assignments",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("branch", "menu_item", "printer"),
                name="unique_menu_item_printer_per_branch",
            ),
        ]

    def clean(self):
        super().clean()
        if self.branch_id and self.printer_id and self.branch_id != self.printer.branch_id:
            raise ValidationError({"printer": "The printer must belong to this branch."})
        if (
            self.branch_id
            and self.menu_item_id
            and self.branch.company_id != self.menu_item.company_id
        ):
            raise ValidationError(
                {"menu_item": "The menu item must belong to this branch's company."}
            )
        if (
            self.printer_id
            and self.printer.device_type != RestaurantDevice.DeviceType.KITCHEN_PRINTER
        ):
            raise ValidationError({"printer": "Choose a kitchen printer."})


class RestaurantCombo(CompanyScopedModel):
    name = models.CharField(
        max_length=120,
        validators=[validate_english_arabic_text],
    )
    price = models.DecimalField(max_digits=18, decimal_places=2)
    items = models.ManyToManyField(
        RestaurantMenuItem,
        related_name="combos",
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("name", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("company", "name"),
                name="unique_restaurant_combo_per_company",
            ),
            models.CheckConstraint(
                condition=Q(price__gte=0),
                name="restaurant_combo_price_nonnegative",
            ),
        ]
        verbose_name = "Restaurant combo"
        verbose_name_plural = "Restaurant combos"

    def __str__(self):
        return self.name


class RecipeIngredientQuerySet(models.QuerySet):
    def delete(self):
        with transaction.atomic(using=self.db):
            menu_item_ids = self.values_list(
                "menu_item_id",
                flat=True,
            ).distinct()
            for menu_item_id in menu_item_ids:
                menu_item = (
                    RestaurantMenuItem.objects.using(self.db)
                    .select_for_update()
                    .get(pk=menu_item_id)
                )
                deleting_count = self.filter(
                    menu_item_id=menu_item_id,
                ).count()
                if (
                    menu_item.tracks_inventory
                    and menu_item.recipe_ingredients.using(self.db).count()
                    <= deleting_count
                ):
                    raise ValidationError(
                        "Untrack inventory before removing the last recipe ingredient."
                    )
            return super().delete()


class RecipeIngredient(CompanyScopedModel):
    objects = models.Manager.from_queryset(RecipeIngredientQuerySet)()

    menu_item = models.ForeignKey(
        RestaurantMenuItem,
        on_delete=models.CASCADE,
        related_name="recipe_ingredients",
    )
    ingredient = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="restaurant_recipes",
    )
    quantity = models.DecimalField(max_digits=18, decimal_places=4)

    class Meta:
        ordering = ("ingredient__name", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("menu_item", "ingredient"),
                name="unique_ingredient_per_menu_item",
            ),
            models.CheckConstraint(
                condition=Q(quantity__gt=0),
                name="recipe_ingredient_quantity_positive",
            ),
        ]
        verbose_name = "Recipe ingredient"
        verbose_name_plural = "Recipe ingredients"

    def clean(self):
        super().clean()
        if (
            self.menu_item_id
            and self.ingredient_id
            and self.menu_item.product_id == self.ingredient_id
        ):
            raise ValidationError(
                {"ingredient": "A menu item cannot use itself as an ingredient."}
            )
        if (
            self.ingredient_id
            and not self.ingredient.is_stock_item
        ):
            raise ValidationError(
                {"ingredient": "Choose an inventory item, not a menu item."}
            )

    def save(self, *args, **kwargs):
        previous_ingredient_id = None
        if not self._state.adding:
            previous_ingredient_id = type(self)._base_manager.filter(
                pk=self.pk,
            ).values_list("ingredient_id", flat=True).first()
        if (
            self.ingredient_id
            and (self._state.adding or previous_ingredient_id != self.ingredient_id)
            and not Product.objects.filter(
                pk=self.ingredient_id,
                is_active=True,
                is_stock_item=True,
                restaurant_menu_item__isnull=True,
            ).exists()
        ):
            raise ValidationError({
                "ingredient": _("Choose an active raw-material inventory item.")
            })
        return super().save(*args, **kwargs)

    def delete(self, using=None, keep_parents=False):
        return type(self).objects.db_manager(using).filter(pk=self.pk).delete()

    def __str__(self):
        return f"{self.menu_item} - {self.ingredient}"


class RetainedRecordQuerySet(models.QuerySet):
    def delete(self):
        raise ValidationError("This record is retained and cannot be deleted.")


class RetainedRecordManager(models.Manager.from_queryset(RetainedRecordQuerySet)):
    pass


class RestaurantVoidReason(models.Model):
    code = models.SlugField(max_length=32, unique=True)
    label_en = models.CharField(max_length=100)
    label_ar = models.CharField(max_length=100, blank=True)
    requires_note = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    display_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ("display_order", "pk")
        verbose_name = "Restaurant void reason"
        verbose_name_plural = "Restaurant void reasons"

    def __str__(self):
        return self.label_en


class RestaurantOrder(BranchScopedModel):
    objects = RetainedRecordManager()

    class FinancialStatus(models.TextChoices):
        OPEN = "open", "Open"
        PAID = "paid", "Paid"
        VOIDED = "voided", "Voided"

    class LifecycleStatus(models.TextChoices):
        OPEN = "open", "Open"
        PAID = "paid", "Paid"
        PARTIALLY_RETURNED = "partially_returned", "Partially returned"
        RETURNED = "returned", "Returned"
        VOIDED = "voided", "Voided"

    class OrderType(models.TextChoices):
        DINE_IN = "dine_in", "Dine in"
        TAKEAWAY = "takeaway", "Takeaway"
        DELIVERY = "delivery", "Delivery"

    class Source(models.TextChoices):
        POS = "pos", "POS"
        QR = "qr", "QR"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PLACED = "placed", "Placed"
        READY = "ready", "Ready"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"
        VOIDED = "voided", "Voided"

    order_number = models.CharField(max_length=50)
    order_type = models.CharField(max_length=20, choices=OrderType.choices)
    source = models.CharField(
        max_length=10,
        choices=Source.choices,
        default=Source.POS,
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    business_date = models.DateField(null=True, blank=True)
    tracking_uuid = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
    )
    financial_status = models.CharField(
        max_length=20,
        choices=FinancialStatus.choices,
        default=FinancialStatus.OPEN,
    )
    till_session = models.ForeignKey(
        "finance.TillSession",
        on_delete=models.PROTECT,
        related_name="restaurant_orders",
        null=True,
        blank=True,
    )
    void_reason = models.CharField(max_length=32, blank=True)
    void_reason_details = models.CharField(max_length=500, blank=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_voided_orders",
        null=True,
        blank=True,
    )
    void_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_approved_order_voids",
        null=True,
        blank=True,
    )
    table = models.ForeignKey(
        RestaurantTable,
        on_delete=models.PROTECT,
        related_name="orders",
        null=True,
        blank=True,
    )
    table_name_snapshot = models.CharField(max_length=80, blank=True)
    table_section_name_snapshot = models.CharField(max_length=80, blank=True)
    guest_count = models.PositiveSmallIntegerField(null=True, blank=True)
    customer = models.ForeignKey(
        Party,
        on_delete=models.PROTECT,
        related_name="restaurant_orders",
        null=True,
        blank=True,
    )
    discount_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
    )
    modified_discount = models.ForeignKey(
        ModifiedDiscount,
        on_delete=models.PROTECT,
        related_name="orders",
        null=True,
        blank=True,
    )
    discount_name_snapshot = models.CharField(
        max_length=100,
        blank=True,
        default="",
    )
    discount_applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_discounts_applied",
        null=True,
        blank=True,
    )
    discount_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_approved_discounts",
        null=True,
        blank=True,
    )
    is_vat_enabled = models.BooleanField(null=True, blank=True, default=None)
    vat_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        default=None,
    )
    is_charge_enabled = models.BooleanField(null=True, blank=True, default=None)
    charge_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        default=None,
    )
    customer_name = models.CharField(
        max_length=200,
        blank=True,
        validators=[validate_english_arabic_text],
    )
    customer_phone = models.CharField(max_length=50, blank=True)
    delivery_address = models.TextField(
        blank=True,
        validators=[validate_english_arabic_text],
    )
    notes = models.TextField(
        blank=True,
        validators=[validate_english_arabic_text],
    )
    sales_invoice = models.OneToOneField(
        SalesInvoice,
        on_delete=models.PROTECT,
        related_name="restaurant_order",
        null=True,
        blank=True,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_orders",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=("branch", "order_number"),
                name="unique_restaurant_order_per_branch",
            ),
            models.CheckConstraint(
                condition=(
                    Q(order_type="dine_in", table__isnull=False)
                    | Q(order_type__in=("takeaway", "delivery"), table__isnull=True)
                ),
                name="restaurant_order_table_matches_type",
            ),
            models.UniqueConstraint(
                fields=("branch", "table"),
                condition=Q(
                    table__isnull=False,
                    status__in=(
                        "draft",
                        "placed",
                        "ready",
                    ),
                ),
                name="one_open_restaurant_order_per_table",
            ),
        ]
        verbose_name = "Restaurant order"
        verbose_name_plural = "Restaurant orders"

    def clean(self):
        super().clean()
        if self.source == self.Source.QR and self.business_date is None:
            raise ValidationError(
                {"business_date": "A business date is required for a QR order."}
            )
        if self.order_type == self.OrderType.DELIVERY and not self.delivery_address.strip():
            raise ValidationError(
                {"delivery_address": "A delivery address is required."}
            )

    def __str__(self):
        return self.order_number

    @property
    def lifecycle_status(self):
        if self.financial_status == self.FinancialStatus.VOIDED:
            return self.financial_status

        if (
            self.financial_status != self.FinancialStatus.PAID
            and not self.sales_invoice_id
        ):
            return self.financial_status

        if not self.sales_invoice_id:
            return self.FinancialStatus.PAID

        from sales.models import SalesReturnItem

        sold_quantity = self.sales_invoice.items.aggregate(
            total=Sum("qty"),
        )["total"] or Decimal("0")
        legacy_returned_quantity = SalesReturnItem.objects.filter(
            sales_item__invoice_id=self.sales_invoice_id,
        ).aggregate(total=Sum("qty"))["total"] or Decimal("0")
        restaurant_returned_quantity = OrderReturnItem.objects.filter(
            return_document__order=self,
        ).aggregate(total=Sum("quantity"))["total"] or Decimal("0")
        returned_quantity = (
            legacy_returned_quantity + restaurant_returned_quantity
        )
        if returned_quantity >= sold_quantity and sold_quantity > 0:
            return self.LifecycleStatus.RETURNED
        if returned_quantity > 0:
            return self.LifecycleStatus.PARTIALLY_RETURNED
        return self.FinancialStatus.PAID

    def get_lifecycle_status_display(self):
        labels = dict(self.LifecycleStatus.choices)
        return labels[self.lifecycle_status]

    def delete(self, *args, **kwargs):
        raise ValidationError("Restaurant orders cannot be deleted.")


class RestaurantOrderItem(BranchScopedModel):
    objects = RetainedRecordManager()

    class KitchenStatus(models.TextChoices):
        NEW = "new", "New"
        SENT = "sent", "Sent"
        PREPARING = "preparing", "Preparing"
        READY = "ready", "Ready"
        SERVED = "served", "Served"

    order = models.ForeignKey(
        RestaurantOrder,
        on_delete=models.PROTECT,
        related_name="items",
    )
    menu_item = models.ForeignKey(
        RestaurantMenuItem,
        on_delete=models.PROTECT,
        related_name="order_items",
    )
    item_name = models.CharField(
        max_length=200,
        validators=[validate_english_arabic_text],
    )
    quantity = models.DecimalField(max_digits=18, decimal_places=2)
    unit_price = models.DecimalField(max_digits=18, decimal_places=2)
    discount_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
    )
    modified_discount = models.ForeignKey(
        ModifiedDiscount,
        on_delete=models.PROTECT,
        related_name="order_items",
        null=True,
        blank=True,
    )
    discount_name_snapshot = models.CharField(
        max_length=100,
        blank=True,
        default="",
    )
    discount_applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_item_discounts_applied",
        null=True,
        blank=True,
    )
    discount_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_item_discounts_approved",
        null=True,
        blank=True,
    )
    kitchen_status = models.CharField(
        max_length=20,
        choices=KitchenStatus.choices,
        default=KitchenStatus.NEW,
    )
    is_voided = models.BooleanField(default=False)
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_voided_order_items",
        null=True,
        blank=True,
    )
    void_reason = models.CharField(max_length=500, blank=True)
    void_note = models.CharField(
        max_length=500,
        blank=True,
        validators=[validate_english_arabic_text],
    )
    is_waste = models.BooleanField(default=False)
    void_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_approved_order_item_voids",
        null=True,
        blank=True,
    )
    is_comped = models.BooleanField(default=False)
    comp_original_unit_price = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        null=True,
        blank=True,
    )
    comp_reason = models.CharField(max_length=200, blank=True)
    comped_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_comped_order_items",
        null=True,
        blank=True,
    )
    comp_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_approved_order_item_comps",
        null=True,
        blank=True,
    )
    comped_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(
        blank=True,
        validators=[validate_english_arabic_text],
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "pk")
        constraints = [
            models.CheckConstraint(
                condition=Q(quantity__gt=0),
                name="restaurant_order_item_quantity_positive",
            ),
            models.CheckConstraint(
                condition=Q(unit_price__gte=0),
                name="restaurant_order_item_price_nonnegative",
            ),
        ]
        verbose_name = "Restaurant order item"
        verbose_name_plural = "Restaurant order items"

    def __str__(self):
        return f"{self.item_name} x {self.quantity}"

    def delete(self, *args, **kwargs):
        raise ValidationError("Restaurant order items cannot be deleted.")


class RestaurantOrderItemVoid(BranchScopedModel):
    objects = RetainedRecordManager()

    class Reason(models.TextChoices):
        CUSTOMER_CHANGED_MIND = "customer_changed_mind", "Customer changed mind"
        WRONG_ITEM_ENTERED = "wrong_item_entered", "Wrong item entered"
        KITCHEN_ERROR = "kitchen_error", "Kitchen error"
        ITEM_UNAVAILABLE = "item_unavailable", "Item unavailable"
        LONG_WAIT = "long_wait", "Long wait"
        OTHER = "other", "Other"

    order_item = models.ForeignKey(
        RestaurantOrderItem,
        on_delete=models.PROTECT,
        related_name="voids",
    )
    kitchen_ticket = models.ForeignKey(
        "restaurant.KitchenTicket",
        on_delete=models.PROTECT,
        related_name="voids",
        null=True,
        blank=True,
    )
    item_name = models.CharField(max_length=200)
    quantity = models.DecimalField(max_digits=18, decimal_places=2)
    unit_price = models.DecimalField(max_digits=18, decimal_places=2)
    reason = models.CharField(max_length=32, blank=True)
    reason_details = models.CharField(
        max_length=500,
        blank=True,
        validators=[validate_english_arabic_text],
    )
    sent_to_kitchen = models.BooleanField()
    kitchen_status = models.CharField(max_length=20, blank=True)
    is_waste = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_order_item_voids",
        null=True,
        blank=True,
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_approved_item_voids",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        indexes = [
            models.Index(
                fields=("branch", "created_at"),
                name="restaurant_void_branch_dt_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(quantity__gt=0),
                name="restaurant_item_void_quantity_positive",
            ),
            models.CheckConstraint(
                condition=Q(unit_price__gte=0),
                name="restaurant_item_void_price_nonnegative",
            ),
        ]
        verbose_name = "Restaurant item void"
        verbose_name_plural = "Restaurant item voids"

    def clean(self):
        super().clean()
        if self.reason == self.Reason.OTHER and not self.reason_details.strip():
            raise ValidationError(
                {"reason_details": "Enter details for the other void reason."}
            )

    def __str__(self):
        return f"{self.item_name} - {self.quantity}"

    def delete(self, *args, **kwargs):
        raise ValidationError("Restaurant void records cannot be deleted.")


class AuditLogQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Audit logs cannot be updated.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValidationError("Audit logs cannot be updated.")

    def delete(self):
        raise ValidationError("Audit logs cannot be deleted.")


class AuditLog(models.Model):
    objects = models.Manager.from_queryset(AuditLogQuerySet)()
    ACTION_CODES = {
        "void": None,
        "void_failed": "VOID_FAILED",
        "return": "RETURN_CREATED",
        "comp": "COMP_APPLIED",
        "discount": "DISCOUNT_APPLIED",
        "return_window_changed": "RETURN_WINDOW_CHANGED",
        "manager_pin_failed": "PIN_FAILED",
        "order_item_updated": "LINE_UPDATED",
    }

    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        related_name="restaurant_audit_logs",
        null=True,
        blank=True,
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="restaurant_audit_logs",
        null=True,
        blank=True,
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="restaurant_audit_approvals",
        null=True,
        blank=True,
    )
    action = models.CharField(max_length=40)
    object_type = models.CharField(max_length=80, blank=True)
    object_id = models.PositiveBigIntegerField(null=True, blank=True)
    reason = models.TextField(blank=True)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    entity_type = models.CharField(max_length=80)
    entity_id = models.PositiveBigIntegerField(null=True, blank=True)
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        indexes = [
            models.Index(
                fields=("branch", "action", "created_at"),
                name="rest_audit_branch_act_idx",
            ),
        ]

    def __str__(self):
        return f"{self.action} · {self.object_type or self.entity_type} #{self.object_id or self.entity_id or '—'}"

    def save(self, *args, **kwargs):
        if not self._state.adding and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Audit logs cannot be updated.")

        if self.action == "void":
            self.action = (
                "ORDER_VOIDED"
                if self.entity_type == "restaurant_order"
                else "LINE_VOIDED"
            )
        else:
            self.action = self.ACTION_CODES.get(
                self.action,
                self.action.upper(),
            )
        self.object_type = self.object_type or self.entity_type
        self.object_id = self.object_id or self.entity_id
        details = self.details if isinstance(self.details, dict) else {}
        self.reason = self.reason or str(
            details.get("reason_details")
            or details.get("reason")
            or details.get("comp_reason")
            or ""
        )
        if not self.before:
            self.before = details.get("before") or {
                key.removeprefix("previous_"): value
                for key, value in details.items()
                if key.startswith("previous_")
            }
        if not self.after:
            self.after = details.get("after") or details
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Audit logs cannot be deleted.")


class RestaurantOrderItemModifier(BranchScopedModel):
    order_item = models.ForeignKey(
        RestaurantOrderItem,
        on_delete=models.CASCADE,
        related_name="selected_modifiers",
    )
    option = models.ForeignKey(
        MenuModifierOption,
        on_delete=models.PROTECT,
        related_name="order_item_selections",
    )
    option_name = models.CharField(
        max_length=120,
        validators=[validate_english_arabic_text],
    )
    price_delta = models.DecimalField(max_digits=18, decimal_places=2, default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("order_item", "option"),
                name="unique_modifier_selection_per_order_item",
            ),
            models.CheckConstraint(
                condition=Q(price_delta__gte=0),
                name="order_item_modifier_price_nonnegative",
            ),
        ]
        verbose_name = "Selected menu modifier"
        verbose_name_plural = "Selected menu modifiers"

    def __str__(self):
        return self.option_name


class KitchenTicket(BranchScopedModel):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        CANCELLED = "cancelled", "Cancelled"

    ticket_number = models.CharField(max_length=50)
    order = models.ForeignKey(
        RestaurantOrder,
        on_delete=models.CASCADE,
        related_name="kitchen_tickets",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.QUEUED,
    )
    is_void_ticket = models.BooleanField(default=False)
    void_reason = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="kitchen_tickets_created",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    ready_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("created_at", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("branch", "ticket_number"),
                name="unique_kitchen_ticket_per_branch",
            ),
        ]
        verbose_name = "Kitchen ticket"
        verbose_name_plural = "Kitchen tickets"

    def __str__(self):
        return self.ticket_number


class KitchenTicketItem(BranchScopedModel):
    ticket = models.ForeignKey(
        KitchenTicket,
        on_delete=models.CASCADE,
        related_name="items",
    )
    order_item = models.ForeignKey(
        RestaurantOrderItem,
        on_delete=models.PROTECT,
        related_name="kitchen_ticket_items",
    )
    quantity = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("ticket", "order_item"),
                name="unique_order_item_per_kitchen_ticket",
            ),
            models.CheckConstraint(
                condition=Q(quantity__gt=0),
                name="kitchen_ticket_item_quantity_positive",
            ),
        ]
        verbose_name = "Kitchen ticket item"
        verbose_name_plural = "Kitchen ticket items"

    def __str__(self):
        return f"{self.order_item} - {self.ticket}"


class KitchenTicketPrinterRoute(BranchScopedModel):
    ticket_item = models.ForeignKey(
        KitchenTicketItem,
        on_delete=models.CASCADE,
        related_name="printer_routes",
    )
    printer = models.ForeignKey(
        RestaurantDevice,
        on_delete=models.PROTECT,
        related_name="kitchen_ticket_routes",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("printer__name", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("ticket_item", "printer"),
                name="unique_kitchen_ticket_item_printer_route",
            ),
        ]


class KitchenPrintJob(BranchScopedModel):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        PRINTING = "printing", "Printing"
        PRINTED = "printed", "Printed"
        FAILED = "failed", "Failed"

    ticket = models.ForeignKey(
        KitchenTicket,
        on_delete=models.CASCADE,
        related_name="print_jobs",
    )
    printer = models.ForeignKey(
        RestaurantDevice,
        on_delete=models.PROTECT,
        related_name="kitchen_print_jobs",
    )
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.QUEUED,
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField()
    last_error = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    printed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("created_at", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("ticket", "printer"),
                name="unique_kitchen_print_job_per_ticket_printer",
            ),
        ]
        indexes = [
            models.Index(fields=("status", "next_attempt_at")),
        ]


class RestaurantVoidApprovalPIN(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="restaurant_void_approval_pin",
    )
    pin_hash = models.CharField(max_length=128)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def set_pin(self, pin):
        from django.contrib.auth.hashers import make_password

        self.pin_hash = make_password(pin)

    def check_pin(self, pin):
        from django.contrib.auth.hashers import check_password

        return check_password(pin, self.pin_hash)


class RestaurantDocumentPrint(BranchScopedModel):
    class DocumentType(models.TextChoices):
        GUEST_CHECK = "guest_check", "Guest Check"
        INVOICE = "invoice", "Invoice"

    order = models.ForeignKey(
        RestaurantOrder,
        on_delete=models.CASCADE,
        related_name="document_prints",
    )
    document_type = models.CharField(
        max_length=20,
        choices=DocumentType.choices,
    )
    printed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_document_prints",
        null=True,
        blank=True,
    )
    printed_at = models.DateTimeField(auto_now_add=True)
    is_reprint = models.BooleanField(default=False)

    class Meta:
        ordering = ("printed_at", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("order", "document_type"),
                condition=Q(is_reprint=False),
                name="unique_initial_restaurant_document_print",
            ),
        ]
        verbose_name = "Restaurant document print"
        verbose_name_plural = "Restaurant document prints"


class RestaurantCheck(BranchScopedModel):
    class SplitMethod(models.TextChoices):
        EQUAL = "equal", "Equal"
        PERCENTAGE = "percentage", "By percentage"
        ITEMS = "items", "By items"

    order = models.ForeignKey(
        RestaurantOrder,
        on_delete=models.CASCADE,
        related_name="checks",
    )
    check_number = models.PositiveSmallIntegerField()
    label = models.CharField(max_length=80)
    split_method = models.CharField(
        max_length=20,
        choices=SplitMethod.choices,
        default=SplitMethod.EQUAL,
    )
    percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
    )
    amount_due = models.DecimalField(max_digits=18, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("check_number", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("order", "check_number"),
                name="unique_restaurant_check_number",
            ),
            models.CheckConstraint(
                condition=Q(amount_due__gt=0),
                name="restaurant_check_amount_positive",
            ),
        ]

    def __str__(self):
        return f"{self.order.order_number} - {self.label}"


class RestaurantCheckItem(BranchScopedModel):
    restaurant_check = models.ForeignKey(
        RestaurantCheck,
        on_delete=models.CASCADE,
        related_name="assigned_items",
    )
    order_item = models.ForeignKey(
        RestaurantOrderItem,
        on_delete=models.PROTECT,
        related_name="split_checks",
    )
    amount_due = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("order_item",),
                name="unique_split_check_per_order_item",
            ),
            models.CheckConstraint(
                condition=Q(amount_due__gte=0),
                name="restaurant_check_item_amount_nonnegative",
            ),
        ]


class RestaurantPayment(BranchScopedModel):
    objects = RetainedRecordManager()

    order = models.ForeignKey(
        RestaurantOrder,
        on_delete=models.PROTECT,
        related_name="payments",
    )
    split_check = models.ForeignKey(
        RestaurantCheck,
        on_delete=models.PROTECT,
        related_name="payments",
        null=True,
        blank=True,
    )
    payment_number = models.CharField(max_length=50)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    received_amount = models.DecimalField(max_digits=18, decimal_places=2)
    change_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0,
    )
    is_final_payment = models.BooleanField(default=False)
    till_session = models.ForeignKey(
        "finance.TillSession",
        on_delete=models.PROTECT,
        related_name="restaurant_payments",
        null=True,
        blank=True,
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_payments",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("branch", "payment_number"),
                name="unique_restaurant_payment_number",
            ),
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name="restaurant_payment_amount_positive",
            ),
            models.CheckConstraint(
                condition=Q(received_amount__gte=models.F("amount")),
                name="restaurant_payment_received_not_less",
            ),
        ]

    def __str__(self):
        return self.payment_number

    def delete(self, *args, **kwargs):
        raise ValidationError("Restaurant payments cannot be deleted.")


class RestaurantPaymentTender(BranchScopedModel):
    payment = models.ForeignKey(
        RestaurantPayment,
        on_delete=models.CASCADE,
        related_name="tenders",
    )
    payment_type = models.CharField(
        max_length=20,
        choices=PAYMENT_METHOD_CHOICES,
    )
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    cashbox = models.ForeignKey(
        "finance.CashBox",
        on_delete=models.PROTECT,
        related_name="restaurant_payment_tenders",
        null=True,
        blank=True,
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name="restaurant_payment_tender_amount_positive",
            ),
        ]


class OrderReturn(BranchScopedModel):
    objects = RetainedRecordManager()

    class RefundMethod(models.TextChoices):
        CASH = "cash", "Cash"
        CARD = "card", "Card"
        ORIGINAL = "original", "Original method"

    order = models.ForeignKey(
        RestaurantOrder,
        on_delete=models.PROTECT,
        related_name="returns",
    )
    till_session = models.ForeignKey(
        "finance.TillSession",
        on_delete=models.PROTECT,
        related_name="restaurant_returns",
        null=True,
        blank=True,
    )
    return_number = models.CharField(max_length=50, null=True, blank=True)
    refund_method = models.CharField(
        max_length=20,
        choices=RefundMethod.choices,
    )
    reason = models.CharField(
        max_length=500,
        validators=[validate_english_arabic_text],
    )
    note = models.CharField(
        max_length=500,
        blank=True,
        validators=[validate_english_arabic_text],
    )
    subtotal = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0,
    )
    service_charge = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0,
    )
    tax = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0,
    )
    total_amount = models.DecimalField(max_digits=18, decimal_places=2)
    cash_refund_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_order_returns",
        null=True,
        blank=True,
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_approved_order_returns",
        null=True,
        blank=True,
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    receipt_printed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_order_return_receipts",
        null=True,
        blank=True,
    )
    receipt_printed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=("branch", "return_number"),
                name="unique_restaurant_order_return_number",
            ),
            models.CheckConstraint(
                condition=Q(total_amount__gte=0),
                name="restaurant_order_return_amount_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(cash_refund_amount__gte=0),
                name="restaurant_order_return_cash_nonnegative",
            ),
        ]

    def __str__(self):
        return self.return_number or f"Return #{self.pk}"

    def delete(self, *args, **kwargs):
        raise ValidationError("Restaurant returns cannot be deleted.")


class OrderReturnItem(BranchScopedModel):
    objects = RetainedRecordManager()

    class Disposition(models.TextChoices):
        STOCK = "stock", "Return to stock"
        WASTE = "waste", "Waste"

    return_document = models.ForeignKey(
        OrderReturn,
        on_delete=models.PROTECT,
        related_name="lines",
    )
    order_item = models.ForeignKey(
        RestaurantOrderItem,
        on_delete=models.PROTECT,
        related_name="return_lines",
    )
    item_name = models.CharField(max_length=200)
    quantity = models.DecimalField(max_digits=18, decimal_places=2)
    unit_price = models.DecimalField(max_digits=18, decimal_places=2)
    disposition = models.CharField(
        max_length=20,
        choices=Disposition.choices,
    )
    restock = models.BooleanField(default=False)
    waste = models.BooleanField(default=False)
    unit_cost_snapshot = models.DecimalField(
        max_digits=22,
        decimal_places=6,
        null=True,
        blank=True,
    )
    total_cost_snapshot = models.DecimalField(
        max_digits=38,
        decimal_places=6,
        null=True,
        blank=True,
    )
    cost_source_incomplete = models.BooleanField(default=False)
    subtotal_amount = models.DecimalField(max_digits=18, decimal_places=2)
    discount_amount = models.DecimalField(max_digits=18, decimal_places=2)
    service_charge_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
    )
    tax_amount = models.DecimalField(max_digits=18, decimal_places=2)
    refund_amount = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        ordering = ("pk",)
        constraints = [
            models.UniqueConstraint(
                fields=("return_document", "order_item"),
                name="unique_order_item_per_restaurant_return",
            ),
            models.CheckConstraint(
                condition=Q(quantity__gt=0),
                name="restaurant_return_item_quantity_positive",
            ),
            models.CheckConstraint(
                condition=Q(unit_price__gte=0),
                name="restaurant_return_item_price_nonnegative",
            ),
            models.CheckConstraint(
                condition=(
                    Q(subtotal_amount__gte=0)
                    & Q(discount_amount__gte=0)
                    & Q(service_charge_amount__gte=0)
                    & Q(tax_amount__gte=0)
                    & Q(refund_amount__gte=0)
                ),
                name="restaurant_return_item_amounts_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(
                    refund_amount=(
                        models.F("subtotal_amount")
                        - models.F("discount_amount")
                        + models.F("service_charge_amount")
                        + models.F("tax_amount")
                    ),
                ),
                name="restaurant_return_item_amount_components_match",
            ),
        ]

    def __str__(self):
        return f"{self.item_name} x {self.quantity}"

    def delete(self, *args, **kwargs):
        raise ValidationError("Restaurant return lines cannot be deleted.")


class RestaurantPaymentReceiptPrint(BranchScopedModel):
    payment = models.ForeignKey(
        RestaurantPayment,
        on_delete=models.CASCADE,
        related_name="receipt_prints",
    )
    printed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="restaurant_payment_receipt_prints",
        null=True,
        blank=True,
    )
    printed_at = models.DateTimeField(auto_now_add=True)
    is_reprint = models.BooleanField(default=False)

    class Meta:
        ordering = ("printed_at", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("payment",),
                condition=Q(is_reprint=False),
                name="unique_initial_restaurant_payment_receipt",
            ),
        ]
