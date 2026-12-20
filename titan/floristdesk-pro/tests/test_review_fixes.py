"""Regression tests for the independent-review findings.

Each test names the finding it pins down: invoice-from-order
double-counting, payments on dead quotes, subscription isolation
and monthly drift, import validation, credit bypasses, invisible
cancellation fees, driver overlap capacity, future-dated batches,
localhost-only dashboard, refund paths, and the confirmed minors.
"""

import http.client
import io
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta

from helpers import make_arrangement, make_customer, make_service
from floristdesk.cli import main
from floristdesk.errors import ConflictError, FloristError, ValidationError
from floristdesk.io_csv import (export_csv, export_snapshot, import_csv,
                                import_snapshot)
from floristdesk.store import Store
from floristdesk.web import make_server, validate_host

TODAY = date.today()


def corporate(service, credit=100000, name="Hotel"):
    return service.add_customer(name, kind="corporate",
                                credit_limit_cents=credit)


class InvoiceFromOrderTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_invoice_from_order_no_credit_double_count(self):
        corp = corporate(self.s, credit=100000)
        arr = self.s.add_arrangement("Bouquet", price_cents=60000)
        order = self.s.create_order(
            corp["id"], [{"arrangement_id": arr["id"], "qty": 1}],
            scheduled_at="2027-01-15 10:00")
        self.s.transition_order(order["id"], "confirmed")
        self.assertEqual(self.s.customer_outstanding_cents(corp["id"]),
                         60000)
        # Previously refused: outstanding 60000 + invoice 60000 > limit.
        invoice = self.s.create_invoice(corp["id"], order_id=order["id"])
        self.assertEqual(invoice["balance_cents"], 60000)
        self.assertEqual(self.s.customer_outstanding_cents(corp["id"]),
                         60000)

    def test_fully_paid_order_invoices_as_paid(self):
        corp = corporate(self.s, credit=1000000)
        arr = self.s.add_arrangement("Bouquet", price_cents=60000)
        order = self.s.create_order(
            corp["id"], [{"arrangement_id": arr["id"], "qty": 1}],
            scheduled_at="2027-01-15 10:00")
        self.s.transition_order(order["id"], "confirmed")
        self.s.record_payment("order", order["id"], 60000)
        invoice = self.s.create_invoice(corp["id"], order_id=order["id"])
        self.assertEqual(invoice["status"], "paid")
        self.assertEqual(invoice["paid_cents"], 60000)
        self.assertEqual(invoice["balance_cents"], 0)
        self.assertEqual(self.s.customer_outstanding_cents(corp["id"]), 0)
        self.assertEqual(self.s.arrears(), [])
        # The ledger lists the payment once, not once per document.
        self.assertEqual(len(self.s.list_payments()), 1)

    def test_partially_paid_order_invoice_balance(self):
        corp = corporate(self.s, credit=100000)
        arr = self.s.add_arrangement("Bouquet", price_cents=60000)
        order = self.s.create_order(
            corp["id"], [{"arrangement_id": arr["id"], "qty": 1}],
            scheduled_at="2027-01-15 10:00")
        self.s.transition_order(order["id"], "confirmed")
        self.s.record_payment("order", order["id"], 20000)
        invoice = self.s.create_invoice(corp["id"], order_id=order["id"])
        self.assertEqual(invoice["balance_cents"], 40000)
        self.assertEqual(self.s.customer_outstanding_cents(corp["id"]),
                         40000)
        arrears = self.s.arrears()
        self.assertEqual([(a["kind"], a["balance_cents"]) for a in arrears],
                         [("invoice", 40000)])

    def test_payment_after_invoicing_goes_to_invoice(self):
        corp = corporate(self.s)
        arr = self.s.add_arrangement("Bouquet", price_cents=60000)
        order = self.s.create_order(
            corp["id"], [{"arrangement_id": arr["id"], "qty": 1}],
            scheduled_at="2027-01-15 10:00")
        self.s.transition_order(order["id"], "confirmed")
        invoice = self.s.create_invoice(corp["id"], order_id=order["id"])
        with self.assertRaises(ConflictError):
            self.s.record_payment("order", order["id"], 1000)
        self.s.record_payment("invoice", invoice["id"], 60000)
        self.assertEqual(self.s.get_invoice(invoice["id"])["status"],
                         "paid")
        self.assertEqual(self.s.customer_outstanding_cents(corp["id"]), 0)


class DeadQuotePaymentTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = make_customer(self.s)
        self.arr = self.s.add_arrangement("Bouquet", price_cents=100000)

    def make_quote(self, **kwargs):
        kwargs.setdefault("event_at", "2027-06-01 18:00")
        return self.s.create_quote(
            self.customer["id"],
            [{"arrangement_id": self.arr["id"], "qty": 1}], **kwargs)

    def test_payment_on_converted_quote_rejected(self):
        quote = self.make_quote()
        self.s.record_payment("quote", quote["id"], 30000, kind="deposit")
        self.s.transition_quote(quote["id"], "accepted")
        order = self.s.convert_quote_to_order(quote["id"],
                                              fulfillment="pickup")
        with self.assertRaises(ConflictError):
            self.s.record_payment("quote", quote["id"], 70000,
                                  kind="deposit")
        self.assertEqual(self.s.get_order(order["id"])["paid_cents"], 30000)

    def test_payment_on_cancelled_and_expired_quote_rejected(self):
        quote = self.make_quote()
        self.s.transition_quote(quote["id"], "cancelled")
        with self.assertRaises(ConflictError):
            self.s.record_payment("quote", quote["id"], 50000,
                                  kind="deposit")
        quote2 = self.make_quote()
        self.s.transition_quote(quote2["id"], "expired")
        with self.assertRaises(ConflictError):
            self.s.record_payment("quote", quote2["id"], 50000,
                                  kind="deposit")

    def test_refund_on_cancelled_quote_still_possible(self):
        quote = self.make_quote()
        self.s.record_payment("quote", quote["id"], 30000, kind="deposit")
        self.s.transition_quote(quote["id"], "cancelled")
        self.s.record_payment("quote", quote["id"], 30000, kind="refund")
        self.assertEqual(self.s.get_quote(quote["id"])["paid_cents"], 0)


class SubscriptionFixTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = make_customer(self.s)

    def test_monthly_anchor_day_preserved(self):
        arr = self.s.add_arrangement("Bouquet", price_cents=10000)
        sub = self.s.add_subscription(
            self.customer["id"], arr["id"], frequency="monthly",
            start_on="2027-01-31", fulfillment="pickup")
        for until in ("2027-01-31", "2027-02-28", "2027-03-31",
                      "2027-04-30"):
            self.s.generate_subscription_orders(until=until)
        dates = [o["scheduled_at"][:10] for o in self.s.list_orders()]
        self.assertEqual(dates, ["2027-01-31", "2027-02-28",
                                 "2027-03-31", "2027-04-30"])
        self.assertEqual(self.s.get_subscription(sub["id"])["next_due_on"],
                         "2027-05-31")

    def test_one_bad_subscription_does_not_block_others(self):
        cheap = self.s.add_arrangement("Cheap", price_cents=5000)
        good = self.s.add_arrangement("Good", price_cents=50000)
        zone = self.s.add_delivery_zone("Z", fee_cents=1000,
                                        min_order_cents=9900)
        bad = self.s.add_subscription(
            self.customer["id"], cheap["id"], frequency="weekly",
            start_on="2027-01-01", fulfillment="delivery",
            delivery_zone_id=zone["id"], recipient_address="1 St")
        ok = self.s.add_subscription(
            self.customer["id"], good["id"], frequency="weekly",
            start_on="2027-01-01", fulfillment="pickup")
        result = self.s.generate_subscription_orders(until="2027-01-01")
        self.assertEqual(result["created"], 1)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["failures"][0]["subscription_id"],
                         bad["id"])
        self.assertEqual(len(self.s.list_orders()), 1)
        self.assertEqual(self.s.get_subscription(ok["id"])["next_due_on"],
                         "2027-01-08")
        # The bad one stays due (visible, retryable) but a re-run
        # neither duplicates the good order nor loops.
        again = self.s.generate_subscription_orders(until="2027-01-01")
        self.assertEqual(again["created"], 0)
        self.assertEqual(again["failed"], 1)
        self.assertEqual(len(self.s.list_orders()), 1)


class ImportValidationTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_csv_bogus_enum_and_ranges_rejected_atomically(self):
        with self.assertRaises(ValidationError):
            import_csv(self.s.store, "customers",
                       "id,name,kind,discount_percent,"
                       "credit_limit_cents,active\n"
                       "1,Bad,bogus_kind,500,-99999,7\n")
        self.assertEqual(self.s.list_customers(), [])

    def test_csv_negative_and_garbage_batch_rejected(self):
        self.s.add_variety("Rose", color="red")
        with self.assertRaises(ValidationError):
            import_csv(
                self.s.store, "flower_batches",
                "id,variety_id,qty_received,qty_remaining,received_on,"
                "shelf_life_days,expires_on,unit_cost_cents\n"
                "1,1,10,-50,not-a-date,-3,garbage,-100\n")
        self.assertEqual(self.s.list_batches(include_empty=True), [])

    def test_csv_extra_fields_rejected(self):
        with self.assertRaises(ValidationError):
            import_csv(self.s.store, "customers",
                       "name,kind\nAlice,retail,EXTRA\n")
        self.assertEqual(self.s.list_customers(), [])

    def test_csv_huge_int_clean_error(self):
        with self.assertRaises(ValidationError):
            import_csv(self.s.store, "customers",
                       "id,name\n99999999999999999999999,Alice\n")

    def test_snapshot_empty_tables_rejected_data_kept(self):
        self.s.add_customer("KeepMe")
        with self.assertRaises(ValidationError):
            import_snapshot(self.s.store, {
                "format": "floristdesk-pro-snapshot", "version": 1,
                "tables": {}})
        self.assertEqual([c["name"] for c in self.s.list_customers()],
                         ["KeepMe"])

    def test_snapshot_missing_table_rejected(self):
        self.s.add_customer("KeepMe")
        payload = export_snapshot(self.s.store)
        del payload["tables"]["customers"]
        with self.assertRaises(ValidationError):
            import_snapshot(self.s.store, payload)
        self.assertEqual(len(self.s.list_customers()), 1)

    def test_snapshot_bool_version_and_bogus_values_rejected(self):
        self.s.add_customer("KeepMe")
        payload = export_snapshot(self.s.store)
        payload["version"] = True
        with self.assertRaises(ValidationError):
            import_snapshot(self.s.store, payload)
        payload = export_snapshot(self.s.store)
        payload["tables"]["customers"] = [{
            "id": 1, "name": "X", "kind": "bogus",
            "discount_percent": 500, "credit_limit_cents": -5}]
        with self.assertRaises(ValidationError):
            import_snapshot(self.s.store, payload)
        self.assertEqual([c["name"] for c in self.s.list_customers()],
                         ["KeepMe"])

    def test_snapshot_huge_int_clean_error(self):
        payload = export_snapshot(self.s.store)
        payload["tables"]["customers"] = [{
            "id": 99999999999999999999999, "name": "Y"}]
        with self.assertRaises(ValidationError):
            import_snapshot(self.s.store, payload)

    def test_export_escapes_formula_injection(self):
        self.s.add_customer("=2+5+cmd")
        self.s.add_customer("@SUM(A1:A9)")
        text = export_csv(self.s.store, "customers")
        self.assertIn("'=2+5+cmd", text)
        self.assertIn("'@SUM(A1:A9)", text)
        self.assertNotIn(",=2+5", text)


class CreditAndArrearsTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.arr = self.s.add_arrangement("Bouquet", price_cents=60000)

    def test_corporate_order_confirmation_credit_checked(self):
        corp = corporate(self.s, credit=10000)
        order = self.s.create_order(
            corp["id"], [{"arrangement_id": self.arr["id"], "qty": 10}],
            scheduled_at="2027-01-15 10:00")
        with self.assertRaises(ConflictError):
            self.s.transition_order(order["id"], "confirmed")
        self.assertEqual(self.s.get_order(order["id"])["status"], "draft")
        # Fully prepaid confirms even over the limit (no credit used).
        self.s.record_payment("order", order["id"], 600000)
        confirmed = self.s.transition_order(order["id"], "confirmed")
        self.assertEqual(confirmed["status"], "confirmed")

    def test_cash_only_corporate_order_needs_prepayment(self):
        corp = corporate(self.s, credit=0)
        order = self.s.create_order(
            corp["id"], [{"arrangement_id": self.arr["id"], "qty": 1}],
            scheduled_at="2027-01-15 10:00")
        with self.assertRaises(ConflictError):
            self.s.transition_order(order["id"], "confirmed")

    def test_unpaid_corporate_sale_credit_checked_and_in_arrears(self):
        corp = corporate(self.s, credit=10000)
        with self.assertRaises(ConflictError):
            self.s.create_sale(
                [{"arrangement_id": self.arr["id"], "qty": 5}],
                customer_id=corp["id"], consume_stock=False)
        self.assertEqual(self.s.list_sales(), [])
        # Within the limit: unpaid sale is outstanding + arrears.
        corp2 = corporate(self.s, credit=100000, name="Hotel B")
        sale = self.s.create_sale(
            [{"arrangement_id": self.arr["id"], "qty": 1}],
            customer_id=corp2["id"], consume_stock=False)
        self.assertEqual(self.s.customer_outstanding_cents(corp2["id"]),
                         60000)
        rows = [a for a in self.s.arrears() if a["kind"] == "sale"]
        self.assertEqual([(r["sale_id"], r["balance_cents"]) for r in rows],
                         [(sale["id"], 60000)])
        self.s.record_payment("sale", sale["id"], 60000)
        self.assertEqual(self.s.customer_outstanding_cents(corp2["id"]), 0)
        self.assertEqual(self.s.arrears(), [])

    def test_cancellation_fee_in_outstanding_and_arrears(self):
        customer = make_customer(self.s)
        arr = self.s.add_arrangement("Wedding", price_cents=100000)
        order = self.s.create_order(
            customer["id"], [{"arrangement_id": arr["id"], "qty": 1}],
            scheduled_at="2027-01-15 10:00")
        self.s.transition_order(order["id"], "confirmed",
                                at="2027-01-01 10:00")
        cancelled = self.s.cancel_order(order["id"],
                                        at="2027-01-14 11:00")
        self.assertEqual(cancelled["cancellation_fee_cents"], 100000)
        self.assertEqual(
            self.s.customer_outstanding_cents(customer["id"]), 100000)
        rows = [a for a in self.s.arrears(on="2027-01-20")
                if a["kind"] == "order"]
        self.assertEqual([(r["order_id"], r["balance_cents"])
                          for r in rows], [(order["id"], 100000)])
        self.s.record_payment("order", order["id"], 100000,
                              kind="cancellation_fee")
        self.assertEqual(
            self.s.customer_outstanding_cents(customer["id"]), 0)
        self.assertEqual(self.s.arrears(on="2027-01-20"), [])


class DriverCapacityTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = make_customer(self.s)
        self.arr = self.s.add_arrangement("Bouquet", price_cents=50000)
        self.zone = self.s.add_delivery_zone("Z")
        self.driver = self.s.add_staff(
            "Driver", role="driver", max_deliveries_per_slot=1)

    def delivery(self, slot_id, scheduled):
        return self.s.create_order(
            self.customer["id"],
            [{"arrangement_id": self.arr["id"], "qty": 1}],
            scheduled_at=scheduled, fulfillment="delivery",
            delivery_zone_id=self.zone["id"], delivery_slot_id=slot_id,
            recipient_address="1 St")

    def test_overlapping_slots_share_capacity(self):
        slot1 = self.s.add_delivery_slot("2027-01-15", "09:00", "12:00",
                                         capacity=10)
        slot2 = self.s.add_delivery_slot("2027-01-15", "10:00", "13:00",
                                         capacity=10)
        first = self.delivery(slot1["id"], "2027-01-15 10:00")
        self.s.assign_driver(first["id"], self.driver["id"])
        second = self.delivery(slot2["id"], "2027-01-15 10:30")
        with self.assertRaises(ConflictError):
            self.s.assign_driver(second["id"], self.driver["id"])

    def test_slot_and_no_slot_symmetric(self):
        slot = self.s.add_delivery_slot("2027-01-15", "09:00", "12:00",
                                        capacity=10)
        slotted = self.delivery(slot["id"], "2027-01-15 10:00")
        self.s.assign_driver(slotted["id"], self.driver["id"])
        unslotted = self.delivery(None, "2027-01-15 10:45")
        with self.assertRaises(ConflictError):
            self.s.assign_driver(unslotted["id"], self.driver["id"])
        # Reverse order in a fresh shop: no-slot first, then slotted.
        s2 = make_service()
        customer = make_customer(s2)
        arr = s2.add_arrangement("B", price_cents=50000)
        zone = s2.add_delivery_zone("Z")
        slot2 = s2.add_delivery_slot("2027-01-15", "09:00", "12:00",
                                     capacity=10)
        driver2 = s2.add_staff("D", role="driver",
                               max_deliveries_per_slot=1)

        def mk(slot_id, scheduled):
            return s2.create_order(
                customer["id"], [{"arrangement_id": arr["id"], "qty": 1}],
                scheduled_at=scheduled, fulfillment="delivery",
                delivery_zone_id=zone["id"], delivery_slot_id=slot_id,
                recipient_address="1 St")
        first = mk(None, "2027-01-15 10:00")
        s2.assign_driver(first["id"], driver2["id"])
        second = mk(slot2["id"], "2027-01-15 10:30")
        with self.assertRaises(ConflictError):
            s2.assign_driver(second["id"], driver2["id"])

    def test_non_overlapping_deliveries_allowed(self):
        first = self.delivery(None, "2027-01-15 10:00")
        self.s.assign_driver(first["id"], self.driver["id"])
        second = self.delivery(None, "2027-01-15 11:00")
        assigned = self.s.assign_driver(second["id"], self.driver["id"])
        self.assertEqual(assigned["driver_id"], self.driver["id"])


