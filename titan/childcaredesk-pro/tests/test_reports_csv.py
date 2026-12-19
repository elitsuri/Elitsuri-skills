"""Tests for childcaredesk.reports and childcaredesk.io_csv.

All data is fictional. Fixtures are inserted with direct SQL so the
reports are tested against known rows, independent of the services
layer. Money is integer cents; the fixed "today" is 2026-03-16.
"""

import csv
import io
import os
import sys
import tempfile
import unittest

sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"
    ),
)

from childcaredesk import io_csv, reports  # noqa: E402
from childcaredesk.errors import ValidationError  # noqa: E402
from childcaredesk.store import Store  # noqa: E402

ON_DATE = "2026-03-16"


def insert(store, table, **columns):
    names = list(columns)
    sql = 'INSERT INTO "{}" ({}) VALUES ({})'.format(
        table,
        ", ".join('"{}"'.format(name) for name in names),
        ", ".join("?" for _ in names),
    )
    store.execute(sql, tuple(columns[name] for name in names))


def load_fixture(store):
    with store.transaction():
        store.execute(
            "UPDATE settings SET value = ? WHERE key = 'center_name'",
            ("Sunny Days Demo",),
        )
        insert(store, "groups", id=1, name="Toddlers", age_min_months=12,
               age_max_months=36, capacity=10, ratio_children_per_staff=5,
               active=1, notes="")
        insert(store, "groups", id=2, name="Preschool", age_min_months=36,
               age_max_months=84, capacity=2, ratio_children_per_staff=8,
               active=1, notes="")
        insert(store, "groups", id=3, name="Archive", age_min_months=0,
               age_max_months=72, capacity=5, ratio_children_per_staff=8,
               active=0, notes="")

        insert(store, "staff", id=1, full_name="Demo Lead", role="lead",
               email="lead@example.invalid", phone="555-0101",
               certification_expiry="2026-03-20", active=1, notes="")
        insert(store, "staff", id=2, full_name="Demo Assistant",
               role="assistant", email="", phone="",
               certification_expiry="2026-01-01", active=1, notes="")
        insert(store, "staff", id=3, full_name="Demo Inactive",
               role="assistant", email="", phone="",
               certification_expiry="2026-03-18", active=0, notes="")
        insert(store, "staff", id=4, full_name="Demo Cook", role="cook",
               email="", phone="", certification_expiry="", active=1,
               notes="")

        # Group 1: only staff 1 still assigned on ON_DATE.
        insert(store, "group_staff", id=1, group_id=1, staff_id=1,
               start_date="2026-01-01", end_date="")
        insert(store, "group_staff", id=2, group_id=1, staff_id=2,
               start_date="2026-01-01", end_date="2026-03-15")
        # Group 2: staff 2 counts, inactive staff 3 does not.
        insert(store, "group_staff", id=3, group_id=2, staff_id=2,
               start_date="2026-03-01", end_date="")
        insert(store, "group_staff", id=4, group_id=2, staff_id=3,
               start_date="2026-03-01", end_date="")

        insert(store, "guardians", id=1, full_name="Guardian One",
               email="one@example.invalid", phone="555-0201", notes="")
        insert(store, "guardians", id=2, full_name="Guardian Two",
               email="", phone="555-0202", notes="")
        insert(store, "guardians", id=3, full_name="Guardian Three",
               email="three@example.invalid", phone="555-0203", notes="")

        children = [
            # id, first, dob, group, status
            (1, "Ava", "2024-03-16", 1, "enrolled"),
            (2, "Ben", "2023-06-01", 1, "enrolled"),
            (3, "Cleo", "2021-03-17", 2, "enrolled"),
            (4, "Dan", "2020-01-31", 2, "enrolled"),
            (5, "Ella", "2024-09-01", None, "waitlist"),
            (6, "Finn", "2022-05-05", None, "withdrawn"),
            (7, "Gia", "2019-08-08", None, "graduated"),
            (8, "Hugo", "2025-01-15", None, "waitlist"),
        ]
        for child_id, first, dob, group_id, status in children:
            insert(store, "children", id=child_id, first_name=first,
                   last_name="Demo", date_of_birth=dob, group_id=group_id,
                   status=status,
                   enrollment_date="2026-03-01" if status == "enrolled" else "",
                   allergies="", medical_notes="", notes="")

        insert(store, "child_guardians", id=1, child_id=1, guardian_id=1,
               relationship="parent", is_primary=1, can_pickup=1,
               emergency_order=1)
        insert(store, "child_guardians", id=2, child_id=1, guardian_id=2,
               relationship="parent", is_primary=0, can_pickup=1,
               emergency_order=2)
        insert(store, "child_guardians", id=3, child_id=3, guardian_id=3,
               relationship="parent", is_primary=1, can_pickup=1,
               emergency_order=1)

        insert(store, "tuition_plans", id=1, name="Standard",
               monthly_cents=50000, registration_cents=10000,
               sibling_discount_bp=1000, active=1, notes="")
        insert(store, "tuition_plans", id=2, name="Part-time",
               monthly_cents=30000, registration_cents=0,
               sibling_discount_bp=0, active=1, notes="")
        insert(store, "child_plans", id=1, child_id=1, plan_id=1,
               start_date="2026-03-01", end_date="")
        insert(store, "child_plans", id=2, child_id=2, plan_id=2,
               start_date="2026-03-10", end_date="")
        insert(store, "child_plans", id=3, child_id=3, plan_id=2,
               start_date="2026-01-01", end_date="2026-02-28")

        attendance = [
            (1, 1, "2026-03-09", "08:00", "16:00", "checked_out"),
            (2, 1, "2026-03-10", "08:05", "", "present"),
            (3, 1, "2026-03-11", "", "", "absent"),
            (4, 1, "2026-03-12", "", "", "vacation"),
            (5, 1, ON_DATE, "08:00", "16:30", "checked_out"),
            (6, 2, "2026-03-09", "08:10", "", "present"),
            (7, 2, "2026-03-10", "08:10", "", "present"),
            (8, 2, ON_DATE, "08:10", "", "present"),
            (9, 3, ON_DATE, "", "", "absent"),
            (10, 4, ON_DATE, "", "", "sick"),
        ]
        for row_id, child_id, day, check_in, check_out, status in attendance:
            insert(store, "attendance", id=row_id, child_id=child_id,
                   attendance_date=day, check_in=check_in,
                   check_out=check_out,
                   picked_up_by_guardian_id=1 if status == "checked_out" else None,
                   status=status, notes="")

        charges = [
            # id, child, period, kind, amount, discount, tax, total, paid,
            # due, status
            (1, 1, "2026-03", "tuition", 50000, 0, 0, 50000, 20000,
             "2026-03-10", "partially_paid"),
            (2, 3, "2026-03", "tuition", 30000, 3000, 0, 27000, 0,
             "2026-03-01", "open"),
            (3, 2, "2026-03", "meal", 5000, 0, 0, 5000, 5000,
             "2026-03-05", "paid"),
            (4, 1, "2026-02", "tuition", 50000, 0, 0, 50000, 0,
             "2026-02-10", "voided"),
            (5, 4, "", "other", 1200, 0, 0, 1200, 0,
             "2026-04-01", "open"),
            (6, 2, "2026-03", "activity", 2000, 0, 200, 2200, 0,
             "2026-03-20", "open"),
        ]
        for (row_id, child_id, period, kind, amount, discount, tax, total,
             paid, due, status) in charges:
            insert(store, "charges", id=row_id, child_id=child_id,
                   period=period, kind=kind, description="Demo charge",
                   amount_cents=amount, discount_cents=discount,
                   tax_cents=tax, total_cents=total, paid_cents=paid,
                   due_date=due, status=status)

        payments = [
            (1, 1, "2026-03-11", 20000, "card", 0),
            (2, 3, "2026-03-04", 5000, "cash", 0),
            (3, 1, "2026-03-12", 9999, "card", 1),   # voided
            (4, 4, "2026-02-15", 7000, "transfer", 1),  # prior month, voided
        ]
        for row_id, charge_id, day, amount, method, voided in payments:
            insert(store, "payments", id=row_id, charge_id=charge_id,
                   payment_date=day, amount_cents=amount, method=method,
                   reference="", voided=voided, notes="")

        insert(store, "waitlist", id=1, child_id=5, desired_group_id=1,
               applied_date="2026-02-16", priority=5, status="waiting",
               offer_expires="", notes="")
        insert(store, "waitlist", id=2, child_id=8, desired_group_id=2,
               applied_date="2026-03-01", priority=10, status="offered",
               offer_expires="2026-03-20", notes="")
        insert(store, "waitlist", id=3, child_id=6, desired_group_id=1,
               applied_date="2026-01-10", priority=99, status="declined",
               offer_expires="", notes="")

        incidents = [
            (1, 1, "2026-03-15", "injury", "high"),
            (2, 2, "2026-02-14", "illness", "high"),   # 30 days before
            (3, 3, "2026-02-15", "behavior", "medium"),
            (4, 4, "2026-03-10", "other", "low"),
        ]
        for row_id, child_id, day, kind, severity in incidents:
            insert(store, "incidents", id=row_id, child_id=child_id,
                   incident_date=day, incident_time="10:00",
                   incident_type=kind, severity=severity,
                   description="Demo incident", action_taken="",
                   guardian_notified=1, reported_by_staff_id=1)

        documents = [
            (1, 1, "immunization", "2026-03-16"),  # expires today
            (2, 2, "medical_form", "2026-04-15"),  # exactly warn window
            (3, 3, "consent", "2026-04-16"),       # just outside
            (4, 4, "immunization", "2026-03-01"),  # expired
            (5, 1, "other", ""),                   # no expiry
        ]
        for row_id, child_id, kind, expiry in documents:
            insert(store, "documents", id=row_id, child_id=child_id,
                   document_type=kind, title="Demo document",
                   issued_date="2025-03-16", expiry_date=expiry, notes="")

        insert(store, "daily_notes", id=1, child_id=1, note_date=ON_DATE,
               nap_minutes=60, meal_quality="most", mood="happy",
               note="Demo note")


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = self.make_store("main.db")
        load_fixture(self.store)

    def make_store(self, name):
        store = Store(os.path.join(self._tmp.name, name))
        self.addCleanup(store.close)
        return store

    def count(self, store, table):
        row = store.one('SELECT COUNT(*) AS n FROM "{}"'.format(table))
        return dict(row)["n"]


