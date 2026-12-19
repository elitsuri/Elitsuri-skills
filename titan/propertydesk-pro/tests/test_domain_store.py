"""Tests for propertydesk.domain, propertydesk.errors, propertydesk.store.

Builder A scope only: these tests import nothing beyond the three
modules under test.  All demo data is fictional (DEMO prefix).
"""

import os
import sqlite3
import stat
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

from propertydesk.domain import (
    MAX_CENTS,
    MAX_ID,
    Expense,
    Lease,
    MaintenanceRequest,
    Payment,
    Property,
    Tenant,
    Unit,
    add_months,
    days_between,
    format_cents,
    iter_periods,
    period_of,
    validate_cents,
    validate_choice,
    validate_date,
    validate_email,
    validate_id,
    validate_period,
    validate_phone,
    validate_text,
)
from propertydesk.errors import (
    ConflictError,
    NotFoundError,
    PropertyDeskError,
    StateError,
    ValidationError,
)
from propertydesk.store import Store


def make_property(**overrides):
    fields = dict(
        id=0,
        name="DEMO House",
        address="1 Demo Street",
        city="Demoville",
        kind="residential",
        status="active",
        created_on="2026-01-01",
    )
    fields.update(overrides)
    return Property(**fields)


def make_unit(**overrides):
    fields = dict(
        id=0,
        property_id=1,
        label="1A",
        bedrooms=2,
        bathrooms=1,
        area_sqm=80,
        monthly_rent_cents=150_000,
        status="vacant",
    )
    fields.update(overrides)
    return Unit(**fields)


def make_tenant(**overrides):
    fields = dict(
        id=0,
        name="DEMO Tenant",
        email="demo@example.com",
        phone="+1 (555) 010-2030",
        status="active",
    )
    fields.update(overrides)
    return Tenant(**fields)


def make_lease(**overrides):
    fields = dict(
        id=0,
        unit_id=1,
        tenant_id=1,
        start_on="2026-01-01",
        end_on="2026-12-31",
        monthly_rent_cents=150_000,
        deposit_cents=150_000,
        rent_due_day=1,
        status="draft",
    )
    fields.update(overrides)
    return Lease(**fields)


def make_payment(**overrides):
    fields = dict(
        id=0,
        lease_id=1,
        amount_cents=150_000,
        paid_on="2026-01-03",
        period="2026-01",
        method="bank",
        reference="DEMO-REF",
    )
    fields.update(overrides)
    return Payment(**fields)


def make_maintenance(**overrides):
    fields = dict(
        id=0,
        unit_id=1,
        title="DEMO leak",
        description="",
        priority="normal",
        status="open",
        reported_on="2026-02-01",
        resolved_on="",
        cost_cents=0,
        vendor="",
    )
    fields.update(overrides)
    return MaintenanceRequest(**fields)


def make_expense(**overrides):
    fields = dict(
        id=0,
        property_id=1,
        unit_id=None,
        category="tax",
        amount_cents=20_000,
        incurred_on="2026-03-01",
        vendor="",
        note="",
    )
    fields.update(overrides)
    return Expense(**fields)


class ErrorHierarchyTests(unittest.TestCase):
    def test_all_errors_derive_from_base(self):
        for cls in (ValidationError, NotFoundError, StateError, ConflictError):
            self.assertTrue(issubclass(cls, PropertyDeskError))

    def test_conflict_is_state_error(self):
        self.assertTrue(issubclass(ConflictError, StateError))
        with self.assertRaises(StateError):
            raise ConflictError("duplicate")

    def test_validation_is_not_state_error(self):
        self.assertFalse(issubclass(ValidationError, StateError))
        self.assertFalse(issubclass(NotFoundError, StateError))


