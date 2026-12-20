"""Regression tests for the independent-review fixes.

Each test pins one bypass or inconsistency that used to be accepted:
crafted snapshot/CSV imports that broke cross-table invariants,
service-layer transitions that should have been refused, web verbs
that returned a bare 501, and documentation/packaging defects.
"""

import copy
import csv
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

from optidesk.domain import order_totals
from optidesk.errors import ConflictError, ValidationError
from optidesk.io_csv import export_csv, export_snapshot, import_csv, \
    import_snapshot
from optidesk.services import OptiService
from optidesk.store import Store
from optidesk.web import make_server

PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def rewrite_csv(text, mutate):
    rows = list(csv.DictReader(io.StringIO(text)))
    fieldnames = list(rows[0]) if rows else []
    mutate(rows)
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=fieldnames,
                            lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


class SnapshotInvariantTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        OptiService(self.store).seed_demo()
        self.payload = json.loads(export_snapshot(self.store))

    def tearDown(self):
        self.store.close()

    def assert_rejected(self, mutate):
        payload = copy.deepcopy(self.payload)
        mutate(payload["tables"])
        target = Store(":memory:")
        try:
            with self.assertRaises(ValidationError):
                import_snapshot(target, json.dumps(payload))
            # Atomic: nothing landed in the target.
            self.assertFalse(any(target.counts().values()))
        finally:
            target.close()

    def test_vat_zeroed_rejected(self):
        def mutate(tables):
            order = tables["orders"][0]
            order["net_agorot"] = order["gross_agorot"]
            order["vat_agorot"] = 0
        self.assert_rejected(mutate)

    def test_paid_without_payment_rows_rejected(self):
        # paid_agorot stays at the full gross, payment rows deleted:
        # refunding that never-paid money must not become possible.
        self.assert_rejected(lambda tables: tables.update(payments=[]))

    def test_refund_exceeding_paid_rejected(self):
        def mutate(tables):
            payment = tables["payments"][0]
            payment["kind"] = "refund"
            payment["amount_agorot"] = -999999
        self.assert_rejected(mutate)

    def test_double_booked_appointment_clone_rejected(self):
        def mutate(tables):
            clone = dict(tables["appointments"][0])
            clone["id"] = 999
            tables["appointments"].append(clone)
        self.assert_rejected(mutate)

    def test_room_and_customer_overlap_rejected(self):
        def mutate(tables):
            optometrist = dict(tables["optometrists"][0])
            optometrist["id"] = 999
            tables["optometrists"].append(optometrist)
            clone = dict(tables["appointments"][0])
            clone["id"] = 999
            clone["optometrist_id"] = 999  # same room and customer
            tables["appointments"].append(clone)
        self.assert_rejected(mutate)

    def test_order_with_other_customers_prescription_rejected(self):
        def mutate(tables):
            order = tables["orders"][0]
            other = next(rx for rx in tables["prescriptions"]
                         if rx["customer_id"] != order["customer_id"])
            order["prescription_id"] = other["id"]
        self.assert_rejected(mutate)

    def test_extras_total_mismatch_rejected(self):
        def mutate(tables):
            order = tables["orders"][0]
            order["extras_agorot"] += 100
            # Keep the VAT split exact so only the extras sum is wrong.
            line_total = (order["frame_price_agorot"]
                          + order["lens_price_agorot"] * order["lens_qty"]
                          + order["extras_agorot"])
            gross, net, vat = order_totals(
                line_total, order["discount_agorot"],
                bool(order["vat_inclusive"]))
            order["gross_agorot"] = gross
            order["net_agorot"] = net
            order["vat_agorot"] = vat
        self.assert_rejected(mutate)

    def test_stock_qty_mismatch_rejected(self):
        def mutate(tables):
            tables["frames"][0]["stock_qty"] += 1
        self.assert_rejected(mutate)

    def test_warranty_on_undelivered_order_rejected(self):
        def mutate(tables):
            undelivered = next(o for o in tables["orders"]
                               if o["status"] != "delivered")
            tables["warranties"][0]["order_id"] = undelivered["id"]
        self.assert_rejected(mutate)

    def test_warranty_expiry_inconsistent_with_months_rejected(self):
        def mutate(tables):
            warranty = tables["warranties"][0]
            expiry = date.fromisoformat(warranty["frame_expires_on"])
            warranty["frame_expires_on"] = (
                expiry + timedelta(days=1)).isoformat()
        self.assert_rejected(mutate)

    def test_claim_opened_after_warranty_expiry_rejected(self):
        def mutate(tables):
            warranty = tables["warranties"][0]
            opened = date.fromisoformat(
                warranty["frame_expires_on"]) + timedelta(days=1)
            tables["warranty_claims"].append({
                "id": 1, "warranty_id": warranty["id"],
                "component": "frame", "description": "Hinge broke",
                "status": "open", "opened_on": opened.isoformat(),
                "resolved_on": None, "notes": "",
            })
        self.assert_rejected(mutate)

    def test_claim_inside_warranty_imports(self):
        payload = copy.deepcopy(self.payload)
        warranty = payload["tables"]["warranties"][0]
        payload["tables"]["warranty_claims"].append({
            "id": 1, "warranty_id": warranty["id"],
            "component": "frame", "description": "Hinge broke",
            "status": "open", "opened_on": warranty["starts_on"],
            "resolved_on": None, "notes": "",
        })
        target = Store(":memory:")
        counts = import_snapshot(target, json.dumps(payload))
        self.assertEqual(counts["warranty_claims"], 1)
        target.close()

    def test_appointment_missing_required_room_rejected(self):
        def mutate(tables):
            tables["appointments"][0]["room_id"] = None
        self.assert_rejected(mutate)

    def test_oversized_name_rejected(self):
        def mutate(tables):
            tables["customers"][0]["name"] = "x" * 201
        self.assert_rejected(mutate)

    def test_invalid_email_and_phone_rejected(self):
        for column, value in (("email", "not-an-email"),
                              ("phone", "call-me-maybe")):
            with self.subTest(column=column):
                def mutate(tables, column=column, value=value):
                    tables["customers"][0][column] = value
                self.assert_rejected(mutate)

    def test_dangling_foreign_key_rejected(self):
        def mutate(tables):
            tables["orders"][0]["customer_id"] = 999
        self.assert_rejected(mutate)

    def test_refractive_index_canonicalized_on_import(self):
        payload = copy.deepcopy(self.payload)
        payload["tables"]["lenses"][0]["refractive_index"] = "1.6"
        target = Store(":memory:")
        import_snapshot(target, json.dumps(payload))
        lens = OptiService(target).get_lens(
            payload["tables"]["lenses"][0]["id"])
        self.assertEqual(lens["refractive_index"], "1.60")
        target.close()


    def test_outside_hours_appointment_restores(self):
        # Booked with --ignore-working-hours (Saturday 03:00): the
        # shop's own snapshot must still restore.
        payload = copy.deepcopy(self.payload)
        appt = payload["tables"]["appointments"][0]
        appt["start_at"] = "2026-12-26T03:00:00"
        appt["end_at"] = "2026-12-26T03:30:00"
        target = Store(":memory:")
        try:
            import_snapshot(target, json.dumps(payload))
            rows = json.loads(export_snapshot(target))["tables"][
                "appointments"]
            self.assertEqual(rows[0]["start_at"], "2026-12-26T03:00:00")
        finally:
            target.close()


class CsvInvariantTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.svc = OptiService(self.store)
        self.customer = self.svc.add_customer("Alice Example")
        self.frame = self.svc.add_frame("Brand", "Model", 11800,
                                        stock_qty=3)

    def tearDown(self):
        self.store.close()

    def test_csv_orders_vat_zeroed_rejected(self):
        self.svc.create_order(self.customer, frame_id=self.frame,
                              lens_qty=0)
        text = rewrite_csv(
            export_csv(self.store, "orders"),
            lambda rows: rows[0].update(
                net_agorot=rows[0]["gross_agorot"], vat_agorot="0"))
        other = Store(":memory:")
        with self.assertRaises(ValidationError):
            import_csv(other, "orders", text)
        self.assertEqual(other.counts()["orders"], 0)
        other.close()

    def test_csv_payments_must_sum_to_paid(self):
        order = self.svc.create_order(
            self.customer, frame_id=self.frame, lens_qty=0,
            deposit_agorot=1000)
        header = ("id,order_id,kind,amount_agorot,method,note,"
                  "created_at\n")
        for amount, kind in (("-5000", "refund"), ("500", "payment")):
            with self.subTest(amount=amount):
                text = header + (
                    f"99,{order['id']},{kind},{amount},cash,,"
                    "2026-01-01T00:00:00\n")
                with self.assertRaises(ValidationError):
                    import_csv(self.store, "payments", text)

    def test_csv_extras_and_movements_must_match_totals(self):
        order = self.svc.create_order(
            self.customer, frame_id=self.frame, lens_qty=0,
            extras=[{"description": "Case", "qty": 1,
                     "unit_price_agorot": 4900}])
        with self.assertRaises(ValidationError):
            import_csv(
                self.store, "order_extras",
                "id,order_id,description,qty,unit_price_agorot\n"
                f"99,{order['id']},Extra,1,100\n")
        with self.assertRaises(ValidationError):
            import_csv(
                self.store, "stock_movements",
                "id,frame_id,delta,reason,order_id,note,created_at\n"
                f"99,{self.frame},5,restock,,,2026-01-01T00:00:00\n")

    def test_csv_appointment_conflicts_rejected(self):
        optometrist = self.svc.add_optometrist("Dr Example")
        room = self.svc.add_room("Exam Room 1")
        exam = self.svc.add_exam_type("Full eye exam", 30, 15000)
        self.svc.book_appointment(self.customer, optometrist, exam,
                                  "2027-01-04 10:00", room_id=room)
        header = ("id,customer_id,optometrist_id,exam_type_id,room_id,"
                  "start_at,end_at,duration_min,price_agorot,status,"
                  "notes,created_at\n")
        overlap = header + (
            f"99,{self.customer},{optometrist},{exam},{room},"
            "2027-01-04T10:15:00,2027-01-04T10:45:00,30,15000,"
            "booked,,2026-01-01T00:00:00\n")
        for text in (overlap,):
            with self.assertRaises(ValidationError):
                import_csv(self.store, "appointments", text)

    def test_csv_customer_field_validation(self):
        header = ("id,name,phone,email,birth_year,address,notes,"
                  "active,created_at\n")
        for row in ("99," + "x" * 201 + ",,,,,,1,2026-01-01T00:00:00\n",
                    "99,Alice,,not-an-email,,,,1,2026-01-01T00:00:00\n"):
            with self.assertRaises(ValidationError):
                import_csv(self.store, "customers", header + row)

    def test_nbsp_prefixed_formula_neutralized_on_export(self):
        # Stored directly, bypassing the service layer's stripping.
        with self.store.transaction() as conn:
            conn.execute(
                "INSERT INTO customers (name) VALUES (?)",
                ("\u00a0=SUM(A1:A2)",))
        text = export_csv(self.store, "customers")
        self.assertIn("'\u00a0=SUM(A1:A2)", text)

    def test_refund_blocked_until_payments_imported(self):
        # Orders CSV first (paid recorded, no payment rows yet): the
        # money must not be refundable until the payments land.
        order = self.svc.create_order(
            self.customer, frame_id=self.frame, lens_qty=0,
            deposit_agorot=1000)
        other = Store(":memory:")
        for table in ("customers", "frames", "orders"):
            import_csv(other, table, export_csv(self.store, table))
        other_svc = OptiService(other)
        with self.assertRaises(ConflictError):
            other_svc.record_refund(order["id"], 1000)
        import_csv(other, "payments",
                   export_csv(self.store, "payments"))
        other_svc.record_refund(order["id"], 1000)
        self.assertEqual(
            other_svc.get_order(order["id"])["paid_agorot"], 0)
        other.close()


class ServiceRegressionTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.svc = OptiService(self.store)
        self.customer = self.svc.add_customer("Alice Example")
        self.frame = self.svc.add_frame("Brand", "Model", 11800,
                                        stock_qty=5)

    def tearDown(self):
        self.store.close()

    def make_order(self, **kwargs):
        kwargs.setdefault("frame_id", self.frame)
        kwargs.setdefault("lens_qty", 0)
        return self.svc.create_order(self.customer, **kwargs)

    def deliver(self, order_id):
        for status in ("sent_to_lab", "in_production", "ready",
                       "delivered"):
            self.svc.set_order_status(order_id, status)

    def test_complete_later_today_rejected(self):
        optometrist = self.svc.add_optometrist("Dr Example")
        room = self.svc.add_room("Exam Room 1")
        exam = self.svc.add_exam_type("Full eye exam", 30, 15000)
        start = datetime.now() + timedelta(hours=3)
        appointment = self.svc.book_appointment(
            self.customer, optometrist, exam, start, room_id=room,
            enforce_working_hours=False)
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appointment)
        with self.assertRaises(ConflictError):
            self.svc.mark_no_show(appointment)

    def test_claim_resolved_before_opened_rejected(self):
        order = self.make_order()
        self.deliver(order["id"])
        claim = self.svc.open_warranty_claim(order["id"], "frame",
                                             "Hinge broke")
        self.svc.set_claim_status(claim, "approved")
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        with self.assertRaises(ValidationError):
            self.svc.set_claim_status(claim, "resolved",
                                      resolved_on=yesterday)

    def test_lab_received_before_sent_rejected(self):
        lab = self.svc.add_supplier("Lens Lab", kind="lab")
        order = self.make_order()
        lab_order = self.svc.create_lab_order(order["id"], lab)
        self.svc.set_lab_order_status(lab_order, "sent",
                                      on_date="2027-01-10")
        with self.assertRaises(ValidationError):
            self.svc.set_lab_order_status(lab_order, "received",
                                          on_date="2027-01-09")

    def test_lab_order_cannot_progress_after_order_cancelled(self):
        lab = self.svc.add_supplier("Lens Lab", kind="lab")
        order = self.make_order()
        lab_order = self.svc.create_lab_order(order["id"], lab)
        self.svc.set_order_status(order["id"], "cancelled")
        with self.assertRaises(ConflictError):
            self.svc.set_lab_order_status(lab_order, "sent")
        # Cancelling the lab order itself stays allowed.
        row = self.svc.set_lab_order_status(lab_order, "cancelled")
        self.assertEqual(row["status"], "cancelled")

    def test_delivered_on_absurd_future_rejected(self):
        order = self.make_order()
        for status in ("sent_to_lab", "in_production", "ready"):
            self.svc.set_order_status(order["id"], status)
        absurd = (date.today() + timedelta(days=400)).isoformat()
        with self.assertRaises(ValidationError):
            self.svc.set_order_status(order["id"], "delivered",
                                      delivered_on=absurd)
        self.assertEqual(self.svc.get_order(order["id"])["status"],
                         "ready")

    def test_waitlist_terminal_states_cannot_requeue(self):
        exam = self.svc.add_exam_type("Full eye exam", 30, 15000)
        cancelled = self.svc.add_waitlist(
            self.customer, exam, date.today().isoformat())
        self.svc.set_waitlist_status(cancelled, "cancelled")
        with self.assertRaises(ConflictError):
            self.svc.set_waitlist_status(cancelled, "waiting")
        booked = self.svc.add_waitlist(
            self.customer, exam, date.today().isoformat())
        self.svc.set_waitlist_status(booked, "booked")
        with self.assertRaises(ConflictError):
            self.svc.set_waitlist_status(booked, "waiting")
        # An offered entry may still decline back to waiting.
        offered = self.svc.add_waitlist(
            self.customer, exam, date.today().isoformat())
        self.svc.set_waitlist_status(offered, "offered")
        self.assertTrue(self.svc.set_waitlist_status(offered, "waiting"))

    def test_inactive_customer_blocked_from_new_records(self):
        optometrist = self.svc.add_optometrist("Dr Example")
        room = self.svc.add_room("Exam Room 1")
        exam = self.svc.add_exam_type("Full eye exam", 30, 15000)
        self.svc.set_customer_active(self.customer, False)
        with self.assertRaises(ConflictError):
            self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.add_prescription(self.customer, "-1.00", "-1.00")
        with self.assertRaises(ConflictError):
            self.svc.book_appointment(
                self.customer, optometrist, exam, "2027-01-04 10:00",
                room_id=room)
        with self.assertRaises(ConflictError):
            self.svc.add_waitlist(self.customer, exam, "2027-01-04")
        self.svc.set_customer_active(self.customer, True)
        self.assertGreater(self.make_order()["id"], 0)

    def test_manual_adjust_stock_system_reasons_rejected(self):
        for reason in ("reservation", "release", "reserve"):
            with self.subTest(reason=reason):
                with self.assertRaises(ValidationError):
                    self.svc.adjust_stock(self.frame, 1, reason=reason)
        row = self.svc.adjust_stock(self.frame, 1, reason="restock")
        self.assertEqual(row["stock_qty"], 6)

    def test_refractive_index_canonicalized_and_validated(self):
        lens = self.svc.add_lens("Lens 1.6", 1000,
                                 refractive_index="1.6")
        self.assertEqual(self.svc.get_lens(lens)["refractive_index"],
                         "1.60")
        for bad in ("1.605", "1,60", "abc", "0.99", "2.50"):
            with self.subTest(refractive_index=bad):
                with self.assertRaises(ValidationError):
                    self.svc.add_lens("Bad lens", 1000,
                                      refractive_index=bad)


class WebMethodTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        OptiService(self.store).seed_demo()
        self.server = make_server(self.store, port=0,
                                  token="test-token-123456")
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()

    def test_non_get_verbs_405_with_security_headers(self):
        for method in ("PUT", "PATCH", "DELETE", "OPTIONS", "HEAD",
                       "BREW"):
            with self.subTest(method=method):
                request = urllib.request.Request(
                    f"http://127.0.0.1:{self.port}/",
                    data=b"x=1" if method != "HEAD" else None,
                    method=method)
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(request, timeout=5)
                self.assertEqual(ctx.exception.code, 405)
                headers = ctx.exception.headers
                self.assertEqual(headers.get("Cache-Control"),
                                 "no-store")
                self.assertEqual(headers.get("X-Frame-Options"), "DENY")
                self.assertEqual(headers.get("Allow"), "GET")
                if method == "HEAD":
                    self.assertEqual(ctx.exception.read(), b"")


class PackagingDocsTests(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(PACKAGE_ROOT, name),
                  encoding="utf-8") as handle:
            return handle.read()

    def test_readme_quick_start_arithmetic(self):
        readme = self.read("README.md")
        # 54,900 + 2 x 39,900 = 134,700; deposit 50,000; balance 84,700.
        self.assertIn("--amount-agorot 84700", readme)
        self.assertNotIn("84800", readme)

    def test_readme_backup_warns_about_wal(self):
        readme = self.read("README.md")
        self.assertIn("-wal", readme)
        self.assertIn("export-snapshot", readme)

    def test_bat_files_script_relative_with_error_checks(self):
        for name in ("install.bat", "run.bat", "build-exe.bat"):
            with self.subTest(name=name):
                text = self.read(name)
                self.assertIn("%~dp0", text)
                self.assertIn("errorlevel", text)

    def test_close_checkpoints_wal(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "shop.db")
            store = Store(db)
            OptiService(store).add_customer("Alice Example")
            store.close()
            wal = db + "-wal"
            self.assertTrue(
                not os.path.exists(wal) or os.path.getsize(wal) == 0)
            # Copying only the main file after close loses nothing.
            copied = os.path.join(tmp, "copy.db")
            shutil.copyfile(db, copied)
            reopened = Store(copied)
            names = [row["name"] for row in
                     OptiService(reopened).list_customers()]
            self.assertEqual(names, ["Alice Example"])
            reopened.close()


if __name__ == "__main__":
    unittest.main()
