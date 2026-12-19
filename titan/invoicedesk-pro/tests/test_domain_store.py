"""Tests for invoicedesk.errors, invoicedesk.domain, invoicedesk.store.

Money expectations are hand-checked.  All names/data are fictional.
Run: PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_domain_store.py'
"""

import os
import sqlite3
import tempfile
import threading
import unittest
from dataclasses import FrozenInstanceError, replace

from invoicedesk.domain import (
    CatalogItem,
    Client,
    Document,
    DocumentLine,
    LineInput,
    Payment,
    RecurringLine,
    RecurringTemplate,
    add_period,
    compute_line,
    validate_date,
    validate_int,
    validate_text,
)
from invoicedesk.errors import (
    ConflictError,
    InvalidTransitionError,
    InvoiceDeskError,
    NotFoundError,
    StoreError,
    ValidationError,
)
from invoicedesk.store import Store


def make_client(**kwargs):
    kwargs.setdefault("name", "Example Bakery Ltd")
    return Client(**kwargs)


def make_document(client_id, **kwargs):
    kwargs.setdefault("kind", "invoice")
    kwargs.setdefault("status", "draft")
    return Document(client_id=client_id, **kwargs)


def sample_lines():
    return [
        LineInput("Consulting hour", 2, 15000, discount_bps=1000, tax_bps=1700),
        LineInput("Hosting", 1, 4999, tax_bps=1700),
    ]


class ErrorHierarchyTests(unittest.TestCase):
    def test_all_errors_subclass_base(self):
        for cls in (
            ValidationError,
            NotFoundError,
            ConflictError,
            InvalidTransitionError,
            StoreError,
        ):
            self.assertTrue(issubclass(cls, InvoiceDeskError))
            self.assertTrue(issubclass(cls, Exception))

    def test_error_message_preserved(self):
        self.assertEqual(str(ValidationError("bad input")), "bad input")


class ValidationHelperTests(unittest.TestCase):
    def test_validate_text_strips(self):
        self.assertEqual(validate_text("  hello  ", "name", min_len=1, max_len=10), "hello")

    def test_validate_text_rejects_non_string(self):
        for bad in (None, 42, b"bytes", ["x"]):
            with self.assertRaises(ValidationError):
                validate_text(bad, "name", min_len=0, max_len=10)

    def test_validate_text_length_bounds(self):
        with self.assertRaises(ValidationError):
            validate_text("   ", "name", min_len=1, max_len=10)
        with self.assertRaises(ValidationError):
            validate_text("x" * 11, "name", min_len=1, max_len=10)
        self.assertEqual(validate_text("", "notes", min_len=0, max_len=10), "")

    def test_validate_text_rejects_control_chars(self):
        for bad in ("a\x00b", "a\x1bb", "line1\nline2", "a\tb", "a\rb", "a\x7fb", "a\x85b"):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                validate_text(bad, "name", min_len=0, max_len=50)

    def test_validate_text_rejects_bidi_and_format_chars(self):
        for code in (0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
                     0x2066, 0x2067, 0x2068, 0x2069, 0x200E, 0x200F, 0xFEFF):
            with self.assertRaises(ValidationError, msg=hex(code)):
                validate_text("abc" + chr(code) + "def", "name", min_len=0, max_len=50)

    def test_validate_int_rejects_bool(self):
        for bad in (True, False):
            with self.assertRaises(ValidationError):
                validate_int(bad, "quantity", min_value=0, max_value=10)

    def test_validate_int_rejects_non_int_no_coercion(self):
        for bad in ("5", 5.0, None, [5]):
            with self.assertRaises(ValidationError):
                validate_int(bad, "quantity", min_value=0, max_value=10)

    def test_validate_int_bounds_inclusive(self):
        self.assertEqual(validate_int(0, "x", min_value=0, max_value=10), 0)
        self.assertEqual(validate_int(10, "x", min_value=0, max_value=10), 10)
        with self.assertRaises(ValidationError):
            validate_int(-1, "x", min_value=0, max_value=10)
        with self.assertRaises(ValidationError):
            validate_int(11, "x", min_value=0, max_value=10)

    def test_validate_date_valid(self):
        self.assertEqual(validate_date("2026-02-28", "d"), "2026-02-28")
        self.assertEqual(validate_date("2024-02-29", "d"), "2024-02-29")  # leap
        self.assertEqual(validate_date("", "d", allow_empty=True), "")

    def test_validate_date_rejects_bad(self):
        for bad in ("", "2026-2-8", "28/02/2026", "20260228", "2026-02-30",
                    "2023-02-29", "2026-13-01", "2026-00-10", "2026-01-00",
                    " 2026-01-01", "2026-01-01 ", None, 20260101):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                validate_date(bad, "d")


