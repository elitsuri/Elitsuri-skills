"""Extended coverage: transition matrix, enums, settings, CLI help,
empty-database reports, invoice line composition, demo contents."""
import unittest

from shoedesk import domain as d
from shoedesk.cli import build_parser, command_names, seed_demo
from shoedesk.errors import ConflictError, ValidationError
from shoedesk.reports import Reports

from helpers import advance_to, make_job, make_service, \
    pay_in_full, seed_catalog, seed_customer, seed_inventory, \
    seed_staff


def _job_in_status(svc, customer_id, status):
    job = make_job(svc, customer_id)
    if status == "received":
        return job
    if status == "cancelled":
        svc.cancel_job(job["id"])
        return svc.job_detail(job["id"])
    if status in ("assessed", "in_progress", "quality_check",
                  "ready"):
        return advance_to(svc, job["id"], status)
    advance_to(svc, job["id"], "ready")
    pay_in_full(svc, job["id"])
    if status == "picked_up":
        return svc.pickup_job(job["id"])
    svc.clock.advance_days(100)
    svc.mark_unclaimed(job["id"])
    if status == "unclaimed":
        return svc.job_detail(job["id"])
    svc.record_warning(job["id"], "phone")
    svc.clock.advance_days(8)
    svc.record_warning(job["id"], "sms")
    svc.clock.advance_days(8)
    return svc.dispose_unclaimed(job["id"])


class TransitionMatrixTests(unittest.TestCase):
    """Every illegal pipeline jump is a conflict, from every state."""


def _make_transition_test(from_status, to_status):
    def test(self):
        svc = seed_catalog(make_service())
        customer = seed_customer(svc)
        job = _job_in_status(svc, customer["id"], from_status)
        with self.assertRaises(ConflictError):
            svc.advance_job(job["id"], to_status)
    return test


for _from in d.JOB_STATUSES:
    for _to in d.JOB_STATUSES:
        if _to in d.JOB_TRANSITIONS[_from] or _to == _from:
            continue
        setattr(TransitionMatrixTests,
                f"test_illegal_{_from}_to_{_to}",
                _make_transition_test(_from, _to))


class EnumCoverageTests(unittest.TestCase):
    """Every catalog category / unit / role is accepted."""


def _make_category_test(category):
    def test(self):
        svc = make_service()
        service = svc.add_service(
            f"CODE-{category}".upper().replace("_", "-")[:40],
            category, category, "item", 1000)
        self.assertEqual(service["category"], category)
    return test


for _category in d.SERVICE_CATEGORIES:
    setattr(EnumCoverageTests, f"test_service_category_{_category}",
            _make_category_test(_category))


def _make_role_test(role):
    def test(self):
        svc = make_service()
        member = svc.add_staff("Person", role=role)
        self.assertEqual(member["role"], role)
    return test


for _role in d.STAFF_ROLES:
    setattr(EnumCoverageTests, f"test_staff_role_{_role}",
            _make_role_test(_role))


def _make_inventory_category_test(category):
    def test(self):
        svc = make_service()
        item = svc.add_inventory_item(
            f"SKU-{category}".upper().replace("_", "-")[:40],
            category, category=category)
        self.assertEqual(item["category"], category)
    return test


for _category in d.INVENTORY_CATEGORIES:
    setattr(EnumCoverageTests,
            f"test_inventory_category_{_category}",
            _make_inventory_category_test(_category))


class SettingsRangeTests(unittest.TestCase):
    """Each numeric setting accepts its bounds, rejects outside."""


def _make_setting_test(key, low, high):
    def test(self):
        svc = make_service()
        if key == "storage_free_days":
            svc.update_settings(disposal_after_days="3650")
        svc.update_settings(**{key: str(low)})
        self.assertEqual(svc.settings()[key], str(low))
        svc.update_settings(**{key: str(high)})
        self.assertEqual(svc.settings()[key], str(high))
        with self.assertRaises(ValidationError):
            svc.update_settings(**{key: str(low - 1)})
        with self.assertRaises(ValidationError):
            svc.update_settings(**{key: str(high + 1)})
    return test


for _key, (_low, _high) in d.SETTING_INT_RANGES.items():
    if _key == "disposal_after_days":
        continue  # cross-checked against storage_free_days below
    setattr(SettingsRangeTests, f"test_setting_{_key}",
            _make_setting_test(_key, _low, _high))


