from django.contrib import admin

from .models import Party


@admin.register(Party)
class PartyAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "name",
        "party_type",
        "mobile",
        "is_active",
    )

    search_fields = (
        "name",
        "mobile",
    )

    list_filter = (
        "party_type",
        "is_active",
    )