class ClientValidationTests(unittest.TestCase):
    def test_defaults_and_strip(self):
        client = Client(None, "  Example Co  ")
        self.assertEqual(client.name, "Example Co")
        self.assertEqual(client.payment_terms_days, 30)
        self.assertEqual(client.email, "")

    def test_name_required_and_bounded(self):
        with self.assertRaises(ValidationError):
            Client(None, "")
        with self.assertRaises(ValidationError):
            Client(None, "x" * 201)
        self.assertEqual(Client(None, "x" * 200).name, "x" * 200)

    def test_payment_terms_bounds_and_bool(self):
        self.assertEqual(make_client(payment_terms_days=0).payment_terms_days, 0)
        self.assertEqual(make_client(payment_terms_days=365).payment_terms_days, 365)
        for bad in (-1, 366, True, "30"):
            with self.assertRaises(ValidationError):
                make_client(payment_terms_days=bad)

    def test_email_shape(self):
        self.assertEqual(make_client(email="a.b+tag@example.co.il").email,
                         "a.b+tag@example.co.il")
        for bad in ("plain", "a@b", "a@.com", "@example.com", "a b@example.com",
                    "a@example", "a@@example.com", "a@example.c", "a..b@example.com",
                    "x" * 250 + "@example.com"):
            with self.assertRaises(ValidationError, msg=bad):
                make_client(email=bad)

    def test_field_length_bounds(self):
        with self.assertRaises(ValidationError):
            make_client(phone="1" * 41)
        with self.assertRaises(ValidationError):
            make_client(address="x" * 501)
        with self.assertRaises(ValidationError):
            make_client(tax_id="x" * 41)
        with self.assertRaises(ValidationError):
            make_client(notes="x" * 2001)
        ok = make_client(phone="1" * 40, address="x" * 500,
                         tax_id="x" * 40, notes="x" * 2000)
        self.assertEqual(len(ok.notes), 2000)

    def test_id_validation(self):
        self.assertIsNone(make_client().id)
        self.assertEqual(make_client(id=7).id, 7)
        for bad in (0, -1, True, "7"):
            with self.assertRaises(ValidationError):
                make_client(id=bad)

    def test_frozen(self):
        client = make_client()
        with self.assertRaises(FrozenInstanceError):
            client.name = "Other"


class CatalogItemValidationTests(unittest.TestCase):
    def test_valid_item(self):
        item = CatalogItem(None, "SVC-001.a_b", "Service", 1000, tax_bps=1700)
        self.assertTrue(item.active)

    def test_sku_rules(self):
        for bad in ("", "has space", "slash/sku", "uni\u00e9", "x" * 65, "a:b"):
            with self.assertRaises(ValidationError, msg=bad):
                CatalogItem(None, bad, "Name", 100)
        self.assertEqual(CatalogItem(None, "x" * 64, "Name", 100).sku, "x" * 64)

    def test_price_and_tax_bounds(self):
        self.assertEqual(CatalogItem(None, "A", "N", 0).unit_price_cents, 0)
        self.assertEqual(
            CatalogItem(None, "A", "N", 10**12, tax_bps=10000).tax_bps, 10000)
        for kwargs in ({"unit_price_cents": -1}, {"unit_price_cents": 10**12 + 1},
                       {"unit_price_cents": True}, {"unit_price_cents": "100"},
                       {"tax_bps": -1}, {"tax_bps": 10001}, {"tax_bps": False}):
            base = {"unit_price_cents": 100}
            base.update(kwargs)
            with self.assertRaises(ValidationError, msg=str(kwargs)):
                CatalogItem(None, "A", "N", **base)

    def test_active_must_be_bool(self):
        for bad in (1, 0, "yes", None):
            with self.assertRaises(ValidationError):
                CatalogItem(None, "A", "N", 100, active=bad)


class LineInputValidationTests(unittest.TestCase):
    def test_bounds(self):
        self.assertEqual(LineInput("x", 1_000_000, 10**12).quantity, 1_000_000)
        for kwargs in ({"quantity": 0}, {"quantity": 1_000_001},
                       {"quantity": True}, {"quantity": 1.5},
                       {"unit_price_cents": -5},
                       {"discount_bps": 10001}, {"discount_bps": -1},
                       {"tax_bps": 10001}, {"description": ""},
                       {"description": "x" * 201}):
            base = {"description": "Work", "quantity": 1, "unit_price_cents": 100}
            base.update(kwargs)
            with self.assertRaises(ValidationError, msg=str(kwargs)):
                LineInput(**base)


