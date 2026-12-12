import json
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.messages import SUCCESS
from django.contrib.messages.storage.cookie import CookieStorage
from django.core.exceptions import ValidationError
from django.urls import Resolver404, resolve
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Permission, Role, RolePermission, UserRole
from core.models import SystemSetting
from finance.models import (
    CashBox,
    EndOfDay,
    OpenOfDay,
    TillOperation,
    TillSession,
)
from finance.services import (
    EndOfDayError,
    EndOfDayService,
    close_till_session,
    open_till,
    next_business_date,
    transfer_restaurant_order,
    till_report_data,
    till_session_totals,
)
from restaurant.models import AuditLog, OrderReturn, RestaurantOrder
from parties.models import Party
from products.models import Category, MajorCategory, Product
from reports.services import payments_summary, sales_summary
from restaurant.models import RestaurantPayment
from sales.models import SalesInvoice, SalesReturn, SalesVoidItem
from tenancy.models import Branch, Company
from tenancy.context import reset_active_branch, set_active_branch


class TillAuthorizationAndLeakageTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Cashier Cycle Co",
            slug="cashier-cycle-co",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="MAIN",
            name="Main Branch",
        )
        branch_context = set_active_branch(self.branch)
        self.addCleanup(reset_active_branch, branch_context)
        self.cashbox = CashBox.objects.create(
            branch=self.branch,
            name="Main cash box",
        )
        SystemSetting.objects.create(
            company=self.company,
            company_name=self.company.name,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            payment_methods=["cash"],
        )
        OpenOfDay.objects.create(
            branch=self.branch,
            business_date=timezone.localdate(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
        )

    def _create_user(self, username, permission_codes):
        user = get_user_model().objects.create_user(
            username=username,
            password="test-password",
        )
        role = Role.objects.create(
            company=self.company,
            code=username,
            name_ar=username,
        )
        for code in permission_codes:
            permission, _ = Permission.objects.get_or_create(
                code=code,
                defaults={
                    "name_ar": code,
                    "module_name": "POS Authorities",
                },
            )
            RolePermission.objects.create(
                role=role,
                permission=permission,
            )
        UserRole.objects.create(
            user=user,
            role=role,
            branch=self.branch,
        )
        return user

    def _create_till(
        self,
        user,
        *,
        status="OPEN",
        closing_amount=None,
        expected_amount=None,
        variance=None,
    ):
        is_closed = status == "CLOSED"
        return TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=timezone.localdate(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=user,
            opening_amount=Decimal("321.00"),
            status=status,
            closing_amount=(
                closing_amount if closing_amount is not None
                else Decimal("320.00") if is_closed else None
            ),
            expected_amount=(
                expected_amount if expected_amount is not None
                else Decimal("323.00") if is_closed else None
            ),
            variance=(
                variance if variance is not None
                else Decimal("-3.00") if is_closed else None
            ),
            closed_by=user if is_closed else None,
            closed_at=timezone.now() if is_closed else None,
        )

    def _create_order(self, till, user, *, status=RestaurantOrder.Status.READY):
        return RestaurantOrder.objects.create(
            branch=self.branch,
            order_number=f"TEST-{get_user_model().objects.count()}-{till.pk}",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            status=status,
            financial_status=RestaurantOrder.FinancialStatus.OPEN,
            till_session=till,
            created_by=user,
        )

    def test_open_permission_controls_pos_link_and_till_open_action(self):
        cashier = self._create_user(
            "cashier-without-open",
            ("pos.access", "restaurant.manage_orders"),
        )
        self.client.force_login(cashier)

        pos_response = self.client.get(reverse("restaurant:pos"))
        self.assertEqual(pos_response.status_code, 200)
        self.assertContains(pos_response, "No open till.")
        self.assertNotContains(pos_response, "pos-open-till-button")
        self.assertNotContains(
            self.client.get(reverse("till_management")),
            'name="action" value="open"',
        )

        denied_response = self.client.post(
            reverse("till_management"),
            {"action": "open", "opening_amount": "100.00"},
        )
        self.assertEqual(denied_response.status_code, 403)
        self.assertFalse(TillSession.objects.filter(opened_by=cashier).exists())
        self.assertTrue(
            AuditLog.objects.filter(
                action="PERMISSION_DENIED",
                actor=cashier,
            ).exists(),
        )

        authorized_cashier = self._create_user(
            "cashier-with-open",
            (
                "pos.access",
                "restaurant.manage_orders",
                "pos.open_till",
            ),
        )
        self.client.force_login(authorized_cashier)
        authorized_pos = self.client.get(reverse("restaurant:pos"))
        self.assertContains(authorized_pos, "pos-open-till-button")
        self.assertContains(authorized_pos, reverse("till_management"))

        opened_response = self.client.post(
            reverse("till_management"),
            {"action": "open", "opening_amount": "100.00"},
        )
        self.assertEqual(opened_response.status_code, 302)
        till = TillSession.objects.get(opened_by=authorized_cashier)
        self.assertEqual(till.branch, self.branch)
        self.assertEqual(till.opening_amount, Decimal("100.00"))
        self.assertTrue(
            AuditLog.objects.filter(
                action="TILL_OPENED",
                entity_id=till.pk,
                actor=authorized_cashier,
                branch=self.branch,
            ).exists()
        )

    def test_close_permission_is_checked_on_the_backend(self):
        cashier = self._create_user(
            "cashier-without-close",
            ("pos.access",),
        )
        till = self._create_till(cashier)
        customer = Party.objects.create(
            company=self.company,
            party_type="CUSTOMER",
            name="Open till no-leak customer",
        )
        SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no="OPEN-TILL-NO-LEAK-CASH-SALE",
            customer=customer,
            till_session=till,
            invoice_total=Decimal("73.41"),
            net_total=Decimal("73.41"),
            payment_type="cash",
            is_posted=True,
        )
        self.client.force_login(cashier)

        response = self.client.post(
            reverse("till_management"),
            {"action": "close", "closing_amount": "321.00"},
        )

        self.assertEqual(response.status_code, 403)
        till.refresh_from_db()
        self.assertEqual(till.status, "OPEN")
        self.assertTrue(
            AuditLog.objects.filter(
                action="PERMISSION_DENIED",
                actor=cashier,
            ).exists(),
        )

    def test_invalid_close_amounts_are_rejected_without_processing_close(self):
        cashier = self._create_user(
            "invalid-close-cashier",
            ("pos.access", "pos.close_till"),
        )
        till = self._create_till(cashier)
        self.client.force_login(cashier)
        expected_error = "Enter a valid, non-negative cash amount."

        for closing_amount in ("-1", "not-a-number"):
            with self.subTest(closing_amount=closing_amount):
                response = self.client.post(
                    reverse("till_management"),
                    {
                        "action": "close",
                        "closing_amount": closing_amount,
                    },
                )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.context["close_form"].errors["closing_amount"],
                    [expected_error],
                )
                self.assertContains(response, expected_error)
                self.assertContains(
                    response,
                    'onsubmit="return confirm(\'Close this till?\')"',
                )
                self.assertNotContains(
                    response,
                    'onclick="return confirm',
                )
                self.assertContains(response, 'min="0"')
                self.assertContains(response, 'step="0.01"')
                self.assertNotContains(response, "Expected cash")
                self.assertNotContains(response, "Variance")
                self.assertNotContains(response, "321.00")
                self.assertNotContains(
                    response,
                    reverse("till_receipt", args=(till.pk,)),
                )

                till.refresh_from_db()
                self.assertEqual(till.status, "OPEN")
                self.assertIsNone(till.closed_at)
                self.assertIsNone(till.closing_amount)
                self.assertIsNone(till.expected_amount)
                self.assertIsNone(till.variance)
                self.assertIsNone(till.closing_report)
                self.assertFalse(
                    AuditLog.objects.filter(
                        action="TILL_CLOSED",
                        entity_id=till.pk,
                    ).exists(),
                )

    def test_close_service_rejects_invalid_amounts_without_mutation(self):
        cashier = self._create_user(
            "invalid-close-service-cashier",
            ("pos.access", "pos.close_till"),
        )
        till = self._create_till(cashier)

        for closing_amount in (Decimal("-0.01"), "not-a-number"):
            with self.subTest(closing_amount=closing_amount):
                with self.assertRaisesMessage(
                    EndOfDayError,
                    "Enter a valid, non-negative cash amount.",
                ):
                    close_till_session(
                        till_session_id=till.pk,
                        cashier=cashier,
                        closing_amount=closing_amount,
                    )

                till.refresh_from_db()
                self.assertEqual(till.status, "OPEN")
                self.assertIsNone(till.closed_at)
                self.assertIsNone(till.closing_amount)
                self.assertIsNone(till.expected_amount)
                self.assertIsNone(till.variance)
                self.assertIsNone(till.closing_report)
                self.assertFalse(
                    AuditLog.objects.filter(
                        action="TILL_CLOSED",
                        entity_id=till.pk,
                    ).exists(),
                )

    def test_closed_record_reopen_routes_are_removed(self):
        for path in (
            "/finance/till/1/reopen/",
            "/pos/end-of-day/1/reopen/",
        ):
            with self.subTest(path=path):
                with self.assertRaises(Resolver404):
                    resolve(path)

    def test_database_rejects_a_second_open_till_for_one_cashier(self):
        cashier = self._create_user(
            "single-open-till-cashier",
            ("pos.access",),
        )
        self._create_till(cashier)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._create_till(cashier)

    def test_blind_close_and_variance_report_permissions(self):
        cashier = self._create_user(
            "blind-cashier",
            (
                "pos.access",
                "pos.close_till",
                "pos.print_till_report",
                "pos.end_of_day",
                "reports.view_tills",
                "dashboard.view",
            ),
        )
        till = self._create_till(cashier)
        TillOperation.objects.create(
            branch=self.branch,
            till_session=till,
            operation_type="PAY_IN",
            amount=Decimal("2.00"),
            created_by=cashier,
        )
        TillOperation.objects.create(
            branch=self.branch,
            till_session=till,
            operation_type="PAY_OUT",
            amount=Decimal("3.00"),
            created_by=cashier,
        )
        TillOperation.objects.create(
            branch=self.branch,
            till_session=till,
            operation_type="CASH_DROP",
            amount=Decimal("4.00"),
            created_by=cashier,
        )
        self.client.force_login(cashier)

        dashboard_response = self.client.get(reverse("restaurant:dashboard"))
        self.assertEqual(dashboard_response.status_code, 200)
        self.assertNotContains(dashboard_response, "Expected cash")
        self.assertNotContains(dashboard_response, "Variance")
        self.assertNotContains(dashboard_response, "Waste return value")
        self.assertNotContains(dashboard_response, "Waste returned")

        management_response = self.client.get(reverse("till_management"))
        self.assertEqual(management_response.status_code, 200)
        self.assertIsNone(management_response.context["totals"])
        self.assertNotContains(management_response, "Cash drops")
        self.assertNotContains(management_response, "Pay-ins")
        self.assertNotContains(management_response, "Expected cash")
        self.assertNotContains(management_response, "Waste return value")
        self.assertNotContains(management_response, "Waste returned")
        self.assertNotContains(management_response, "321.00")
        self.assertNotContains(management_response, "2.00")
        self.assertNotContains(management_response, "3.00")
        self.assertNotContains(management_response, "4.00")
        self.assertNotContains(
            management_response,
            reverse("tills_report"),
        )

        close_response = self.client.post(
            reverse("till_management"),
            {"action": "close", "closing_amount": "320.00"},
        )
        self.assertEqual(close_response.status_code, 302)
        self.assertEqual(
            close_response["Location"],
            f"{reverse('till_receipt', args=(till.pk,))}?print=1",
        )
        till.refresh_from_db()
        self.assertEqual(till.expected_amount, Decimal("316.00"))
        self.assertEqual(till.variance, Decimal("4.00"))
        with self.assertRaises(EndOfDayError):
            close_till_session(
                till_session_id=till.pk,
                cashier=cashier,
                closing_amount=Decimal("999.00"),
            )

        receipt_response = self.client.get(
            reverse("till_receipt", args=(till.pk,)),
        )
        self.assertEqual(receipt_response.status_code, 200)
        self.assertIsNotNone(receipt_response.context["report"])
        self.assertEqual(
            receipt_response.context["report"]["id"],
            till.pk,
        )
        self.assertNotContains(receipt_response, "CASH RECONCILIATION")
        self.assertNotContains(receipt_response, "EXPECTED")
        self.assertNotContains(receipt_response, "COUNTED")
        self.assertNotContains(receipt_response, "OVER +4.00")
        self.assertContains(receipt_response, "till-closing-report--80mm")
        self.assertContains(receipt_response, "A4")
        self.assertContains(receipt_response, "Cashier:")
        self.assertContains(receipt_response, "Manager:")
        first_print = self.client.get(
            reverse("till_receipt", args=(till.pk,)),
            {"print": "1"},
        )
        self.assertNotContains(first_print, "CASH RECONCILIATION")
        self.assertNotContains(first_print, "EXPECTED")
        self.assertNotContains(first_print, "COUNTED")
        self.assertContains(first_print, "window.print()")
        reprint = self.client.get(
            reverse("till_receipt", args=(till.pk,)),
            {"print": "1"},
        )
        self.assertNotContains(reprint, "CASH RECONCILIATION")
        self.assertNotContains(reprint, "EXPECTED")
        self.assertNotContains(reprint, "COUNTED")
        self.assertContains(reprint, "REPRINT ")
        self.assertTrue(
            AuditLog.objects.filter(
                action="TILL_CLOSED",
                entity_id=till.pk,
                actor=cashier,
                after__expected_amount="316.00",
                after__variance="4.00",
            ).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action="REPORT_REPRINTED",
                entity_type="till_closing_report",
                entity_id=till.pk,
                actor=cashier,
            ).exists()
        )

        for route_name, kwargs in (
            ("tills_report", {}),
            ("end_of_day_report", {"end_of_day_id": 999}),
        ):
            with self.subTest(route_name=route_name):
                response = self.client.get(reverse(route_name, kwargs=kwargs))
                self.assertEqual(response.status_code, 403)

        backup_response = self.client.post(
            reverse("end_of_day_backup", args=(999,)),
        )
        self.assertEqual(backup_response.status_code, 403)
        self.assertTrue(
            AuditLog.objects.filter(
                action="PERMISSION_DENIED",
                actor=cashier,
            ).exists()
        )

    def test_open_till_cashier_has_no_cash_totals_or_available_balance_leak(self):
        cashier = self._create_user(
            "open-till-no-cash-leak",
            (
                "pos.access",
                "pos.close_till",
                "manage.manage_till",
            ),
        )
        till = self._create_till(cashier)
        self.client.force_login(cashier)

        management_response = self.client.get(reverse("till_management"))
        self.assertEqual(management_response.status_code, 200)
        self.assertNotContains(management_response, "Expected cash")
        self.assertNotContains(management_response, "Cash sales")
        self.assertNotContains(management_response, "Net cash payments")
        self.assertNotContains(management_response, "321.00")
        self.assertNotContains(management_response, "73.41")

        rejected_payout = self.client.post(
            reverse("till_management"),
            {
                "action": "operation",
                "operation_type": "PAY_OUT",
                "amount": "999.00",
                "notes": "Test payout",
            },
        )
        self.assertEqual(rejected_payout.status_code, 200)
        self.assertNotContains(
            rejected_payout,
            "The amount exceeds the cash available in the till.",
        )
        self.assertNotContains(rejected_payout, "Expected cash")
        self.assertNotContains(rejected_payout, "321.00")
        self.assertNotContains(rejected_payout, "73.41")
        self.assertEqual(till.status, "OPEN")

        for route_name, kwargs in (
            ("tills_report", {}),
            ("till_receipt", {"session_id": till.pk}),
            ("till_full_report", {"session_id": till.pk}),
        ):
            with self.subTest(route_name=route_name):
                response = self.client.get(reverse(route_name, kwargs=kwargs))
                self.assertIn(response.status_code, (403, 404))

    def test_variance_authority_allows_full_till_report(self):
        accountant = self._create_user(
            "accountant-with-variance",
            (
                "reports.view_tills",
                "pos.view_till_variance",
                "pos.close_till",
            ),
        )
        till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=timezone.localdate(),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=accountant,
            opening_amount=Decimal("321.00"),
            status="OPEN",
        )
        TillOperation.objects.create(
            branch=self.branch,
            till_session=till,
            operation_type="PAY_IN",
            amount=Decimal("2.00"),
            created_by=accountant,
        )
        TillOperation.objects.create(
            branch=self.branch,
            till_session=till,
            operation_type="PAY_OUT",
            amount=Decimal("3.00"),
            created_by=accountant,
        )
        TillOperation.objects.create(
            branch=self.branch,
            till_session=till,
            operation_type="CASH_DROP",
            amount=Decimal("4.00"),
            created_by=accountant,
        )
        till = close_till_session(
            till_session_id=till.pk,
            cashier=accountant,
            closing_amount=Decimal("320.00"),
        )
        self.client.force_login(accountant)

        response = self.client.get(reverse("tills_report"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["rows"][0]["cash_sales"], Decimal("0"))
        self.assertEqual(response.context["rows"][0]["cash_refunds"], Decimal("0"))
        self.assertEqual(response.context["rows"][0]["total_pay_ins"], Decimal("2.00"))
        self.assertEqual(response.context["rows"][0]["total_pay_outs"], Decimal("3.00"))
        self.assertEqual(response.context["rows"][0]["total_cash_drops"], Decimal("4.00"))
        self.assertEqual(
            response.context["rows"][0]["expected_amount"],
            Decimal("316.00"),
        )
        self.assertEqual(
            response.context["rows"][0]["variance"],
            Decimal("4.00"),
        )
        self.assertEqual(
            response.context["rows"][0]["session"].closing_amount,
            Decimal("320.00"),
        )
        self.assertContains(response, "Cash Sales")
        self.assertContains(response, "Cash Refunds")
        self.assertContains(response, "Opening Float")
        self.assertContains(response, "Expected Amount")
        self.assertContains(response, "Closing Amount")
        self.assertContains(response, "OVERAGE")
        full_report = self.client.get(
            reverse("till_full_report", args=(till.pk,)),
        )
        self.assertEqual(full_report.status_code, 200)
        self.assertContains(full_report, "EXPECTED")
        self.assertContains(full_report, "OVER")
        self.assertContains(full_report, "+4.00")

    def test_close_rejects_open_orders_and_cancelled_orders_do_not_block(self):
        cashier = self._create_user(
            "order-close-cashier",
            ("pos.access", "pos.close_till", "pos.transfer_orders"),
        )
        till = self._create_till(cashier)
        order = self._create_order(till, cashier)

        with self.assertRaises(EndOfDayError) as raised:
            close_till_session(
                till_session_id=till.pk,
                cashier=cashier,
                closing_amount=Decimal("321.00"),
            )
        self.assertEqual(raised.exception.pending_orders, [order])
        self.assertTrue(
            AuditLog.objects.filter(
                action="TILL_CLOSE_REJECTED_OPEN_ORDERS",
                entity_id=till.pk,
                actor=cashier,
                details__blocking_order_count=1,
            ).exists()
        )
        till.refresh_from_db()
        self.assertEqual(till.status, "OPEN")

        order.status = RestaurantOrder.Status.CANCELLED
        order.save(update_fields=("status",))
        closed = close_till_session(
            till_session_id=till.pk,
            cashier=cashier,
            closing_amount=Decimal("321.00"),
        )
        self.assertEqual(closed.status, "CLOSED")
        with self.assertRaisesMessage(EndOfDayError, "The till is already closed."):
            close_till_session(
                till_session_id=till.pk,
                cashier=cashier,
                closing_amount=Decimal("321.00"),
            )

    def test_till_report_orders_count_only_paid_non_void_orders(self):
        cashier = self._create_user(
            "till-order-count-cashier",
            ("pos.access", "pos.close_till"),
        )
        till = self._create_till(cashier)
        paid = RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="TILL-ORDER-COUNT-PAID",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            status=RestaurantOrder.Status.COMPLETED,
            financial_status=RestaurantOrder.FinancialStatus.PAID,
            till_session=till,
            created_by=cashier,
        )
        RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="TILL-ORDER-COUNT-UNPAID",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            status=RestaurantOrder.Status.READY,
            financial_status=RestaurantOrder.FinancialStatus.OPEN,
            till_session=till,
            created_by=cashier,
        )
        RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="TILL-ORDER-COUNT-VOIDED",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            status=RestaurantOrder.Status.VOIDED,
            financial_status=RestaurantOrder.FinancialStatus.VOIDED,
            till_session=till,
            created_by=cashier,
        )

        report = till_report_data(till)

        self.assertEqual(report["orders_count"], 1)

    def test_order_transfer_requires_a_different_open_till_and_is_audited(self):
        cashier = self._create_user(
            "transfer-source",
            ("pos.access", "pos.close_till", "pos.transfer_orders"),
        )
        target_cashier = self._create_user(
            "transfer-target",
            ("pos.access", "pos.open_till", "pos.close_till"),
        )
        source_till = self._create_till(cashier)
        order = self._create_order(source_till, cashier)

        with self.assertRaises(EndOfDayError):
            transfer_restaurant_order(
                order_id=order.pk,
                target_till_id=999,
                actor=cashier,
            )

        target_till = open_till(
            branch=self.branch,
            cashier=target_cashier,
            opening_amount=Decimal("25.00"),
        )
        transferred = transfer_restaurant_order(
            order_id=order.pk,
            target_till_id=target_till.pk,
            actor=cashier,
        )
        self.assertEqual(transferred.till_session, target_till)
        self.assertEqual(transferred.created_by, target_cashier)
        self.assertTrue(
            AuditLog.objects.filter(
                action="ORDERS_TRANSFERRED",
                entity_id=order.pk,
                actor=cashier,
                before__till_session_id=source_till.pk,
                after__till_session_id=target_till.pk,
            ).exists()
        )

    def test_open_till_bootstraps_day_and_auto_opens_ready_day(self):
        cashier = self._create_user(
            "bootstrap-cashier",
            ("pos.access", "pos.open_till"),
        )
        OpenOfDay.objects.all().delete()

        first_till = open_till(
            branch=self.branch,
            cashier=cashier,
            opening_amount=Decimal("10.00"),
        )
        day = OpenOfDay.objects.get(status="OPEN")
        self.assertEqual(day.business_date, timezone.localdate())
        self.assertEqual(first_till.business_date, day.business_date)
        self.assertTrue(
            AuditLog.objects.filter(
                action="BUSINESS_DAY_AUTO_OPENED",
                entity_id=day.pk,
                after__triggering_till_id=first_till.pk,
            ).exists()
        )

        with self.assertRaises(EndOfDayError):
            open_till(
                branch=self.branch,
                cashier=cashier,
                opening_amount=Decimal("10.00"),
            )
        self.assertEqual(
            TillSession.objects.filter(opened_by=cashier, status="OPEN").count(),
            1,
        )

    def test_end_of_day_requires_closed_tills_and_creates_next_ready_day(self):
        cashier = self._create_user(
            "cycle-cashier",
            ("pos.access", "pos.open_till", "pos.close_till"),
        )
        open_till(
            branch=self.branch,
            cashier=cashier,
            opening_amount=Decimal("10.00"),
        )
        with self.assertRaises(EndOfDayError) as raised:
            EndOfDayService.close_day(
                closed_by=cashier,
                business_date=timezone.localdate(),
            )
        self.assertEqual(len(raised.exception.open_tills), 1)
        self.assertFalse(EndOfDay.objects.exists())

        till = TillSession.objects.get(opened_by=cashier, status="OPEN")
        closed_till = close_till_session(
            till_session_id=till.pk,
            cashier=cashier,
            closing_amount=Decimal("10.00"),
        )
        self.assertEqual(closed_till.expected_amount, Decimal("10.00"))
        unpaid_order = self._create_order(till, cashier)
        unpaid_order.till_session = None
        unpaid_order.save(update_fields=("till_session",))
        with self.assertRaises(EndOfDayError) as raised:
            EndOfDayService.close_day(
                closed_by=cashier,
                business_date=timezone.localdate(),
            )
        self.assertEqual(raised.exception.pending_orders, [unpaid_order])
        unpaid_order.status = RestaurantOrder.Status.CANCELLED
        unpaid_order.save(update_fields=("status",))
        record = EndOfDayService.close_day(
            closed_by=cashier,
            business_date=timezone.localdate(),
        )
        day = OpenOfDay.objects.get(branch=self.branch, status="CLOSED")
        ready_day = OpenOfDay.objects.get(branch=self.branch, status="READY")
        self.assertEqual(day.business_date, record.business_date)
        self.assertIsNone(ready_day.business_date)
        self.assertTrue(
            AuditLog.objects.filter(
                action="END_OF_DAY_PERFORMED",
                entity_id=day.pk,
                actor=cashier,
            ).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action="NEXT_DAY_AUTO_CREATED",
                entity_id=ready_day.pk,
                actor=cashier,
            ).exists()
        )

        next_cashier = self._create_user(
            "next-day-cashier",
            ("pos.access", "pos.open_till"),
        )
        next_till = open_till(
            branch=self.branch,
            cashier=next_cashier,
            opening_amount=Decimal("5.00"),
        )
        ready_day.refresh_from_db()
        self.assertEqual(ready_day.status, "OPEN")
        self.assertEqual(
            ready_day.business_date,
            record.business_date + timedelta(days=1),
        )
        self.assertEqual(next_till.business_date, ready_day.business_date)


    def test_end_of_day_blocks_unassigned_qr_orders_by_business_date(self):
        cashier = self._create_user(
            "qr-day-close-cashier",
            ("pos.access", "pos.open_till", "pos.close_till"),
        )
        till = self._create_till(cashier)
        close_till_session(
            till_session_id=till.pk,
            cashier=cashier,
            closing_amount=Decimal("321.00"),
        )
        qr_order = RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="QR-BUSINESS-DATE",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            source=RestaurantOrder.Source.QR,
            business_date=timezone.localdate(),
            status=RestaurantOrder.Status.DRAFT,
            financial_status=RestaurantOrder.FinancialStatus.OPEN,
        )

        with self.assertRaises(EndOfDayError) as raised:
            EndOfDayService.close_day(
                closed_by=cashier,
                business_date=timezone.localdate(),
            )

        self.assertEqual(raised.exception.pending_orders, [qr_order])