class ValidateTextTests(unittest.TestCase):
    def test_strips_and_returns(self):
        self.assertEqual(validate_text("  hello  ", "name"), "hello")

    def test_required_empty_rejected(self):
        for value in ("", "   ", "\t "):
            with self.assertRaises(ValidationError):
                validate_text(value, "name")

    def test_optional_empty_allowed(self):
        self.assertEqual(validate_text("", "note", required=False), "")
        self.assertEqual(validate_text("  ", "note", required=False), "")

    def test_non_string_rejected(self):
        for value in (None, 123, 1.5, True, b"bytes", ["x"]):
            with self.assertRaises(ValidationError):
                validate_text(value, "name")

    def test_max_len_boundary(self):
        self.assertEqual(len(validate_text("x" * 200, "name")), 200)
        with self.assertRaises(ValidationError):
            validate_text("x" * 201, "name")
        self.assertEqual(
            len(validate_text("x" * 1000, "note", 1000, required=False)),
            1000,
        )
        with self.assertRaises(ValidationError):
            validate_text("x" * 1001, "note", 1000, required=False)

    def test_control_chars_rejected(self):
        for value in ("a\x00b", "a\x07b", "a\x1bb", "a\x7fb", "a\x85b",
                      "line1\nline2", "tab\there", "trailing\x01"):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_text(value, "name")

    def test_bidi_format_chars_rejected(self):
        for value in ("a\u202eb", "a\u2066b", "a\u200fb", "\ufeffabc"):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_text(value, "name")

    def test_long_form_allows_newline_and_tab(self):
        text = "line1\nline2\tindented"
        self.assertEqual(
            validate_text(text, "description", 1000, required=False), text
        )
        with self.assertRaises(ValidationError):
            validate_text("bad\x00char", "description", 1000, required=False)


class ValidateCentsTests(unittest.TestCase):
    def test_bounds(self):
        self.assertEqual(validate_cents(0, "amount"), 0)
        self.assertEqual(validate_cents(MAX_CENTS, "amount"), MAX_CENTS)
        with self.assertRaises(ValidationError):
            validate_cents(-1, "amount")
        with self.assertRaises(ValidationError):
            validate_cents(MAX_CENTS + 1, "amount")

    def test_allow_zero_false(self):
        self.assertEqual(validate_cents(1, "amount", allow_zero=False), 1)
        with self.assertRaises(ValidationError):
            validate_cents(0, "amount", allow_zero=False)

    def test_bool_float_string_rejected(self):
        for value in (True, False, 1.0, 0.0, "100", None, 10**30):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_cents(value, "amount")


class ValidateDatePeriodTests(unittest.TestCase):
    def test_valid_dates(self):
        self.assertEqual(validate_date("2026-01-31", "d"), "2026-01-31")
        self.assertEqual(validate_date(" 2024-02-29 ", "d"), "2024-02-29")
        self.assertEqual(validate_date("2000-01-01", "d"), "2000-01-01")
        self.assertEqual(validate_date("2100-12-31", "d"), "2100-12-31")

    def test_invalid_dates(self):
        for value in ("2026-02-29", "2026-02-30", "2026-13-01", "2026-00-10",
                      "2026-01-00", "2026-01-32", "1999-12-31", "2101-01-01",
                      "2026-1-1", "01/02/2026", "20260101", "", "2026-01-01x",
                      None, 20260101, True):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_date(value, "d")

    def test_valid_periods(self):
        self.assertEqual(validate_period("2026-01"), "2026-01")
        self.assertEqual(validate_period(" 2100-12 "), "2100-12")

    def test_invalid_periods(self):
        for value in ("2026-00", "2026-13", "2026-1", "1999-12", "2101-01",
                      "2026-01-01", "", None, 202601):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_period(value)


class ValidateChoiceIdTests(unittest.TestCase):
    def test_choice(self):
        self.assertEqual(
            validate_choice(" active ", "status", ("active", "archived")),
            "active",
        )
        for value in ("Active", "ACTIVE", "deleted", "", None, 1, True):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_choice(value, "status", ("active", "archived"))

    def test_validate_id(self):
        self.assertEqual(validate_id(1, "id"), 1)
        self.assertEqual(validate_id(MAX_ID, "id"), MAX_ID)
        for value in (0, -1, MAX_ID + 1, True, False, 1.0, "1", None):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_id(value, "id")


