"""Edge cases: concurrency, ledger invariants, lifecycle corners."""
import os
import tempfile
import threading
import unittest
from datetime import datetime

from helpers import ConflictError, ValidationError, YogaTestCase
from yogadesk import YogaService


class LedgerInvariantTests(YogaTestCase):
    def test_ledger_balance_always_matches_membership(self):
        member, membership = self.enrolled()
        session = self.session()
        booking = self.svc.book(session["id"], member["id"])
        self.svc.cancel_booking(booking["id"])
        self.svc.adjust_credits(membership["id"], 3)
        self.svc.book(session["id"], member["id"])
        ledger = self.svc.credit_ledger(membership_id=membership["id"])
        running = 0
        for entry in ledger:
            running += entry["delta"]
            self.assertEqual(entry["balance_after"], running)
            self.assertGreaterEqual(running, 0)
        self.assertEqual(
            running,
            self.svc.get_membership(membership["id"])
            ["credits_remaining"])

    def test_credits_never_negative_under_repeated_booking(self):
        plan = self.svc.add_plan("1 Pack", "pack", 7000,
                                 credits_included=1, validity_days=365)
        member, _m = self.enrolled(plan=plan)
        self.svc.book(self.session()["id"], member["id"])
        second = self.session(starts_at="2026-02-04T18:00")
        with self.assertRaises(ConflictError):
            self.svc.book(second["id"], member["id"])

    def test_excused_reversal_blocked_when_credit_respent(self):
        plan = self.svc.add_plan("1 Pack", "pack", 7000,
                                 credits_included=1, validity_days=365)
        member, _m = self.enrolled(plan=plan)
        first = self.session()
        booking = self.svc.book(first["id"], member["id"])
        self.svc.mark_attendance(booking["id"], "excused",
                                 now=datetime(2026, 2, 3, 12, 0))
        second = self.session(starts_at="2026-02-04T18:00")
        self.svc.book(second["id"], member["id"])  # spends the credit
        with self.assertRaises(ConflictError):
            self.svc.mark_attendance(
                booking["id"], "present",
                now=datetime(2026, 2, 3, 18, 5))


class LifecycleEdgeTests(YogaTestCase):
    def test_book_cancelled_or_completed_session(self):
        member, _m = self.enrolled()
        session = self.session()
        self.svc.cancel_session(session["id"])
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], member["id"])
        done = self.session(starts_at="2026-02-04T18:00")
        self.svc.complete_session(done["id"],
                                  now=datetime(2026, 2, 4, 19, 0))
        with self.assertRaises(ConflictError):
            self.svc.book(done["id"], member["id"],
                          now=datetime(2026, 2, 2, 9, 0))

    def test_cancel_completed_session_rejected(self):
        session = self.session()
        self.svc.complete_session(session["id"],
                                  now=datetime(2026, 2, 3, 19, 0))
        with self.assertRaises(ConflictError):
            self.svc.cancel_session(session["id"])

    def test_inactive_instructor_or_room_blocks_session(self):
        self.svc.update_instructor(self.maya["id"], active=False)
        with self.assertRaises(ConflictError):
            self.session()
        self.svc.update_room(self.sun["id"], active=False)
        with self.assertRaises(ConflictError):
            self.session(instructor=self.adam, class_type="hatha")

    def test_session_capacity_safety_on_increase(self):
        session = self.session(instructor=self.noa,
                               room=self.reformer_room,
                               class_type="pilates_reformer", capacity=6)
        with self.assertRaises(ConflictError):
            self.svc.update_session_capacity(session["id"], 7)

    def test_waitlist_expires_when_class_starts(self):
        session = self.session(capacity=1)
        first, _m = self.enrolled()
        second, _m2 = self.enrolled()
        self.svc.book(session["id"], first["id"])
        self.svc.join_waitlist(session["id"], second["id"])
        self.svc.promote_waitlist(session["id"],
                                  now=datetime(2026, 2, 3, 18, 30))
        entries = self.svc.list_waitlist(session_id=session["id"])
        self.assertEqual(entries[0]["status"], "expired")

    def test_membership_starting_in_future_cannot_book_earlier(self):
        member = self.member()
        membership = self.svc.enroll(member["id"], self.pack["id"],
                                     starts_on="2026-03-01")
        with self.assertRaises(ConflictError):
            self.svc.book(self.session()["id"], member["id"],
                          membership_id=membership["id"])

    def test_level_restricted_plan(self):
        plan = self.svc.add_plan(
            "Beginner Pack", "pack", 30000, credits_included=5,
            validity_days=365, level_restriction="beginner")
        member, _m = self.enrolled(plan=plan, level="beginner")
        advanced = self.session(level="advanced")
        with self.assertRaises(ConflictError):
            self.svc.book(advanced["id"], member["id"])
        beginner = self.session(starts_at="2026-02-04T18:00",
                                level="beginner")
        self.assertTrue(self.svc.book(beginner["id"], member["id"]))

    def test_drop_in_single_use(self):
        plan = self.svc.add_plan("Drop-In", "drop_in", 7000,
                                 validity_days=7)
        member, _m = self.enrolled(plan=plan, starts_on="2026-02-01")
        self.svc.book(self.session()["id"], member["id"])
        with self.assertRaises(ConflictError):
            self.svc.book(
                self.session(starts_at="2026-02-04T18:00")["id"],
                member["id"])

    def test_unlimited_visit_value_feeds_payroll(self):
        self.svc.update_settings(
            {"unlimited_visit_value_cents": "4000"})
        member, _m = self.enrolled(plan=self.unlimited)
        session = self.session()
        booking = self.svc.book(session["id"], member["id"])
        self.assertEqual(booking["value_cents"], 4000)

    def test_freeze_blocks_booking_then_unfreeze_allows(self):
        member, membership = self.enrolled()
        self.svc.freeze_membership(membership["id"], 7,
                                   today="2026-02-02")
        session = self.session()
        with self.assertRaises(ConflictError):
            self.svc.book(session["id"], member["id"])
        self.svc.unfreeze_membership(membership["id"],
                                     today="2026-02-03")
        self.assertTrue(self.svc.book(session["id"], member["id"]))

    def test_workshop_terminal_states(self):
        workshop = self.svc.add_workshop(
            "Yin", self.maya["id"], self.sun["id"],
            "2026-02-07T18:00", class_type="yin", capacity=5,
            price_cents=5000)
        with self.assertRaises(ConflictError):
            self.svc.set_workshop_status(
                workshop["id"], "completed",
                now=datetime(2026, 2, 7, 19, 0))
        self.svc.set_workshop_status(workshop["id"], "completed",
                                     now=datetime(2026, 2, 7, 20, 0))
        with self.assertRaises(ConflictError):
            self.svc.set_workshop_status(workshop["id"], "cancelled")

    def test_private_member_overlap_with_class(self):
        member, _m = self.enrolled()
        self.svc.book(self.session()["id"], member["id"])
        with self.assertRaises(ConflictError):
            self.svc.book_private_session(
                member["id"], self.adam["id"], self.plain["id"],
                "2026-02-03T18:30", focus="hatha")

    def test_seed_is_idempotent_and_atomic(self):
        result = self.svc.seed_demo({"members": [{"name": "X"}]})
        self.assertTrue(result["seeded"])
        self.assertEqual(len(self.svc.list_members()), 1)
        again = self.svc.seed_demo({"members": [{"name": "Y"}]})
        self.assertFalse(again["seeded"])
        self.assertEqual(len(self.svc.list_members()), 1)


