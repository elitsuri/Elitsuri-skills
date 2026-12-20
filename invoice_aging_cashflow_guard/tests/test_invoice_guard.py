import copy
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "invoice_guard", ROOT / "scripts" / "invoice_guard.py")
ig = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ig)


def inv(iid="inv-1", cust="cust-a", cur="USD", amt=100000, issue="2026-11-20",
        due="2026-12-20", status="open", **kw):
    d = {"id": iid, "customer_id": cust, "currency": cur, "amount_cents": amt,
         "issue_date": issue, "status": status}
    if due is not None:
        d["due_date"] = due
    d.update(kw)
    return d


def pay(pid="pay-1", cust="cust-a", cur="USD", amt=1000, date="2026-12-01",
        invoice_id="inv-1"):
    return {"id": pid, "customer_id": cust, "currency": cur,
            "amount_cents": amt, "date": date, "invoice_id": invoice_id}


def base(invoices=None, **kw):
    d = {"schema_version": 1, "as_of": "2026-12-20", "exported_at": "2026-12-19",
         "invoices": invoices if invoices is not None else [inv()],
         "payments": [], "credit_notes": []}
    d.update(kw)
    return d


def codes(report):
    return [f["code"] for f in report["findings"]]


def analyze(data):
    return ig.analyze(ig.validate_data(data))


class TestValidation(unittest.TestCase):
    def bad(self, data):
        with self.assertRaises(ig.InputError):
            ig.validate_data(data)

    def test_minimal_ok(self):
        self.assertEqual(analyze(base())["aging"]["USD"]["total_outstanding_cents"], 100000)

    def test_duplicate_json_keys(self):
        with self.assertRaises(ig.InputError):
            ig.load_text('{"schema_version":1,"schema_version":1}')

    def test_unknown_top_key(self):
        d = base(); d["surprise"] = 1; self.bad(d)

    def test_unknown_invoice_key(self):
        self.bad(base([inv(note="hi")]))

    def test_unknown_policy_key(self):
        self.bad(base(policy={"nope": 1}))

    def test_unknown_payment_key(self):
        p = pay(); p["memo"] = "x"; self.bad(base(payments=[p]))

    def test_bool_is_not_int_cents(self):
        self.bad(base([inv(amt=True)]))

    def test_float_cents_rejected(self):
        self.bad(base([inv(amt=100.0)]))

    def test_string_cents_rejected(self):
        self.bad(base([inv(amt="100000")]))

    def test_negative_cents_rejected(self):
        self.bad(base([inv(amt=-1)]))

    def test_huge_cents_rejected(self):
        self.bad(base([inv(amt=10**16)]))

    def test_zero_payment_rejected(self):
        self.bad(base(payments=[pay(amt=0)]))

    def test_duplicate_invoice_ids(self):
        self.bad(base([inv(), inv(cust="cust-b")]))

    def test_duplicate_payment_ids(self):
        self.bad(base(payments=[pay(), pay()]))

    def test_duplicate_credit_ids(self):
        c = pay(); self.bad(base(credit_notes=[c, dict(c)]))

    def test_secret_key_rejected(self):
        d = base(); d["api_key"] = "x"; self.bad(d)

    def test_nested_secret_key_rejected(self):
        self.bad(base([inv()], policy={"token": 1}))

    def test_email_customer_id_rejected(self):
        self.bad(base([inv(cust="a@example.com")]))

    def test_customer_id_with_space_rejected(self):
        self.bad(base([inv(cust="Acme Corp")]))

    def test_lowercase_currency_rejected(self):
        self.bad(base([inv(cur="usd")]))

    def test_two_letter_currency_rejected(self):
        self.bad(base([inv(cur="US")]))

    def test_datetime_rejected(self):
        self.bad(base([inv(due="2026-12-20T00:00:00")]))

    def test_naive_datetime_as_of_rejected(self):
        d = base(); d["as_of"] = "2026-12-20 10:00"; self.bad(d)

    def test_impossible_date_rejected(self):
        self.bad(base([inv(due="2026-02-30")]))

    def test_bad_status_rejected(self):
        self.bad(base([inv(status="pending")]))

    def test_missing_due_and_terms_rejected(self):
        self.bad(base([inv(due=None)]))

    def test_schema_version_bool_rejected(self):
        d = base(); d["schema_version"] = True; self.bad(d)

    def test_unknown_invoice_ref_fails_closed(self):
        self.bad(base(payments=[pay(invoice_id="inv-404")]))

    def test_payment_customer_mismatch_rejected(self):
        self.bad(base(payments=[pay(cust="cust-b")]))

    def test_payment_currency_mismatch_rejected(self):
        self.bad(base(payments=[pay(cur="EUR")]))

    def test_rates_over_10000_rejected(self):
        rates = {b: 5000 for b in ig.OVERDUE_BUCKETS}; rates["d1_30"] = 10001
        self.bad(base(policy={"collection_rates_bps": rates}))

    def test_partial_rates_rejected(self):
        self.bad(base(policy={"collection_rates_bps": {"d1_30": 5000}}))

    def test_waiver_free_text_reason_rejected(self):
        self.bad(base(waivers=[{"id": "w1", "finding_code": "hhi-high",
                                "scope_type": "global", "requester": "req-1",
                                "approver": "app-1", "reason_code": "because",
                                "expires_on": "2027-01-01"}]))

    def test_oversized_input_rejected(self):
        with self.assertRaises(ig.InputError):
            ig.load_text(" " * (ig.MAX_FILE_BYTES + 1))

    def test_too_many_invoices_rejected(self):
        self.bad(base([inv(iid=f"inv-{i}") for i in range(ig.MAX_INVOICES + 1)]))


