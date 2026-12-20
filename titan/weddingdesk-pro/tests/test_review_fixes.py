"""Regression tests for the independent review (docs/REVIEW.md).

One test per finding (C2-C4, M1-M15, minors 1-10; C1 packaging is
handled outside the code). Each test reproduces the reviewer's
scenario and asserts the fixed behaviour.
"""
import contextlib
import io
import json
import os
import sqlite3
import tempfile
from datetime import datetime, timezone

from helpers import (ConflictError, ValidationError, WeddingTestCase)
from weddingdesk import Reports, WeddingService, io_csv
from weddingdesk import domain as d
from weddingdesk.cli import main, seed_demo
from weddingdesk.web import _host_is_local, make_server, render_reports


class TestC2RestoreValidation(WeddingTestCase):
    def _payload(self):
        if not getattr(self, "_seeded", False):
            self.book()
            self.make_guest(rsvp_status="confirmed")
            self._seeded = True
        return json.loads(io_csv.backup(self.svc))

    def _assert_rejected_intact(self, payload):
        with self.assertRaises(ValidationError) as ctx:
            io_csv.restore(self.svc, json.dumps(payload))
        self.assertEqual(ctx.exception.code, "BACKUP")
        self.assertEqual(len(self.svc.list_weddings()), 1)
        self.assertEqual(
            self.svc.list_weddings()[0]["status"], "booked")

    def test_bogus_status_rejected(self):
        payload = self._payload()
        payload["tables"]["weddings"][0]["status"] = "bogus"
        self._assert_rejected_intact(payload)

    def test_bad_date_rejected(self):
        payload = self._payload()
        payload["tables"]["weddings"][0]["wedding_date"] = "not-a-date"
        self._assert_rejected_intact(payload)

    def test_negative_money_rejected(self):
        payload = self._payload()
        payload["tables"]["weddings"][0]["package_price_cents"] = -999
        self._assert_rejected_intact(payload)

    def test_wrong_types_rejected(self):
        for value in ("lots", True, 1.5):
            payload = self._payload()
            payload["tables"]["weddings"][0]["guest_estimate"] = value
            self._assert_rejected_intact(payload)

    def test_unknown_column_and_setting_rejected(self):
        payload = self._payload()
        payload["tables"]["weddings"][0]["hacked"] = "x"
        self._assert_rejected_intact(payload)
        payload = self._payload()
        payload["tables"]["settings"].append(
            {"key": "hacked", "value": "1"})
        self._assert_rejected_intact(payload)

    def test_missing_tables_do_not_wipe(self):
        payload = self._payload()
        payload["tables"] = {}
        self._assert_rejected_intact(payload)
        payload = self._payload()
        del payload["tables"]["weddings"]
        self._assert_rejected_intact(payload)

    def test_huge_int_is_clean_error(self):
        payload = self._payload()
        payload["tables"]["weddings"][0]["package_price_cents"] = \
            10 ** 30
        self._assert_rejected_intact(payload)

    def test_empty_backup_needs_confirmation(self):
        payload = self._payload()
        for table in payload["tables"]:
            if table != "settings":
                payload["tables"][table] = []
        self._assert_rejected_intact(payload)
        counts = io_csv.restore(self.svc, json.dumps(payload),
                                confirm_wipe=True)
        self.assertEqual(counts["weddings"], 0)


class TestC3VendorPaymentSync(WeddingTestCase):
    def test_edit_syncs_amounts_and_dates(self):
        booking = self.book(total_cents=100000, deposit_cents=30000,
                            deposit_due_on="2026-02-10",
                            balance_due_on="2026-08-01")
        self.svc.update_vendor_booking(
            booking["id"], total_cents=200000, deposit_cents=50000,
            deposit_due_on="2026-03-01", balance_due_on="2026-08-15")
        payments = {p["label"]: p for p in
                    self.svc.list_payments(self.wedding["id"],
                                           "vendor")}
        self.assertEqual(payments["deposit"]["amount_cents"], 50000)
        self.assertEqual(payments["deposit"]["due_on"], "2026-03-01")
        self.assertEqual(payments["balance"]["amount_cents"], 150000)
        self.assertEqual(payments["balance"]["due_on"], "2026-08-15")
        listed = self.svc.list_vendor_bookings(self.wedding["id"])[0]
        self.assertEqual(listed["due_cents"], 200000)
        self.assertEqual(listed["unpaid_cents"], 200000)

    def test_cancel_voids_unpaid_payments(self):
        booking = self.book()
        self.svc.update_vendor_booking(booking["id"],
                                       contract_status="cancelled")
        self.assertEqual(
            self.svc.list_payments(self.wedding["id"], "vendor"), [])
        listed = self.svc.list_vendor_bookings(self.wedding["id"])[0]
        self.assertEqual(listed["due_cents"], 0)

    def test_inquiry_has_no_schedule_until_contracted(self):
        booking = self.book(contract_status="inquiry")
        self.assertEqual(
            self.svc.list_payments(self.wedding["id"], "vendor"), [])
        self.svc.update_vendor_booking(booking["id"],
                                       contract_status="contracted")
        self.assertEqual(len(self.svc.list_payments(
            self.wedding["id"], "vendor")), 2)

    def test_total_below_paid_rejected(self):
        booking = self.book(total_cents=100000, deposit_cents=30000)
        deposit = self.svc.list_payments(self.wedding["id"],
                                         "vendor")[0]
        self.svc.record_payment(deposit["id"])
        with self.assertRaises(ValidationError):
            self.svc.update_vendor_booking(booking["id"],
                                           total_cents=20000,
                                           deposit_cents=10000)


