"""Tests for the GarageDesk Pro CLI (cli.py) and web UI (web.py).

CLI tests drive ``cli.main`` in-process against a temp database; web
tests run a real HTTP server on an ephemeral port and talk to it with
``http.client``.  All data is fictional.
"""

import contextlib
import http.client
import io
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

import garagedesk
from garagedesk import cli, services, web
from garagedesk.domain import format_money
from garagedesk.store import Store

ALL_SUBCOMMANDS = [
    "init", "demo", "settings", "set-setting", "add-customer", "customers",
    "add-vehicle", "vehicles", "add-mechanic", "mechanics", "add-bay",
    "bays", "add-part", "parts", "adjust-stock", "add-appointment",
    "appointments", "appointment-status", "add-work-order", "work-orders",
    "work-order", "wo-status", "assign", "add-line", "remove-line",
    "lines", "add-estimate", "estimate-line", "estimates", "estimate",
    "estimate-status", "approve-estimate", "bill", "add-charge", "charges",
    "charge", "pay", "void-payment", "void-charge", "payments",
    "warranties", "claim-warranty", "expire-warranties", "record-service",
    "service-records", "service-due", "dashboard", "reports",
    "export-csv", "import-csv", "serve",
]


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name) / "test.db")

    def run_cli(self, *args, db=None, stdin_text=None):
        out, err = io.StringIO(), io.StringIO()
        stdin = io.StringIO(stdin_text) if stdin_text is not None else io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(sys, "stdin", stdin):
            code = cli.main(["--db", db or self.db, *args])
        return code, out.getvalue(), err.getvalue()

    def ok(self, *args, **kwargs):
        code, out, err = self.run_cli(*args, **kwargs)
        self.assertEqual(code, 0, f"{args} failed: {err}\n{out}")
        return out

    def fails(self, *args, **kwargs):
        code, out, err = self.run_cli(*args, **kwargs)
        self.assertEqual(code, 1, f"{args} should fail, got {code}: {out}")
        self.assertIn("Error:", err)
        return err

    # -- fixture builders ------------------------------------------------
    def add_customer(self, name="Dana Levi", **extra):
        args = ["add-customer", "--name", name]
        for key, value in extra.items():
            args += [f"--{key.replace('_', '-')}", str(value)]
        self.ok(*args)
        with Store(self.db) as store:
            return max(services.list_customers(store), key=lambda r: r["id"])["id"]

    def add_vehicle(self, customer_id, plate="12-345-67", **extra):
        args = ["add-vehicle", "--customer-id", str(customer_id),
                "--plate", plate]
        for key, value in extra.items():
            args += [f"--{key.replace('_', '-')}", str(value)]
        self.ok(*args)
        with Store(self.db) as store:
            return max(services.list_vehicles(store), key=lambda r: r["id"])["id"]

    def add_work_order(self, vehicle_id, complaint="Brakes squeak"):
        self.ok("add-work-order", "--vehicle-id", str(vehicle_id),
                "--complaint", complaint)
        with Store(self.db) as store:
            return max(services.list_work_orders(store), key=lambda r: r["id"])["id"]

    def ready_work_order(self, unit_price="100.00"):
        """Customer+vehicle+work order with one labor line, status ready."""
        customer_id = self.add_customer()
        vehicle_id = self.add_vehicle(customer_id)
        wo_id = self.add_work_order(vehicle_id)
        self.ok("add-line", str(wo_id), "--kind", "labor",
                "--description", "Brake service", "--qty", "1",
                "--unit-price", unit_price)
        for status in ("approved", "in_progress", "quality_check", "ready"):
            self.ok("wo-status", str(wo_id), status)
        return customer_id, vehicle_id, wo_id