class DashboardTests(StoreTestCase):
    def test_dashboard_values(self):
        dash = reports.dashboard(self.store, ON_DATE)
        self.assertEqual(dash["center_name"], "Sunny Days Demo")
        self.assertEqual(dash["currency"], "USD")
        self.assertEqual(
            dash["children_by_status"],
            {"waitlist": 2, "enrolled": 4, "withdrawn": 1, "graduated": 1},
        )
        self.assertEqual(
            dash["attendance_today"],
            {"present": 1, "checked_out": 1, "absent": 1, "sick": 1,
             "vacation": 0},
        )
        self.assertEqual(dash["open_balance_cents"], 60400)
        self.assertEqual(dash["overdue_balance_cents"], 57000)
        self.assertEqual(dash["waitlist_waiting"], 1)
        self.assertEqual(dash["expiring_documents"], 2)
        self.assertEqual(dash["expired_documents"], 1)
        self.assertEqual(dash["expiring_certifications"], 1)
        self.assertEqual(dash["open_incidents_high"], 1)
        self.assertEqual(dash["revenue_period_cents"], 25000)

    def test_dashboard_groups(self):
        groups = {g["id"]: g for g in reports.dashboard(self.store, ON_DATE)["groups"]}
        self.assertEqual(groups[1]["enrolled"], 2)
        self.assertEqual(groups[1]["occupancy_bp"], 2000)
        self.assertEqual(groups[1]["staff_assigned"], 1)
        self.assertEqual(groups[1]["required_staff"], 1)
        self.assertTrue(groups[1]["ratio_ok"])
        self.assertEqual(groups[2]["occupancy_bp"], 10000)
        self.assertEqual(groups[2]["staff_assigned"], 1)
        self.assertEqual(groups[3]["enrolled"], 0)
        self.assertEqual(groups[3]["required_staff"], 0)
        self.assertTrue(groups[3]["ratio_ok"])

    def test_dashboard_defaults_and_validation(self):
        dash = reports.dashboard(self.store)
        self.assertIn("children_by_status", dash)
        for bad in ("2026-13-01", "16-03-2026", "2026-3-6", 20260316):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    reports.dashboard(self.store, bad)

    def test_empty_database_dashboard(self):
        empty = self.make_store("empty.db")
        dash = reports.dashboard(empty, ON_DATE)
        self.assertEqual(dash["groups"], [])
        self.assertEqual(dash["open_balance_cents"], 0)
        self.assertEqual(dash["revenue_period_cents"], 0)
        self.assertEqual(sum(dash["children_by_status"].values()), 0)
        self.assertEqual(reports.children_report(empty, ON_DATE), [])
        self.assertEqual(reports.arrears_report(empty, ON_DATE), [])