class TestAgingAndLifecycle(unittest.TestCase):
    def bucket_amt(self, report, bucket, cur="USD"):
        return report["aging"][cur]["buckets"][bucket]["amount_cents"]

    def test_due_today_is_current(self):
        r = analyze(base([inv(due="2026-12-20")]))
        self.assertEqual(self.bucket_amt(r, "current"), 100000)

    def test_one_day_overdue(self):
        r = analyze(base([inv(due="2026-12-19")]))
        self.assertEqual(self.bucket_amt(r, "d1_30"), 100000)

    def test_boundary_30_31(self):
        r = analyze(base([inv(iid="a", due="2026-11-20"),
                          inv(iid="b", cust="cust-b", due="2026-11-19")]))
        self.assertEqual(self.bucket_amt(r, "d1_30"), 100000)
        self.assertEqual(self.bucket_amt(r, "d31_60"), 100000)

    def test_boundary_90_91(self):
        r = analyze(base([inv(iid="a", issue="2026-08-01", due="2026-09-21"),
                          inv(iid="b", cust="cust-b", issue="2026-08-01", due="2026-09-20")]))
        self.assertEqual(self.bucket_amt(r, "d61_90"), 100000)
        self.assertEqual(self.bucket_amt(r, "d91_180"), 100000)

    def test_boundary_180_181(self):
        r = analyze(base([inv(iid="a", issue="2026-05-01", due="2026-06-23"),
                          inv(iid="b", cust="cust-b", issue="2026-05-01", due="2026-06-22")]))
        self.assertEqual(self.bucket_amt(r, "d91_180"), 100000)
        self.assertEqual(self.bucket_amt(r, "d181_plus"), 100000)

    def test_terms_days_derives_due(self):
        r = analyze(base([inv(issue="2026-11-20", due=None, terms_days=30)]))
        self.assertEqual(self.bucket_amt(r, "current"), 100000)  # due 2026-12-20

    def test_terms_due_mismatch_finding(self):
        r = analyze(base([inv(issue="2026-11-20", due="2026-12-25", terms_days=30)]))
        self.assertIn("terms-due-mismatch", codes(r))

    def test_due_before_issue_finding(self):
        r = analyze(base([inv(issue="2026-12-01", due="2026-11-01")]))
        self.assertIn("due-before-issue", codes(r))

    def test_same_day_issue_due_ok(self):
        r = analyze(base([inv(issue="2026-12-20", due="2026-12-20")]))
        self.assertNotIn("due-before-issue", codes(r))

    def test_status_mismatch_paid_but_outstanding(self):
        r = analyze(base([inv(status="paid")]))
        self.assertIn("status-mismatch", codes(r))
        self.assertEqual(r["verdict"], "FAIL")

    def test_status_mismatch_open_but_fully_paid(self):
        r = analyze(base(payments=[pay(amt=100000)]))
        self.assertIn("status-mismatch", codes(r))

    def test_status_mismatch_open_with_partial(self):
        r = analyze(base(payments=[pay(amt=1000)]))
        self.assertIn("status-mismatch", codes(r))

    def test_partially_paid_consistent(self):
        r = analyze(base([inv(status="partially_paid")], payments=[pay(amt=1000)]))
        self.assertNotIn("status-mismatch", codes(r))
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 99000)

    def test_disputed_with_partial_allowed_and_frozen(self):
        r = analyze(base([inv(status="disputed", due="2026-11-01")],
                         payments=[pay(amt=1000)]))
        self.assertNotIn("status-mismatch", codes(r))
        self.assertEqual(r["chase"]["USD"]["ranked"], [])
        self.assertEqual(len(r["chase"]["USD"]["disputed_frozen"]), 1)

    def test_void_with_payments_finding_and_zero_outstanding(self):
        r = analyze(base([inv(status="void")], payments=[pay(amt=1000)]))
        self.assertIn("void-with-payments", codes(r))
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 0)

    def test_written_off_with_credit_finding(self):
        r = analyze(base([inv(status="written_off")], credit_notes=[pay(amt=1000)]))
        self.assertIn("written-off-with-payments", codes(r))

    def test_overpayment_floors_at_zero(self):
        r = analyze(base([inv(status="paid")], payments=[pay(amt=150000)]))
        self.assertIn("overpayment", codes(r))
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 0)
        f = [x for x in r["findings"] if x["code"] == "overpayment"][0]
        self.assertEqual(f["amount_cents"], 50000)

    def test_credit_exceeds_invoice(self):
        r = analyze(base([inv(status="paid")], credit_notes=[pay(amt=120000)]))
        self.assertIn("credit-exceeds-invoice", codes(r))

    def test_future_payment_excluded_not_counted(self):
        r = analyze(base(payments=[pay(amt=100000, date="2026-12-25")]))
        self.assertIn("future-dated-payment", codes(r))
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 100000)

    def test_payment_before_issue_finding_but_counted(self):
        r = analyze(base([inv(status="partially_paid")],
                         payments=[pay(amt=1000, date="2026-11-01")]))
        self.assertIn("payment-before-issue", codes(r))
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 99000)

    def test_future_invoice_excluded(self):
        r = analyze(base([inv(issue="2026-12-25", due="2027-01-25")]))
        self.assertIn("future-dated-invoice", codes(r))
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 0)

    def test_zero_amount_invoice_warns(self):
        r = analyze(base([inv(amt=0, status="paid")]))
        self.assertIn("zero-amount-invoice", codes(r))

    def test_zero_outstanding_share_is_null(self):
        r = analyze(base([inv(status="paid")], payments=[pay(amt=100000)]))
        self.assertIsNone(r["aging"]["USD"]["buckets"]["current"]["share_bps"])
        self.assertIsNone(r["concentration"]["USD"]["hhi"])

    def test_multi_currency_never_summed(self):
        r = analyze(base([inv(amt=100000), inv(iid="inv-2", cust="cust-b",
                                               cur="EUR", amt=70000)]))
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 100000)
        self.assertEqual(r["aging"]["EUR"]["total_outstanding_cents"], 70000)
        self.assertNotIn("total", {k for k in r["aging"] if k not in ("USD", "EUR")})

    def test_stale_export_warn_and_fail(self):
        d = base(); d["exported_at"] = "2026-12-10"
        self.assertIn("stale-export", codes(analyze(d)))
        d["exported_at"] = "2026-11-01"
        r = analyze(d)
        sev = [f["severity"] for f in r["findings"] if f["code"] == "stale-export"][0]
        self.assertEqual(sev, "fail")

    def test_near_duplicate_customer_flagged(self):
        r = analyze(base([inv(cust="cust-a"), inv(iid="inv-2", cust="Cust_A")]))
        self.assertIn("near-duplicate-customer", codes(r))


