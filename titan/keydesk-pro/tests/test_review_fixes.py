"""Regression tests for the independent adversarial review.

Each test replays a repro from docs/REVIEW.md (C1-C6, M1-M14,
minors) and asserts the fixed behavior. See docs/FIXES.md.
"""
import copy
import json
import unittest

from helpers import (advance_to_ready, make_job, make_service,
                     pay_in_full, seed_catalog, seed_customer,
                     seed_inventory, seed_staff)
from keydesk import ConflictError, ValidationError, io_csv
from keydesk.domain import format_money
from keydesk.reports import Reports


def big_job(service, customer_id, amount=10000, **kwargs):
    kwargs.setdefault("deposit_percent", 0)
    return service.create_job(
        customer_id, "key_cutting",
        [{"description": "Work", "quantity": 1,
          "unit_price_cents": amount}],
        key_type="house", key_origin="duplication", **kwargs)


class Base(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.c = seed_customer(
            self.s, credit_limit_cents=1000000)


class CriticalTests(Base):
    def test_c1_own_backup_restores_after_retail_sale(self):
        _k, _r, padlock, _l = seed_inventory(self.s)
        self.s.create_retail_sale(
            [{"item_id": padlock["id"], "quantity": 2}],
            payments=[{"amount_cents": 3800, "method": "cash"}])
        data = json.loads(json.dumps(io_csv.backup(self.s)))
        other = make_service()
        io_csv.restore(other, data)
        self.assertEqual(len(other.list_retail_sales()), 1)
        self.assertEqual(
            other.retail_sale_detail(1)["lines"][0]
            ["returned_quantity"], 0)

    def test_c2_restricted_blank_every_reason_needs_authorization(self):
        _k, restricted, _p, _l = seed_inventory(self.s)
        for reason in ("adjust", "damage", "count", "job_return",
                       "consume", "key_issued", "retail_sale"):
            with self.assertRaises(ConflictError, msg=reason):
                self.s.adjust_stock(restricted["id"], -1, reason)
        self.assertEqual(self.s.get_inventory_item(
            restricted["id"])["quantity"], 20)
        # With recorded authorization it may leave, logged.
        self.s.adjust_stock(restricted["id"], -1, "damage",
                            authorization_note="Miscut, mgr approved")
        self.assertEqual(self.s.get_inventory_item(
            restricted["id"])["quantity"], 19)

    def test_c3_settled_account_refund_does_not_double_collect(self):
        job = big_job(self.s, self.c["id"])
        advance_to_ready(self.s, job["id"])
        self.s.complete_job(job["id"], put_on_account=True)
        self.s.settle_account(self.c["id"], 10000, method="cash")
        account_payment = [p for p in self.s.list_payments()
                           if p["method"] == "account"][0]
        refund = self.s.refund_payment(account_payment["id"])
        self.assertEqual(refund["method"], "cash")
        self.assertEqual(refund["amount_cents"], 10000)
        detail = self.s.job_detail(job["id"])
        self.assertEqual(detail["paid_cents"], 0)
        self.assertEqual(
            self.s.get_customer(self.c["id"])
            ["account_balance_cents"], 0)
        # Net cash held is zero, not 20000 for a 10000 job.
        revenue = Reports(self.s).revenue()
        self.assertEqual(
            revenue["collected_by_currency"]["USD"]
            - revenue["refunded_by_currency"]["USD"], 0)

    def test_c3_partial_settlement_splits_refund_routes(self):
        job = big_job(self.s, self.c["id"])
        payment = self.s.add_payment(10000, job_id=job["id"],
                                     method="account")
        self.s.settle_account(self.c["id"], 6000, method="card")
        refund = self.s.refund_payment(payment["id"])
        self.assertEqual(
            {(r["method"], r["amount_cents"])
             for r in refund["routes"]},
            {("card", 6000), ("account", 4000)})
        self.assertEqual(
            self.s.get_customer(self.c["id"])
            ["account_balance_cents"], 0)

    def test_c4_remove_line_below_collected_rejected(self):
        job = self.s.create_job(
            self.c["id"], "key_cutting",
            [{"description": "A", "quantity": 1,
              "unit_price_cents": 10000},
             {"description": "B", "quantity": 1,
              "unit_price_cents": 10000}],
            key_type="house", key_origin="duplication",
            deposit_percent=0)
        pay_in_full(self.s, job["id"])
        self.s.issue_invoice(job_id=job["id"])
        line_id = self.s.job_detail(job["id"])["lines"][0]["id"]
        with self.assertRaises(ConflictError):
            self.s.remove_job_line(job["id"], line_id)
        self.assertEqual(
            self.s.job_detail(job["id"])["total_cents"], 20000)

    def test_c4_discount_below_invoiced_rejected(self):
        job = big_job(self.s, self.c["id"])
        pay_in_full(self.s, job["id"])
        advance_to_ready(self.s, job["id"])
        with self.assertRaises(ConflictError):
            self.s.set_job_discount(job["id"], discount_bps=5000)
        self.assertEqual(
            self.s.job_detail(job["id"])["balance_cents"], 0)

    def test_c6_key_code_case_whitespace_clash(self):
        system = self.s.add_master_system("SYS-1", "Tower",
                                          levels=4)
        self.s.issue_key(system["id"], "master", "Alice",
                         key_code_ref="MK-1")
        for variant in ("mk-1", " MK-1 ", "Mk-1"):
            with self.assertRaises(ConflictError, msg=variant):
                self.s.issue_key(system["id"], "master", "Bob",
                                 key_code_ref=variant)


class BackupValidationTests(Base):
    """C5: every tamper listed in the review is rejected cleanly."""

    def setUp(self):
        super().setUp()
        seed_inventory(self.s)
        self.master, self.smith, self.counter = seed_staff(self.s)
        self.job = big_job(self.s, self.c["id"])
        self.payment = self.s.add_payment(
            4000, job_id=self.job["id"], method="cash")
        self.s.issue_invoice(job_id=self.job["id"])
        self.card = self.s.issue_gift_card(5000)
        self.system = self.s.add_master_system(
            "SYS-1", "Tower", levels=3)
        self.s.issue_key(self.system["id"], "master", "Alice",
                         key_code_ref="MK-1")
        self.claim = self.s.add_claim(self.job["id"], 5000)
        self.data = io_csv.backup(self.s)

    def tampered(self, mutate):
        data = copy.deepcopy(self.data)
        mutate(data["tables"])
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), data)

    def test_untampered_restores(self):
        io_csv.restore(make_service(),
                       copy.deepcopy(self.data))

    def test_c5_settings_tampers(self):
        def setting(tables, key, value):
            for row in tables["settings"]:
                if row["key"] == key:
                    row["value"] = value
        self.tampered(lambda t: setting(t, "currency",
                                        "not-a-currency!!"))
        self.tampered(lambda t: setting(t, "vat_bps", "999999999"))
        self.tampered(lambda t: setting(t, "deposit_percent",
                                        "9999"))
        self.tampered(lambda t: setting(t, "schema_version", "99"))
        self.tampered(lambda t: t["settings"].append(
            {"key": "bogus", "value": "1"}))
        self.tampered(lambda t: t["settings"].append(
            {"key": "currency", "value": "EUR"}))

    def test_c5_money_tampers(self):
        def surcharge(t):
            t["jobs"][0]["surcharge_cents"] = 50000
            t["jobs"][0]["total_cents"] += 50000
        self.tampered(surcharge)
        self.tampered(lambda t: t["jobs"][0].update(
            deposit_due_cents=9999))
        self.tampered(lambda t: t["refunds"].append({
            "id": 99, "job_id": self.job["id"],
            "retail_sale_id": 0, "payment_id": self.payment["id"],
            "amount_cents": 999999, "method": "cash",
            "currency": "USD", "reason": "",
            "created_at": "2026-03-02T10:00:00Z"}))
        self.tampered(lambda t: t["customers"][0].update(
            account_balance_cents=500000,
            credit_limit_cents=500000))
        self.tampered(lambda t: t["claims"][0].update(
            cap_cents=9999999, claimed_cents=9999999,
            approved_cents=9999999))
        self.tampered(lambda t: t["claims"][0].update(
            approved_cents=6000, status="approved",
            resolved_at="2026-03-02T10:00:00Z"))
        self.tampered(lambda t: t["invoices"][0].update(
            gross_cents=777777, net_cents=648147,
            vat_cents=129630))
        self.tampered(lambda t: t["inventory_items"][0].update(
            quantity=999999))
        self.tampered(lambda t: t["payments"][0].update(
            currency="EUR"))
        self.tampered(lambda t: t["jobs"][0].update(
            currency="ZZZZZ"))

    def test_c5_duplicate_standard_invoice(self):
        def dup(t):
            extra = dict(t["invoices"][0])
            extra["id"] = 99
            extra["number"] = "INV-000099"
            t["invoices"].append(extra)
            line = dict(t["invoice_lines"][0])
            line["id"] = 99
            line["invoice_id"] = 99
            t["invoice_lines"].append(line)
        self.tampered(dup)

    def test_c5_locksmith_state_tampers(self):
        def double_issue(t):
            row = dict(t["key_registry"][0])
            row["id"] = 99
            row["tag_code"] = "KEY-000099"
            row["holder_name"] = "Mallory"
            row["key_code_ref"] = " mk-1 "
            t["key_registry"].append(row)
        self.tampered(double_issue)
        self.tampered(lambda t: t["key_registry"][0].update(
            level="grand_master"))
        self.tampered(lambda t: t["master_systems"][0].update(
            levels=99))
        self.tampered(lambda t: t["jobs"][0].update(
            master_system_id=424242))
        self.tampered(lambda t: t["jobs"][0].update(
            key_origin="teleport"))
        self.tampered(lambda t: t["jobs"][0].update(
            ready_on="not-a-date"))
        self.tampered(lambda t: t["customers"][0].update(active=7))
        self.tampered(lambda t: t["jobs"][0].update(
            status="completed", ready_on="2026-03-02",
            completed_on="2026-03-02", qc_passed=1))
        self.tampered(lambda t: t["gift_cards"][0].update(
            status="cancelled"))
        self.tampered(lambda t: t["gift_cards"][0].update(
            initial_cents=99999))

    def test_c5_code_cut_authorization_removed(self):
        job = self.s.create_job(
            self.c["id"], "key_cutting",
            [{"service_code": "KEY-CODE"}],
            key_type="house", key_origin="code_cut",
            authorization_note="Deed shown")
        data = io_csv.backup(self.s)
        for row in data["tables"]["jobs"]:
            if row["id"] == job["id"]:
                row["authorization_note"] = ""
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), data)

    def test_c5_callout_id_hollowed(self):
        job = self.s.create_job(
            self.c["id"], "callout",
            [{"service_code": "LOCKOUT-HOME"}],
            site_address="1 Main", callout_reason="locked_out_home")
        self.s.dispatch_callout(job["id"])
        self.s.arrive_callout(job["id"])
        self.s.verify_callout_id(job["id"], "passport",
                                 id_last4="1234")
        self.s.advance_job(job["id"], "in_progress")
        data = io_csv.backup(self.s)
        for row in data["tables"]["jobs"]:
            if row["id"] == job["id"]:
                row["id_type"] = ""
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), data)

    def test_c5_crashes_become_clean_rejections(self):
        self.s.add_payment(100, job_id=self.job["id"],
                           idempotency_key="k-1")
        data = io_csv.backup(self.s)
        row = dict(data["tables"]["idempotency_keys"][0])
        row["id"] = 99
        data["tables"]["idempotency_keys"].append(row)
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), data)
        data = copy.deepcopy(self.data)
        data["tables"]["payments"][0]["amount_cents"] = 2 ** 70
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), data)


