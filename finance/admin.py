from django.contrib import admin

from .models import (
    CashBox,
    CashMovement,
    EndOfDay,
    OpenOfDay,
    TillOperation,
    TillSession,
)


@admin.register(CashBox)
class CashBoxAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "name",
        "balance",
        "is_active",
    )


@admin.register(CashMovement)
class CashMovementAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "cashbox",
        "movement_type",
        "reference_no",
        "amount",
        "created_at",
    )

    list_filter = (
        "movement_type",
    )


@admin.register(TillSession)
class TillSessionAdmin(admin.ModelAdmin):

    list_display = (
        "business_date",
        "branch_name",
        "opened_by",
        "opened_at",
        "opening_amount",
        "status",
        "closing_amount",
        "variance",
    )
    list_filter = ("status", "business_date", "branch_name")
    search_fields = ("opened_by__username", "branch_name", "branch_reference")
    readonly_fields = (
        "opened_at",
        "closed_at",
        "expected_amount",
        "variance",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        if obj is not None and obj.status == "CLOSED":
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        if obj is not None and obj.status == "CLOSED":
            return tuple(field.name for field in obj._meta.concrete_fields)
        return super().get_readonly_fields(request, obj)


@admin.register(EndOfDay)
class EndOfDayAdmin(admin.ModelAdmin):
    list_display = ("business_date", "branch_name", "branch_reference", "closed_by", "closed_at")
    list_filter = ("business_date", "branch_name")
    readonly_fields = ("closed_at", "summary")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        if obj is not None:
            return tuple(field.name for field in obj._meta.concrete_fields)
        return super().get_readonly_fields(request, obj)


@admin.register(OpenOfDay)
class OpenOfDayAdmin(admin.ModelAdmin):
    list_display = ("business_date", "branch_name", "branch_reference", "opened_by", "opened_at")
    list_filter = ("business_date", "branch_name")
    readonly_fields = ("opened_at",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        if obj is not None and obj.status == "CLOSED":
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        if obj is not None and obj.status == "CLOSED":
            return tuple(field.name for field in obj._meta.concrete_fields)
        return super().get_readonly_fields(request, obj)


@admin.register(TillOperation)
class TillOperationAdmin(admin.ModelAdmin):

    list_display = (
        "till_session",
        "operation_type",
        "amount",
        "created_by",
        "created_at",
    )
    list_filter = ("operation_type", "created_at")
    readonly_fields = (
        "till_session",
        "operation_type",
        "amount",
        "notes",
        "created_by",
        "created_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False