class TestCliHelpAndBasics(CliTestCase):
    def test_version(self):
        self.assertEqual(garagedesk.__version__, "1.0.0")

    def test_top_level_help_lists_subcommands(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        for name in ("dashboard", "serve", "add-customer", "reports"):
            self.assertIn(name, out.getvalue())

    def test_help_for_every_subcommand(self):
        for name in ALL_SUBCOMMANDS:
            with self.subTest(subcommand=name):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    with self.assertRaises(SystemExit) as ctx:
                        cli.main(["--db", self.db, name, "--help"])
                self.assertEqual(ctx.exception.code, 0)
                self.assertIn("usage:", out.getvalue())

    def test_unknown_command_exits_2(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["--db", self.db, "frobnicate"])
        self.assertEqual(ctx.exception.code, 2)

    def test_missing_required_argument_exits_2(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["--db", self.db, "add-customer"])
        self.assertEqual(ctx.exception.code, 2)

    def test_init_and_settings(self):
        out = self.ok("init")
        self.assertIn("Initialized", out)
        out = self.ok("settings")
        self.assertIn("business_name", out)
        self.assertIn("tax_rate_bps = 1800", out)

    def test_set_setting_round_trip(self):
        self.ok("set-setting", "business_name", "Sunrise Auto Care")
        self.assertIn("Sunrise Auto Care", self.ok("settings"))

    def test_set_setting_invalid_value_errors(self):
        self.fails("set-setting", "tax_rate_bps", "99999")
        self.fails("set-setting", "no_such_key", "1")

    def test_error_goes_to_stderr_with_exit_1(self):
        code, out, err = self.run_cli("charge", "9999")
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)
        self.assertNotIn("Error:", out)

    def test_module_entry_point_subprocess(self):
        src = Path(__file__).resolve().parents[1] / "src"
        env = dict(os.environ, PYTHONPATH=str(src))
        proc = subprocess.run(
            [sys.executable, "-m", "garagedesk", "--db", self.db, "init"],
            capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Initialized", proc.stdout)


class TestCliDemoAndDashboard(CliTestCase):
    def test_demo_loads_fictional_data(self):
        self.ok("demo")
        with Store(self.db) as store:
            self.assertEqual(len(services.list_customers(store)), 3)
            self.assertEqual(len(services.list_vehicles(store)), 4)
        self.assertIn("full_name", self.ok("customers"))

    def test_demo_twice_conflicts(self):
        self.ok("demo")
        self.fails("demo")

    def test_dashboard_after_demo(self):
        self.ok("demo")
        out = self.ok("dashboard")
        self.assertTrue(out.strip())
        self.assertIn("customer", out.lower())

    def test_end_to_end_demo_dashboard_bill_pay(self):
        self.ok("demo")
        dashboard = self.ok("dashboard")
        self.assertIn("customer", dashboard.lower())
        with Store(self.db) as store:
            vehicle_id = services.list_vehicles(store)[0]["id"]
        wo_id = self.add_work_order(vehicle_id, "Annual inspection prep")
        self.ok("add-line", str(wo_id), "--kind", "labor",
                "--description", "Inspection labor", "--qty", "2",
                "--unit-price", "100.00")
        for status in ("approved", "in_progress", "quality_check", "ready"):
            self.ok("wo-status", str(wo_id), status)
        due = (date.today() + timedelta(days=14)).isoformat()
        bill_out = self.ok("bill", str(wo_id), "--due-date", due)
        # 2 x 100.00 = 200.00 + 18% tax = 236.00
        self.assertIn("236.00", bill_out)
        with Store(self.db) as store:
            charge = [c for c in services.list_charges(store)
                      if c.get("work_order_id") == wo_id][0]
        pay_out = self.ok("pay", str(charge["id"]), "--amount", "100.00",
                          "--method", "card", "--reference", "TXN-1")
        self.assertIn("136.00", pay_out)  # remaining balance
        self.ok("pay", str(charge["id"]), "--amount", "136.00")
        charge_out = self.ok("charge", str(charge["id"]))
        self.assertIn("paid", charge_out)
        self.assertIn("0.00", charge_out)


class TestCliEntities(CliTestCase):
    def test_add_and_list_customer(self):
        self.ok("add-customer", "--name", "Noa Cohen", "--kind", "business",
                "--email", "noa@example.com", "--phone", "050-1234567")
        out = self.ok("customers")
        self.assertIn("Noa Cohen", out)
        self.assertIn("business", out)
        self.assertIn("Noa Cohen", self.ok("customers", "--kind", "business"))
        self.assertNotIn("Noa Cohen", self.ok("customers", "--kind", "fleet"))

    def test_add_customer_invalid_kind(self):
        self.fails("add-customer", "--name", "X Y", "--kind", "alien")

    def test_add_vehicle_plate_normalized_and_duplicate_rejected(self):
        customer_id = self.add_customer()
        self.ok("add-vehicle", "--customer-id", str(customer_id),
                "--plate", "ab 123", "--make", "Toyota", "--model", "Corolla",
                "--year", "2020", "--odometer-km", "80000")
        out = self.ok("vehicles")
        self.assertIn("AB123", out)
        self.assertIn("Toyota", out)
        self.fails("add-vehicle", "--customer-id", str(customer_id),
                   "--plate", "AB123")

    def test_add_vehicle_unknown_customer(self):
        self.fails("add-vehicle", "--customer-id", "999", "--plate", "ZZ-1")

    def test_mechanic_default_rate_and_bay(self):
        self.ok("add-mechanic", "--name", "Omar Haddad", "--role", "senior")
        out = self.ok("mechanics")
        self.assertIn("Omar Haddad", out)
        self.assertIn("250.00", out)  # settings labor rate
        self.ok("add-bay", "--name", "Lift 1", "--kind", "lift")
        self.assertIn("Lift 1", self.ok("bays"))
        self.fails("add-bay", "--name", "Lift 1", "--kind", "pit")

    def test_part_and_low_stock_filter(self):
        self.ok("add-part", "--sku", "BRK-001", "--name", "Brake pads",
                "--unit-cost", "40.00", "--unit-price", "65.50",
                "--stock-qty", "3", "--reorder-level", "5")
        self.ok("add-part", "--sku", "OIL-5W30", "--name", "Engine oil",
                "--unit-price", "30.00", "--stock-qty", "50",
                "--reorder-level", "5")
        out = self.ok("parts")
        self.assertIn("65.50", out)
        low = self.ok("parts", "--low-stock-only")
        self.assertIn("BRK-001", low)
        self.assertNotIn("OIL-5W30", low)

    def test_adjust_stock_and_negative_guard(self):
        self.ok("add-part", "--sku", "FLT-1", "--name", "Oil filter",
                "--stock-qty", "10")
        with Store(self.db) as store:
            part_id = services.list_parts(store)[0]["id"]
        self.ok("adjust-stock", str(part_id), "-4", "--reason", "used")
        self.assertIn("6", self.ok("parts"))
        self.fails("adjust-stock", str(part_id), "-99", "--reason", "oops")


class TestCliAppointments(CliTestCase):
    def setUp(self):
        super().setUp()
        customer_id = self.add_customer()
        self.vehicle_id = self.add_vehicle(customer_id)
        self.ok("add-bay", "--name", "Lift 1")
        with Store(self.db) as store:
            self.bay_id = services.list_bays(store)[0]["id"]

    def book(self, starts, ends, expect_ok=True):
        args = ("add-appointment", "--vehicle-id", str(self.vehicle_id),
                "--starts-at", starts, "--ends-at", ends,
                "--bay-id", str(self.bay_id), "--service-kind", "oil")
        return self.ok(*args) if expect_ok else self.fails(*args)

    def test_book_list_and_status(self):
        self.book("2030-01-05 09:00", "2030-01-05 10:00")
        out = self.ok("appointments", "--on-date", "2030-01-05")
        self.assertIn("oil", out)
        self.assertIn("booked", out)
        with Store(self.db) as store:
            appt_id = services.list_appointments(store)[0]["id"]
        self.ok("appointment-status", str(appt_id), "checked_in")
        self.ok("appointment-status", str(appt_id), "completed")
        self.fails("appointment-status", str(appt_id), "booked")

    def test_overlap_conflicts_but_back_to_back_ok(self):
        self.book("2030-01-05 09:00", "2030-01-05 10:00")
        self.book("2030-01-05 09:30", "2030-01-05 10:30", expect_ok=False)
        self.book("2030-01-05 10:00", "2030-01-05 11:00")  # back-to-back


class TestCliWorkOrders(CliTestCase):
    def test_create_list_show_assign(self):
        customer_id = self.add_customer()
        vehicle_id = self.add_vehicle(customer_id)
        self.ok("add-mechanic", "--name", "Omar Haddad")
        self.ok("add-bay", "--name", "Lift 1")
        with Store(self.db) as store:
            mechanic_id = services.list_mechanics(store)[0]["id"]
            bay_id = services.list_bays(store)[0]["id"]
        wo_id = self.add_work_order(vehicle_id)
        self.assertIn("open", self.ok("work-orders"))
        self.assertIn("Brakes squeak", self.ok("work-order", str(wo_id)))
        self.ok("assign", str(wo_id), "--mechanic-id", str(mechanic_id),
                "--bay-id", str(bay_id))
        self.assertIn(str(wo_id),
                      self.ok("work-orders", "--mechanic-id", str(mechanic_id)))

    def test_invalid_status_transition(self):
        customer_id = self.add_customer()
        vehicle_id = self.add_vehicle(customer_id)
        wo_id = self.add_work_order(vehicle_id)
        self.fails("wo-status", str(wo_id), "ready")       # open -> ready
        self.fails("wo-status", str(wo_id), "delivered")   # open -> delivered
        self.ok("wo-status", str(wo_id), "diagnosing")

    def test_labor_and_part_lines_consume_and_restore_stock(self):
        customer_id = self.add_customer()
        vehicle_id = self.add_vehicle(customer_id)
        wo_id = self.add_work_order(vehicle_id)
        self.ok("add-part", "--sku", "BRK-001", "--name", "Brake pads",
                "--unit-price", "65.00", "--stock-qty", "5")
        with Store(self.db) as store:
            part_id = services.list_parts(store)[0]["id"]
        self.ok("add-line", str(wo_id), "--kind", "labor",
                "--description", "Labor", "--qty", "1.5")
        self.ok("add-line", str(wo_id), "--kind", "part",
                "--description", "Brake pads", "--qty", "2",
                "--part-id", str(part_id))
        lines = self.ok("lines", str(wo_id))
        self.assertIn("375.00", lines)   # 1.5 h x 250.00 default rate
        self.assertIn("130.00", lines)   # 2 x 65.00
        with Store(self.db) as store:
            self.assertEqual(services.get_part(store, part_id)["stock_qty"], 3)
            part_line = [ln for ln in services.list_work_order_lines(store, wo_id)
                         if ln["kind"] == "part"][0]
        self.ok("remove-line", str(part_line["id"]))
        with Store(self.db) as store:
            self.assertEqual(services.get_part(store, part_id)["stock_qty"], 5)

    def test_line_on_delivered_work_order_rejected(self):
        _, _, wo_id = self.ready_work_order()
        self.ok("wo-status", str(wo_id), "delivered",
                "--odometer-out-km", "1000")
        self.fails("add-line", str(wo_id), "--kind", "labor",
                   "--description", "Late work")

    def test_estimate_flow_and_approve_copies_lines(self):
        customer_id = self.add_customer()
        vehicle_id = self.add_vehicle(customer_id)
        wo_id = self.add_work_order(vehicle_id)
        self.ok("add-estimate", str(wo_id), "--discount-bps", "1000")
        with Store(self.db) as store:
            estimate_id = services.list_estimates(store)[0]["id"]
        self.ok("estimate-line", str(estimate_id), "--kind", "labor",
                "--description", "Labor", "--qty", "2",
                "--unit-price", "100.00")
        shown = self.ok("estimate", str(estimate_id))
        self.assertIn("200.00", shown)               # subtotal
        self.assertIn(str(estimate_id), self.ok("estimates"))
        self.ok("estimate-status", str(estimate_id), "sent")
        self.ok("approve-estimate", str(estimate_id))
        with Store(self.db) as store:
            self.assertEqual(
                services.get_work_order(store, wo_id)["status"], "approved")
            self.assertEqual(
                len(services.list_work_order_lines(store, wo_id)), 1)

    def test_estimate_invalid_transition(self):
        customer_id = self.add_customer()
        vehicle_id = self.add_vehicle(customer_id)
        wo_id = self.add_work_order(vehicle_id)
        self.ok("add-estimate", str(wo_id))
        with Store(self.db) as store:
            estimate_id = services.list_estimates(store)[0]["id"]
        self.fails("estimate-status", str(estimate_id), "expired")  # draft


class TestCliBilling(CliTestCase):
    def test_bill_requires_ready_and_lines(self):
        customer_id = self.add_customer()
        vehicle_id = self.add_vehicle(customer_id)
        wo_id = self.add_work_order(vehicle_id)
        due = (date.today() + timedelta(days=7)).isoformat()
        self.fails("bill", str(wo_id), "--due-date", due)  # still open

    def test_bill_tax_and_double_bill_rejected(self):
        _, _, wo_id = self.ready_work_order("100.00")
        due = (date.today() + timedelta(days=7)).isoformat()
        out = self.ok("bill", str(wo_id), "--due-date", due)
        self.assertIn("118.00", out)  # 100 + 18% tax
        self.fails("bill", str(wo_id), "--due-date", due)

    def test_pay_partial_full_and_overpay(self):
        _, _, wo_id = self.ready_work_order("100.00")
        due = (date.today() + timedelta(days=7)).isoformat()
        self.ok("bill", str(wo_id), "--due-date", due)
        with Store(self.db) as store:
            charge_id = services.list_charges(store)[0]["id"]
        self.fails("pay", str(charge_id), "--amount", "999.00")  # overpay
        out = self.ok("pay", str(charge_id), "--amount", "18.00",
                      "--method", "transfer", "--reference", "REF-9")
        self.assertIn("100.00", out)  # balance after partial payment
        self.assertIn("partial", self.ok("charges"))
        self.ok("pay", str(charge_id), "--amount", "100.00")
        self.assertIn("paid", self.ok("charge", str(charge_id)))
        payments = self.ok("payments", "--charge-id", str(charge_id))
        self.assertIn("REF-9", payments)

    def test_manual_charge_no_tax_and_void(self):
        customer_id = self.add_customer()
        due = (date.today() + timedelta(days=7)).isoformat()
        out = self.ok("add-charge", "--customer-id", str(customer_id),
                      "--kind", "service", "--description", "Wash",
                      "--amount", "50.00", "--due-date", due, "--no-tax")
        self.assertIn("50.00", out)
        with Store(self.db) as store:
            charge_id = services.list_charges(store)[0]["id"]
        self.ok("void-charge", str(charge_id))
        self.assertIn("void", self.ok("charge", str(charge_id)))
        self.fails("pay", str(charge_id), "--amount", "1.00")

    def test_void_charge_with_payment_rejected_and_void_payment(self):
        customer_id = self.add_customer()
        due = (date.today() + timedelta(days=7)).isoformat()
        self.ok("add-charge", "--customer-id", str(customer_id),
                "--kind", "other", "--description", "Fee", "--amount",
                "50.00", "--due-date", due, "--no-tax")
        with Store(self.db) as store:
            charge_id = services.list_charges(store)[0]["id"]
        self.ok("pay", str(charge_id), "--amount", "50.00")
        self.fails("void-charge", str(charge_id))
        with Store(self.db) as store:
            payment_id = services.list_payments(store)[0]["id"]
        self.ok("void-payment", str(payment_id))
        out = self.ok("charge", str(charge_id))
        self.assertIn("50.00", out)  # balance restored
        self.assertIn("unpaid", out)


class TestCliWarrantyAndService(CliTestCase):
    def test_delivery_creates_warranty_and_claim(self):
        _, vehicle_id, wo_id = self.ready_work_order()
        self.ok("wo-status", str(wo_id), "delivered",
                "--odometer-out-km", "1000")
        out = self.ok("warranties", "--vehicle-id", str(vehicle_id))
        self.assertIn("active", out)
        with Store(self.db) as store:
            warranty_id = services.list_warranties(store)[0]["id"]
        self.ok("claim-warranty", str(warranty_id),
                "--claim-notes", "Brake noise returned",
                "--odometer-km", "1500")
        self.assertIn("claimed", self.ok("warranties"))

    def test_expire_warranties(self):
        _, _, wo_id = self.ready_work_order()
        self.ok("wo-status", str(wo_id), "delivered",
                "--odometer-out-km", "1000")
        future = (date.today() + timedelta(days=365)).isoformat()
        out = self.ok("expire-warranties", "--on-date", future)
        self.assertIn("1", out)
        self.assertIn("expired", self.ok("warranties"))

    def test_record_service_and_due(self):
        customer_id = self.add_customer()
        vehicle_id = self.add_vehicle(customer_id, odometer_km=50000)
        performed = (date.today() - timedelta(days=180)).isoformat()
        next_due = (date.today() + timedelta(days=3)).isoformat()
        self.ok("record-service", "--vehicle-id", str(vehicle_id),
                "--service-kind", "oil", "--performed-on", performed,
                "--odometer-km", "50000", "--next-due-on", next_due,
                "--next-due-km", "55000")
        self.assertIn("oil", self.ok("service-records",
                                     "--vehicle-id", str(vehicle_id)))
        self.assertIn("oil", self.ok("service-due"))


class TestCliReportsAndCsv(CliTestCase):
    def test_all_reports_run(self):
        self.ok("demo")
        with Store(self.db) as store:
            customer_id = services.list_customers(store)[0]["id"]
            vehicle_id = services.list_vehicles(store)[0]["id"]
        start = (date.today() - timedelta(days=30)).isoformat()
        end = date.today().isoformat()
        cases = [
            ("reports", "pipeline"),
            ("reports", "workload"),
            ("reports", "bays", "--start-date", start, "--end-date", end),
            ("reports", "revenue", "--start-date", start, "--end-date", end),
            ("reports", "arrears"),
            ("reports", "parts"),
            ("reports", "statement", "--customer-id", str(customer_id)),
            ("reports", "vehicle-history", "--vehicle-id", str(vehicle_id)),
            ("reports", "warranty"),
        ]
        for args in cases:
            with self.subTest(report=args[1]):
                self.assertTrue(self.ok(*args).strip())

    def test_report_missing_id_argument_errors(self):
        self.ok("demo")
        self.fails("reports", "statement")
        self.fails("reports", "vehicle-history")

    def test_export_and_import_csv_file(self):
        self.add_customer("Export Me")
        csv_path = str(Path(self.tmp.name) / "customers.csv")
        self.ok("export-csv", "customers", "--output", csv_path)
        text = Path(csv_path).read_text(encoding="utf-8")
        self.assertIn("full_name", text)
        self.assertIn("Export Me", text)
        other_db = str(Path(self.tmp.name) / "other.db")
        self.ok("init", db=other_db)
        out = self.ok("import-csv", "customers", "--input", csv_path,
                      db=other_db)
        self.assertIn("Imported 1", out)
        self.assertIn("Export Me", self.ok("customers", db=other_db))

    def test_export_stdout_and_import_stdin(self):
        self.add_customer("Streamed Person")
        text = self.ok("export-csv", "customers")
        self.assertIn("Streamed Person", text)
        other_db = str(Path(self.tmp.name) / "stream.db")
        self.ok("init", db=other_db)
        self.ok("import-csv", "customers", db=other_db, stdin_text=text)
        self.assertIn("Streamed Person", self.ok("customers", db=other_db))

    def test_export_unknown_table_errors(self):
        self.fails("export-csv", "no_such_table")


# ---------------------------------------------------------------------------
# Web tests (real HTTP on an ephemeral port)
# ---------------------------------------------------------------------------

class WebTestCase(unittest.TestCase):
    TOKEN = "test-token-0123456789"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name) / "web.db")
        with Store(self.db) as store:
            services.load_demo(store)
        self.server = web.make_server(self.db, "127.0.0.1", 0, self.TOKEN)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.05},
                                       daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, body=None, headers=None, auth=True):
        hdrs = dict(headers or {})
        if auth:
            hdrs.setdefault("Authorization", f"Bearer {self.TOKEN}")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=hdrs)
            response = conn.getresponse()
            data = response.read().decode("utf-8", "replace")
            resp_headers = {k.lower(): v for k, v in response.getheaders()}
            return response.status, resp_headers, data
        finally:
            conn.close()

    def csrf(self):
        status, _, body = self.request("GET", "/customers")
        self.assertEqual(status, 200)
        match = re.search(r'name="csrf_token" value="([^"]+)"', body)
        self.assertIsNotNone(match, "CSRF field missing from form")
        return match.group(1)

    def post_form(self, path, fields, csrf=True, **kwargs):
        data = dict(fields)
        if csrf:
            data["csrf_token"] = self.csrf()
        return self.request(
            "POST", path, body=urlencode(data),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            **kwargs)


