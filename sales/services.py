from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext

from core.models import PAYMENT_METHOD_CHOICES, SystemSetting
from finance.models import CashBox, EndOfDay, TillSession
from finance.services import CashService
from inventory.services import InventoryService
from inventory.models import InventoryMovement
from products.models import Product
from tenancy.context import active_branch_identity, get_active_branch
from restaurant.discounts import (
    ModifiedDiscountError,
    resolve_modified_discount,
    validate_discount_margin,
)
from restaurant.models import AuditLog

from .models import (
    SalesInvoice,
    SalesItem,
    SalesReturn,
    SalesReturnItem,
)


TWO_PLACES = Decimal("0.01")


def money(value):
    return Decimal(value).quantize(
        TWO_PLACES,
        rounding=ROUND_HALF_UP
    )


def calculate_invoice_totals(
    gross_total,
    discount_percent,
    charge_rate,
    is_charge_enabled,
    vat_rate,
    is_vat_enabled,
):
    discount_amount = money(
        gross_total * discount_percent / Decimal("100")
    )
    after_discount = gross_total - discount_amount
    charge_amount = (
        money(after_discount * charge_rate / Decimal("100"))
        if is_charge_enabled
        else Decimal("0.00")
    )
    taxable_amount = after_discount + charge_amount
    vat_amount = (
        money(taxable_amount * vat_rate / Decimal("100"))
        if is_vat_enabled
        else Decimal("0.00")
    )
    return {
        "discount_amount": discount_amount,
        "charge_amount": charge_amount,
        "taxable_amount": taxable_amount,
        "vat_amount": vat_amount,
        "net_total": taxable_amount + vat_amount,
    }


class InvoiceError(Exception):
    """Business rule violation. The message is safe to show the user."""


class SalesReturnError(Exception):
    """Business rule violation. The message is safe to show the user."""


def returnable_quantities(invoice_items):
    returned_quantities = dict(
        SalesReturnItem.objects
        .filter(sales_item__in=invoice_items)
        .values("sales_item_id")
        .annotate(total=Sum("qty"))
        .values_list("sales_item_id", "total")
    )
    return {
        item.id: item.qty - returned_quantities.get(item.id, Decimal("0"))
        for item in invoice_items
    }