class CashierCyclePhase2CReportTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Phase 2C Co",
            slug="phase-2c-co",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="MAIN",
            name="Main Branch",
        )
        branch_context = set_active_branch(self.branch)
        self.addCleanup(reset_active_branch, branch_context)
        self.cashbox = CashBox.objects.create(
            branch=self.branch,
            name="Main cash box",
        )
        SystemSetting.objects.create(
            company=self.company,
            company_name=self.company.name,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            payment_methods=["cash", "card"],
        )
        self.business_date = timezone.localdate()
        OpenOfDay.objects.create(
            branch=self.branch,
            business_date=self.business_date,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
        )
        self.customer = Party.objects.create(
            company=self.company,
            party_type="CUSTOMER",
            name="Phase 2C Customer",
        )

    def _create_user(self, username, permissions=()):
        user = get_user_model().objects.create_user(
            username=username,
            password="test-password",
        )
        role = Role.objects.create(
            company=self.company,
            code=username,
            name_ar=username,
        )
        for code in permissions:
            permission, _ = Permission.objects.get_or_create(
                code=code,
                defaults={
                    "name_ar": code,
                    "module_name": "POS Authorities",
                },
            )
            RolePermission.objects.create(role=role, permission=permission)
        UserRole.objects.create(user=user, role=role, branch=self.branch)
        return user

    def _create_till(self, user, *, opening="10.00", expected="10.00",
                     actual="10.00"):
        return TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=self.business_date,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=user,
            opening_amount=Decimal(opening),
            status="CLOSED",
            closing_amount=Decimal(actual),
            expected_amount=Decimal(expected),
            variance=Decimal(actual) - Decimal(expected),
            closed_by=user,
            closed_at=timezone.now(),
        )

    def _create_invoice(
        self,
        till,
        *,
        number,
        amount,
        payment_type="cash",
        discount="0.00",
        created_at=None,
    ):
        invoice_total = Decimal(amount)
        net_total = invoice_total - Decimal(discount)
        invoice = SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no=number,
            customer=self.customer,
            till_session=till,
            invoice_total=invoice_total,
            discount_amount=Decimal(discount),
            net_total=net_total,
            payment_type=payment_type,
            payment_amount=net_total,
            is_posted=True,
            payment_status="paid",
        )
        if created_at is not None:
            SalesInvoice.objects.filter(pk=invoice.pk).update(
                created_at=created_at,
            )
        return invoice

    def _activate_branch(self, user):
        self.client.force_login(user)
        session = self.client.session
        session["active_branch_id"] = str(self.branch.pk)
        session.save()

    def test_till_close_stores_canonical_snapshot_and_renders_waterfall_layouts(self):
        cashier = self._create_user(
            "canonical-till-cashier",
            ("pos.access", "pos.close_till", "pos.print_till_report"),
        )
        till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=self.business_date,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=cashier,
            opening_amount=Decimal("100.00"),
            status="OPEN",
        )
        SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no="CANONICAL-TILL-VAT",
            customer=self.customer,
            till_session=till,
            invoice_total=Decimal("670.00"),
            discount_amount=Decimal("184.00"),
            vat_amount=Decimal("68.04"),
            net_total=Decimal("554.04"),
            payment_amount=Decimal("554.04"),
            payment_type="cash",
            is_posted=True,
            payment_status="paid",
        )
        for operation_type, amount in (
            ("PAY_IN", "5.00"),
            ("PAY_OUT", "3.00"),
            ("CASH_DROP", "2.00"),
        ):
            TillOperation.objects.create(
                branch=self.branch,
                till_session=till,
                operation_type=operation_type,
                amount=Decimal(amount),
                notes="Till test reason",
                created_by=cashier,
            )

        report_time = timezone.make_aware(
            datetime(2026, 11, 14, 20, 0),
            timezone.get_current_timezone(),
        )
        TillSession.objects.filter(pk=till.pk).update(opened_at=report_time)
        SalesInvoice.objects.filter(till_session=till).update(
            created_at=report_time,
        )
        TillOperation.objects.filter(till_session=till).update(
            created_at=report_time,
        )
        with patch("finance.services.timezone.now", return_value=report_time):
            closed = close_till_session(
                till_session_id=till.pk,
                cashier=cashier,
                closing_amount=Decimal("500.00"),
            )

        snapshot = getattr(closed, "closing_report", None)
        self.assertIsInstance(snapshot, dict)
        self.assertEqual(snapshot["gross_sales"], "670.00")
        self.assertEqual(snapshot["discounts"], "184.00")
        self.assertEqual(snapshot["net_sales"], "486.00")
        self.assertEqual(snapshot["tax_total"], "68.04")
        self.assertEqual(snapshot["total_with_tax"], "554.04")
        self.assertEqual(snapshot["expected_amount"], "654.04")
        self.assertEqual(snapshot["closing_amount"], "500.00")
        self.assertEqual(snapshot["variance"], "-154.04")
        self.assertEqual(snapshot["variance_label"], "SHORT")
        self.assertEqual(snapshot["orders_count"], 1)
        self.assertEqual(snapshot["business_date"], self.business_date.isoformat())
        self.assertEqual(
            snapshot["first_transaction_at"],
            "14 Nov 2026 20:00",
        )
        self.assertEqual(
            snapshot["last_transaction_at"],
            "14 Nov 2026 20:00",
        )
        self.assertEqual(json.loads(json.dumps(snapshot)), snapshot)

        self._activate_branch(cashier)
        request = RequestFactory().get("/")
        storage = CookieStorage(request)
        storage.add(SUCCESS, "Till closed successfully.")
        message_response = HttpResponse()
        storage.update(message_response)
        self.client.cookies.update(message_response.cookies)
        screen_response = self.client.get(
            reverse("till_receipt", args=(closed.pk,)),
        )
        self.assertEqual(screen_response.status_code, 200)
        self.assertTemplateUsed(
            screen_response,
            "finance/till_closing_report_screen.html",
        )

        response = self.client.get(
            reverse("till_receipt", args=(closed.pk,)),
            {"print": "1"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response,
            "finance/till_closing_report_80mm.html",
        )
        html = response.content.decode()
        self.assertNotIn("Till closed successfully.", html)
        self.assertNotIn('class="sidebar"', html)
        self.assertNotIn('class="topbar"', html)
        self.assertNotIn('class="global-tools"', html)
        self.assertNotIn('class="print-brand"', html)
        self.assertEqual(html.count('data-print-root="true"'), 1)
        self.assertIn("@page { margin: 3mm;", html)
        for expected in (
            "Gross sales",
            "670.00",
            "Discounts",
            "-184.00",
            "Net sales",
            "486.00",
            "VAT",
            "68.04",
            "TOTAL",
            "554.04",
            "Voids (0) - item value, pre-tax",
            "Pay-in",
            "Pay-out",
            "Cash drop",
            "Cashier:",
            "Manager:",
            "14 Nov 2026 20:00",
        ):
            self.assertIn(expected, html)
        self.assertNotIn("CASH RECONCILIATION", html)
        self.assertNotIn("EXPECTED", html)
        self.assertNotIn("COUNTED", html)
        self.assertNotIn("SHORT -154.04", html)
        self.assertEqual(html.count("EGP"), 1)
        self.assertNotIn("PAY_IN", html)
        self.assertNotIn("PAY_OUT", html)
        self.assertNotIn("CASH_DROP", html)
        self.assertNotIn("Expected Cash Formula", html)
        self.assertNotIn("2026-11-14T", html)
        self.assertNotIn("20:00:00", html)
        self.assertNotIn("Revision", html)

        a4_response = self.client.get(
            reverse("till_full_report", args=(closed.pk,)),
            {"layout": "a4", "print": "1"},
        )
        self.assertIn("@page { size: A4;", a4_response.content.decode())
        self.assertTemplateUsed(
            a4_response,
            "finance/till_closing_report_a4.html",
        )
        paper_alias_response = self.client.get(
            reverse("till_full_report", args=(closed.pk,)),
            {"paper": "a4", "print": "1"},
        )
        self.assertTemplateUsed(
            paper_alias_response,
            "finance/till_closing_report_a4.html",
        )
        self.assertEqual(
            a4_response.context["report"],
            response.context["report"],
        )
        print_css = (
            Path(__file__).resolve().parent.parent
            / "static"
            / "css"
            / "reports-print.css"
        ).read_text()
        self.assertIn("@page {\n    size: auto;", print_css)
        self.assertIn(".till-closing-report--a4 {", print_css)
        self.assertIn("max-width: 170mm !important", print_css)
        self.assertIn("width: 170mm !important", print_css)
        self.assertIn("margin: 0 auto !important", print_css)
        self.assertIn("font-size: 10pt;", print_css)
        self.assertIn("break-before: auto", print_css)
        self.assertIn("break-after: auto", print_css)
        self.assertIn(".till-closing-report--a4 {", print_css)
        self.assertIn("break-inside: avoid !important", print_css)
        self.assertIn(
            ".till-closing-report--80mm .till-report-section",
            print_css,
        )
        self.assertIn("page-break-inside: auto", print_css)

    def test_till_report_uses_snapshot_after_later_return_on_processing_till(self):
        cashier = self._create_user(
            "snapshot-report-cashier",
            ("pos.access", "pos.close_till"),
        )
        manager = self._create_user(
            "snapshot-processing-manager",
            ("pos.access", "pos.close_till", "pos.view_till_variance"),
        )
        original_till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=self.business_date,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=cashier,
            opening_amount=Decimal("10.00"),
            status="OPEN",
        )
        order = RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="SNAPSHOT-RETURN-ORDER",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            status=RestaurantOrder.Status.COMPLETED,
            financial_status=RestaurantOrder.FinancialStatus.PAID,
            till_session=original_till,
            created_by=cashier,
        )
        closed_till = close_till_session(
            till_session_id=original_till.pk,
            cashier=cashier,
            closing_amount=Decimal("10.00"),
        )
        self._activate_branch(cashier)
        before_return = self.client.get(
            reverse("till_receipt", args=(closed_till.pk,)),
        )
        before_snapshot = before_return.context["report"]

        processing_till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=self.business_date,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=manager,
            opening_amount=Decimal("0.00"),
            status="OPEN",
        )
        OrderReturn.objects.create(
            branch=self.branch,
            order=order,
            till_session=processing_till,
            refund_method=OrderReturn.RefundMethod.CASH,
            reason="Return processed on the manager till",
            subtotal=Decimal("2.00"),
            total_amount=Decimal("2.00"),
            cash_refund_amount=Decimal("2.00"),
            created_by=manager,
        )
        self.assertEqual(
            till_report_data(processing_till)["return_amount"],
            "2.00",
        )

        after_return = self.client.get(
            reverse("till_receipt", args=(closed_till.pk,)),
        )
        self.assertEqual(after_return.context["report"], before_snapshot)
        self.assertEqual(
            after_return.context["report"],
            getattr(closed_till, "closing_report", None),
        )

    def test_closed_till_without_snapshot_shows_no_live_report_fallback(self):
        cashier = self._create_user(
            "missing-snapshot-cashier",
            ("pos.access",),
        )
        closed_till = self._create_till(cashier)
        self._activate_branch(cashier)

        response = self.client.get(
            reverse("till_receipt", args=(closed_till.pk,)),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Report not recorded")
        self.assertNotContains(response, "Expected cash")
        self.assertNotContains(response, "SHORT")

    def test_closing_report_can_only_be_set_on_the_open_to_closed_transition(self):
        cashier = self._create_user(
            "closing-report-guard-cashier",
            ("pos.access", "pos.close_till"),
        )
        till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=self.business_date,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=cashier,
            opening_amount=Decimal("10.00"),
            status="OPEN",
        )

        till.closing_report = {"gross_sales": "1.00"}
        with self.assertRaises(ValidationError):
            till.save(update_fields=("closing_report",))
        till.closing_report = None
        with self.assertRaises(ValidationError):
            TillSession.objects.filter(pk=till.pk).update(
                closing_report={"gross_sales": "1.00"},
            )

        closed_till = close_till_session(
            till_session_id=till.pk,
            cashier=cashier,
            closing_amount=Decimal("10.00"),
        )
        stored_snapshot = closed_till.closing_report
        self.assertIsInstance(stored_snapshot, dict)

        closed_till.closing_report = {"gross_sales": "changed"}
        with self.assertRaises(ValidationError):
            closed_till.save(update_fields=("closing_report",))
        with self.assertRaises(ValidationError):
            TillSession.objects.filter(pk=closed_till.pk).update(
                closing_report={"gross_sales": "changed"},
            )
        closed_till.refresh_from_db()
        self.assertEqual(closed_till.closing_report, stored_snapshot)

    def test_till_report_displays_negative_expected_cash_without_clamping(self):
        manager = self._create_user(
            "negative-till-report-manager",
            (
                "pos.access",
                "pos.close_till",
                "pos.print_till_report",
                "pos.view_till_variance",
            ),
        )
        till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=self.business_date,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=manager,
            opening_amount=Decimal("0.00"),
            status="OPEN",
        )
        invoice = SalesInvoice.objects.create(
            branch=self.branch,
            invoice_no="NEGATIVE-TILL-ORIGINAL",
            customer=self.customer,
            invoice_total=Decimal("120.00"),
            net_total=Decimal("120.00"),
            payment_amount=Decimal("120.00"),
            payment_type="cash",
            is_posted=True,
            payment_status="paid",
        )
        SalesReturn.objects.create(
            branch=self.branch,
            return_no="NEGATIVE-TILL-RETURN",
            invoice=invoice,
            till_session=till,
            total_amount=Decimal("120.00"),
            reason="Refund on the processing till",
            created_by=manager,
        )
        closed_till = close_till_session(
            till_session_id=till.pk,
            cashier=manager,
            closing_amount=Decimal("0.00"),
        )
        self._activate_branch(manager)

        response = self.client.get(
            reverse("till_receipt", args=(closed_till.pk,)),
        )

        self.assertEqual(
            closed_till.closing_report["expected_amount"],
            "-120.00",
        )
        self.assertContains(response, "-120.00")

    def test_end_of_day_is_unique_per_branch_business_date(self):
        EndOfDay.objects.create(
            branch=self.branch,
            business_date=self.business_date,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EndOfDay.objects.create(
                    branch=self.branch,
                    business_date=self.business_date,
                    branch_name=self.branch.name,
                    branch_reference=self.branch.code,
                )

    def test_open_day_date_survives_midnight_and_next_date_rules(self):
        cashier = self._create_user(
            "after-midnight-cashier",
            ("pos.open_till",),
        )
        expected_day = self.business_date
        with patch(
            "finance.services.timezone.localdate",
            return_value=expected_day + timedelta(days=1),
        ):
            till = open_till(
                branch=self.branch,
                cashier=cashier,
                opening_amount=Decimal("10.00"),
            )
        self.assertEqual(till.business_date, expected_day)

        EndOfDay.objects.create(
            branch=self.branch,
            business_date=expected_day - timedelta(days=4),
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
        )
        with patch(
            "finance.services.timezone.localdate",
            return_value=expected_day,
        ):
            self.assertEqual(next_business_date(self.branch), expected_day)

        EndOfDay.objects.create(
            branch=self.branch,
            business_date=expected_day,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
        )
        with patch(
            "finance.services.timezone.localdate",
            return_value=expected_day,
        ):
            self.assertEqual(
                next_business_date(self.branch),
                expected_day + timedelta(days=1),
            )

    def test_end_of_day_uses_open_business_date_after_midnight(self):
        manager = self._create_user(
            "phase2c-day-manager",
            ("pos.end_of_day",),
        )
        close_time = timezone.make_aware(datetime.combine(
            self.business_date + timedelta(days=1),
            time(1, 0),
        ))
        with patch(
            "finance.services.timezone.localdate",
            return_value=self.business_date + timedelta(days=1),
        ), patch(
            "finance.services.timezone.now",
            return_value=close_time,
        ):
            record = EndOfDayService.close_day(
                closed_by=manager,
                zero_till_manager_override=True,
                zero_till_override_reason="No cashier scheduled",
            )
        self.assertEqual(record.business_date, self.business_date)
        self.assertEqual(record.closed_at.date(), self.business_date + timedelta(days=1))
        self.assertEqual(record.summary["business_date"], self.business_date.isoformat())
        self.assertEqual(record.summary["day_status"], "CLOSED")
        self.assertEqual(record.summary["next_day_status"], "READY")

    def test_end_of_day_before_midnight_records_the_open_business_date(self):
        manager = self._create_user(
            "phase2c-before-midnight-manager",
            ("pos.end_of_day",),
        )
        close_time = timezone.make_aware(datetime.combine(
            self.business_date,
            time(23, 59),
        ))
        with patch(
            "finance.services.timezone.localdate",
            return_value=self.business_date,
        ), patch(
            "finance.services.timezone.now",
            return_value=close_time,
        ):
            record = EndOfDayService.close_day(
                closed_by=manager,
                zero_till_manager_override=True,
                zero_till_override_reason="No cashier scheduled",
            )
        self.assertEqual(record.business_date, self.business_date)
        self.assertEqual(record.closed_at.date(), self.business_date)

    def test_zero_till_end_of_day_requires_manager_override_and_reason(self):
        manager = self._create_user(
            "phase2c-zero-till-manager",
            (
                "pos.access",
                "pos.end_of_day",
                "pos.view_till_variance",
            ),
        )
        self._activate_branch(manager)

        rejected = self.client.post(
            reverse("end_of_day"),
            {"confirm_end_of_day": "on"},
        )
        self.assertEqual(rejected.status_code, 200)
        self.assertFalse(EndOfDay.objects.exists())
        self.assertContains(rejected, "manager override")

        missing_reason = self.client.post(
            reverse("end_of_day"),
            {
                "confirm_end_of_day": "on",
                "zero_till_manager_override": "on",
            },
        )
        self.assertEqual(missing_reason.status_code, 200)
        self.assertFalse(EndOfDay.objects.exists())

        response = self.client.post(
            reverse("end_of_day"),
            {
                "confirm_end_of_day": "on",
                "zero_till_manager_override": "on",
                "zero_till_override_reason": "No cashier scheduled",
            },
        )
        self.assertEqual(response.status_code, 302)
        record = EndOfDay.objects.get(branch=self.branch)
        self.assertTrue(
            record.summary["zero_till_manager_override"]["used"]
        )
        self.assertEqual(
            record.summary["zero_till_manager_override"]["reason"],
            "No cashier scheduled",
        )
        day = OpenOfDay.objects.get(
            branch=self.branch,
            status="CLOSED",
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action="END_OF_DAY_ZERO_TILL_OVERRIDE",
                entity_id=day.pk,
                actor=manager,
                reason="No cashier scheduled",
            ).exists()
        )
        report_response = self.client.get(
            reverse("end_of_day_report", args=(record.pk,)),
        )
        self.assertContains(report_response, "No cashier scheduled")

    def test_zero_till_end_of_day_service_rejects_missing_or_unauthorized_override(self):
        cashier = self._create_user("phase2c-zero-till-cashier")
        for kwargs in (
            {},
            {
                "zero_till_manager_override": True,
                "zero_till_override_reason": "No cashier scheduled",
            },
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(EndOfDayError):
                    EndOfDayService.close_day(
                        closed_by=cashier,
                        business_date=self.business_date,
                        **kwargs,
                    )
        self.assertFalse(EndOfDay.objects.exists())

        with self.assertRaises(EndOfDayError):
            EndOfDayService.close_day(
                closed_by=None,
                business_date=self.business_date,
                zero_till_manager_override=True,
                zero_till_override_reason="Scheduled close cannot approve",
            )
        self.assertFalse(EndOfDay.objects.exists())

    def test_eod_reconciles_with_sales_and_payments_on_same_calendar_date(self):
        cashier = self._create_user("phase2c-report-cashier")
        manager = self._create_user(
            "phase2c-report-manager",
            ("reports.view_tills", "pos.view_till_variance"),
        )
        till = self._create_till(
            cashier,
            opening="10.00",
            expected="30.00",
            actual="29.00",
        )
        self._create_invoice(
            till,
            number="PHASE2C-SAME-DATE",
            amount="20.00",
        )
        totals = till_session_totals(till)
        self.assertEqual(totals["expected_amount"], Decimal("30.00"))

        date_filters = {
            "valid": True,
            "date_from": self.business_date,
            "date_to": self.business_date,
        }
        sales = sales_summary(
            date_filters,
            {"active": False},
        )
        payments = payments_summary(date_filters)
        record = EndOfDayService.close_day(
            closed_by=manager,
            business_date=self.business_date,
        )
        eod_payment_total = sum(
            (Decimal(row["amount"]) for row in record.summary["sales_by_method"]),
            Decimal("0"),
        )
        self.assertEqual(
            Decimal(record.summary["totals"]["net_sales_with_tax"]),
            sales["net_sales_with_tax"],
        )
        self.assertEqual(eod_payment_total, payments["totals"]["amount"])
        self.assertEqual(
            Decimal(record.summary["totals"]["expected_cash"]),
            Decimal("30.00"),
        )
        self.assertEqual(
            Decimal(record.summary["totals"]["shortage"]),
            Decimal("1.00"),
        )

    def test_eod_groups_after_midnight_activity_under_business_date(self):
        cashier = self._create_user("phase2c-midnight-cashier")
        manager = self._create_user(
            "phase2c-midnight-manager",
            (
                "reports.view_tills",
                "pos.view_till_variance",
                "pos.print_till_report",
            ),
        )
        till = self._create_till(cashier)
        transaction_time = timezone.make_aware(datetime.combine(
            self.business_date + timedelta(days=1),
            time(1, 0),
        ))
        invoice = self._create_invoice(
            till,
            number="PHASE2C-AFTER-MIDNIGHT",
            amount="7.00",
            created_at=transaction_time,
        )
        order = RestaurantOrder.objects.create(
            branch=self.branch,
            order_number="PHASE2C-AFTER-MIDNIGHT-ORDER",
            order_type=RestaurantOrder.OrderType.TAKEAWAY,
            status=RestaurantOrder.Status.COMPLETED,
            financial_status=RestaurantOrder.FinancialStatus.PAID,
            till_session=till,
            created_by=cashier,
            sales_invoice=invoice,
        )
        payment = RestaurantPayment.objects.create(
            branch=self.branch,
            order=order,
            payment_number="PHASE2C-AFTER-MIDNIGHT-PAYMENT",
            amount=Decimal("7.00"),
            received_amount=Decimal("7.00"),
            till_session=till,
            recorded_by=cashier,
        )
        RestaurantPayment.objects.filter(pk=payment.pk).update(
            created_at=transaction_time,
        )
        major = MajorCategory.objects.create(
            company=self.company,
            name="Legacy void category",
        )
        category = Category.objects.create(
            company=self.company,
            name_ar="Legacy void item",
            major_category=major,
        )
        legacy_void = SalesVoidItem.objects.create(
            branch=self.branch,
            product=Product.objects.create(
                company=self.company,
                product_code="LEGACY-VOID",
                name="Legacy void item",
                category=category,
            ),
            qty=Decimal("1.00"),
            unit_price=Decimal("7.00"),
        )
        SalesVoidItem.objects.filter(pk=legacy_void.pk).update(
            created_at=timezone.make_aware(datetime.combine(
                self.business_date,
                time(12, 0),
            )),
        )
        record = EndOfDayService.close_day(
            closed_by=manager,
            business_date=self.business_date,
        )
        self.assertEqual(record.business_date, self.business_date)
        self.assertEqual(
            record.summary["calendar_date_mismatch"]["invoice_count"],
            1,
        )
        self.assertEqual(
            Decimal(record.summary["calendar_date_mismatch"]["invoice_total"]),
            Decimal("7.00"),
        )
        self.assertEqual(
            record.summary["calendar_date_mismatch"]["payment_count"],
            1,
        )
        self.assertEqual(
            Decimal(record.summary["calendar_date_mismatch"]["payment_total"]),
            Decimal("7.00"),
        )
        self.assertEqual(record.summary["totals"]["void_count"], 0)
        self.assertEqual(Decimal(record.summary["totals"]["voids"]), Decimal("0"))
        self.assertIn("01:00", record.summary["first_transaction_at"])
        self._activate_branch(manager)
        response = self.client.get(
            reverse("end_of_day_report", args=(record.pk,)),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Sales and Payments use the processing till's business date. Activity settled after midnight remains attributed to that business day.",
        )
        self.assertContains(response, "invoices 1 / 7.00")
        self.client.get(
            reverse("end_of_day_report", args=(record.pk,)),
            {"print": "1"},
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action="REPORT_PRINTED",
                entity_type="end_of_day_report",
                entity_id=record.pk,
            ).exists()
        )

    def test_cash_movements_are_included_in_expected_and_eod(self):
        cashier = self._create_user(
            "phase2c-movement-cashier",
            ("pos.access", "pos.close_till", "pos.print_till_report"),
        )
        manager = self._create_user(
            "phase2c-movement-manager",
            (
                "reports.view_tills",
                "pos.view_till_variance",
                "pos.print_till_report",
            ),
        )
        till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=self.business_date,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=cashier,
            opening_amount=Decimal("100.00"),
            status="OPEN",
        )
        self._create_invoice(
            till,
            number="PHASE2C-CASH-SALE",
            amount="20.00",
        )
        for operation, amount in (
            ("PAY_IN", "5.00"),
            ("PAY_OUT", "3.00"),
            ("CASH_DROP", "2.00"),
        ):
            TillOperation.objects.create(
                branch=self.branch,
                till_session=till,
                operation_type=operation,
                amount=Decimal(amount),
                created_by=cashier,
            )
        closed = close_till_session(
            till_session_id=till.pk,
            cashier=cashier,
            closing_amount=Decimal("120.00"),
        )
        self._activate_branch(cashier)
        cashier_report = self.client.get(
            reverse("till_receipt", args=(closed.pk,)),
        )
        self.assertEqual(cashier_report.status_code, 200)
        self.assertEqual(
            Decimal(cashier_report.context["report"]["expected_amount"]),
            till_session_totals(closed)["expected_amount"],
        )
        self.assertNotContains(cashier_report, "CASH RECONCILIATION")
        self.assertNotContains(cashier_report, "EXPECTED")
        self.assertNotContains(cashier_report, "120.00")

        record = EndOfDayService.close_day(
            closed_by=manager,
            business_date=self.business_date,
        )
        self.assertEqual(closed.expected_amount, Decimal("120.00"))
        eod_till = next(
            row for row in record.summary["tills"]
            if row["id"] == closed.pk
        )
        self.assertEqual(
            Decimal(eod_till["expected_amount"]),
            till_session_totals(closed)["expected_amount"],
        )
        self.assertEqual(
            Decimal(cashier_report.context["report"]["expected_amount"]),
            Decimal(eod_till["expected_amount"]),
        )
        self.assertEqual(
            Decimal(record.summary["totals"]["expected_cash"]),
            Decimal("120.00"),
        )
        self.assertEqual(
            Decimal(record.summary["totals"]["actual_cash"]),
            Decimal("120.00"),
        )

    def test_full_till_report_is_authorized_printable_and_audited(self):
        manager = self._create_user(
            "phase2c-full-report-manager",
            (
                "reports.view_tills",
                "pos.view_till_variance",
                "pos.print_till_report",
                "pos.close_till",
            ),
        )
        till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=self.business_date,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=manager,
            opening_amount=Decimal("10.00"),
            status="OPEN",
        )
        self._create_invoice(
            till,
            number="PHASE2C-FULL-REPORT",
            amount="5.00",
        )
        till = close_till_session(
            till_session_id=till.pk,
            cashier=manager,
            closing_amount=Decimal("15.00"),
        )
        self._activate_branch(manager)
        url = reverse("till_full_report", args=(till.pk,))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response,
            "finance/till_closing_report_screen.html",
        )
        self.assertContains(response, "EXPECTED")
        self.assertContains(response, "BALANCED")
        self.assertContains(response, "Amounts in EGP")
        self.assertContains(response, "till-closing-report--80mm")
        self.assertContains(response, "Browser print / Save as PDF")
        a4_response = self.client.get(url, {"paper": "a4"})
        self.assertTemplateUsed(
            a4_response,
            "finance/till_closing_report_screen.html",
        )

        first_print = self.client.get(url, {"print": "1"})
        self.assertNotContains(first_print, "REPRINT ")
        reprint = self.client.get(url, {"print": "1"})
        self.assertContains(reprint, "REPRINT ")
        self.assertContains(reprint, " by phase2c-full-report-manager")
        self.assertTrue(
            AuditLog.objects.filter(
                action="REPORT_PRINTED",
                entity_type="till_closing_report",
                entity_id=till.pk,
            ).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action="REPORT_REPRINTED",
                entity_type="till_closing_report",
                entity_id=till.pk,
            ).exists()
        )

    def test_cashier_sees_full_own_closed_report_but_not_another_cashiers_report(self):
        cashier = self._create_user(
            "phase2c-blind-cashier",
            ("pos.access", "pos.close_till", "pos.print_till_report"),
        )
        till = TillSession.objects.create(
            branch=self.branch,
            cashbox=self.cashbox,
            business_date=self.business_date,
            branch_name=self.branch.name,
            branch_reference=self.branch.code,
            opened_by=cashier,
            opening_amount=Decimal("10.00"),
            status="OPEN",
        )
        self._create_invoice(
            till,
            number="PHASE2C-RECEIPT-CASH",
            amount="3.00",
            discount="1.00",
        )
        self._create_invoice(
            till,
            number="PHASE2C-RECEIPT-CARD",
            amount="9.00",
            payment_type="card",
        )
        SalesReturn.objects.create(
            branch=self.branch,
            return_no="PHASE2C-RECEIPT-RETURN",
            invoice=till.sales_invoices.get(invoice_no="PHASE2C-RECEIPT-CASH"),
            till_session=till,
            total_amount=Decimal("1.00"),
            reason="Customer changed mind",
        )
        till = close_till_session(
            till_session_id=till.pk,
            cashier=cashier,
            closing_amount=Decimal("10.00"),
        )
        self._activate_branch(cashier)
        report = self.client.get(reverse("till_receipt", args=(till.pk,)))
        self.assertEqual(report.status_code, 200)
        self.assertTemplateUsed(
            report,
            "finance/till_closing_report_screen.html",
        )
        self.assertNotContains(report, "CASH RECONCILIATION")
        self.assertNotContains(report, "EXPECTED")
        self.assertNotContains(report, "COUNTED")
        self.assertNotContains(report, "SHORT -1.00")
        self.assertContains(report, "PAYMENTS")
        self.assertContains(report, "Discounts")
        self.assertContains(report, "Orders")
        self.assertContains(report, "Customer changed mind")
        self.assertContains(report, "Cashier:")
        self.assertContains(report, "Manager:")
        self.assertNotContains(report, "Variance is reported to management.")
        self.assertNotContains(report, "Expected Cash Formula")
        self.assertEqual(report.context["report"]["orders_count"], 2)
        self.assertEqual(
            Decimal(report.context["report"]["expected_amount"]),
            Decimal("11.00"),
        )
        self.assertEqual(
            Decimal(report.context["report"]["variance"]),
            Decimal("-1.00"),
        )

        first_print = self.client.get(
            reverse("till_receipt", args=(till.pk,)),
            {"print": "1"},
        )
        self.assertEqual(first_print.context["report"], till.closing_report)
        reprint = self.client.get(
            reverse("till_receipt", args=(till.pk,)),
            {"print": "1"},
        )
        self.assertContains(reprint, "REPRINT ")
        self.assertContains(reprint, " by phase2c-blind-cashier")
        self.assertEqual(reprint.context["report"], first_print.context["report"])
        self.assertTrue(
            AuditLog.objects.filter(
                action="REPORT_PRINTED",
                entity_type="till_closing_report",
                entity_id=till.pk,
            ).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action="REPORT_REPRINTED",
                entity_type="till_closing_report",
                entity_id=till.pk,
            ).exists()
        )

        reports_user = self._create_user(
            "report-without-variance",
            ("reports.view_tills", "pos.print_till_report"),
        )
        self._activate_branch(reports_user)
        denied = self.client.get(reverse("tills_report"))
        self.assertEqual(denied.status_code, 403)
        other_cashier_report = self.client.get(
            reverse("till_receipt", args=(till.pk,)),
        )
        self.assertEqual(other_cashier_report.status_code, 403)
        self.assertEqual(
            self.client.get(
                reverse("till_full_report", args=(till.pk,)),
            ).status_code,
            403,
        )