class ComputeLineTests(unittest.TestCase):
    def test_plain_no_discount_no_tax(self):
        # 3 * 1000 = 3000
        self.assertEqual(compute_line(LineInput("x", 3, 1000)), (3000, 0, 3000))

    def test_discount_then_tax_hand_checked(self):
        # subtotal 2*15000=30000; discount 10% = 3000; net 27000;
        # tax 17% of 27000 = 4590; gross 31590
        line = LineInput("x", 2, 15000, discount_bps=1000, tax_bps=1700)
        self.assertEqual(compute_line(line), (27000, 4590, 31590))

    def test_tax_rounding_half_up_exact_half(self):
        # net 50, tax 1% = 0.5 -> rounds up to 1
        self.assertEqual(compute_line(LineInput("x", 1, 50, tax_bps=100)), (50, 1, 51))
        # net 150, tax 1% = 1.5 -> 2
        self.assertEqual(compute_line(LineInput("x", 1, 150, tax_bps=100)), (150, 2, 152))

    def test_tax_rounding_below_half_rounds_down(self):
        # net 49, tax 1% = 0.49 -> 0
        self.assertEqual(compute_line(LineInput("x", 1, 49, tax_bps=100)), (49, 0, 49))
        # net 4999, tax 17% = 849.83 -> 850
        self.assertEqual(
            compute_line(LineInput("x", 1, 4999, tax_bps=1700)), (4999, 850, 5849))

    def test_discount_rounding_half_up(self):
        # subtotal 999, discount 5% = 49.95 -> 50; net 949; no tax
        self.assertEqual(
            compute_line(LineInput("x", 1, 999, discount_bps=500)), (949, 0, 949))
        # subtotal 50, discount 1% = 0.5 -> 1; net 49
        self.assertEqual(
            compute_line(LineInput("x", 1, 50, discount_bps=100)), (49, 0, 49))

    def test_full_discount_and_full_tax(self):
        self.assertEqual(
            compute_line(LineInput("x", 5, 1000, discount_bps=10000, tax_bps=1700)),
            (0, 0, 0))
        # net 1000, tax 100% = 1000
        self.assertEqual(
            compute_line(LineInput("x", 1, 1000, tax_bps=10000)), (1000, 1000, 2000))

    def test_zero_price(self):
        self.assertEqual(
            compute_line(LineInput("free", 10, 0, discount_bps=500, tax_bps=1700)),
            (0, 0, 0))

    def test_large_values_exact_integer_math(self):
        # subtotal = 1_000_000 * 10**12 = 10**18; tax 17% exact
        net, tax, gross = compute_line(
            LineInput("big", 1_000_000, 10**12, tax_bps=1700))
        self.assertEqual(net, 10**18)
        self.assertEqual(tax, 17 * 10**16)
        self.assertEqual(gross, net + tax)

    def test_rejects_non_line_input(self):
        with self.assertRaises(ValidationError):
            compute_line(("x", 1, 100))


class AddPeriodTests(unittest.TestCase):
    def test_weekly(self):
        self.assertEqual(add_period("2026-01-01", "weekly"), "2026-01-08")
        self.assertEqual(add_period("2026-12-28", "weekly"), "2027-01-04")
        self.assertEqual(add_period("2024-02-26", "weekly"), "2024-03-04")

    def test_monthly_same_day(self):
        self.assertEqual(add_period("2026-01-15", "monthly"), "2026-02-15")
        self.assertEqual(add_period("2026-12-15", "monthly"), "2027-01-15")

    def test_monthly_clamp_non_leap(self):
        self.assertEqual(add_period("2026-01-31", "monthly"), "2026-02-28")
        self.assertEqual(add_period("2026-03-31", "monthly"), "2026-04-30")

    def test_monthly_clamp_leap_year(self):
        self.assertEqual(add_period("2024-01-31", "monthly"), "2024-02-29")
        self.assertEqual(add_period("2024-01-30", "monthly"), "2024-02-29")
        self.assertEqual(add_period("2024-01-29", "monthly"), "2024-02-29")

    def test_clamping_not_sticky(self):
        feb = add_period("2026-01-31", "monthly")
        self.assertEqual(feb, "2026-02-28")
        self.assertEqual(add_period(feb, "monthly"), "2026-03-28")

    def test_invalid_inputs(self):
        with self.assertRaises(ValidationError):
            add_period("2026-02-30", "monthly")
        with self.assertRaises(ValidationError):
            add_period("2026-01-01", "daily")
        with self.assertRaises(ValidationError):
            add_period("", "weekly")