class SalesInvoiceService:

    @staticmethod
    def next_invoice_no():
        last = (
            SalesInvoice.objects
            .filter(invoice_no__startswith="INV-")
            .order_by("-id")
            .first()
        )

        number = 0

        if last:
            try:
                number = int(
                    last.invoice_no.split("-")[1]
                )
            except (IndexError, ValueError):
                number = last.id

        return f"INV-{number + 1:04d}"

    @staticmethod
    @transaction.atomic
    def create_invoice(
        customer,
        lines,
        modified_discount=None,
        created_by=None,
        is_vat_enabled=None,
        payment_type="cash",
        payment_amount=None,
        received_amount=None,
        till_session=None,
    ):
        """
        lines = [{"product_id": 1, "qty": 2}, ...]
        Returns the saved SalesInvoice (not yet posted).
        Raises InvoiceError if any business rule fails.
        """

        branch = get_active_branch()
        company_id = getattr(branch, "company_id", None)
        settings = (
            SystemSetting.objects.filter(company_id=company_id).first()
            if company_id is not None
            else SystemSetting.objects.first()
        )
        _, branch_reference = active_branch_identity(
            settings.branch_name if settings else "Main Branch",
            settings.branch_reference if settings else "MAIN",
        )
        if branch_reference is None or EndOfDay.objects.filter(
            business_date=timezone.localdate(),
            branch_reference=branch_reference,
        ).exists():
            raise InvoiceError(
                "The business day is closed; new sales cannot be recorded."
            )

        if not lines:
            raise InvoiceError("Invoice has no items")

        minimum_margin = Decimal("0")
        vat_rate = Decimal("14")
        charge_rate = Decimal("0")
        is_charge_enabled = False

        if settings:
            minimum_margin = settings.minimum_profit_margin
            vat_rate = settings.vat_rate
            charge_rate = settings.charge_rate
            is_charge_enabled = settings.default_charge_enabled

            if is_vat_enabled is None:
                is_vat_enabled = settings.default_vat_enabled

        if is_vat_enabled is None:
            is_vat_enabled = True

        try:
            selected_discount = resolve_modified_discount(
                created_by,
                branch,
                modified_discount,
            )
        except ModifiedDiscountError as error:
            raise InvoiceError(str(error)) from error
        discount_percent = (
            selected_discount.percentage if selected_discount else Decimal("0")
        )

        gross_total = Decimal("0")
        prepared = []
        margin_lines = []

        for line in lines:

            qty = Decimal(str(line["qty"]))

            if qty <= 0:
                raise InvoiceError("Quantity must be greater than zero")

            product = (
                Product.objects
                .select_for_update()
                .get(id=line["product_id"])
            )

            if product.is_stock_item:
                raise InvoiceError(
                    gettext(
                        "Inventory ingredients cannot be sold through direct retail entry."
                    )
                )

            if not product.is_stock_item:
                raise InvoiceError(
                    f"Menu item cannot be sold through direct retail entry: {product.name}"
                )

            if not product.is_active:
                raise InvoiceError(
                    f"Product not active: {product.name}"
                )

            if product.stock_balance <= 0:
                raise InvoiceError(
                    f"Out of stock: {product.name}"
                )

            if qty > product.stock_balance:
                raise InvoiceError(
                    f"Quantity exceeds available stock: {product.name}"
                )

            unit_price = product.selling_price

            if unit_price > 0:
                margin = (
                    (unit_price - product.purchase_price)
                    / unit_price
                ) * Decimal("100")
            else:
                margin = Decimal("0")

            if margin < minimum_margin:
                raise InvoiceError(
                    "Margin below the permitted minimum: "
                    f"{product.name}"
                )

            line_total = money(qty * unit_price)
            gross_total += line_total
            margin_lines.append(
                (product.name, unit_price, product.purchase_price or Decimal("0"))
            )

            prepared.append(
                (product, qty, unit_price, line_total)
            )

        try:
            validate_discount_margin(
                margin_lines,
                discount_percent,
                minimum_margin,
            )
        except ModifiedDiscountError as error:
            raise InvoiceError(str(error)) from error

        totals = calculate_invoice_totals(
            gross_total,
            discount_percent,
            charge_rate,
            is_charge_enabled,
            vat_rate,
            is_vat_enabled,
        )
        net_total = totals["net_total"]

        payment_type = (payment_type or "cash").strip().lower()
        allowed_payment_methods = {
            method for method, _ in PAYMENT_METHOD_CHOICES
        }
        if settings:
            allowed_payment_methods &= set(settings.payment_methods or [])
        if payment_type not in allowed_payment_methods:
            raise InvoiceError("Invalid payment type")
        if (
            till_session is None
            or not isinstance(till_session, TillSession)
            or till_session.status != "OPEN"
            or till_session.branch_id != getattr(branch, "pk", None)
        ):
            raise InvoiceError("An open till session is required to create a sales invoice.")

        payment_amount = Decimal(str(payment_amount if payment_amount is not None else net_total))
        received_amount = Decimal(str(received_amount if received_amount is not None else payment_amount))

        if payment_type == "cash":
            if received_amount < net_total:
                raise InvoiceError("Cash received is less than the invoice total")
        else:
            received_amount = payment_amount or net_total

        change_amount = max(received_amount - net_total, Decimal("0"))
        payment_status = "paid" if received_amount >= net_total else "partial"

        invoice = SalesInvoice.objects.create(
            invoice_no=SalesInvoiceService.next_invoice_no(),
            customer=customer,
            till_session=till_session,
            invoice_total=gross_total,
            discount_percent=discount_percent,
            modified_discount=selected_discount,
            discount_name_snapshot=(
                selected_discount.name_en if selected_discount else ""
            ),
            discount_applied_by=created_by if selected_discount else None,
            discount_amount=totals["discount_amount"],
            is_vat_enabled=is_vat_enabled,
            vat_rate=vat_rate,
            is_charge_enabled=is_charge_enabled,
            charge_rate=charge_rate,
            charge_amount=totals["charge_amount"],
            vat_amount=totals["vat_amount"],
            net_total=net_total,
            payment_type=payment_type,
            payment_amount=payment_amount,
            received_amount=received_amount,
            change_amount=change_amount,
            payment_status=payment_status,
        )

        for product, qty, unit_price, line_total in prepared:
            SalesItem.objects.create(
                invoice=invoice,
                product=product,
                qty=qty,
                unit_price=unit_price,
                line_total=line_total,
            )

        if selected_discount:
            AuditLog.objects.create(
                branch=invoice.branch,
                actor=created_by,
                action="discount",
                entity_type="sales_invoice",
                entity_id=invoice.pk,
                object_type="sales_invoice",
                object_id=invoice.pk,
                reason="Modified discount applied",
                after={
                    "discount_percent": str(discount_percent),
                    "discount_amount": str(totals["discount_amount"]),
                },
                details={
                    "discount_name": selected_discount.name_en,
                    "modified_discount_id": selected_discount.pk,
                },
            )

        return invoice


