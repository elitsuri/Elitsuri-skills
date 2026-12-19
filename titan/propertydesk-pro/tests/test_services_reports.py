"""Tests for propertydesk.services and propertydesk.reports.

Stdlib unittest only, temp-dir SQLite stores, deterministic dates.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from propertydesk import reports
from propertydesk.errors import (
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)
from propertydesk.reports import escape_md
from propertydesk.services import DEMO_AS_OF, PropertyService
from propertydesk.store import Store


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(str(Path(self._tmp.name) / "test.db"))
        self.store.init_schema()
        self.service = PropertyService(self.store)
        self.prop = self.service.create_property(
            "Maple Court", "1 Example Street", "Example City",
            "residential", "2026-01-01",
        )
        self.unit = self.service.create_unit(
            self.prop.id, "A1", 2, 1, 70, 120000
        )
        self.tenant = self.service.create_tenant("Tenant One")

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def make_unit(self, label="A2", rent=100000, property_id=None,
                  status="vacant"):
        return self.service.create_unit(
            property_id or self.prop.id, label, 1, 1, 50, rent,
            status=status,
        )

    def make_tenant(self, name="Tenant Two"):
        return self.service.create_tenant(name)

    def make_lease(self, unit=None, tenant=None, start="2026-01-01",
                   end="2026-06-30", rent=120000, deposit=0, due_day=1,
                   activate=True):
        return self.service.create_lease(
            (unit or self.unit).id, (tenant or self.tenant).id,
            start, end, rent, deposit_cents=deposit,
            rent_due_day=due_day, activate=activate,
        )


class TestPassthroughs(ServiceTestCase):
    def test_create_roundtrip(self):
        self.assertEqual(self.prop.name, "Maple Court")
        self.assertEqual(self.unit.label, "A1")
        self.assertEqual(self.unit.status, "vacant")
        self.assertEqual(self.tenant.status, "active")

    def test_service_requires_store(self):
        with self.assertRaises(ValidationError):
            PropertyService(None)

    def test_create_unit_missing_property(self):
        with self.assertRaises(NotFoundError):
            self.service.create_unit(9999, "X1", 1, 1, 40, 50000)

    def test_create_unit_bool_property_id(self):
        with self.assertRaises(ValidationError):
            self.service.create_unit(True, "X1", 1, 1, 40, 50000)


class TestCreateLease(ServiceTestCase):
    def test_activate_sets_occupied(self):
        lease = self.make_lease()
        self.assertEqual(lease.status, "active")
        self.assertEqual(self.store.get_unit(self.unit.id).status, "occupied")

    def test_draft_leaves_unit_vacant(self):
        lease = self.make_lease(activate=False)
        self.assertEqual(lease.status, "draft")
        self.assertEqual(self.store.get_unit(self.unit.id).status, "vacant")

    def test_overlap_same_dates_conflict(self):
        self.make_lease()
        with self.assertRaises(ConflictError):
            self.make_lease(tenant=self.make_tenant())

    def test_overlap_inclusive_end_equals_start(self):
        self.make_lease(start="2026-01-01", end="2026-06-30")
        with self.assertRaises(ConflictError):
            self.make_lease(tenant=self.make_tenant(),
                            start="2026-06-30", end="2026-12-31")

    def test_overlap_inclusive_start_equals_end(self):
        self.make_lease(start="2026-07-01", end="2026-12-31")
        with self.assertRaises(ConflictError):
            self.make_lease(tenant=self.make_tenant(),
                            start="2026-01-01", end="2026-07-01")

    def test_adjacent_day_after_end_ok(self):
        self.make_lease(start="2026-01-01", end="2026-06-30")
        lease = self.make_lease(tenant=self.make_tenant(),
                                start="2026-07-01", end="2026-12-31")
        self.assertEqual(lease.status, "active")

    def test_overlap_different_unit_ok(self):
        self.make_lease()
        lease = self.make_lease(unit=self.make_unit())
        self.assertEqual(lease.status, "active")

    def test_overlap_with_draft_ok(self):
        self.make_lease(activate=False)
        lease = self.make_lease(tenant=self.make_tenant())
        self.assertEqual(lease.status, "active")

    def test_draft_overlapping_active_ok(self):
        self.make_lease()
        lease = self.make_lease(tenant=self.make_tenant(), activate=False)
        self.assertEqual(lease.status, "draft")

    def test_overlap_with_ended_ok(self):
        first = self.make_lease()
        self.service.end_lease(first.id)
        lease = self.make_lease(tenant=self.make_tenant())
        self.assertEqual(lease.status, "active")

    def test_archived_tenant_rejected(self):
        self.store.set_tenant_status(self.tenant.id, "archived")
        with self.assertRaises(StateError):
            self.make_lease()

    def test_archived_property_rejected(self):
        self.store.set_property_status(self.prop.id, "archived")
        with self.assertRaises(StateError):
            self.make_lease()

    def test_maintenance_unit_rejected_on_activate(self):
        self.store.set_unit_status(self.unit.id, "maintenance")
        with self.assertRaises(StateError):
            self.make_lease()

    def test_draft_on_maintenance_unit_ok(self):
        self.store.set_unit_status(self.unit.id, "maintenance")
        lease = self.make_lease(activate=False)
        self.assertEqual(lease.status, "draft")
        self.assertEqual(
            self.store.get_unit(self.unit.id).status, "maintenance"
        )

    def test_missing_unit(self):
        with self.assertRaises(NotFoundError):
            self.service.create_lease(
                9999, self.tenant.id, "2026-01-01", "2026-06-30", 1000
            )

    def test_missing_tenant(self):
        with self.assertRaises(NotFoundError):
            self.service.create_lease(
                self.unit.id, 9999, "2026-01-01", "2026-06-30", 1000
            )

    def test_end_before_start(self):
        with self.assertRaises(ValidationError):
            self.make_lease(start="2026-06-01", end="2026-01-01")

    def test_zero_rent_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_lease(rent=0)

    def test_bool_rent_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_lease(rent=True)

    def test_float_rent_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_lease(rent=1200.0)

    def test_negative_deposit_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_lease(deposit=-1)

    def test_due_day_zero_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_lease(due_day=0)

    def test_due_day_29_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_lease(due_day=29)

    def test_activate_must_be_bool(self):
        with self.assertRaises(ValidationError):
            self.make_lease(activate=1)

    def test_bad_dates_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_lease(start="2026-02-30")
        with self.assertRaises(ValidationError):
            self.make_lease(start=20260101)


class TestActivateEndLease(ServiceTestCase):
    def test_activate_draft(self):
        lease = self.make_lease(activate=False)
        activated = self.service.activate_lease(lease.id)
        self.assertEqual(activated.status, "active")
        self.assertEqual(self.store.get_unit(self.unit.id).status, "occupied")

    def test_activate_active_rejected(self):
        lease = self.make_lease()
        with self.assertRaises(StateError):
            self.service.activate_lease(lease.id)

    def test_activate_ended_rejected(self):
        lease = self.make_lease(activate=False)
        self.service.end_lease(lease.id)
        with self.assertRaises(StateError):
            self.service.activate_lease(lease.id)

    def test_activate_conflict(self):
        draft = self.make_lease(activate=False)
        self.make_lease(tenant=self.make_tenant())
        with self.assertRaises(ConflictError):
            self.service.activate_lease(draft.id)

    def test_activate_maintenance_unit_rejected(self):
        lease = self.make_lease(activate=False)
        self.store.set_unit_status(self.unit.id, "maintenance")
        with self.assertRaises(StateError):
            self.service.activate_lease(lease.id)

    def test_activate_missing(self):
        with self.assertRaises(NotFoundError):
            self.service.activate_lease(9999)

    def test_end_active_vacates_unit(self):
        lease = self.make_lease()
        ended = self.service.end_lease(lease.id)
        self.assertEqual(ended.status, "ended")
        self.assertEqual(self.store.get_unit(self.unit.id).status, "vacant")

    def test_end_terminated(self):
        lease = self.make_lease()
        ended = self.service.end_lease(lease.id, terminated=True)
        self.assertEqual(ended.status, "terminated")
        self.assertEqual(self.store.get_unit(self.unit.id).status, "vacant")

    def test_end_draft(self):
        lease = self.make_lease(activate=False)
        ended = self.service.end_lease(lease.id)
        self.assertEqual(ended.status, "ended")
        self.assertEqual(self.store.get_unit(self.unit.id).status, "vacant")

    def test_end_already_ended_rejected(self):
        lease = self.make_lease()
        self.service.end_lease(lease.id)
        with self.assertRaises(StateError):
            self.service.end_lease(lease.id)

    def test_end_with_other_active_lease_keeps_occupied(self):
        first = self.make_lease(start="2026-01-01", end="2026-06-30")
        self.make_lease(tenant=self.make_tenant(),
                        start="2026-07-01", end="2026-12-31")
        self.service.end_lease(first.id)
        self.assertEqual(self.store.get_unit(self.unit.id).status, "occupied")

    def test_end_keeps_maintenance_status(self):
        lease = self.make_lease()
        self.store.set_unit_status(self.unit.id, "maintenance")
        self.service.end_lease(lease.id)
        self.assertEqual(
            self.store.get_unit(self.unit.id).status, "maintenance"
        )


class TestPayments(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.lease = self.make_lease()

    def test_period_defaults_to_paid_on(self):
        payment = self.service.record_payment(
            self.lease.id, 120000, "2026-02-03"
        )
        self.assertEqual(payment.period, "2026-02")

    def test_explicit_period_other_month(self):
        payment = self.service.record_payment(
            self.lease.id, 120000, "2026-02-03", period="2026-01"
        )
        self.assertEqual(payment.period, "2026-01")

    def test_period_before_lease_rejected(self):
        with self.assertRaises(ValidationError):
            self.service.record_payment(
                self.lease.id, 1000, "2025-12-31", period="2025-12"
            )

    def test_period_after_lease_rejected(self):
        with self.assertRaises(ValidationError):
            self.service.record_payment(
                self.lease.id, 1000, "2026-07-01", period="2026-07"
            )

    def test_period_boundaries_allowed(self):
        self.service.record_payment(
            self.lease.id, 1000, "2026-01-01", period="2026-01"
        )
        self.service.record_payment(
            self.lease.id, 1000, "2026-06-30", period="2026-06"
        )

    def test_draft_lease_payment_rejected(self):
        draft = self.make_lease(unit=self.make_unit(), activate=False)
        with self.assertRaises(StateError):
            self.service.record_payment(draft.id, 1000, "2026-02-01")

    def test_ended_lease_payment_allowed(self):
        self.service.end_lease(self.lease.id)
        payment = self.service.record_payment(
            self.lease.id, 120000, "2026-06-01"
        )
        self.assertEqual(payment.amount_cents, 120000)

    def test_bad_amounts_rejected(self):
        for amount in (0, -5, True, 10.5, "1000"):
            with self.subTest(amount=amount):
                with self.assertRaises(ValidationError):
                    self.service.record_payment(
                        self.lease.id, amount, "2026-02-01"
                    )

    def test_bad_method_rejected(self):
        with self.assertRaises(ValidationError):
            self.service.record_payment(
                self.lease.id, 1000, "2026-02-01", method="bitcoin"
            )

    def test_missing_lease(self):
        with self.assertRaises(NotFoundError):
            self.service.record_payment(9999, 1000, "2026-02-01")

    def test_overpayment_is_credit(self):
        self.service.record_payment(self.lease.id, 300000, "2026-01-01")
        balance = self.service.lease_balance(self.lease.id, "2026-01-31")
        self.assertEqual(balance["balance_cents"], 180000)
        self.assertEqual(balance["arrears_cents"], 0)


class TestScheduleBalance(ServiceTestCase):
    def test_schedule_rows(self):
        lease = self.make_lease(due_day=5)
        rows = self.service.rent_schedule(lease.id)
        self.assertEqual(len(rows), 6)
        self.assertEqual(
            rows[0],
            {"period": "2026-01", "due_on": "2026-01-05",
             "amount_cents": 120000},
        )
        self.assertEqual(rows[-1]["period"], "2026-06")

    def test_schedule_partial_months_full_rent(self):
        lease = self.make_lease(start="2026-01-15", end="2026-03-10")
        rows = self.service.rent_schedule(lease.id)
        self.assertEqual([r["period"] for r in rows],
                         ["2026-01", "2026-02", "2026-03"])
        self.assertTrue(all(r["amount_cents"] == 120000 for r in rows))

    def test_schedule_due_day_28_february(self):
        lease = self.make_lease(start="2026-01-28", end="2026-03-28",
                                due_day=28)
        rows = self.service.rent_schedule(lease.id)
        self.assertEqual(rows[1]["due_on"], "2026-02-28")

    def test_schedule_single_month(self):
        lease = self.make_lease(start="2026-03-01", end="2026-03-31")
        self.assertEqual(len(self.service.rent_schedule(lease.id)), 1)

    def test_schedule_across_year_boundary(self):
        lease = self.make_lease(start="2026-11-01", end="2027-02-28")
        rows = self.service.rent_schedule(lease.id)
        self.assertEqual([r["period"] for r in rows],
                         ["2026-11", "2026-12", "2027-01", "2027-02"])

    def test_balance_before_first_due(self):
        lease = self.make_lease(due_day=15)
        balance = self.service.lease_balance(lease.id, "2026-01-14")
        self.assertEqual(balance["expected_cents"], 0)
        self.assertEqual(balance["periods_due"], 0)

    def test_balance_on_due_date_inclusive(self):
        lease = self.make_lease(due_day=15)
        balance = self.service.lease_balance(lease.id, "2026-01-15")
        self.assertEqual(balance["expected_cents"], 120000)
        self.assertEqual(balance["arrears_cents"], 120000)
        self.assertEqual(balance["periods_due"], 1)

    def test_balance_partial_payment(self):
        lease = self.make_lease()
        self.service.record_payment(lease.id, 50000, "2026-01-01")
        balance = self.service.lease_balance(lease.id, "2026-02-28")
        self.assertEqual(balance["expected_cents"], 240000)
        self.assertEqual(balance["paid_cents"], 50000)
        self.assertEqual(balance["arrears_cents"], 190000)
        self.assertEqual(balance["balance_cents"], -190000)

    def test_balance_excludes_future_payments(self):
        lease = self.make_lease()
        self.service.record_payment(lease.id, 120000, "2026-03-01",
                                    period="2026-01")
        balance = self.service.lease_balance(lease.id, "2026-01-31")
        self.assertEqual(balance["paid_cents"], 0)
        self.assertEqual(balance["arrears_cents"], 120000)

    def test_balance_bad_as_of(self):
        lease = self.make_lease()
        with self.assertRaises(ValidationError):
            self.service.lease_balance(lease.id, "15/01/2026")


class TestArrearsExpiring(ServiceTestCase):
    def test_arrears_sorted_desc_with_labels(self):
        big = self.make_lease(rent=200000)
        small_unit = self.make_unit()
        small = self.make_lease(unit=small_unit,
                                tenant=self.make_tenant("Tenant Small"),
                                rent=50000)
        self.service.record_payment(small.id, 50000, "2026-01-01")
        rows = self.service.arrears("2026-03-31")
        self.assertEqual([r["lease_id"] for r in rows], [big.id, small.id])
        self.assertEqual(rows[0]["arrears_cents"], 600000)
        self.assertEqual(rows[0]["unit_label"], "A1")
        self.assertEqual(rows[0]["tenant_name"], "Tenant One")
        self.assertEqual(rows[1]["arrears_cents"], 100000)

    def test_arrears_excludes_current_and_draft_includes_ended(self):
        current = self.make_lease()
        for month in ("01", "02", "03"):
            self.service.record_payment(
                current.id, 120000, f"2026-{month}-01"
            )
        self.make_lease(unit=self.make_unit("A2"),
                        tenant=self.make_tenant(), activate=False)
        ended = self.make_lease(unit=self.make_unit("A3"),
                                tenant=self.make_tenant("Tenant Ended"),
                                rent=70000)
        self.service.end_lease(ended.id)
        rows = self.service.arrears("2026-03-31")
        self.assertEqual([r["lease_id"] for r in rows], [ended.id])

    def test_arrears_empty(self):
        self.assertEqual(self.service.arrears("2026-03-31"), [])

    def test_expiring_inclusive_boundaries(self):
        first = self.make_lease(start="2026-01-01", end="2026-06-01")
        last = self.make_lease(unit=self.make_unit("A2"),
                               tenant=self.make_tenant(),
                               start="2026-01-01", end="2026-07-31")
        self.make_lease(unit=self.make_unit("A3"),
                        tenant=self.make_tenant("Tenant Late"),
                        start="2026-01-01", end="2026-08-01")
        self.make_lease(unit=self.make_unit("A4"),
                        tenant=self.make_tenant("Tenant Early"),
                        start="2026-01-01", end="2026-05-31")
        rows = self.service.expiring_leases("2026-06-01", within_days=60)
        self.assertEqual([r["lease_id"] for r in rows], [first.id, last.id])
        self.assertEqual(rows[0]["days_left"], 0)
        self.assertEqual(rows[1]["days_left"], 60)
        self.assertEqual(rows[0]["unit_label"], "A1")

    def test_expiring_excludes_draft_and_ended(self):
        self.make_lease(end="2026-06-15", activate=False)
        ended = self.make_lease(unit=self.make_unit(),
                                tenant=self.make_tenant(), end="2026-06-15")
        self.service.end_lease(ended.id)
        self.assertEqual(self.service.expiring_leases("2026-06-01"), [])

    def test_expiring_sorted_by_end(self):
        later = self.make_lease(end="2026-07-01")
        sooner = self.make_lease(unit=self.make_unit(),
                                 tenant=self.make_tenant(), end="2026-06-10")
        rows = self.service.expiring_leases("2026-06-01", within_days=60)
        self.assertEqual([r["lease_id"] for r in rows],
                         [sooner.id, later.id])

    def test_expiring_within_days_validation(self):
        for value in (-1, True, 1.5, "60"):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    self.service.expiring_leases(
                        "2026-06-01", within_days=value
                    )

    def test_expiring_zero_window(self):
        lease = self.make_lease(end="2026-06-01")
        rows = self.service.expiring_leases("2026-06-01", within_days=0)
        self.assertEqual([r["lease_id"] for r in rows], [lease.id])


class TestVacancyDashboard(ServiceTestCase):
    def test_vacancy_empty_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(str(Path(tmp) / "empty.db"))
            store.init_schema()
            try:
                data = PropertyService(store).vacancy()
            finally:
                store.close()
        self.assertEqual(data["total_units"], 0)
        self.assertEqual(data["vacancy_rate_pct"], 0.0)
        self.assertEqual(data["potential_monthly_rent_cents"], 0)
        self.assertEqual(data["contracted_monthly_rent_cents"], 0)

    def test_vacancy_counts_and_rents(self):
        self.make_lease(rent=110000)  # occupies A1
        self.make_unit("A2", rent=100000)
        self.make_unit("A3", rent=90000, status="maintenance")
        self.make_unit("A4", rent=80000)
        data = self.service.vacancy()
        self.assertEqual(data["total_units"], 4)
        self.assertEqual(data["vacant_units"], 2)
        self.assertEqual(data["occupied_units"], 1)
        self.assertEqual(data["maintenance_units"], 1)
        self.assertEqual(data["vacancy_rate_pct"], 50.0)
        self.assertEqual(data["potential_monthly_rent_cents"], 390000)
        self.assertEqual(data["contracted_monthly_rent_cents"], 110000)

    def test_vacancy_rate_rounding(self):
        self.make_unit("A2")
        self.make_unit("A3")
        data = self.service.vacancy()  # 3 vacant of 3 -> 100.0
        self.assertEqual(data["vacancy_rate_pct"], 100.0)
        self.make_lease()
        data = self.service.vacancy()  # 2 vacant of 3
        self.assertEqual(data["vacancy_rate_pct"], 66.7)

    def test_dashboard_aggregates(self):
        lease = self.make_lease(end="2026-07-15", deposit=240000)
        self.service.report_maintenance(
            self.unit.id, "Leak", priority="urgent",
            reported_on="2026-06-01",
        )
        self.service.report_maintenance(
            self.unit.id, "Paint", priority="low",
            reported_on="2026-06-02",
        )
        data = self.service.dashboard("2026-06-15")
        self.assertEqual(data["as_of"], "2026-06-15")
        self.assertEqual(data["arrears_count"], 1)
        self.assertEqual(data["arrears_total_cents"], 6 * 120000)
        self.assertEqual(data["expiring_count"], 1)
        self.assertEqual(data["open_maintenance_count"], 2)
        self.assertEqual(data["urgent_maintenance_count"], 1)
        self.assertEqual(data["contracted_monthly_rent_cents"], 120000)
        self.assertEqual(data["deposits_held_cents"], 240000)
        self.assertEqual(data["vacancy"]["occupied_units"], 1)
        self.assertIn("counts", data)
        self.assertEqual(lease.status, "active")


class TestMaintenance(ServiceTestCase):
    def report(self, title="Leak", priority="normal",
               reported_on="2026-02-01", unit=None):
        return self.service.report_maintenance(
            (unit or self.unit).id, title, priority=priority,
            reported_on=reported_on,
        )

    def test_report_creates_open(self):
        req = self.report()
        self.assertEqual(req.status, "open")
        self.assertEqual(req.resolved_on, "")

    def test_report_missing_unit(self):
        with self.assertRaises(NotFoundError):
            self.service.report_maintenance(
                9999, "Leak", reported_on="2026-02-01"
            )

    def test_report_bad_priority(self):
        with self.assertRaises(ValidationError):
            self.report(priority="whenever")

    def test_open_sorted_urgent_first_then_oldest(self):
        low = self.report("Low old", priority="low",
                          reported_on="2026-01-01")
        urgent_new = self.report("Urgent new", priority="urgent",
                                 reported_on="2026-03-01")
        urgent_old = self.report("Urgent old", priority="urgent",
                                 reported_on="2026-02-01")
        high = self.report("High", priority="high",
                           reported_on="2026-01-15")
        rows = self.service.open_maintenance()
        self.assertEqual(
            [r.id for r in rows],
            [urgent_old.id, urgent_new.id, high.id, low.id],
        )

    def test_open_excludes_resolved_and_closed(self):
        resolved = self.report("Done")
        self.service.resolve_maintenance(resolved.id, "2026-02-05")
        closed = self.report("Done and closed")
        self.service.resolve_maintenance(closed.id, "2026-02-05")
        self.service.close_maintenance(closed.id)
        open_req = self.report("Still open")
        self.assertEqual(
            [r.id for r in self.service.open_maintenance()], [open_req.id]
        )

    def test_start_then_resolve_then_close(self):
        req = self.report()
        started = self.service.start_maintenance(req.id)
        self.assertEqual(started.status, "in_progress")
        resolved = self.service.resolve_maintenance(
            req.id, "2026-02-10", cost_cents=15000, vendor="Fix Co"
        )
        self.assertEqual(resolved.status, "resolved")
        self.assertEqual(resolved.resolved_on, "2026-02-10")
        self.assertEqual(resolved.cost_cents, 15000)
        self.assertEqual(resolved.vendor, "Fix Co")
        closed = self.service.close_maintenance(req.id)
        self.assertEqual(closed.status, "closed")

    def test_resolve_directly_from_open(self):
        req = self.report()
        resolved = self.service.resolve_maintenance(req.id, "2026-02-01")
        self.assertEqual(resolved.status, "resolved")
        self.assertEqual(resolved.cost_cents, 0)

    def test_resolve_before_reported_rejected(self):
        req = self.report(reported_on="2026-02-10")
        with self.assertRaises(ValidationError):
            self.service.resolve_maintenance(req.id, "2026-02-09")

    def test_resolve_requires_date(self):
        req = self.report()
        with self.assertRaises(ValidationError):
            self.service.transition_maintenance(req.id, "resolved")

    def test_closed_is_terminal(self):
        req = self.report()
        self.service.resolve_maintenance(req.id, "2026-02-05")
        self.service.close_maintenance(req.id)
        for target in ("open", "in_progress", "resolved", "closed"):
            with self.subTest(target=target):
                with self.assertRaises(StateError):
                    self.service.transition_maintenance(
                        req.id, target, resolved_on="2026-02-06"
                    )

    def test_illegal_transitions(self):
        req = self.report()
        with self.assertRaises(StateError):
            self.service.close_maintenance(req.id)  # open -> closed
        self.service.start_maintenance(req.id)
        with self.assertRaises(StateError):
            self.service.close_maintenance(req.id)  # in_progress -> closed
        with self.assertRaises(StateError):
            self.service.start_maintenance(req.id)  # already started
        self.service.resolve_maintenance(req.id, "2026-02-05")
        with self.assertRaises(StateError):
            self.service.resolve_maintenance(req.id, "2026-02-06")
        with self.assertRaises(StateError):
            self.service.start_maintenance(req.id)

    def test_transition_bad_status(self):
        req = self.report()
        with self.assertRaises(ValidationError):
            self.service.transition_maintenance(req.id, "pending")

    def test_resolve_negative_cost_rejected(self):
        req = self.report()
        with self.assertRaises(ValidationError):
            self.service.resolve_maintenance(
                req.id, "2026-02-05", cost_cents=-1
            )

    def test_resolve_missing_request(self):
        with self.assertRaises(NotFoundError):
            self.service.resolve_maintenance(9999, "2026-02-05")


class TestExpensesPnl(ServiceTestCase):
    def test_record_expense_with_unit(self):
        expense = self.service.record_expense(
            self.prop.id, "repairs", 5000, "2026-02-01",
            unit_id=self.unit.id, vendor="Fix Co",
        )
        self.assertEqual(expense.unit_id, self.unit.id)

    def test_expense_unit_of_other_property_rejected(self):
        other = self.service.create_property(
            "Other", "2 Example Street", "Example City", "commercial",
            "2026-01-01",
        )
        with self.assertRaises(ValidationError):
            self.service.record_expense(
                other.id, "repairs", 5000, "2026-02-01",
                unit_id=self.unit.id,
            )

    def test_expense_missing_property_and_unit(self):
        with self.assertRaises(NotFoundError):
            self.service.record_expense(9999, "tax", 5000, "2026-02-01")
        with self.assertRaises(NotFoundError):
            self.service.record_expense(
                self.prop.id, "tax", 5000, "2026-02-01", unit_id=9999
            )

    def test_expense_bad_category_and_amount(self):
        with self.assertRaises(ValidationError):
            self.service.record_expense(
                self.prop.id, "fun", 5000, "2026-02-01"
            )
        with self.assertRaises(ValidationError):
            self.service.record_expense(
                self.prop.id, "tax", 0, "2026-02-01"
            )

    def _pnl_fixture(self):
        lease = self.make_lease(start="2026-01-01", end="2026-12-31",
                                rent=100000)
        for month in ("01", "02", "03"):
            self.service.record_payment(
                lease.id, 100000, f"2026-{month}-01", period=f"2026-{month}"
            )
        self.service.record_expense(
            self.prop.id, "insurance", 10000, "2026-01-15"
        )
        self.service.record_expense(
            self.prop.id, "tax", 99999, "2026-04-15"
        )
        req = self.service.report_maintenance(
            self.unit.id, "Fix", reported_on="2026-02-01"
        )
        self.service.resolve_maintenance(
            req.id, "2026-02-20", cost_cents=5000
        )
        late = self.service.report_maintenance(
            self.unit.id, "Later fix", reported_on="2026-05-01"
        )
        self.service.resolve_maintenance(
            late.id, "2026-05-20", cost_cents=7000
        )
        return lease

    def test_pnl_totals(self):
        self._pnl_fixture()
        data = self.service.property_pnl(self.prop.id, "2026-01", "2026-03")
        self.assertEqual(data["rent_collected_cents"], 300000)
        self.assertEqual(data["expenses_cents"], 10000)
        self.assertEqual(data["maintenance_cost_cents"], 5000)
        self.assertEqual(data["net_cents"], 285000)

    def test_pnl_inclusive_boundaries(self):
        self._pnl_fixture()
        data = self.service.property_pnl(self.prop.id, "2026-04", "2026-05")
        self.assertEqual(data["rent_collected_cents"], 0)
        self.assertEqual(data["expenses_cents"], 99999)
        self.assertEqual(data["maintenance_cost_cents"], 7000)
        self.assertEqual(data["net_cents"], -106999)

    def test_pnl_other_property_isolated(self):
        self._pnl_fixture()
        other = self.service.create_property(
            "Other", "2 Example Street", "Example City", "commercial",
            "2026-01-01",
        )
        data = self.service.property_pnl(other.id, "2026-01", "2026-12")
        self.assertEqual(data["net_cents"], 0)

    def test_pnl_reversed_periods(self):
        with self.assertRaises(ValidationError):
            self.service.property_pnl(self.prop.id, "2026-03", "2026-01")

    def test_pnl_bad_period_and_missing_property(self):
        with self.assertRaises(ValidationError):
            self.service.property_pnl(self.prop.id, "2026-13", "2026-12")
        with self.assertRaises(NotFoundError):
            self.service.property_pnl(9999, "2026-01", "2026-12")


class TestSeedDemo(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(str(Path(self._tmp.name) / "demo.db"))
        self.store.init_schema()
        self.service = PropertyService(self.store)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_seed_shape(self):
        result = self.service.seed_demo()
        self.assertEqual(result["demo_as_of"], DEMO_AS_OF)
        self.assertEqual(result["properties"], 2)
        self.assertEqual(result["units"], 4)
        self.assertEqual(result["tenants"], 3)
        self.assertEqual(result["leases"], 3)
        self.assertEqual(result["maintenance_requests"], 2)
        self.assertEqual(len(self.store.list_properties()), 2)
        self.assertEqual(len(self.store.list_units()), 4)
        self.assertEqual(len(self.store.list_tenants()), 3)
        self.assertEqual(
            len(self.store.list_leases(status="active")), 3
        )
        for prop in self.store.list_properties():
            self.assertTrue(prop.name.startswith("DEMO"))

    def test_seed_exactly_one_lease_in_arrears(self):
        self.service.seed_demo()
        rows = self.service.arrears(DEMO_AS_OF)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["arrears_cents"], 120000)
        self.assertEqual(rows[0]["unit_label"], "DEMO A1")

    def test_seed_vacancy_and_dashboard(self):
        self.service.seed_demo()
        vacancy = self.service.vacancy()
        self.assertEqual(vacancy["vacant_units"], 1)
        self.assertEqual(vacancy["occupied_units"], 3)
        self.assertEqual(vacancy["vacancy_rate_pct"], 25.0)
        self.assertEqual(vacancy["contracted_monthly_rent_cents"], 420000)
        data = self.service.dashboard(DEMO_AS_OF)
        self.assertEqual(data["deposits_held_cents"], 740000)
        self.assertEqual(data["open_maintenance_count"], 1)
        self.assertEqual(data["urgent_maintenance_count"], 1)
        self.assertEqual(data["arrears_total_cents"], 120000)

    def test_seed_second_run_rejected(self):
        self.service.seed_demo()
        with self.assertRaises(StateError):
            self.service.seed_demo()

    def test_seed_refused_when_properties_exist(self):
        self.service.create_property(
            "Existing", "1 Example Street", "Example City",
            "residential", "2026-01-01",
        )
        with self.assertRaises(StateError):
            self.service.seed_demo()


class TestReports(ServiceTestCase):
    def test_dashboard_report(self):
        self.make_lease(deposit=240000)
        text = reports.dashboard_report(self.service, "2026-03-31")
        self.assertIn("# PropertyDesk Pro dashboard - 2026-03-31", text)
        self.assertIn("Total arrears", text)
        self.assertIn("3600.00", text)
        self.assertIn("generated locally", text)

    def test_arrears_report_rows_and_total(self):
        self.make_lease()
        text = reports.arrears_report(self.service, "2026-02-28")
        self.assertIn("Tenant One", text)
        self.assertIn("2400.00", text)
        self.assertIn("**Total**", text)

    def test_arrears_report_empty(self):
        text = reports.arrears_report(self.service, "2026-02-28")
        self.assertIn("No leases are in arrears.", text)

    def test_arrears_report_escapes_tenant_name(self):
        evil = self.make_tenant("Bad | [link](https://example.invalid)")
        self.make_lease(tenant=evil)
        text = reports.arrears_report(self.service, "2026-02-28")
        self.assertIn("Bad \\| \\[link\\]\\(https\\://", text)
        self.assertNotIn("](https://", text)

    def test_expiring_report(self):
        self.make_lease(end="2026-06-30")
        text = reports.expiring_report(self.service, "2026-06-01", 60)
        self.assertIn("2026-06-30", text)
        self.assertIn("Tenant One", text)

    def test_expiring_report_empty(self):
        text = reports.expiring_report(self.service, "2026-06-01", 60)
        self.assertIn("No active leases expire within 60 days.", text)

    def test_vacancy_report_lists_vacant_units(self):
        self.make_unit("A2", rent=100000)
        text = reports.vacancy_report(self.service)
        self.assertIn("Vacancy rate", text)
        self.assertIn("100.0%", text)
        self.assertIn("| A1 | Maple Court | 1200.00 |", text)
        self.assertIn("| A2 | Maple Court | 1000.00 |", text)

    def test_maintenance_report(self):
        self.service.report_maintenance(
            self.unit.id, "Leak | urgent", priority="urgent",
            reported_on="2026-02-01", vendor="Fix | Co",
        )
        text = reports.maintenance_report(self.service)
        self.assertIn("Leak \\| urgent", text)
        self.assertIn("Fix \\| Co", text)
        self.assertIn("urgent", text)

    def test_maintenance_report_empty(self):
        text = reports.maintenance_report(self.service)
        self.assertIn("No open maintenance requests.", text)

    def test_pnl_report(self):
        lease = self.make_lease(start="2026-01-01", end="2026-12-31",
                                rent=100000)
        self.service.record_payment(lease.id, 100000, "2026-01-01")
        self.service.record_expense(
            self.prop.id, "tax", 150000, "2026-01-15"
        )
        text = reports.pnl_report(self.service, self.prop.id,
                                  "2026-01", "2026-01")
        self.assertIn("Maple Court", text)
        self.assertIn("1000.00", text)
        self.assertIn("**-500.00**", text)

    def test_lease_report(self):
        lease = self.make_lease()
        self.service.record_payment(
            lease.id, 120000, "2026-01-01", reference="Ref | 1"
        )
        text = reports.lease_report(self.service, lease.id, "2026-02-28")
        self.assertIn("Tenant One", text)
        self.assertIn("## Rent schedule", text)
        self.assertIn("| 2026-02 | 2026-02-01 | 1200.00 |", text)
        self.assertIn("Ref \\| 1", text)
        self.assertIn("Arrears", text)

    def test_lease_report_missing(self):
        with self.assertRaises(NotFoundError):
            reports.lease_report(self.service, 9999, "2026-02-28")

    def test_reports_validate_inputs(self):
        with self.assertRaises(ValidationError):
            reports.dashboard_report(self.service, "31-03-2026")
        with self.assertRaises(ValidationError):
            reports.arrears_report(self.service, None)
        with self.assertRaises(ValidationError):
            reports.expiring_report(self.service, "2026-06-01", True)
        with self.assertRaises(ValidationError):
            reports.pnl_report(self.service, self.prop.id,
                               "2026-13", "2026-12")
        with self.assertRaises(ValidationError):
            reports.lease_report(self.service, True, "2026-02-28")

    def test_escape_md(self):
        self.assertEqual(escape_md("a|b"), "a\\|b")
        self.assertEqual(escape_md("a\nb\r\nc\td"), "a b c d")
        self.assertEqual(escape_md("# heading"), "\\# heading")
        self.assertEqual(escape_md("> quote"), "\\> quote")
        self.assertEqual(escape_md("- item"), "\\- item")
        self.assertEqual(escape_md("<script>"), "\\<script\\>")
        self.assertEqual(escape_md("[x](y)"), "\\[x\\]\\(y\\)")
        self.assertEqual(escape_md("a*b_c~d`e"), "a\\*b\\_c\\~d\\`e")
        self.assertEqual(escape_md("www.example.com"), "www\\.example.com")
        self.assertEqual(escape_md("a@b"), "a\\@b")
        self.assertEqual(escape_md(None), "")
        self.assertEqual(escape_md("back\\slash"), "back\\\\slash")


if __name__ == "__main__":
    unittest.main()