class MajorTests(Base):
    def test_m1_deposit_cap_and_idempotent_replay(self):
        job = make_job(self.s, self.c["id"])  # deposit due 900
        with self.assertRaises(ConflictError):
            self.s.add_payment(10000, job_id=job["id"],
                               kind="deposit")
        first = self.s.collect_deposit(
            job["id"], idempotency_key="dep-1")
        replay = self.s.collect_deposit(
            job["id"], idempotency_key="dep-1")
        self.assertEqual(first["id"], replay["id"])
        # Settlement replay likewise.
        job2 = big_job(self.s, self.c["id"])
        self.s.add_payment(5000, job_id=job2["id"],
                           method="account")
        s1 = self.s.settle_account(self.c["id"], 5000,
                                   idempotency_key="set-1")
        s2 = self.s.settle_account(self.c["id"], 5000,
                                   idempotency_key="set-1")
        self.assertEqual(s1["id"], s2["id"])

    def test_m2_idempotency_fingerprints_cover_tender_customer(self):
        _k, _r, padlock, _l = seed_inventory(self.s)
        card = self.s.issue_gift_card(5000)
        sale = self.s.create_retail_sale(
            [{"item_id": padlock["id"], "quantity": 1}],
            payments=[{"amount_cents": 1900, "method": "cash"}],
            idempotency_key="till-1")
        with self.assertRaises(ConflictError):
            self.s.create_retail_sale(
                [{"item_id": padlock["id"], "quantity": 1}],
                payments=[{"amount_cents": 1900,
                           "method": "gift_card",
                           "gift_card_id": card["id"]}],
                idempotency_key="till-1")
        self.assertEqual(
            self.s.get_gift_card(card["id"])["balance_cents"], 5000)
        other = seed_customer(self.s, name="Other",
                              phone="555-9999",
                              email="other@example.com")
        self.s.issue_gift_card(1000, customer_id=self.c["id"],
                               idempotency_key="gc-1")
        with self.assertRaises(ConflictError):
            self.s.issue_gift_card(1000, customer_id=other["id"],
                                   idempotency_key="gc-1")

    def test_m3_gift_refund_routes(self):
        # (a) cancelled card: refund lands on a replacement card.
        card = self.s.issue_gift_card(3000)
        job = big_job(self.s, self.c["id"], amount=3000)
        payment = self.s.add_payment(
            3000, job_id=job["id"], method="gift_card",
            gift_card_id=card["id"])
        self.s.cancel_gift_card(card["id"])
        refund = self.s.refund_payment(payment["id"])
        replacement = refund["replacement_gift_card"]
        self.assertEqual(replacement["balance_cents"], 3000)
        # (b) past-expiry active card: expiry extended, spendable.
        card2 = self.s.issue_gift_card(2000)
        job2 = big_job(self.s, self.c["id"], amount=2000)
        payment2 = self.s.add_payment(
            2000, job_id=job2["id"], method="gift_card",
            gift_card_id=card2["id"])
        self.s.clock.advance_days(400)  # past expiry, still active
        self.s.refund_payment(payment2["id"])
        card2 = self.s.get_gift_card(card2["id"])
        self.assertEqual(card2["balance_cents"], 2000)
        self.assertGreaterEqual(
            card2["expires_on"], self.s.today().isoformat())
        job3 = big_job(self.s, self.c["id"], amount=2000)
        self.s.add_payment(2000, job_id=job3["id"],
                           method="gift_card",
                           gift_card_id=card2["id"])
        # (c) future expiry run rejected.
        with self.assertRaises(ValidationError):
            self.s.expire_gift_cards(as_of="2999-01-01")

    def test_m4_retail_returns(self):
        kw1, _r, padlock, _l = seed_inventory(self.s)
        # (a) duplicate entries aggregate.
        sale = self.s.create_retail_sale(
            [{"item_id": padlock["id"], "quantity": 3}],
            payments=[{"amount_cents": 5700, "method": "cash"}])
        line_id = sale["lines"][0]["id"]
        returned = self.s.return_retail_items(
            sale["id"], [{"line_id": line_id, "quantity": 1},
                         {"line_id": line_id, "quantity": 1}])
        self.assertEqual(returned["refund_cents"], 3800)
        self.assertEqual(
            returned["lines"][0]["returned_quantity"], 2)
        # (b) discounted shares sum exactly; full return = paid.
        sale2 = self.s.create_retail_sale(
            [{"item_id": kw1["id"], "quantity": 3,
              "unit_price_cents": 100}],
            discount_cents=100,
            payments=[{"amount_cents": 200, "method": "cash"}])
        self.assertEqual(sale2["lines"][0]["line_total_cents"],
                         200)
        back = self.s.return_retail_items(
            sale2["id"],
            [{"line_id": sale2["lines"][0]["id"], "quantity": 3}])
        self.assertEqual(back["refund_cents"], 200)
        # (c) fully returned sale cannot be invoiced.
        with self.assertRaises(ConflictError):
            self.s.issue_invoice(retail_sale_id=sale2["id"])
        # Invoiced sale: return auto-credits the invoice.
        sale3 = self.s.create_retail_sale(
            [{"item_id": padlock["id"], "quantity": 1}],
            payments=[{"amount_cents": 1900, "method": "cash"}])
        invoice = self.s.issue_invoice(retail_sale_id=sale3["id"])
        self.s.return_retail_items(
            sale3["id"],
            [{"line_id": sale3["lines"][0]["id"], "quantity": 1}])
        credits = [i for i in self.s.list_invoices()
                   if i["kind"] == "credit"
                   and i["parent_invoice_id"] == invoice["id"]]
        self.assertEqual(len(credits), 1)
        self.assertEqual(credits[0]["gross_cents"], -1900)
        # (d) unpaid sale rejected at the till.
        with self.assertRaises(ConflictError):
            self.s.create_retail_sale(
                [{"item_id": padlock["id"], "quantity": 1}])

    def test_m5_credit_supplementary_bounds(self):
        job = big_job(self.s, self.c["id"])
        invoice = self.s.issue_invoice(job_id=job["id"])
        with self.assertRaises(ConflictError):
            self.s.supplementary_invoice(
                invoice["id"], 999999, "Huge credit",
                kind="credit")
        credit = self.s.supplementary_invoice(
            invoice["id"], 4000, "Goodwill", kind="credit")
        with self.assertRaises(ConflictError):
            self.s.supplementary_invoice(
                credit["id"], 888888, "On a credit")
        with self.assertRaises(ConflictError):
            self.s.supplementary_invoice(
                invoice["id"], 10001, "Too much supplement")

    def test_m6_authorization_records_cannot_be_hollowed(self):
        job = self.s.create_job(
            self.c["id"], "key_cutting",
            [{"service_code": "KEY-CODE"}],
            key_type="house", key_origin="code_cut",
            authorization_note="Deed shown")
        with self.assertRaises(ConflictError):
            self.s.update_job(job["id"], authorization_note="")
        self.s.advance_job(job["id"], "assessed")
        self.s.advance_job(job["id"], "in_progress")
        # Terminal jobs frozen.
        job2 = make_job(self.s, self.c["id"])
        self.s.cancel_job(job2["id"])
        with self.assertRaises(ConflictError):
            self.s.update_job(job2["id"], notes="edit")
        # ID records need a real last-4.
        callout = self.s.create_job(
            self.c["id"], "callout",
            [{"service_code": "LOCKOUT-HOME"}],
            site_address="1 Main")
        with self.assertRaises(ValidationError):
            self.s.verify_callout_id(callout["id"], "passport")
        with self.assertRaises(ValidationError):
            self.s.create_job(
                self.c["id"], "callout",
                [{"service_code": "LOCKOUT-HOME"}],
                site_address="1 Main", id_verified=True,
                id_type="other", id_last4="ab")
        # Required fields cannot be skipped.
        with self.assertRaises(ValidationError):
            self.s.create_job(
                self.c["id"], "key_cutting",
                [{"service_code": "KEY-HOUSE"}])
        with self.assertRaises(ValidationError):
            self.s.create_job(
                self.c["id"], "safe",
                [{"service_code": "SAFE-OPEN"}])

    def test_m7_claims_cancelled_and_cap_frozen(self):
        job = big_job(self.s, self.c["id"])
        self.s.cancel_job(job["id"])
        with self.assertRaises(ConflictError):
            self.s.add_claim(job["id"], 50000)
        job2 = big_job(self.s, self.c["id"])
        claim = self.s.add_claim(job2["id"], 100000)
        self.assertEqual(claim["cap_cents"], 100000)
        self.s.set_claim_status(claim["id"], "approved")
        with self.assertRaises(ConflictError):
            self.s.update_job(job2["id"],
                              declared_value_cents=1000000)
        claim2 = self.s.add_claim(job2["id"], 900000)
        self.assertEqual(claim2["cap_cents"], 100000)
        with self.assertRaises(ConflictError):
            self.s.set_claim_status(claim2["id"], "approved",
                                    approved_cents=900000)

    def test_m8_storage_not_repriced_and_disposal_trail(self):
        job = make_job(self.s, self.c["id"])
        advance_to_ready(self.s, job["id"])
        self.s.clock.advance_days(24)  # 10 billable days at 150
        self.s.update_settings(storage_fee_cents_per_day=10000)
        detail = self.s.accrue_storage(job["id"])
        self.assertEqual(detail["storage_fee_cents"], 1500)
        # Same-minute warnings do not qualify for disposal.
        for _ in range(3):
            self.s.record_warning(job["id"])
        self.s.clock.advance_days(80)
        self.s.accrue_storage(job["id"])
        with self.assertRaises(ConflictError):
            self.s.dispose_job(job["id"])

    def test_m9_cancel_returns_consumed_materials(self):
        kw1, _r, _p, _l = seed_inventory(self.s)
        job = make_job(self.s, self.c["id"])
        self.s.advance_job(job["id"], "assessed")
        self.s.consume_stock(kw1["id"], 3, job["id"])
        self.assertEqual(
            self.s.get_inventory_item(kw1["id"])["quantity"], 97)
        self.s.cancel_job(job["id"])
        self.assertEqual(
            self.s.get_inventory_item(kw1["id"])["quantity"], 100)
        moves = self.s.list_stock_moves(job_id=job["id"])
        self.assertEqual(moves[-1]["reason"], "job_return")

    def test_m10_payroll_snapshots_and_future(self):
        master, smith, counter = seed_staff(self.s)
        job = big_job(self.s, self.c["id"], amount=10000)
        self.s.add_payment(10000, job_id=job["id"],
                           staff_id=smith["id"])
        before = self.s.payroll(smith["id"])
        self.s.update_staff(smith["id"], commission_bps=10000)
        after = self.s.payroll(smith["id"])
        self.assertEqual(before["commission_by_currency"],
                         after["commission_by_currency"])
        # Gift-card sale + redemption count once.
        card = self.s.issue_gift_card(
            5000, staff_id=counter["id"])
        job2 = big_job(self.s, self.c["id"], amount=5000)
        self.s.add_payment(5000, job_id=job2["id"],
                           method="gift_card",
                           gift_card_id=card["id"],
                           staff_id=counter["id"])
        payroll = self.s.payroll(counter["id"])
        self.assertEqual(
            payroll["collected_by_currency"]["USD"], 5000)
        # Future shift / assignment rejected.
        with self.assertRaises(ValidationError):
            self.s.add_shift(smith["id"], "2030-01-01T08:00:00Z",
                             "2030-01-01T16:00:00Z")
        assignment = self.s.assign_job(job2["id"], smith["id"])
        with self.assertRaises(ValidationError):
            self.s.start_assignment(assignment["id"],
                                    at="2030-01-01T09:00:00Z")
        # Soft deletes keep an audit row.
        shift = self.s.add_shift(smith["id"],
                                 "2026-03-02T08:00:00Z",
                                 "2026-03-02T09:00:00Z")
        deleted = self.s.delete_shift(shift["id"])
        self.assertTrue(deleted["deleted_at"])
        self.assertEqual(self.s.list_shifts(smith["id"]), [])
        expense = self.s.add_expense("fuel", "Fuel", 1000)
        self.assertTrue(
            self.s.delete_expense(expense["id"])["deleted_at"])
        self.assertEqual(self.s.list_expenses(), [])

    def test_m11_account_currency_and_report_double_count(self):
        eur_job = big_job(self.s, self.c["id"], currency="EUR")
        self.s.add_payment(10000, job_id=eur_job["id"],
                           method="account")
        settlement = self.s.settle_account(self.c["id"], 10000)
        self.assertEqual(settlement["currency"], "EUR")
        # Collected counts cash once: settlement only.
        revenue = Reports(self.s).revenue()
        self.assertEqual(revenue["collected_by_currency"],
                         {"EUR": 10000})
        # Service mix grouped by currency.
        usd_job = big_job(self.s, self.c["id"])
        mix = Reports(self.s).service_mix()
        custom = mix["by_service"]["(custom)"]
        self.assertEqual(custom["revenue_by_currency"],
                         {"EUR": 10000, "USD": 10000})

    def test_m12_csv_import_hardening(self):
        result = io_csv.import_csv(
            self.s, "inventory",
            "sku,name,category,keyway_profile,quantity,restricted\n"
            "BLANK-R1,Restricted,key_blank,medeco,5,TRUE\n"
            "BLANK-R2,Restricted2,key_blank,medeco,5,yes\n")
        self.assertEqual(result["created"], 2)
        for sku in ("BLANK-R1", "BLANK-R2"):
            self.assertEqual(
                self.s.get_inventory_by_sku(sku)["restricted"], 1)
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.s, "customers",
                              "name,phone,phone\nA,555-1,555-2\n")
        staff_csv = "name,role,email\nJo,locksmith,jo@x.example\n"
        io_csv.import_csv(self.s, "staff", staff_csv)
        again = io_csv.import_csv(self.s, "staff", staff_csv)
        self.assertEqual(again["created"], 0)
        bom = io_csv.import_csv(
            self.s, "customers",
            "\ufeffname,phone\nBom Person,555-4242\n")
        self.assertEqual(bom["created"], 1)
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.s, "customers",
                              "name,phone\nA,555-1,extra\n")

    def test_m13_settings_bounds_and_after_hours_snapshot(self):
        with self.assertRaises(ValidationError):
            self.s.update_settings(vat_bps=100000)
        with self.assertRaises(ValidationError):
            self.s.update_settings(deposit_percent=999)
        job = self.s.create_job(
            self.c["id"], "callout",
            [{"service_code": "LOCKOUT-HOME"}],
            site_address="1 Main", after_hours=True)
        total = job["total_cents"]
        self.s.update_settings(after_hours_bps=0)
        self.s.set_job_discount(job["id"], discount_cents=0)
        self.assertEqual(
            self.s.job_detail(job["id"])["total_cents"], total)

    def test_m14_refund_completed_job_reopens_visibly(self):
        job = big_job(self.s, self.c["id"])
        advance_to_ready(self.s, job["id"])
        payment = pay_in_full(self.s, job["id"])["payments"][0]
        invoice = self.s.issue_invoice(job_id=job["id"])
        self.assertEqual(invoice["status"], "paid")
        self.s.complete_job(job["id"])
        self.s.refund_payment(payment["id"])
        detail = self.s.job_detail(job["id"])
        self.assertEqual(detail["status"], "ready")
        self.assertEqual(detail["balance_cents"], 10000)
        self.assertEqual(
            self.s.invoice_detail(invoice["id"])["status"],
            "open")