class TestAllocation(unittest.TestCase):
    def test_unallocated_fifo_oldest_due_first(self):
        invs = [inv(iid="inv-new", due="2026-12-20", status="open"),
                inv(iid="inv-old", issue="2026-10-01", due="2026-11-01",
                    status="partially_paid")]
        r = analyze(base(invs, payments=[pay(amt=100000, invoice_id=None)]))
        # inv-old fully covered by FIFO, inv-new untouched.
        self.assertEqual(r["aging"]["USD"]["buckets"]["current"]["amount_cents"], 100000)
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 100000)

    def test_unallocated_fifo_tie_break_issue_then_id(self):
        invs = [inv(iid="inv-b", issue="2026-11-01", due="2026-12-01",
                    status="partially_paid"),
                inv(iid="inv-a", issue="2026-11-01", due="2026-12-01",
                    status="partially_paid")]
        r = analyze(base(invs, payments=[pay(amt=150000, invoice_id=None)]))
        chase_ids = [e["invoice_id"] for e in r["chase"]["USD"]["ranked"]]
        self.assertEqual(chase_ids, ["inv-b"])  # inv-a (id first) fully paid
        self.assertEqual(r["chase"]["USD"]["ranked"][0]["outstanding_cents"], 50000)

    def test_unallocated_never_crosses_currency(self):
        invs = [inv(cur="EUR")]
        r = analyze(base(invs, payments=[pay(amt=50000, invoice_id=None)]))
        self.assertIn("unallocated-credit", codes(r))
        self.assertEqual(r["aging"]["EUR"]["total_outstanding_cents"], 100000)

    def test_unallocated_never_crosses_customer(self):
        r = analyze(base(payments=[pay(cust="cust-b", amt=50000, invoice_id=None)]))
        self.assertIn("unallocated-credit", codes(r))
        self.assertEqual(r["unallocated_remainder"][0]["amount_cents"], 50000)

    def test_unallocated_skips_void(self):
        r = analyze(base([inv(status="void")],
                         payments=[pay(amt=50000, invoice_id=None)]))
        self.assertEqual(r["unallocated_remainder"][0]["amount_cents"], 50000)

    def test_unallocated_credit_note_allocates(self):
        r = analyze(base([inv(status="partially_paid")],
                         credit_notes=[pay(amt=30000, invoice_id=None)]))
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 70000)


class TestConcentrationDso(unittest.TestCase):
    def test_concentration_hand_checked(self):
        # 60000 / 30000 / 10000 of 100000: top1 6000bps, HHI =
        # (36+9+1)/100 *10000 = 4600.
        invs = [inv(iid="a", cust="cust-a", amt=60000),
                inv(iid="b", cust="cust-b", amt=30000),
                inv(iid="c", cust="cust-c", amt=10000)]
        c = analyze(base(invs))["concentration"]["USD"]
        self.assertEqual(c["top1_share_bps"], 6000)
        self.assertEqual(c["top3_share_bps"], 10000)
        self.assertEqual(c["hhi"], 4600)
        self.assertEqual(c["customer_count"], 3)

    def test_invoice_splitting_does_not_dodge_concentration(self):
        invs = [inv(iid=f"inv-{i}", cust="cust-a", amt=10000) for i in range(6)]
        invs.append(inv(iid="inv-z", cust="cust-b", amt=40000))
        r = analyze(base(invs))
        self.assertEqual(r["concentration"]["USD"]["top1_share_bps"], 6000)
        self.assertIn("concentration-top1", codes(r))

    def test_top3_not_flagged_with_three_customers(self):
        invs = [inv(iid="a", cust="cust-a", amt=34000),
                inv(iid="b", cust="cust-b", amt=33000),
                inv(iid="c", cust="cust-c", amt=33000)]
        self.assertNotIn("concentration-top3", codes(analyze(base(invs))))

    def test_dso_not_computable_without_period_sales(self):
        d = analyze(base())["dso"]["USD"]
        self.assertFalse(d["computable"])

    def test_dso_zero_sales_not_computable(self):
        r = analyze(base(period_sales=[{"currency": "USD",
                                        "period_credit_sales_cents": 0,
                                        "period_days": 30}]))
        self.assertFalse(r["dso"]["USD"]["computable"])

    def test_dso_hand_checked_floor(self):
        # outstanding 100001, sales 300000, 30 days -> 10.0001 -> 10.00 floor
        r = analyze(base([inv(amt=100001)],
                         period_sales=[{"currency": "USD",
                                        "period_credit_sales_cents": 300000,
                                        "period_days": 30}]))
        self.assertEqual(r["dso"]["USD"]["dso_days"], "10.00")


