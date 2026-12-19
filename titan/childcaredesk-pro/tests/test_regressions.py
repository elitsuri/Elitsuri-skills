"""Regression tests for the independent-review NO-GO findings.

Covers CSV import domain validation (H1), withdraw/update-guardian-link/
attendance rules (M1-M3), huge-input handling (M4), sibling-rank and
inactive-plan billing (M5), locked-database handling (M6), snapshot
reads (M7), and the low-severity fixes (formula guard, web token
redirect/auth, late-fee exact match, expired waitlist offers,
settings merge, void-payment on voided charge, ASCII-only digits).

All data is fictional.
"""

import contextlib
import csv
import http.client
import io
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.parse

sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"
    ),
)

from childcaredesk import cli, domain, io_csv, reports, services, web  # noqa: E402
from childcaredesk.errors import (  # noqa: E402
    ConflictError,
    NotFoundError,
    ValidationError,
)
from childcaredesk.store import Store  # noqa: E402


def seed_store(store):
    """A small legitimate center used as the CSV mutation base."""
    group = services.create_group(store, "Toddlers", 12, 72, 2,
                                  ratio_children_per_staff=5)
    staff = services.create_staff(store, "Alex Morgan", role="lead",
                                  email="alex@example.com",
                                  certification_expiry="2027-06-30")
    services.assign_staff(store, group["id"], staff["id"], "2026-09-01")
    guardian = services.create_guardian(store, "Taylor Brooks",
                                        email="taylor@example.com")
    other = services.create_guardian(store, "Jordan Ellis",
                                     email="jordan@example.com")
    services.create_guardian(store, "Casey Nguyen",
                             email="casey@example.com")
    plan = services.create_tuition_plan(store, "Full Day", "800.00",
                                        sibling_discount_bp=1000)
    child = services.create_child(store, "Ava", "Brooks", "2023-06-01")
    services.link_guardian(store, child["id"], guardian["id"],
                           relationship="parent", is_primary=True,
                           can_pickup=True, emergency_order=1)
    services.link_guardian(store, child["id"], other["id"],
                           relationship="aunt", is_primary=False,
                           can_pickup=False, emergency_order=2)
    services.enroll_child(store, child["id"], group["id"], "2026-09-01",
                          plan_id=plan["id"])
    attendance = services.record_attendance(
        store, child["id"], "2026-09-01", check_in="08:00")
    services.check_out(store, attendance["id"], "16:00", guardian["id"])
    services.record_attendance(store, child["id"], "2026-09-02",
                               check_in="08:05")
    billing = services.generate_monthly_tuition(store, "2026-09",
                                                "2026-09-05")
    charge = billing["created"][0]
    services.record_payment(store, charge["id"], "2026-09-03", "200.00",
                            method="card")
    services.add_document(store, child["id"], "Immunization record",
                          document_type="immunization",
                          issued_date="2026-08-01", expiry_date="2027-08-01")
    services.record_incident(store, child["id"], "2026-09-02",
                             "Scraped knee.", incident_type="injury",
                             severity="low")
    services.record_daily_note(store, child["id"], "2026-09-02",
                               nap_minutes=60, meal_quality="most",
                               mood="happy")
    waiting = services.create_child(store, "Ella", "Thompson", "2024-01-01")
    services.add_to_waitlist(store, waiting["id"], "2026-08-15",
                             desired_group_id=group["id"], priority=5)
    return {
        "group": group, "staff": staff, "guardian": guardian,
        "other_guardian": other, "plan": plan, "child": child,
        "charge": charge, "waiting": waiting,
    }


def mutate_csv(text, fn):
    rows = list(csv.DictReader(io.StringIO(text)))
    fieldnames = list(rows[0]) if rows else text.splitlines()[0].split(",")
    fn(rows)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fieldnames,
                            lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


class CsvValidationTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.seed = seed_store(self.store)
        self.snapshot = io_csv.export_all(self.store)

    def fresh(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        return store

    def assert_import_all_rejected(self, table, fn):
        mapping = dict(self.snapshot)
        mapping[table] = mutate_csv(mapping[table], fn)
        fresh = self.fresh()
        with self.assertRaises(ValidationError):
            io_csv.import_all(fresh, mapping)
        # Atomic: nothing from the snapshot leaked into the fresh store.
        self.assertEqual(services.list_children(fresh), [])
        self.assertEqual(services.list_groups(fresh), [])

    def test_legitimate_round_trip_still_works(self):
        fresh = self.fresh()
        counts = io_csv.import_all(fresh, self.snapshot)
        self.assertEqual(counts["children"], 2)
        self.assertEqual(io_csv.export_all(fresh), self.snapshot)

    def test_settings_validation(self):
        cases = [
            ("unknown key", lambda rows: rows.append(
                {"key": "evil_key", "value": "1"})),
            ("tax_bp too large", lambda rows: [
                r.update(value="99999") for r in rows if r["key"] == "tax_bp"]),
            ("closing_time invalid", lambda rows: [
                r.update(value="99:99") for r in rows
                if r["key"] == "closing_time"]),
            ("warn days too large", lambda rows: [
                r.update(value="9999") for r in rows
                if r["key"] == "document_warn_days"]),
        ]
        for label, fn in cases:
            with self.subTest(label=label):
                self.assert_import_all_rejected("settings", fn)

    def test_settings_only_import_all_merges_not_wipes(self):
        fresh = self.fresh()
        counts = io_csv.import_all(
            fresh, {"settings": "key,value\ncenter_name,New Name\n"})
        self.assertEqual(counts, {"settings": 1})
        settings = services.get_settings(fresh)
        self.assertEqual(settings["center_name"], "New Name")
        self.assertEqual(settings["currency"], "USD")  # default kept
        self.assertEqual(settings["tax_bp"], "0")

    def test_children_validation(self):
        def enrolled(rows):
            return next(r for r in rows if r["status"] == "enrolled")

        cases = [
            ("bad dob", lambda rows: enrolled(rows).update(
                date_of_birth="2023-02-30")),
            ("bad status", lambda rows: enrolled(rows).update(
                status="expelled")),
            ("enrolled without group", lambda rows: enrolled(rows).update(
                group_id="")),
            ("age outside group bounds", lambda rows: enrolled(rows).update(
                date_of_birth="2020-01-01")),
            ("enrollment before birth", lambda rows: enrolled(rows).update(
                enrollment_date="2020-01-01")),
            ("capacity exceeded", lambda rows: rows.extend(
                dict(enrolled(rows), id=str(90 + i), first_name=f"Clone{i}")
                for i in range(2))),
        ]
        for label, fn in cases:
            with self.subTest(label=label):
                self.assert_import_all_rejected("children", fn)

    def test_charges_validation(self):
        cases = [
            ("discount exceeds amount",
             {"discount_cents": "90000", "total_cents": "0",
              "paid_cents": "0", "status": "paid"}),
            ("total mismatch", {"total_cents": "79999"}),
            ("paid exceeds total", {"paid_cents": "80001",
                                     "status": "paid"}),
            ("status inconsistent with partial payment",
             {"status": "open"}),
            ("voided with payment", {"status": "voided"}),
            ("bad period", {"period": "2026-13"}),
            ("tuition without period", {"period": ""}),
            ("bad kind", {"kind": "bribe"}),
            ("bad status", {"status": "pending"}),
            ("bad due date", {"due_date": "tomorrow"}),
        ]
        for label, changes in cases:
            with self.subTest(label=label):
                self.assert_import_all_rejected(
                    "charges", lambda rows, c=changes: rows[0].update(c))

    def test_payments_validation(self):
        cases = [
            ("zero amount", {"amount_cents": "0"}),
            ("negative amount", {"amount_cents": "-5"}),
            ("sum does not match paid_cents", {"amount_cents": "19000"}),
            ("bad method", {"method": "barter"}),
            ("bad date", {"payment_date": "2026-15-01"}),
        ]
        for label, changes in cases:
            with self.subTest(label=label):
                self.assert_import_all_rejected(
                    "payments", lambda rows, c=changes: rows[0].update(c))

    def test_attendance_validation(self):
        def checked_out(rows):
            return next(r for r in rows if r["status"] == "checked_out")

        def present(rows):
            return next(r for r in rows if r["status"] == "present")

        other_id = str(self.seed["other_guardian"]["id"])
        cases = [
            ("pickup guardian cannot pick up",
             lambda rows: checked_out(rows).update(
                 picked_up_by_guardian_id=other_id)),
            ("pickup guardian not linked",
             lambda rows: checked_out(rows).update(
                 picked_up_by_guardian_id="3")),
            ("pickup guardian missing",
             lambda rows: checked_out(rows).update(
                 picked_up_by_guardian_id="")),
            ("check_out not after check_in",
             lambda rows: checked_out(rows).update(check_out="08:00")),
            ("present without check_in",
             lambda rows: present(rows).update(check_in="")),
            ("absent with check_in",
             lambda rows: present(rows).update(status="absent")),
            ("bad date",
             lambda rows: present(rows).update(attendance_date="soon")),
        ]
        for label, fn in cases:
            with self.subTest(label=label):
                self.assert_import_all_rejected("attendance", fn)

    def test_other_tables_validation(self):
        cases = [
            ("two primary guardians", "child_guardians",
             lambda rows: rows[1].update(is_primary="1")),
            ("group capacity zero", "groups",
             lambda rows: rows[0].update(capacity="0")),
            ("group ratio zero", "groups",
             lambda rows: rows[0].update(ratio_children_per_staff="0")),
            ("group age bounds inverted", "groups",
             lambda rows: rows[0].update(age_max_months="6")),
            ("plan negative monthly", "tuition_plans",
             lambda rows: rows[0].update(monthly_cents="-1")),
            ("plan bp too large", "tuition_plans",
             lambda rows: rows[0].update(sibling_discount_bp="10001")),
            ("staff bad certification date", "staff",
             lambda rows: rows[0].update(certification_expiry="2027-99-01")),
            ("staff bad email", "staff",
             lambda rows: rows[0].update(email="not-an-email")),
            ("staff bad role", "staff",
             lambda rows: rows[0].update(role="principal")),
            ("guardian bad email", "guardians",
             lambda rows: rows[0].update(email="a@b")),
            ("document expiry before issued", "documents",
             lambda rows: rows[0].update(expiry_date="2026-01-01")),
            ("document bad type", "documents",
             lambda rows: rows[0].update(document_type="passport")),
            ("incident bad severity", "incidents",
             lambda rows: rows[0].update(severity="critical")),
            ("incident bad date", "incidents",
             lambda rows: rows[0].update(incident_date="yesterday")),
            ("daily note negative nap", "daily_notes",
             lambda rows: rows[0].update(nap_minutes="-1")),
            ("daily note bad mood", "daily_notes",
             lambda rows: rows[0].update(mood="ecstatic")),
            ("waitlist bad status", "waitlist",
             lambda rows: rows[0].update(status="pending")),
            ("waitlist offered without expiry", "waitlist",
             lambda rows: rows[0].update(status="offered",
                                         offer_expires="")),
            ("child plan end before start", "child_plans",
             lambda rows: rows[0].update(end_date="2026-08-01")),
            ("group staff end before start", "group_staff",
             lambda rows: rows[0].update(end_date="2026-08-01")),
        ]
        for label, table, fn in cases:
            with self.subTest(label=label):
                self.assert_import_all_rejected(table, fn)

    def test_single_table_import_validates_against_existing_state(self):
        # A charge claiming paid_cents with no payments in the DB.
        fresh = self.fresh()
        io_csv.import_csv(fresh, "groups", self.snapshot["groups"])
        io_csv.import_csv(fresh, "children", self.snapshot["children"])
        with self.assertRaises(ValidationError):
            io_csv.import_csv(fresh, "charges", self.snapshot["charges"])
        self.assertEqual(services.list_charges(fresh), [])

        # A payment that would break the sum for an existing charge.
        fresh2 = self.fresh()
        io_csv.import_all(fresh2, self.snapshot)
        bad_payment = mutate_csv(
            self.snapshot["payments"],
            lambda rows: rows.append(dict(rows[0], id="99",
                                          amount_cents="100")))
        with self.assertRaises(ValidationError):
            io_csv.import_csv(fresh2, "payments", bad_payment)

        # A second primary guardian link for an existing child.
        bad_link = mutate_csv(
            self.snapshot["child_guardians"],
            lambda rows: rows.append(dict(rows[0], id="99",
                                          guardian_id="3", is_primary="1")))
        with self.assertRaises(ValidationError):
            io_csv.import_csv(fresh2, "child_guardians", bad_link)

        # Checked-out attendance naming a can_pickup=0 guardian.
        bad_attendance = mutate_csv(
            self.snapshot["attendance"],
            lambda rows: rows.append(dict(
                next(r for r in rows if r["status"] == "checked_out"),
                id="99", attendance_date="2026-09-03",
                picked_up_by_guardian_id=str(
                    self.seed["other_guardian"]["id"]))))
        with self.assertRaises(ValidationError):
            io_csv.import_csv(fresh2, "attendance", bad_attendance)

    def test_formula_guard_whitespace_and_pipe(self):
        for sample in (" =2+5", "\n@handle", "\r\n-cmd", "|pipe", "  |pipe",
                       "\t=x", "' =quoted", "'|quoted"):
            with self.subTest(sample=sample):
                guarded = io_csv._guard_cell(sample)
                self.assertTrue(guarded.startswith("'"), guarded)
                self.assertEqual(io_csv._unguard_cell(guarded), sample)
        self.assertEqual(io_csv._guard_cell(" normal"), " normal")
        self.assertEqual(io_csv._guard_cell("'plain"), "'plain")


class ServiceRegressionTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.group = services.create_group(self.store, "Toddlers", 12, 72,
                                           10, ratio_children_per_staff=5)
        self.guardian = services.create_guardian(self.store, "Taylor Brooks")
        self.plan = services.create_tuition_plan(
            self.store, "Full Day", "800.00", sibling_discount_bp=1000)

    def make_child(self, first="Ava", guardian=None, primary=True):
        child = services.create_child(self.store, first, "Brooks",
                                      "2023-06-01")
        if guardian is not None:
            services.link_guardian(self.store, child["id"], guardian["id"],
                                   is_primary=primary, can_pickup=True)
        return child

    def enroll(self, child, plan=True):
        return services.enroll_child(
            self.store, child["id"], self.group["id"], "2026-09-01",
            plan_id=self.plan["id"] if plan else None)

    # M1
    def test_withdraw_only_enrolled(self):
        waiting = self.make_child()
        with self.assertRaises(ConflictError):
            services.withdraw_child(self.store, waiting["id"])
        with self.assertRaises(ConflictError):
            services.withdraw_child(self.store, waiting["id"],
                                    status="graduated")
        enrolled = self.make_child(first="Ben")
        self.enroll(enrolled)
        services.withdraw_child(self.store, enrolled["id"])
        with self.assertRaises(ConflictError):  # already withdrawn
            services.withdraw_child(self.store, enrolled["id"])

    # M2a
    def test_update_guardian_link(self):
        child = self.make_child(guardian=self.guardian)
        other = services.create_guardian(self.store, "Jordan Ellis")
        services.link_guardian(self.store, child["id"], other["id"],
                               can_pickup=True)
        updated = services.update_guardian_link(
            self.store, child["id"], other["id"], can_pickup=False,
            emergency_order=3, relationship="aunt")
        self.assertEqual(updated["can_pickup"], 0)
        self.assertEqual(updated["emergency_order"], 3)
        self.assertEqual(updated["relationship"], "aunt")
        # Primary switch clears the previous primary.
        services.update_guardian_link(self.store, child["id"], other["id"],
                                      is_primary=True)
        links = {row["guardian_id"]: row for row in
                 services.list_child_guardians(self.store, child["id"])}
        self.assertEqual(links[other["id"]]["is_primary"], 1)
        self.assertEqual(links[self.guardian["id"]]["is_primary"], 0)
        stranger = services.create_guardian(self.store, "Casey Nguyen")
        with self.assertRaises(NotFoundError):
            services.update_guardian_link(self.store, child["id"],
                                          stranger["id"], can_pickup=True)

    def test_update_guardian_link_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "cli.db")
            store = Store(db)
            seed = seed_store(store)
            child_id = seed["child"]["id"]
            guardian_id = seed["guardian"]["id"]
            store.close()
            with contextlib.redirect_stdout(io.StringIO()):
                code = cli.main(["--db", db, "update-guardian-link",
                                 str(child_id), str(guardian_id),
                                 "--no-can-pickup"])
            self.assertEqual(code, 0)
            store = Store(db)
            self.addCleanup(store.close)
            links = services.list_child_guardians(store, child_id)
            mine = next(r for r in links
                        if r["guardian_id"] == guardian_id)
            self.assertEqual(mine["can_pickup"], 0)

    # M2b / M2c
    def test_check_out_requires_enrolled(self):
        child = self.make_child(guardian=self.guardian)
        self.enroll(child)
        attendance = services.record_attendance(
            self.store, child["id"], "2026-09-01", check_in="08:00")
        services.withdraw_child(self.store, child["id"])
        with self.assertRaises(ConflictError):
            services.check_out(self.store, attendance["id"], "16:00",
                               self.guardian["id"])

    def test_record_attendance_date_bounds(self):
        child = self.make_child(guardian=self.guardian)
        self.enroll(child)  # enrollment 2026-09-01
        with self.assertRaises(ValidationError):
            services.record_attendance(self.store, child["id"],
                                       "2026-08-31", check_in="08:00")
        too_far = domain.add_days(domain.today_iso(), 367)
        with self.assertRaises(ValidationError):
            services.record_attendance(self.store, child["id"], too_far,
                                       status="absent")
        edge = domain.add_days(domain.today_iso(), 366)
        if edge >= "2026-09-01":
            row = services.record_attendance(self.store, child["id"], edge,
                                             status="absent")
            self.assertEqual(row["attendance_date"], edge)

    # M3
    def test_load_demo_requires_completely_empty(self):
        makers = [
            lambda s: services.create_group(s, "G", 0, 72, 5),
            lambda s: services.create_staff(s, "Alex Morgan"),
            lambda s: services.create_guardian(s, "Taylor Brooks"),
            lambda s: services.create_tuition_plan(s, "P", "10.00"),
        ]
        for make in makers:
            store = Store(":memory:")
            self.addCleanup(store.close)
            make(store)
            with self.assertRaises(ConflictError):
                services.load_demo(store)

    # M5
    def test_sibling_rank_only_among_billed_this_run(self):
        first = self.make_child(first="First", guardian=self.guardian)
        second = self.make_child(first="Second", guardian=self.guardian)
        third = self.make_child(first="Third", guardian=self.guardian)
        self.enroll(first, plan=False)  # skipped: no covering plan
        self.enroll(second)
        self.enroll(third)
        result = services.generate_monthly_tuition(
            self.store, "2026-09", "2026-09-05")
        self.assertEqual(result["skipped_child_ids"], [first["id"]])
        by_child = {c["child_id"]: c for c in result["created"]}
        self.assertEqual(by_child[second["id"]]["discount_cents"], 0)
        self.assertEqual(by_child[third["id"]]["discount_cents"], 8000)

    def test_sibling_rank_skips_already_billed(self):
        first = self.make_child(first="First", guardian=self.guardian)
        second = self.make_child(first="Second", guardian=self.guardian)
        self.enroll(first)
        self.enroll(second)
        services.create_charge(self.store, first["id"], "tuition",
                               "Tuition 2026-09", "800.00", "2026-09-05",
                               period="2026-09")
        result = services.generate_monthly_tuition(
            self.store, "2026-09", "2026-09-05")
        self.assertEqual(result["skipped_child_ids"], [first["id"]])
        self.assertEqual(len(result["created"]), 1)
        self.assertEqual(result["created"][0]["discount_cents"], 0)

    def test_inactive_plan_does_not_bill(self):
        child = self.make_child(guardian=self.guardian)
        self.enroll(child)
        services.set_tuition_plan_active(self.store, self.plan["id"], False)
        result = services.generate_monthly_tuition(
            self.store, "2026-09", "2026-09-05")
        self.assertEqual(result["created"], [])
        self.assertEqual(result["skipped_child_ids"], [child["id"]])

    # Low: late-fee exact description, expired offer, void payment.
    def test_late_fee_exact_description_match(self):
        services.update_setting(self.store, "closing_time", "17:00")
        child = self.make_child(guardian=self.guardian)
        self.enroll(child)
        attendance = services.record_attendance(
            self.store, child["id"], "2026-09-01", check_in="08:00")
        services.check_out(self.store, attendance["id"], "18:00",
                           self.guardian["id"])
        # A different charge merely containing the date is not a duplicate.
        services.create_charge(self.store, child["id"], "late_fee",
                               "Late pickup 2026-09-01 (waived note)",
                               "1.00", "2026-09-05")
        fee = services.create_late_fee_charge(
            self.store, attendance["id"], "2026-09-05")
        self.assertEqual(fee["description"], "Late pickup 2026-09-01")
        with self.assertRaises(ConflictError):
            services.create_late_fee_charge(
                self.store, attendance["id"], "2026-09-05")

    def test_promote_expired_offer_rejected(self):
        child = self.make_child()
        entry = services.add_to_waitlist(
            self.store, child["id"], "2026-08-01",
            desired_group_id=self.group["id"])
        services.offer_waitlist_place(self.store, entry["id"], "2026-08-31")
        with self.assertRaises(ConflictError):
            services.promote_from_waitlist(self.store, entry["id"],
                                           "2026-09-01")
        promoted = services.promote_from_waitlist(
            self.store, entry["id"], "2026-08-31")
        self.assertEqual(promoted["status"], "enrolled")

    def test_void_payment_on_voided_charge(self):
        child = self.make_child()
        charge = services.create_charge(self.store, child["id"], "meal",
                                        "Lunch", "50.00", "2026-09-05")
        services.void_charge(self.store, charge["id"])
        with self.store.transaction():
            cursor = self.store.execute(
                "INSERT INTO payments (charge_id, payment_date, "
                "amount_cents, method, voided) VALUES (?, '2026-09-02', "
                "1000, 'cash', 0)", (charge["id"],))
            payment_id = cursor.lastrowid
        with self.assertRaises(ConflictError):
            services.void_payment(self.store, payment_id)