class MinorTests(Base):
    def test_dashboard_host_and_methods(self):
        from keydesk.web import make_handler

        class FakeHeaders(dict):
            def get(self, key, default=None):
                return super().get(key, default)

        handler_cls = make_handler(self.s)
        for host, ok in (("[::1]evil.com", False),
                         ("127.0.0.1:", False),
                         ("localhost.", True),
                         ("[::1]:8774", True),
                         ("evil.com", False)):
            handler = object.__new__(handler_cls)
            handler.headers = FakeHeaders({"Host": host})
            self.assertEqual(handler._host_ok(), ok, host)
        for method in ("do_HEAD", "do_OPTIONS", "do_TRACE"):
            self.assertTrue(hasattr(handler_cls, method))

    def test_zero_decimal_currency_rendering(self):
        self.assertEqual(format_money(10000, "JPY"), "10000 JPY")
        self.assertEqual(format_money(10000, "USD"), "100.00 USD")

    def test_master_shrink_and_lost_reissue_warning(self):
        system = self.s.add_master_system("SYS-1", "Tower",
                                          levels=4)
        key = self.s.issue_key(system["id"], "grand_master",
                               "Manager", key_code_ref="GM-1")
        self.s.return_key(key["id"])
        shrunk = self.s.update_master_system(system["id"],
                                             levels=2)
        self.assertEqual(shrunk["levels"], 2)
        lost = self.s.issue_key(system["id"], "sub_master",
                                "Alice", key_code_ref="M-1")
        self.s.report_key_lost(lost["id"])
        reissued = self.s.issue_key(system["id"], "sub_master",
                                    "Bob",
                                    key_code_ref="m-1")
        self.assertIn("warning", reissued)

    def test_code_records_minor(self):
        master, smith, counter = seed_staff(self.s)
        job = make_job(self.s, self.c["id"])
        record = self.s.add_code_record(
            job["id"], "PAD-9", "1234", restricted=False)
        self.assertEqual(record["code_value"], "********")
        self.assertEqual(
            self.s.list_code_records(job["id"])[0]["code_value"],
            "********")
        restricted = self.s.add_code_record(job["id"], "KW-1",
                                            "9999")
        with self.assertRaises(ConflictError):
            self.s.reveal_code_record(restricted["id"],
                                      smith["id"])
        log = self.s.list_code_access_log(restricted["id"])
        self.assertEqual(log[-1]["action"], "reveal_blocked")
        self.s.cancel_job(job["id"])
        with self.assertRaises(ConflictError):
            self.s.add_code_record(job["id"], "X", "1")