class DocumentValidationTests(unittest.TestCase):
    def test_valid_document_defaults(self):
        doc = make_document(1)
        self.assertEqual(doc.number, "")
        self.assertEqual(doc.currency, "USD")
        self.assertEqual(doc.status, "draft")

    def test_kind_and_status_enums(self):
        for kind in ("quote", "invoice", "credit_note"):
            self.assertEqual(make_document(1, kind=kind).kind, kind)
        for status in ("draft", "sent", "accepted", "rejected",
                       "expired", "issued", "void"):
            self.assertEqual(make_document(1, status=status).status, status)
        # Derived states must never be stored.
        for bad in ("paid", "partially_paid", "overdue"):
            with self.assertRaises(ValidationError):
                make_document(1, status=bad)
        with self.assertRaises(ValidationError):
            make_document(1, kind="receipt")

    def test_number_format_and_prefix_match(self):
        self.assertEqual(
            make_document(1, number="INV-2026-0001").number, "INV-2026-0001")
        self.assertEqual(
            make_document(1, kind="quote", number="QTE-2026-10000").number,
            "QTE-2026-10000")
        for kwargs in ({"number": "INV-26-1"}, {"number": "XXX-2026-0001"},
                       {"number": "QTE-2026-0001"},  # wrong prefix for invoice
                       {"number": "inv-2026-0001"}, {"number": "INV-2026-001"}):
            with self.assertRaises(ValidationError, msg=str(kwargs)):
                make_document(1, **kwargs)

    def test_currency_rules(self):
        self.assertEqual(make_document(1, currency="ILS").currency, "ILS")
        for bad in ("usd", "US", "USDD", "U1D", "", "US "):
            with self.assertRaises(ValidationError, msg=bad):
                make_document(1, currency=bad)

    def test_dates_and_due_not_before_issue(self):
        doc = make_document(1, issue_date="2026-01-10", due_date="2026-01-10",
                            valid_until="2026-02-01", period_start="2026-01-01")
        self.assertEqual(doc.due_date, "2026-01-10")
        with self.assertRaises(ValidationError):
            make_document(1, issue_date="2026-01-10", due_date="2026-01-09")
        with self.assertRaises(ValidationError):
            make_document(1, issue_date="2026-02-30")
        # due without issue is allowed at domain level
        self.assertEqual(make_document(1, due_date="2026-01-01").due_date, "2026-01-01")

    def test_client_and_links_required_positive(self):
        with self.assertRaises(ValidationError):
            Document(kind="invoice", status="draft", client_id=None)
        with self.assertRaises(ValidationError):
            make_document(0)
        with self.assertRaises(ValidationError):
            make_document(1, source_document_id=-2)
        with self.assertRaises(ValidationError):
            make_document(1, recurring_template_id=True)

    def test_timestamps_must_be_utc_iso(self):
        doc = make_document(1, created_at="2026-01-01T10:00:00Z",
                            updated_at="2026-01-01T10:00:00.123456+00:00")
        self.assertTrue(doc.created_at.endswith("Z"))
        for bad in ("2026-01-01", "2026-01-01T10:00:00", "2026-01-01 10:00:00Z",
                    "2026-13-01T10:00:00Z"):
            with self.assertRaises(ValidationError, msg=bad):
                make_document(1, created_at=bad)


class PaymentAndTemplateValidationTests(unittest.TestCase):
    def test_payment_valid_and_bounds(self):
        pay = Payment(None, 1, 500, "bank_transfer", "2026-01-15", "REF-1")
        self.assertEqual(pay.amount_cents, 500)
        for kwargs in ({"amount_cents": 0}, {"amount_cents": -1},
                       {"amount_cents": 10**12 + 1}, {"amount_cents": True},
                       {"method": "bitcoin"}, {"paid_on": ""},
                       {"paid_on": "2026-02-30"}, {"reference": "x" * 201},
                       {"document_id": None}):
            base = {"document_id": 1, "amount_cents": 100,
                    "method": "cash", "paid_on": "2026-01-01"}
            base.update(kwargs)
            with self.assertRaises(ValidationError, msg=str(kwargs)):
                Payment(**base)

    def test_template_validation(self):
        tpl = RecurringTemplate(None, 1, "Monthly hosting", "monthly", "2026-02-01")
        self.assertEqual(tpl.currency, "USD")
        self.assertTrue(tpl.active)
        for kwargs in ({"frequency": "yearly"}, {"next_run": ""},
                       {"next_run": "01/02/2026"}, {"name": ""},
                       {"currency": "eur"}, {"payment_terms_days": 366},
                       {"active": 1}, {"client_id": None}):
            base = {"client_id": 1, "name": "T", "frequency": "weekly",
                    "next_run": "2026-02-01"}
            base.update(kwargs)
            with self.assertRaises(ValidationError, msg=str(kwargs)):
                RecurringTemplate(**base)

    def test_document_line_gross_consistency(self):
        line = DocumentLine(1, 2, 0, "Work", 1, 1000, 0, 1700, 1000, 170, 1170)
        self.assertEqual(line.gross_cents, 1170)
        with self.assertRaises(ValidationError):
            DocumentLine(1, 2, 0, "Work", 1, 1000, 0, 1700, 1000, 170, 9999)
        with self.assertRaises(ValidationError):
            DocumentLine(1, 2, -1, "Work", 1, 1000, 0, 0, 1000, 0, 1000)

    def test_recurring_line_validation(self):
        line = RecurringLine(None, None, 0, "Hosting", 1, 4999, 0, 1700)
        self.assertEqual(line.description, "Hosting")
        with self.assertRaises(ValidationError):
            RecurringLine(None, 1, 0, "Hosting", 0, 4999)


class StoreTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "test.db")
        self.store = Store.open(self.db_path)
        self.addCleanup(self.store.close)

    def add_client(self, **kwargs):
        return self.store.add_client(make_client(**kwargs))


