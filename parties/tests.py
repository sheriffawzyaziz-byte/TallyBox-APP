from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from accounts.models import Permission, Role, RolePermission, UserRole
from core.models import SystemSetting
from parties.forms import PartyForm
from parties.models import Party
from restaurant.forms import RestaurantPOSOrderForm
from tenancy.models import Branch, BranchMembership, Company


class PartyFormEnglishLabelTests(TestCase):
    def test_party_form_uses_english_labels_and_choices(self):
        form = PartyForm()

        self.assertEqual(form.fields["party_type"].label, "Party Type")
        self.assertEqual(
            list(form.fields["party_type"].choices),
            [
                ("", "---------"),
                ("CUSTOMER", "Customer"),
                ("SUPPLIER", "Supplier"),
            ],
        )
        self.assertEqual(form.fields["name"].label, "Name")

    def test_scoped_party_form_locks_type_to_customer_or_supplier(self):
        for party_type in ("CUSTOMER", "SUPPLIER"):
            with self.subTest(party_type=party_type):
                form = PartyForm(party_type=party_type)

                self.assertTrue(form.fields["party_type"].disabled)
                self.assertEqual(
                    list(form.fields["party_type"].choices),
                    [(party_type, dict(PartyForm.PARTY_TYPE_CHOICES)[party_type])],
                )


class PartySeparationTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Party Separation Co",
            slug="party-separation",
        )
        self.branch = Branch.objects.create(
            company=self.company,
            code="MAIN",
            name="Main Branch",
        )
        SystemSetting.objects.create(
            company=self.company,
            company_name=self.company.name,
            inventory_enabled=True,
        )
        self.customer = Party.objects.create(
            company=self.company,
            party_type="CUSTOMER",
            name="Customer Record",
        )
        self.supplier = Party.objects.create(
            company=self.company,
            party_type="SUPPLIER",
            name="Supplier Record",
        )
        self.customer_user = self._create_user(
            "customer-manager",
            ("customers.view", "customers.create", "customers.edit"),
        )
        self.supplier_user = self._create_user(
            "supplier-manager",
            ("inventory.manage_suppliers",),
        )
        self.combined_user = self._create_user(
            "combined-manager",
            (
                "customers.view",
                "customers.create",
                "customers.edit",
                "inventory.manage_suppliers",
            ),
        )

    def _create_user(self, username, authority_codes):
        role = Role.objects.create(
            company=self.company,
            code=username,
            name_ar=username,
        )
        for code in authority_codes:
            permission, _ = Permission.objects.get_or_create(
                code=code,
                defaults={
                    "name_ar": code,
                    "module_name": "Party tests",
                },
            )
            RolePermission.objects.create(role=role, permission=permission)
        user = get_user_model().objects.create_user(
            username=username,
            password="party-test-password",
        )
        UserRole.objects.create(
            user=user,
            role=role,
            branch=self.branch,
        )
        BranchMembership.objects.create(
            user=user,
            branch=self.branch,
            is_default=True,
        )
        return user

    def test_customer_and_supplier_lists_show_only_their_own_records(self):
        self.client.force_login(self.combined_user)

        customer_response = self.client.get(
            reverse("parties"),
            {"type": "customer"},
        )
        supplier_response = self.client.get(
            reverse("parties"),
            {"type": "supplier"},
        )

        self.assertEqual(customer_response.status_code, 200)
        self.assertContains(customer_response, self.customer.name)
        self.assertNotContains(customer_response, self.supplier.name)
        self.assertEqual(supplier_response.status_code, 200)
        self.assertContains(supplier_response, self.supplier.name)
        self.assertNotContains(supplier_response, self.customer.name)

    def test_pos_customer_selector_excludes_suppliers(self):
        form = RestaurantPOSOrderForm(company=self.company)

        self.assertEqual(
            list(form.fields["customer"].queryset),
            [self.customer],
        )

    def test_navigation_and_direct_access_follow_separate_authorities(self):
        self.client.force_login(self.customer_user)
        customer_response = self.client.get(
            reverse("parties"),
            {"type": "customer"},
        )
        self.assertContains(
            customer_response,
            f'href="{reverse("parties")}?type=customer"',
        )
        self.assertNotContains(
            customer_response,
            f'href="{reverse("parties")}?type=supplier"',
        )
        self.assertEqual(
            self.client.get(reverse("parties"), {"type": "supplier"}).status_code,
            403,
        )

        self.client.force_login(self.supplier_user)
        supplier_response = self.client.get(
            reverse("parties"),
            {"type": "supplier"},
        )
        self.assertContains(
            supplier_response,
            f'href="{reverse("parties")}?type=supplier"',
        )
        self.assertNotContains(
            supplier_response,
            f'href="{reverse("parties")}?type=customer"',
        )
        self.assertEqual(
            self.client.get(reverse("parties"), {"type": "customer"}).status_code,
            403,
        )

    def test_supplier_navigation_is_hidden_when_inventory_is_disabled(self):
        self.client.force_login(self.combined_user)
        SystemSetting.objects.filter(company=self.company).update(
            inventory_enabled=False,
        )

        response = self.client.get(
            reverse("parties"),
            {"type": "customer"},
        )

        self.assertNotContains(
            response,
            f'href="{reverse("parties")}?type=supplier"',
        )
        self.assertEqual(
            self.client.get(
                reverse("parties"),
                {"type": "supplier"},
            ).status_code,
            404,
        )

    def test_customer_create_cannot_create_or_convert_a_supplier(self):
        self.client.force_login(self.customer_user)

        response = self.client.post(
            f'{reverse("party_create")}?type=customer',
            {
                "party_type": "SUPPLIER",
                "name": "New Customer",
                "is_active": "on",
            },
        )

        self.assertRedirects(
            response,
            f'{reverse("parties")}?type=customer',
        )
        created_party = Party.objects.get(name="New Customer")
        self.assertEqual(created_party.party_type, "CUSTOMER")
        self.assertEqual(
            self.client.get(
                reverse("party_create"),
                {"type": "supplier"},
            ).status_code,
            403,
        )

    def test_database_rejects_shared_customer_supplier_type(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Party.objects.create(
                    company=self.company,
                    party_type="BOTH",
                    name="Shared Record",
                )