class FutureBatchTests(unittest.TestCase):
    def test_future_batch_not_usable_or_consumable(self):
        s = make_service()
        variety = s.add_variety("Rose", color="red",
                                default_shelf_life_days=7)
        s.receive_batch(variety["id"], 100, received_on="2027-02-01")
        self.assertEqual(s.usable_stems(variety["id"], on="2027-01-01"), 0)
        with self.assertRaises(ConflictError):
            s.consume_stems(variety["id"], 50, on="2027-01-01")
        self.assertEqual(s.usable_stems(variety["id"], on="2027-02-01"),
                         100)
        result = s.consume_stems(variety["id"], 50, on="2027-02-01")
        self.assertEqual(result["stock_stems"], 50)


class DashboardHostTests(unittest.TestCase):
    def test_non_loopback_host_rejected(self):
        for host in ("0.0.0.0", "192.168.1.50", "10.0.0.5", ""):
            with self.assertRaises(ValidationError, msg=host):
                validate_host(host)
        for host in ("127.0.0.1", "localhost", "::1"):
            self.assertEqual(validate_host(host), host)

    def test_non_ascii_token_is_clean_401(self):
        s = make_service()
        server = make_server(s, host="127.0.0.1", port=0,
                             token="test-token-123456")
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/?token=%C3%A9%C3%A9%C3%A9%C3%A9")
            self.assertEqual(conn.getresponse().status, 401)
            conn.request("GET", "/", headers={
                "Cookie": "floristdesk_token=\xc3\xa9\xc3\xa9\xc3\xa9"})
            self.assertEqual(conn.getresponse().status, 401)
            conn.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_bad_port_and_port_in_use_clean_errors(self):
        s = make_service()
        with self.assertRaises(ValidationError):
            make_server(s, host="127.0.0.1", port=99999,
                        token="test-token-123456")
        server = make_server(s, host="127.0.0.1", port=0,
                             token="test-token-123456")
        try:
            with self.assertRaises(FloristError):
                make_server(s, host="127.0.0.1",
                            port=server.server_address[1],
                            token="test-token-123456")
        finally:
            server.server_close()


class RefundPathTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_void_fully_paid_sale_requires_refund_first(self):
        sale = self.s.create_sale(
            [{"description": "Rose", "qty": 1, "unit_price_cents": 60000}],
            consume_stock=False, payment_cents=60000)
        with self.assertRaises(ConflictError):
            self.s.void_sale(sale["id"])
        self.s.record_payment("sale", sale["id"], 60000, kind="refund")
        voided = self.s.void_sale(sale["id"])
        self.assertEqual(voided["status"], "void")
        self.assertEqual(voided["paid_cents"], 0)