class StoreClientTests(StoreTestBase):
    def test_client_crud_round_trip(self):
        saved = self.add_client(email="ops@example.com", phone="+1-555-0100",
                                address="1 Example Street", tax_id="TAX-1",
                                payment_terms_days=14, notes="Fictional client")
        self.assertIsNotNone(saved.id)
        fetched = self.store.get_client(saved.id)
        self.assertEqual(fetched, saved)
        updated = self.store.update_client(
            replace(saved, name="Renamed Example Ltd", payment_terms_days=7))
        self.assertEqual(self.store.get_client(saved.id), updated)
        self.assertEqual([c.id for c in self.store.list_clients()], [saved.id])
        self.store.delete_client(saved.id)
        self.assertEqual(self.store.list_clients(), [])
        with self.assertRaises(NotFoundError):
            self.store.get_client(saved.id)

    def test_client_not_found_and_bad_id(self):
        with self.assertRaises(NotFoundError):
            self.store.get_client(999)
        with self.assertRaises(NotFoundError):
            self.store.delete_client(999)
        with self.assertRaises(NotFoundError):
            self.store.update_client(make_client(id=999))
        with self.assertRaises(ValidationError):
            self.store.get_client("1")
        with self.assertRaises(ValidationError):
            self.store.get_client(True)
        with self.assertRaises(ValidationError):
            self.store.update_client(make_client())  # no id

    def test_delete_client_conflict_with_document(self):
        client = self.add_client()
        self.store.add_document(make_document(client.id), sample_lines())
        with self.assertRaises(ConflictError):
            self.store.delete_client(client.id)

    def test_delete_client_conflict_with_template(self):
        client = self.add_client()
        self.store.add_template(
            RecurringTemplate(None, client.id, "Monthly", "monthly", "2026-02-01"),
            sample_lines())
        with self.assertRaises(ConflictError):
            self.store.delete_client(client.id)


class StoreItemTests(StoreTestBase):
    def test_item_crud_and_sku_lookup(self):
        item = self.store.add_item(CatalogItem(None, "SVC-1", "Service", 12000, 1700))
        self.assertEqual(self.store.get_item(item.id), item)
        self.assertEqual(self.store.get_item_by_sku("SVC-1"), item)
        inactive = self.store.add_item(
            CatalogItem(None, "OLD-1", "Old", 100, active=False))
        self.assertEqual(len(self.store.list_items()), 2)
        self.assertEqual([i.sku for i in self.store.list_items(active_only=True)],
                         ["SVC-1"])
        updated = self.store.update_item(replace(item, unit_price_cents=13000))
        self.assertEqual(self.store.get_item(item.id).unit_price_cents, 13000)
        self.assertEqual(updated.sku, "SVC-1")
        self.store.delete_item(inactive.id)
        with self.assertRaises(NotFoundError):
            self.store.get_item_by_sku("OLD-1")
        with self.assertRaises(NotFoundError):
            self.store.delete_item(inactive.id)

    def test_duplicate_sku_conflict(self):
        self.store.add_item(CatalogItem(None, "DUP-1", "One", 100))
        with self.assertRaises(ConflictError):
            self.store.add_item(CatalogItem(None, "DUP-1", "Two", 200))
        other = self.store.add_item(CatalogItem(None, "DUP-2", "Two", 200))
        with self.assertRaises(ConflictError):
            self.store.update_item(replace(other, sku="DUP-1"))