class MoneyEdgeTests(YogaTestCase):
    def test_zero_price_plan_and_invoice(self):
        plan = self.svc.add_plan("Free Trial", "intro", 0,
                                 credits_included=1, validity_days=7)
        member, membership = self.enrolled(plan=plan)
        invoice = self.svc.get_invoice(membership["invoice_id"])
        self.assertEqual(invoice["total_cents"], 0)
        self.assertEqual(invoice["balance_cents"], 0)
        self.assertTrue(member["id"])

    def test_refund_then_repay(self):
        _member, membership = self.enrolled()
        invoice_id = membership["invoice_id"]
        self.svc.record_payment(invoice_id, 45000)
        self.svc.refund_payment(invoice_id, 45000)
        invoice = self.svc.get_invoice(invoice_id)
        self.assertEqual(invoice["status"], "open")
        self.svc.record_payment(invoice_id, 45000)
        self.assertEqual(self.svc.get_invoice(invoice_id)["status"],
                         "paid")

    def test_huge_amounts_rejected_not_overflow(self):
        member = self.member()
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(member["id"], 10 ** 16)
        with self.assertRaises(ValidationError):
            self.svc.add_plan("Huge", "pack", 10 ** 16,
                              credits_included=1)


class ConcurrencyTests(unittest.TestCase):
    """Two connections on one file cannot double-spend/overbook."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "race.db")
        clock = lambda: datetime(2026, 2, 2, 9, 0)  # noqa: E731
        self.a = YogaService(self.db, clock=clock)
        self.b = YogaService(self.db, clock=clock)
        self.room = self.a.add_room("Sun", 20, heated=True)
        self.inst = self.a.add_instructor("Maya", ["vinyasa"])
        self.plan = self.a.add_plan("1 Pack", "pack", 7000,
                                    credits_included=1,
                                    validity_days=365)
        self.member = self.a.add_member(
            "Dana", email="d@example.com", waiver_signed=True)
        self.a.enroll(self.member["id"], self.plan["id"],
                      starts_on="2026-01-01")
        self.s1 = self.a.create_session(
            self.inst["id"], self.room["id"], "vinyasa",
            "2026-02-03T18:00", capacity=1)
        self.s2 = self.a.create_session(
            self.inst["id"], self.room["id"], "vinyasa",
            "2026-02-04T18:00", capacity=1)

    def tearDown(self):
        self.a.close()
        self.b.close()
        self.tmp.cleanup()

    def _race(self, fn_a, fn_b):
        results = []

        def run(fn):
            try:
                results.append(("ok", fn()))
            except Exception as exc:  # noqa: BLE001
                results.append(("err", exc))

        threads = [threading.Thread(target=run, args=(fn_a,)),
                   threading.Thread(target=run, args=(fn_b,))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        return results

    def test_last_credit_spent_once(self):
        results = self._race(
            lambda: self.a.book(self.s1["id"], self.member["id"]),
            lambda: self.b.book(self.s2["id"], self.member["id"]))
        self.assertEqual(sorted(r[0] for r in results), ["err", "ok"])

    def test_last_place_booked_once(self):
        other = self.a.add_member("Yossi", email="y@example.com",
                                  waiver_signed=True)
        plan = self.a.add_plan("10 Pack", "pack", 45000,
                               credits_included=10, validity_days=365)
        self.a.enroll(other["id"], plan["id"], starts_on="2026-01-01")
        self.a.enroll(self.member["id"], plan["id"],
                      starts_on="2026-01-01")
        results = self._race(
            lambda: self.a.book(self.s1["id"], self.member["id"]),
            lambda: self.b.book(self.s1["id"], other["id"]))
        self.assertEqual(sorted(r[0] for r in results), ["err", "ok"])
        self.assertEqual(self.a.get_session(self.s1["id"])
                         ["booked_count"], 1)

    def test_invoice_paid_once(self):
        invoice = self.a.create_invoice(self.member["id"], 10000)
        results = self._race(
            lambda: self.a.record_payment(invoice["id"], 10000),
            lambda: self.b.record_payment(invoice["id"], 10000))
        self.assertEqual(sorted(r[0] for r in results), ["err", "ok"])
        self.assertEqual(self.a.get_invoice(invoice["id"])
                         ["cash_paid_cents"], 10000)

    def test_stock_sold_once(self):
        product = self.a.add_product("MAT-1", "Mat", 10000,
                                     category="mat", stock_qty=1)
        results = self._race(
            lambda: self.a.sell_products([(product["id"], 1)],
                                         buyer_name="A"),
            lambda: self.b.sell_products([(product["id"], 1)],
                                         buyer_name="B"))
        self.assertEqual(sorted(r[0] for r in results), ["err", "ok"])
        self.assertEqual(self.a.get_product(product["id"])
                         ["stock_qty"], 0)


# Generated validation-matrix tests: every bad enum/number is refused.
def _make_bad_member_test(field, value):
    def test(self):
        with self.assertRaises((ValidationError, ConflictError)):
            self.member(**{field: value})
    return test


class MemberValidationMatrixTests(YogaTestCase):
    pass


for _i, (_field, _value) in enumerate([
        ("level", "guru"), ("status", "vip"), ("email", "x"),
        ("phone", "12"), ("birthdate", "2026-13-01"),
        ("waiver_expires", "tomorrow"), ("guardian_email", "bad"),
        ("emergency_phone", "abc"), ("joined_on", "01/01/2026"),
        ("health_flag", "yes"), ("waiver_signed", "maybe"),
        ("name", 123), ("name", "x" * 201)]):
    setattr(MemberValidationMatrixTests, f"test_bad_member_{_i}",
            _make_bad_member_test(_field, _value))


def _make_bad_session_test(kwargs):
    def test(self):
        with self.assertRaises((ValidationError, ConflictError)):
            self.session(**kwargs)
    return test


class SessionValidationMatrixTests(YogaTestCase):
    pass


for _i, _kwargs in enumerate([
        {"class_type": "spinning"}, {"level": "guru"},
        {"capacity": 0}, {"capacity": -1}, {"duration_minutes": 0},
        {"duration_minutes": -30}, {"starts_at": "tomorrow"},
        {"starts_at": "2026-02-03T18:00+02:00"},
        {"title": "x" * 201}]):
    setattr(SessionValidationMatrixTests, f"test_bad_session_{_i}",
            _make_bad_session_test(_kwargs))


def _make_bad_setting_test(key, value):
    def test(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings({key: value})
    return test


class SettingValidationMatrixTests(YogaTestCase):
    pass


for _i, (_key, _value) in enumerate([
        ("tax_rate_bps", "-1"), ("tax_rate_bps", "10001"),
        ("free_cancel_hours", "9999"), ("booking_window_days", "0"),
        ("late_cancel_fee_cents", "-5"), ("no_show_fee_cents", "x"),
        ("open_time", "9am"), ("close_time", "24:00"),
        ("waiver_required", "2"), ("currency", "x" * 11),
        ("studio_name", ""), ("rental_late_fee_cents_per_day", "-1")]):
    setattr(SettingValidationMatrixTests, f"test_bad_setting_{_i}",
            _make_bad_setting_test(_key, _value))


if __name__ == "__main__":
    unittest.main()
