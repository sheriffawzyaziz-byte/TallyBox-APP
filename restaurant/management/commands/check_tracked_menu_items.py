from django.core.management.base import BaseCommand

from restaurant.models import RestaurantMenuItem


class Command(BaseCommand):
    help = "List tracked menu items that do not have a recipe."

    def handle(self, *args, **options):
        items = (
            RestaurantMenuItem.objects
            .filter(
                tracks_inventory=True,
                recipe_ingredients__isnull=True,
            )
            .select_related("product")
            .order_by("pk")
        )
        count = 0
        for item in items:
            self.stdout.write(
                f"{item.pk}\t{item.product.product_code}\t{item.product.name}"
            )
            count += 1
        if count:
            self.stdout.write(
                f"Found {count} tracked menu item(s) without a recipe."
            )
        else:
            self.stdout.write("No tracked menu items without a recipe.")
