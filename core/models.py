from django.db import models
from django.core.validators import MaxValueValidator, MinValueValidator

from core.validators import validate_english_arabic_text
from tenancy.models import CompanyScopedModel


PAYMENT_METHOD_CHOICES = (
    ("cash", "Cash"),
    ("card", "Card"),
    ("transfer", "Bank transfer"),
    ("installment", "Installment"),
)

RETURN_PERIOD_UNITS = (
    ("minutes", "Minutes"),
    ("hours", "Hours"),
    ("days", "Days"),
)


def default_payment_methods():
    return [method for method, _ in PAYMENT_METHOD_CHOICES]


class SystemSetting(CompanyScopedModel):
    brand_name = models.CharField(
        max_length=100,
        default="TallyBox",
        validators=[validate_english_arabic_text],
    )

    company_name = models.CharField(
        max_length=200,
        validators=[validate_english_arabic_text],
    )

    address = models.TextField(
        blank=True,
        validators=[validate_english_arabic_text],
    )

    phone = models.CharField(
        max_length=50,
        blank=True
    )

    branch_name = models.CharField(
        max_length=150,
        default="Main Branch",
        validators=[validate_english_arabic_text],
    )

    branch_reference = models.CharField(
        max_length=50,
        default="MAIN",
    )

    currency = models.CharField(
        max_length=20,
        default="EGP"
    )

    vat_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=14
    )

    charge_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
    )

    cashier_max_discount = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=5
    )

    manager_max_discount = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=15
    )

    minimum_profit_margin = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=10
    )

    default_vat_enabled = models.BooleanField(
        default=True
    )

    default_charge_enabled = models.BooleanField(default=False)

    DEFAULT_LANGUAGES = (("en", "English"),)
    PRINT_LANGUAGES = (
        ("en", "English"),
        ("ar", "Arabic"),
    )

    default_language = models.CharField(
        max_length=10,
        choices=DEFAULT_LANGUAGES,
        default="en"
    )

    payment_methods = models.JSONField(
        default=default_payment_methods,
    )

    print_language = models.CharField(
        max_length=10,
        choices=PRINT_LANGUAGES,
        default="en",
    )

    receipt_header = models.TextField(
        blank=True,
        validators=[validate_english_arabic_text],
    )
    receipt_footer = models.TextField(
        blank=True,
        validators=[validate_english_arabic_text],
    )
    invoice_title = models.CharField(
        max_length=200,
        blank=True,
        validators=[validate_english_arabic_text],
    )
    logo = models.ImageField(upload_to="company/", blank=True)

    inactive_users_logout_minutes = models.PositiveIntegerField(default=0)
    limited_return_period = models.PositiveIntegerField(default=0)
    limited_return_period_unit = models.CharField(
        max_length=10,
        choices=RETURN_PERIOD_UNITS,
        default="days",
    )
    return_window_minutes = models.PositiveSmallIntegerField(
        default=60,
        validators=(MinValueValidator(1), MaxValueValidator(1440)),
    )

    auto_end_of_day = models.BooleanField(default=False)
    auto_end_of_day_time = models.TimeField(null=True, blank=True)
    inventory_enabled = models.BooleanField(default=False)
    inventory_block_negative_stock = models.BooleanField(
        default=True,
        help_text="Deprecated: stock-out operations always reject negative balances.",
    )
    enable_self_ordering = models.BooleanField(default=False)
    digital_menu_draft_config = models.JSONField(null=True, blank=True)
    digital_menu_published_config = models.JSONField(null=True, blank=True)

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:

        verbose_name = "System settings"

        verbose_name_plural = "System settings"

    def __str__(self):

        return self.company_name