class ResidualTests(Base):
    """Residuals found by independent verification after the
    first fix pass (M7/C4 follow-ups and retail balance)."""

    def test_m7_residual_declared_value_correctable_at_intake(self):
        # Still in the initial "received" stage, no money
        # collected: a correction is allowed and sets the cap.
        job = big_job(self.s, self.c["id"], amount=100,
                      declared_value_cents=5000)
        updated = self.s.update_job(job["id"],
                                    declared_value_cents=6000)
        self.assertEqual(updated["declared_value_cents"], 6000)
        claim = self.s.add_claim(job["id"], 6000)
        self.assertEqual(claim["cap_cents"], 6000)

    def test_m7_residual_declared_value_frozen_after_intake(self):
        job = big_job(self.s, self.c["id"], amount=100,
                      declared_value_cents=5000)
        self.s.advance_job(job["id"], "assessed")
        with self.assertRaises(ConflictError):
            self.s.update_job(job["id"],
                              declared_value_cents=1000000)
        self.assertEqual(
            self.s.job_detail(job["id"])["declared_value_cents"],
            5000)
        # The cap cannot be inflated before the first claim.
        claim = self.s.add_claim(job["id"], 900000)
        self.assertEqual(claim["cap_cents"], 5000)
        with self.assertRaises(ConflictError):
            self.s.set_claim_status(claim["id"], "approved",
                                    approved_cents=900000)

    def test_m7_residual_declared_value_frozen_after_money(self):
        # Deposit collected while still at intake freezes it.
        job = big_job(self.s, self.c["id"], amount=10000,
                      declared_value_cents=5000,
                      deposit_percent=50)
        self.s.collect_deposit(job["id"])
        self.assertEqual(self.s.get_job(job["id"])["status"],
                         "received")
        with self.assertRaises(ConflictError):
            self.s.update_job(job["id"],
                              declared_value_cents=1000000)
        # A plain payment at intake freezes it too.
        job2 = big_job(self.s, self.c["id"], amount=10000,
                       declared_value_cents=5000)
        self.s.add_payment(100, job_id=job2["id"], method="cash")
        with self.assertRaises(ConflictError):
            self.s.update_job(job2["id"],
                              declared_value_cents=1000000)
        self.assertEqual(
            self.s.job_detail(job2["id"])["declared_value_cents"],
            5000)

    def test_c4_residual_add_line_after_invoice_blocked(self):
        job = big_job(self.s, self.c["id"])
        invoice = self.s.issue_invoice(job_id=job["id"])
        with self.assertRaises(ConflictError) as caught:
            self.s.add_job_line(
                job["id"],
                {"description": "Extra", "quantity": 1,
                 "unit_price_cents": 2000})
        self.assertIn("supplementary invoice",
                      str(caught.exception))
        self.assertEqual(
            self.s.job_detail(job["id"])["total_cents"], 10000)
        # The supplementary flow still works for the extra work.
        supplement = self.s.supplementary_invoice(
            invoice["id"], 2000, "Extra work")
        self.assertEqual(supplement["gross_cents"], 2000)
        # Void-first route: void the (unpaid) invoice, add the
        # line, and re-issue at the new total.
        job2 = big_job(self.s, self.c["id"])
        invoice2 = self.s.issue_invoice(job_id=job2["id"])
        self.s.void_invoice(invoice2["id"])
        self.s.add_job_line(
            job2["id"],
            {"description": "Extra", "quantity": 1,
             "unit_price_cents": 2000})
        self.assertEqual(
            self.s.job_detail(job2["id"])["total_cents"], 12000)
        reissued = self.s.issue_invoice(job_id=job2["id"])
        self.assertEqual(reissued["gross_cents"], 12000)

    def test_c4_residual_discount_reduction_after_invoice(self):
        job = self.s.create_job(
            self.c["id"], "key_cutting",
            [{"description": "Work", "quantity": 1,
              "unit_price_cents": 10000}],
            key_type="house", key_origin="duplication",
            deposit_percent=0, discount_cents=2000)
        self.assertEqual(job["total_cents"], 8000)
        invoice = self.s.issue_invoice(job_id=job["id"])
        # Removing/reducing the discount would grow the total
        # past the issued invoice: blocked, job unchanged.
        with self.assertRaises(ConflictError) as caught:
            self.s.set_job_discount(job["id"], discount_cents=0)
        self.assertIn("supplementary invoice",
                      str(caught.exception))
        with self.assertRaises(ConflictError):
            self.s.set_job_discount(job["id"],
                                    discount_cents=1000)
        self.assertEqual(
            self.s.job_detail(job["id"])["total_cents"], 8000)
        # Re-applying the same discount is not growth: allowed.
        same = self.s.set_job_discount(job["id"],
                                       discount_cents=2000)
        self.assertEqual(same["total_cents"], 8000)
        # Supplementary invoicing remains available.
        supplement = self.s.supplementary_invoice(
            invoice["id"], 2000, "Discount withdrawn")
        self.assertEqual(supplement["gross_cents"], 2000)

    def test_retail_balance_after_partial_return_is_zero(self):
        _k, _r, padlock, _l = seed_inventory(self.s)
        sale = self.s.create_retail_sale(
            [{"item_id": padlock["id"], "quantity": 3}],
            payments=[{"amount_cents": 5700, "method": "cash"}])
        self.assertEqual(sale["balance_cents"], 0)
        returned = self.s.return_retail_items(
            sale["id"],
            [{"line_id": sale["lines"][0]["id"], "quantity": 1}])
        self.assertEqual(returned["refund_cents"], 1900)
        self.assertEqual(returned["paid_cents"], 3800)
        self.assertEqual(returned["refunded_cents"], 1900)
        # The returned portion is not money owed.
        self.assertEqual(returned["balance_cents"], 0)
        self.assertEqual(
            Reports(self.s).summary()["outstanding_by_currency"],
            {})
        # A full return also leaves balance 0, not the total.
        back = self.s.return_retail_items(
            sale["id"],
            [{"line_id": sale["lines"][0]["id"], "quantity": 2}])
        self.assertEqual(back["status"], "returned")
        self.assertEqual(back["paid_cents"], 0)
        self.assertEqual(back["balance_cents"], 0)


if __name__ == "__main__":
    unittest.main()