class SalesPostingService:

    @staticmethod
    @transaction.atomic
    def post_invoice(
        invoice_id,
        till_session=None,
        record_cash_receipt=True,
        created_by=None,
    ):

        invoice = SalesInvoice.objects.get(
            id=invoice_id
        )
        if till_session is None:
            till_session = invoice.till_session
        if (
            till_session is None
            or not isinstance(till_session, TillSession)
            or till_session.status != "OPEN"
        ):
            raise ValueError("An open till session is required to post a sales invoice.")
        if till_session.branch_id != invoice.branch_id:
            raise ValueError("The posting till must belong to the invoice branch.")

        if invoice.is_posted:
            raise ValueError("This invoice has already been posted.")

        if invoice.is_cancelled:
            raise ValueError("A cancelled invoice cannot be posted.")
        if invoice.payment_status != "paid":
            raise ValueError("An unpaid invoice cannot be posted.")

        if till_session is not None:
            till_session = type(till_session).objects.select_for_update().get(
                pk=till_session.pk,
                status="OPEN",
            )

        restaurant_order = getattr(invoice, "restaurant_order", None)
        if restaurant_order is not None:
            from restaurant.services import RestaurantInventoryService

            RestaurantInventoryService.consume_order(
                restaurant_order,
                invoice.invoice_no,
                created_by=created_by,
            )
        else:
            for item in invoice.items.all():
                InventoryService.remove_stock(
                    product=item.product,
                    branch=invoice.branch,
                    qty=item.qty,
                    movement_type="SALE",
                    reference_no=invoice.invoice_no,
                    notes=f"Sales Invoice {invoice.invoice_no}",
                    created_by=created_by,
                )

        cashbox = (
            till_session.cashbox
            if till_session is not None
            else CashService.get_default_cashbox()
        )

        if invoice.payment_type == "cash" and record_cash_receipt:
            CashService.receipt(
                cashbox=cashbox,
                amount=invoice.net_total,
                reference_no=invoice.invoice_no,
                notes="Sales Invoice",
                till_session=till_session,
            )

        if till_session is not None:
            invoice.till_session = till_session

        invoice.is_posted = True

        invoice.save(
            update_fields=[
                "is_posted",
                "till_session",
            ]
        )

        return True


