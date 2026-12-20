"""Fittings conflicts, payments, refunds, invoices."""
import unittest

from helpers import ConflictError, TailorTestCase, ValidationError


class FittingTests(TailorTestCase):
    def schedule(self, job=None, tailor=None, start="2026-02-05T10:00:00",
                 end="2026-02-05T10:30:00", **kwargs):
        return self.svc.schedule_fitting(
            (job or self.make_job())["id"], start, end,
            tailor_id=(tailor or self.tailor)["id"], **kwargs)

    def test_schedule_fitting(self):
        fitting = self.schedule()
        self.assertEqual(fitting["status"], "scheduled")

    def test_tailor_conflict(self):
        self.schedule()
        with self.assertRaises(ConflictError) as ctx:
            self.schedule(start="2026-02-05T10:15:00",
                          end="2026-02-05T10:45:00")
        self.assertEqual(ctx.exception.code, "DOUBLE_BOOKED")

    def test_back_to_back_ok(self):
        self.schedule()
        fitting = self.schedule(start="2026-02-05T10:30:00",
                                end="2026-02-05T11:00:00")
        self.assertEqual(fitting["status"], "scheduled")

    def test_other_tailor_same_time_ok(self):
        self.schedule()
        other = self.svc.add_tailor("Jonas")
        fitting = self.schedule(tailor=other)
        self.assertEqual(fitting["tailor_id"], other["id"])

    def test_room_conflict(self):
        self.schedule(room="Room 1")
        other = self.svc.add_tailor("Jonas")
        with self.assertRaises(ConflictError):
            self.schedule(tailor=other, room="room 1")

    def test_different_room_ok(self):
        self.schedule(room="Room 1")
        other = self.svc.add_tailor("Jonas")
        fitting = self.schedule(tailor=other, room="Room 2")
        self.assertEqual(fitting["room"], "Room 2")

    def test_cancelled_fitting_frees_slot(self):
        fitting = self.schedule()
        self.svc.set_fitting_status(fitting["id"], "cancelled")
        again = self.schedule()
        self.assertEqual(again["status"], "scheduled")

    def test_end_before_start_rejected(self):
        with self.assertRaises(ValidationError):
            self.schedule(start="2026-02-05T11:00:00",
                          end="2026-02-05T10:00:00")

    def test_too_long_rejected(self):
        with self.assertRaises(ValidationError):
            self.schedule(start="2026-02-05T08:00:00",
                          end="2026-02-05T20:00:00")

    def test_fitting_on_cancelled_job_blocked(self):
        job = self.make_job()
        self.svc.cancel_job(job["id"])
        with self.assertRaises(ConflictError):
            self.schedule(job=job)

    def test_complete_fitting(self):
        fitting = self.schedule()
        done = self.svc.set_fitting_status(
            fitting["id"], "completed", outcome="Waist pinned")
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["outcome"], "Waist pinned")

    def test_no_show(self):
        fitting = self.schedule()
        row = self.svc.set_fitting_status(fitting["id"], "no-show")
        self.assertEqual(row["status"], "no-show")

    def test_reschedule_into_conflict_blocked(self):
        self.schedule()
        second = self.schedule(start="2026-02-05T12:00:00",
                               end="2026-02-05T12:30:00")
        with self.assertRaises(ConflictError):
            self.svc.update_fitting(
                second["id"], starts_at="2026-02-05T10:15:00",
                ends_at="2026-02-05T10:45:00")

    def test_reschedule_ok(self):
        fitting = self.schedule()
        moved = self.svc.update_fitting(
            fitting["id"], starts_at="2026-02-06T10:00:00",
            ends_at="2026-02-06T10:30:00")
        self.assertIn("2026-02-06", moved["starts_at"])

    def test_upcoming_fittings(self):
        self.schedule()
        self.schedule(start="2026-01-01T10:00:00",
                      end="2026-01-01T10:30:00")
        rows = self.svc.list_fittings(upcoming_only=True)
        self.assertEqual(len(rows), 1)

    def test_delete_fitting(self):
        fitting = self.schedule()
        self.svc.delete_fitting(fitting["id"])
        self.assertEqual(self.svc.list_fittings(), [])

    def test_inactive_tailor_blocked(self):
        self.svc.deactivate_tailor(self.tailor["id"])
        with self.assertRaises(ConflictError):
            self.schedule()