class TestC4DoubleBookingBypasses(WeddingTestCase):
    def test_date_change_into_clash_rejected(self):
        self.book()  # vendor contracted 2026-09-12
        other = self.make_wedding(wedding_date="", status="lead")
        other = self.svc.update_wedding(other["id"],
                                        wedding_date="2026-10-03")
        self.book(wedding=other)
        with self.assertRaises(ConflictError):
            self.svc.update_wedding(other["id"],
                                    wedding_date="2026-09-12")
        self.assertEqual(self.svc.get_wedding(other["id"])
                         ["wedding_date"], "2026-10-03")

    def test_resurrection_into_clash_rejected(self):
        first = self.make_wedding(status="lead")
        self.book(wedding=first)
        self.svc.set_wedding_status(first["id"], "cancelled")
        second = self.make_wedding()
        self.book(wedding=second)  # vendor freed, now taken
        with self.assertRaises(ConflictError):
            self.svc.set_wedding_status(first["id"], "lead")
        self.assertEqual(self.svc.get_wedding(first["id"])["status"],
                         "cancelled")

    def test_no_new_work_on_cancelled_wedding(self):
        wedding = self.make_wedding(status="lead")
        self.svc.cancel_wedding(wedding["id"])
        wid = wedding["id"]
        for action in (
                lambda: self.book(wedding=wedding),
                lambda: self.svc.add_guest(wid, "Late Guest"),
                lambda: self.svc.add_payment(wid, amount_cents=1000),
                lambda: self.svc.create_invoice(
                    wid, [{"description": "X", "unit_cents": 100}]),
                lambda: self.svc.apply_checklist(wid)):
            with self.assertRaises(ConflictError):
                action()


class TestM1PipelineCreation(WeddingTestCase):
    def test_cannot_be_born_completed_or_cancelled(self):
        for status in ("completed", "cancelled"):
            with self.assertRaises(ValidationError):
                self.svc.add_wedding("A", status=status,
                                     wedding_date="2026-09-12")

    def test_booked_needs_date_at_creation(self):
        with self.assertRaises(ValidationError):
            self.svc.add_wedding("A", status="booked")

    def test_past_active_wedding_warns(self):
        wedding = self.svc.add_wedding(
            "A", status="booked", wedding_date="2026-01-01")
        self.assertTrue(wedding["warnings"])


class TestM2RefundStacking(WeddingTestCase):
    def test_manual_refund_counts_toward_policy(self):
        wedding = self.make_wedding(wedding_date="2026-07-25")
        payment = self.svc.add_payment(wedding["id"],
                                       amount_cents=100000)
        self.svc.record_payment(payment["id"], paid_on="2026-02-01")
        self.svc.add_refund(wedding["id"], 40000)
        # 174 days out -> 75% tier -> policy total 75000, so the
        # cancellation adds only 35000 more.
        result = self.svc.cancel_wedding(wedding["id"],
                                         cancelled_on="2026-02-01")
        self.assertEqual(result["refund_percent"], 75)
        self.assertEqual(result["refund"]["amount_cents"], 35000)
        self.assertEqual(
            self.svc.payment_totals(wedding["id"])["refunded_cents"],
            75000)

    def test_dateless_cancellation_full_refund(self):
        wedding = self.svc.add_wedding("A", status="lead")
        payment = self.svc.add_payment(wedding["id"],
                                       amount_cents=50000)
        self.svc.record_payment(payment["id"])
        result = self.svc.cancel_wedding(wedding["id"])
        self.assertIsNone(result["days_before"])
        self.assertEqual(result["refund_percent"], 100)
        self.assertEqual(result["refund"]["amount_cents"], 50000)

    def test_refund_after_cancellation_blocked(self):
        wedding = self.make_wedding(wedding_date="2026-12-12")
        payment = self.svc.add_payment(wedding["id"],
                                       amount_cents=100000)
        self.svc.record_payment(payment["id"])
        self.svc.cancel_wedding(wedding["id"],
                                cancelled_on="2026-02-02")
        with self.assertRaises(ConflictError):
            self.svc.add_refund(wedding["id"], 1000)
        # The 100% policy refund already returned everything, so
        # even the override cannot exceed money held.
        with self.assertRaises(ValidationError):
            self.svc.add_refund(wedding["id"], 1000,
                                allow_after_cancellation=True)


