from django.contrib import admin

from .models import Branch, BranchMembership, Company


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "is_active", "created_at")
    search_fields = ("name", "slug")
    list_filter = ("is_active",)


@admin.register(Branch)
class BranchAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "company", "is_active", "created_at")
    search_fields = ("name", "code", "company__name")
    list_filter = ("company", "is_active")


@admin.register(BranchMembership)
class BranchMembershipAdmin(admin.ModelAdmin):
    list_display = ("user", "branch", "is_active", "is_default", "created_at")
    search_fields = ("user__username", "branch__name", "branch__company__name")
    list_filter = ("branch__company", "branch", "is_active", "is_default")
