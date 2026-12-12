from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import SystemSetting
from finance.models import CashBox, CashMovement, EndOfDay, OpenOfDay, TillSession
from finance.services import CashService
from inventory.models import InventoryMovement
from parties.models import Party
from products.models import Category, Product
from purchases.models import PurchaseInvoice, PurchaseItem
from purchases.services import PurchasePostingService
from sales.models import SalesInvoice, SalesReturn, SalesVoidItem
from tenancy.context import reset_active_branch, set_active_branch
from tenancy.models import Branch, Company


DEMO_NAME_PREFIX = "DEMO - "
DEMO_CODE_PREFIX = "DEMO-"
DEMO_COMPANY_NAME = "TallyBox Demo"

DEMO_PRODUCTS = (
    ("DEMO-001", "Espresso", "Hot Drinks", Decimal("8.00"), Decimal("25.00"), Decimal("40")),
    ("DEMO-002", "Latte", "Hot Drinks", Decimal("12.00"), Decimal("35.00"), Decimal("30")),
    ("DEMO-003", "Bottled Water", "Cold Drinks", Decimal("4.00"), Decimal("12.00"), Decimal("50")),
    ("DEMO-004", "Croissant", "Bakery", Decimal("15.00"), Decimal("40.00"), Decimal("25")),
)


class Command(BaseCommand):
    help = "Create synthetic, repeatable café demo data in an empty database."

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm-demo",
            action="store_true",
            help="Confirm this database is reserved for synthetic demo data.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        if not options["confirm_demo"]:
            raise CommandError(
                "Pass --confirm-demo only for a database reserved for demo data."
            )

        self._ensure_demo_database()
        company, _ = Company.objects.get_or_create(
            slug="tallybox-demo",
            defaults={"name": DEMO_COMPANY_NAME},
        )
        if company.name != DEMO_COMPANY_NAME:
            raise CommandError(
                "The tallybox-demo company slug is already in use."
            )
        branch, _ = Branch.objects.get_or_create(
            company=company,
            code="DEMO",
            defaults={"name": "Demo Café"},
        )
        branch_token = set_active_branch(branch)
        try:
            self._seed_demo_data()
        finally:
            reset_active_branch(branch_token)

    def _seed_demo_data(self):
        SystemSetting.objects.get_or_create(
            company_name=DEMO_COMPANY_NAME,
            defaults={
                "brand_name": DEMO_COMPANY_NAME,
                "branch_name": "Demo Café",
                "branch_reference": "DEMO",
                "currency": "EGP",
            },
        )
        cashbox, _ = CashBox.objects.get_or_create(
            name=f"{DEMO_NAME_PREFIX}Main Cash"
        )
        customer, _ = Party.objects.get_or_create(
            party_type="CUSTOMER",
            name=f"{DEMO_NAME_PREFIX}Guest",
            defaults={"mobile": "01000000000"},
        )
        supplier, _ = Party.objects.get_or_create(
            party_type="SUPPLIER",
            name=f"{DEMO_NAME_PREFIX}Food Supplier",
            defaults={"mobile": "01000000001"},
        )

        products = self._create_products()
        self._create_opening_cash(cashbox)
        self._create_purchase(supplier, products)

        self.stdout.write(
            self.style.SUCCESS(
                "Synthetic café demo data is ready. Re-running this command "
                "does not duplicate demo records."
            )
        )

    def _ensure_demo_database(self):
        checks = (
            (
                SystemSetting.objects.exclude(
                    company_name=DEMO_COMPANY_NAME
                ).exists(),
                "non-demo system settings",
            ),
            (
                CashBox.objects.exclude(
                    name__startswith=DEMO_NAME_PREFIX
                ).exists(),
                "non-demo cash boxes",
            ),
            (
                Category.objects.exclude(
                    name_ar__startswith=DEMO_NAME_PREFIX
                ).exists(),
                "non-demo categories",
            ),
            (
                Product.objects.exclude(
                    product_code__startswith=DEMO_CODE_PREFIX
                ).exists(),
                "non-demo products",
            ),
            (
                Party.objects.exclude(
                    name__startswith=DEMO_NAME_PREFIX
                ).exists(),
                "non-demo customers or suppliers",
            ),
            (
                PurchaseInvoice.objects.exclude(
                    invoice_no__startswith=DEMO_CODE_PREFIX
                ).exists(),
                "non-demo purchase invoices",
            ),
            (
                SalesInvoice.objects.exclude(
                    invoice_no__startswith=DEMO_CODE_PREFIX
                ).exists(),
                "non-demo sales invoices",
            ),
            (
                InventoryMovement.objects.exclude(
                    reference_no__startswith=DEMO_CODE_PREFIX
                ).exists(),
                "non-demo inventory movements",
            ),
            (
                CashMovement.objects.exclude(
                    reference_no__startswith=DEMO_CODE_PREFIX
                ).exists(),
                "non-demo cash movements",
            ),
            (TillSession.objects.exists(), "till sessions"),
            (OpenOfDay.objects.exists(), "business-day openings"),
            (EndOfDay.objects.exists(), "business-day closings"),
            (SalesReturn.objects.exists(), "sales returns"),
            (SalesVoidItem.objects.exists(), "voided sales items"),
        )
        found = [label for exists, label in checks if exists]
        if found:
            raise CommandError(
                "Refusing to seed a database with existing operational data: "
                + ", ".join(found)
                + ". Use a separate empty demo database."
            )

    def _create_products(self):
        products = []
        for code, name, category_name, cost, price, quantity in DEMO_PRODUCTS:
            category, _ = Category.objects.get_or_create(
                name_ar=f"{DEMO_NAME_PREFIX}{category_name}"
            )
            product, _ = Product.objects.get_or_create(
                product_code=code,
                defaults={
                    "name": f"{DEMO_NAME_PREFIX}{name}",
                    "category": category,
                    "purchase_price": cost,
                    "selling_price": price,
                    "minimum_stock": Decimal("5"),
                },
            )
            products.append((product, quantity, cost))
        return products

    def _create_opening_cash(self, cashbox):
        if not CashMovement.objects.filter(
            reference_no="DEMO-OPENING"
        ).exists():
            CashService.receipt(
                cashbox=cashbox,
                amount=Decimal("5000.00"),
                reference_no="DEMO-OPENING",
                notes="Synthetic opening cash for the demo environment.",
            )

    def _create_purchase(self, supplier, products):
        invoice, _ = PurchaseInvoice.objects.get_or_create(
            invoice_no="DEMO-PUR-001",
            defaults={"supplier": supplier},
        )
        if not invoice.items.exists():
            invoice.invoice_total = sum(
                (quantity * cost for _, quantity, cost in products),
                Decimal("0.00"),
            )
            invoice.save(update_fields=("invoice_total",))
            for product, quantity, cost in products:
                PurchaseItem.objects.create(
                    invoice=invoice,
                    product=product,
                    qty=quantity,
                    unit_price=cost,
                    line_total=quantity * cost,
                )
        if not invoice.is_posted:
            PurchasePostingService.post_invoice(invoice.pk)

