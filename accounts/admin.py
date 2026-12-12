from django.contrib import admin

from .models import (
    Role,
    Permission,
    RolePermission,
    UserRole,
)


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "code",
        "name_ar",
        "is_active",
        "created_at",
    )

    search_fields = (
        "code",
        "name_ar",
    )


@admin.register(Permission)
class PermissionAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "code",
        "name_ar",
        "module_name",
        "is_active",
        "created_at",
    )

    search_fields = (
        "code",
        "name_ar",
    )

    list_filter = (
        "module_name",
        "is_active",
    )


@admin.register(RolePermission)
class RolePermissionAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "role",
        "permission",
        "created_at",
    )

    list_filter = (
        "role",
    )


admin.site.register(UserRole)