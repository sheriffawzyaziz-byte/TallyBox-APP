from django.core.exceptions import ValidationError
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from finance.models import CashBox, CashMovement
from parties.models import Party

from .context import reset_active_branch, set_active_branch
from .models import Branch, BranchMembership, Company


class TenantScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company_a = Company.objects.create(name="Company A", slug="company-a")
        cls.company_b = Company.objects.create(name="Company B", slug="company-b")
        cls.branch_a = Branch.objects.create(
            company=cls.company_a,
            code="A",
            name="Branch A",
        )
        cls.branch_b = Branch.objects.create(
            company=cls.company_b,
            code="B",
            name="Branch B",
        )

    def test_company_records_are_scoped_and_cannot_be_written_cross_company(self):
        token = set_active_branch(self.branch_a)
        try:
            party = Party.objects.create(
                party_type="CUSTOMER",
                name="Company A customer",
            )
            self.assertEqual(Party.objects.count(), 1)
            self.assertEqual(party.company_id, self.company_a.pk)
            with self.assertRaises(ValidationError):
                Party.objects.create(
                    company=self.company_b,
                    party_type="CUSTOMER",
                    name="Company B customer",
                )
        finally:
            reset_active_branch(token)

        token = set_active_branch(self.branch_b)
        try:
            self.assertFalse(Party.objects.filter(pk=party.pk).exists())
        finally:
            reset_active_branch(token)

    def test_branch_records_and_related_records_cannot_cross_branches(self):
        token = set_active_branch(self.branch_b)
        try:
            cashbox = CashBox.objects.create(name="Branch B cash")
        finally:
            reset_active_branch(token)

        token = set_active_branch(self.branch_a)
        try:
            self.assertFalse(CashBox.objects.filter(pk=cashbox.pk).exists())
            with self.assertRaises(ValidationError):
                CashMovement.objects.create(
                    branch=self.branch_a,
                    cashbox=cashbox,
                    movement_type="RECEIPT",
                    amount="10.00",
                )
        finally:
            reset_active_branch(token)

    def test_branch_record_requires_context_when_multiple_branches_exist(self):
        with self.assertRaises(ValidationError):
            CashBox.objects.create(name="Unassigned cash")


class BranchSwitchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company_a = Company.objects.create(name="Switch A", slug="switch-a")
        cls.company_b = Company.objects.create(name="Switch B", slug="switch-b")
        cls.branch_a = Branch.objects.create(
            company=cls.company_a,
            code="A",
            name="Branch A",
        )
        cls.branch_b = Branch.objects.create(
            company=cls.company_b,
            code="B",
            name="Branch B",
        )

    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="branch-switch-admin",
            password="test-password",
        )
        BranchMembership.objects.create(
            user=self.user,
            branch=self.branch_a,
            is_default=True,
        )
        BranchMembership.objects.create(
            user=self.user,
            branch=self.branch_b,
        )
        self.client.force_login(self.user)

    def test_switch_branch_accepts_membership_and_stores_selection(self):
        response = self.client.post(
            reverse("switch_branch"),
            {"branch_id": str(self.branch_b.pk)},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.client.session["active_branch_id"],
            str(self.branch_b.pk),
        )

    def test_switch_branch_rejects_nonmember_and_external_redirect(self):
        other_branch = Branch.objects.create(
            company=self.company_b,
            code="B2",
            name="Another branch",
        )
        response = self.client.post(
            reverse("switch_branch"),
            {
                "branch_id": str(other_branch.pk),
                "next": "https://example.invalid/",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertNotEqual(response.url, "https://example.invalid/")
        self.assertEqual(
            self.client.session["active_branch_id"],
            str(self.branch_a.pk),
        )
