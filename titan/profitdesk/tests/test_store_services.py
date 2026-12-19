import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from profitdesk.domain import BusinessType, Product, Settings, TrafficLight
from profitdesk.errors import ConflictError, NotFoundError, ValidationError
from profitdesk.services import build_dashboard, demo_products, seed_demo, what_if
from profitdesk.store import Store

D = Decimal


def make(sku="A-1", price="118.00", cost="59.00", units=10, **kw):
    return Product(sku=sku, name=f"Product {sku}",
                   sale_price_incl_vat=D(price), product_cost=D(cost),
                   monthly_units=units, **kw)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def test_default_settings_authorized_18(self):
        settings = self.store.get_settings()
        self.assertIs(settings.business_type, BusinessType.AUTHORIZED)
        self.assertEqual(settings.vat_rate_percent, D("18.0000"))

    def test_settings_round_trip(self):
        self.store.save_settings(Settings(
            business_type=BusinessType.EXEMPT,
            platform_monthly_fee=D("59.00"), platform_monthly_orders=25))
        loaded = self.store.get_settings()
        self.assertIs(loaded.business_type, BusinessType.EXEMPT)
        self.assertEqual(loaded.platform_monthly_orders, 25)

    def test_add_and_get(self):
        self.store.add_product(make())
        self.assertEqual(self.store.get_product("A-1").sku, "A-1")

    def test_get_missing_raises(self):
        with self.assertRaises(NotFoundError):
            self.store.get_product("NOPE")

    def test_get_missing_ok_returns_none(self):
        self.assertIsNone(self.store.get_product("NOPE", missing_ok=True))

    def test_duplicate_sku_conflict(self):
        self.store.add_product(make())
        with self.assertRaises(ConflictError):
            self.store.add_product(make())

    def test_update_product(self):
        self.store.add_product(make())
        self.store.update_product(make(price="200.00"))
        self.assertEqual(self.store.get_product("A-1").sale_price_incl_vat,
                         D("200.00"))

    def test_update_missing_raises(self):
        with self.assertRaises(NotFoundError):
            self.store.update_product(make())

    def test_upsert_inserts_then_updates(self):
        self.store.upsert_product(make())
        self.store.upsert_product(make(price="150.00"))
        self.assertEqual(self.store.count_products(), 1)
        self.assertEqual(self.store.get_product("A-1").sale_price_incl_vat,
                         D("150.00"))

    def test_delete_product(self):
        self.store.add_product(make())
        self.store.delete_product("A-1")
        self.assertEqual(self.store.count_products(), 0)

    def test_delete_missing_raises(self):
        with self.assertRaises(NotFoundError):
            self.store.delete_product("NOPE")

    def test_list_sorted_by_sku(self):
        for sku in ("C-3", "A-1", "B-2"):
            self.store.add_product(make(sku=sku))
        self.assertEqual([p.sku for p in self.store.list_products()],
                         ["A-1", "B-2", "C-3"])

    def test_decimal_exactness_preserved(self):
        self.store.add_product(make(price="0.10", cost="0.20"))
        loaded = self.store.get_product("A-1")
        self.assertEqual(str(loaded.sale_price_incl_vat), "0.10")
        self.assertEqual(str(loaded.product_cost), "0.20")

    def test_hebrew_name_round_trip(self):
        self.store.add_product(Product(sku="H-1", name="ספל קרמיקה",
                                       sale_price_incl_vat=D("59.00")))
        self.assertEqual(self.store.get_product("H-1").name, "ספל קרמיקה")

    def test_replace_all(self):
        self.store.add_product(make())
        count = self.store.replace_all([make(sku="X-1"), make(sku="X-2")])
        self.assertEqual(count, 2)
        self.assertEqual([p.sku for p in self.store.list_products()],
                         ["X-1", "X-2"])

    def test_replace_all_duplicate_rejected_atomically(self):
        self.store.add_product(make())
        with self.assertRaises(ConflictError):
            self.store.replace_all([make(sku="X-1"), make(sku="X-1")])
        self.assertEqual([p.sku for p in self.store.list_products()], ["A-1"])

    def test_append_conflict_imports_nothing(self):
        self.store.add_product(make())
        with self.assertRaises(ConflictError):
            self.store.import_products([make(sku="B-2"), make()],
                                       mode="append")
        self.assertEqual([p.sku for p in self.store.list_products()], ["A-1"])

    def test_bad_import_mode(self):
        with self.assertRaises(ValidationError):
            self.store.import_products([], mode="merge")

    def test_file_persistence_across_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "profitdesk.db"
            with Store(path) as store:
                store.add_product(make())
                store.save_settings(Settings(
                    business_type=BusinessType.EXEMPT))
            with Store(path) as reopened:
                self.assertEqual(reopened.count_products(), 1)
                self.assertIs(reopened.get_settings().business_type,
                              BusinessType.EXEMPT)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def test_empty_dashboard(self):
        dashboard = build_dashboard(self.store)
        self.assertEqual(dashboard.product_count, 0)
        self.assertIsNone(dashboard.best)
        self.assertEqual(dashboard.total_monthly_profit, D("0.00"))

    def test_dashboard_sorted_by_margin_desc(self):
        self.store.add_product(make(sku="LOW", price="118.00", cost="106.20"))
        self.store.add_product(make(sku="HIGH", price="118.00", cost="11.80"))
        self.store.add_product(make(sku="MID", price="118.00", cost="59.00"))
        dashboard = build_dashboard(self.store)
        self.assertEqual([a.product.sku for a in dashboard.analyses],
                         ["HIGH", "MID", "LOW"])

    def test_dashboard_counts_and_totals(self):
        seed_demo(self.store)
        dashboard = build_dashboard(self.store)
        self.assertEqual(dashboard.product_count, 4)
        self.assertEqual(sum(dashboard.counts.values()), 4)
        self.assertEqual(
            dashboard.counts[TrafficLight.GREEN]
            + dashboard.counts[TrafficLight.YELLOW]
            + dashboard.counts[TrafficLight.RED], 4)
        manual = sum((a.projected_monthly_profit
                      for a in dashboard.analyses), D(0))
        self.assertEqual(dashboard.total_monthly_profit, manual)

    def test_dashboard_losing_products(self):
        self.store.add_product(make(sku="LOSE", price="59.00", cost="118.00"))
        self.store.add_product(make(sku="WIN"))
        dashboard = build_dashboard(self.store)
        self.assertEqual([a.product.sku for a in dashboard.losing], ["LOSE"])
        self.assertEqual(dashboard.worst.product.sku, "LOSE")
        self.assertEqual(dashboard.best.product.sku, "WIN")

    def test_seed_demo_loads_fictional_data(self):
        self.assertEqual(seed_demo(self.store), len(demo_products()))
        names = [p.name for p in self.store.list_products()]
        self.assertTrue(all("דמו" in name for name in names))

    def test_seed_demo_refuses_to_clobber(self):
        self.store.add_product(make())
        with self.assertRaises(ValidationError):
            seed_demo(self.store)
        self.assertEqual(self.store.count_products(), 1)

    def test_seed_demo_replace(self):
        self.store.add_product(make())
        seed_demo(self.store, replace=True)
        self.assertEqual(self.store.count_products(), len(demo_products()))

    def test_what_if_does_not_save(self):
        self.store.add_product(make())
        before, after = what_if(self.store, "A-1",
                                {"sale_price_incl_vat": "236.00"})
        self.assertGreater(after.profit_per_order, before.profit_per_order)
        self.assertEqual(self.store.get_product("A-1").sale_price_incl_vat,
                         D("118.00"))

    def test_what_if_requires_a_change(self):
        self.store.add_product(make())
        with self.assertRaises(ValidationError):
            what_if(self.store, "A-1", {})

    def test_what_if_missing_product(self):
        with self.assertRaises(NotFoundError):
            what_if(self.store, "NOPE", {"sale_price_incl_vat": "10"})

    def test_what_if_ad_cost_change(self):
        self.store.add_product(make(ad_cost_per_sale=D("11.80")))
        before, after = what_if(self.store, "A-1",
                                {"ad_cost_per_sale": "0"})
        self.assertEqual(after.profit_per_order - before.profit_per_order,
                         D("10.00"))


if __name__ == "__main__":
    unittest.main()