class StoreDocumentTests(StoreTestBase):
    def test_document_round_trip_with_computed_lines(self):
        client = self.add_client()
        doc = self.store.add_document(
            make_document(client.id, currency="EUR", issue_date="2026-01-01",
                          due_date="2026-01-31", notes="Fictional"),
            sample_lines())
        self.assertIsNotNone(doc.id)
        self.assertTrue(doc.created_at.endswith("Z"))
        self.assertEqual(doc.created_at, doc.updated_at)
        self.assertEqual(self.store.get_document(doc.id), doc)
        lines = self.store.get_lines(doc.id)
        self.assertEqual([line.position for line in lines], [0, 1])
        # Line 1: net 27000 tax 4590 gross 31590 (hand-checked above).
        self.assertEqual(
            (lines[0].net_cents, lines[0].tax_cents, lines[0].gross_cents),
            (27000, 4590, 31590))
        # Line 2: net 4999 tax 850 gross 5849.
        self.assertEqual(
            (lines[1].net_cents, lines[1].tax_cents, lines[1].gross_cents),
            (4999, 850, 5849))
        self.assertTrue(all(line.document_id == doc.id for line in lines))

    def test_list_documents_filters(self):
        client_a = self.add_client(name="Client A")
        client_b = self.add_client(name="Client B")
        self.store.add_document(make_document(client_a.id, kind="quote"), sample_lines())
        self.store.add_document(
            make_document(client_a.id, status="issued", number="INV-2026-0001"),
            sample_lines())
        self.store.add_document(make_document(client_b.id), sample_lines())
        self.assertEqual(len(self.store.list_documents()), 3)
        self.assertEqual(len(self.store.list_documents(kind="quote")), 1)
        self.assertEqual(len(self.store.list_documents(status="issued")), 1)
        self.assertEqual(len(self.store.list_documents(client_id=client_a.id)), 2)
        self.assertEqual(
            len(self.store.list_documents(kind="invoice", client_id=client_b.id)), 1)
        with self.assertRaises(ValidationError):
            self.store.list_documents(kind="receipt")
        with self.assertRaises(ValidationError):
            self.store.list_documents(status="paid")

    def test_add_document_missing_references(self):
        with self.assertRaises(NotFoundError):
            self.store.add_document(make_document(999), sample_lines())
        client = self.add_client()
        with self.assertRaises(NotFoundError):
            self.store.add_document(
                make_document(client.id, source_document_id=999), sample_lines())
        with self.assertRaises(NotFoundError):
            self.store.add_document(
                make_document(client.id, recurring_template_id=999,
                              period_start="2026-01-01"), sample_lines())

    def test_duplicate_number_conflict_but_empty_numbers_ok(self):
        client = self.add_client()
        self.store.add_document(make_document(client.id), sample_lines())  # draft ""
        self.store.add_document(make_document(client.id), sample_lines())  # draft ""
        self.store.add_document(
            make_document(client.id, status="issued", number="INV-2026-0001"),
            sample_lines())
        with self.assertRaises(ConflictError):
            self.store.add_document(
                make_document(client.id, status="issued", number="INV-2026-0001"),
                sample_lines())

    def test_recurring_period_unique(self):
        client = self.add_client()
        template = self.store.add_template(
            RecurringTemplate(None, client.id, "Monthly", "monthly", "2026-02-01"),
            sample_lines())
        self.store.add_document(
            make_document(client.id, recurring_template_id=template.id,
                          period_start="2026-01-01"), sample_lines())
        with self.assertRaises(ConflictError):
            self.store.add_document(
                make_document(client.id, recurring_template_id=template.id,
                              period_start="2026-01-01"), sample_lines())
        # A different period for the same template is fine.
        self.store.add_document(
            make_document(client.id, recurring_template_id=template.id,
                          period_start="2026-02-01"), sample_lines())

    def test_replace_lines(self):
        client = self.add_client()
        doc = self.store.add_document(make_document(client.id), sample_lines())
        new_lines = self.store.replace_lines(
            doc.id, [LineInput("Only line", 1, 1000, tax_bps=1000)])
        self.assertEqual(len(new_lines), 1)
        self.assertEqual(new_lines[0].position, 0)
        self.assertEqual(new_lines[0].gross_cents, 1100)
        self.assertEqual(self.store.get_lines(doc.id), new_lines)
        with self.assertRaises(NotFoundError):
            self.store.replace_lines(999, sample_lines())
        with self.assertRaises(ValidationError):
            self.store.replace_lines(doc.id, ["not a line"])

    def test_update_document(self):
        client = self.add_client()
        doc = self.store.add_document(make_document(client.id), sample_lines())
        updated = self.store.update_document(
            replace(doc, status="issued", number="INV-2026-0007",
                    issue_date="2026-01-02", due_date="2026-02-01"))
        fetched = self.store.get_document(doc.id)
        self.assertEqual(fetched.status, "issued")
        self.assertEqual(fetched.number, "INV-2026-0007")
        self.assertEqual(fetched.created_at, doc.created_at)
        self.assertEqual(updated.updated_at, fetched.updated_at)
        with self.assertRaises(NotFoundError):
            self.store.update_document(make_document(client.id, id=999))

    def test_delete_document_cascades_lines_and_payments(self):
        client = self.add_client()
        doc = self.store.add_document(make_document(client.id), sample_lines())
        self.store.add_payment(Payment(None, doc.id, 1000, "cash", "2026-01-05"))
        self.store.delete_document(doc.id)
        with self.assertRaises(NotFoundError):
            self.store.get_document(doc.id)
        with self.assertRaises(NotFoundError):
            self.store.get_lines(doc.id)
        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM document_lines").fetchone()[0], 0)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0], 0)
        finally:
            conn.close()
        with self.assertRaises(NotFoundError):
            self.store.delete_document(doc.id)

    def test_delete_source_clears_link_on_referencing_document(self):
        client = self.add_client()
        quote = self.store.add_document(
            make_document(client.id, kind="quote", status="accepted",
                          number="QTE-2026-0001"), sample_lines())
        invoice = self.store.add_document(
            make_document(client.id, source_document_id=quote.id), sample_lines())
        self.store.delete_document(quote.id)
        self.assertIsNone(self.store.get_document(invoice.id).source_document_id)

    def test_get_lines_missing_document(self):
        with self.assertRaises(NotFoundError):
            self.store.get_lines(999)


class StorePaymentTests(StoreTestBase):
    def test_payment_round_trip_and_delete(self):
        client = self.add_client()
        doc = self.store.add_document(make_document(client.id), sample_lines())
        first = self.store.add_payment(
            Payment(None, doc.id, 1000, "card", "2026-01-10", "REF-A"))
        second = self.store.add_payment(
            Payment(None, doc.id, 2000, "cash", "2026-01-05"))
        payments = self.store.list_payments(doc.id)
        # Ordered by paid_on, then id.
        self.assertEqual([p.id for p in payments], [second.id, first.id])
        self.store.delete_payment(first.id)
        self.assertEqual([p.id for p in self.store.list_payments(doc.id)], [second.id])
        with self.assertRaises(NotFoundError):
            self.store.delete_payment(first.id)

    def test_payment_missing_document(self):
        with self.assertRaises(NotFoundError):
            self.store.add_payment(Payment(None, 999, 100, "cash", "2026-01-01"))
        with self.assertRaises(NotFoundError):
            self.store.list_payments(999)


