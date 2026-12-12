from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from core.validators import validate_english_arabic_text
from .context import get_active_branch, has_active_branch_context


class TenantManager(models.Manager):
    def get_queryset(self):
        queryset = super().get_queryset()
        branch = get_active_branch()
        if not has_active_branch_context():
            return queryset
        if branch is None or not branch.is_active or not branch.company.is_active:
            return queryset.none()
        scope = getattr(self.model, "tenant_scope_field", None)
        if scope == "branch":
            return queryset.filter(branch_id=branch.pk)
        if scope == "company":
            return queryset.filter(company_id=branch.company_id)
        return queryset


class Company(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    name = models.CharField(
        max_length=200,
        validators=[validate_english_arabic_text],
    )
    slug = models.SlugField(max_length=200, unique=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("name", "pk")

    def __str__(self):
        return self.name


class Branch(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    company = models.ForeignKey(
        Company,
        on_delete=models.CASCADE,
        related_name="branches",
    )
    code = models.CharField(max_length=50)
    name = models.CharField(
        max_length=150,
        validators=[validate_english_arabic_text],
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("company__name", "name", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("company", "code"),
                name="unique_branch_code_per_company",
            ),
        ]

    def __str__(self):
        return f"{self.company} - {self.name}"


class BranchMembership(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="branch_memberships",
    )
    branch = models.ForeignKey(
        Branch,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    is_active = models.BooleanField(default=True)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("user", "branch"),
                name="unique_user_branch_membership",
            ),
            models.UniqueConstraint(
                fields=("user",),
                condition=Q(is_default=True),
                name="one_default_branch_per_user",
            ),
        ]

    def __str__(self):
        return f"{self.user} - {self.branch}"


class CompanyScopedModel(models.Model):
    tenant_scope_field = "company"

    company = models.ForeignKey(
        Company,
        on_delete=models.CASCADE,
        related_name="%(app_label)s_%(class)s_records",
    )
    objects = TenantManager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        branch = get_active_branch()
        if has_active_branch_context():
            if branch is None:
                raise ValidationError("A company context is required.")
            if self.company_id and self.company_id != branch.company_id:
                raise ValidationError(
                    "The record does not belong to the active company."
                )
            self.company = branch.company
        elif not self.company_id:
            companies = Company._base_manager.order_by("pk")
            if companies.count() != 1:
                raise ValidationError(
                    "Specify a company when no unique company context exists."
                )
            self.company = companies.get()
        for field in self._meta.concrete_fields:
            related_model = getattr(field, "related_model", None)
            if (
                related_model is None
                or field.name == "company"
                or not hasattr(related_model, "tenant_scope_field")
                or getattr(related_model, "tenant_scope_field") != "company"
            ):
                continue
            related_id = getattr(self, field.attname)
            if related_id is None:
                continue
            related_company_id = (
                related_model._base_manager
                .filter(pk=related_id)
                .values_list("company_id", flat=True)
                .first()
            )
            if related_company_id != self.company_id:
                raise ValidationError(
                    "Related records must belong to the same company."
                )
        return super().save(*args, **kwargs)


class BranchScopedModel(models.Model):
    tenant_scope_field = "branch"

    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        related_name="%(app_label)s_%(class)s_records",
    )
    objects = TenantManager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        branch = get_active_branch()
        if has_active_branch_context():
            if branch is None:
                raise ValidationError("A branch context is required.")
            if self.branch_id and self.branch_id != branch.pk:
                raise ValidationError(
                    "The record does not belong to the active branch."
                )
            self.branch = branch
        elif not self.branch_id:
            branches = Branch._base_manager.order_by("pk")
            if branches.count() != 1:
                raise ValidationError(
                    "Specify a branch when no unique branch context exists."
                )
            self.branch = branches.get()
        branch = (
            Branch._base_manager
            .select_related("company")
            .get(pk=self.branch_id)
        )
        for field in self._meta.concrete_fields:
            related_model = getattr(field, "related_model", None)
            if related_model is None or field.name == "branch":
                continue
            related_id = getattr(self, field.attname)
            if related_id is None:
                continue
            if hasattr(related_model, "tenant_scope_field"):
                scope = getattr(related_model, "tenant_scope_field")
                if scope == "branch":
                    related_scope_id = (
                        related_model._base_manager
                        .filter(pk=related_id)
                        .values_list("branch_id", flat=True)
                        .first()
                    )
                    if related_scope_id != branch.pk:
                        raise ValidationError(
                            "Related records must belong to the same branch."
                        )
                elif scope == "company":
                    related_scope_id = (
                        related_model._base_manager
                        .filter(pk=related_id)
                        .values_list("company_id", flat=True)
                        .first()
                    )
                    if related_scope_id != branch.company_id:
                        raise ValidationError(
                            "Related records must belong to the same company."
                        )
        return super().save(*args, **kwargs)