class TestM3ConfirmedCapacity(WeddingTestCase):
    def test_confirmed_heads_cannot_exceed_capacity(self):
        wedding = self.make_wedding(venue_capacity=2, guest_estimate=2)
        self.svc.add_guest(wedding["id"], "One",
                           rsvp_status="confirmed", plus_one=True)
        with self.assertRaises(ConflictError):
            self.svc.add_guest(wedding["id"], "Two",
                               rsvp_status="confirmed")
        guest = self.svc.add_guest(wedding["id"], "Two",
                                   rsvp_status="invited")
        with self.assertRaises(ConflictError):
            self.svc.set_rsvp(guest["id"], "confirmed")

    def test_lowering_capacity_below_confirmed_rejected(self):
        self.make_guest(rsvp_status="confirmed", plus_one=True)
        with self.assertRaises(ConflictError):
            self.svc.update_wedding(self.wedding["id"],
                                    venue_capacity=1,
                                    guest_estimate=1)

    def test_legacy_over_capacity_surfaces_warning(self):
        self.make_guest(rsvp_status="confirmed", plus_one=True)
        self.svc.store.update("weddings", self.wedding["id"],
                              {"venue_capacity": 1})
        summary = self.svc.rsvp_summary(self.wedding["id"])
        self.assertTrue(summary["confirmed_over_capacity"])
        self.assertIn("exceed", summary["capacity_warning"])
        report = self.reports.summary()
        self.assertEqual(len(report["capacity_warnings"]), 1)


class TestM4Currencies(WeddingTestCase):
    def test_reports_group_by_currency(self):
        usd = self.svc.add_payment(self.wedding["id"],
                                   amount_cents=50000)
        self.svc.record_payment(usd["id"], paid_on="2026-02-10")
        eur_wedding = self.make_wedding(currency="EUR",
                                        wedding_date="2026-10-03")
        eur = self.svc.add_payment(eur_wedding["id"],
                                   amount_cents=50000)
        self.svc.record_payment(eur["id"], paid_on="2026-02-10")
        summary = self.reports.summary()
        self.assertTrue(summary["mixed_currencies"])
        self.assertEqual(summary["net_collected_cents"], 50000)
        self.assertEqual(
            summary["by_currency"]["EUR"]["net_collected_cents"],
            50000)
        months = {(m["month"], m["currency"])
                  for m in self.reports.revenue_by_month()}
        self.assertEqual(months, {("2026-02", "USD"),
                                  ("2026-02", "EUR")})
        packages = {(p["package_tier"], p["currency"])
                    for p in self.reports.revenue_by_package()}
        self.assertIn(("full", "EUR"), packages)

    def test_currency_locked_by_invoice_and_case_insensitive(self):
        self.svc.update_wedding(self.wedding["id"], currency="usd")
        self.svc.create_invoice(
            self.wedding["id"],
            [{"description": "X", "unit_cents": 100}])
        with self.assertRaises(ConflictError):
            self.svc.update_wedding(self.wedding["id"],
                                    currency="EUR")


