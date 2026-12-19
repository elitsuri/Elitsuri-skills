"""Tests for repairdesk.errors, repairdesk.domain, and repairdesk.store."""

import os
import tempfile
import unittest

from repairdesk import domain
from repairdesk.errors import (
    ConflictError,
    NotFoundError,
    RepairDeskError,
    ValidationError,
)
from repairdesk.store import Store


class TestErrors(unittest.TestCase):
    def test_hierarchy(self):
        for cls in (ValidationError, NotFoundError, ConflictError):
            self.assertTrue(issubclass(cls, RepairDeskError))

    def test_message_and_field(self):
        err = ValidationError("bad email", field="email")
        self.assertEqual(str(err), "bad email")
        self.assertEqual(err.field, "email")
        self.assertIsNone(NotFoundError("gone").field)


class TestTextValidation(unittest.TestCase):
    def test_clean_text_strips(self):
        self.assertEqual(domain.clean_text("  hello  ", "name"), "hello")

    def test_none_optional_and_required(self):
        self.assertEqual(domain.clean_text(None, "name"), "")
        with self.assertRaises(ValidationError):
            domain.clean_text(None, "name", required=True)
        with self.assertRaises(ValidationError):
            domain.clean_text("   ", "name", required=True)

    def test_non_string_rejected(self):
        with self.assertRaises(ValidationError):
            domain.clean_text(42, "name")

    def test_length_cap(self):
        with self.assertRaises(ValidationError):
            domain.clean_text("x" * 201, "name", max_length=200)

    def test_control_chars_rejected(self):
        for bad in ("a\x00b", "a\tb", "a\nb", "a\x1bb"):
            with self.assertRaises(ValidationError):
                domain.clean_text(bad, "name")

    def test_email(self):
        self.assertEqual(domain.clean_email(""), "")
        self.assertEqual(domain.clean_email(" A@Example.COM "), "A@Example.COM")
        for bad in ("no-at-sign", "a@b", "a b@c.com", "a@.com", "@x.com"):
            with self.assertRaises(ValidationError):
                domain.clean_email(bad)

    def test_phone(self):
        self.assertEqual(domain.clean_phone("+1 (555) 010-2030"),
                         "+1 (555) 010-2030")
        with self.assertRaises(ValidationError):
            domain.clean_phone("call-me")


class TestMoney(unittest.TestCase):
    def test_parse_valid(self):
        cases = {"49.90": 4990, "49.9": 4990, "49": 4900, "0": 0,
                 "0.01": 1, " 12.34 ": 1234, "1000000.00": 100_000_000}
        for text, cents in cases.items():
            self.assertEqual(domain.parse_money(text), cents, text)
        self.assertEqual(domain.parse_money(5), 500)

    def test_parse_invalid(self):
        for bad in ("", "-1", "1.234", "1,000.00", "$5", "1e3", "abc",
                    ".5", "5.", "1000000.01"):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                domain.parse_money(bad)
        for bad in (4.99, True, None, [1]):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                domain.parse_money(bad)

    def test_parse_zero_disallowed(self):
        with self.assertRaises(ValidationError):
            domain.parse_money("0.00", allow_zero=False)

    def test_format(self):
        self.assertEqual(domain.format_money(4990), "49.90")
        self.assertEqual(domain.format_money(0), "0.00")
        self.assertEqual(domain.format_money(5), "0.05")
        self.assertEqual(domain.format_money(-123), "-1.23")
        self.assertEqual(domain.format_cents(100_000_000), "1000000.00")

    def test_round_trip(self):
        for cents in (0, 1, 99, 100, 4990, 123456):
            self.assertEqual(domain.parse_money(domain.format_money(cents)),
                             cents)

    def test_validate_money_cents_bounds(self):
        self.assertEqual(domain.validate_money_cents(0), 0)
        self.assertEqual(domain.validate_money_cents(100_000_000), 100_000_000)
        for bad in (-1, 100_000_001, 1.5, True, "x"):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                domain.validate_money_cents(bad)
        with self.assertRaises(ValidationError):
            domain.validate_money_cents(0, allow_zero=False)


