"""Memberships, credit ledger, freeze, cancellation/no-show policy."""
import unittest

from helpers import ConflictError, DojoTestCase, ValidationError


class TestMemberships(DojoTestCase):
    def test_sell_pack_grants_credits(self):
        s = self.student(plan=False)
        m = self.svc.sell_membership(s["id"], self.pack10["id"],
                                     starts_on="2026-02-01")
        self.assertEqual(m["credits_balance"], 10)
        self.assertEqual(m["expires_on"], "2026-07-30")

    def test_sell_pack_creates_invoice(self):
        s = self.student(plan=False)
        m = self.svc.sell_membership(s["id"], self.pack10["id"])
        invoice = self.svc.get_invoice(m["invoice_id"])
        self.assertEqual(invoice["total_cents"], 18000)
        self.assertEqual(invoice["status"], "open")

    def test_sell_unlimited(self):
        s = self.student(plan=False)
        m = self.svc.sell_membership(s["id"], self.monthly["id"],
                                     starts_on="2026-02-01")
        self.assertTrue(m["unlimited"])
        self.assertIsNone(m["credits_balance"])
        self.assertIsNone(self.svc.credit_balance(s["id"],
                                                  on_date="2026-02-10"))

    def test_credit_balance_pack(self):
        s = self.student()
        self.assertEqual(self.svc.credit_balance(s["id"]), 20)

    def test_credit_balance_no_membership(self):
        s = self.student(plan=False)
        self.assertEqual(self.svc.credit_balance(s["id"]), 0)

    def test_booking_spends_credit(self):
        s = self.student()
        self.book(student=s)
        self.assertEqual(self.svc.credit_balance(s["id"]), 19)

    def test_unlimited_booking_spends_nothing(self):
        s = self.student(plan=self.monthly)
        # Monthly sold from 2026-01-05 in helper: still valid Feb 3?
        # 30 days -> expires 2026-02-03. Book that day.
        booking = self.book(student=s)
        self.assertEqual(booking["credits_used"], 0)

    def test_booking_without_credits_blocked(self):
        s = self.student(plan=False)
        with self.assertRaises(ConflictError):
            self.book(student=s)

    def test_pay_per_class_invoices(self):
        s = self.student(plan=False)
        booking = self.book(student=s, use_credits=False)
        invoice = self.svc.get_invoice(booking["invoice_id"])
        self.assertEqual(invoice["total_cents"], 2000)

    def test_expired_pack_not_usable(self):
        s = self.student(plan=False)
        self.svc.sell_membership(s["id"], self.pack10["id"],
                                 starts_on="2025-01-01")
        with self.assertRaises(ConflictError):
            self.book(student=s)

    def test_future_pack_not_usable_yet(self):
        s = self.student(plan=False)
        self.svc.sell_membership(s["id"], self.pack10["id"],
                                 starts_on="2026-03-01")
        with self.assertRaises(ConflictError):
            self.book(student=s)

    def test_oldest_expiring_pack_used_first(self):
        s = self.student(plan=False)
        m1 = self.svc.sell_membership(s["id"], self.pack10["id"],
                                      starts_on="2026-01-01")
        self.svc.sell_membership(s["id"], self.pack20["id"],
                                 starts_on="2026-01-01")
        booking = self.book(student=s)
        self.assertEqual(booking["membership_id"], m1["id"])

    def test_adjust_credits(self):
        s = self.student()
        m = self.svc.list_memberships(student_id=s["id"])[0]
        updated = self.svc.adjust_credits(m["id"], -3, note="goodwill")
        self.assertEqual(updated["credits_balance"], 17)

    def test_adjust_credits_below_zero(self):
        s = self.student()
        m = self.svc.list_memberships(student_id=s["id"])[0]
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(m["id"], -100)

    def test_adjust_credits_zero(self):
        s = self.student()
        m = self.svc.list_memberships(student_id=s["id"])[0]
        with self.assertRaises(ValidationError):
            self.svc.adjust_credits(m["id"], 0)

    def test_adjust_unlimited_blocked(self):
        s = self.student(plan=self.monthly)
        m = self.svc.list_memberships(student_id=s["id"])[0]
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(m["id"], 5)


