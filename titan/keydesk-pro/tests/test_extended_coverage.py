import unittest

from helpers import (advance_to_ready, make_job, make_service,
                     pay_in_full, seed_catalog, seed_customer,
                     seed_inventory, seed_staff)
from keydesk import ConflictError, ValidationError
from keydesk.cli import COMMANDS


class CliSurfaceTests(unittest.TestCase):
    """Every command group is present in the CLI surface."""

    NAMES = {name for name, _h, _a, _f in COMMANDS}

    def _check(self, names):
        for name in names:
            self.assertIn(name, self.NAMES)

    def test_customer_commands(self):
        self._check(["customer-add", "customer-list",
                     "customer-show", "customer-update",
                     "customer-deactivate", "customer-statement",
                     "account-settle"])

    def test_job_commands(self):
        self._check(["job-create", "job-list", "job-show",
                     "job-advance", "job-qc", "job-cancel",
                     "job-complete", "job-dispose",
                     "callout-verify-id", "callout-dispatch",
                     "callout-arrive"])

    def test_money_commands(self):
        self._check(["payment-add", "deposit-collect", "refund",
                     "gift-issue", "gift-cancel", "gift-expire",
                     "invoice-issue", "invoice-supplementary",
                     "invoice-credit", "invoice-void",
                     "claim-add", "claim-pay"])

    def test_master_and_code_commands(self):
        self._check(["master-add", "key-issue", "key-return",
                     "key-lost", "key-outstanding", "code-add",
                     "code-reveal", "code-access-log"])

    def test_report_commands(self):
        self._check([f"report-{n}" for n in (
            "summary", "revenue", "jobs", "callouts", "inventory",
            "master-keys", "staff", "payroll", "gift-cards",
            "claims", "unclaimed", "invoices", "end-of-day")])


class MoreBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.master, self.smith, self.counter = seed_staff(self.s)
        self.c = seed_customer(self.s)

    def test_job_list_filters(self):
        make_job(self.s, self.c["id"])
        self.s.create_job(self.c["id"], "callout",
                          [{"service_code": "LOCKOUT-HOME"}],
                          site_address="1 Main")
        self.assertEqual(len(self.s.list_jobs(kind="callout")), 1)
        self.assertEqual(
            len(self.s.list_jobs(status="received")), 2)
        self.assertEqual(
            len(self.s.list_jobs(customer_id=self.c["id"])), 2)
        with self.assertRaises(ValidationError):
            self.s.list_jobs(status="bogus")

    def test_update_job_fields(self):
        job = make_job(self.s, self.c["id"])
        updated = self.s.update_job(
            job["id"], assigned_staff_id=self.smith["id"],
            promised_on="2026-03-10")
        self.assertEqual(updated["assigned_staff_id"],
                         self.smith["id"])
        with self.assertRaises(ValidationError):
            self.s.update_job(job["id"], total_cents=1)

    def test_dispatch_assigns_staff(self):
        job = self.s.create_job(self.c["id"], "callout",
                                [{"service_code": "LOCKOUT-HOME"}],
                                site_address="1 Main")
        dispatched = self.s.dispatch_callout(
            job["id"], staff_id=self.smith["id"])
        self.assertEqual(dispatched["assigned_staff_id"],
                         self.smith["id"])
        self.assertEqual(dispatched["status"], "dispatched")

    def test_assignment_cancel(self):
        job = make_job(self.s, self.c["id"])
        a = self.s.assign_job(job["id"], self.smith["id"])
        cancelled = self.s.cancel_assignment(a["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        # Re-assign after cancel is allowed.
        self.s.assign_job(job["id"], self.smith["id"])

    def test_shift_delete(self):
        shift = self.s.add_shift(self.smith["id"],
                                 "2026-03-02T08:00:00Z",
                                 "2026-03-02T09:00:00Z")
        self.s.delete_shift(shift["id"])
        self.assertEqual(self.s.list_shifts(self.smith["id"]), [])

    def test_stock_count_and_damage_reasons(self):
        kw1, _r, _p, _l = seed_inventory(self.s)
        self.s.adjust_stock(kw1["id"], -3, "damage",
                            notes="Miscut blanks")
        moves = self.s.list_stock_moves(item_id=kw1["id"])
        self.assertEqual(moves[-1]["reason"], "damage")
        with self.assertRaises(ValidationError):
            self.s.adjust_stock(kw1["id"], 1, "teleport")
        with self.assertRaises(ValidationError):
            self.s.adjust_stock(kw1["id"], 0, "adjust")

    def test_gift_card_by_code(self):
        card = self.s.issue_gift_card(1000, code="HELLO-1")
        self.assertEqual(
            self.s.get_gift_card_by_code("hello-1")["id"],
            card["id"])

    def test_retail_on_account(self):
        _k, _r, padlock, _l = seed_inventory(self.s)
        c = seed_customer(self.s, name="Harbor", phone="555-0210",
                          email="ops@harbor.example.com",
                          credit_limit_cents=10000)
        sale = self.s.create_retail_sale(
            [{"item_id": padlock["id"], "quantity": 1}],
            customer_id=c["id"],
            payments=[{"amount_cents": 1900, "method": "account"}])
        self.assertEqual(sale["balance_cents"], 0)
        self.assertEqual(
            self.s.get_customer(c["id"])["account_balance_cents"],
            1900)

    def test_retail_idempotent(self):
        _k, _r, padlock, _l = seed_inventory(self.s)
        kwargs = dict(
            payments=[{"amount_cents": 1900, "method": "cash"}],
            idempotency_key="till-7")
        s1 = self.s.create_retail_sale(
            [{"item_id": padlock["id"], "quantity": 1}], **kwargs)
        s2 = self.s.create_retail_sale(
            [{"item_id": padlock["id"], "quantity": 1}], **kwargs)
        self.assertEqual(s1["id"], s2["id"])
        self.assertEqual(self.s.get_inventory_item(
            padlock["id"])["quantity"], 9)

    def test_invoice_for_retail_sale(self):
        _k, _r, padlock, _l = seed_inventory(self.s)
        sale = self.s.create_retail_sale(
            [{"item_id": padlock["id"], "quantity": 1}],
            payments=[{"amount_cents": 1900, "method": "cash"}])
        invoice = self.s.issue_invoice(retail_sale_id=sale["id"])
        self.assertEqual(invoice["gross_cents"], 1900)
        self.assertEqual(invoice["status"], "paid")

    def test_claim_list_filters(self):
        job = make_job(self.s, self.c["id"])
        self.s.add_claim(job["id"], 1000)
        self.assertEqual(len(self.s.list_claims(status="open")), 1)
        self.assertEqual(len(self.s.list_claims(job_id=job["id"])),
                         1)

    def test_customer_credit_limit_below_balance_blocked(self):
        c = seed_customer(self.s, name="Harbor", phone="555-0210",
                          email="ops@harbor.example.com",
                          credit_limit_cents=5000)
        job = make_job(self.s, c["id"])
        self.s.add_payment(1800, job_id=job["id"], method="account")
        with self.assertRaises(ConflictError):
            self.s.update_customer(c["id"], credit_limit_cents=1000)

    def test_deactivate_customer_with_balance_blocked(self):
        c = seed_customer(self.s, name="Harbor", phone="555-0210",
                          email="ops@harbor.example.com",
                          credit_limit_cents=5000)
        job = make_job(self.s, c["id"])
        advance_to_ready(self.s, job["id"])
        self.s.complete_job(job["id"], put_on_account=True)
        with self.assertRaises(ConflictError):
            self.s.deactivate_customer(c["id"])

    def test_completed_job_terminal(self):
        job = make_job(self.s, self.c["id"])
        advance_to_ready(self.s, job["id"])
        pay_in_full(self.s, job["id"])
        self.s.complete_job(job["id"])
        with self.assertRaises(ConflictError):
            self.s.advance_job(job["id"], "assessed")
        with self.assertRaises(ConflictError):
            self.s.cancel_job(job["id"])

    def test_zero_amount_payment_rejected(self):
        job = make_job(self.s, self.c["id"])
        with self.assertRaises(ValidationError):
            self.s.add_payment(0, job_id=job["id"])
        with self.assertRaises(ValidationError):
            self.s.issue_gift_card(0)

    def test_key_registry_holder_search(self):
        system = self.s.add_master_system("SYS-1", "Tower")
        self.s.issue_key(system["id"], "change", "Unit 101 tenant")
        self.assertEqual(
            len(self.s.list_key_registry(holder="101")), 1)
        self.assertEqual(
            len(self.s.list_key_registry(holder="nobody")), 0)

    def test_master_system_customer_filter(self):
        self.s.add_master_system("SYS-1", "Tower",
                                 customer_id=self.c["id"])
        self.s.add_master_system("SYS-2", "Depot")
        self.assertEqual(len(self.s.list_master_systems(
            customer_id=self.c["id"])), 1)

    def test_expense_currency_grouping(self):
        from keydesk import Reports
        self.s.add_expense("fuel", "Fuel", 1000, currency="USD")
        self.s.add_expense("fuel", "Fuel", 1000, currency="EUR")
        report = Reports(self.s).expenses_report()
        self.assertEqual(report["total_by_currency"],
                         {"USD": 1000, "EUR": 1000})


if __name__ == "__main__":
    unittest.main()