class CliFixTests(unittest.TestCase):
    def setUp(self):
        handle, self.db = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        os.unlink(self.db)

    def tearDown(self):
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(self.db + suffix):
                os.unlink(self.db + suffix)

    def run_cli(self, *argv, db=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", self.db if db is None else db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_serve_bad_port_and_host_clean_error(self):
        code, _out, err = self.run_cli("serve", "--port", "99999")
        self.assertEqual(code, 1)
        self.assertIn("Port", err)
        self.assertNotIn("Traceback", err)
        code, _out, err = self.run_cli("serve", "--host", "0.0.0.0")
        self.assertEqual(code, 1)
        self.assertIn("localhost-only", err)

    def test_empty_db_path_rejected(self):
        code, _out, err = self.run_cli("dashboard", db="")
        self.assertEqual(code, 1)
        self.assertIn("empty", err)
        with self.assertRaises(FloristError):
            Store("")

    def test_invoice_and_sale_refund_cli(self):
        steps = [
            ("customer-add", "Hotel", "--kind", "corporate",
             "--credit-limit-cents", "1000000"),
            ("invoice-create", "1", "--line-json",
             '{"description":"A","qty":1,"unit_price_cents":10000}'),
            ("invoice-pay", "1", "10000"),
            ("invoice-pay", "1", "10000", "--kind", "refund"),
            ("invoice-void", "1"),
            ("sale-create", "--line-json",
             '{"description":"Rose","qty":1,"unit_price_cents":5000}',
             "--no-consume-stock", "--payment-cents", "5000"),
        ]
        for argv in steps:
            code, _out, err = self.run_cli(*argv)
            self.assertEqual(code, 0, f"{argv}: {err}")
        code, _out, err = self.run_cli("sale-void", "1")
        self.assertEqual(code, 1)
        self.assertIn("refund", err)
        code, _out, err = self.run_cli("sale-pay", "1", "5000",
                                       "--kind", "refund")
        self.assertEqual(code, 0, err)
        code, _out, err = self.run_cli("sale-void", "1")
        self.assertEqual(code, 0, err)

    def test_deactivate_cli_commands(self):
        steps = [
            ("supplier-add", "Market"),
            ("supplier-deactivate", "1"),
            ("addon-add", "Card", "--kind", "card"),
            ("addon-deactivate", "1"),
            ("arrangement-add", "Bouquet", "--price-cents", "10000"),
            ("arrangement-deactivate", "1"),
            ("customer-add", "Customer A"),
            ("customer-deactivate", "1"),
            ("zone-add", "Center"),
            ("zone-deactivate", "1"),
            ("staff-add", "Driver A", "--role", "driver"),
            ("staff-deactivate", "1"),
        ]
        for argv in steps:
            code, _out, err = self.run_cli(*argv)
            self.assertEqual(code, 0, f"{argv}: {err}")
        code, _out, err = self.run_cli(
            "order-create", "1", "--line", "1:1",
            "--scheduled-at", "2027-01-15 10:00")
        self.assertEqual(code, 1)
        self.assertIn("inactive", err)


class MinorFixTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = make_customer(self.s)
        self.arr = self.s.add_arrangement("Bouquet", price_cents=100000)

    def test_order_outside_slot_window_rejected(self):
        zone = self.s.add_delivery_zone("Z")
        slot = self.s.add_delivery_slot("2027-01-15", "09:00", "12:00")
        with self.assertRaises(ValidationError):
            self.s.create_order(
                self.customer["id"],
                [{"arrangement_id": self.arr["id"], "qty": 1}],
                scheduled_at="2027-01-15 23:30", fulfillment="delivery",
                delivery_zone_id=zone["id"],
                delivery_slot_id=slot["id"], recipient_address="1 St")

    def test_quote_valid_until_enforced_and_draft_cannot_convert(self):
        expired = self.s.create_quote(
            self.customer["id"],
            [{"arrangement_id": self.arr["id"], "qty": 1}],
            event_at="2027-06-01 18:00", valid_until="2020-01-01")
        with self.assertRaises(ConflictError):
            self.s.convert_quote_to_order(expired["id"],
                                          fulfillment="pickup")
        with self.assertRaises(ConflictError):
            self.s.transition_quote(expired["id"], "accepted")
        draft = self.s.create_quote(
            self.customer["id"],
            [{"arrangement_id": self.arr["id"], "qty": 1}],
            event_at="2027-06-01 18:00")
        with self.assertRaises(ConflictError):
            self.s.convert_quote_to_order(draft["id"],
                                          fulfillment="pickup")

    def test_duplicate_phone_via_update_rejected(self):
        first = self.s.add_customer("A", phone="050-1111111")
        second = self.s.add_customer("B", phone="050-2222222")
        with self.assertRaises(ConflictError):
            self.s.update_customer(second["id"], phone="0501111111")
        # Keeping one's own phone (reformatted) is fine.
        updated = self.s.update_customer(first["id"], phone="0501111111")
        self.assertEqual(updated["phone"], "0501111111")

    def test_deposit_gate_ignores_cancellation_fee_kind(self):
        order = self.s.create_order(
            self.customer["id"],
            [{"arrangement_id": self.arr["id"], "qty": 1}],
            scheduled_at="2027-06-01 18:00", kind="wedding")
        self.assertEqual(order["deposit_required_cents"], 30000)
        with self.assertRaises(ValidationError):
            self.s.record_payment("quote", 999, 1,
                                  kind="cancellation_fee")
        self.s.record_payment("order", order["id"], 30000,
                              kind="cancellation_fee")
        with self.assertRaises(ConflictError):
            self.s.transition_order(order["id"], "confirmed")
        self.s.record_payment("order", order["id"], 30000, kind="deposit")
        confirmed = self.s.transition_order(order["id"], "confirmed")
        self.assertEqual(confirmed["status"], "confirmed")

    def test_inactive_customer_and_arrangement_blocked(self):
        self.s.deactivate_customer(self.customer["id"])
        with self.assertRaises(ConflictError):
            self.s.create_order(
                self.customer["id"],
                [{"arrangement_id": self.arr["id"], "qty": 1}],
                scheduled_at="2027-01-15 10:00")
        other = make_customer(self.s, "Customer B")
        self.s.deactivate_arrangement(self.arr["id"])
        with self.assertRaises(ConflictError):
            self.s.create_order(
                other["id"], [{"arrangement_id": self.arr["id"], "qty": 1}],
                scheduled_at="2027-01-15 10:00")
        with self.assertRaises(ConflictError):
            self.s.create_sale(
                [{"arrangement_id": self.arr["id"], "qty": 1}],
                consume_stock=False)
        with self.assertRaises(ConflictError):
            self.s.add_subscription(other["id"], self.arr["id"],
                                    fulfillment="pickup")

    def test_addon_price_is_charged(self):
        variety = self.s.add_variety("Rose", color="red",
                                     stem_cost_cents=350)
        card = self.s.add_addon("Greeting card", kind="card",
                                cost_cents=150, price_cents=900)
        arrangement = self.s.add_arrangement("Classic Bouquet",
                                             price_cents=24900)
        self.s.set_recipe_line(arrangement["id"], variety["id"], 12)
        updated = self.s.set_arrangement_addon(arrangement["id"],
                                               card["id"], 1)
        self.assertEqual(updated["addon_price_cents"], 900)
        self.assertEqual(updated["effective_price_cents"], 25800)
        order = self.s.create_order(
            self.customer["id"],
            [{"arrangement_id": arrangement["id"], "qty": 1}],
            scheduled_at="2027-01-15 10:00")
        self.assertEqual(order["gross_cents"], 25800)
        # An explicit unit price overrides the whole unit price.
        custom = self.s.create_order(
            self.customer["id"],
            [{"arrangement_id": arrangement["id"], "qty": 1,
              "unit_price_cents": 20000}],
            scheduled_at="2027-01-15 10:00")
        self.assertEqual(custom["gross_cents"], 20000)

    def test_low_stock_threshold_zero_never_alerts(self):
        self.s.add_variety("Rose", color="red", low_stock_stems=0)
        self.assertEqual(self.s.stock_alerts()["low_stock"], [])
        self.s.add_variety("Tulip", color="yellow", low_stock_stems=5)
        alerts = self.s.stock_alerts()["low_stock"]
        self.assertEqual([a["name"] for a in alerts], ["Tulip"])


if __name__ == "__main__":
    unittest.main()
