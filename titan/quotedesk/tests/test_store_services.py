import os
import tempfile
import unittest
from datetime import date, timedelta
from decimal import Decimal

from quotedesk.errors import NotFoundError, StateError, ValidationError
from quotedesk.services import QuoteService
from quotedesk.store import Store

D = Decimal
TODAY = date(2026, 12, 19)


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.svc = QuoteService(self.store)

    def tearDown(self):
        self.store.close()

    def make_quote(self, **kw):
        kw.setdefault("client_name", "Dana Levi")
        kw.setdefault("items", [{"description": "Job", "quantity": 1,
                                 "unit_price": "1000"}])
        kw.setdefault("issue_date", TODAY)
        return self.svc.create_quote(**kw)


class ProfileCatalogTests(ServiceTestCase):
    def test_profile_defaults(self):
        p = self.svc.profile()
        self.assertEqual(p["number_prefix"], "QD")
        self.assertEqual(p["default_vat_rate"], "18")

    def test_set_profile(self):
        self.svc.set_profile(business_name="Or Electric",
                             dealer_number="512345678", phone="050-1234567")
        p = self.svc.profile()
        self.assertEqual(p["business_name"], "Or Electric")

    def test_set_profile_bad_dealer(self):
        with self.assertRaises(ValidationError):
            self.svc.set_profile(dealer_number="xyz")

    def test_set_profile_bad_prefix(self):
        with self.assertRaises(ValidationError):
            self.svc.set_profile(number_prefix="Q D")

    def test_catalog_add_and_list(self):
        self.svc.add_catalog_item("Visit", "350", category="Electric",
                                  unit="visit")
        items = self.store.list_catalog()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["unit_price"], D("350.00"))

    def test_catalog_search(self):
        self.svc.add_catalog_item("Visit", "350")
        self.svc.add_catalog_item("Paint room", "1800")
        self.assertEqual(len(self.store.list_catalog(search="Paint")), 1)

    def test_catalog_update_price(self):
        item = self.svc.add_catalog_item("Visit", "350")
        updated = self.svc.update_catalog_item(item["id"], unit_price="400")
        self.assertEqual(updated["unit_price"], D("400.00"))

    def test_catalog_deactivate_hides_from_list(self):
        item = self.svc.add_catalog_item("Visit", "350")
        self.svc.update_catalog_item(item["id"], active=False)
        self.assertEqual(self.store.list_catalog(), [])
        self.assertEqual(len(self.store.list_catalog(include_inactive=True)), 1)

    def test_catalog_delete(self):
        item = self.svc.add_catalog_item("Visit", "350")
        self.store.delete_catalog_item(item["id"])
        with self.assertRaises(NotFoundError):
            self.store.get_catalog_item(item["id"])

    def test_catalog_missing_raises(self):
        with self.assertRaises(NotFoundError):
            self.store.get_catalog_item(999)

    def test_catalog_negative_price_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_catalog_item("Visit", "-5")


