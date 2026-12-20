"""Edge cases: currencies, store safety, boundaries, concurrency."""
import os
import tempfile
import threading
import unittest

from shoedesk import ShoeService
from shoedesk.errors import ConflictError, ValidationError
from shoedesk.reports import Reports
from shoedesk.store import Store

from helpers import Clock, advance_to, make_job, make_service, \
    pay_in_full, seed_catalog, seed_customer


class MultiCurrencyTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(self.svc)

    def test_balances_grouped_by_currency_never_mixed(self):
        make_job(self.svc, self.customer["id"])  # USD 8000
        eur_job = make_job(self.svc, self.customer["id"],
                           currency="EUR")
        self.svc.add_payment(3000, job_id=eur_job["id"])
        report = Reports(self.svc).customer_balances()
        self.assertEqual(report["totals_by_currency"],
                         {"USD": 8000, "EUR": 5000})
        summary = Reports(self.svc).summary()
        self.assertTrue(summary["mixed_currencies"])
        self.assertEqual(summary["outstanding_cents"], 8000)

    def test_account_charge_foreign_currency_rejected(self):
        customer = self.svc.add_customer(
            "Credit", phone="555-0303", credit_limit_cents=99999)
        job = make_job(self.svc, customer["id"], currency="EUR")
        advance_to(self.svc, job["id"], "ready")
        with self.assertRaises(ConflictError):
            self.svc.pickup_job(job["id"], allow_account=True)

    def test_jpy_job_money_is_whole_units(self):
        job = self.svc.create_job(self.customer["id"], [
            {"kind": "pair",
             "lines": [{"description": "Work", "unit_cents": 12000,
                        "category": "other"}]}],
            currency="JPY")
        self.assertEqual(job["total_cents"], 12000)
        self.assertEqual(job["deposit_due_cents"], 6000)


class StoreSafetyTests(unittest.TestCase):
    def test_empty_file_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "empty.db")
            open(path, "w").close()
            with self.assertRaises(ValidationError):
                Store(path)

    def test_garbage_file_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "junk.db")
            with open(path, "wb") as handle:
                handle.write(b"this is not sqlite at all" * 10)
            with self.assertRaises(ValidationError):
                Store(path)

    def test_directory_path_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValidationError):
                Store(tmp)

    def test_missing_directory_refused(self):
        with self.assertRaises(ValidationError):
            Store("/nonexistent-dir-xyz/shop.db")

    def test_persistence_across_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "shop.db")
            svc = ShoeService(path)
            seed_catalog(svc)
            customer = seed_customer(svc)
            job = make_job(svc, customer["id"])
            svc.close()
            reopened = ShoeService(path)
            self.assertEqual(
                reopened.job_detail(job["id"])["ticket_number"],
                "T-000001")
            second = make_job(reopened, customer["id"])
            self.assertEqual(second["ticket_number"], "T-000002")
            reopened.close()

    def test_failed_mutation_rolls_back(self):
        svc = seed_catalog(make_service())
        customer = seed_customer(svc)
        with self.assertRaises(ConflictError):
            svc.create_job(customer["id"], [
                {"kind": "pair", "tag_code": "DUP-1",
                 "lines": [{"service_code": "RESOLE"}]},
                {"kind": "pair", "tag_code": "DUP-1",
                 "lines": [{"service_code": "HEEL"}]},
            ])
        self.assertEqual(svc.list_jobs(), [])
        # The ticket counter may advance (gaps are fine), but no
        # partial job or tag may survive.
        job = make_job(svc, customer["id"])
        self.assertEqual(job["items"][0]["tag_code"], "SD-000001")

    def test_concurrent_payments_never_overpay(self):
        svc = seed_catalog(make_service())
        customer = seed_customer(svc)
        job = make_job(svc, customer["id"])
        errors = []

        def pay():
            try:
                svc.add_payment(8000, job_id=job["id"])
            except Exception as exc:  # noqa: BLE001 - test probe
                errors.append(exc)

        threads = [threading.Thread(target=pay) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(svc.job_detail(job["id"])["paid_cents"],
                         8000)
        self.assertEqual(len(errors), 7)


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(self.svc)

    def test_zero_price_service_job(self):
        self.svc.add_service("FREE", "Free check", "other", "item",
                             0)
        job = self.svc.create_job(self.customer["id"], [
            {"kind": "pair", "lines": [{"service_code": "FREE"}]}])
        self.assertEqual(job["total_cents"], 0)
        advance_to(self.svc, job["id"], "ready")
        self.assertEqual(self.svc.pickup_job(job["id"])["status"],
                         "picked_up")
        with self.assertRaises(ConflictError):
            self.svc.create_invoice(job_id=job["id"])

    def test_huge_quantity_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_job(self.customer["id"], [
                {"kind": "key", "shoe_type": "key",
                 "lines": [{"service_code": "KEY",
                            "quantity": 10 ** 7}]}])

    def test_bool_is_not_money(self):
        job = make_job(self.svc, self.customer["id"])
        with self.assertRaises(ValidationError):
            self.svc.add_payment(True, job_id=job["id"])

    def test_float_money_rejected_everywhere(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("X", phone="555-0101",
                                  credit_limit_cents=10.5)
        with self.assertRaises(ValidationError):
            self.svc.issue_gift_card(10.5)

    def test_long_text_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("x" * 121, phone="555-0101")

    def test_deactivate_customer_with_open_job_blocked(self):
        make_job(self.svc, self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.deactivate_customer(self.customer["id"])

    def test_credit_limit_below_balance_blocked(self):
        customer = self.svc.add_customer(
            "Credit", phone="555-0303", credit_limit_cents=10000)
        job = make_job(self.svc, customer["id"])
        advance_to(self.svc, job["id"], "ready")
        self.svc.pickup_job(job["id"], allow_account=True)
        with self.assertRaises(ConflictError):
            self.svc.update_customer(customer["id"],
                                     credit_limit_cents=100)

    def test_clock_controls_today(self):
        clock = Clock()
        svc = seed_catalog(make_service(clock))
        customer = seed_customer(svc)
        job = make_job(svc, customer["id"])
        self.assertEqual(job["intake_on"], "2026-03-02")
        clock.advance_days(1)
        self.assertEqual(svc.today().isoformat(), "2026-03-03")

    def test_list_jobs_search_by_tag_fragment(self):
        job = make_job(self.svc, self.customer["id"])
        found = self.svc.list_jobs(search="SD-000")
        self.assertEqual([j["id"] for j in found], [job["id"]])

    def test_statement_excludes_cancelled_from_totals(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.cancel_job(job["id"])
        statement = self.svc.customer_statement(self.customer["id"])
        self.assertEqual(statement["by_currency"], {})

    def test_payroll_empty_is_zero(self):
        payroll = self.svc.payroll()
        self.assertEqual(payroll["total_cents"], 0)
        self.assertEqual(payroll["staff"], [])


if __name__ == "__main__":
    unittest.main()