class TestM5CancelledWorkReports(WeddingTestCase):
    def test_vendor_due_excludes_cancelled(self):
        booking = self.book()
        self.assertEqual(len(self.reports.vendor_payments_due(365)),
                         2)
        self.svc.update_vendor_booking(booking["id"],
                                       contract_status="cancelled")
        self.assertEqual(self.reports.vendor_payments_due(365), [])
        self.assertEqual(self.reports.summary()["vendor_due_cents"],
                         0)

    def test_overdue_tasks_exclude_completed(self):
        wedding = self.make_wedding(status="final-week",
                                    wedding_date="2026-10-03")
        self.svc.add_task(wedding["id"], "Stale",
                          due_on="2026-01-01")
        self.svc.set_wedding_status(wedding["id"], "completed")
        self.assertEqual(
            [t for t in self.svc.overdue_tasks()
             if t["wedding_id"] == wedding["id"]], [])

    def test_payroll_excludes_cancelled(self):
        wedding = self.make_wedding(status="lead",
                                    wedding_date="2026-10-03")
        self.svc.assign_staff(wedding["id"], self.staff["id"],
                              hours_x100=1000)
        self.assertEqual(len(self.svc.payroll()), 1)
        self.svc.cancel_wedding(wedding["id"])
        self.assertEqual(self.svc.payroll(), [])