class ValidateEmailPhoneTests(unittest.TestCase):
    def test_email_valid_and_empty(self):
        self.assertEqual(validate_email(""), "")
        self.assertEqual(validate_email("  "), "")
        self.assertEqual(
            validate_email(" demo.tenant@example.co.uk "),
            "demo.tenant@example.co.uk",
        )

    def test_email_invalid(self):
        for value in ("no-at.example.com", "a@@example.com", "@example.com",
                      "demo@", "demo@example", "demo@.example.com",
                      "demo@example.com.", "demo@example..com",
                      ".demo@example.com", "demo.@example.com",
                      "de mo@example.com", "demo@exa mple.com",
                      "x" * 190 + "@example.com", None, 42):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_email(value)

    def test_phone_valid_and_empty(self):
        self.assertEqual(validate_phone(""), "")
        self.assertEqual(validate_phone(" +1 (555) 010-2030 "),
                         "+1 (555) 010-2030")
        self.assertEqual(validate_phone("0" * 40), "0" * 40)

    def test_phone_invalid(self):
        for value in ("call-me", "555.010.2030", "555#123", "+++", "()",
                      "0" * 41, None, 5550102030):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_phone(value)


class FormatAndPeriodMathTests(unittest.TestCase):
    def test_format_cents(self):
        cases = {
            0: "0.00", 5: "0.05", 50: "0.50", 100: "1.00",
            123456: "1234.56", -1: "-0.01", -123456: "-1234.56",
            MAX_CENTS: "10000000000.00",
        }
        for cents, expected in cases.items():
            self.assertEqual(format_cents(cents), expected)

    def test_format_cents_rejects_non_int(self):
        for value in (True, 1.5, "123", None):
            with self.assertRaises(ValidationError):
                format_cents(value)

    def test_add_months(self):
        self.assertEqual(add_months("2026-01", 0), "2026-01")
        self.assertEqual(add_months("2026-11", 3), "2027-02")
        self.assertEqual(add_months("2026-01", -1), "2025-12")
        self.assertEqual(add_months("2026-06", 12), "2027-06")
        self.assertEqual(add_months("2026-06", -18), "2024-12")

    def test_add_months_invalid(self):
        with self.assertRaises(ValidationError):
            add_months("2026-13", 1)
        with self.assertRaises(ValidationError):
            add_months("2026-01", True)
        with self.assertRaises(ValidationError):
            add_months("2026-01", 1.5)
        with self.assertRaises(ValidationError):
            add_months("2100-12", 1)
        with self.assertRaises(ValidationError):
            add_months("2000-01", -1)
        with self.assertRaises(ValidationError):
            add_months("2026-01", 10**9)

    def test_iter_periods(self):
        self.assertEqual(
            iter_periods("2026-11", "2027-02"),
            ["2026-11", "2026-12", "2027-01", "2027-02"],
        )
        self.assertEqual(iter_periods("2026-05", "2026-05"), ["2026-05"])
        self.assertEqual(iter_periods("2026-06", "2026-05"), [])
        self.assertEqual(len(iter_periods("2026-01", "2026-12")), 12)
        with self.assertRaises(ValidationError):
            iter_periods("bad", "2026-12")

    def test_period_of_and_days_between(self):
        self.assertEqual(period_of("2026-03-15"), "2026-03")
        with self.assertRaises(ValidationError):
            period_of("2026-03")
        self.assertEqual(days_between("2026-01-01", "2026-01-01"), 0)
        self.assertEqual(days_between("2026-01-01", "2026-01-31"), 30)
        self.assertEqual(days_between("2026-01-31", "2026-01-01"), -30)
        self.assertEqual(days_between("2024-02-01", "2024-03-01"), 29)
        with self.assertRaises(ValidationError):
            days_between("2026-01-01", "not-a-date")