class TestForecastChase(unittest.TestCase):
    RATES = {"d1_30": 8000, "d31_60": 6000, "d61_90": 4000,
             "d91_180": 2000, "d181_plus": 1000}

    def test_no_rates_overdue_unscheduled_not_invented(self):
        r = analyze(base([inv(due="2026-11-20")]))
        fc = r["forecast"]["by_currency"]["USD"]
        self.assertEqual(fc["unscheduled_cents"], 100000)
        self.assertTrue(all(w["total_cents"] == 0 for w in fc["weeks"]))

    def test_rates_weight_and_floor_rounding(self):
        # 99999 cents, 19d overdue, 80% -> floor(79999.2) = 79999 in week 1
        r = analyze(base([inv(amt=99999, due="2026-12-01")],
                         policy={"collection_rates_bps": self.RATES}))
        fc = r["forecast"]["by_currency"]["USD"]
        self.assertEqual(fc["weeks"][0]["expected_overdue_cents"], 79999)
        self.assertEqual(fc["unscheduled_cents"], 20000)

    def test_forecast_never_exceeds_outstanding(self):
        rates = {b: 10000 for b in ig.OVERDUE_BUCKETS}
        r = analyze(base([inv(amt=12345, due="2026-11-01",
                              promises=[{"id": "p1", "date": "2026-12-24",
                                         "amount_cents": 999999}])],
                         policy={"collection_rates_bps": rates}))
        fc = r["forecast"]["by_currency"]["USD"]
        total = sum(w["total_cents"] for w in fc["weeks"]) + fc["beyond_horizon_cents"]
        self.assertLessEqual(total, 12345)

    def test_nonmonotonic_rates_warn(self):
        rates = dict(self.RATES); rates["d181_plus"] = 9000
        r = analyze(base(policy={"collection_rates_bps": rates}))
        self.assertIn("collection-rates-nonmonotonic", codes(r))

    def test_broken_promise_detected(self):
        r = analyze(base([inv(due="2026-11-01",
                              promises=[{"id": "p1", "date": "2026-12-01",
                                         "amount_cents": 50000}])]))
        self.assertIn("broken-promise", codes(r))

    def test_promise_covered_by_later_payment_not_broken(self):
        r = analyze(base([inv(status="partially_paid", due="2026-11-01",
                              promises=[{"id": "p1", "date": "2026-12-01",
                                         "amount_cents": 50000}])],
                         payments=[pay(amt=50000, date="2026-12-05")]))
        self.assertNotIn("broken-promise", codes(r))

    def test_payment_before_promise_date_does_not_cover(self):
        r = analyze(base([inv(status="partially_paid", due="2026-11-01",
                              promises=[{"id": "p1", "date": "2026-12-01",
                                         "amount_cents": 50000}])],
                         payments=[pay(amt=50000, date="2026-11-15")]))
        self.assertIn("broken-promise", codes(r))

    def test_promise_due_today_not_broken(self):
        r = analyze(base([inv(promises=[{"id": "p1", "date": "2026-12-20",
                                         "amount_cents": 50000}])]))
        self.assertNotIn("broken-promise", codes(r))

    def test_multiple_promises_sequential_coverage(self):
        # Two 40k promises, one 50k payment after both: first covered,
        # second short by 30k.
        r = analyze(base([inv(status="partially_paid", due="2026-11-01",
                              promises=[{"id": "p1", "date": "2026-11-10",
                                         "amount_cents": 40000},
                                        {"id": "p2", "date": "2026-11-20",
                                         "amount_cents": 40000}])],
                         payments=[pay(amt=50000, date="2026-12-01")]))
        broken = [f for f in r["findings"] if f["code"] == "broken-promise"]
        self.assertEqual(len(broken), 1)
        self.assertEqual(broken[0]["amount_cents"], 30000)

    def test_future_promise_scheduled_in_its_week(self):
        r = analyze(base([inv(due="2026-11-01",
                              promises=[{"id": "p1", "date": "2026-12-30",
                                         "amount_cents": 40000}])]))
        fc = r["forecast"]["by_currency"]["USD"]
        self.assertEqual(fc["weeks"][1]["scheduled_cents"], 40000)  # 12-28..01-03
        self.assertEqual(fc["unscheduled_cents"], 60000)

    def test_due_beyond_horizon(self):
        r = analyze(base([inv(due="2027-06-01")],
                         policy={"forecast_weeks": 4}))
        fc = r["forecast"]["by_currency"]["USD"]
        self.assertEqual(fc["beyond_horizon_cents"], 100000)

    def test_chase_ranking_and_small_balance(self):
        invs = [inv(iid="big", amt=100000, due="2026-11-20"),
                inv(iid="small", cust="cust-b", amt=400, due="2026-11-20"),
                inv(iid="current", cust="cust-c", amt=90000, due="2026-12-27")]
        ch = analyze(base(invs))["chase"]["USD"]
        self.assertEqual([e["invoice_id"] for e in ch["ranked"]], ["big"])
        self.assertEqual(ch["small_balance_excluded_count"], 1)

    def test_chase_score_formula(self):
        # 100000, 30d overdue, 0 broken: 100000*(10000+1500)//10000 = 115000
        ch = analyze(base([inv(due="2026-11-20")]))["chase"]["USD"]
        self.assertEqual(ch["ranked"][0]["score"], 115000)
        self.assertIn("OVERDUE_1_30", ch["ranked"][0]["reason_codes"])


class TestPolicyWaivers(unittest.TestCase):
    def waiver(self, **kw):
        w = {"id": "w1", "finding_code": "hhi-high", "scope_type": "currency",
             "scope_id": "USD", "requester": "req-1", "approver": "app-1",
             "reason_code": "customer_agreement", "expires_on": "2027-01-31"}
        w.update(kw); return w

    def concentrated(self, **kw):
        return base([inv(amt=100000)], **kw)  # single customer: HHI 10000

    def test_policy_weakening_flagged_and_clamped(self):
        r = analyze(base(policy={"concentration_top1_max_bps": 9900}))
        self.assertIn("policy-weakening", codes(r))
        self.assertEqual(r["policy_effective"]["concentration_top1_max_bps"], 8000)
        self.assertEqual(r["verdict"], "FAIL")

    def test_forecast_weeks_capped(self):
        r = analyze(base(policy={"forecast_weeks": 100}))
        self.assertIn("policy-weakening", codes(r))
        self.assertEqual(r["forecast"]["forecast_weeks"], 26)

    def test_waiver_applies_but_verdict_not_clean(self):
        r = analyze(self.concentrated(waivers=[self.waiver()]))
        f = [x for x in r["findings"] if x["code"] == "hhi-high"][0]
        self.assertEqual(f["waived_by"], "w1")
        self.assertNotEqual(r["verdict"], "PASS")

    def test_expired_waiver_not_applied(self):
        r = analyze(self.concentrated(waivers=[self.waiver(expires_on="2026-12-20")]))
        self.assertIn("expired-waiver", codes(r))
        f = [x for x in r["findings"] if x["code"] == "hhi-high"][0]
        self.assertIsNone(f["waived_by"])

    def test_self_approved_waiver_invalid(self):
        r = analyze(self.concentrated(waivers=[self.waiver(approver="req-1")]))
        self.assertIn("invalid-waiver", codes(r))

    def test_nonwaivable_overpayment(self):
        w = self.waiver(finding_code="overpayment", scope_type="invoice",
                        scope_id="inv-1")
        r = analyze(base([inv(status="paid")], payments=[pay(amt=150000)],
                         waivers=[w]))
        self.assertIn("invalid-waiver", codes(r))
        f = [x for x in r["findings"] if x["code"] == "overpayment"][0]
        self.assertIsNone(f["waived_by"])

    def test_unmatched_waiver_warns(self):
        r = analyze(base(waivers=[self.waiver(finding_code="dso-high")]))
        self.assertIn("unmatched-waiver", codes(r))

    def test_unknown_code_waiver_invalid(self):
        r = analyze(base(waivers=[self.waiver(finding_code="no-such-code")]))
        self.assertIn("invalid-waiver", codes(r))