class TestWebAuth(WebTestCase):
    def test_unauthenticated_401_with_security_headers(self):
        status, headers, _ = self.request("GET", "/", auth=False)
        self.assertEqual(status, 401)
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["x-frame-options"], "DENY")
        self.assertEqual(headers["referrer-policy"], "no-referrer")
        self.assertEqual(headers["content-security-policy"],
                         "default-src 'self'")

    def test_wrong_token_401(self):
        status, _, _ = self.request("GET", "/?token=wrong", auth=False)
        self.assertEqual(status, 401)
        status, _, _ = self.request(
            "GET", "/", headers={"Authorization": "Bearer wrong"}, auth=False)
        self.assertEqual(status, 401)

    def test_query_token_sets_httponly_cookie_then_cookie_auth(self):
        status, headers, body = self.request(
            "GET", f"/?token={self.TOKEN}", auth=False)
        self.assertEqual(status, 200)
        cookie = headers["set-cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        pair = cookie.split(";", 1)[0]
        status, _, body = self.request("GET", "/customers", auth=False,
                                       headers={"Cookie": pair})
        self.assertEqual(status, 200)
        self.assertIn("Customers", body)

    def test_tampered_cookie_401(self):
        status, _, _ = self.request(
            "GET", "/", auth=False,
            headers={"Cookie": "garagedesk_token=forged"})
        self.assertEqual(status, 401)

    def test_bearer_auth(self):
        status, _, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("GarageDesk Pro", body)

    def test_bad_host_rejected_on_loopback(self):
        status, _, _ = self.request(
            "GET", "/", headers={"Host": "evil.example.com"})
        self.assertEqual(status, 403)
        status, _, _ = self.request(
            "GET", "/", headers={"Host": f"localhost:{self.port}"})
        self.assertEqual(status, 200)

    def test_token_from_env_and_generated(self):
        with mock.patch.dict(os.environ, {"GARAGEDESK_TOKEN": "env-token-0123456789"}):
            server = web.make_server(self.db, "127.0.0.1", 0, None)
            try:
                self.assertEqual(server.garagedesk_token, "env-token-0123456789")
            finally:
                server.server_close()
        with mock.patch.dict(os.environ, {}, clear=True):
            server = web.make_server(self.db, "127.0.0.1", 0, None)
            try:
                self.assertTrue(len(server.garagedesk_token) >= 20)
            finally:
                server.server_close()


class TestWebPages(WebTestCase):
    def test_all_pages_render(self):
        for path in ("/", "/customers", "/vehicles", "/work-orders",
                     "/appointments", "/parts", "/charges", "/service-due"):
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assertIn("GarageDesk Pro", body)
                self.assertEqual(headers["content-security-policy"],
                                 "default-src 'self'")

    def test_unknown_page_404(self):
        status, _, _ = self.request("GET", "/no-such-page")
        self.assertEqual(status, 404)

    def test_head_request(self):
        status, headers, body = self.request("HEAD", "/customers")
        self.assertEqual(status, 200)
        self.assertEqual(body, "")
        self.assertGreater(int(headers["content-length"]), 0)

    def test_method_not_allowed(self):
        status, headers, _ = self.request("PUT", "/customers", body="x=1")
        self.assertEqual(status, 405)
        self.assertIn("POST", headers["allow"])

    def test_html_escaping(self):
        status, _, _ = self.post_form(
            "/customers", {"full_name": "<script>alert(1)</script>",
                           "kind": "private"})
        self.assertEqual(status, 303)
        status, _, body = self.request("GET", "/customers")
        self.assertEqual(status, 200)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)
        self.assertNotIn("<script>alert(1)</script>", body)