class SalesReturnService:

    @staticmethod
    def create_return(
        invoice_id,
        quantities,
        till_session=None,
        created_by=None,
        ip_address=None,
        reason="",
        dispositions=None,
    ):
        try:
            return SalesReturnService._create_return_atomic(
                invoice_id,
                quantities,
                till_session=till_session,
                created_by=created_by,
                ip_address=ip_address,
                reason=reason,
                dispositions=dispositions,
            )
        except SalesReturnError as error:
            from restaurant.services import RestaurantAuditService

            invoice = SalesInvoice.objects.select_related("branch").filter(
                pk=invoice_id,
            ).first()
            RestaurantAuditService.record(
                action="return_failed",
                entity_type="sales_invoice",
                entity_id=invoice_id,
                branch=invoice.branch if invoice else None,
                actor=created_by,
                reason=str(error),
                ip_address=ip_address,
                details={"error": str(error)},
            )
            raise

    @staticmethod
    @transaction.atomic
    def _create_return_atomic(
        invoice_id,
        quantities,
        till_session=None,
        created_by=None,
        ip_address=None,
        reason="",
        dispositions=None,
    ):
        if not isinstance(reason, str):
            raise SalesReturnError("A return reason is required.")
        reason = reason.strip()
        if not reason:
            raise SalesReturnError("A return reason is required.")

        try:
            invoice = (
                SalesInvoice.objects
                .select_for_update()
                .get(id=invoice_id)
            )
        except SalesInvoice.DoesNotExist as error:
            raise SalesReturnError("The sales invoice does not exist.") from error

        if getattr(invoice, "restaurant_order", None) is not None:
            raise SalesReturnError(
                "Use the restaurant order return workflow for this invoice."
            )
        if not invoice.is_posted:
            raise SalesReturnError("Items cannot be returned from an unposted invoice.")
        if invoice.invoice_total <= 0:
            raise SalesReturnError("The invoice total is invalid for a return.")
        setting = SystemSetting.objects.first()
        _, branch_reference = active_branch_identity(
            setting.branch_name if setting else "Main Branch",
            setting.branch_reference if setting else "MAIN",
        )
        if branch_reference is None:
            raise SalesReturnError("Select an active branch to record the return.")
        if EndOfDay.objects.filter(
            business_date=timezone.localdate(),
            branch_reference=branch_reference,
        ).exists():
            raise SalesReturnError(
                "The business day is closed; new returns cannot be recorded."
            )
        if setting and setting.limited_return_period:
            from datetime import timedelta

            period = setting.limited_return_period
            period_unit = setting.limited_return_period_unit
            if period_unit == "minutes":
                limit = timedelta(minutes=period)
            elif period_unit == "hours":
                limit = timedelta(hours=period)
            elif period_unit == "days":
                limit = timedelta(days=period)
            else:
                raise SalesReturnError("The return-period unit is invalid.")
            if timezone.now() > invoice.invoice_date + limit:
                raise SalesReturnError("The return period for this invoice has expired.")
        if till_session is not None:
            try:
                till_session = type(till_session).objects.select_for_update().get(
                    pk=till_session.pk,
                    status="OPEN",
                )
            except type(till_session).DoesNotExist as error:
                raise SalesReturnError("The till is closed; open a new till.") from error

        invoice_items = list(
            SalesItem.objects
            .filter(invoice=invoice)
            .select_related("product")
            .order_by("id")
        )
        available_quantities = returnable_quantities(invoice_items)
        previous_returns = {
            row["sales_item_id"]: row
            for row in SalesReturnItem.objects
            .filter(sales_item__in=invoice_items)
            .values("sales_item_id")
            .annotate(
                qty=Sum("qty"),
                amount=Sum("line_total"),
            )
        }
        selected_items = []
        for item in invoice_items:
            qty = quantities.get(item.id, Decimal("0"))
            if qty < 0 or qty > available_quantities[item.id]:
                raise SalesReturnError(
                    f"The return quantity for {item.product.name} "
                    "exceeds the available quantity."
                )
            if qty:
                disposition = (
                    dispositions.get(item.id)
                    if dispositions is not None
                    else None
                )
                if disposition not in ("restock", "discard"):
                    raise SalesReturnError(
                        f"Choose Restock or Discard for {item.product.name}.")
                selected_items.append((item, qty))

        if not selected_items:
            raise SalesReturnError("Select at least one item quantity to return.")

        cashbox = (
            till_session.cashbox
            if till_session is not None
            else CashBox.objects.select_for_update().first()
        )
        if cashbox is None:
            raise SalesReturnError("No cashbox is available to pay the return.")

        return_factor = invoice.net_total / invoice.invoice_total
        return_lines = []
        for item, qty in selected_items:
            if item.qty <= 0:
                raise SalesReturnError(
                    f"The quantity for {item.product.name} is invalid."
                )
            previous = previous_returns.get(item.id, {})
            previous_qty = previous.get("qty") or Decimal("0")
            previous_amount = previous.get("amount") or Decimal("0.00")
            cumulative_amount = money(
                item.line_total
                * (previous_qty + qty)
                / item.qty
                * return_factor
            )
            disposition = dispositions.get(item.id)
            sale_movement = (
                InventoryMovement.objects
                .filter(
                    branch=invoice.branch,
                    product=item.product,
                    movement_type="SALE",
                    reference_no=invoice.invoice_no,
                    unit_cost__isnull=False,
                )
                .order_by("-pk")
                .first()
            )
            unit_cost_snapshot = (
                sale_movement.unit_cost if sale_movement is not None else None
            )
            total_cost_snapshot = (
                (qty * unit_cost_snapshot).quantize(
                    Decimal("0.000001"),
                    rounding=ROUND_HALF_UP,
                )
                if unit_cost_snapshot is not None
                else None
            )
            return_lines.append(
                (
                    item,
                    qty,
                    cumulative_amount - previous_amount,
                    disposition,
                    unit_cost_snapshot,
                    total_cost_snapshot,
                    unit_cost_snapshot is None,
                )
            )
        total_amount = money(sum(
            (line[2] for line in return_lines),
            Decimal("0"),
        ))
        return_no = f"RET-{invoice.id:06d}-{invoice.returns.count() + 1:04d}"
        sales_return = SalesReturn.objects.create(
            return_no=return_no,
            reason=reason,
            invoice=invoice,
            till_session=till_session,
            created_by=created_by,
            total_amount=total_amount,
        )

        for (
            item,
            qty,
            line_total,
            disposition,
            unit_cost_snapshot,
            total_cost_snapshot,
            cost_source_incomplete,
        ) in return_lines:
            SalesReturnItem.objects.create(
                sales_return=sales_return,
                sales_item=item,
                qty=qty,
                line_total=line_total,
                disposition=disposition,
                unit_cost_snapshot=unit_cost_snapshot,
                total_cost_snapshot=total_cost_snapshot,
                cost_source_incomplete=cost_source_incomplete,
            )
            if disposition == "restock":
                InventoryService.add_stock(
                    product=item.product,
                    branch=invoice.branch,
                    qty=qty,
                    movement_type="RETURN",
                    reference_no=return_no,
                    notes=f"Sales return {return_no} for {invoice.invoice_no}",
                    created_by=created_by,
                    unit_cost=unit_cost_snapshot,
                )

        CashService.payment(
            cashbox=cashbox,
            amount=total_amount,
            reference_no=return_no,
            notes=f"Refund for sales invoice {invoice.invoice_no}",
            till_session=till_session,
        )
        from restaurant.services import RestaurantAuditService

        RestaurantAuditService.record(
            action="return",
            entity_type="sales_invoice",
            entity_id=invoice.pk,
            branch=invoice.branch,
            actor=created_by,
            ip_address=ip_address,
            details={
                "return_id": sales_return.pk,
                "return_number": sales_return.return_no,
                "reason": sales_return.reason,
                "total_amount": str(money(total_amount)),
                "lines": [
                    {
                        "sales_item_id": item.pk,
                        "quantity": str(quantity),
                        "amount": str(money(line_total)),
                    }
                    for item, quantity, line_total, *_rest in return_lines
                ],
            },
        )
        return sales_return