"""Adversarial input, concurrency, currencies, settings, store."""
import os
import tempfile
import threading
import unittest

from helpers import FakeClock, FrameTestCase
from framedesk import domain as d
from framedesk.errors import ValidationError
from framedesk.services import FrameService


class AdversarialTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_sql_injection_name_is_data(self):
        customer = self.customer(
            name="Robert'); DROP TABLE customers;--")
        self.assertEqual(
            self.service.get_customer(customer["id"])["name"],
            "Robert'); DROP TABLE customers;--")
        self.assertEqual(len(self.service.list_customers()), 1)

    def test_infinity_money_rejected(self):
        self.assertFails(self.service.issue_gift_card,
                         float("inf"))

    def test_huge_money_rejected(self):
        self.assertFails(self.service.issue_gift_card, 10 ** 15)

    def test_string_money_rejected(self):
        self.assertFails(self.service.issue_gift_card, "1000")

    def test_none_name_rejected(self):
        self.assertFails(self.service.add_customer, None,
                         phone="555-0101")

    def test_overlong_name_rejected(self):
        self.assertFails(self.customer, name="x" * 500)

    def test_bad_currency_rejected(self):
        self.assertFails(self.service.issue_gift_card, 1000,
                         currency="US")

    def test_currency_normalised_upper(self):
        card = self.service.issue_gift_card(1000, currency="eur")
        self.assertEqual(card["currency"], "EUR")

    def test_zero_decimal_currency_format(self):
        self.assertEqual(d.format_money(1500, "JPY"), "1500 JPY")
        self.assertEqual(d.format_money(1505, "USD"), "15.05 USD")
        self.assertEqual(d.format_money(-250, "USD"),
                         "-2.50 USD")

    def test_bps_rounding_half_up(self):
        self.assertEqual(d.bps_of(1050, 1000), 105)
        self.assertEqual(d.bps_of(1055, 1000), 106)

    def test_percent_of_ceiling(self):
        self.assertEqual(d.percent_of(18646, 50), 9323)
        self.assertEqual(d.percent_of(101, 50), 51)
        self.assertEqual(d.percent_of(0, 50), 0)


class ConcurrencyTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_concurrent_payments_never_overcollect(self):
        job = self.job(items=self.items)  # total 18646
        errors = []

        def pay():
            try:
                self.service.add_payment(10000, job_id=job["id"])
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=pay) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        detail = self.service.job_detail(job["id"])
        self.assertLessEqual(detail["paid_cents"],
                             detail["total_cents"])
        self.assertEqual(detail["paid_cents"], 10000)
        self.assertEqual(len(errors), 3)

    def test_concurrent_cut_only_once(self):
        job = self.job(items=self.items)
        self.service.approve_estimate(job["id"])
        self.service.collect_deposit(job["id"])
        self.service.advance_job(job["id"], "cutting")
        outcomes = []

        def cut():
            try:
                self.service.cut_materials(job["id"])
                outcomes.append("ok")
            except Exception:  # noqa: BLE001
                outcomes.append("fail")

        threads = [threading.Thread(target=cut) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(outcomes.count("ok"), 1)
        self.assertEqual(
            self.service.get_inventory_by_sku("MAT-WHITE")[
                "quantity"], 19)


class CurrencySeparationTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_reports_never_mix_currencies(self):
        usd_job = self.job(items=self.items)
        self.service.add_payment(5000, job_id=usd_job["id"])
        customer = self.customer()
        art = self.artwork(customer["id"], currency="EUR")
        eur_job = self.job(customer, art, items=self.items,
                           currency="EUR")
        self.service.add_payment(7000, job_id=eur_job["id"])
        revenue = self.reports.revenue()
        self.assertEqual(
            revenue["by_currency"]["USD"]["payments_cents"], 5000)
        self.assertEqual(
            revenue["by_currency"]["EUR"]["payments_cents"], 7000)

    def test_account_only_shop_currency(self):
        customer = self.customer()
        art = self.artwork(customer["id"], currency="EUR")
        job = self.job(customer, art, items=self.items,
                       currency="EUR")
        self.assertFails(self.service.add_payment, 1000,
                         job_id=job["id"], method="account")


class SettingsTests(FrameTestCase):
    def test_defaults(self):
        settings = self.service.settings()
        self.assertEqual(settings["currency"], "USD")
        self.assertEqual(settings["deposit_percent"], "50")

    def test_update_int_setting(self):
        self.service.update_settings(deposit_percent=25)
        self.assertEqual(
            self.service.settings()["deposit_percent"], "25")

    def test_update_int_setting_from_string(self):
        self.service.update_settings(deposit_percent="25")
        self.assertEqual(
            self.service.settings()["deposit_percent"], "25")

    def test_out_of_bounds_rejected(self):
        self.assertFails(self.service.update_settings,
                         deposit_percent=101)

    def test_unknown_setting_rejected(self):
        self.assertFails(self.service.update_settings,
                         favourite_colour="blue")

    def test_bad_timezone_rejected(self):
        self.assertFails(self.service.update_settings,
                         timezone="Mars/Olympus")

    def test_deposit_percent_setting_applies(self):
        self.catalog()
        self.service.update_settings(deposit_percent=25)
        job = self.job()
        self.service.approve_estimate(job["id"])
        detail = self.service.job_detail(job["id"])
        self.assertEqual(detail["deposit_due_cents"], 3000)

    def test_qc_tolerance_setting_applies(self):
        self.catalog()
        items = self.materials()
        self.service.update_settings(qc_max_diagonal_diff_mm=0)
        job = self.job(items=items)
        self.service.approve_estimate(job["id"])
        self.service.collect_deposit(job["id"])
        self.service.advance_job(job["id"], "cutting")
        self.service.cut_materials(job["id"])
        self.service.advance_job(job["id"], "assembly")
        self.service.advance_job(job["id"], "quality_check")
        log = self.service.log_qc(job["id"], 1)
        self.assertEqual(log["passed"], 0)


class StoreTests(unittest.TestCase):
    def test_foreign_file_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "not-a-db.txt")
            with open(path, "w") as handle:
                handle.write("hello")
            with self.assertRaises(ValidationError):
                FrameService(path)

    def test_persistence_across_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "studio.db")
            service = FrameService(path, clock=FakeClock())
            service.add_customer("Ada", phone="555-0101")
            service.close()
            reopened = FrameService(path, clock=FakeClock())
            try:
                self.assertEqual(
                    len(reopened.list_customers()), 1)
            finally:
                reopened.close()

    def test_demo_seed_refuses_nonempty(self):
        service = FrameService(":memory:", clock=FakeClock())
        try:
            service.add_customer("Ada", phone="555-0101")
            with self.assertRaises(Exception):
                service.seed_demo({"customers": []})
        finally:
            service.close()


class ExpenseTests(FrameTestCase):
    def test_add_list_delete_expense(self):
        expense = self.service.add_expense(
            "materials", "Glass sheets", 24000)
        self.assertEqual(len(self.service.list_expenses()), 1)
        self.service.delete_expense(expense["id"])
        self.assertEqual(self.service.list_expenses(), [])

    def test_bad_expense_category(self):
        self.assertFails(self.service.add_expense, "yachts",
                         "Boat", 100)


# Generated validation sweep: every enum field rejects junk values.
_ENUM_CASES = [
    ("customer source", lambda s: s.add_customer(
        "X", phone="555-0199", source="junk")),
    ("staff role", lambda s: s.add_staff("X", role="junk")),
    ("service category", lambda s: s.add_service(
        "X1", "X", category="junk")),
    ("inventory category", lambda s: s.add_inventory_item(
        "X1", "X", category="junk")),
    ("artwork medium", lambda s: s.add_artwork(
        title="X", medium="junk", width_mm=100, height_mm=100)),
    ("job kind", lambda s: s.create_job(1, 1, "junk", [{}])),
    ("payment method", lambda s: s.add_payment(
        100, job_id=1, method="junk")),
    ("gift status filter", lambda s: s.list_gift_cards(
        status="junk")),
    ("claim kind", lambda s: s.add_claim(1, 100, kind="junk")),
    ("warning channel", lambda s: s.record_warning(
        1, channel="junk")),
    ("expense category", lambda s: s.add_expense(
        "junk", "X", 100)),
    ("assignment stage", lambda s: s.assign_job(
        1, 1, stage="junk")),
]


class EnumSweepTests(FrameTestCase):
    pass


for _index, (_label, _fn) in enumerate(_ENUM_CASES):
    def _make(fn=_fn):
        def test(self):
            self.assertFails(fn, self.service)
        return test
    setattr(EnumSweepTests, f"test_enum_rejects_{_index:02d}",
            _make())