class OccupancyRatioTests(StoreTestCase):
    def test_occupancy_report(self):
        rows = {r["id"]: r for r in reports.occupancy_report(self.store, ON_DATE)}
        self.assertEqual(rows[1]["waitlist_demand"], 1)
        self.assertEqual(rows[1]["available_places"], 8)
        self.assertEqual(rows[2]["waitlist_demand"], 1)
        self.assertEqual(rows[2]["available_places"], 0)
        self.assertEqual(rows[3]["waitlist_demand"], 0)

    def test_ratio_report_shortfall(self):
        with self.store.transaction():
            insert(self.store, "groups", id=9, name="Big Room",
                   age_min_months=0, age_max_months=72, capacity=20,
                   ratio_children_per_staff=2, active=1, notes="")
            for child_id in range(20, 25):
                insert(self.store, "children", id=child_id,
                       first_name="Kid{}".format(child_id), last_name="Demo",
                       date_of_birth="2023-01-01", group_id=9,
                       status="enrolled", enrollment_date="2026-03-01",
                       allergies="", medical_notes="", notes="")
            insert(self.store, "group_staff", id=9, group_id=9, staff_id=4,
                   start_date="2026-03-01", end_date="")
        rows = {r["id"]: r for r in reports.ratio_report(self.store, ON_DATE)}
        self.assertEqual(rows[9]["enrolled"], 5)
        self.assertEqual(rows[9]["required_staff"], 3)
        self.assertEqual(rows[9]["staff_assigned"], 1)
        self.assertEqual(rows[9]["shortfall"], 2)
        self.assertFalse(rows[9]["ratio_ok"])

    def test_ratio_assignment_boundaries(self):
        # Staff 2's group-1 assignment ended 2026-03-15: counts that day,
        # not the next.
        on_end = {r["id"]: r for r in reports.ratio_report(self.store, "2026-03-15")}
        after = {r["id"]: r for r in reports.ratio_report(self.store, ON_DATE)}
        self.assertEqual(on_end[1]["staff_assigned"], 2)
        self.assertEqual(after[1]["staff_assigned"], 1)