class TestDatesAndWorkflow(unittest.TestCase):
    def test_parse_date(self):
        self.assertEqual(domain.validate_date("2026-01-31"), "2026-01-31")
        for bad in ("2026-13-01", "2026-02-30", "31/01/2026", "20260131", "",
                    None, 20260131):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                domain.validate_date(bad)

    def test_add_days(self):
        self.assertEqual(domain.add_days("2026-01-30", 3), "2026-02-02")
        self.assertEqual(domain.add_days("2026-03-01", -1), "2026-02-28")

    def test_default_due_date_by_priority(self):
        received = "2026-01-01"
        self.assertEqual(domain.default_due_date(received, "urgent"),
                         "2026-01-02")
        self.assertEqual(domain.default_due_date(received, "high"),
                         "2026-01-04")
        self.assertEqual(domain.default_due_date(received, "normal"),
                         "2026-01-08")
        self.assertEqual(domain.default_due_date(received, "low"),
                         "2026-01-15")
        with self.assertRaises(ValidationError):
            domain.default_due_date(received, "whenever")

    def test_transitions(self):
        self.assertTrue(domain.can_transition("received", "diagnosing"))
        self.assertTrue(domain.can_transition("ready", "delivered"))
        self.assertFalse(domain.can_transition("received", "delivered"))
        self.assertFalse(domain.can_transition("delivered", "in_repair"))
        self.assertFalse(domain.can_transition("cancelled", "received"))
        self.assertFalse(domain.can_transition("ready", "cancelled"))
        # Every status appears, terminals have no outgoing transitions.
        self.assertEqual(set(domain.ALLOWED_TRANSITIONS), set(domain.STATUSES))
        for status in domain.TERMINAL_STATUSES:
            self.assertEqual(domain.ALLOWED_TRANSITIONS[status], frozenset())
        for targets in domain.ALLOWED_TRANSITIONS.values():
            self.assertTrue(targets <= set(domain.STATUSES))

    def test_enum_validators(self):
        self.assertEqual(domain.validate_priority(" HIGH "), "high")
        self.assertEqual(domain.validate_status("in_repair"), "in_repair")
        self.assertEqual(domain.validate_payment_method("Card"), "card")
        for fn, bad in ((domain.validate_priority, "medium"),
                        (domain.validate_status, "open"),
                        (domain.validate_payment_method, "check")):
            with self.assertRaises(ValidationError):
                fn(bad)

    def test_validate_int_and_qty_and_bool(self):
        self.assertEqual(domain.validate_int("42", "n"), 42)
        with self.assertRaises(ValidationError):
            domain.validate_int(True, "n")
        with self.assertRaises(ValidationError):
            domain.validate_int(1.0, "n")
        self.assertEqual(domain.validate_qty(100000), 100000)
        with self.assertRaises(ValidationError):
            domain.validate_qty(0)
        with self.assertRaises(ValidationError):
            domain.validate_qty(100001)
        self.assertEqual(domain.validate_bool(True), 1)
        self.assertEqual(domain.validate_bool(0), 0)
        self.assertEqual(domain.validate_bool("false"), 0)
        with self.assertRaises(ValidationError):
            domain.validate_bool("yes")

    def test_now_and_today_iso_shape(self):
        self.assertRegex(domain.today_iso(), r"^\d{4}-\d{2}-\d{2}$")
        self.assertRegex(domain.now_iso(),
                         r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def make_ticket(self, **overrides):
        customer_id = self.store.add_customer("DEMO Customer")
        device_id = self.store.add_device(customer_id, "phone")
        kwargs = dict(device_id=device_id, issue="DEMO cracked screen",
                      priority="normal", received_on="2026-01-01",
                      due_on="2026-01-08")
        kwargs.update(overrides)
        return self.store.add_ticket(**kwargs)


class TestStoreLifecycle(StoreTestCase):
    def test_init_schema_idempotent(self):
        self.store.init_schema()
        self.store.init_schema()
        self.assertEqual(self.store.count("customers"), 0)

    def test_file_backed_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "nested", "shop.db")
            with Store(path) as store:
                cid = store.add_customer("DEMO Persisted")
            with Store(path) as store:
                self.assertEqual(store.get_customer(cid)["name"],
                                 "DEMO Persisted")

    def test_count_aliases_and_unknown(self):
        self.store.add_customer("DEMO A")
        self.assertEqual(self.store.count("customers"), 1)
        self.assertEqual(self.store.count("events"), 0)
        self.assertEqual(self.store.count("ticket_events"), 0)
        with self.assertRaises(ValidationError):
            self.store.count("customers; DROP TABLE customers")

    def test_transaction_commit_and_rollback(self):
        with self.store.transaction():
            self.store.add_customer("DEMO Committed")
        self.assertEqual(self.store.count("customers"), 1)
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.store.add_customer("DEMO Rolled Back")
                raise RuntimeError("boom")
        self.assertEqual(self.store.count("customers"), 1)

    def test_nested_transaction_savepoint(self):
        with self.store.transaction():
            self.store.add_customer("DEMO Outer")
            with self.assertRaises(RuntimeError):
                with self.store.transaction():
                    self.store.add_customer("DEMO Inner")
                    raise RuntimeError("boom")
            self.store.add_customer("DEMO After")
        names = [c["name"] for c in self.store.list_customers()]
        self.assertEqual(names, ["DEMO Outer", "DEMO After"])