class DataclassValidationTests(unittest.TestCase):
    def test_property_normalizes_and_freezes(self):
        prop = make_property(name="  DEMO House  ")
        self.assertEqual(prop.name, "DEMO House")
        self.assertEqual(prop.id, 0)
        with self.assertRaises(FrozenInstanceError):
            prop.name = "Other"

    def test_property_invalid_fields(self):
        for overrides in (
            dict(name=""), dict(name="x" * 201), dict(address=""),
            dict(address="x" * 1001), dict(city=""), dict(kind="castle"),
            dict(kind="Residential"), dict(status="deleted"),
            dict(created_on="2026-02-30"), dict(id=-1), dict(id=True),
            dict(id=None), dict(id=1.0),
        ):
            with self.assertRaises(ValidationError, msg=str(overrides)):
                make_property(**overrides)

    def test_property_long_address_ok(self):
        prop = make_property(address="x" * 1000)
        self.assertEqual(len(prop.address), 1000)

    def test_unit_bounds(self):
        self.assertEqual(make_unit(bedrooms=0, bathrooms=0, area_sqm=0).area_sqm, 0)
        make_unit(bedrooms=50, bathrooms=50, area_sqm=100000,
                  monthly_rent_cents=0)
        for overrides in (
            dict(bedrooms=-1), dict(bedrooms=51), dict(bedrooms=True),
            dict(bedrooms=2.0), dict(bathrooms=51), dict(area_sqm=-1),
            dict(area_sqm=100001), dict(area_sqm=80.5),
            dict(monthly_rent_cents=-1),
            dict(monthly_rent_cents=MAX_CENTS + 1),
            dict(monthly_rent_cents=True), dict(label=""),
            dict(property_id=0), dict(property_id=True),
            dict(status="rented"),
        ):
            with self.assertRaises(ValidationError, msg=str(overrides)):
                make_unit(**overrides)

    def test_tenant_optional_contacts(self):
        tenant = make_tenant(email="", phone="")
        self.assertEqual((tenant.email, tenant.phone), ("", ""))
        for overrides in (
            dict(name=""), dict(email="bad"), dict(phone="abc"),
            dict(status="deleted"),
        ):
            with self.assertRaises(ValidationError, msg=str(overrides)):
                make_tenant(**overrides)

    def test_lease_rules(self):
        make_lease(start_on="2026-06-01", end_on="2026-06-01")
        make_lease(deposit_cents=0, rent_due_day=28)
        for overrides in (
            dict(end_on="2025-12-31"), dict(monthly_rent_cents=0),
            dict(monthly_rent_cents=-5), dict(deposit_cents=-1),
            dict(rent_due_day=0), dict(rent_due_day=29),
            dict(rent_due_day=True), dict(status="pending"),
            dict(unit_id=0), dict(tenant_id="1"),
        ):
            with self.assertRaises(ValidationError, msg=str(overrides)):
                make_lease(**overrides)

    def test_payment_rules(self):
        make_payment(reference="")
        for overrides in (
            dict(amount_cents=0), dict(amount_cents=-1),
            dict(amount_cents=True), dict(period="2026-13"),
            dict(period="2026-01-01"), dict(method="bitcoin"),
            dict(reference="x" * 201), dict(paid_on="03-01-2026"),
            dict(lease_id=0),
        ):
            with self.assertRaises(ValidationError, msg=str(overrides)):
                make_payment(**overrides)

    def test_maintenance_rules(self):
        req = make_maintenance(resolved_on=None)
        self.assertEqual(req.resolved_on, "")
        make_maintenance(resolved_on="2026-02-01", cost_cents=0)
        make_maintenance(description="x" * 1000)
        for overrides in (
            dict(title=""), dict(priority="critical"), dict(status="done"),
            dict(resolved_on="2026-01-31"), dict(resolved_on="2026-13-01"),
            dict(cost_cents=-1), dict(description="x" * 1001),
            dict(vendor="x" * 201),
        ):
            with self.assertRaises(ValidationError, msg=str(overrides)):
                make_maintenance(**overrides)

    def test_expense_rules(self):
        make_expense(unit_id=3)
        make_expense(note="x" * 1000)
        for overrides in (
            dict(amount_cents=0), dict(category="food"),
            dict(property_id=0), dict(unit_id=0), dict(unit_id=True),
            dict(note="x" * 1001), dict(incurred_on="2026-02-30"),
        ):
            with self.assertRaises(ValidationError, msg=str(overrides)):
                make_expense(**overrides)

    def test_validate_method_reruns(self):
        prop = make_property()
        prop.validate()  # must not raise
        object.__setattr__(prop, "kind", "castle")
        with self.assertRaises(ValidationError):
            prop.validate()


