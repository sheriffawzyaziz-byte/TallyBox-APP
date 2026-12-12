from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.validators import validate_english_arabic_text
from tenancy.models import BranchScopedModel, TenantManager


class ClosedStatusQuerySet(models.QuerySet):
    def update(self, **kwargs):
        if (
            self.model._meta.model_name == "tillsession"
            and "closing_report" in kwargs
        ):
            raise ValidationError(
                "Till closing reports can only be recorded during close."
            )
        with transaction.atomic(using=self.db):
            statuses = list(
                self.select_for_update().values_list("status", flat=True)
            )
            if "CLOSED" in statuses:
                raise ValidationError("Closed records cannot be modified.")
            return super().update(**kwargs)

    def delete(self):
        with transaction.atomic(using=self.db):
            statuses = list(
                self.select_for_update().values_list("status", flat=True)
            )
            if "CLOSED" in statuses:
                raise ValidationError("Closed records cannot be deleted.")
            return super().delete()

    def bulk_update(self, objs, fields, batch_size=None):
        if (
            self.model._meta.model_name == "tillsession"
            and "closing_report" in fields
        ):
            raise ValidationError(
                "Till closing reports can only be recorded during close."
            )
        objs = list(objs)
        object_ids = [obj.pk for obj in objs]
        if object_ids:
            with transaction.atomic(using=self.db):
                statuses = list(
                    self.model._base_manager.using(self.db)
                    .select_for_update()
                    .filter(pk__in=object_ids)
                    .values_list("status", flat=True)
                )
                if "CLOSED" in statuses:
                    raise ValidationError("Closed records cannot be modified.")
                return super().bulk_update(objs, fields, batch_size=batch_size)
        return super().bulk_update(objs, fields, batch_size=batch_size)


class ImmutableSnapshotQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("End-of-day snapshots cannot be modified.")

    def delete(self):
        raise ValidationError("End-of-day snapshots cannot be deleted.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValidationError("End-of-day snapshots cannot be modified.")


class ImmutableClosedRecordMixin:
    def save(self, *args, **kwargs):
        is_till_session = self._meta.model_name == "tillsession"
        if (
            is_till_session
            and self._state.adding
            and self.closing_report is not None
        ):
            raise ValidationError(
                "Till closing reports can only be recorded during close."
            )
        if self.pk:
            using = kwargs.get("using") or self._state.db or "default"
            with transaction.atomic(using=using):
                record = (
                    type(self)._base_manager.using(using)
                    .select_for_update()
                    .filter(pk=self.pk)
                    .values_list(
                        "status",
                        *(
                            ("closing_report",)
                            if is_till_session
                            else ()
                        ),
                    )
                    .first()
                )
                status = record[0] if record else None
                if status == "CLOSED":
                    raise ValidationError("Closed records cannot be modified.")
                if is_till_session:
                    stored_report = record[1] if record else None
                    if self.closing_report != stored_report:
                        update_fields = kwargs.get("update_fields")
                        if (
                            status != "OPEN"
                            or self.status != "CLOSED"
                            or stored_report is not None
                            or not isinstance(self.closing_report, dict)
                            or (
                                update_fields is not None
                                and not {"status", "closing_report"}.issubset(
                                    update_fields
                                )
                            )
                        ):
                            raise ValidationError(
                                "Till closing reports can only be recorded "
                                "during close."
                            )
                return super().save(*args, **kwargs)
        return super().save(*args, **kwargs)

    def delete(self, using=None, keep_parents=False):
        using = using or self._state.db or "default"
        with transaction.atomic(using=using):
            status = (
                type(self)._base_manager.using(using)
                .select_for_update()
                .filter(pk=self.pk)
                .values_list("status", flat=True)
                .first()
            )
            if status == "CLOSED":
                raise ValidationError("Closed records cannot be deleted.")
            return super().delete(using=using, keep_parents=keep_parents)


class ImmutableSnapshotMixin:
    def save(self, *args, **kwargs):
        if self.pk:
            using = kwargs.get("using") or self._state.db or "default"
            with transaction.atomic(using=using):
                exists = (
                    type(self)._base_manager.using(using)
                    .select_for_update()
                    .filter(pk=self.pk)
                    .exists()
                )
                if exists:
                    raise ValidationError("End-of-day snapshots are immutable.")
                return super().save(*args, **kwargs)
        return super().save(*args, **kwargs)

    def delete(self, using=None, keep_parents=False):
        using = using or self._state.db or "default"
        with transaction.atomic(using=using):
            exists = (
                type(self)._base_manager.using(using)
                .select_for_update()
                .filter(pk=self.pk)
                .exists()
            )
            if exists:
                raise ValidationError("End-of-day snapshots are immutable.")
            return super().delete(using=using, keep_parents=keep_parents)


class ClosedStatusManager(TenantManager.from_queryset(ClosedStatusQuerySet)):
    pass


class ImmutableSnapshotManager(
    TenantManager.from_queryset(ImmutableSnapshotQuerySet),
):
    pass


class CashBox(BranchScopedModel):

    name = models.CharField(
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
                fields=("branch", "name"),
                name="unique_cashbox_name_per_branch",
            ),
        ]

        verbose_name = "Cash box"

        verbose_name_plural = "Cash boxes"

    @property
    def balance(self):

        receipts = sum(

            CashMovement.objects.filter(
                cashbox=self,
                movement_type="RECEIPT"
            ).values_list(
                "amount",
                flat=True
            ),

            Decimal("0")
        )

        payments = sum(

            CashMovement.objects.filter(
                cashbox=self,
                movement_type="PAYMENT"
            ).values_list(
                "amount",
                flat=True
            ),

            Decimal("0")
        )

        return receipts - payments

    def __str__(self):
        return self.name