class AttendanceReportTests(StoreTestCase):
    def test_attendance_report(self):
        rows = {
            r["child_id"]: r
            for r in reports.attendance_report(
                self.store, "2026-03-09", ON_DATE)
        }
        self.assertEqual(rows[1]["present"], 1)
        self.assertEqual(rows[1]["checked_out"], 2)
        self.assertEqual(rows[1]["absent"], 1)
        self.assertEqual(rows[1]["vacation"], 1)
        self.assertEqual(rows[1]["total"], 5)
        self.assertEqual(rows[1]["attendance_rate_bp"], 6000)
        self.assertEqual(rows[1]["child_name"], "Ava Demo")
        self.assertEqual(rows[2]["attendance_rate_bp"], 10000)
        self.assertEqual(rows[3]["attendance_rate_bp"], 0)
        self.assertEqual(rows[4]["sick"], 1)
        self.assertNotIn(5, rows)  # no rows in range

    def test_attendance_report_validation(self):
        with self.assertRaises(ValidationError):
            reports.attendance_report(self.store, ON_DATE, "2026-03-09")
        with self.assertRaises(ValidationError):
            reports.attendance_report(self.store, "not-a-date", ON_DATE)


class MoneyReportTests(StoreTestCase):
    def test_arrears_report(self):
        rows = reports.arrears_report(self.store, ON_DATE)
        self.assertEqual([r["id"] for r in rows], [2, 1])  # oldest first
        self.assertEqual(rows[0]["balance_cents"], 27000)
        self.assertEqual(rows[0]["days_overdue"], 15)
        self.assertEqual(rows[0]["child_name"], "Cleo Demo")
        self.assertEqual(rows[0]["primary_guardian_name"], "Guardian Three")
        self.assertEqual(rows[0]["primary_guardian_phone"], "555-0203")
        self.assertEqual(rows[1]["balance_cents"], 30000)
        self.assertEqual(rows[1]["days_overdue"], 6)
        self.assertEqual(rows[1]["primary_guardian_email"],
                         "one@example.invalid")

    def test_arrears_excludes_not_yet_due_and_voided(self):
        ids = [r["id"] for r in reports.arrears_report(self.store, ON_DATE)]
        self.assertNotIn(5, ids)  # due in April
        self.assertNotIn(4, ids)  # voided
        self.assertNotIn(3, ids)  # paid
        # On the due date itself a charge is not yet overdue.
        ids = [r["id"] for r in reports.arrears_report(self.store, "2026-03-10")]
        self.assertEqual(ids, [2])

    def test_billing_report(self):
        report = reports.billing_report(self.store, "2026-03")
        self.assertEqual(report["period"], "2026-03")
        self.assertEqual(report["charge_count"], 4)
        self.assertEqual(report["billed_cents"], 87000)
        self.assertEqual(report["discount_cents"], 3000)
        self.assertEqual(report["tax_cents"], 200)
        self.assertEqual(report["total_cents"], 84200)
        self.assertEqual(report["paid_cents"], 25000)
        self.assertEqual(report["balance_cents"], 59200)
        tuition = report["by_kind"]["tuition"]
        self.assertEqual(tuition["charge_count"], 2)
        self.assertEqual(tuition["billed_cents"], 80000)
        self.assertEqual(tuition["balance_cents"], 57000)
        self.assertEqual(report["by_kind"]["meal"]["paid_cents"], 5000)
        self.assertEqual(report["by_kind"]["late_fee"]["charge_count"], 0)
        self.assertEqual(report["by_kind"]["activity"]["tax_cents"], 200)

    def test_billing_report_empty_and_invalid(self):
        report = reports.billing_report(self.store, "2027-01")
        self.assertEqual(report["charge_count"], 0)
        self.assertEqual(report["billed_cents"], 0)
        for bad in ("2026-13", "2026-3", "202603", ""):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    reports.billing_report(self.store, bad)


