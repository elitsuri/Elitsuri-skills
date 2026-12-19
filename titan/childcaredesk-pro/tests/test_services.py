"""Tests for childcaredesk.services (fictional data only)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from childcaredesk import services  # noqa: E402
from childcaredesk.errors import (  # noqa: E402
    ConflictError,
    NotFoundError,
    ValidationError,
)
from childcaredesk.store import Store  # noqa: E402


class ServicesTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        # Group for 24-47 month olds, capacity 2.
        self.group = services.create_group(self.store, "Toddlers", 24, 47, 2)
        self.plan = services.create_tuition_plan(
            self.store, "Full Day", "800.00", registration="100.00",
            sibling_discount_bp=1000)
        self.guardian = services.create_guardian(
            self.store, "Taylor Brooks", email="taylor@example.com",
            phone="555-0201")

    def make_child(self, first="Mia", last="Brooks", dob="2024-06-15",
                   guardian=None, primary=True, can_pickup=True):
        child = services.create_child(self.store, first, last, dob)
        if guardian is not None:
            services.link_guardian(
                self.store, child["id"], guardian["id"], relationship="parent",
                is_primary=primary, can_pickup=can_pickup, emergency_order=1)
        return child

    def enroll(self, child, group=None, date="2026-09-01", plan=None):
        return services.enroll_child(
            self.store, child["id"], (group or self.group)["id"], date,
            plan_id=(plan or self.plan)["id"] if plan is not False else None)


class TestSettings(ServicesTestCase):
    def test_defaults_present(self):
        settings = services.get_settings(self.store)
        self.assertEqual(settings["center_name"], "My Childcare Center")
        self.assertEqual(settings["closing_time"], "17:00")
        self.assertEqual(settings["late_fee_per_15min_cents"], "500")

    def test_update_valid_settings(self):
        services.update_setting(self.store, "center_name", "Sunshine Center")
        services.update_setting(self.store, "tax_bp", "825")
        services.update_setting(self.store, "closing_time", "18:30")
        services.update_setting(self.store, "late_grace_minutes", 15)
        services.update_setting(self.store, "document_warn_days", "45")
        settings = services.get_settings(self.store)
        self.assertEqual(settings["center_name"], "Sunshine Center")
        self.assertEqual(settings["tax_bp"], "825")
        self.assertEqual(settings["closing_time"], "18:30")
        self.assertEqual(settings["late_grace_minutes"], "15")
        self.assertEqual(settings["document_warn_days"], "45")

    def test_late_fee_money_string_and_cents_string(self):
        services.update_setting(self.store, "late_fee_per_15min_cents", "7.50")
        self.assertEqual(
            services.get_settings(self.store)["late_fee_per_15min_cents"], "750")
        services.update_setting(self.store, "late_fee_per_15min_cents", "600")
        self.assertEqual(
            services.get_settings(self.store)["late_fee_per_15min_cents"], "600")

    def test_unknown_setting_rejected(self):
        with self.assertRaises(ValidationError):
            services.update_setting(self.store, "nope", "x")

    def test_invalid_setting_values_rejected(self):
        for key, value in [
            ("tax_bp", "10001"), ("tax_bp", "-1"), ("closing_time", "25:00"),
            ("late_grace_minutes", "241"), ("document_warn_days", "366"),
            ("center_name", "   "), ("currency", ""),
        ]:
            with self.subTest(key=key, value=value):
                with self.assertRaises(ValidationError):
                    services.update_setting(self.store, key, value)


class TestCrud(ServicesTestCase):
    def test_group_crud_and_duplicate_name_case_insensitive(self):
        self.assertEqual(services.get_group(self.store, self.group["id"])["name"],
                         "Toddlers")
        self.assertEqual(len(services.list_groups(self.store)), 1)
        with self.assertRaises(ConflictError):
            services.create_group(self.store, "toddlers", 12, 35, 10)

    def test_group_validation(self):
        with self.assertRaises(ValidationError):  # max < min
            services.create_group(self.store, "Bad", 40, 30, 10)
        with self.assertRaises(ValidationError):  # capacity 0
            services.create_group(self.store, "Bad2", 12, 30, 0)
        with self.assertRaises(NotFoundError):
            services.get_group(self.store, 9999)

    def test_group_active_toggle_and_filter(self):
        services.set_group_active(self.store, self.group["id"], False)
        self.assertEqual(services.list_groups(self.store, active_only=True), [])
        self.assertEqual(len(services.list_groups(self.store)), 1)
        services.set_group_active(self.store, self.group["id"], True)
        self.assertEqual(len(services.list_groups(self.store, active_only=True)), 1)

    def test_staff_crud(self):
        staff = services.create_staff(
            self.store, "Alex Morgan", role="lead", email="alex@example.com",
            certification_expiry="2027-06-30")
        self.assertEqual(services.get_staff(self.store, staff["id"])["role"], "lead")
        services.set_staff_active(self.store, staff["id"], False)
        self.assertEqual(services.list_staff(self.store, active_only=True), [])
        with self.assertRaises(ValidationError):
            services.create_staff(self.store, "Bad Role", role="principal")
        with self.assertRaises(ValidationError):
            services.create_staff(self.store, "Bad Email", email="not-an-email")

    def test_guardian_crud(self):
        self.assertEqual(
            services.get_guardian(self.store, self.guardian["id"])["full_name"],
            "Taylor Brooks")
        self.assertEqual(len(services.list_guardians(self.store)), 1)
        with self.assertRaises(NotFoundError):
            services.get_guardian(self.store, 4242)

    def test_plan_crud_money_strings_and_duplicate(self):
        self.assertEqual(self.plan["monthly_cents"], 80000)
        self.assertEqual(self.plan["registration_cents"], 10000)
        with self.assertRaises(ConflictError):
            services.create_tuition_plan(self.store, "full day", "1.00")
        services.set_tuition_plan_active(self.store, self.plan["id"], False)
        self.assertEqual(
            services.list_tuition_plans(self.store, active_only=True), [])
        with self.assertRaises(ValidationError):
            services.create_tuition_plan(self.store, "Bad", "10.999")
        with self.assertRaises(ValidationError):
            services.create_tuition_plan(
                self.store, "Bad2", "10.00", sibling_discount_bp=10001)


class TestStaffAssignments(ServicesTestCase):
    def setUp(self):
        super().setUp()
        self.staff = services.create_staff(self.store, "Alex Morgan", role="lead")

    def test_assign_and_list_with_names(self):
        row = services.assign_staff(
            self.store, self.group["id"], self.staff["id"], "2026-09-01")
        self.assertEqual(row["group_name"], "Toddlers")
        self.assertEqual(row["staff_name"], "Alex Morgan")
        listed = services.list_group_staff(
            self.store, group_id=self.group["id"], on_date="2026-10-01")
        self.assertEqual(len(listed), 1)
        self.assertEqual(
            services.list_group_staff(self.store, on_date="2026-08-01"), [])

    def test_overlapping_assignment_conflict(self):
        services.assign_staff(
            self.store, self.group["id"], self.staff["id"], "2026-09-01")
        with self.assertRaises(ConflictError):
            services.assign_staff(
                self.store, self.group["id"], self.staff["id"], "2027-01-01")
        # A different group is fine.
        other = services.create_group(self.store, "Preschool", 36, 59, 20)
        services.assign_staff(self.store, other["id"], self.staff["id"], "2026-09-01")

    def test_ended_assignment_allows_new_non_overlapping(self):
        row = services.assign_staff(
            self.store, self.group["id"], self.staff["id"],
            "2026-09-01", end_date="2026-12-31")
        services.assign_staff(
            self.store, self.group["id"], self.staff["id"], "2027-01-01")
        with self.assertRaises(ConflictError):  # already ended
            services.end_staff_assignment(self.store, row["id"], "2027-06-30")

    def test_end_assignment(self):
        row = services.assign_staff(
            self.store, self.group["id"], self.staff["id"], "2026-09-01")
        ended = services.end_staff_assignment(self.store, row["id"], "2026-12-31")
        self.assertEqual(ended["end_date"], "2026-12-31")
        with self.assertRaises(ValidationError):
            row2 = services.assign_staff(
                self.store, self.group["id"],
                services.create_staff(self.store, "Jamie Lee")["id"], "2026-09-01")
            services.end_staff_assignment(self.store, row2["id"], "2026-08-01")

    def test_inactive_staff_or_group_rejected(self):
        services.set_staff_active(self.store, self.staff["id"], False)
        with self.assertRaises(ConflictError):
            services.assign_staff(
                self.store, self.group["id"], self.staff["id"], "2026-09-01")
        services.set_staff_active(self.store, self.staff["id"], True)
        services.set_group_active(self.store, self.group["id"], False)
        with self.assertRaises(ConflictError):
            services.assign_staff(
                self.store, self.group["id"], self.staff["id"], "2026-09-01")


class TestChildrenAndGuardians(ServicesTestCase):
    def test_create_child_starts_waitlist_no_group(self):
        child = self.make_child()
        self.assertEqual(child["status"], "waitlist")
        self.assertIsNone(child["group_id"])
        self.assertIsNone(child["group_name"])
        fetched = services.get_child(self.store, child["id"])
        self.assertEqual(fetched["child_name"], "Mia Brooks")
        self.assertEqual(
            len(services.list_children(self.store, status="waitlist")), 1)
        self.assertEqual(
            services.list_children(self.store, status="enrolled"), [])

    def test_link_guardian_primary_switch_clears_old(self):
        child = self.make_child(guardian=self.guardian)
        other = services.create_guardian(self.store, "Jordan Ellis")
        services.link_guardian(
            self.store, child["id"], other["id"], is_primary=True)
        links = services.list_child_guardians(self.store, child["id"])
        primaries = [l for l in links if l["is_primary"]]
        self.assertEqual(len(primaries), 1)
        self.assertEqual(primaries[0]["guardian_id"], other["id"])
        self.assertEqual(links[0]["guardian_name"], "Jordan Ellis")

    def test_duplicate_link_conflict(self):
        child = self.make_child(guardian=self.guardian)
        with self.assertRaises(ConflictError):
            services.link_guardian(self.store, child["id"], self.guardian["id"])

    def test_link_missing_entities(self):
        child = self.make_child()
        with self.assertRaises(NotFoundError):
            services.link_guardian(self.store, child["id"], 9999)
        with self.assertRaises(NotFoundError):
            services.link_guardian(self.store, 9999, self.guardian["id"])


class TestEnrollment(ServicesTestCase):
    def test_enroll_happy_path_with_plan(self):
        child = self.make_child(guardian=self.guardian)
        enrolled = self.enroll(child)
        self.assertEqual(enrolled["status"], "enrolled")
        self.assertEqual(enrolled["group_name"], "Toddlers")
        self.assertEqual(enrolled["enrollment_date"], "2026-09-01")
        plans = services.list_child_plans(self.store, child["id"])
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]["plan_name"], "Full Day")
        self.assertEqual(plans[0]["start_date"], "2026-09-01")

    def test_capacity_enforced(self):
        for i in range(2):
            self.enroll(self.make_child(first=f"Kid{i}"))
        third = self.make_child(first="Kid2")
        with self.assertRaises(ConflictError):
            self.enroll(third)
        # Third child is untouched (still waitlist, no plan assigned).
        self.assertEqual(
            services.get_child(self.store, third["id"])["status"], "waitlist")
        self.assertEqual(services.list_child_plans(self.store, third["id"]), [])

    def test_age_bounds_inclusive(self):
        # Born 2024-09-01: exactly 24 months on 2026-09-01 (min, ok).
        young = self.make_child(first="Young", dob="2024-09-01")
        self.enroll(young)
        # Born 2022-10-01: exactly 47 months on 2026-09-01 (max, ok).
        old = self.make_child(first="Old", dob="2022-10-01")
        self.enroll(old)

    def test_age_too_young_and_too_old(self):
        too_young = self.make_child(first="Baby", dob="2024-09-02")  # 23 months
        with self.assertRaises(ConflictError):
            self.enroll(too_young)
        too_old = self.make_child(first="Big", dob="2022-09-01")  # 48 months
        with self.assertRaises(ConflictError):
            self.enroll(too_old)

    def test_enroll_enrolled_child_conflict_and_inactive_group(self):
        child = self.make_child()
        self.enroll(child)
        with self.assertRaises(ConflictError):
            self.enroll(child)
        other = self.make_child(first="Other")
        services.set_group_active(self.store, self.group["id"], False)
        with self.assertRaises(ConflictError):
            self.enroll(other)

    def test_enroll_marks_waitlist_accepted(self):
        child = self.make_child()
        entry = services.add_to_waitlist(
            self.store, child["id"], "2026-08-01",
            desired_group_id=self.group["id"])
        self.enroll(child)
        rows = services.list_waitlist(self.store, status="accepted")
        self.assertEqual([r["id"] for r in rows], [entry["id"]])

    def test_withdraw_clears_group_and_ends_plan(self):
        child = self.make_child()
        self.enroll(child)
        withdrawn = services.withdraw_child(self.store, child["id"])
        self.assertEqual(withdrawn["status"], "withdrawn")
        self.assertIsNone(withdrawn["group_id"])
        plans = services.list_child_plans(self.store, child["id"])
        self.assertNotEqual(plans[0]["end_date"], "")
        # Can re-enroll after withdrawal (new plan starts later, no overlap
        # only if the old plan ended before the new start; use a far date
        # within age bounds by enrolling without a plan).
        again = services.enroll_child(
            self.store, child["id"], self.group["id"], "2026-09-02")
        self.assertEqual(again["status"], "enrolled")

    def test_withdraw_invalid_status(self):
        child = self.make_child()
        with self.assertRaises(ValidationError):
            services.withdraw_child(self.store, child["id"], status="enrolled")

    def test_assign_plan_overlap_and_inactive(self):
        child = self.make_child()
        services.assign_plan(
            self.store, child["id"], self.plan["id"],
            "2026-09-01", end_date="2026-12-31")
        with self.assertRaises(ConflictError):
            services.assign_plan(
                self.store, child["id"], self.plan["id"], "2026-12-31")
        services.assign_plan(
            self.store, child["id"], self.plan["id"], "2027-01-01")
        inactive = services.create_tuition_plan(self.store, "Old Plan", "10.00")
        services.set_tuition_plan_active(self.store, inactive["id"], False)
        child2 = self.make_child(first="Two")
        with self.assertRaises(ConflictError):
            services.assign_plan(
                self.store, child2["id"], inactive["id"], "2026-09-01")


class TestAttendance(ServicesTestCase):
    def setUp(self):
        super().setUp()
        self.child = self.make_child(guardian=self.guardian)
        self.enroll(self.child)

    def test_record_present_and_check_out_authorized(self):
        row = services.record_attendance(
            self.store, self.child["id"], "2026-09-02", check_in="08:05")
        self.assertEqual(row["status"], "present")
        self.assertEqual(row["child_name"], "Mia Brooks")
        out = services.check_out(
            self.store, row["id"], "16:45", self.guardian["id"])
        self.assertEqual(out["status"], "checked_out")
        self.assertEqual(out["picked_up_by_guardian_id"], self.guardian["id"])
        self.assertEqual(out["picked_up_by_name"], "Taylor Brooks")

    def test_pickup_by_unlinked_guardian_rejected(self):
        row = services.record_attendance(
            self.store, self.child["id"], "2026-09-02", check_in="08:05")
        stranger = services.create_guardian(self.store, "Stranger Person")
        with self.assertRaises(ConflictError):
            services.check_out(self.store, row["id"], "16:00", stranger["id"])
        # Still present afterwards.
        listed = services.list_attendance(self.store, child_id=self.child["id"])
        self.assertEqual(listed[0]["status"], "present")

    def test_pickup_by_linked_without_permission_rejected(self):
        row = services.record_attendance(
            self.store, self.child["id"], "2026-09-02", check_in="08:05")
        aunt = services.create_guardian(self.store, "Aunt May")
        services.link_guardian(
            self.store, self.child["id"], aunt["id"], relationship="aunt",
            can_pickup=False)
        with self.assertRaises(ConflictError):
            services.check_out(self.store, row["id"], "16:00", aunt["id"])

    def test_attendance_rules(self):
        with self.assertRaises(ValidationError):  # present needs check_in
            services.record_attendance(self.store, self.child["id"], "2026-09-02")
        with self.assertRaises(ValidationError):  # absent forbids check_in
            services.record_attendance(
                self.store, self.child["id"], "2026-09-02",
                check_in="08:00", status="absent")
        services.record_attendance(
            self.store, self.child["id"], "2026-09-02", status="sick")
        with self.assertRaises(ConflictError):  # duplicate child+date
            services.record_attendance(
                self.store, self.child["id"], "2026-09-02", check_in="08:00")

    def test_attendance_requires_enrolled(self):
        waiting = self.make_child(first="Waiting")
        with self.assertRaises(ConflictError):
            services.record_attendance(
                self.store, waiting["id"], "2026-09-02", check_in="08:00")

    def test_check_out_must_be_after_check_in_and_present(self):
        row = services.record_attendance(
            self.store, self.child["id"], "2026-09-02", check_in="08:05")
        with self.assertRaises(ValidationError):
            services.check_out(self.store, row["id"], "08:05", self.guardian["id"])
        services.check_out(self.store, row["id"], "16:00", self.guardian["id"])
        with self.assertRaises(ConflictError):  # double check-out
            services.check_out(self.store, row["id"], "16:30", self.guardian["id"])

    def test_list_attendance_filters(self):
        services.record_attendance(
            self.store, self.child["id"], "2026-09-02", check_in="08:05")
        self.assertEqual(len(services.list_attendance(
            self.store, attendance_date="2026-09-02")), 1)
        self.assertEqual(len(services.list_attendance(
            self.store, group_id=self.group["id"])), 1)
        self.assertEqual(services.list_attendance(
            self.store, attendance_date="2026-09-03"), [])


class TestLateFee(ServicesTestCase):
    def setUp(self):
        super().setUp()
        self.child = self.make_child(guardian=self.guardian)
        self.enroll(self.child)
        # Defaults: closing 17:00, grace 10 min, fee 500 cents / 15 min.

    def _checked_out(self, date, check_out_time):
        row = services.record_attendance(
            self.store, self.child["id"], date, check_in="08:00")
        return services.check_out(
            self.store, row["id"], check_out_time, self.guardian["id"])

    def test_late_minutes_with_grace(self):
        on_time = self._checked_out("2026-09-02", "17:10")
        self.assertEqual(
            services.late_pickup_minutes(self.store, on_time["id"]), 0)
        late = self._checked_out("2026-09-03", "17:40")
        self.assertEqual(services.late_pickup_minutes(self.store, late["id"]), 30)

    def test_late_minutes_not_checked_out_is_zero(self):
        row = services.record_attendance(
            self.store, self.child["id"], "2026-09-02", check_in="08:00")
        self.assertEqual(services.late_pickup_minutes(self.store, row["id"]), 0)

    def test_late_fee_ceil_blocks(self):
        late = self._checked_out("2026-09-03", "17:41")  # 31 late -> 3 blocks
        charge = services.create_late_fee_charge(
            self.store, late["id"], "2026-09-10")
        self.assertEqual(charge["kind"], "late_fee")
        self.assertEqual(charge["amount_cents"], 1500)
        self.assertEqual(charge["total_cents"], 1500)
        self.assertEqual(charge["description"], "Late pickup 2026-09-03")

    def test_late_fee_exact_block_and_duplicate_rejected(self):
        late = self._checked_out("2026-09-03", "17:25")  # 15 late -> 1 block
        charge = services.create_late_fee_charge(
            self.store, late["id"], "2026-09-10")
        self.assertEqual(charge["total_cents"], 500)
        with self.assertRaises(ConflictError):
            services.create_late_fee_charge(self.store, late["id"], "2026-09-11")

    def test_late_fee_not_late_rejected(self):
        on_time = self._checked_out("2026-09-02", "16:59")
        with self.assertRaises(ConflictError):
            services.create_late_fee_charge(self.store, on_time["id"], "2026-09-10")

    def test_late_fee_uses_settings(self):
        services.update_setting(self.store, "closing_time", "18:00")
        services.update_setting(self.store, "late_grace_minutes", "0")
        services.update_setting(self.store, "late_fee_per_15min_cents", "2.00")
        late = self._checked_out("2026-09-03", "18:16")  # 16 late -> 2 blocks
        charge = services.create_late_fee_charge(
            self.store, late["id"], "2026-09-10")
        self.assertEqual(charge["total_cents"], 400)


class TestBilling(ServicesTestCase):
    def setUp(self):
        super().setUp()
        self.child = self.make_child(guardian=self.guardian)
        self.enroll(self.child)

    def test_create_charge_with_discount_and_tax(self):
        services.update_setting(self.store, "tax_bp", "1000")  # 10%
        charge = services.create_charge(
            self.store, self.child["id"], "activity", "Field trip",
            "100.00", "2026-09-15", discount="20.00")
        self.assertEqual(charge["amount_cents"], 10000)
        self.assertEqual(charge["discount_cents"], 2000)
        self.assertEqual(charge["tax_cents"], 800)
        self.assertEqual(charge["total_cents"], 8800)
        self.assertEqual(charge["balance_cents"], 8800)
        self.assertEqual(charge["child_name"], "Mia Brooks")
        self.assertEqual(charge["status"], "open")

    def test_create_charge_validation(self):
        with self.assertRaises(ValidationError):  # discount > amount
            services.create_charge(
                self.store, self.child["id"], "meal", "Lunch", "10.00",
                "2026-09-15", discount="11.00")
        with self.assertRaises(ValidationError):  # tuition needs period
            services.create_charge(
                self.store, self.child["id"], "tuition", "Tuition",
                "800.00", "2026-09-15")
        with self.assertRaises(ValidationError):  # bad kind
            services.create_charge(
                self.store, self.child["id"], "rent", "Rent", "10.00",
                "2026-09-15")

    def test_duplicate_tuition_charge_conflict_until_voided(self):
        charge = services.create_charge(
            self.store, self.child["id"], "tuition", "Tuition Sep",
            "800.00", "2026-09-05", period="2026-09")
        with self.assertRaises(ConflictError):
            services.create_charge(
                self.store, self.child["id"], "tuition", "Again",
                "800.00", "2026-09-05", period="2026-09")
        services.void_charge(self.store, charge["id"])
        replacement = services.create_charge(
            self.store, self.child["id"], "tuition", "Replacement",
            "800.00", "2026-09-05", period="2026-09")
        self.assertEqual(replacement["status"], "open")

    def test_zero_total_charge_is_paid(self):
        charge = services.create_charge(
            self.store, self.child["id"], "other", "Free", "0.00", "2026-09-15")
        self.assertEqual(charge["status"], "paid")
        self.assertEqual(charge["balance_cents"], 0)

    def test_partial_then_full_payment(self):
        charge = services.create_charge(
            self.store, self.child["id"], "meal", "Lunch", "100.00", "2026-09-15")
        payment = services.record_payment(
            self.store, charge["id"], "2026-09-10", "40.00", method="card")
        self.assertEqual(payment["amount_cents"], 4000)
        self.assertEqual(payment["charge_status"], "partially_paid")
        self.assertEqual(payment["balance_cents"], 6000)
        fetched = services.get_charge(self.store, charge["id"])
        self.assertEqual(fetched["status"], "partially_paid")
        self.assertEqual(fetched["paid_cents"], 4000)
        services.record_payment(self.store, charge["id"], "2026-09-12", "60.00")
        fetched = services.get_charge(self.store, charge["id"])
        self.assertEqual(fetched["status"], "paid")
        self.assertEqual(fetched["balance_cents"], 0)
        self.assertEqual(len(services.list_payments(
            self.store, charge_id=charge["id"])), 2)

    def test_overpayment_rejected_and_nothing_recorded(self):
        charge = services.create_charge(
            self.store, self.child["id"], "meal", "Lunch", "100.00", "2026-09-15")
        with self.assertRaises(ConflictError):
            services.record_payment(
                self.store, charge["id"], "2026-09-10", "100.01")
        services.record_payment(self.store, charge["id"], "2026-09-10", "90.00")
        with self.assertRaises(ConflictError):
            services.record_payment(
                self.store, charge["id"], "2026-09-11", "10.01")
        fetched = services.get_charge(self.store, charge["id"])
        self.assertEqual(fetched["paid_cents"], 9000)
        self.assertEqual(len(services.list_payments(self.store)), 1)

    def test_payment_validation(self):
        charge = services.create_charge(
            self.store, self.child["id"], "meal", "Lunch", "100.00", "2026-09-15")
        with self.assertRaises(ValidationError):
            services.record_payment(self.store, charge["id"], "2026-09-10", "0.00")
        with self.assertRaises(ValidationError):
            services.record_payment(
                self.store, charge["id"], "2026-09-10", "10.00", method="barter")
        services.void_charge(self.store, charge["id"])
        with self.assertRaises(ConflictError):  # voided charge
            services.record_payment(self.store, charge["id"], "2026-09-10", "10.00")

    def test_void_payment_recomputes_and_double_void_conflict(self):
        charge = services.create_charge(
            self.store, self.child["id"], "meal", "Lunch", "100.00", "2026-09-15")
        payment = services.record_payment(
            self.store, charge["id"], "2026-09-10", "100.00")
        self.assertEqual(
            services.get_charge(self.store, charge["id"])["status"], "paid")
        voided = services.void_payment(self.store, payment["id"])
        self.assertEqual(voided["voided"], 1)
        fetched = services.get_charge(self.store, charge["id"])
        self.assertEqual(fetched["status"], "open")
        self.assertEqual(fetched["paid_cents"], 0)
        with self.assertRaises(ConflictError):
            services.void_payment(self.store, payment["id"])

    def test_void_charge_with_payments_rejected(self):
        charge = services.create_charge(
            self.store, self.child["id"], "meal", "Lunch", "100.00", "2026-09-15")
        services.record_payment(self.store, charge["id"], "2026-09-10", "10.00")
        with self.assertRaises(ConflictError):
            services.void_charge(self.store, charge["id"])

    def test_list_charges_filters(self):
        services.create_charge(
            self.store, self.child["id"], "tuition", "Sep", "800.00",
            "2026-09-05", period="2026-09")
        services.create_charge(
            self.store, self.child["id"], "meal", "Lunch", "50.00", "2026-09-15")
        self.assertEqual(len(services.list_charges(
            self.store, child_id=self.child["id"])), 2)
        self.assertEqual(len(services.list_charges(
            self.store, period="2026-09")), 1)
        self.assertEqual(len(services.list_charges(
            self.store, status="open")), 2)
        self.assertEqual(services.list_charges(self.store, status="paid"), [])


class TestMonthlyTuition(ServicesTestCase):
    def test_sibling_discount_first_full_second_discounted(self):
        # Two siblings sharing the primary guardian; plan is 800.00 with
        # a 10% (1000 bp) sibling discount.
        first = self.make_child(first="First", guardian=self.guardian)
        second = self.make_child(first="Second", guardian=self.guardian)
        self.enroll(first)
        self.enroll(second)
        result = services.generate_monthly_tuition(
            self.store, "2026-09", "2026-09-05")
        self.assertEqual(result["skipped_child_ids"], [])
        self.assertEqual(len(result["created"]), 2)
        by_child = {c["child_id"]: c for c in result["created"]}
        self.assertEqual(by_child[first["id"]]["discount_cents"], 0)
        self.assertEqual(by_child[first["id"]]["total_cents"], 80000)
        self.assertEqual(by_child[second["id"]]["discount_cents"], 8000)
        self.assertEqual(by_child[second["id"]]["total_cents"], 72000)
        self.assertEqual(by_child[first["id"]]["kind"], "tuition")
        self.assertEqual(by_child[first["id"]]["period"], "2026-09")

    def test_no_discount_without_shared_primary_guardian(self):
        other_guardian = services.create_guardian(self.store, "Jordan Ellis")
        first = self.make_child(first="First", guardian=self.guardian)
        second = self.make_child(first="Second", guardian=other_guardian)
        self.enroll(first)
        self.enroll(second)
        result = services.generate_monthly_tuition(
            self.store, "2026-09", "2026-09-05")
        self.assertTrue(
            all(c["discount_cents"] == 0 for c in result["created"]))

    def test_idempotent_second_run_creates_nothing(self):
        child = self.make_child(guardian=self.guardian)
        self.enroll(child)
        first = services.generate_monthly_tuition(
            self.store, "2026-09", "2026-09-05")
        self.assertEqual(len(first["created"]), 1)
        second = services.generate_monthly_tuition(
            self.store, "2026-09", "2026-09-05")
        self.assertEqual(second["created"], [])
        self.assertEqual(second["skipped_child_ids"], [child["id"]])
        self.assertEqual(len(services.list_charges(
            self.store, period="2026-09")), 1)
        # A different period bills again.
        third = services.generate_monthly_tuition(
            self.store, "2026-10", "2026-10-05")
        self.assertEqual(len(third["created"]), 1)

    def test_child_without_covering_plan_skipped_and_listed(self):
        with_plan = self.make_child(first="WithPlan", guardian=self.guardian)
        self.enroll(with_plan)
        without_plan = self.make_child(first="NoPlan")
        services.enroll_child(
            self.store, without_plan["id"], self.group["id"], "2026-09-01")
        result = services.generate_monthly_tuition(
            self.store, "2026-09", "2026-09-05")
        self.assertEqual(len(result["created"]), 1)
        self.assertEqual(result["skipped_child_ids"], [without_plan["id"]])

    def test_plan_covering_part_of_period_bills(self):
        child = self.make_child(guardian=self.guardian)
        services.enroll_child(
            self.store, child["id"], self.group["id"], "2026-09-01")
        # Plan starts mid-period: still covers part of September.
        services.assign_plan(
            self.store, child["id"], self.plan["id"], "2026-09-20")
        result = services.generate_monthly_tuition(
            self.store, "2026-09", "2026-09-25")
        self.assertEqual(len(result["created"]), 1)
        # Plan ended before October starts if we end it in September is
        # not possible here (open-ended), so October bills too.
        result_oct = services.generate_monthly_tuition(
            self.store, "2026-10", "2026-10-05")
        self.assertEqual(len(result_oct["created"]), 1)

    def test_plan_ended_before_period_skipped(self):
        child = self.make_child(guardian=self.guardian)
        services.enroll_child(
            self.store, child["id"], self.group["id"], "2026-09-01")
        services.assign_plan(
            self.store, child["id"], self.plan["id"],
            "2026-09-01", end_date="2026-09-30")
        result = services.generate_monthly_tuition(
            self.store, "2026-10", "2026-10-05")
        self.assertEqual(result["created"], [])
        self.assertEqual(result["skipped_child_ids"], [child["id"]])

    def test_waitlist_and_withdrawn_children_not_billed(self):
        enrolled = self.make_child(first="Enrolled", guardian=self.guardian)
        self.enroll(enrolled)
        self.make_child(first="Waiting")  # waitlist, never enrolled
        result = services.generate_monthly_tuition(
            self.store, "2026-09", "2026-09-05")
        self.assertEqual(len(result["created"]), 1)
        self.assertEqual(result["skipped_child_ids"], [])

    def test_monthly_tuition_applies_tax(self):
        services.update_setting(self.store, "tax_bp", "1000")  # 10%
        child = self.make_child(guardian=self.guardian)
        self.enroll(child)
        result = services.generate_monthly_tuition(
            self.store, "2026-09", "2026-09-05")
        charge = result["created"][0]
        self.assertEqual(charge["tax_cents"], 8000)
        self.assertEqual(charge["total_cents"], 88000)


class TestWaitlist(ServicesTestCase):
    def test_add_and_list_ordering_priority_then_date(self):
        low = self.make_child(first="Low")
        high = self.make_child(first="High")
        mid = self.make_child(first="Mid")
        services.add_to_waitlist(self.store, low["id"], "2026-08-01", priority=1)
        services.add_to_waitlist(
            self.store, high["id"], "2026-08-10", priority=9,
            desired_group_id=self.group["id"])
        services.add_to_waitlist(self.store, mid["id"], "2026-08-05", priority=9)
        rows = services.list_waitlist(self.store, status="waiting")
        self.assertEqual(
            [r["child_id"] for r in rows], [mid["id"], high["id"], low["id"]])
        self.assertEqual(rows[1]["desired_group_name"], "Toddlers")
        self.assertEqual(rows[1]["child_name"], "High Brooks")

    def test_add_requires_waitlist_status_and_one_open_entry(self):
        enrolled = self.make_child(first="Enrolled")
        self.enroll(enrolled)
        with self.assertRaises(ConflictError):
            services.add_to_waitlist(self.store, enrolled["id"], "2026-08-01")
        waiting = self.make_child(first="Waiting")
        services.add_to_waitlist(self.store, waiting["id"], "2026-08-01")
        with self.assertRaises(ConflictError):
            services.add_to_waitlist(self.store, waiting["id"], "2026-08-02")

    def test_offer_decline_expire(self):
        child = self.make_child()
        entry = services.add_to_waitlist(
            self.store, child["id"], "2026-08-01",
            desired_group_id=self.group["id"])
        offered = services.offer_waitlist_place(
            self.store, entry["id"], "2026-09-10")
        self.assertEqual(offered["status"], "offered")
        self.assertEqual(offered["offer_expires"], "2026-09-10")
        # Not yet expired on the expiry date itself.
        self.assertEqual(services.expire_offers(self.store, "2026-09-10"), 0)
        self.assertEqual(services.expire_offers(self.store, "2026-09-11"), 1)
        self.assertEqual(
            services.list_waitlist(self.store, status="expired")[0]["id"],
            entry["id"])
        with self.assertRaises(ConflictError):  # expired cannot be declined
            services.decline_waitlist(self.store, entry["id"])

    def test_decline_waiting_entry(self):
        child = self.make_child()
        entry = services.add_to_waitlist(self.store, child["id"], "2026-08-01")
        declined = services.decline_waitlist(self.store, entry["id"])
        self.assertEqual(declined["status"], "declined")
        # After declining, a fresh entry is allowed.
        services.add_to_waitlist(self.store, child["id"], "2026-08-15")

    def test_promote_from_waitlist_enrolls(self):
        child = self.make_child(guardian=self.guardian)
        entry = services.add_to_waitlist(
            self.store, child["id"], "2026-08-01",
            desired_group_id=self.group["id"], priority=3)
        services.offer_waitlist_place(self.store, entry["id"], "2026-09-10")
        promoted = services.promote_from_waitlist(
            self.store, entry["id"], "2026-09-01", plan_id=self.plan["id"])
        self.assertEqual(promoted["status"], "enrolled")
        self.assertEqual(promoted["group_name"], "Toddlers")
        self.assertEqual(
            services.list_waitlist(self.store, status="accepted")[0]["id"],
            entry["id"])
        self.assertEqual(len(services.list_child_plans(self.store, child["id"])), 1)

    def test_promote_respects_capacity(self):
        # Fill the group (capacity 2) first.
        self.enroll(self.make_child(first="One"))
        self.enroll(self.make_child(first="Two"))
        waiting = self.make_child(first="Waiting")
        entry = services.add_to_waitlist(
            self.store, waiting["id"], "2026-08-01",
            desired_group_id=self.group["id"])
        with self.assertRaises(ConflictError):
            services.promote_from_waitlist(self.store, entry["id"], "2026-09-01")
        # Entry stays waiting and the child is not enrolled.
        self.assertEqual(
            services.list_waitlist(self.store, status="waiting")[0]["id"],
            entry["id"])
        self.assertEqual(
            services.get_child(self.store, waiting["id"])["status"], "waitlist")

    def test_promote_requires_desired_group_and_open_entry(self):
        child = self.make_child()
        entry = services.add_to_waitlist(self.store, child["id"], "2026-08-01")
        with self.assertRaises(ConflictError):  # no desired group
            services.promote_from_waitlist(self.store, entry["id"], "2026-09-01")
        services.decline_waitlist(self.store, entry["id"])
        with self.assertRaises(ConflictError):  # declined entry
            services.promote_from_waitlist(self.store, entry["id"], "2026-09-01")


class TestIncidentsDocumentsNotes(ServicesTestCase):
    def setUp(self):
        super().setUp()
        self.child = self.make_child(guardian=self.guardian)
        self.enroll(self.child)

    def test_incident_record_and_list(self):
        staff = services.create_staff(self.store, "Alex Morgan", role="lead")
        incident = services.record_incident(
            self.store, self.child["id"], "2026-09-02", "Scraped knee.",
            incident_type="injury", severity="medium", incident_time="10:15",
            action_taken="Bandaged.", guardian_notified=True,
            reported_by_staff_id=staff["id"])
        self.assertEqual(incident["child_name"], "Mia Brooks")
        self.assertEqual(incident["reported_by_name"], "Alex Morgan")
        self.assertEqual(incident["guardian_notified"], 1)
        self.assertEqual(len(services.list_incidents(
            self.store, severity="medium")), 1)
        self.assertEqual(services.list_incidents(self.store, severity="high"), [])
        with self.assertRaises(ValidationError):
            services.record_incident(
                self.store, self.child["id"], "2026-09-02", "X",
                severity="critical")

    def test_document_expiry_before_issued_rejected(self):
        with self.assertRaises(ValidationError):
            services.add_document(
                self.store, self.child["id"], "Medical form",
                document_type="medical_form", issued_date="2026-09-01",
                expiry_date="2026-08-01")
        doc = services.add_document(
            self.store, self.child["id"], "Immunization record",
            document_type="immunization", issued_date="2026-08-15",
            expiry_date="2027-08-15")
        self.assertEqual(doc["child_name"], "Mia Brooks")
        self.assertEqual(len(services.list_documents(
            self.store, child_id=self.child["id"])), 1)

    def test_daily_note_upsert(self):
        first = services.record_daily_note(
            self.store, self.child["id"], "2026-09-02", nap_minutes=60,
            meal_quality="half", mood="calm", note="Good day.")
        second = services.record_daily_note(
            self.store, self.child["id"], "2026-09-02", nap_minutes=90,
            meal_quality="most", mood="happy", note="Great day.")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(second["nap_minutes"], 90)
        self.assertEqual(second["mood"], "happy")
        notes = services.list_daily_notes(self.store, child_id=self.child["id"])
        self.assertEqual(len(notes), 1)
        with self.assertRaises(ValidationError):
            services.record_daily_note(
                self.store, self.child["id"], "2026-09-03", mood="grumpy")
        with self.assertRaises(ValidationError):
            services.record_daily_note(
                self.store, self.child["id"], "2026-09-03", nap_minutes=2000)


class TestDemo(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def test_load_demo_counts_and_content(self):
        counts = services.load_demo(self.store)
        self.assertEqual(counts["groups"], 3)
        self.assertEqual(counts["staff"], 4)
        self.assertEqual(counts["guardians"], 4)
        self.assertEqual(counts["children"], 6)
        self.assertEqual(counts["enrolled"], 4)
        self.assertEqual(counts["waitlist"], 1)
        self.assertEqual(counts["withdrawn"], 1)
        self.assertEqual(len(services.list_children(
            self.store, status="enrolled")), 4)
        self.assertEqual(len(services.list_waitlist(
            self.store, status="waiting")), 1)
        charges = services.list_charges(self.store)
        self.assertGreaterEqual(len(charges), 5)  # 4 tuition + registration
        partial = [c for c in charges if c["status"] == "partially_paid"]
        self.assertEqual(len(partial), 1)
        self.assertEqual(len(services.list_incidents(self.store)), 1)
        self.assertEqual(len(services.list_documents(self.store)), 3)
        self.assertEqual(len(services.list_daily_notes(self.store)), 3)

    def test_load_demo_rejects_nonempty_database(self):
        services.load_demo(self.store)
        with self.assertRaises(ConflictError):
            services.load_demo(self.store)


class TestIdValidation(ServicesTestCase):
    def test_invalid_ids_raise_validation_error(self):
        for bad in (0, -1, True, 1.5, "abc", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    services.get_child(self.store, bad)

    def test_digit_string_id_accepted(self):
        child = self.make_child()
        fetched = services.get_child(self.store, str(child["id"]))
        self.assertEqual(fetched["id"], child["id"])


if __name__ == "__main__":
    unittest.main()