class PaymentTests(TailorTestCase):
    def test_deposit_payment(self):
        job = self.make_job()
        payment = self.svc.add_payment(job["id"], 900,
                                       label="deposit")
        self.assertEqual(payment["paid_on"], "2026-02-02")
        detail = self.svc.job_detail(job["id"])
        self.assertEqual(detail["deposit_paid_cents"], 900)
        self.assertEqual(detail["balance_cents"], 900)

    def test_scheduled_payment_unpaid(self):
        job = self.make_job()
        payment = self.svc.add_payment(
            job["id"], 900, label="balance", paid_on="",
            due_on="2026-02-10")
        self.assertEqual(payment["paid_on"], "")
        self.assertEqual(
            self.svc.job_detail(job["id"])["balance_cents"], 1800)

    def test_record_scheduled_payment(self):
        job = self.make_job()
        payment = self.svc.add_payment(job["id"], 900, paid_on="",
                                       due_on="2026-02-10")
        recorded = self.svc.record_payment(payment["id"])
        self.assertEqual(recorded["paid_on"], "2026-02-02")

    def test_record_twice_blocked(self):
        job = self.make_job()
        payment = self.svc.add_payment(job["id"], 900)
        with self.assertRaises(ConflictError):
            self.svc.record_payment(payment["id"])

    def test_overdue_payment(self):
        job = self.make_job()
        self.svc.add_payment(job["id"], 900, paid_on="",
                             due_on="2026-01-30")
        rows = self.svc.overdue_payments()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["days_overdue"], 3)

    def test_paid_payment_not_overdue(self):
        job = self.make_job()
        self.svc.add_payment(job["id"], 900, due_on="2026-01-30")
        self.assertEqual(self.svc.overdue_payments(), [])

    def test_refund_reduces_held(self):
        job = self.make_job()
        self.svc.add_payment(job["id"], 1800)
        self.svc.add_payment(job["id"], 500, label="refund")
        detail = self.svc.job_detail(job["id"])
        self.assertEqual(detail["refunded_cents"], 500)
        self.assertEqual(detail["balance_cents"], 500)

    def test_refund_over_held_blocked(self):
        job = self.make_job()
        self.svc.add_payment(job["id"], 900, label="deposit")
        with self.assertRaises(ConflictError):
            self.svc.add_payment(job["id"], 1000, label="refund")

    def test_zero_payment_rejected(self):
        job = self.make_job()
        with self.assertRaises(ValidationError):
            self.svc.add_payment(job["id"], 0)

    def test_bad_label_rejected(self):
        job = self.make_job()
        with self.assertRaises(ValidationError):
            self.svc.add_payment(job["id"], 100, label="tip")

    def test_edit_unpaid_payment(self):
        job = self.make_job()
        payment = self.svc.add_payment(job["id"], 900, paid_on="")
        updated = self.svc.update_payment(payment["id"],
                                          amount_cents=1000)
        self.assertEqual(updated["amount_cents"], 1000)

    def test_edit_paid_payment_blocked(self):
        job = self.make_job()
        payment = self.svc.add_payment(job["id"], 900)
        with self.assertRaises(ConflictError):
            self.svc.update_payment(payment["id"],
                                    amount_cents=1000)

    def test_delete_paid_payment_blocked(self):
        job = self.make_job()
        payment = self.svc.add_payment(job["id"], 900)
        with self.assertRaises(ConflictError):
            self.svc.delete_payment(payment["id"])

    def test_delete_unpaid_payment(self):
        job = self.make_job()
        payment = self.svc.add_payment(job["id"], 900, paid_on="")
        self.svc.delete_payment(payment["id"])
        self.assertEqual(self.svc.list_payments(), [])

    def test_client_balance_across_jobs(self):
        job1 = self.make_job()
        job2 = self.make_job()
        self.svc.add_payment(job1["id"], 1800)
        self.svc.add_payment(job2["id"], 900, label="deposit")
        balance = self.svc.client_balance(self.client["id"])
        self.assertEqual(balance["total_cents"], 3600)
        self.assertEqual(balance["paid_cents"], 2700)
        self.assertEqual(balance["balance_cents"], 900)

    def test_cancelled_job_excluded_from_balance(self):
        job = self.make_job()
        self.svc.cancel_job(job["id"])
        balance = self.svc.client_balance(self.client["id"])
        self.assertEqual(balance["balance_cents"], 0)