class StoreTemplateTests(StoreTestBase):
    def test_template_round_trip(self):
        client = self.add_client()
        template = self.store.add_template(
            RecurringTemplate(None, client.id, "Weekly retainer", "weekly",
                              "2026-01-05", currency="EUR",
                              payment_terms_days=14, notes="Fictional"),
            sample_lines())
        self.assertEqual(self.store.get_template(template.id), template)
        lines = self.store.get_template_lines(template.id)
        self.assertEqual([line.position for line in lines], [0, 1])
        self.assertEqual(lines[0].description, "Consulting hour")
        self.assertTrue(all(line.template_id == template.id for line in lines))
        self.assertEqual(len(self.store.list_templates(active_only=True)), 1)
        updated = self.store.update_template(
            replace(template, next_run="2026-01-12", active=False))
        self.assertEqual(self.store.get_template(template.id), updated)
        self.assertEqual(self.store.list_templates(active_only=True), [])

    def test_template_accepts_recurring_lines(self):
        client = self.add_client()
        template = self.store.add_template(
            RecurringTemplate(None, client.id, "Monthly", "monthly", "2026-02-01"),
            [RecurringLine(None, None, 99, "Hosting", 1, 4999, 0, 1700)])
        lines = self.store.get_template_lines(template.id)
        self.assertEqual(lines[0].position, 0)  # reassigned from list order

    def test_template_missing_client_and_not_found(self):
        with self.assertRaises(NotFoundError):
            self.store.add_template(
                RecurringTemplate(None, 999, "T", "weekly", "2026-01-05"),
                sample_lines())
        with self.assertRaises(NotFoundError):
            self.store.get_template(999)
        with self.assertRaises(NotFoundError):
            self.store.get_template_lines(999)
        with self.assertRaises(NotFoundError):
            self.store.delete_template(999)

    def test_delete_template_cascades_lines_keeps_documents(self):
        client = self.add_client()
        template = self.store.add_template(
            RecurringTemplate(None, client.id, "Monthly", "monthly", "2026-02-01"),
            sample_lines())
        doc = self.store.add_document(
            make_document(client.id, recurring_template_id=template.id,
                          period_start="2026-01-01"), sample_lines())
        self.store.delete_template(template.id)
        with self.assertRaises(NotFoundError):
            self.store.get_template(template.id)
        kept = self.store.get_document(doc.id)
        self.assertIsNone(kept.recurring_template_id)
        self.assertEqual(kept.period_start, "2026-01-01")
        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM recurring_lines").fetchone()[0], 0)
        finally:
            conn.close()


