from django.db import migrations


def seed_void_reasons(apps, schema_editor):
    VoidReason = apps.get_model("restaurant", "RestaurantVoidReason")
    ItemVoid = apps.get_model("restaurant", "RestaurantOrderItemVoid")
    OrderItem = apps.get_model("restaurant", "RestaurantOrderItem")
    reasons = (
        ("customer_changed_mind", "Customer changed mind", False, 10),
        ("wrong_item_entered", "Wrong item entered", False, 20),
        ("kitchen_error", "Kitchen error", False, 30),
        ("item_unavailable", "Item unavailable", False, 40),
        ("long_wait", "Long wait", False, 50),
        ("other", "Other", True, 60),
    )
    for code, name, requires_details, display_order in reasons:
        VoidReason.objects.update_or_create(
            code=code,
            defaults={
                "name": name,
                "requires_details": requires_details,
                "is_active": True,
                "display_order": display_order,
            },
        )
    ItemVoid.objects.filter(reason="guest_changed_mind").update(
        reason="customer_changed_mind",
    )
    OrderItem.objects.filter(void_reason="guest_changed_mind").update(
        void_reason="customer_changed_mind",
    )
    ItemVoid.objects.filter(
        sent_to_kitchen=True,
        kitchen_status="",
    ).update(kitchen_status="sent")


class Migration(migrations.Migration):
    dependencies = [
        ("restaurant", "0026_restaurantvoidreason_kitchenticket_is_void_ticket_and_more"),
    ]

    operations = [
        migrations.RunPython(seed_void_reasons, migrations.RunPython.noop),
    ]