class OtherReportTests(StoreTestCase):
    def test_waitlist_report(self):
        rows = reports.waitlist_report(self.store, ON_DATE)
        self.assertEqual([r["child_id"] for r in rows], [8, 5])
        self.assertEqual(rows[0]["waiting_days"], 15)
        self.assertEqual(rows[0]["age_months"], 14)
        self.assertEqual(rows[0]["desired_group_name"], "Preschool")
        self.assertEqual(rows[1]["waiting_days"], 28)
        self.assertEqual(rows[1]["age_months"], 18)
        self.assertEqual(rows[1]["child_name"], "Ella Demo")

    def test_expiry_report(self):
        report = reports.expiry_report(self.store, ON_DATE)
        self.assertEqual(report["warn_days"], 30)
        docs = report["documents"]
        self.assertEqual([d["id"] for d in docs], [4, 1, 2])
        self.assertEqual(docs[0]["state"], "expired")
        self.assertEqual(docs[0]["days_until_expiry"], -15)
        self.assertEqual(docs[1]["state"], "expiring")
        self.assertEqual(docs[1]["days_until_expiry"], 0)
        self.assertEqual(docs[2]["days_until_expiry"], 30)
        certs = report["certifications"]
        self.assertEqual([c["staff_id"] for c in certs], [2, 1])
        self.assertEqual(certs[0]["state"], "expired")
        self.assertEqual(certs[1]["state"], "expiring")
        self.assertEqual(certs[1]["days_until_expiry"], 4)

    def test_incident_report(self):
        report = reports.incident_report(self.store, "2026-02-01", ON_DATE)
        self.assertEqual(report["total"], 4)
        self.assertEqual(
            report["by_type"],
            {"injury": 1, "illness": 1, "behavior": 1, "other": 1},
        )
        self.assertEqual(
            report["by_severity"], {"low": 1, "medium": 1, "high": 2})
        self.assertEqual(report["rows"][0]["incident_date"], "2026-02-14")
        self.assertEqual(report["rows"][0]["child_name"], "Ben Demo")
        with self.assertRaises(ValidationError):
            reports.incident_report(self.store, ON_DATE, "2026-02-01")

    def test_children_report(self):
        rows = {r["child_id"]: r
                for r in reports.children_report(self.store, ON_DATE)}
        self.assertEqual(sorted(rows), [1, 2, 3, 4])
        self.assertEqual(rows[1]["age_months"], 24)
        self.assertEqual(rows[1]["group_name"], "Toddlers")
        self.assertEqual(rows[1]["plan_name"], "Standard")
        self.assertEqual(rows[1]["primary_guardian_name"], "Guardian One")
        self.assertEqual(rows[1]["open_balance_cents"], 30000)
        self.assertEqual(rows[2]["plan_name"], "Part-time")
        self.assertEqual(rows[2]["open_balance_cents"], 2200)
        self.assertIsNone(rows[3]["plan_name"])  # plan ended in February
        self.assertEqual(rows[3]["open_balance_cents"], 27000)
        self.assertIsNone(rows[4]["primary_guardian_name"])
        self.assertEqual(rows[4]["open_balance_cents"], 1200)