class TestM6CsvAtomicity(WeddingTestCase):
    def test_guest_row_atomic(self):
        text = ("name,rsvp_status,checked_in\n"
                "Declined Dan,declined,yes\n")
        result = io_csv.import_guests(self.svc, self.wedding["id"],
                                      text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(self.svc.list_guests(self.wedding["id"]),
                         [])

    def test_payment_row_atomic(self):
        text = ("kind,label,amount,paid_on\n"
                "client,deposit,100.00,not-a-date\n")
        result = io_csv.import_payments(self.svc, self.wedding["id"],
                                        text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(
            self.svc.list_payments(self.wedding["id"]), [])
        # Scheduling is not blocked by a phantom payment.
        created = self.svc.client_payment_schedule(self.wedding["id"])
        self.assertTrue(created)

    def test_reimport_warns_and_can_skip(self):
        text = "name,email\nAva,ava@example.com\n"
        first = io_csv.import_guests(self.svc, self.wedding["id"],
                                     text)
        self.assertEqual(first["warnings"], [])
        second = io_csv.import_guests(self.svc, self.wedding["id"],
                                      text)
        self.assertEqual(len(second["warnings"]), 1)
        third = io_csv.import_guests(self.svc, self.wedding["id"],
                                     text, skip_duplicates=True)
        self.assertEqual(third["imported"], 0)
        self.assertEqual(third["skipped_duplicates"], 1)
        self.assertEqual(len(self.svc.list_guests(self.wedding["id"])),
                         2)


class TestM7FormulaInjection(WeddingTestCase):
    def test_export_escapes_and_import_restores(self):
        self.make_guest(name="=cmd|' /C calc'!A0", household="+2+2",
                        dietary="@SUM(1+1)")
        text = io_csv.export_guests(self.svc, self.wedding["id"])
        self.assertIn("'=cmd", text)
        self.assertIn("'+2+2", text)
        self.assertIn("'@SUM", text)
        other = self.make_wedding(wedding_date="2026-10-03")
        result = io_csv.import_guests(self.svc, other["id"], text)
        self.assertEqual(result["errors"], [])
        imported = self.svc.list_guests(other["id"])[0]
        self.assertEqual(imported["name"], "=cmd|' /C calc'!A0")


class TestM8CliEditCommands(WeddingTestCase):
    def setUp(self):
        super().setUp()
        fd, self.db = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(self.db)

    def tearDown(self):
        super().tearDown()
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(self.db + suffix):
                os.unlink(self.db + suffix)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_edit_delete_deactivate_flow(self):
        code, out, _ = self.run_cli(
            "wedding-add", "Emma", "--date", "2027-06-12",
            "--status", "booked", "--price", "6500.00")
        self.assertEqual(code, 0, out)
        code, out, err = self.run_cli(
            "wedding-edit", "1", "--date", "2027-06-19",
            "--price", "7000.00")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["wedding_date"],
                         "2027-06-19")
        self.assertEqual(json.loads(out)["package_price_cents"],
                         700000)
        code, out, _ = self.run_cli("vendor-add", "Florist")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("vendor-edit", "1",
                                    "--phone", "555-9999")
        self.assertEqual(json.loads(out)["phone"], "555-9999")
        code, out, _ = self.run_cli("vendor-deactivate", "1")
        self.assertEqual(json.loads(out)["active"], 0)
        code, out, _ = self.run_cli("guest-add", "1", "Ava",
                                    "--rsvp", "confirmed",
                                    "--plus-one")
        guest_id = json.loads(out)["id"]
        code, out, _ = self.run_cli("guest-rsvp", str(guest_id),
                                    "confirmed", "--no-plus-one")
        self.assertEqual(json.loads(out)["plus_one"], 0)
        code, out, _ = self.run_cli("guest-delete", str(guest_id))
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("task-add", "1", "Book cake")
        task_id = json.loads(out)["id"]
        code, out, _ = self.run_cli("task-edit", str(task_id),
                                    "--due", "2027-01-01")
        self.assertEqual(json.loads(out)["due_on"], "2027-01-01")
        code, _, _ = self.run_cli("task-delete", str(task_id))
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("staff-add", "Ruth")
        code, out, _ = self.run_cli("staff-deactivate", "1")
        self.assertEqual(json.loads(out)["active"], 0)
        code, out, _ = self.run_cli("wedding-delete", "1")
        self.assertEqual(code, 0)
        code, _, err = self.run_cli("wedding-show", "1")
        self.assertEqual(code, 1)
        self.assertIn("NOT_FOUND", err)


class TestM9DemoGuard(WeddingTestCase):
    def test_demo_refuses_live_database(self):
        service = WeddingService(":memory:")
        service.update_settings(business_name="Real Studio",
                                currency="EUR")
        service.add_wedding("Real Couple")
        with self.assertRaises(Exception) as ctx:
            seed_demo(service)
        self.assertEqual(ctx.exception.code, "DEMO")
        self.assertEqual(service.settings()["business_name"],
                         "Real Studio")
        self.assertEqual(len(service.list_weddings()), 1)
        result = seed_demo(service, force=True)
        self.assertTrue(result["seeded"])
        service.close()

    def test_demo_seeded_not_user_settable(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(demo_seeded="0")


class TestM10ChecksInsideTransaction(WeddingTestCase):
    def test_second_process_sees_committed_clash(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(path)
        try:
            first = WeddingService(path)
            second = WeddingService(path)
            w1 = first.add_wedding("A", wedding_date="2027-06-12",
                                   status="booked")
            w2 = first.add_wedding("B", wedding_date="2027-06-12",
                                   status="booked")
            vendor = first.add_vendor("Photo")
            first.book_vendor(w1["id"], vendor["id"],
                              contract_status="contracted",
                              total_cents=1000)
            with self.assertRaises(ConflictError):
                second.book_vendor(w2["id"], vendor["id"],
                                   contract_status="contracted",
                                   total_cents=1000)
            item = first.add_item("SKU-1", "Arch", quantity=1)
            first.reserve_item(w1["id"], item["id"], quantity=1)
            with self.assertRaises(ConflictError):
                second.reserve_item(w2["id"], item["id"], quantity=1)
            first.close()
            second.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                if os.path.exists(path + suffix):
                    os.unlink(path + suffix)


class TestM11InventoryAndShifts(WeddingTestCase):
    def test_dateless_reservations_block_each_other(self):
        item = self.svc.add_item("DEC-9", "Chairs", quantity=2)
        lead1 = self.svc.add_wedding("L1", status="lead")
        lead2 = self.svc.add_wedding("L2", status="lead")
        self.svc.reserve_item(lead1["id"], item["id"], quantity=2)
        with self.assertRaises(ConflictError):
            self.svc.reserve_item(lead2["id"], item["id"], quantity=1)
        with self.assertRaises(ConflictError):
            self.svc.reserve_item(self.wedding["id"], item["id"],
                                  quantity=1)

    def test_partial_return_stays_open(self):
        item = self.svc.add_item("DEC-10", "Vases", quantity=5,
                                 replacement_cents=1000)
        res = self.svc.reserve_item(self.wedding["id"], item["id"],
                                    quantity=5)
        partial = self.svc.return_item(res["id"], returned_qty=2)
        self.assertEqual(partial["status"], "partially-returned")
        done = self.svc.return_item(res["id"], returned_qty=2,
                                    damaged_qty=1)
        self.assertEqual(done["status"], "returned")
        self.assertEqual(done["returned_qty"], 4)
        self.assertEqual(done["damage_fee_cents"], 1000)

    def test_top_up_and_re_reserve_after_return(self):
        item = self.svc.add_item("DEC-11", "Linens", quantity=10)
        res = self.svc.reserve_item(self.wedding["id"], item["id"],
                                    quantity=2)
        topped = self.svc.reserve_item(self.wedding["id"], item["id"],
                                       quantity=3)
        self.assertEqual(topped["id"], res["id"])
        self.assertEqual(topped["quantity"], 5)
        self.svc.return_item(res["id"])
        again = self.svc.reserve_item(self.wedding["id"], item["id"],
                                      quantity=1)
        self.assertNotEqual(again["id"], res["id"])
        self.assertEqual(again["status"], "reserved")

    def test_partial_reservation_survives_cancellation(self):
        item = self.svc.add_item("DEC-12", "Arches", quantity=3)
        res = self.svc.reserve_item(self.wedding["id"], item["id"],
                                    quantity=3)
        self.svc.return_item(res["id"], returned_qty=1)
        self.svc.cancel_wedding(self.wedding["id"])
        done = self.svc.return_item(res["id"], returned_qty=2)
        self.assertEqual(done["status"], "returned")

    def test_second_shift_and_start_only_shift(self):
        self.svc.assign_staff(
            self.wedding["id"], self.staff["id"],
            shift_starts_at="2026-09-12T08:00:00+00:00",
            shift_ends_at="2026-09-12T10:00:00+00:00")
        teardown = self.svc.assign_staff(
            self.wedding["id"], self.staff["id"],
            shift_starts_at="2026-09-12T22:00:00+00:00",
            shift_ends_at="2026-09-12T23:00:00+00:00")
        self.assertEqual(teardown["commission_cents"], 0)
        other = self.make_wedding(wedding_date="2026-10-03")
        with self.assertRaises(ValidationError):
            self.svc.assign_staff(
                other["id"], self.staff["id"],
                shift_starts_at="2026-10-03T08:00:00+00:00")


class TestM12ScheduleOrdering(WeddingTestCase):
    def test_due_dates_monotonic_near_wedding(self):
        wedding = self.make_wedding(wedding_date="2026-03-04",
                                    package_price_cents=100000)
        created = self.svc.client_payment_schedule(
            wedding["id"], installments=4)
        dues = [p["due_on"] for p in created]
        self.assertEqual(dues, sorted(dues))
        soon = self.make_wedding(wedding_date="2026-02-07",
                                 package_price_cents=100000)
        created = self.svc.client_payment_schedule(
            soon["id"], installments=2)
        dues = [p["due_on"] for p in created]
        self.assertEqual(dues, sorted(dues))

    def test_replace_unpaid_and_refund_label(self):
        self.svc.add_payment(self.wedding["id"], amount_cents=100,
                             label="other")
        with self.assertRaises(ConflictError):
            self.svc.client_payment_schedule(self.wedding["id"])
        created = self.svc.client_payment_schedule(
            self.wedding["id"], replace_unpaid=True)
        self.assertEqual(sum(p["amount_cents"] for p in created),
                         600000)
        with self.assertRaises(ValidationError):
            self.svc.add_payment(self.wedding["id"],
                                 amount_cents=100, label="refund")


class TestM13InvoiceLifecycle(WeddingTestCase):
    def test_paid_cannot_reopen_and_records_payment(self):
        invoice = self.svc.create_invoice(
            self.wedding["id"],
            [{"description": "X", "unit_cents": 50000}])
        self.svc.set_invoice_status(invoice["id"], "paid")
        totals = self.svc.payment_totals(self.wedding["id"])
        self.assertEqual(totals["client"]["paid_cents"], 50000)
        with self.assertRaises(ConflictError):
            self.svc.set_invoice_status(invoice["id"], "open")
        self.svc.set_invoice_status(invoice["id"], "void")
        totals = self.svc.payment_totals(self.wedding["id"])
        self.assertEqual(totals["client"]["paid_cents"], 0)

    def test_invoice_guards(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(
                self.wedding["id"],
                [{"description": "X", "unit_cents": 100}],
                issued_on="2026-02-10", due_on="2026-02-01")
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(
                self.wedding["id"],
                [{"description": "Free", "unit_cents": 0}])
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(
                self.wedding["id"],
                [{"description": "Huge", "quantity": 10000,
                  "unit_cents": 10 ** 12, "vat_bps": 10000}])


class TestM14LocalToday(WeddingTestCase):
    def test_timezone_setting_drives_today(self):
        service = WeddingService(
            ":memory:",
            clock=lambda: datetime(2026, 2, 2, 23, 30,
                                   tzinfo=timezone.utc))
        service.update_settings(timezone="Asia/Jerusalem")
        self.assertEqual(service.today().isoformat(), "2026-02-03")
        service.close()

    def test_naive_timeline_is_studio_local(self):
        self.svc.update_settings(timezone="Asia/Jerusalem")
        event = self.svc.add_timeline_event(
            self.wedding["id"], "Ceremony", "2026-09-12T16:00:00",
            kind="ceremony")
        # 16:00 Jerusalem (UTC+3 in September) is 13:00 UTC.
        self.assertTrue(event["starts_at"].startswith(
            "2026-09-12T13:00:00"))


class TestM15ChecklistReanchor(WeddingTestCase):
    def test_date_move_reanchors_open_tasks(self):
        self.svc.apply_checklist(self.wedding["id"])
        self.svc.update_wedding(self.wedding["id"],
                                wedding_date="2027-09-12")
        again = self.svc.apply_checklist(self.wedding["id"])
        self.assertEqual(again, [])
        tasks = {t["title"]: t
                 for t in self.svc.list_tasks(self.wedding["id"])}
        self.assertEqual(tasks["Book venue and set date"]["due_on"],
                         "2026-09-12")


class TestMinors(WeddingTestCase):
    def test_minor1_inquiry_does_not_block(self):
        self.book(contract_status="inquiry")
        other = self.make_wedding()
        booking = self.book(wedding=other,
                            contract_status="contracted")
        self.assertEqual(booking["contract_status"], "contracted")

    def test_minor2_meal_heads(self):
        self.make_guest(rsvp_status="confirmed", meal="chicken",
                        plus_one=True, dietary="halal")
        summary = self.svc.rsvp_summary(self.wedding["id"])
        self.assertEqual(summary["meal_heads"], {"chicken": 2})
        self.assertEqual(summary["dietary_heads"], 2)
        self.assertEqual(summary["confirmed_heads"], 2)

    def test_minor3_checkin_rules(self):
        invited = self.make_guest(rsvp_status="invited")
        with self.assertRaises(ConflictError):
            self.svc.check_in_guest(invited["id"])
        guest = self.make_guest(rsvp_status="confirmed")
        self.svc.check_in_guest(guest["id"])
        declined = self.svc.set_rsvp(guest["id"], "declined")
        self.assertEqual(declined["checked_in"], 0)
        self.assertEqual(
            self.svc.rsvp_summary(self.wedding["id"])["checked_in"],
            0)

    def test_minor4_money_parsing(self):
        with self.assertRaises(ValidationError):
            d.parse_money("12,34")
        self.assertEqual(d.parse_money("+5"), 500)
        self.assertEqual(d.parse_money(".5"), 50)
        self.assertEqual(d.parse_money("5."), 500)
        with self.assertRaises(ValidationError):
            d.parse_money("999999999999999999")
        with self.assertRaises(ValidationError):
            d.validate_currency("XXX")
        self.assertEqual(d.format_money(1200, "JPY"), "JPY 1,200")
        self.assertEqual(d.parse_money("1,200", currency="JPY"),
                         1200)

    def test_minor5_csv_papering(self):
        bom = "\ufeffname,email\nAva,ava@example.com\n"
        result = io_csv.import_guests(self.svc, self.wedding["id"],
                                      bom)
        self.assertEqual(result["imported"], 1)
        with self.assertRaises(ValidationError):
            io_csv.import_guests(self.svc, self.wedding["id"],
                                 "name,name\nAva,Ava\n")
        text = "name,email\n\n\nBad,not-an-email,extra\n"
        result = io_csv.import_guests(self.svc, self.wedding["id"],
                                      text)
        self.assertEqual(result["errors"][0]["row"], 4)
        self.assertEqual(d.format_decimal(10), "0.10")
        self.assertEqual(d.format_decimal(-12345), "-123.45")

    def test_minor6_cli_error_contract(self):
        fd, db = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(db)
        try:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                self.assertEqual(
                    main(["--db", db, "wedding-add", "Emma",
                          "--date", "2027-06-12",
                          "--status", "booked"]), 0)
                code = main(["--db", db, "invoice-create", "1",
                             "Bad|xyz|10"])
                self.assertEqual(code, 1)
                self.assertIn("error [INVOICE]:", err.getvalue())
                code = main(["--db", db, "report", "summary",
                             "--json"])
                self.assertEqual(code, 0)
            missing = os.path.join(tempfile.gettempdir(),
                                   "wd-no-such-dir-xyz", "x.db")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = main(["--db", missing, "report", "summary"])
            self.assertEqual(code, 1)
            self.assertIn("error [DB]:", err.getvalue())
            self.assertFalse(os.path.exists(
                os.path.dirname(missing)))
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    main(["--db", db, "no-such-command"])
            self.assertEqual(ctx.exception.code, 2)
        finally:
            for suffix in ("", "-wal", "-shm"):
                if os.path.exists(db + suffix):
                    os.unlink(db + suffix)

    def test_minor7_web_nits(self):
        self.assertTrue(_host_is_local("::1"))
        self.assertTrue(_host_is_local("[::1]:8768"))
        empty = WeddingService(":memory:")
        html = render_reports(empty)
        self.assertNotIn("(None%)", html)
        self.assertIn("(n/a)", html)
        try:
            server = make_server(empty, "::1", 0)
        except OSError:
            self.skipTest("IPv6 unavailable in this environment")
        server.server_close()
        empty.close()

    def test_minor8_timeline_off_date(self):
        with self.assertRaises(ValidationError):
            self.svc.add_timeline_event(
                self.wedding["id"], "Wrong year",
                "2020-09-12T16:00:00+00:00", kind="ceremony")
        event = self.svc.add_timeline_event(
            self.wedding["id"], "Wrong year",
            "2020-09-12T16:00:00+00:00", kind="ceremony",
            allow_off_date=True)
        self.assertEqual(event["title"], "Wrong year")

    def test_minor9_bat_files(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        run_bat = open(os.path.join(root, "run.bat")).read()
        self.assertIn('if "%~1"=="" pause', run_bat)
        build_bat = open(os.path.join(root, "build-exe.bat")).read()
        self.assertIn("pyinstaller==6.11.1", build_bat)
        self.assertNotIn("--upgrade pyinstaller", build_bat)
        install_bat = open(os.path.join(root, "install.bat")).read()
        self.assertIn("py -3", install_bat)
        self.assertIn("WindowsApps", install_bat)
        launcher = open(os.path.join(root, "launcher.py")).read()
        self.assertIn('"serve", "--open"', launcher)

    def test_minor10_demo_consistency_and_command_count(self):
        service = WeddingService(":memory:")
        seed_demo(service)
        for wedding in service.list_weddings():
            for guest in service.list_guests(wedding["id"]):
                if guest["plus_one_name"]:
                    self.assertEqual(guest["plus_one"], 1)
            for payment in service.list_payments(wedding["id"],
                                                 "vendor"):
                if payment["paid_on"] and payment["due_on"]:
                    self.assertGreaterEqual(payment["paid_on"],
                                            payment["due_on"])
        service.close()
        from weddingdesk.cli import build_parser
        parser = build_parser()
        sub = [a for a in parser._actions
               if getattr(a, "choices", None)][0]
        self.assertEqual(len(sub.choices), 91)


class TestStoreMigration(WeddingTestCase):
    def test_old_pair_unique_schema_migrates(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(path)
        try:
            service = WeddingService(path)
            wedding = service.add_wedding(
                "A", wedding_date="2027-06-12", status="booked")
            staff = service.add_staff("Ruth")
            service.assign_staff(
                wedding["id"], staff["id"],
                shift_starts_at="2027-06-12T08:00:00+00:00",
                shift_ends_at="2027-06-12T10:00:00+00:00")
            service.close()
            # Recreate the pre-fix UNIQUE(wedding_id, staff_id).
            conn = sqlite3.connect(path)
            conn.execute("ALTER TABLE assignments RENAME TO a_old")
            conn.execute(
                "CREATE TABLE assignments ("
                "id INTEGER PRIMARY KEY, "
                "wedding_id INTEGER NOT NULL REFERENCES weddings(id), "
                "staff_id INTEGER NOT NULL REFERENCES staff(id), "
                "role TEXT NOT NULL DEFAULT 'coordinator', "
                "shift_starts_at TEXT NOT NULL DEFAULT '', "
                "shift_ends_at TEXT NOT NULL DEFAULT '', "
                "hours_x100 INTEGER NOT NULL DEFAULT 0, "
                "commission_cents INTEGER NOT NULL DEFAULT 0, "
                "notes TEXT NOT NULL DEFAULT '', "
                "created_at TEXT NOT NULL DEFAULT '', "
                "UNIQUE(wedding_id, staff_id))")
            conn.execute("INSERT INTO assignments SELECT * FROM a_old")
            conn.execute("DROP TABLE a_old")
            conn.commit()
            conn.close()
            reopened = WeddingService(path)
            self.assertEqual(len(reopened.list_assignments()), 1)
            reopened.assign_staff(
                wedding["id"], staff["id"],
                shift_starts_at="2027-06-12T22:00:00+00:00",
                shift_ends_at="2027-06-12T23:00:00+00:00")
            reopened.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                if os.path.exists(path + suffix):
                    os.unlink(path + suffix)