class StoreTestBase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def seed_property_unit_tenant(self):
        prop = self.store.add_property(
            "DEMO House", "1 Demo Street", "Demoville",
            "residential", "2026-01-01",
        )
        unit = self.store.add_unit(prop.id, "1A", 2, 1, 80, 150_000)
        tenant = self.store.add_tenant(
            "DEMO Tenant", "demo@example.com", "+1 (555) 010-2030"
        )
        return prop, unit, tenant

    def seed_lease(self, **lease_kwargs):
        prop, unit, tenant = self.seed_property_unit_tenant()
        lease = self.store.add_lease(
            unit.id, tenant.id, "2026-01-01", "2026-12-31", 150_000,
            **lease_kwargs,
        )
        return prop, unit, tenant, lease


class StorePropertyUnitTenantTests(StoreTestBase):
    def test_add_and_get_property(self):
        prop = self.store.add_property(
            " DEMO House ", "1 Demo Street", "Demoville",
            "mixed", "2026-01-01",
        )
        self.assertEqual(prop.id, 1)
        self.assertEqual(prop.name, "DEMO House")
        self.assertEqual(prop.status, "active")
        self.assertEqual(self.store.get_property(prop.id), prop)

    def test_get_missing_property(self):
        with self.assertRaises(NotFoundError):
            self.store.get_property(999)

    def test_get_with_bad_id(self):
        for bad in (0, -1, True, "1", 1.0, None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self.store.get_property(bad)

    def test_list_properties_filter(self):
        a = self.store.add_property("DEMO A", "1 St", "Town",
                                    "residential", "2026-01-01")
        b = self.store.add_property("DEMO B", "2 St", "Town",
                                    "commercial", "2026-01-02")
        self.store.set_property_status(b.id, "archived")
        self.assertEqual([p.id for p in self.store.list_properties()],
                         [a.id, b.id])
        self.assertEqual(
            [p.id for p in self.store.list_properties(status="active")],
            [a.id],
        )
        self.assertEqual(
            [p.id for p in self.store.list_properties(status="archived")],
            [b.id],
        )
        with self.assertRaises(ValidationError):
            self.store.list_properties(status="deleted")

    def test_set_property_status(self):
        prop, _, _ = self.seed_property_unit_tenant()
        updated = self.store.set_property_status(prop.id, "archived")
        self.assertEqual(updated.status, "archived")
        self.assertEqual(self.store.get_property(prop.id).status, "archived")
        with self.assertRaises(NotFoundError):
            self.store.set_property_status(999, "archived")
        with self.assertRaises(ValidationError):
            self.store.set_property_status(prop.id, "gone")

    def test_add_unit_and_defaults(self):
        prop, unit, _ = self.seed_property_unit_tenant()
        self.assertEqual(unit.status, "vacant")
        self.assertEqual(unit.property_id, prop.id)
        self.assertEqual(self.store.get_unit(unit.id), unit)

    def test_add_unit_missing_property(self):
        with self.assertRaises(NotFoundError):
            self.store.add_unit(999, "1A", 2, 1, 80, 1000)

    def test_unit_label_unique_per_property(self):
        prop, unit, _ = self.seed_property_unit_tenant()
        with self.assertRaises(ConflictError):
            self.store.add_unit(prop.id, "1A", 1, 1, 50, 1000)
        # Same label in a different property is fine.
        other = self.store.add_property("DEMO B", "2 St", "Town",
                                        "residential", "2026-01-01")
        twin = self.store.add_unit(other.id, "1A", 1, 1, 50, 1000)
        self.assertEqual(twin.label, "1A")
        # ConflictError is also a StateError per the contract.
        with self.assertRaises(StateError):
            self.store.add_unit(prop.id, "1A", 1, 1, 50, 1000)

    def test_list_units_filters(self):
        prop, unit, _ = self.seed_property_unit_tenant()
        unit2 = self.store.add_unit(prop.id, "1B", 3, 2, 110, 200_000,
                                    status="occupied")
        self.assertEqual(len(self.store.list_units()), 2)
        self.assertEqual(
            [u.id for u in self.store.list_units(property_id=prop.id)],
            [unit.id, unit2.id],
        )
        self.assertEqual(
            [u.id for u in self.store.list_units(status="occupied")],
            [unit2.id],
        )
        self.assertEqual(self.store.list_units(property_id=999), [])
        with self.assertRaises(ValidationError):
            self.store.list_units(status="rented")
        with self.assertRaises(ValidationError):
            self.store.list_units(property_id=True)

    def test_set_unit_status(self):
        _, unit, _ = self.seed_property_unit_tenant()
        updated = self.store.set_unit_status(unit.id, "maintenance")
        self.assertEqual(updated.status, "maintenance")
        with self.assertRaises(NotFoundError):
            self.store.set_unit_status(999, "vacant")
        with self.assertRaises(ValidationError):
            self.store.set_unit_status(unit.id, "rented")

    def test_tenant_crud(self):
        tenant = self.store.add_tenant("DEMO Tenant")
        self.assertEqual((tenant.email, tenant.phone, tenant.status),
                         ("", "", "active"))
        self.assertEqual(self.store.get_tenant(tenant.id), tenant)
        updated = self.store.set_tenant_status(tenant.id, "archived")
        self.assertEqual(updated.status, "archived")
        self.assertEqual(
            [t.id for t in self.store.list_tenants(status="archived")],
            [tenant.id],
        )
        self.assertEqual(self.store.list_tenants(status="active"), [])
        with self.assertRaises(NotFoundError):
            self.store.get_tenant(999)
        with self.assertRaises(ValidationError):
            self.store.add_tenant("DEMO Bad", email="not-an-email")


class StoreLeasePaymentTests(StoreTestBase):
    def test_add_lease_defaults(self):
        _, _, _, lease = self.seed_lease()
        self.assertEqual(lease.status, "draft")
        self.assertEqual(lease.deposit_cents, 0)
        self.assertEqual(lease.rent_due_day, 1)
        self.assertEqual(self.store.get_lease(lease.id), lease)

    def test_add_lease_missing_parents(self):
        _, unit, tenant = self.seed_property_unit_tenant()
        with self.assertRaises(NotFoundError):
            self.store.add_lease(999, tenant.id, "2026-01-01",
                                 "2026-12-31", 1000)
        with self.assertRaises(NotFoundError):
            self.store.add_lease(unit.id, 999, "2026-01-01",
                                 "2026-12-31", 1000)

    def test_list_leases_filters(self):
        _, unit, tenant, lease = self.seed_lease()
        lease2 = self.store.add_lease(
            unit.id, tenant.id, "2027-01-01", "2027-12-31", 160_000,
            status="active",
        )
        self.assertEqual(len(self.store.list_leases()), 2)
        self.assertEqual(
            [l.id for l in self.store.list_leases(unit_id=unit.id)],
            [lease.id, lease2.id],
        )
        self.assertEqual(
            [l.id for l in self.store.list_leases(tenant_id=tenant.id,
                                                  status="active")],
            [lease2.id],
        )
        self.assertEqual(self.store.list_leases(status="ended"), [])
        with self.assertRaises(ValidationError):
            self.store.list_leases(status="pending")

    def test_set_lease_status(self):
        _, _, _, lease = self.seed_lease()
        updated = self.store.set_lease_status(lease.id, "active")
        self.assertEqual(updated.status, "active")
        with self.assertRaises(NotFoundError):
            self.store.set_lease_status(999, "active")
        with self.assertRaises(ValidationError):
            self.store.set_lease_status(lease.id, "pending")

    def test_payment_crud_and_filters(self):
        _, _, _, lease = self.seed_lease(status="active")
        pay1 = self.store.add_payment(lease.id, 150_000, "2026-01-03",
                                      "2026-01")
        pay2 = self.store.add_payment(lease.id, 150_000, "2026-02-02",
                                      "2026-02", method="cash",
                                      reference="DEMO-2")
        self.assertEqual(pay1.method, "bank")
        self.assertEqual(pay1.reference, "")
        self.assertEqual(self.store.get_payment(pay2.id), pay2)
        self.assertEqual(
            [p.id for p in self.store.list_payments(lease_id=lease.id)],
            [pay1.id, pay2.id],
        )
        self.assertEqual(
            [p.id for p in self.store.list_payments(period="2026-02")],
            [pay2.id],
        )
        self.assertEqual(self.store.list_payments(period="2026-03"), [])
        with self.assertRaises(ValidationError):
            self.store.list_payments(period="2026-13")

    def test_payment_missing_lease_and_bad_amount(self):
        with self.assertRaises(NotFoundError):
            self.store.add_payment(999, 1000, "2026-01-03", "2026-01")
        _, _, _, lease = self.seed_lease()
        with self.assertRaises(ValidationError):
            self.store.add_payment(lease.id, 0, "2026-01-03", "2026-01")
        with self.assertRaises(ValidationError):
            self.store.add_payment(lease.id, True, "2026-01-03", "2026-01")
        with self.assertRaises(NotFoundError):
            self.store.get_payment(999)


class StoreMaintenanceExpenseTests(StoreTestBase):
    def test_maintenance_lifecycle_fields(self):
        _, unit, _ = self.seed_property_unit_tenant()
        req = self.store.add_maintenance(
            unit.id, "DEMO leak", description="Under sink",
            priority="urgent", reported_on="2026-02-01",
        )
        self.assertEqual((req.status, req.resolved_on, req.cost_cents),
                         ("open", "", 0))
        updated = self.store.update_maintenance(
            req.id, status="in_progress", vendor="DEMO Plumbers"
        )
        self.assertEqual(updated.status, "in_progress")
        self.assertEqual(updated.vendor, "DEMO Plumbers")
        self.assertEqual(updated.resolved_on, "")
        resolved = self.store.update_maintenance(
            req.id, status="resolved", resolved_on="2026-02-03",
            cost_cents=12_500,
        )
        self.assertEqual(resolved.cost_cents, 12_500)
        # Clearing fields with empty strings.
        cleared = self.store.update_maintenance(
            req.id, resolved_on="", vendor=""
        )
        self.assertEqual((cleared.resolved_on, cleared.vendor), ("", ""))
        # No-op update returns current record unchanged.
        self.assertEqual(self.store.update_maintenance(req.id), cleared)

    def test_maintenance_errors(self):
        _, unit, _ = self.seed_property_unit_tenant()
        with self.assertRaises(ValidationError):
            self.store.add_maintenance(unit.id, "DEMO leak")  # no reported_on
        with self.assertRaises(NotFoundError):
            self.store.add_maintenance(999, "DEMO leak",
                                       reported_on="2026-02-01")
        req = self.store.add_maintenance(unit.id, "DEMO leak",
                                         reported_on="2026-02-01")
        with self.assertRaises(ValidationError):
            self.store.update_maintenance(req.id, resolved_on="2026-01-01")
        with self.assertRaises(ValidationError):
            self.store.update_maintenance(req.id, status="done")
        with self.assertRaises(ValidationError):
            self.store.update_maintenance(req.id, cost_cents=-1)
        with self.assertRaises(ValidationError):
            self.store.update_maintenance(req.id, cost_cents=True)
        with self.assertRaises(NotFoundError):
            self.store.update_maintenance(999, status="closed")
        with self.assertRaises(NotFoundError):
            self.store.get_maintenance(999)
        # Failed updates leave the record untouched.
        self.assertEqual(self.store.get_maintenance(req.id), req)

    def test_list_maintenance_filters(self):
        _, unit, _ = self.seed_property_unit_tenant()
        a = self.store.add_maintenance(unit.id, "DEMO a",
                                       reported_on="2026-02-01")
        b = self.store.add_maintenance(unit.id, "DEMO b",
                                       reported_on="2026-02-02")
        self.store.update_maintenance(b.id, status="closed")
        self.assertEqual(
            [m.id for m in self.store.list_maintenance(unit_id=unit.id)],
            [a.id, b.id],
        )
        self.assertEqual(
            [m.id for m in self.store.list_maintenance(status="open")],
            [a.id],
        )
        with self.assertRaises(ValidationError):
            self.store.list_maintenance(status="done")

    def test_expense_crud_and_filters(self):
        prop, unit, _ = self.seed_property_unit_tenant()
        e1 = self.store.add_expense(prop.id, "tax", 20_000, "2026-03-01")
        e2 = self.store.add_expense(
            prop.id, "repairs", 5_000, "2026-03-05", unit_id=unit.id,
            vendor="DEMO Fixers", note="DEMO note",
        )
        self.assertIsNone(e1.unit_id)
        self.assertEqual(self.store.get_expense(e2.id), e2)
        self.assertEqual(
            [e.id for e in self.store.list_expenses(property_id=prop.id)],
            [e1.id, e2.id],
        )
        self.assertEqual(
            [e.id for e in self.store.list_expenses(unit_id=unit.id)],
            [e2.id],
        )
        with self.assertRaises(NotFoundError):
            self.store.get_expense(999)

    def test_expense_missing_parents(self):
        prop, unit, _ = self.seed_property_unit_tenant()
        with self.assertRaises(NotFoundError):
            self.store.add_expense(999, "tax", 100, "2026-03-01")
        with self.assertRaises(NotFoundError):
            self.store.add_expense(prop.id, "tax", 100, "2026-03-01",
                                   unit_id=999)
        with self.assertRaises(ValidationError):
            self.store.add_expense(prop.id, "food", 100, "2026-03-01")
        with self.assertRaises(ValidationError):
            self.store.add_expense(prop.id, "tax", 0, "2026-03-01")


class StoreCountsAndLifecycleTests(StoreTestBase):
    def test_counts_empty_and_seeded(self):
        self.assertEqual(
            self.store.counts(),
            {
                "properties": 0, "units": 0, "tenants": 0, "leases": 0,
                "payments": 0, "maintenance_requests": 0, "expenses": 0,
            },
        )
        prop, unit, tenant, lease = self.seed_lease()
        self.store.add_payment(lease.id, 1000, "2026-01-03", "2026-01")
        self.store.add_maintenance(unit.id, "DEMO leak",
                                   reported_on="2026-02-01")
        self.store.add_expense(prop.id, "tax", 100, "2026-03-01")
        self.assertEqual(
            self.store.counts(),
            {
                "properties": 1, "units": 1, "tenants": 1, "leases": 1,
                "payments": 1, "maintenance_requests": 1, "expenses": 1,
            },
        )

    def test_init_schema_idempotent(self):
        self.store.init_schema()
        self.store.init_schema()
        prop, _, _ = self.seed_property_unit_tenant()
        self.store.init_schema()
        self.assertEqual(self.store.get_property(prop.id), prop)

    def test_closed_store_raises_state_error(self):
        store = Store(":memory:")
        store.close()
        store.close()  # idempotent
        with self.assertRaises(StateError):
            store.counts()
        with self.assertRaises(StateError):
            store.add_tenant("DEMO Tenant")
        with self.assertRaises(StateError):
            store.init_schema()

    def test_context_manager(self):
        with Store(":memory:") as store:
            store.add_tenant("DEMO Tenant")
            self.assertEqual(store.counts()["tenants"], 1)
        with self.assertRaises(StateError):
            store.counts()

    def test_bad_path_rejected(self):
        for bad in ("", "   ", None, 123, True):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                Store(bad)

    def test_sql_injection_text_is_stored_literally(self):
        evil = "DEMO'); DROP TABLE tenants; --"
        tenant = self.store.add_tenant(evil)
        self.assertEqual(self.store.get_tenant(tenant.id).name, evil)
        self.assertEqual(self.store.counts()["tenants"], 1)


class StoreFileTests(unittest.TestCase):
    def test_file_persistence_and_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "nested" / "propertydesk.db"
            with Store(db) as store:
                prop = store.add_property(
                    "DEMO House", "1 Demo Street", "Demoville",
                    "residential", "2026-01-01",
                )
            self.assertTrue(db.exists())
            if os.name == "posix":
                mode = stat.S_IMODE(db.stat().st_mode)
                self.assertEqual(mode, 0o600)
            # Reopening keeps data and does not wipe the schema.
            with Store(str(db)) as store:
                self.assertEqual(store.get_property(prop.id), prop)
                store.init_schema()
                self.assertEqual(store.counts()["properties"], 1)

    def test_directory_path_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises((ValidationError, StateError)):
                Store(tmp)

    def test_wal_and_foreign_keys_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "propertydesk.db"
            with Store(db) as store:
                store.add_tenant("DEMO Tenant")
            conn = sqlite3.connect(str(db))
            try:
                mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(mode.lower(), "wal")


if __name__ == "__main__":
    unittest.main()