class QuoteCreationTests(ServiceTestCase):
    def test_create_free_text_quote_totals(self):
        q = self.make_quote()
        self.assertEqual(q["number"], "QD-2026-0001")
        self.assertEqual(q["grand_total"], D("1180.00"))
        self.assertEqual(q["status"], "draft")

    def test_numbering_increments(self):
        self.make_quote()
        q2 = self.make_quote()
        self.assertEqual(q2["number"], "QD-2026-0002")

    def test_numbering_per_year(self):
        self.make_quote(issue_date=date(2025, 6, 1))
        q = self.make_quote(issue_date=date(2026, 1, 1))
        self.assertEqual(q["number"], "QD-2026-0001")

    def test_numbering_custom_prefix(self):
        self.svc.set_profile(number_prefix="OR")
        self.assertTrue(self.make_quote()["number"].startswith("OR-2026-"))

    def test_create_from_catalog(self):
        item = self.svc.add_catalog_item("Visit", "350", unit="visit")
        q = self.make_quote(items=[{"catalog_id": item["id"], "quantity": 2}])
        self.assertEqual(q["items"][0]["description"], "Visit")
        self.assertEqual(q["subtotal"], D("700.00"))

    def test_catalog_price_snapshot(self):
        item = self.svc.add_catalog_item("Visit", "350")
        q = self.make_quote(items=[{"catalog_id": item["id"], "quantity": 1}])
        self.svc.update_catalog_item(item["id"], unit_price="999")
        again = self.store.get_quote(q["id"])
        self.assertEqual(again["items"][0]["unit_price"], D("350.00"))

    def test_inactive_catalog_item_rejected(self):
        item = self.svc.add_catalog_item("Visit", "350")
        self.svc.update_catalog_item(item["id"], active=False)
        with self.assertRaises(ValidationError):
            self.make_quote(items=[{"catalog_id": item["id"], "quantity": 1}])

    def test_missing_catalog_item_rejected(self):
        with self.assertRaises(NotFoundError):
            self.make_quote(items=[{"catalog_id": 42, "quantity": 1}])

    def test_client_name_required(self):
        with self.assertRaises(ValidationError):
            self.make_quote(client_name="  ")

    def test_no_items_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_quote(items=[])

    def test_default_validity_30_days(self):
        q = self.make_quote()
        self.assertEqual(q["valid_until"], TODAY + timedelta(days=30))

    def test_custom_validity(self):
        q = self.make_quote(validity_days=14)
        self.assertEqual(q["valid_until"], TODAY + timedelta(days=14))

    def test_valid_until_before_issue_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_quote(valid_until=TODAY - timedelta(days=1))

    def test_default_payment_terms_from_profile(self):
        self.svc.set_profile(default_payment_terms="Net 30")
        self.assertEqual(self.make_quote()["payment_terms"], "Net 30")

    def test_discount_percent_stored(self):
        q = self.make_quote(discount_percent=10)
        self.assertEqual(q["discount_total"], D("100.00"))
        self.assertEqual(q["grand_total"], D("1062.00"))

    def test_vat_included_quote(self):
        q = self.make_quote(items=[{"description": "Job", "quantity": 1,
                                    "unit_price": "1180"}],
                            vat_included=True)
        self.assertEqual(q["net_total"], D("1000.00"))
        self.assertEqual(q["grand_total"], D("1180.00"))

    def test_create_as_sent_sets_sent_date(self):
        q = self.make_quote(status="sent")
        self.assertEqual(q["sent_date"], TODAY)

    def test_create_as_approved_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_quote(status="approved")

    def test_get_by_number(self):
        q = self.make_quote()
        self.assertEqual(self.store.get_quote(q["number"])["id"], q["id"])

    def test_get_missing_quote(self):
        with self.assertRaises(NotFoundError):
            self.store.get_quote("QD-2026-9999")

    def test_list_filter_status_and_search(self):
        self.make_quote(status="sent")
        self.make_quote(client_name="Other Person")
        self.assertEqual(len(self.store.list_quotes(status="sent")), 1)
        self.assertEqual(len(self.store.list_quotes(search="Other")), 1)

    def test_delete_quote_cascades_items(self):
        q = self.make_quote()
        self.store.delete_quote(q["id"])
        self.assertEqual(self.store.count_quotes(), 0)

    def test_duplicate_quote_new_number_draft(self):
        q = self.make_quote(status="sent", discount_percent=5)
        dup = self.svc.duplicate_quote(q["id"], issue_date=TODAY)
        self.assertNotEqual(dup["number"], q["number"])
        self.assertEqual(dup["status"], "draft")
        self.assertEqual(dup["grand_total"], q["grand_total"])