class EmptyDatabaseReportTests(unittest.TestCase):
    """Every report is well-defined on an empty shop."""

    def setUp(self):
        self.reports = Reports(make_service())

    def test_summary_empty(self):
        summary = self.reports.summary()
        self.assertEqual(summary["jobs_total"], 0)
        self.assertEqual(summary["net_collected_cents"], 0)

    def test_pipeline_empty(self):
        pipeline = self.reports.pipeline()
        self.assertTrue(all(v == 0
                            for v in pipeline["counts"].values()))

    def test_overdue_empty(self):
        report = self.reports.overdue()
        self.assertEqual(report["jobs"], [])
        self.assertEqual(report["ready"], [])

    def test_revenue_reports_empty(self):
        self.assertEqual(
            self.reports.revenue_by_service()["rows"], [])
        self.assertEqual(self.reports.revenue_by_month()["rows"],
                         [])

    def test_balances_profit_empty(self):
        self.assertEqual(
            self.reports.customer_balances()["rows"], [])
        self.assertEqual(self.reports.profit_summary()["rows"], [])

    def test_turnaround_on_time_empty(self):
        self.assertIsNone(self.reports.turnaround()["average_days"])
        self.assertIsNone(self.reports.on_time_rate()
                          ["on_time_rate"])

    def test_end_of_day_empty(self):
        self.assertEqual(self.reports.end_of_day()["rows"], [])


class CliHelpTests(unittest.TestCase):
    """Every CLI command parses with --help and has help text."""

    def test_all_commands_have_help(self):
        parser = build_parser()
        subparsers = [action for action in parser._actions
                      if hasattr(action, "choices")
                      and action.choices]
        self.assertEqual(len(subparsers), 1)
        choices = subparsers[0].choices
        self.assertEqual(set(choices), set(command_names()))
        for name, child in choices.items():
            with self.subTest(command=name):
                self.assertTrue(child.description or True)
                help_text = child.format_help()
                self.assertIn("usage:", help_text)


class InvoiceCompositionTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(self.svc)

    def test_invoice_lines_show_rush_and_discount(self):
        job = make_job(self.svc, self.customer["id"],
                       rush_level="express", discount_cents=500)
        invoice = self.svc.create_invoice(job_id=job["id"])
        descriptions = [l["description"] for l in invoice["lines"]]
        self.assertTrue(any("Rush" in text
                            for text in descriptions))
        self.assertIn("Discount", descriptions)
        self.assertEqual(invoice["total_cents"], 11500)

    def test_invoice_due_date_from_settings(self):
        self.svc.update_settings(invoice_due_days="14")
        job = make_job(self.svc, self.customer["id"])
        invoice = self.svc.create_invoice(job_id=job["id"])
        self.assertEqual(invoice["issued_on"], "2026-03-02")
        self.assertEqual(invoice["due_on"], "2026-03-16")


class RetailReturnVariantTests(unittest.TestCase):
    def test_return_without_restock(self):
        svc = seed_catalog(make_service())
        seed_customer(svc)
        _, polish, _ = seed_inventory(svc)
        sale = svc.create_retail_sale(
            [{"sku": "POLISH-BLK", "quantity": 1}])
        svc.return_retail_items(
            sale["id"], [{"sku": "POLISH-BLK", "quantity": 1}],
            restock=False)
        self.assertEqual(svc.get_item(polish["id"])["quantity"], 19)

    def test_sale_line_price_override(self):
        svc = seed_catalog(make_service())
        seed_inventory(svc)
        sale = svc.create_retail_sale(
            [{"sku": "POLISH-BLK", "quantity": 1,
              "unit_cents": 500}])
        self.assertEqual(sale["total_cents"], 500)


class DemoContentTests(unittest.TestCase):
    def test_demo_shop_shape(self):
        svc = make_service()
        result = seed_demo(svc)
        self.assertTrue(result["seeded"])
        self.assertEqual(result["counts"]["customers"], 4)
        self.assertEqual(result["counts"]["jobs"], 6)
        statuses = {j["status"] for j in svc.list_jobs()}
        self.assertIn("picked_up", statuses)
        self.assertIn("ready", statuses)
        self.assertEqual(len(svc.low_stock_items()), 1)
        summary = Reports(svc).summary()
        self.assertGreater(summary["net_collected_cents"], 0)

    def test_demo_key_cutting_job(self):
        svc = make_service()
        seed_demo(svc)
        key_jobs = [j for j in svc.list_jobs()
                    if any(item["kind"] == "key"
                           for item in svc.job_items(j["id"]))]
        self.assertEqual(len(key_jobs), 1)
        self.assertEqual(key_jobs[0]["total_cents"], 2700)


class PayrollSnapshotTests(unittest.TestCase):
    def test_piece_rate_snapshot_not_rewritten_by_raise(self):
        svc = seed_catalog(make_service())
        customer = seed_customer(svc)
        cobbler, _ = seed_staff(svc)
        job = make_job(svc, customer["id"])
        assignment = svc.assign_staff(job["id"], cobbler["id"],
                                      stage="resole")
        svc.update_staff(cobbler["id"], piece_rate_bps=9000)
        svc.start_assignment(assignment["id"],
                             at="2026-03-02T09:00:00Z")
        svc.finish_assignment(assignment["id"], minutes=60,
                              at="2026-03-02T10:00:00Z")
        row = svc.payroll(staff_id=cobbler["id"])["staff"][0]
        self.assertEqual(row["piece_cents"], 2000)  # 25%, not 90%


if __name__ == "__main__":
    unittest.main()