class TestFreezeExpiry(DojoTestCase):
    def test_freeze_and_unfreeze_extends_expiry(self):
        s = self.student()
        m = self.svc.list_memberships(student_id=s["id"])[0]
        frozen = self.svc.freeze_membership(m["id"],
                                            on_date="2026-02-02")
        self.assertEqual(frozen["status"], "frozen")
        unfrozen = self.svc.unfreeze_membership(m["id"],
                                                on_date="2026-02-12")
        self.assertEqual(unfrozen["status"], "active")
        self.assertEqual(unfrozen["frozen_days_used"], 10)
        self.assertEqual(unfrozen["expires_on"], "2027-01-14")

    def test_frozen_membership_not_usable(self):
        s = self.student()
        m = self.svc.list_memberships(student_id=s["id"])[0]
        self.svc.freeze_membership(m["id"])
        with self.assertRaises(ConflictError):
            self.book(student=s)

    def test_freeze_twice_blocked(self):
        s = self.student()
        m = self.svc.list_memberships(student_id=s["id"])[0]
        self.svc.freeze_membership(m["id"])
        with self.assertRaises(ConflictError):
            self.svc.freeze_membership(m["id"])

    def test_unfreeze_not_frozen_blocked(self):
        s = self.student()
        m = self.svc.list_memberships(student_id=s["id"])[0]
        with self.assertRaises(ConflictError):
            self.svc.unfreeze_membership(m["id"])

    def test_freeze_beyond_allowance_capped_not_bricked(self):
        # Freezing past the allowance caps the extension instead of
        # leaving the membership frozen forever.
        s = self.student(plan=self.monthly)  # 7 freeze days
        m = self.svc.list_memberships(student_id=s["id"])[0]
        self.svc.freeze_membership(m["id"], on_date="2026-02-02")
        result = self.svc.unfreeze_membership(m["id"],
                                              on_date="2026-02-20")
        self.assertEqual(result["frozen_days_used"], 7)
        self.assertEqual(result["status"], "expired")

    def test_expire_memberships_sweep(self):
        s = self.student(plan=False)
        m = self.svc.sell_membership(s["id"], self.monthly["id"],
                                     starts_on="2025-12-01")
        expired = self.svc.expire_memberships(on_date="2026-02-02")
        self.assertIn(m["id"], expired)
        self.assertEqual(self.svc.get_membership(m["id"])["status"],
                         "expired")

    def test_expire_sweep_keeps_current(self):
        s = self.student()
        expired = self.svc.expire_memberships(on_date="2026-02-02")
        m = self.svc.list_memberships(student_id=s["id"])[0]
        self.assertNotIn(m["id"], expired)


class TestCancellation(DojoTestCase):
    def test_on_time_cancel_refunds_credit(self):
        s = self.student()
        booking = self.book(student=s)
        self.assertEqual(self.svc.credit_balance(s["id"]), 19)
        result = self.svc.cancel_booking(
            booking["id"], now="2026-02-02T09:00:00")
        self.assertEqual(result["cancellation"]["timing"], "on_time")
        self.assertEqual(self.svc.credit_balance(s["id"]), 20)

    def test_late_cancel_forfeits_credit(self):
        s = self.student()
        booking = self.book(student=s)
        result = self.svc.cancel_booking(
            booking["id"], now="2026-02-03T17:00:00")
        self.assertEqual(result["cancellation"]["timing"], "late")
        self.assertEqual(self.svc.credit_balance(s["id"]), 19)

    def test_late_cancel_no_forfeit_setting(self):
        self.svc.set_setting("late_cancel_credit_forfeit", 0)
        s = self.student()
        booking = self.book(student=s)
        self.svc.cancel_booking(booking["id"],
                                now="2026-02-03T17:00:00")
        self.assertEqual(self.svc.credit_balance(s["id"]), 20)

    def test_cancel_twice_blocked(self):
        booking = self.book()
        self.svc.cancel_booking(booking["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_booking(booking["id"])

    def test_cancel_voids_unpaid_invoice_on_time(self):
        s = self.student(plan=False)
        booking = self.book(student=s, use_credits=False)
        self.svc.cancel_booking(booking["id"],
                                now="2026-02-02T09:00:00")
        invoice = self.svc.get_invoice(booking["invoice_id"])
        self.assertEqual(invoice["status"], "void")

    def test_cancel_session_refunds_all(self):
        sess = self.session()
        s1, s2 = self.student(), self.student()
        self.svc.book(sess["id"], s1["id"])
        self.svc.book(sess["id"], s2["id"])
        self.svc.cancel_session(sess["id"])
        self.assertEqual(self.svc.credit_balance(s1["id"]), 20)
        self.assertEqual(self.svc.credit_balance(s2["id"]), 20)

    def test_no_show_keeps_credit_spent(self):
        s = self.student()
        booking = self.book(student=s)
        result = self.svc.mark_no_show(
            booking["id"], now="2026-02-03T19:00:00")
        self.assertEqual(result["status"], "no_show")
        self.assertEqual(self.svc.credit_balance(s["id"]), 19)

    def test_no_show_fee_invoice(self):
        self.svc.set_setting("no_show_fee_cents", 1500)
        booking = self.book()
        result = self.svc.mark_no_show(
            booking["id"], now="2026-02-03T19:00:00")
        invoice = self.svc.get_invoice(result["no_show_invoice_id"])
        self.assertEqual(invoice["total_cents"], 1500)

    def test_no_show_checked_in_blocked(self):
        booking = self.book()
        self.svc.check_in(booking["id"], now="2026-02-03T18:00:00")
        with self.assertRaises(ConflictError):
            self.svc.mark_no_show(booking["id"],
                                  now="2026-02-03T19:00:00")


if __name__ == "__main__":
    unittest.main()
