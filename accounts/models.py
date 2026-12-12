import hashlib
import hmac

from django.conf import settings
from django.db import models

from core.validators import validate_english_arabic_text
from tenancy.models import BranchScopedModel, CompanyScopedModel


class Role(CompanyScopedModel):

    code = models.CharField(
        max_length=50
    )

    name_ar = models.CharField(
        max_length=100,
        validators=[validate_english_arabic_text],
    )

    is_active = models.BooleanField(
        default=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("company", "code"),
                name="unique_role_code_per_company",
            ),
        ]

        verbose_name = "Role"

        verbose_name_plural = "Roles"

    def __str__(self):
        return self.name_ar

    @property
    def display_name_en(self):
        known_names = {
            "casher": "Cashier",
            "cashier": "Cashier",
            "owner": "Owner",
            "admin": "Admin",
            "accountant": "Accountant",
            "manager": "Manager",
        }
        return known_names.get(
            self.code,
            self.code.replace("_", " ").replace("-", " ").title(),
        )


class Permission(models.Model):

    code = models.CharField(
        max_length=100,
        unique=True
    )

    name_ar = models.CharField(
        max_length=200
    )

    module_name = models.CharField(
        max_length=100
    )

    is_active = models.BooleanField(
        default=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:

        verbose_name = "Authority"

        verbose_name_plural = "Authorities"

    def __str__(self):
        return self.name_ar


class RolePermission(models.Model):

    role = models.ForeignKey(
        Role,
        on_delete=models.CASCADE
    )

    permission = models.ForeignKey(
        Permission,
        on_delete=models.CASCADE
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:

        verbose_name = "Role authority"

        verbose_name_plural = "Role authorities"

        unique_together = (
            "role",
            "permission"
        )

    def __str__(self):
        return (
            f"{self.role} - "
            f"{self.permission}"
        )


class UserRole(BranchScopedModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="role_assignments",
    )

    role = models.ForeignKey(
        Role,
        on_delete=models.CASCADE,
        related_name="user_assignments",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        verbose_name = "User role"
        verbose_name_plural = "User roles"
        constraints = [
            models.UniqueConstraint(
                fields=("user", "role", "branch"),
                name="unique_user_role_assignment",
            ),
        ]

    def __str__(self):
        return f"{self.user} - {self.role}"


class CashierLoginPIN(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="cashier_login_pin",
    )
    pin_hash = models.CharField(max_length=128)
    pin_lookup_hash = models.CharField(
        max_length=64,
        unique=True,
        null=True,
        blank=True,
        editable=False,
    )
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="cashier_login_pins_updated",
        null=True,
        blank=True,
    )
    updated_at = models.DateTimeField(auto_now=True)

    def set_pin(self, pin):
        from django.contrib.auth.hashers import make_password

        self.pin_hash = make_password(pin)
        self.pin_lookup_hash = self.lookup_hash_for(pin)

    @staticmethod
    def lookup_hash_for(pin, secret_key=None):
        secret_key = settings.SECRET_KEY if secret_key is None else secret_key
        message = f"tallybox:cashier-login-pin:v1:{pin}".encode()
        return hmac.new(
            str(secret_key).encode(),
            message,
            hashlib.sha256,
        ).hexdigest()

    def check_pin(self, pin):
        from django.contrib.auth.hashers import check_password

        return check_password(pin, self.pin_hash)