class HugeInputTests(unittest.TestCase):
    def test_huge_money_and_int(self):
        huge = "9" * 5000
        with self.assertRaises(ValidationError):
            domain.parse_money_to_cents(huge)
        with self.assertRaises(ValidationError):
            domain.parse_money_to_cents(huge + ".00")
        with self.assertRaises(ValidationError):
            domain.validate_int(huge, "capacity", minimum=0, maximum=10)
        with self.assertRaises(ValidationError):
            domain.validate_int("9" * 19, "capacity", minimum=0,
                                maximum=10 ** 30)

    def test_ascii_digits_only(self):
        arabic_indic = "١٢٣"  # Arabic-Indic digits, int() would parse
        with self.assertRaises(ValidationError):
            domain.parse_money_to_cents(arabic_indic)
        with self.assertRaises(ValidationError):
            domain.validate_int(arabic_indic, "capacity", minimum=0,
                                maximum=1000)
        with self.assertRaises(ValidationError):
            domain.validate_date("٢٠٢٦-٠٩-٠١")

    def test_expiry_warn_days_bounded(self):
        with self.assertRaises(ValidationError):
            domain.expiry_state("2027-01-01", "2026-09-01", warn_days=3651)
        with self.assertRaises(ValidationError):
            domain.expiry_state("2027-01-01", "2026-09-01",
                                warn_days=10 ** 9)
        self.assertEqual(
            domain.expiry_state("2027-01-01", "2026-09-01", warn_days=3650),
            "expiring")

    def test_csv_huge_int_cell(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        header = ("id,name,age_min_months,age_max_months,capacity,"
                  "ratio_children_per_staff,active,notes,created_at")
        for bad in ("9" * 19, "9" * 5000, "١٢"):
            with self.subTest(bad=bad[:12]):
                text = (header + f"\n1,Good,0,12,{bad},4,1,,"
                        "2026-01-01 00:00:00\n")
                with self.assertRaises(ValidationError):
                    io_csv.import_csv(store, "groups", text)

    def test_web_id_field_huge_and_non_ascii(self):
        for bad in ("9" * 19, "9" * 5000, "١٢٣", "12a", "", "0"):
            with self.subTest(bad=bad[:12]):
                with self.assertRaises(ValidationError):
                    web._Handler._id_field({"charge_id": [bad]}, "charge_id")
        self.assertEqual(
            web._Handler._id_field({"charge_id": ["42"]}, "charge_id"), 42)


class LockedAndSnapshotTests(unittest.TestCase):
    def test_locked_database_raises_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "locked.db")
            store = Store(path)
            self.addCleanup(store.close)
            store.conn.execute("PRAGMA busy_timeout = 100")
            other = sqlite3.connect(path)
            self.addCleanup(other.close)
            other.execute("BEGIN IMMEDIATE")
            other.execute(
                "UPDATE settings SET value = 'x' WHERE key = 'currency'")
            try:
                with self.assertRaises(ConflictError):
                    services.create_group(store, "Toddlers", 12, 72, 10)
            finally:
                other.execute("ROLLBACK")
            # Usable again once the lock is released.
            group = services.create_group(store, "Toddlers", 12, 72, 10)
            self.assertEqual(group["name"], "Toddlers")

    def test_read_snapshot_is_consistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "snap.db")
            store = Store(path)
            self.addCleanup(store.close)
            services.update_setting(store, "center_name", "Before")
            other = sqlite3.connect(path)
            self.addCleanup(other.close)
            with store.read_snapshot():
                self.assertEqual(
                    reports.dashboard(store)["center_name"], "Before")
                other.execute(
                    "UPDATE settings SET value = 'After' "
                    "WHERE key = 'center_name'")
                other.commit()
                # Still the snapshot value, for dashboard and export.
                self.assertEqual(
                    reports.dashboard(store)["center_name"], "Before")
                self.assertIn("Before",
                              io_csv.export_all(store)["settings"])
            self.assertEqual(
                reports.dashboard(store)["center_name"], "After")


