import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from clientback.errors import ConflictError, NotFoundError, ValidationError
from clientback.services import ClientBackService
from clientback.store import Store

TODAY = date(2026, 12, 19)


def make_service():
    store = Store(":memory:")
    store.init_schema()
    return store, ClientBackService(store)


def add_client_with_visits(svc, name="דנה דוגמה", days_ago=(70, 49, 28),
                           treatment="לק ג'ל", cents=18000, birthday=None):
    client = svc.add_client(name, "050-0000001", birthday, today=TODAY)
    for d in days_ago:
        svc.add_visit(client.id, TODAY - timedelta(days=d), treatment, cents,
                      today=TODAY)
    return client


class TestStore(unittest.TestCase):
    def setUp(self):
        self.store, self.svc = make_service()

    def tearDown(self):
        self.store.close()

    def test_add_and_get_client(self):
        c = self.store.add_client("דנה", "050-1", date(1990, 5, 1))
        self.assertEqual(self.store.get_client(c.id).name, "דנה")
        self.assertEqual(self.store.get_client(c.id).birthday, date(1990, 5, 1))

    def test_get_missing_client_raises(self):
        with self.assertRaises(NotFoundError):
            self.store.get_client(999)

    def test_find_missing_returns_none(self):
        self.assertIsNone(self.store.find_client(999))

    def test_list_clients_sorted_by_name(self):
        self.store.add_client("תמר")
        self.store.add_client("אביב")
        self.assertEqual([c.name for c in self.store.list_clients()],
                         ["אביב", "תמר"])

    def test_search_clients(self):
        self.store.add_client("דנה לוי", "050-1111111")
        self.store.add_client("נועה כהן", "052-2222222")
        self.assertEqual(len(self.store.list_clients("דנה")), 1)
        self.assertEqual(len(self.store.list_clients("052")), 1)
        self.assertEqual(len(self.store.list_clients("אין")), 0)

    def test_update_client(self):
        c = self.store.add_client("דנה")
        from clientback.domain import Client
        self.store.update_client(Client(c.id, "דנה לוי", "050-9", None))
        self.assertEqual(self.store.get_client(c.id).name, "דנה לוי")

    def test_delete_client_cascades(self):
        c = add_client_with_visits(self.svc)
        self.svc.mark_sent(c.id, "winback", TODAY)
        self.store.delete_client(c.id)
        self.assertEqual(self.store.count_clients(), 0)
        self.assertEqual(self.store.count_visits(), 0)
        self.assertEqual(self.store.count_messages(), 0)

    def test_delete_missing_client_raises(self):
        with self.assertRaises(NotFoundError):
            self.store.delete_client(42)

    def test_add_visit_unknown_client_raises(self):
        with self.assertRaises(NotFoundError):
            self.store.add_visit(42, TODAY, "טיפול", 100)

    def test_visits_sorted_by_day(self):
        c = self.store.add_client("דנה")
        self.store.add_visit(c.id, TODAY, "ב", 100)
        self.store.add_visit(c.id, TODAY - timedelta(days=5), "א", 100)
        self.assertEqual([v.treatment for v in self.store.list_visits(c.id)],
                         ["א", "ב"])

    def test_delete_visit(self):
        c = self.store.add_client("דנה")
        v = self.store.add_visit(c.id, TODAY, "טיפול", 100)
        self.store.delete_visit(v.id)
        self.assertEqual(self.store.count_visits(), 0)

    def test_persistence_across_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "cb.db")
            store = Store(path)
            store.init_schema()
            store.add_client("דנה דוגמה", "050-0000001")
            store.close()
            reopened = Store(path)
            reopened.init_schema()
            self.assertEqual(reopened.count_clients(), 1)
            reopened.close()

    def test_is_empty(self):
        self.assertTrue(self.store.is_empty())
        self.store.add_client("דנה")
        self.assertFalse(self.store.is_empty())