class TestCustomers(StoreTestCase):
    def test_crud_and_archive_filter(self):
        cid = self.store.add_customer("DEMO Alice", "alice@example.com",
                                      "+1 555 0100")
        row = self.store.get_customer(cid)
        self.assertEqual(row["name"], "DEMO Alice")
        self.assertEqual(row["archived"], 0)
        self.store.update_customer(cid, phone="+1 555 0199", archived=True)
        self.assertEqual(self.store.get_customer(cid)["phone"], "+1 555 0199")
        self.assertEqual(self.store.list_customers(), [])
        self.assertEqual(len(self.store.list_customers(include_archived=True)),
                         1)

    def test_email_unique_case_insensitive(self):
        self.store.add_customer("DEMO A", "dup@example.com")
        with self.assertRaises(ConflictError):
            self.store.add_customer("DEMO B", "DUP@example.com")

    def test_empty_emails_not_unique(self):
        self.store.add_customer("DEMO A")
        self.store.add_customer("DEMO B")
        self.assertEqual(self.store.count("customers"), 2)

    def test_find_by_email(self):
        cid = self.store.add_customer("DEMO A", "Find@Example.com")
        self.assertEqual(
            self.store.find_customer_by_email("find@example.COM")["id"], cid)
        self.assertIsNone(self.store.find_customer_by_email("none@example.com"))
        self.assertIsNone(self.store.find_customer_by_email(""))

    def test_validation_and_not_found(self):
        with self.assertRaises(ValidationError):
            self.store.add_customer("")
        with self.assertRaises(ValidationError):
            self.store.add_customer("DEMO", email="not-an-email")
        self.assertIsNone(self.store.get_customer(999))
        with self.assertRaises(NotFoundError):
            self.store.update_customer(999, name="DEMO")
        cid = self.store.add_customer("DEMO")
        with self.assertRaises(ValidationError):
            self.store.update_customer(cid, nickname="x")
        with self.assertRaises(ValidationError):
            self.store.update_customer(cid)


class TestTechniciansAndDevices(StoreTestCase):
    def test_technician_crud_and_bounds(self):
        tid = self.store.add_technician("DEMO Tech", "screens")
        self.assertEqual(self.store.get_technician(tid)["max_open_tickets"], 20)
        self.store.update_technician(tid, max_open_tickets=5)
        self.assertEqual(self.store.get_technician(tid)["max_open_tickets"], 5)
        for bad in (0, 201):
            with self.assertRaises(ValidationError):
                self.store.add_technician("DEMO", max_open_tickets=bad)
        self.store.update_technician(tid, archived=1)
        self.assertEqual(self.store.list_technicians(), [])
        self.assertEqual(
            len(self.store.list_technicians(include_archived=True)), 1)

    def test_device_crud_serial_unique(self):
        cid = self.store.add_customer("DEMO Owner")
        did = self.store.add_device(cid, "laptop", "DEMO Brand", "X1",
                                    "SN-001")
        self.assertEqual(self.store.find_device_by_serial("SN-001")["id"], did)
        self.assertIsNone(self.store.find_device_by_serial(""))
        with self.assertRaises(ConflictError):
            self.store.add_device(cid, "phone", serial="SN-001")
        # Empty serials may repeat.
        self.store.add_device(cid, "phone")
        self.store.add_device(cid, "tablet")
        self.assertEqual(len(self.store.list_devices(customer_id=cid)), 3)
        self.assertEqual(self.store.list_devices(customer_id=999), [])
        self.store.update_device(did, archived=True)
        self.assertEqual(len(self.store.list_devices(customer_id=cid)), 2)
        self.assertEqual(
            len(self.store.list_devices(customer_id=cid,
                                        include_archived=True)), 3)

    def test_device_requires_customer(self):
        with self.assertRaises(NotFoundError):
            self.store.add_device(999, "phone")
        cid = self.store.add_customer("DEMO")
        did = self.store.add_device(cid, "phone")
        with self.assertRaises(NotFoundError):
            self.store.update_device(did, customer_id=999)