class TestWebPosts(WebTestCase):
    def test_post_without_csrf_rejected(self):
        status, _, _ = self.post_form(
            "/customers", {"full_name": "No Csrf"}, csrf=False)
        self.assertEqual(status, 403)
        with Store(self.db) as store:
            names = [c["full_name"] for c in services.list_customers(store)]
        self.assertNotIn("No Csrf", names)

    def test_post_wrong_csrf_rejected(self):
        status, _, _ = self.request(
            "POST", "/customers",
            body=urlencode({"full_name": "Bad Csrf", "csrf_token": "nope"}),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 403)

    def test_add_customer_post(self):
        status, headers, _ = self.post_form(
            "/customers", {"full_name": "Web Customer", "kind": "fleet",
                           "email": "web@example.com"})
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/customers")
        _, _, body = self.request("GET", "/customers")
        self.assertIn("Web Customer", body)

    def test_add_customer_validation_error_400(self):
        status, _, body = self.post_form("/customers", {"full_name": ""})
        self.assertEqual(status, 400)
        self.assertIn("Error", body)

    def test_add_vehicle_post(self):
        with Store(self.db) as store:
            customer_id = services.list_customers(store)[0]["id"]
        status, headers, _ = self.post_form(
            "/vehicles", {"customer_id": str(customer_id),
                          "plate": "99-888-77", "make": "Kia",
                          "model": "Rio", "year": "2021",
                          "odometer_km": "30000"})
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/vehicles")
        _, _, body = self.request("GET", "/vehicles")
        self.assertIn("99-888-77", body)

    def test_create_and_advance_work_order_post(self):
        with Store(self.db) as store:
            vehicle_id = services.list_vehicles(store)[0]["id"]
        status, _, _ = self.post_form(
            "/work-orders", {"vehicle_id": str(vehicle_id),
                             "complaint": "Web complaint"})
        self.assertEqual(status, 303)
        with Store(self.db) as store:
            wo = [w for w in services.list_work_orders(store)
                  if w.get("complaint") == "Web complaint"][0]
        status, _, _ = self.post_form(
            "/work-orders/status",
            {"work_order_id": str(wo["id"]), "status": "diagnosing"})
        self.assertEqual(status, 303)
        with Store(self.db) as store:
            self.assertEqual(services.get_work_order(store, wo["id"])["status"],
                             "diagnosing")
        # Invalid jump diagnosing -> delivered is a conflict.
        status, _, _ = self.post_form(
            "/work-orders/status",
            {"work_order_id": str(wo["id"]), "status": "delivered"})
        self.assertEqual(status, 409)

    def test_record_payment_post(self):
        with Store(self.db) as store:
            open_charges = [c for c in services.list_charges(store)
                            if c["status"] in ("unpaid", "partial")]
            self.assertTrue(open_charges, "demo should have an open charge")
            charge = services.get_charge(store, open_charges[0]["id"])
        status, headers, _ = self.post_form(
            "/payments", {"charge_id": str(charge["id"]),
                          "amount": format_money(charge["balance_cents"]),
                          "payment_date": date.today().isoformat(),
                          "method": "card", "reference": "WEB-1"})
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/charges")
        with Store(self.db) as store:
            after = services.get_charge(store, charge["id"])
        self.assertEqual(after["status"], "paid")
        self.assertEqual(after["balance_cents"], 0)

    def test_overpayment_post_rejected(self):
        with Store(self.db) as store:
            charge = [c for c in services.list_charges(store)
                      if c["status"] in ("unpaid", "partial")][0]
        status, _, _ = self.post_form(
            "/payments", {"charge_id": str(charge["id"]),
                          "amount": "999999.00", "method": "cash"})
        self.assertIn(status, (400, 409))

    def test_post_unknown_path_404(self):
        status, _, _ = self.post_form("/nope", {"x": "1"})
        self.assertEqual(status, 404)

    def test_body_too_large_413(self):
        status, _, _ = self.request(
            "POST", "/customers", body="x=" + "a" * (70 * 1024),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 413)


if __name__ == "__main__":
    unittest.main()