class ExportTests(StoreTestCase):
    def test_tables_constant(self):
        self.assertEqual(len(io_csv.TABLES), 16)
        self.assertEqual(io_csv.TABLES[0], "settings")
        order = {name: i for i, name in enumerate(io_csv.TABLES)}
        self.assertLess(order["groups"], order["children"])
        self.assertLess(order["children"], order["charges"])
        self.assertLess(order["charges"], order["payments"])
        self.assertLess(order["staff"], order["group_staff"])
        self.assertLess(order["guardians"], order["attendance"])

    def test_export_header_and_order(self):
        text = io_csv.export_csv(self.store, "groups")
        lines = text.splitlines()
        self.assertEqual(
            lines[0],
            "id,name,age_min_months,age_max_months,capacity,"
            "ratio_children_per_staff,active,notes,created_at",
        )
        self.assertEqual(len(lines), 4)
        self.assertTrue(text.endswith("\n"))

        with self.store.transaction():
            insert(self.store, "groups", id=9, name="Zeta", age_min_months=0,
                   age_max_months=12, capacity=3,
                   ratio_children_per_staff=4, active=1, notes="")
            insert(self.store, "groups", id=7, name="Eta", age_min_months=0,
                   age_max_months=12, capacity=3,
                   ratio_children_per_staff=4, active=1, notes="")
        rows = list(csv.DictReader(io.StringIO(
            io_csv.export_csv(self.store, "groups"))))
        self.assertEqual([int(r["id"]) for r in rows], [1, 2, 3, 7, 9])

    def test_export_settings_ordered_by_key(self):
        rows = list(csv.reader(io.StringIO(
            io_csv.export_csv(self.store, "settings"))))
        self.assertEqual(rows[0], ["key", "value"])
        keys = [row[0] for row in rows[1:]]
        self.assertEqual(keys, sorted(keys))
        self.assertIn(["center_name", "Sunny Days Demo"], rows)

    def test_export_unknown_table(self):
        for bad in ("nope", "children; DROP TABLE children", "", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    io_csv.export_csv(self.store, bad)
                with self.assertRaises(ValidationError):
                    io_csv.import_csv(self.store, bad, "id\n1\n")

    def test_formula_injection_guard(self):
        tricky = ["=2+5", "+SUM(A1:A2)", "-cmd", "@handle", "\ttabbed",
                  "\rcarriage", "normal", "'=already quoted", "''=double",
                  "'plain quote"]
        with self.store.transaction():
            for index, name in enumerate(tricky, start=100):
                insert(self.store, "guardians", id=index, full_name=name,
                       email="", phone="", notes="")
        rows = {
            int(r["id"]): r["full_name"]
            for r in csv.DictReader(io.StringIO(
                io_csv.export_csv(self.store, "guardians")))
        }
        self.assertEqual(rows[100], "'=2+5")
        self.assertEqual(rows[101], "'+SUM(A1:A2)")
        self.assertEqual(rows[102], "'-cmd")
        self.assertEqual(rows[103], "'@handle")
        self.assertEqual(rows[104], "'\ttabbed")
        self.assertEqual(rows[105], "'\rcarriage")
        self.assertEqual(rows[106], "normal")
        self.assertEqual(rows[107], "''=already quoted")
        self.assertEqual(rows[108], "'''=double")
        self.assertEqual(rows[109], "'plain quote")

    def test_guard_helpers_round_trip(self):
        samples = ["", "=", "+", "-", "@", "\t", "\r", "'", "''", "'=",
                   "''=", "'abc", "''abc", "abc", "-5", "=x,y"]
        for sample in samples:
            with self.subTest(sample=sample):
                self.assertEqual(
                    io_csv._unguard_cell(io_csv._guard_cell(sample)), sample)
        self.assertEqual(io_csv._guard_cell(-5), -5)  # numbers untouched
        self.assertEqual(io_csv._guard_cell(0), 0)
        self.assertIsNone(io_csv._guard_cell(None))


class ImportTests(StoreTestCase):
    def test_import_into_fresh_store(self):
        fresh = self.make_store("fresh.db")
        text = io_csv.export_csv(self.store, "groups")
        self.assertEqual(io_csv.import_csv(fresh, "groups", text), 3)
        rows = [dict(r) for r in fresh.all(
            'SELECT * FROM "groups" ORDER BY id')]
        self.assertEqual(rows[0]["name"], "Toddlers")
        self.assertEqual(rows[0]["capacity"], 10)
        self.assertIsInstance(rows[0]["capacity"], int)

    def test_import_header_mismatch_rolls_back(self):
        fresh = self.make_store("fresh.db")
        bad = "id,name\n1,Toddlers\n"
        with self.assertRaises(ValidationError):
            io_csv.import_csv(fresh, "groups", bad)
        self.assertEqual(self.count(fresh, "groups"), 0)

    def test_import_atomic_on_bad_row(self):
        fresh = self.make_store("fresh.db")
        header = ("id,name,age_min_months,age_max_months,capacity,"
                  "ratio_children_per_staff,active,notes,created_at")
        good = "1,Good,0,12,5,4,1,,2026-01-01 00:00:00"
        cases = {
            "field count": "2,Short,0,12",
            "non-integer": "2,Bad,zero,12,5,4,1,,2026-01-01 00:00:00",
            "empty integer": "2,Bad,,12,5,4,1,,2026-01-01 00:00:00",
            "check capacity": "2,Bad,0,12,0,4,1,,2026-01-01 00:00:00",
            "duplicate id": "1,Again,0,12,5,4,1,,2026-01-01 00:00:00",
            "duplicate name": "2,good,0,12,5,4,1,,2026-01-01 00:00:00",
        }
        for label, bad_row in cases.items():
            with self.subTest(label=label):
                text = "\n".join([header, good, bad_row]) + "\n"
                with self.assertRaises(ValidationError):
                    io_csv.import_csv(fresh, "groups", text)
                # The valid first row must have been rolled back too.
                self.assertEqual(self.count(fresh, "groups"), 0)

    def test_import_fk_violation_rolls_back(self):
        fresh = self.make_store("fresh.db")
        io_csv.import_csv(fresh, "groups",
                          io_csv.export_csv(self.store, "groups"))
        header = ("id,first_name,last_name,date_of_birth,group_id,status,"
                  "enrollment_date,allergies,medical_notes,notes,created_at")
        text = "\n".join([
            header,
            "1,Ava,Demo,2024-03-16,1,enrolled,2026-03-01,,,,"
            "2026-01-01 00:00:00",
            "2,Ben,Demo,2023-06-01,999,enrolled,2026-03-01,,,,"
            "2026-01-01 00:00:00",
        ]) + "\n"
        with self.assertRaises(ValidationError):
            io_csv.import_csv(fresh, "children", text)
        self.assertEqual(self.count(fresh, "children"), 0)

    def test_import_empty_nullable_fk_becomes_null(self):
        fresh = self.make_store("fresh.db")
        text = io_csv.export_csv(self.store, "children")
        # Groups must exist for the enrolled children's foreign keys.
        io_csv.import_csv(fresh, "groups",
                          io_csv.export_csv(self.store, "groups"))
        self.assertEqual(io_csv.import_csv(fresh, "children", text), 8)
        row = dict(fresh.one(
            "SELECT group_id, allergies FROM children WHERE id = 5"))
        self.assertIsNone(row["group_id"])
        self.assertEqual(row["allergies"], "")

    def test_import_rejects_empty_and_non_text(self):
        for bad in ("", "\n\n", None, 42, b"id\n1\n"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    io_csv.import_csv(self.store, "groups", bad)

    def test_import_duplicate_ids_into_populated_table(self):
        text = io_csv.export_csv(self.store, "groups")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "groups", text)
        self.assertEqual(self.count(self.store, "groups"), 3)

    def test_import_settings_replaces_seeded_rows(self):
        fresh = self.make_store("fresh.db")
        text = io_csv.export_csv(self.store, "settings")
        count = io_csv.import_csv(fresh, "settings", text)
        self.assertGreaterEqual(count, 7)
        row = dict(fresh.one(
            "SELECT value FROM settings WHERE key = 'center_name'"))
        self.assertEqual(row["value"], "Sunny Days Demo")

    def test_import_tolerates_bom_crlf_and_blank_lines(self):
        fresh = self.make_store("fresh.db")
        text = io_csv.export_csv(self.store, "groups")
        mangled = "\ufeff" + text.replace("\n", "\r\n") + "\r\n"
        self.assertEqual(io_csv.import_csv(fresh, "groups", mangled), 3)

    def test_round_trip_tricky_text(self):
        with self.store.transaction():
            insert(self.store, "guardians", id=50, full_name="=2+5",
                   email="", phone="",
                   notes='comma, quote "x" and\nnewline')
            insert(self.store, "guardians", id=51, full_name="'=quoted",
                   email="", phone="", notes="@mention")
        fresh = self.make_store("fresh.db")
        io_csv.import_csv(fresh, "guardians",
                          io_csv.export_csv(self.store, "guardians"))
        rows = {dict(r)["id"]: dict(r) for r in fresh.all(
            "SELECT * FROM guardians")}
        self.assertEqual(rows[50]["full_name"], "=2+5")
        self.assertEqual(rows[50]["notes"], 'comma, quote "x" and\nnewline')
        self.assertEqual(rows[51]["full_name"], "'=quoted")
        self.assertEqual(rows[51]["notes"], "@mention")


class ImportAllTests(StoreTestCase):
    def test_export_import_all_round_trip(self):
        snapshot = io_csv.export_all(self.store)
        self.assertEqual(list(snapshot), list(io_csv.TABLES))
        fresh = self.make_store("fresh.db")
        counts = io_csv.import_all(fresh, snapshot)
        for table in io_csv.TABLES:
            self.assertEqual(counts[table], self.count(self.store, table),
                             table)
            self.assertEqual(counts[table], self.count(fresh, table), table)
        self.assertEqual(reports.dashboard(fresh, ON_DATE),
                         reports.dashboard(self.store, ON_DATE))
        # Re-exporting the restored database yields the same snapshot.
        self.assertEqual(io_csv.export_all(fresh), snapshot)

    def test_import_all_replaces_existing_contents(self):
        fresh = self.make_store("fresh.db")
        with fresh.transaction():
            insert(fresh, "groups", id=77, name="Marker", age_min_months=0,
                   age_max_months=12, capacity=3,
                   ratio_children_per_staff=4, active=1, notes="")
        io_csv.import_all(fresh, io_csv.export_all(self.store))
        names = [dict(r)["name"] for r in fresh.all('SELECT name FROM "groups"')]
        self.assertNotIn("Marker", names)
        self.assertEqual(self.count(fresh, "groups"), 3)

    def test_import_all_atomic_rollback(self):
        fresh = self.make_store("fresh.db")
        with fresh.transaction():
            insert(fresh, "guardians", id=77, full_name="Marker Guardian",
                   email="", phone="", notes="")
        snapshot = io_csv.export_all(self.store)
        # Corrupt one payments row so its charge foreign key dangles.
        lines = snapshot["payments"].splitlines()
        header = lines[0].split(",")
        charge_index = header.index("charge_id")
        fields = lines[1].split(",")
        fields[charge_index] = "9999"
        lines[1] = ",".join(fields)
        snapshot["payments"] = "\n".join(lines) + "\n"

        with self.assertRaises(ValidationError):
            io_csv.import_all(fresh, snapshot)
        # Nothing was replaced: marker survives, no fixture rows leaked in.
        self.assertEqual(self.count(fresh, "guardians"), 1)
        self.assertEqual(self.count(fresh, "children"), 0)
        row = dict(fresh.one("SELECT full_name FROM guardians WHERE id = 77"))
        self.assertEqual(row["full_name"], "Marker Guardian")

    def test_import_all_partial_mapping(self):
        fresh = self.make_store("fresh.db")
        with fresh.transaction():
            insert(fresh, "guardians", id=77, full_name="Old Guardian",
                   email="", phone="", notes="")
            insert(fresh, "groups", id=77, name="Kept Group",
                   age_min_months=0, age_max_months=12, capacity=3,
                   ratio_children_per_staff=4, active=1, notes="")
        counts = io_csv.import_all(
            fresh, {"guardians": io_csv.export_csv(self.store, "guardians")})
        self.assertEqual(counts, {"guardians": 3})
        self.assertEqual(self.count(fresh, "guardians"), 3)
        self.assertEqual(self.count(fresh, "groups"), 1)  # untouched

    def test_import_all_rejects_unknown_table(self):
        before = self.count(self.store, "groups")
        with self.assertRaises(ValidationError):
            io_csv.import_all(self.store, {"nope": "id\n1\n"})
        with self.assertRaises(ValidationError):
            io_csv.import_all(self.store, "not-a-dict")
        self.assertEqual(self.count(self.store, "groups"), before)


if __name__ == "__main__":
    unittest.main()