class TestParts(StoreTestCase):
    def test_part_crud_and_sku_unique(self):
        pid = self.store.add_part("SCR-1", "DEMO Screen", 4990, stock_qty=10,
                                  reorder_level=2)
        row = self.store.get_part(pid)
        self.assertEqual((row["stock_qty"], row["reorder_level"]), (10, 2))
        self.assertEqual(self.store.find_part_by_sku("scr-1")["id"], pid)
        self.assertIsNone(self.store.find_part_by_sku("nope"))
        with self.assertRaises(ConflictError):
            self.store.add_part("scr-1", "DEMO Other", 100)
        self.store.update_part(pid, unit_price_cents=4590, archived=True)
        self.assertEqual(self.store.list_parts(), [])
        self.assertEqual(len(self.store.list_parts(include_archived=True)), 1)

    def test_part_validation(self):
        with self.assertRaises(ValidationError):
            self.store.add_part("", "DEMO", 100)
        with self.assertRaises(ValidationError):
            self.store.add_part("SKU", "DEMO", -1)
        with self.assertRaises(ValidationError):
            self.store.add_part("SKU", "DEMO", 100, stock_qty=-1)

    def test_adjust_stock_atomic(self):
        pid = self.store.add_part("BAT-1", "DEMO Battery", 1990, stock_qty=3)
        self.assertEqual(self.store.adjust_stock(pid, -3), 0)
        with self.assertRaises(ConflictError):
            self.store.adjust_stock(pid, -1)
        # Failed decrement left stock untouched.
        self.assertEqual(self.store.get_part(pid)["stock_qty"], 0)
        self.assertEqual(self.store.adjust_stock(pid, 5), 5)
        self.assertEqual(self.store.adjust_stock(pid, 0), 5)
        with self.assertRaises(NotFoundError):
            self.store.adjust_stock(999, 1)


class TestTickets(StoreTestCase):
    def test_add_ticket_defaults(self):
        tid = self.make_ticket()
        row = self.store.get_ticket(tid)
        self.assertEqual(row["status"], "received")
        self.assertEqual(row["warranty_days"], 90)
        self.assertIsNone(row["technician_id"])
        self.assertIsNone(row["estimate_cents"])
        self.assertEqual(row["estimate_approved"], 0)
        self.assertEqual(row["labor_cents"], 0)
        self.assertTrue(row["created_at"])
        self.assertEqual(row["created_at"], row["updated_at"])

    def test_add_ticket_validation(self):
        cid = self.store.add_customer("DEMO")
        did = self.store.add_device(cid, "phone")
        base = dict(device_id=did, issue="DEMO issue", priority="normal",
                    received_on="2026-01-05", due_on="2026-01-12")
        with self.assertRaises(ValidationError):  # due before received
            self.store.add_ticket(**{**base, "due_on": "2026-01-04"})
        with self.assertRaises(ValidationError):  # bad priority
            self.store.add_ticket(**{**base, "priority": "whenever"})
        with self.assertRaises(ValidationError):  # empty issue
            self.store.add_ticket(**{**base, "issue": " "})
        with self.assertRaises(ValidationError):  # warranty bound
            self.store.add_ticket(**{**base, "warranty_days": 3651})
        with self.assertRaises(NotFoundError):  # missing device
            self.store.add_ticket(**{**base, "device_id": 999})
        with self.assertRaises(NotFoundError):  # missing technician
            self.store.add_ticket(**{**base, "technician_id": 999})
        with self.assertRaises(NotFoundError):  # missing warranty source
            self.store.add_ticket(**{**base, "warranty_of_ticket_id": 999})

    def test_list_ticket_filters(self):
        tech_id = self.store.add_technician("DEMO Tech")
        t1 = self.make_ticket(technician_id=tech_id)
        t2 = self.make_ticket()
        self.store.update_ticket(t2, status="diagnosing")
        self.assertEqual(
            [t["id"] for t in self.store.list_tickets(status="received")],
            [t1])
        self.assertEqual(
            [t["id"] for t in
             self.store.list_tickets(technician_id=tech_id)], [t1])
        customer_id = self.store.get_device(
            self.store.get_ticket(t1)["device_id"])["customer_id"]
        self.assertEqual(
            [t["id"] for t in
             self.store.list_tickets(customer_id=customer_id)], [t1])
        with self.assertRaises(ValidationError):
            self.store.list_tickets(status="open")

    def test_update_ticket_fields(self):
        tid = self.make_ticket()
        tech_id = self.store.add_technician("DEMO Tech")
        row = self.store.update_ticket(
            tid, technician_id=tech_id, estimate_cents=10000,
            estimate_approved=True, labor_cents=2500, status="diagnosing")
        self.assertEqual(row["estimate_cents"], 10000)
        self.assertEqual(row["estimate_approved"], 1)
        row = self.store.update_ticket(tid, technician_id=None,
                                       estimate_cents=None,
                                       delivered_on="2026-01-10")
        self.assertIsNone(row["technician_id"])
        self.assertIsNone(row["estimate_cents"])
        self.assertEqual(row["delivered_on"], "2026-01-10")
        with self.assertRaises(ValidationError):
            self.store.update_ticket(tid, status="bogus")
        with self.assertRaises(NotFoundError):
            self.store.update_ticket(999, status="diagnosing")