class InvoiceTests(TailorTestCase):
    def make_invoice(self, **kwargs):
        values = dict(lines=[{"description": "Hem", "quantity": 1,
                              "unit_cents": 1800}])
        values.update(kwargs)
        lines = values.pop("lines")
        return self.svc.create_invoice(self.client["id"], lines,
                                       **values)

    def test_invoice_numbering(self):
        first = self.make_invoice()
        second = self.make_invoice()
        self.assertEqual(first["number"], "INV-0001")
        self.assertEqual(second["number"], "INV-0002")

    def test_invoice_number_never_reused_after_void(self):
        first = self.make_invoice()
        self.svc.set_invoice_status(first["id"], "void")
        second = self.make_invoice()
        self.assertEqual(second["number"], "INV-0002")

    def test_invoice_vat(self):
        self.svc.update_settings(vat_bps="2000")
        invoice = self.make_invoice()
        self.assertEqual(invoice["subtotal_cents"], 1800)
        self.assertEqual(invoice["vat_cents"], 360)
        self.assertEqual(invoice["total_cents"], 2160)

    def test_invoice_line_vat_override(self):
        invoice = self.make_invoice(lines=[{
            "description": "Hem", "quantity": 2,
            "unit_cents": 1000, "vat_bps": 1000}])
        self.assertEqual(invoice["total_cents"], 2200)

    def test_invoice_due_default(self):
        invoice = self.make_invoice()
        self.assertEqual(invoice["issued_on"], "2026-02-02")
        self.assertEqual(invoice["due_on"], "2026-02-16")

    def test_invoice_due_before_issued_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_invoice(issued_on="2026-02-10",
                              due_on="2026-02-01")

    def test_invoice_empty_lines_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.client["id"], [])

    def test_invoice_zero_total_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_invoice(lines=[{"description": "Free",
                                      "quantity": 1,
                                      "unit_cents": 0}])

    def test_invoice_for_job(self):
        job = self.make_job(rush_tier="rush")
        invoice = self.svc.invoice_for_job(job["id"])
        # 1800 + 450 rush.
        self.assertEqual(invoice["total_cents"], 2250)
        self.assertEqual(len(invoice["line_items"]), 2)

    def test_invoice_for_job_with_discount(self):
        job = self.make_job(discount_cents=300)
        invoice = self.svc.invoice_for_job(job["id"])
        self.assertEqual(invoice["total_cents"], 1500)

    def test_invoice_wrong_client_for_job(self):
        job = self.make_job()
        other = self.make_client()
        with self.assertRaises(ConflictError):
            self.svc.create_invoice(
                other["id"],
                [{"description": "X", "quantity": 1,
                  "unit_cents": 100}], job_id=job["id"])

    def test_mark_paid_records_payment(self):
        job = self.make_job()
        invoice = self.svc.invoice_for_job(job["id"])
        self.svc.set_invoice_status(invoice["id"], "paid")
        detail = self.svc.job_detail(job["id"])
        self.assertEqual(detail["paid_cents"], 1800)
        self.assertEqual(detail["balance_cents"], 0)

    def test_mark_paid_no_record(self):
        job = self.make_job()
        invoice = self.svc.invoice_for_job(job["id"])
        self.svc.set_invoice_status(invoice["id"], "paid",
                                    record_payment=False)
        self.assertEqual(
            self.svc.job_detail(job["id"])["paid_cents"], 0)

    def test_paid_invoice_cannot_reopen(self):
        invoice = self.make_invoice()
        self.svc.set_invoice_status(invoice["id"], "paid")
        with self.assertRaises(ConflictError):
            self.svc.set_invoice_status(invoice["id"], "open")

    def test_void_paid_removes_payment(self):
        job = self.make_job()
        invoice = self.svc.invoice_for_job(job["id"])
        self.svc.set_invoice_status(invoice["id"], "paid")
        self.svc.set_invoice_status(invoice["id"], "void")
        self.assertEqual(
            self.svc.job_detail(job["id"])["paid_cents"], 0)

    def test_void_is_terminal(self):
        invoice = self.make_invoice()
        self.svc.set_invoice_status(invoice["id"], "void")
        with self.assertRaises(ConflictError):
            self.svc.set_invoice_status(invoice["id"], "paid")

    def test_list_invoices_by_status(self):
        self.make_invoice()
        self.assertEqual(
            len(self.svc.list_invoices(status="open")), 1)
        self.assertEqual(
            len(self.svc.list_invoices(status="paid")), 0)


if __name__ == "__main__":
    unittest.main()