class TestServices(unittest.TestCase):
    def setUp(self):
        self.store, self.svc = make_service()

    def tearDown(self):
        self.store.close()

    def test_add_client_validates(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("", today=TODAY)
        with self.assertRaises(ValidationError):
            self.svc.add_client("דנה", "bad phone!", today=TODAY)

    def test_add_visit_validates_future(self):
        c = self.svc.add_client("דנה", today=TODAY)
        with self.assertRaises(ValidationError):
            self.svc.add_visit(c.id, TODAY + timedelta(days=1), "טיפול", 100,
                               today=TODAY)

    def test_add_visit_negative_amount(self):
        c = self.svc.add_client("דנה", today=TODAY)
        with self.assertRaises(ValidationError):
            self.svc.add_visit(c.id, TODAY, "טיפול", -1, today=TODAY)

    def test_due_list_includes_overdue(self):
        c = add_client_with_visits(self.svc)  # every 21, last 28 ago
        due = self.svc.due_list(TODAY)
        self.assertEqual([e.client.id for e in due], [c.id])
        self.assertIn("דנה", due[0].message)

    def test_due_list_excludes_active(self):
        add_client_with_visits(self.svc, days_ago=(28, 7))
        self.assertEqual(self.svc.due_list(TODAY), [])

    def test_due_list_excludes_single_visit(self):
        add_client_with_visits(self.svc, days_ago=(300,))
        self.assertEqual(self.svc.due_list(TODAY), [])

    def test_due_list_sorted_most_overdue_first(self):
        add_client_with_visits(self.svc, "א דוגמה", days_ago=(70, 49, 28))
        add_client_with_visits(self.svc, "ב דוגמה", days_ago=(120, 99, 78))
        due = self.svc.due_list(TODAY)
        self.assertEqual(due[0].client.name, "ב דוגמה")

    def test_due_list_hides_recently_messaged(self):
        c = add_client_with_visits(self.svc)
        self.svc.mark_sent(c.id, "winback", TODAY)
        self.assertEqual(self.svc.due_list(TODAY), [])

    def test_due_list_include_messaged_flag(self):
        c = add_client_with_visits(self.svc)
        self.svc.mark_sent(c.id, "winback", TODAY)
        self.assertEqual(len(self.svc.due_list(TODAY, include_messaged=True)), 1)

    def test_due_list_reappears_after_cooldown(self):
        c = add_client_with_visits(self.svc)
        self.svc.mark_sent(c.id, "winback", TODAY - timedelta(days=31))
        self.assertEqual(len(self.svc.due_list(TODAY)), 1)

    def test_birthday_message_does_not_hide_from_due(self):
        c = add_client_with_visits(self.svc)
        self.svc.mark_sent(c.id, "birthday", TODAY)
        self.assertEqual(len(self.svc.due_list(TODAY)), 1)

    def test_birthdays_this_week(self):
        add_client_with_visits(self.svc, birthday=date(1990, 12, 22),
                               days_ago=(7, 1))
        entries = self.svc.birthdays(TODAY, 7)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].info.days_until, 3)
        self.assertFalse(entries[0].already_messaged)

    def test_birthdays_marks_already_greeted(self):
        c = add_client_with_visits(self.svc, birthday=date(1990, 12, 22),
                                   days_ago=(7, 1))
        self.svc.mark_sent(c.id, "birthday", TODAY)
        self.assertTrue(self.svc.birthdays(TODAY, 7)[0].already_messaged)

    def test_mark_sent_stores_generated_text(self):
        c = add_client_with_visits(self.svc)
        msg = self.svc.mark_sent(c.id, "winback", TODAY)
        self.assertIn("דנה", msg.text)
        self.assertEqual(self.store.count_messages(), 1)

    def test_mark_sent_duplicate_blocked(self):
        c = add_client_with_visits(self.svc)
        self.svc.mark_sent(c.id, "winback", TODAY)
        with self.assertRaises(ConflictError):
            self.svc.mark_sent(c.id, "winback", TODAY + timedelta(days=1))

    def test_mark_sent_force_allows_duplicate(self):
        c = add_client_with_visits(self.svc)
        self.svc.mark_sent(c.id, "winback", TODAY)
        self.svc.mark_sent(c.id, "winback", TODAY, force=True)
        self.assertEqual(self.store.count_messages(), 2)

    def test_mark_sent_other_kind_allowed(self):
        c = add_client_with_visits(self.svc)
        self.svc.mark_sent(c.id, "winback", TODAY)
        self.svc.mark_sent(c.id, "birthday", TODAY)
        self.assertEqual(self.store.count_messages(), 2)

    def test_mark_sent_unknown_client(self):
        with self.assertRaises(NotFoundError):
            self.svc.mark_sent(999, "winback", TODAY)

    def test_mark_sent_bad_kind(self):
        c = add_client_with_visits(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.mark_sent(c.id, "promo", TODAY)

    def test_message_text(self):
        c = add_client_with_visits(self.svc)
        self.assertIn("לק ג'ל", self.svc.message_text(c.id, "winback"))

    def test_return_stats_after_visit(self):
        c = add_client_with_visits(self.svc)
        self.svc.mark_sent(c.id, "winback", TODAY - timedelta(days=10))
        self.svc.add_visit(c.id, TODAY - timedelta(days=2), "לק ג'ל", 18000,
                           today=TODAY)
        stats = self.svc.return_stats()
        self.assertEqual(stats.clients_returned, 1)
        self.assertEqual(stats.return_rate, 1.0)

    def test_return_stats_no_return(self):
        c = add_client_with_visits(self.svc)
        self.svc.mark_sent(c.id, "winback", TODAY)
        self.assertEqual(self.svc.return_stats().clients_returned, 0)

    def test_most_loyal_order(self):
        add_client_with_visits(self.svc, "א דוגמה", days_ago=(30, 20, 10))
        add_client_with_visits(self.svc, "ב דוגמה", days_ago=(30, 10))
        loyal = self.svc.most_loyal()
        self.assertEqual(loyal[0].client.name, "א דוגמה")
        self.assertEqual(loyal[0].visit_count, 3)
        self.assertEqual(loyal[0].total_cents, 3 * 18000)

    def test_most_loyal_limit(self):
        for i in range(5):
            add_client_with_visits(self.svc, f"לקוחה {i}", days_ago=(10, 1))
        self.assertEqual(len(self.svc.most_loyal(2)), 2)

    def test_most_loyal_skips_no_visits(self):
        self.svc.add_client("בלי ביקורים", today=TODAY)
        self.assertEqual(self.svc.most_loyal(), [])

    def test_revenue_by_treatment_month(self):
        c = self.svc.add_client("דנה", today=TODAY)
        self.svc.add_visit(c.id, date(2026, 12, 1), "לק ג'ל", 18000, today=TODAY)
        self.svc.add_visit(c.id, date(2026, 12, 10), "לק ג'ל", 20000, today=TODAY)
        self.svc.add_visit(c.id, date(2026, 11, 10), "לק ג'ל", 99900, today=TODAY)
        self.svc.add_visit(c.id, date(2026, 12, 5), "מניקור", 12000, today=TODAY)
        revenue = self.svc.revenue_by_treatment(2026, 12)
        self.assertEqual(revenue[0].treatment, "לק ג'ל")
        self.assertEqual(revenue[0].total_cents, 38000)
        self.assertEqual(revenue[0].average_cents, 19000)
        self.assertEqual(len(revenue), 2)

    def test_revenue_empty_month(self):
        self.assertEqual(self.svc.revenue_by_treatment(2026, 12), [])

    def test_dashboard_numbers(self):
        add_client_with_visits(self.svc, birthday=date(1990, 12, 21))
        d = self.svc.dashboard(TODAY)
        self.assertEqual(d["clients"], 1)
        self.assertEqual(d["visits"], 3)
        self.assertEqual(d["due_today"], 1)
        self.assertEqual(d["birthdays_this_week"], 1)

    def test_report_shape(self):
        add_client_with_visits(self.svc)
        report = self.svc.report(TODAY)
        for key in ("dashboard", "due", "birthdays", "most_loyal",
                    "revenue_by_treatment_this_month", "return_stats"):
            self.assertIn(key, report)
        self.assertEqual(len(report["due"]), 1)

    def test_seed_demo(self):
        counts = self.svc.seed_demo(TODAY)
        self.assertEqual(counts["clients"], 8)
        self.assertGreater(counts["visits"], 10)
        self.assertEqual(len(self.svc.due_list(TODAY)), 4)
        self.assertEqual(len(self.svc.birthdays(TODAY, 7)), 3)
        self.assertEqual(self.svc.return_stats().clients_returned, 1)

    def test_seed_demo_refuses_non_empty(self):
        self.svc.seed_demo(TODAY)
        with self.assertRaises(ConflictError):
            self.svc.seed_demo(TODAY)

    def test_seed_demo_phones_are_fictional(self):
        self.svc.seed_demo(TODAY)
        for c in self.store.list_clients():
            self.assertTrue(c.phone.startswith("050-0000"), c.phone)


if __name__ == "__main__":
    unittest.main()