class StoreTransactionTests(StoreTestBase):
    def test_rollback_on_exception(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.add_client()
                raise RuntimeError("boom")
        self.assertEqual(self.store.list_clients(), [])

    def test_commit_on_success(self):
        with self.store.transaction():
            client = self.add_client()
        self.assertEqual(self.store.get_client(client.id).name, client.name)

    def test_nested_savepoint_rollback_only_inner(self):
        with self.store.transaction():
            outer = self.add_client(name="Outer Client")
            with self.assertRaises(RuntimeError):
                with self.store.transaction():
                    self.add_client(name="Inner Client")
                    raise RuntimeError("inner boom")
            # Outer transaction is still usable after inner rollback.
            self.add_client(name="Second Outer Client")
        names = [c.name for c in self.store.list_clients()]
        self.assertEqual(names, ["Outer Client", "Second Outer Client"])
        self.assertEqual(outer.name, "Outer Client")

    def test_nested_exception_propagating_rolls_back_all(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.add_client(name="Outer Client")
                with self.store.transaction():
                    self.add_client(name="Inner Client")
                    raise RuntimeError("boom")
        self.assertEqual(self.store.list_clients(), [])

    def test_failed_mutation_inside_transaction_keeps_outer_work(self):
        # A ConflictError from a nested mutating method rolls back only
        # that method (savepoint), not the caller's earlier work.
        self.store.add_item(CatalogItem(None, "SKU-1", "One", 100))
        with self.store.transaction():
            self.add_client(name="Kept Client")
            with self.assertRaises(ConflictError):
                self.store.add_item(CatalogItem(None, "SKU-1", "Dup", 200))
        self.assertEqual([c.name for c in self.store.list_clients()], ["Kept Client"])
        self.assertEqual(len(self.store.list_items()), 1)


class AllocateNumberTests(StoreTestBase):
    def test_sequence_per_kind_and_year(self):
        self.assertEqual(self.store.allocate_number("invoice", 2026), "INV-2026-0001")
        self.assertEqual(self.store.allocate_number("invoice", 2026), "INV-2026-0002")
        self.assertEqual(self.store.allocate_number("quote", 2026), "QTE-2026-0001")
        self.assertEqual(
            self.store.allocate_number("credit_note", 2026), "CRN-2026-0001")
        self.assertEqual(self.store.allocate_number("invoice", 2027), "INV-2027-0001")
        self.assertEqual(self.store.allocate_number("invoice", 2026), "INV-2026-0003")

    def test_allocate_validation(self):
        with self.assertRaises(ValidationError):
            self.store.allocate_number("receipt", 2026)
        with self.assertRaises(ValidationError):
            self.store.allocate_number("invoice", "2026")
        with self.assertRaises(ValidationError):
            self.store.allocate_number("invoice", True)
        with self.assertRaises(ValidationError):
            self.store.allocate_number("invoice", 10000)

    def test_allocate_inside_rolled_back_transaction_reuses_number(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                number = self.store.allocate_number("invoice", 2026)
                self.assertEqual(number, "INV-2026-0001")
                raise RuntimeError("boom")
        self.assertEqual(self.store.allocate_number("invoice", 2026), "INV-2026-0001")

    def test_sequence_grows_past_9999(self):
        self.store.allocate_number("invoice", 2026)
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "UPDATE sequences SET next_value = 10000"
                " WHERE kind = 'invoice' AND year = 2026")
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(
            self.store.allocate_number("invoice", 2026), "INV-2026-10000")
        self.assertEqual(
            self.store.allocate_number("invoice", 2026), "INV-2026-10001")

    def test_concurrent_allocate_unique_numbers(self):
        per_thread = 25
        thread_count = 8
        results = []
        errors = []
        lock = threading.Lock()

        def worker():
            try:
                local = [self.store.allocate_number("invoice", 2026)
                         for _ in range(per_thread)]
                with lock:
                    results.extend(local)
            except Exception as exc:  # pragma: no cover - failure path
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(thread_count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), per_thread * thread_count)
        self.assertEqual(len(set(results)), per_thread * thread_count)
        expected = {f"INV-2026-{n:04d}"
                    for n in range(1, per_thread * thread_count + 1)}
        self.assertEqual(set(results), expected)


class AuditLogTests(StoreTestBase):
    def _audit_rows(self):
        conn = sqlite3.connect(self.db_path)
        try:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(audit_log)")]
            rows = conn.execute(
                "SELECT table_name, record_id, action, created_at"
                " FROM audit_log ORDER BY id").fetchall()
            return columns, rows
        finally:
            conn.close()

    def test_audit_columns_and_no_values(self):
        secret_name = "Very Secret Bakery Name"
        client = self.add_client(name=secret_name, email="secret@example.com",
                                 tax_id="SECRET-TAX-ID")
        self.store.update_client(replace(client, name="Renamed Secret Bakery"))
        item = self.store.add_item(CatalogItem(None, "SKU-9", "Secret Item", 12345))
        self.store.delete_item(item.id)
        columns, rows = self._audit_rows()
        self.assertEqual(
            columns, ["id", "table_name", "record_id", "action", "created_at"])
        self.assertEqual(
            [(row[0], row[2]) for row in rows],
            [("clients", "insert"), ("clients", "update"),
             ("catalog_items", "insert"), ("catalog_items", "delete")])
        self.assertEqual(rows[0][1], client.id)
        blob = repr(rows)
        for leaked in (secret_name, "secret@example.com", "SECRET-TAX-ID",
                       "Secret Item", "12345", "SKU-9"):
            self.assertNotIn(leaked, blob)

    def test_audit_rolled_back_with_transaction(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.add_client()
                raise RuntimeError("boom")
        _, rows = self._audit_rows()
        self.assertEqual(rows, [])

    def test_audit_method_validation(self):
        with self.assertRaises(ValidationError):
            self.store.audit("clients; DROP TABLE clients", 1, "insert")
        with self.assertRaises(ValidationError):
            self.store.audit("clients", 1, "insert; DROP")
        with self.assertRaises(ValidationError):
            self.store.audit("clients", True, "insert")


class StoreSchemaAndLifecycleTests(StoreTestBase):
    def test_foreign_keys_enforced_in_schema(self):
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO payments"
                    " (document_id, amount_cents, method, paid_on)"
                    " VALUES (999, 100, 'cash', '2026-01-01')")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO documents (kind, status, client_id)"
                    " VALUES ('invoice', 'paid', 1)")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO clients (name, payment_terms_days)"
                    " VALUES ('X', 9999)")
        finally:
            conn.close()

    def test_wal_mode_and_persistence(self):
        client = self.add_client()
        conn = sqlite3.connect(self.db_path)
        try:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(mode.lower(), "wal")
        self.store.close()
        with Store.open(self.db_path) as reopened:
            self.assertEqual(reopened.get_client(client.id).name, client.name)

    def test_memory_store_and_context_manager(self):
        with Store(":memory:") as store:
            client = store.add_client(make_client())
            self.assertEqual(store.get_client(client.id).id, client.id)
        with self.assertRaises(StoreError):
            store.list_clients()

    def test_close_idempotent_and_use_after_close(self):
        store = Store(":memory:")
        store.close()
        store.close()
        with self.assertRaises(StoreError):
            store.add_client(make_client())
        with self.assertRaises(StoreError):
            with store.transaction():
                pass

    def test_sql_injection_attempt_is_stored_as_data(self):
        nasty = "Robert'); DROP TABLE clients;--"
        client = self.add_client(name=nasty)
        self.assertEqual(self.store.get_client(client.id).name, nasty)
        self.assertEqual(len(self.store.list_clients()), 1)

    def test_explicit_id_insert_and_duplicate_conflict(self):
        saved = self.store.add_client(make_client(id=42))
        self.assertEqual(saved.id, 42)
        with self.assertRaises(ConflictError):
            self.store.add_client(make_client(id=42, name="Other Client"))


if __name__ == "__main__":
    unittest.main()