class TestMaskingFingerprintCli(unittest.TestCase):
    def test_masked_hides_ids(self):
        r = analyze(base([inv(due="2026-11-01")]))
        masked = ig.mask_report(r, "salt-xyz")
        blob = json.dumps(masked)
        self.assertNotIn("cust-a", blob)
        self.assertNotIn("inv-1", blob)
        self.assertIn("cust-", blob)

    def test_masked_bucket_amounts(self):
        r = analyze(base([inv(amt=123456, due="2026-11-01")]))
        masked = ig.mask_report(r, "s", bucket_amounts=True)
        self.assertEqual(masked["aging"]["USD"]["total_outstanding_cents"], 120000)

    def test_fingerprint_stable_under_key_and_list_reorder(self):
        d1 = base([inv(iid="a"), inv(iid="b", cust="cust-b")])
        d2 = json.loads(json.dumps(d1))
        d2["invoices"] = list(reversed(d2["invoices"]))
        d2 = {k: d2[k] for k in reversed(list(d2))}
        self.assertEqual(ig.fingerprint(d1), ig.fingerprint(d2))

    def test_fingerprint_sensitive_to_amount(self):
        d1 = base(); d2 = copy.deepcopy(d1)
        d2["invoices"][0]["amount_cents"] += 1
        self.assertNotEqual(ig.fingerprint(d1), ig.fingerprint(d2))

    def run_cli(self, *args, data=None, env=None):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(data if data is not None else base(), fh)
            path = fh.name
        try:
            return subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "invoice_guard.py"),
                 *args, path], capture_output=True, text=True,
                env={**os.environ, **(env or {})})
        finally:
            os.unlink(path)

    def test_cli_check_pass_exit_0(self):
        data = json.loads((ROOT / "examples" / "receivables-healthy.json").read_text())
        p = self.run_cli("check", data=data)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("PASS", p.stdout)

    def test_cli_check_fail_exit_3(self):
        data = json.loads((ROOT / "examples" / "receivables-unhealthy.json").read_text())
        p = self.run_cli("check", data=data)
        self.assertEqual(p.returncode, 3)

    def test_cli_input_error_exit_1_never_pass(self):
        p = self.run_cli("check", data={"bogus": True})
        self.assertEqual(p.returncode, 1)
        self.assertNotIn("Verdict: PASS", p.stdout)

    def test_cli_json_output_deterministic(self):
        p1 = self.run_cli("check", "--json")
        p2 = self.run_cli("check", "--json")
        self.assertEqual(p1.stdout, p2.stdout)
        json.loads(p1.stdout)

    def test_cli_masked_requires_salt(self):
        env = {k: v for k, v in os.environ.items() if k != "INVOICE_GUARD_SALT"}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(base(), fh); path = fh.name
        try:
            p = subprocess.run([sys.executable,
                                str(ROOT / "scripts" / "invoice_guard.py"),
                                "check", "--masked", path],
                               capture_output=True, text=True, env=env)
            self.assertEqual(p.returncode, 1)
        finally:
            os.unlink(path)

    def test_cli_validate_and_fingerprint(self):
        self.assertEqual(self.run_cli("validate").returncode, 0)
        p = self.run_cli("fingerprint")
        self.assertEqual(p.returncode, 0)
        self.assertRegex(p.stdout.strip(), r"^[0-9a-f]{64}$")

    def test_healthy_example_numbers(self):
        data = json.loads((ROOT / "examples" / "receivables-healthy.json").read_text())
        r = analyze(data)
        self.assertEqual(r["verdict"], "PASS")
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 400000)
        self.assertEqual(r["dso"]["USD"]["dso_days"], "10.00")
        fc = r["forecast"]["by_currency"]["USD"]["weeks"]
        self.assertEqual((fc[0]["total_cents"], fc[1]["total_cents"]), (300000, 100000))

    def test_unhealthy_example_numbers(self):
        data = json.loads((ROOT / "examples" / "receivables-unhealthy.json").read_text())
        r = analyze(data)
        self.assertEqual(r["verdict"], "FAIL")
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 335000)
        self.assertEqual(r["aging"]["USD"]["overdue_cents"], 310000)
        self.assertEqual(r["concentration"]["USD"]["hhi"], 6302)
        self.assertEqual(r["dso"]["USD"]["dso_days"], "15.00")
        self.assertFalse(r["dso"]["EUR"]["computable"])
        fc = r["forecast"]["by_currency"]["USD"]
        self.assertEqual(fc["weeks"][0]["total_cents"], 73000)
        self.assertEqual(fc["weeks"][3]["total_cents"], 40000)
        self.assertEqual(fc["unscheduled_cents"], 222000)
        chase = r["chase"]["USD"]["ranked"]
        self.assertEqual([e["invoice_id"] for e in chase], ["inv-1", "inv-2"])
        self.assertEqual(chase[0]["score"], 411000)