class StatusReminderDashboardTests(ServiceTestCase):
    def test_status_flow_records_dates(self):
        q = self.make_quote()
        q = self.svc.set_status(q["id"], "sent", today=TODAY)
        self.assertEqual(q["sent_date"], TODAY)
        q = self.svc.set_status(q["id"], "approved",
                                today=TODAY + timedelta(days=2))
        self.assertEqual(q["decided_date"], TODAY + timedelta(days=2))

    def test_illegal_transition(self):
        q = self.make_quote()
        with self.assertRaises(StateError):
            self.svc.set_status(q["id"], "approved")

    def test_reminders_lists_old_sent(self):
        self.make_quote(status="sent", issue_date=TODAY - timedelta(days=10))
        self.make_quote(status="sent", issue_date=TODAY - timedelta(days=2),
                        client_name="Recent")
        due = self.svc.reminders(7, today=TODAY)
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0]["days_waiting"], 10)

    def test_reminders_exclude_approved(self):
        q = self.make_quote(status="sent",
                            issue_date=TODAY - timedelta(days=10))
        self.svc.set_status(q["id"], "approved", today=TODAY)
        self.assertEqual(self.svc.reminders(7, today=TODAY), [])

    def test_reminders_sorted_oldest_first(self):
        self.make_quote(status="sent", issue_date=TODAY - timedelta(days=8),
                        client_name="A")
        self.make_quote(status="sent", issue_date=TODAY - timedelta(days=20),
                        client_name="B")
        due = self.svc.reminders(7, today=TODAY)
        self.assertEqual([d["client_name"] for d in due], ["B", "A"])

    def test_dashboard_counts_and_sums(self):
        self.make_quote(status="sent")
        q = self.make_quote(status="sent", client_name="B")
        self.svc.set_status(q["id"], "approved", today=TODAY)
        d = self.svc.dashboard(today=TODAY)
        self.assertEqual(d["total_quotes"], 2)
        self.assertEqual(d["approved_total"], D("1180.00"))
        self.assertEqual(d["pending_total"], D("1180.00"))
        self.assertEqual(d["conversion_percent"], D("100.00"))

    def test_dashboard_empty(self):
        d = self.svc.dashboard(today=TODAY)
        self.assertEqual(d["total_quotes"], 0)
        self.assertIsNone(d["conversion_percent"])

    def test_report_by_month(self):
        self.make_quote(issue_date=date(2026, 11, 5))
        self.make_quote(issue_date=date(2026, 12, 5))
        report = self.svc.report(today=TODAY)
        self.assertEqual(sorted(report["by_month"]), ["2026-11", "2026-12"])

    def test_seed_demo(self):
        result = self.svc.seed_demo(today=TODAY)
        self.assertEqual(result["catalog_items"], 9)
        self.assertEqual(len(result["quotes"]), 5)
        self.assertEqual(len(self.svc.reminders(7, today=TODAY)), 2)

    def test_seed_demo_twice_refused(self):
        self.svc.seed_demo(today=TODAY)
        with self.assertRaises(ValidationError):
            self.svc.seed_demo(today=TODAY)


class PersistenceTests(unittest.TestCase):
    def test_file_store_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "q.db")
            store = Store(path)
            svc = QuoteService(store)
            svc.create_quote(client_name="Dana", issue_date=TODAY,
                             items=[{"description": "Job", "quantity": 1,
                                     "unit_price": "100"}])
            store.close()
            store2 = Store(path)
            quotes = store2.list_quotes()
            self.assertEqual(len(quotes), 1)
            self.assertEqual(quotes[0]["grand_total"], D("118.00"))
            store2.close()

    def test_numbering_survives_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "q.db")
            for _ in range(2):
                store = Store(path)
                QuoteService(store).create_quote(
                    client_name="Dana", issue_date=TODAY,
                    items=[{"description": "Job", "quantity": 1,
                            "unit_price": "100"}])
                store.close()
            store = Store(path)
            numbers = sorted(q["number"] for q in store.list_quotes())
            self.assertEqual(numbers, ["QD-2026-0001", "QD-2026-0002"])
            store.close()


if __name__ == "__main__":
    unittest.main()