class WebRegressionTests(unittest.TestCase):
    TOKEN = "test-token-123"

    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.seed = seed_store(self.store)
        self.server = web.make_server(self.store, "127.0.0.1", 0,
                                      self.TOKEN)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            data = response.read().decode("utf-8")
            return response.status, dict(response.getheaders()), data
        finally:
            conn.close()

    def cookie(self):
        return {"Cookie": f"{web.COOKIE_NAME}={self.TOKEN}"}

    def test_query_token_redirects_without_token(self):
        status, headers, _body = self.request(
            "GET", f"/reports?period=2026-09&token={self.TOKEN}")
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/reports?period=2026-09")
        self.assertNotIn(self.TOKEN, headers.get("Location", ""))
        self.assertIn("HttpOnly", headers.get("Set-Cookie", ""))

    def test_wrong_or_empty_query_token_keeps_cookie_auth(self):
        for path in ("/?token=wrong", "/?token="):
            with self.subTest(path=path):
                status, _headers, _body = self.request(
                    "GET", path, headers=self.cookie())
                self.assertEqual(status, 200)

    def test_bearer_scheme_case_insensitive(self):
        for scheme in ("bearer", "BEARER", "BeArEr"):
            with self.subTest(scheme=scheme):
                status, _headers, _body = self.request(
                    "GET", "/",
                    headers={"Authorization": f"{scheme} {self.TOKEN}"})
                self.assertEqual(status, 200)

    def test_huge_id_post_is_400_not_crash(self):
        csrf = web._csrf_token(self.TOKEN)
        body = urllib.parse.urlencode({
            "csrf_token": csrf, "charge_id": "9" * 5000,
            "payment_date": "2026-09-05", "amount": "1.00"})
        status, _headers, _body = self.request(
            "POST", "/charges/pay",
            headers={**self.cookie(),
                     "Content-Type": "application/x-www-form-urlencoded"},
            body=body)
        self.assertEqual(status, 400)

    def test_unexpected_error_is_500_and_server_survives(self):
        original = reports.dashboard

        def boom(store, on_date=None):
            raise RuntimeError("boom")

        reports.dashboard = boom
        try:
            status, _headers, body = self.request(
                "GET", "/", headers=self.cookie())
        finally:
            reports.dashboard = original
        self.assertEqual(status, 500)
        self.assertNotIn("boom", body)
        status, _headers, _body = self.request(
            "GET", "/", headers=self.cookie())
        self.assertEqual(status, 200)

    def test_handler_socket_timeout(self):
        self.assertEqual(web._Handler.timeout, 30)


if __name__ == "__main__":
    unittest.main()
