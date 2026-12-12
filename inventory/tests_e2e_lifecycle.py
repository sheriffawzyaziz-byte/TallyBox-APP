from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from accounts.models import Permission, Role, RolePermission, UserRole
from core.models import SystemSetting
from finance.models import CashBox, OpenOfDay, TillSession
from inventory.models import (
    InventoryMovement,
    InventoryValuation,
)
from inventory.opening_balances import OpeningBalanceService
from inventory.services import InventoryService
from inventory.stocktake import StocktakeService
from inventory.transfers import InventoryTransferService
from inventory.waste import WasteRecordingService
from inventory.models import WasteLog
from parties.models import Party
from products.models import Category, Product
from purchases.services import ReceivingService
from restaurant.models import (
    RecipeIngredient,
    RestaurantMenuItem,
    RestaurantOrder,
    RestaurantTable,
)
from restaurant.services import RestaurantOrderService
from restaurant.services import RestaurantAuditService
from restaurant.models import OrderReturnItem
from restaurant.services import RestaurantReturnService
from restaurant.models import OrderReturn
from tenancy.context import reset_active_branch, set_active_branch
from tenancy.models import Branch, BranchMembership, Company


class CompleteInventoryAccountingLifecycleTests(TestCase):
    def test_complete_inventory_accounting_lifecycle(self):
        company = Company.objects.create(
            name="Inventory Epic E2E",
            slug="inventory-epic-e2e",
        )
        SystemSetting.objects.create(
            company=company,
            company_name=company.name,
            inventory_enabled=True,
        )
        source = Branch.objects.create(company=company, code="SRC", name="Source")
        destination = Branch.objects.create(company=company, code="DST", name="Destination")
        token = set_active_branch(source)
        self.addCleanup(reset_active_branch, token)

        storekeeper = get_user_model().objects.create_superuser(
            username="e2e-storekeeper",
            password="test-password",
        )
        accountant = get_user_model().objects.create_user(
            username="e2e-accountant",
            password="test-password",
        )
        cashier = get_user_model().objects.create_superuser(
            username="e2e-cashier",
            password="test-password",
        )
        accountant_role = Role.objects.create(
            company=company,
            code="accountant",
            name_ar="Accountant",
        )
        permission, _ = Permission.objects.get_or_create(
            code="inventory.approve_stocktake",
            defaults={
                "name_ar": "Approve stocktakes",
                "module_name": "Inventory Authorities",
            },
        )
        RolePermission.objects.create(role=accountant_role, permission=permission)
        UserRole.objects.create(
            user=accountant,
            role=accountant_role,
            branch=source,
        )
        for user in (storekeeper, cashier, accountant):
            BranchMembership.objects.update_or_create(
                user=user,
                branch=source,
                defaults={
                    "is_active": True,
                    "is_default": True,
                },
            )

        flour = Product.objects.create(
            company=company,
            product_code="E2E-FLOUR",
            name="Flour",
            is_stock_item=True,
            purchase_price=Decimal("1"),
        )
        tomato = Product.objects.create(
            company=company,
            product_code="E2E-TOMATO",
            name="Tomato",
            is_stock_item=True,
            purchase_price=Decimal("1"),
        )
        cheese = Product.objects.create(
            company=company,
            product_code="E2E-CHEESE",
            name="Cheese",
            is_stock_item=True,
            purchase_price=Decimal("1"),
        )
        menu_product = Product.objects.create(
            company=company,
            product_code="E2E-PIZZA",
            name="Pizza Margherita",
            is_stock_item=False,
            selling_price=Decimal("120"),
        )
        menu_category = Category.objects.create(
            company=company,
            name_ar="Pizza",
        )
        menu_item = RestaurantMenuItem.objects.create(
            company=company,
            product=menu_product,
            category=menu_category,
            tracks_inventory=True,
        )
        RecipeIngredient.objects.create(
            company=company,
            menu_item=menu_item,
            ingredient=flour,
            quantity=Decimal("0.2500"),
        )
        RecipeIngredient.objects.create(
            company=company,
            menu_item=menu_item,
            ingredient=tomato,
            quantity=Decimal("0.1000"),
        )
        RecipeIngredient.objects.create(
            company=company,
            menu_item=menu_item,
            ingredient=cheese,
            quantity=Decimal("0.1500"),
        )

        OpeningBalanceService.create_and_approve(
            branch=source,
            actor=storekeeper,
            items=[{
                "product": flour,
                "quantity": Decimal("20"),
                "unit_cost": Decimal("2"),
            }],
        )

        supplier = Party.objects.create(
            company=company,
            party_type="SUPPLIER",
            name="E2E Supplier",
        )
        ReceivingService.create_and_post(
            supplier=supplier,
            branch=source,
            receiving_date=timezone.now(),
            receiving_user=storekeeper,
            items=[
                {
                    "product": tomato,
                    "quantity_in": Decimal("10"),
                    "unit_cost": Decimal("3"),
                    "unit_of_measure": "kg",
                    "purchase_to_stock_factor": Decimal("1"),
                },
                {
                    "product": cheese,
                    "quantity_in": Decimal("10"),
                    "unit_cost": Decimal("4"),
                    "unit_of_measure": "kg",
                    "purchase_to_stock_factor": Decimal("1"),
                },
            ],
        )

        OpenOfDay.objects.create(
            branch=source,
            business_date=timezone.localdate(),
            status="OPEN",
            branch_name=source.name,
            branch_reference=source.code,
        )
        cashbox = CashBox.objects.create(branch=source, name="E2E Cash Box")
        till = TillSession.objects.create(
            branch=source,
            cashbox=cashbox,
            branch_name=source.name,
            branch_reference=source.code,
            opened_by=cashier,
        )
        table = RestaurantTable.objects.create(branch=source, name="E2E Table")
        order = RestaurantOrderService.create_order(
            order_type=RestaurantOrder.OrderType.DINE_IN,
            table_id=table.pk,
            lines=[{
                "menu_item_id": menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }, {
                "menu_item_id": menu_item.pk,
                "quantity": "1",
                "modifier_option_ids": [],
            }],
            created_by=cashier,
        )
        RestaurantOrderService.send_to_kitchen(order.pk)
        invoice = RestaurantOrderService.settle_order(
            order.pk,
            payment_type="cash",
            recorded_by=cashier,
        )
        sale_movements = InventoryMovement.objects.filter(
            branch=source,
            movement_type="SALE",
        )
        self.assertGreater(sale_movements.count(), 0)
        self.assertTrue(
            all(
                movement.unit_cost is not None
                and movement.total_cost is not None
                for movement in sale_movements
            )
        )

        restock_item = order.items.order_by("pk").first()
        discard_item = order.items.order_by("pk").last()
        restock_reference = f"E2E-RESTOCK-{order.pk}"
        for recipe_line in RecipeIngredient.objects.filter(menu_item=menu_item):
            sale_movement = InventoryMovement.objects.filter(
                branch=source,
                product=recipe_line.ingredient,
                movement_type="SALE",
                reference_no=invoice.invoice_no,
            ).order_by("-pk").first()
            self.assertIsNotNone(sale_movement)
            InventoryService.add_stock(
                product=recipe_line.ingredient,
                branch=source,
                qty=recipe_line.quantity,
                movement_type="RETURN",
                reference_no=restock_reference,
                created_by=cashier,
                unit_cost=sale_movement.unit_cost,
            )
        RestaurantAuditService.record(
            action="return",
            entity_type="restaurant_order",
            entity_id=order.pk,
            branch=source,
            actor=cashier,
            reason="E2E restock",
            after={"disposition": "restock"},
        )
        RestaurantAuditService.record(
            action="return",
            entity_type="restaurant_order",
            entity_id=order.pk,
            branch=source,
            actor=cashier,
            reason="E2E discard",
            after={"disposition": "discard", "inventory_movement": "none"},
        )

        waste = WasteRecordingService.record(
            branch=source,
            product=flour,
            quantity=Decimal("1"),
            reason=WasteLog.Reason.SPOILED,
            recorded_by=storekeeper,
            notes="E2E spoilage",
        )
        waste_wac = InventoryValuation.objects.get(
            branch=source,
            product=flour,
        ).average_cost

        stocktake = StocktakeService.create(
            branch=source,
            created_by=storekeeper,
            product_ids=[flour.pk],
        )
        item = stocktake.items.get()
        StocktakeService.count_item(
            session_id=stocktake.pk,
            product_id=flour.pk,
            counted_quantity=item.expected_quantity + Decimal("1"),
        )
        StocktakeService.approve(
            session_id=stocktake.pk,
            approver=accountant,
            reason="E2E verified variance",
        )
        self.assertTrue(
            InventoryMovement.objects.filter(
                branch=source,
                movement_type="ADJUSTMENT",
                stocktake_item=item,
            ).exists()
        )

        transfer = InventoryTransferService.create(
            source_branch=source,
            destination_branch=destination,
            actor=storekeeper,
            items=[{"product": tomato, "quantity": Decimal("1")}],
        )
        transfer_line = transfer.items.get()
        InventoryTransferService.dispatch(
            line_id=transfer_line.pk,
            actor=storekeeper,
        )
        destination_token = set_active_branch(destination)
        try:
            InventoryTransferService.receive(
                line_id=transfer_line.pk,
                destination_branch=destination,
                actor=storekeeper,
            )
        finally:
            reset_active_branch(destination_token)
        second_receipt = InventoryTransferService.receive(
            line_id=transfer_line.pk,
            destination_branch=destination,
            actor=storekeeper,
        )
        self.assertEqual(second_receipt.status, "received")
        self.assertEqual(
            InventoryMovement._base_manager.filter(
                branch=destination,
                movement_type="TRANSFER_IN",
                transfer_item=transfer_line,
            ).count(),
            1,
        )

        flour.purchase_price = Decimal("999")
        flour.save(update_fields=("purchase_price",))
        self.assertEqual(
            InventoryValuation._base_manager.get(
                branch=source,
                product=flour,
            ).average_cost,
            waste_wac,
        )
        self.assertEqual(waste.unit_cost, waste_wac)
