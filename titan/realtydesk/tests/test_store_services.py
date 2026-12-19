import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from realtydesk import services  # noqa: E402
from realtydesk.domain import Client, Property  # noqa: E402
from realtydesk.errors import NotFoundError  # noqa: E402
from realtydesk.store import Store, demo_data, seed_demo  # noqa: E402

TODAY = date(2026, 12, 19)


def make_client(**kw):
    base = dict(name="Dana Test", phone="050-1234567", kind="buyer",
                budget_max=2_000_000, areas=["Ramat Gan"], rooms_min=4,
                requirements=["parking"], follow_up_date=TODAY)
    base.update(kw)
    return Client(**base)


def make_prop(**kw):
    base = dict(address="Herzl 10", area="Ramat Gan", city="Ramat Gan",
                price=1_900_000, rooms=4, floor=3, owner_name="Owner",
                owner_phone="050-7654321", features=["parking"])
    base.update(kw)
    return Property(**base)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def test_add_and_get_client(self):
        saved = self.store.add_client(make_client())
        self.assertIsNotNone(saved.id)
        fetched = self.store.get_client(saved.id)
        self.assertEqual(fetched.name, "Dana Test")
        self.assertEqual(fetched.areas, ["Ramat Gan"])
        self.assertEqual(fetched.follow_up_date, TODAY)

    def test_add_and_get_property(self):
        saved = self.store.add_property(make_prop())
        fetched = self.store.get_property(saved.id)
        self.assertEqual(fetched.address, "Herzl 10")
        self.assertEqual(fetched.features, ["parking"])

    def test_get_missing_client_raises(self):
        with self.assertRaises(NotFoundError):
            self.store.get_client(999)

    def test_get_missing_property_raises(self):
        with self.assertRaises(NotFoundError):
            self.store.get_property(999)

    def test_list_clients_filter_status(self):
        self.store.add_client(make_client(status="new"))
        self.store.add_client(make_client(name="B", status="closed"))
        self.assertEqual(len(self.store.list_clients(status="closed")), 1)

    def test_list_clients_filter_kind(self):
        self.store.add_client(make_client())
        self.store.add_client(make_client(name="R", kind="renter",
                                          budget_max=6000))
        self.assertEqual(len(self.store.list_clients(kind="renter")), 1)

    def test_list_properties_filter(self):
        self.store.add_property(make_prop())
        self.store.add_property(make_prop(address="Rent 1",
                                          listing_type="rent", price=6000))
        self.assertEqual(
            len(self.store.list_properties(listing_type="rent")), 1)
        self.assertEqual(
            len(self.store.list_properties(status="active")), 2)

    def test_update_client_status_and_follow_up(self):
        saved = self.store.add_client(make_client())
        saved.status = "negotiating"
        saved.follow_up_date = TODAY + timedelta(days=3)
        self.store.update_client(saved)
        fetched = self.store.get_client(saved.id)
        self.assertEqual(fetched.status, "negotiating")
        self.assertEqual(fetched.follow_up_date, TODAY + timedelta(days=3))

    def test_update_property_status(self):
        saved = self.store.add_property(make_prop())
        saved.status = "sold"
        self.store.update_property(saved)
        self.assertEqual(self.store.get_property(saved.id).status, "sold")

    def test_update_missing_raises(self):
        ghost = make_client()
        ghost.id = 42
        with self.assertRaises(NotFoundError):
            self.store.update_client(ghost)

    def test_delete_client(self):
        saved = self.store.add_client(make_client())
        self.store.delete_client(saved.id)
        self.assertEqual(self.store.list_clients(), [])

    def test_delete_property(self):
        saved = self.store.add_property(make_prop())
        self.store.delete_property(saved.id)
        self.assertEqual(self.store.list_properties(), [])

    def test_delete_missing_raises(self):
        with self.assertRaises(NotFoundError):
            self.store.delete_client(7)

    def test_counts_and_empty(self):
        self.assertTrue(self.store.is_empty())
        self.store.add_client(make_client())
        self.assertFalse(self.store.is_empty())
        self.assertEqual(self.store.counts(),
                         {"clients": 1, "properties": 0})

    def test_hebrew_round_trip(self):
        saved = self.store.add_client(make_client(
            name="דנה לדוגמה", areas=["רמת גן"]))
        fetched = self.store.get_client(saved.id)
        self.assertEqual(fetched.name, "דנה לדוגמה")
        self.assertEqual(fetched.areas, ["רמת גן"])

    def test_persistence_across_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "office.db")
            with Store(path) as store:
                store.add_client(make_client())
                store.add_property(make_prop())
            with Store(path) as store:
                self.assertEqual(store.counts(),
                                 {"clients": 1, "properties": 1})


class DemoAndServiceTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def test_demo_data_is_fictional_and_valid(self):
        clients, properties = demo_data(TODAY)
        self.assertGreaterEqual(len(clients), 4)
        self.assertGreaterEqual(len(properties), 5)
        for c in clients:
            self.assertIn("לדוגמה", c.name)
            self.assertTrue(c.phone.startswith("050-0000"))
        for p in properties:
            self.assertTrue(p.owner_phone.startswith("050-0000"))

    def test_seed_demo_creates_matches_and_due(self):
        result = seed_demo(self.store, TODAY)
        self.assertEqual(result["clients"], 5)
        data = services.dashboard(self.store, TODAY)
        self.assertGreater(data["matches_total"], 0)
        self.assertEqual(data["overdue_follow_ups"], 1)
        self.assertEqual(data["due_today"], 2)

    def test_add_client_returns_matching_properties(self):
        self.store.add_property(make_prop())
        self.store.add_property(make_prop(address="Far", price=9_000_000))
        client, matches = services.add_client_with_matches(
            self.store, make_client())
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].client.id, client.id)

    def test_add_property_returns_matching_clients(self):
        self.store.add_client(make_client())
        self.store.add_client(make_client(name="Poor", budget_max=500_000))
        prop, matches = services.add_property_with_matches(
            self.store, make_prop())
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].property.id, prop.id)

    def test_client_and_property_matches_by_id(self):
        client = self.store.add_client(make_client())
        prop = self.store.add_property(make_prop())
        self.assertEqual(len(services.client_matches(self.store, client.id)), 1)
        self.assertEqual(
            len(services.property_matches(self.store, prop.id)), 1)

    def test_call_back_list(self):
        self.store.add_client(make_client(
            follow_up_date=TODAY - timedelta(days=1)))
        self.store.add_client(make_client(
            name="Later", follow_up_date=TODAY + timedelta(days=10)))
        due = services.call_back_list(self.store, TODAY)
        self.assertEqual(len(due), 1)

    def test_dashboard_shape(self):
        seed_demo(self.store, TODAY)
        data = services.dashboard(self.store, TODAY)
        for key in ("pipeline", "matches_total", "overdue_follow_ups",
                    "due_today", "top_matches", "call_back",
                    "clients_without_matches", "properties_for_sale",
                    "properties_for_rent"):
            self.assertIn(key, data)
        self.assertEqual(sum(data["pipeline"].values()),
                         data["clients_total"])

    def test_dashboard_empty_store(self):
        data = services.dashboard(self.store, TODAY)
        self.assertEqual(data["clients_total"], 0)
        self.assertEqual(data["matches_total"], 0)
        self.assertEqual(data["call_back"], [])


if __name__ == "__main__":
    unittest.main()