class TestTicketPartsPaymentsEvents(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.ticket_id = self.make_ticket()
        self.part_id = self.store.add_part("SCR-9", "DEMO Screen", 4990,
                                           stock_qty=10)

    def test_ticket_part_crud(self):
        row = self.store.add_ticket_part(self.ticket_id, self.part_id, 2, 4990)
        self.assertEqual(row["qty"], 2)
        self.assertEqual(row["stock_returned"], 0)
        with self.assertRaises(ConflictError):  # duplicate line
            self.store.add_ticket_part(self.ticket_id, self.part_id, 1, 4990)
        row = self.store.update_ticket_part(self.ticket_id, self.part_id,
                                            qty=3, stock_returned=True)
        self.assertEqual((row["qty"], row["stock_returned"]), (3, 1))
        self.assertEqual(len(self.store.list_ticket_parts(self.ticket_id)), 1)
        self.store.delete_ticket_part(self.ticket_id, self.part_id)
        self.assertIsNone(
            self.store.get_ticket_part(self.ticket_id, self.part_id))
        with self.assertRaises(NotFoundError):
            self.store.delete_ticket_part(self.ticket_id, self.part_id)

    def test_ticket_part_validation(self):
        with self.assertRaises(ValidationError):
            self.store.add_ticket_part(self.ticket_id, self.part_id, 0, 100)
        with self.assertRaises(NotFoundError):
            self.store.add_ticket_part(999, self.part_id, 1, 100)
        with self.assertRaises(NotFoundError):
            self.store.add_ticket_part(self.ticket_id, 999, 1, 100)

    def test_payments_and_duplicate_lookup(self):
        pid = self.store.add_payment(self.ticket_id, 5000, "2026-01-06",
                                     "card", "deposit")
        self.store.add_payment(self.ticket_id, 2500, "2026-01-07", "cash")
        self.assertEqual(len(self.store.list_payments(self.ticket_id)), 2)
        self.assertEqual(len(self.store.list_payments()), 2)
        found = self.store.find_payment(self.ticket_id, 5000, "2026-01-06",
                                        "card", "deposit")
        self.assertEqual(found["id"], pid)
        self.assertIsNone(self.store.find_payment(
            self.ticket_id, 5000, "2026-01-06", "card", "other note"))
        with self.assertRaises(ValidationError):  # zero amount
            self.store.add_payment(self.ticket_id, 0, "2026-01-06", "card")
        with self.assertRaises(ValidationError):  # bad method
            self.store.add_payment(self.ticket_id, 100, "2026-01-06", "check")
        with self.assertRaises(NotFoundError):
            self.store.add_payment(999, 100, "2026-01-06", "card")

    def test_events(self):
        self.store.add_event(self.ticket_id, "created", "DEMO intake")
        self.store.add_event(self.ticket_id, "status", "received->diagnosing")
        events = self.store.list_events(self.ticket_id)
        self.assertEqual([e["kind"] for e in events], ["created", "status"])
        self.assertTrue(all(e["created_at"] for e in events))
        with self.assertRaises(NotFoundError):
            self.store.add_event(999, "created")
        with self.assertRaises(ValidationError):
            self.store.add_event(self.ticket_id, "")


if __name__ == "__main__":
    unittest.main()