class TillSession(ImmutableClosedRecordMixin, BranchScopedModel):

    STATUS_CHOICES = (
        ("OPEN", "Open"),
        ("CLOSED", "Closed"),
    )

    cashbox = models.ForeignKey(
        CashBox,
        on_delete=models.PROTECT,
        related_name="till_sessions",
    )
    business_date = models.DateField(default=timezone.localdate)
    branch_name = models.CharField(max_length=150)
    branch_reference = models.CharField(max_length=50, blank=True)
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="opened_till_sessions",
        null=True,
        blank=True,
    )
    opened_at = models.DateTimeField(auto_now_add=True)
    opening_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0,
    )
    status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default="OPEN",
    )
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="closed_till_sessions",
        null=True,
        blank=True,
    )
    closed_at = models.DateTimeField(null=True, blank=True)
    closing_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        null=True,
        blank=True,
    )
    expected_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        null=True,
        blank=True,
    )
    variance = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        null=True,
        blank=True,
    )
    closing_report = models.JSONField(
        null=True,
        blank=True,
    )
    objects = ClosedStatusManager()

    class Meta:
        ordering = ("-opened_at", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=("opened_by",),
                condition=Q(status="OPEN"),
                name="one_open_till_per_user",
            ),
        ]

    def __str__(self):
        opened_by = self.opened_by or "Deleted user"
        return f"{self.branch_name} - {self.business_date} - {opened_by}"


class EndOfDay(ImmutableSnapshotMixin, BranchScopedModel):
    business_date = models.DateField()
    branch_name = models.CharField(max_length=150)
    branch_reference = models.CharField(max_length=50, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="closed_business_days",
        null=True,
        blank=True,
    )
    closed_at = models.DateTimeField(auto_now_add=True)
    summary = models.JSONField(default=dict)
    objects = ImmutableSnapshotManager()

    class Meta:
        ordering = ("-business_date", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=("branch_reference", "business_date"),
                name="one_end_of_day_per_branch_date",
            ),
        ]

    def __str__(self):
        return f"{self.branch_name} - {self.business_date}"


class OpenOfDay(ImmutableClosedRecordMixin, BranchScopedModel):
    STATUS_CHOICES = (
        ("READY", "Ready"),
        ("OPEN", "Open"),
        ("CLOSED", "Closed"),
        ("CANCELLED", "Cancelled"),
    )

    business_date = models.DateField(null=True, blank=True)
    status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default="OPEN",
    )
    branch_name = models.CharField(max_length=150)
    branch_reference = models.CharField(max_length=50, blank=True)
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="opened_business_days",
        null=True,
        blank=True,
    )
    opened_at = models.DateTimeField(auto_now_add=True)
    objects = ClosedStatusManager()

    class Meta:
        ordering = ("-business_date", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=("branch",),
                condition=Q(status__in=("READY", "OPEN")),
                name="one_active_business_day_per_branch",
            ),
        ]

    def __str__(self):
        return f"{self.branch_name} - {self.business_date}"


class TillOperation(BranchScopedModel):

    OPERATION_TYPES = (
        ("PAY_IN", "Pay-in"),
        ("PAY_OUT", "Pay-out"),
        ("CASH_DROP", "Cash drop"),
        ("DRAWER_OPEN", "Open cash drawer"),
    )

    till_session = models.ForeignKey(
        TillSession,
        on_delete=models.CASCADE,
        related_name="operations",
    )
    operation_type = models.CharField(
        max_length=20,
        choices=OPERATION_TYPES,
    )
    amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        null=True,
        blank=True,
    )
    notes = models.TextField(
        blank=True,
        validators=[validate_english_arabic_text],
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="till_operations",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-pk")

    def __str__(self):
        return f"{self.get_operation_type_display()} - {self.till_session_id}"


class CashMovement(BranchScopedModel):

    MOVEMENT_TYPES = (

        ("RECEIPT", "Receipt"),

        ("PAYMENT", "Payment"),
    )

    cashbox = models.ForeignKey(
        CashBox,
        on_delete=models.PROTECT
    )

    till_session = models.ForeignKey(
        TillSession,
        on_delete=models.SET_NULL,
        related_name="cash_movements",
        null=True,
        blank=True,
    )

    movement_type = models.CharField(
        max_length=20,
        choices=MOVEMENT_TYPES
    )

    reference_no = models.CharField(
        max_length=50,
        blank=True
    )

    amount = models.DecimalField(
        max_digits=18,
        decimal_places=2
    )

    notes = models.TextField(
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:

        verbose_name = "Cash movement"

        verbose_name_plural = "Cash movements"

    def __str__(self):

        return (
            f"{self.cashbox} - "
            f"{self.amount}"
        )