class TestReviewRound1(unittest.TestCase):
    """Regression tests for independent-review round 1 findings 1-17."""

    def run_cli(self, *args, data=None, raw_text=None):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write(raw_text if raw_text is not None
                     else json.dumps(data if data is not None else base()))
            path = fh.name
        try:
            return subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "invoice_guard.py"),
                 *args, path], capture_output=True, text=True)
        finally:
            os.unlink(path)

    # 1. Masked report / errors must not leak any raw id.
    def test_masked_hides_payment_and_waiver_ids(self):
        data = base(
            [inv(iid="inv-secret-1", cust="cust-secret-1")],
            payments=[pay(pid="pay-secret-1", cust="cust-other-secret-1",
                          amt=5000, invoice_id=None)],
            waivers=[{"id": "waiver-secret-1", "finding_code": "hhi-high",
                      "scope_type": "currency", "scope_id": "USD",
                      "requester": "req-1", "approver": "app-1",
                      "reason_code": "customer_agreement",
                      "expires_on": "2027-01-31"}])
        masked = ig.mask_report(analyze(data), "salt")
        blob = json.dumps(masked)
        self.assertNotIn("secret", blob)
        self.assertTrue(masked["unallocated_remainder"][0]["id"].startswith("id-"))
        waived = [f for f in masked["findings"] if f["waived_by"]]
        self.assertTrue(waived and waived[0]["waived_by"].startswith("waiver-"))

    def test_masked_unhealthy_example_no_raw_ids(self):
        data = json.loads((ROOT / "examples" / "receivables-unhealthy.json").read_text())
        blob = json.dumps(ig.mask_report(analyze(data), "salt",
                                         bucket_amounts=True))
        for raw in ("inv-1", "inv-2", "inv-3", "inv-4", "inv-5", "inv-6",
                    "cust-x", "cust-y", "cust-z", "pay-2", "pay-5",
                    "pay-unalloc", "prom-1", "prom-4"):
            # Quoted: hash prefixes like inv-2be44... must not false-positive.
            self.assertNotIn(f'"{raw}"', blob)

    def test_masked_error_path_scrubs_ids_and_keys(self):
        data = base([inv(iid="dup-secret-id"),
                     inv(iid="dup-secret-id", cust="cust-b")])
        data["leak@example.com"] = 1
        for extra in (["--json"], []):
            p = self.run_cli("check", "--masked", "--salt", "s", *extra,
                             data=data)
            self.assertEqual(p.returncode, 1)
            self.assertNotIn("dup-secret-id", p.stderr)
            self.assertNotIn("leak@example.com", p.stderr)
            self.assertIn("suppressed", p.stderr)

    # 2. Bucketed amounts are consistent and cannot recover exact values.
    def test_bucket_amounts_consistent(self):
        data = json.loads((ROOT / "examples" / "receivables-unhealthy.json").read_text())
        m = ig.mask_report(analyze(data), "salt", bucket_amounts=True)
        for cur, a in m["aging"].items():
            self.assertEqual(a["total_outstanding_cents"],
                             sum(b["amount_cents"] for b in a["buckets"].values()))
            self.assertEqual(a["overdue_cents"], sum(
                a["buckets"][b]["amount_cents"] for b in ig.OVERDUE_BUCKETS))
            self.assertEqual(m["concentration"][cur]["total_outstanding_cents"],
                             a["total_outstanding_cents"])
            self.assertEqual(m["concentration"][cur]["hhi"] % 500, 0)
            for e in m["chase"][cur]["ranked"]:
                self.assertEqual(e["score"] % 10000, 0)
                self.assertEqual(e["outstanding_cents"] % 10000, 0)
        for fc in m["forecast"]["by_currency"].values():
            for w in fc["weeks"]:
                self.assertEqual(w["total_cents"],
                                 w["scheduled_cents"] + w["expected_overdue_cents"])
        self.assertEqual(m["dso"]["USD"]["dso_days_x100"] % 100, 0)
        self.assertTrue(m["dso"]["USD"]["dso_days"].endswith(".00"))
        # Policy thresholds are policy, not balances: never bucketed.
        self.assertEqual(m["policy_effective"]["small_balance_threshold_cents"], 500)

    # 3. FIFO: before-issue flagged (non-waivable); disputed skipped.
    def test_fifo_backdated_unallocated_flagged_not_clean_pass(self):
        r = analyze(base([inv(status="paid")],
                         payments=[pay(amt=100000, date="2020-01-01",
                                       invoice_id=None)]))
        self.assertIn("payment-before-issue", codes(r))
        self.assertNotEqual(r["verdict"], "PASS")
        r = analyze(base([inv(status="paid")],
                         credit_notes=[pay(amt=100000, date="2020-01-01",
                                           invoice_id=None)]))
        self.assertIn("credit-before-issue", codes(r))
        w = {"id": "w1", "finding_code": "payment-before-issue",
             "scope_type": "global", "requester": "req-1",
             "approver": "app-1", "reason_code": "data_migration",
             "expires_on": "2027-01-31"}
        r = analyze(base([inv(status="paid")],
                         payments=[pay(amt=100000, date="2020-01-01",
                                       invoice_id=None)], waivers=[w]))
        self.assertIn("invalid-waiver", codes(r))

    def test_fifo_skips_disputed_invoice(self):
        invs = [inv(iid="inv-d", status="disputed", due="2026-11-01"),
                inv(iid="inv-o", status="partially_paid", due="2026-12-01")]
        r = analyze(base(invs, payments=[pay(amt=50000, invoice_id=None)]))
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 150000)
        self.assertEqual(r["unallocated_remainder"], [])
        self.assertEqual(r["chase"]["USD"]["disputed_frozen"][0]["outstanding_cents"],
                         100000)
        r = analyze(base([inv(status="disputed", due="2026-11-01")],
                         payments=[pay(amt=50000, invoice_id=None)]))
        self.assertEqual(r["unallocated_remainder"][0]["amount_cents"], 50000)
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 100000)

    # 4. Lifecycle totals, void/written-off share gate, empty export.
    def test_lifecycle_totals_and_void_share_fail(self):
        invs = [inv(iid="a", amt=100000),
                inv(iid="b", cust="cust-b", amt=900000, status="void"),
                inv(iid="c", cust="cust-c", amt=900000, status="written_off")]
        r = analyze(base(invs))
        lc = r["aging"]["USD"]["lifecycle"]
        self.assertEqual(lc["void"], {"invoice_count": 1, "amount_cents": 900000})
        self.assertEqual(lc["written_off"]["amount_cents"], 900000)
        self.assertEqual(lc["gross_issued_cents"], 1900000)
        self.assertEqual(lc["void_written_off_cents"], 1800000)
        f = [x for x in r["findings"]
             if x["code"] == "void-written-off-share-high"][0]
        self.assertEqual(f["severity"], "fail")  # 94.7% > 2 x 20% policy
        self.assertEqual(r["verdict"], "FAIL")

    def test_void_share_warn_band_and_paid_totals(self):
        invs = [inv(iid="a", amt=750000),
                inv(iid="b", cust="cust-b", amt=250000, status="void")]
        r = analyze(base(invs))
        f = [x for x in r["findings"]
             if x["code"] == "void-written-off-share-high"][0]
        self.assertEqual(f["severity"], "warn")  # 25% > 20%, <= 40%
        data = json.loads((ROOT / "examples" / "receivables-healthy.json").read_text())
        lc = analyze(data)["aging"]["USD"]["lifecycle"]
        self.assertEqual(lc["paid"], {"invoice_count": 1, "amount_cents": 50000})
        self.assertEqual(lc["gross_issued_cents"], 450000)

    def test_empty_export_never_clean_pass(self):
        r = analyze(base([]))
        self.assertIn("empty-export", codes(r))
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")
        self.assertEqual(r["exit_code"], 2)

    # 5. Promise semantics.
    def test_promise_paid_on_promise_date_not_broken(self):
        r = analyze(base([inv(status="partially_paid", due="2026-11-01",
                              promises=[{"id": "p1", "date": "2026-12-01",
                                         "amount_cents": 50000}])],
                         payments=[pay(amt=50000, date="2026-12-01")]))
        self.assertNotIn("broken-promise", codes(r))

    def test_promise_invoice_prepaid_in_full_not_broken(self):
        r = analyze(base([inv(status="paid", due="2026-11-01",
                              promises=[{"id": "p1", "date": "2026-12-01",
                                         "amount_cents": 50000}])],
                         payments=[pay(amt=100000, date="2026-11-15")]))
        self.assertNotIn("broken-promise", codes(r))

    def test_promise_credit_settled_after_not_broken(self):
        r = analyze(base([inv(status="paid", due="2026-11-01",
                              promises=[{"id": "p1", "date": "2026-12-01",
                                         "amount_cents": 50000}])],
                         credit_notes=[pay(amt=100000, date="2026-12-05")]))
        self.assertNotIn("broken-promise", codes(r))

    def test_promise_partial_payment_still_broken_shortfall(self):
        r = analyze(base([inv(status="partially_paid", due="2026-11-01",
                              promises=[{"id": "p1", "date": "2026-12-01",
                                         "amount_cents": 50000}])],
                         payments=[pay(amt=20000, date="2026-12-05")]))
        f = [x for x in r["findings"] if x["code"] == "broken-promise"][0]
        self.assertEqual(f["amount_cents"], 30000)

    # 6. Chase score never negative.
    def test_chase_score_floored_for_future_due_broken_promise(self):
        r = analyze(base([inv(issue="2026-11-20", due="2027-06-01",
                              promises=[{"id": "p1", "date": "2026-12-01",
                                         "amount_cents": 50000}])]))
        entry = r["chase"]["USD"]["ranked"][0]
        self.assertLess(entry["days_overdue"], 0)
        self.assertEqual(entry["broken_promises"], 1)
        self.assertEqual(entry["score"], 150000)  # 100000*(10000+0+5000)//10000

    # 7. Waiver gaming.
    def _waiver(self, **kw):
        w = {"id": "w1", "finding_code": "hhi-high", "scope_type": "currency",
             "scope_id": "USD", "requester": "alice", "approver": "bob",
             "reason_code": "customer_agreement", "expires_on": "2027-01-31"}
        w.update(kw); return w

    def test_waiver_self_approval_normalized(self):
        for approver in ("Alice", "ALICE", "alice-1"):
            req = "alice_1" if approver == "alice-1" else "alice"
            r = analyze(base([inv()], waivers=[
                self._waiver(requester=req, approver=approver)]))
            self.assertIn("invalid-waiver", codes(r), approver)

    def test_waiver_lifetime_capped(self):
        r = analyze(base([inv()], waivers=[self._waiver(expires_on="2099-01-01")]))
        self.assertIn("invalid-waiver", codes(r))
        r = analyze(base([inv()], waivers=[self._waiver(expires_on="2027-12-22")]))
        self.assertIn("invalid-waiver", codes(r))  # as_of + 367 days
        r = analyze(base([inv()], waivers=[self._waiver(expires_on="2027-12-21")]))
        self.assertNotIn("invalid-waiver", codes(r))  # as_of + 366 days: ok

    def test_terms_due_mismatch_nonwaivable(self):
        w = self._waiver(finding_code="terms-due-mismatch",
                         scope_type="invoice", scope_id="inv-1")
        r = analyze(base([inv(issue="2026-11-20", due="2026-12-25",
                              terms_days=30)], waivers=[w]))
        self.assertIn("invalid-waiver", codes(r))
        f = [x for x in r["findings"] if x["code"] == "terms-due-mismatch"][0]
        self.assertIsNone(f["waived_by"])

    # 8. FIFO performance at scale (loose bound; correctness asserted).
    def test_fifo_large_case_fast_and_correct(self):
        import time
        invs = [inv(iid=f"inv-{i:05d}", amt=1000, issue="2026-01-01",
                    due="2026-02-01", status="partially_paid")
                for i in range(2000)]
        pays = [pay(pid=f"pay-{i:05d}", amt=500, date="2026-01-15",
                    invoice_id=None) for i in range(2000)]
        start = time.monotonic()
        r = analyze(base(invs, payments=pays))
        elapsed = time.monotonic() - start
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 1000000)
        self.assertLess(elapsed, 5.0)

    # 9-10. Argparse exit code; schema_version exact int.
    def test_argparse_usage_error_exits_1_not_2(self):
        self.assertEqual(self.run_cli("check", "--bogus").returncode, 1)
        p = subprocess.run([sys.executable,
                            str(ROOT / "scripts" / "invoice_guard.py")],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)

    def test_schema_version_float_rejected(self):
        for v in (1.0, "1", True):
            d = base(); d["schema_version"] = v
            with self.assertRaises(ig.InputError):
                ig.validate_data(d)

    # 11. Exact HHI / DSO threshold comparisons.
    def test_hhi_exact_comparison_below_display_floor(self):
        # True HHI 3500.93 floors to 3500 but must trip hhi_max=3500.
        invs = [inv(iid="a", cust="cust-a", amt=43687),
                inv(iid="b", cust="cust-b", amt=30000),
                inv(iid="c", cust="cust-c", amt=26313)]
        r = analyze(base(invs))
        self.assertEqual(r["concentration"]["USD"]["hhi"], 3500)
        self.assertIn("hhi-high", codes(r))

    def test_dso_exact_comparison_below_display_floor(self):
        # True DSO 30.001 days displays 30.00 but must trip max 30.
        r = analyze(base([inv(amt=300010)],
                         period_sales=[{"currency": "USD",
                                        "period_credit_sales_cents": 300000,
                                        "period_days": 30}],
                         policy={"max_dso_days": 30}))
        self.assertEqual(r["dso"]["USD"]["dso_days"], "30.00")
        self.assertIn("dso-high", codes(r))

    # 12. Text discloses policy; extreme terms warn.
    def test_text_report_discloses_policy_and_extreme_terms(self):
        text = ig.render_text(analyze(base()), "check")
        self.assertIn("policy: top1<=5000bps", text)
        self.assertIn("void/written-off<=2000bps", text)
        r = analyze(base([inv(issue="2026-01-01", due=None, terms_days=3650)]))
        self.assertIn("extreme-terms", codes(r))
        self.assertNotEqual(r["verdict"], "PASS")
        r = analyze(base(policy={"concentration_top1_max_bps": 8000}))
        self.assertIn("top1<=8000bps", ig.render_text(r, "check"))

    # 13. Unallocated excess escalation.
    def test_unallocated_excess_fail_vs_warn(self):
        r = analyze(base([inv(status="paid")],
                         payments=[pay(amt=300000, invoice_id=None)]))
        f = [x for x in r["findings"]
             if x["code"] == "unallocated-credit-excess"][0]
        self.assertEqual(f["severity"], "fail")
        # Remainder below what the customer still owes (disputed): warn only.
        invs = [inv(iid="a", status="paid"),
                inv(iid="b", status="disputed", due="2026-11-01")]
        r = analyze(base(invs, payments=[pay(amt=150000, invoice_id=None)]))
        self.assertIn("unallocated-credit", codes(r))
        self.assertNotIn("unallocated-credit-excess", codes(r))
        # Remainder at/below small-balance threshold: warn only.
        r = analyze(base([inv(status="paid")],
                         payments=[pay(amt=100400, invoice_id=None)]))
        self.assertNotIn("unallocated-credit-excess", codes(r))

    # 14. Waiver order invariance (result + fingerprint).
    def test_waiver_order_swap_invariant(self):
        wa = self._waiver(id="w-a", scope_type="global", scope_id=None)
        wb = self._waiver(id="w-b", scope_type="global", scope_id=None)
        del wa["scope_id"]; del wb["scope_id"]
        d1 = base([inv()], waivers=[wa, wb])
        d2 = base([inv()], waivers=[wb, wa])
        r1, r2 = analyze(d1), analyze(d2)
        self.assertEqual(ig.fingerprint(d1), ig.fingerprint(d2))
        self.assertEqual(
            [(f["code"], f["waived_by"]) for f in r1["findings"]],
            [(f["code"], f["waived_by"]) for f in r2["findings"]])
        f = [x for x in r1["findings"] if x["code"] == "hhi-high"][0]
        self.assertEqual(f["waived_by"], "w-a")  # canonical order wins

    # 15. Stale-export boundary semantics.
    def test_stale_export_max_zero_boundaries(self):
        pol = {"max_export_age_days": 0}
        d = base(policy=pol)  # exported 2026-12-19, age 1
        f = [x for x in analyze(d)["findings"] if x["code"] == "stale-export"][0]
        self.assertEqual(f["severity"], "warn")
        d["exported_at"] = "2026-12-18"  # age 2
        f = [x for x in analyze(d)["findings"] if x["code"] == "stale-export"][0]
        self.assertEqual(f["severity"], "fail")
        d["exported_at"] = "2026-12-20"  # age 0: same-day only, ok
        self.assertNotIn("stale-export", codes(analyze(d)))

    # 16. Section commands carry verdict; --masked rejected where N/A.
    def test_section_commands_show_verdict(self):
        data = json.loads((ROOT / "examples" / "receivables-unhealthy.json").read_text())
        p = self.run_cli("aging", data=data)
        self.assertEqual(p.returncode, 0)
        self.assertIn("Verdict: FAIL", p.stdout)
        self.assertIn("concentration-top1", p.stdout)
        for section in ("aging", "forecast", "chase"):
            p = self.run_cli(section, "--json", data=data)
            out = json.loads(p.stdout)
            self.assertEqual(out["verdict"], "FAIL", section)
            self.assertGreater(out["findings_summary"]["fail"], 0, section)
            self.assertIn("section", out, section)

    def test_masked_rejected_for_fingerprint_and_validate(self):
        for cmd in ("fingerprint", "validate"):
            p = self.run_cli(cmd, "--masked", "--salt", "s")
            self.assertEqual(p.returncode, 1, cmd)
            self.assertIn("not supported", p.stderr, cmd)

    # 17. Misc.
    def test_derived_due_date_beyond_2100_rejected(self):
        with self.assertRaises(ig.InputError):
            ig.validate_data(base([inv(issue="2100-06-01", due=None,
                                       terms_days=3650)]))

    def test_deeply_nested_json_clean_error(self):
        nested = '{"a":' + "[" * 5000 + "]" * 5000 + "}"
        with self.assertRaises(ig.InputError):
            ig.validate_data(ig.load_text(nested))
        p = self.run_cli("check", raw_text=nested)
        self.assertEqual(p.returncode, 1)
        self.assertNotIn("Traceback", p.stderr)

    def test_forecast_currency_set_matches_other_sections(self):
        r = analyze(base(period_sales=[{"currency": "EUR",
                                        "period_credit_sales_cents": 100000,
                                        "period_days": 30}]))
        self.assertEqual(set(r["forecast"]["by_currency"]), {"USD", "EUR"})
        self.assertEqual(set(r["aging"]), set(r["forecast"]["by_currency"]))
        self.assertEqual(set(r["chase"]), set(r["forecast"]["by_currency"]))
        eur = r["forecast"]["by_currency"]["EUR"]
        self.assertTrue(all(w["total_cents"] == 0 for w in eur["weeks"]))

    def test_promise_due_today_scheduled_week1(self):
        r = analyze(base([inv(due="2026-11-01",
                              promises=[{"id": "p1", "date": "2026-12-20",
                                         "amount_cents": 40000}])]))
        self.assertNotIn("broken-promise", codes(r))
        fc = r["forecast"]["by_currency"]["USD"]
        self.assertEqual(fc["weeks"][0]["scheduled_cents"], 40000)
        self.assertEqual(fc["unscheduled_cents"], 60000)

    def test_name_like_id_format_only(self):
        # Format check only: a name-shaped token passes; docs require the
        # exporter to use opaque ids (tool cannot detect names).
        r = analyze(base([inv(cust="JohnSmith")]))
        self.assertEqual(r["aging"]["USD"]["total_outstanding_cents"], 100000)


if __name__ == "__main__":
    unittest.main()
