import copy
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import payment_reconciliation_guard as g

AS_OF = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
SCRIPT = os.path.join(ROOT, "scripts", "payment_reconciliation_guard.py")


def base():
    return g.template_export(AS_OF)


def report(export=None, policy=None):
    export = base() if export is None else export
    raw = g.validate_policy(copy.deepcopy(export.get("policy") or {}), "policy")
    if policy:
        raw.update(g.validate_policy(policy, "policy"))
    return g.build_report(export, raw, AS_OF)


def rules(rep):
    return [f["rule"] for f in rep["findings"]]


def has(rep, rule):
    return rule in rules(rep)


def run_cli(*args, stdin=None):
    return subprocess.run([sys.executable, SCRIPT, *args],
                          capture_output=True, text=True, input=stdin)


def write_tmp(data, raw=False):
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w") as fh:
        fh.write(data if raw else json.dumps(data))
    return path


class HealthyTests(unittest.TestCase):
    def test_template_passes(self):
        rep = report()
        self.assertEqual(rep["verdict"], "PASS")
        self.assertEqual(rep["findings"], [])

    def test_exit_code_pass(self):
        self.assertEqual(g.exit_code_for("PASS"), 0)

    def test_exit_code_findings(self):
        for v in ("FAIL", "PASS_WITH_WARNINGS", "PASS_WITH_WAIVERS"):
            self.assertEqual(g.exit_code_for(v), 1)

    def test_metrics_denominators(self):
        rates = {r["name"]: r for r in report()["metrics"]["rates"]}
        self.assertEqual((rates["reconciliation_rate"]["numerator"],
                          rates["reconciliation_rate"]["denominator"]), (3, 3))
        self.assertEqual(rates["fee_accuracy"]["value"], 1.0)

    def test_multi_currency_separated(self):
        by = report()["metrics"]["by_currency"]
        self.assertEqual(by["USD"]["captured_cents"], 15000)
        self.assertEqual(by["EUR"]["captured_cents"], 2000)

    def test_checks_run_positive_no_skips(self):
        rep = report()
        self.assertGreater(rep["checks_run"], 0)
        self.assertEqual(rep["checks_skipped_missing_data"], 0)


class SchemaTests(unittest.TestCase):
    def test_unknown_field(self):
        e = base(); e["orders"][0]["surprise"] = 1
        self.assertTrue(has(report(e), "unknown-field"))

    def test_unknown_top_level(self):
        e = base(); e["zzz"] = []
        self.assertTrue(has(report(e), "unknown-field"))

    def test_missing_field(self):
        e = base(); del e["orders"][0]["total_cents"]
        self.assertTrue(has(report(e), "missing-field"))

    def test_missing_list(self):
        e = base(); del e["refunds"]
        self.assertTrue(has(report(e), "missing-field"))

    def test_null_list_rejected(self):
        e = base(); e["payments"] = None
        self.assertTrue(has(report(e), "invalid-type"))

    def test_null_lines_rejected(self):
        e = base(); e["payouts"][0]["lines"] = None
        self.assertTrue(has(report(e), "invalid-type"))

    def test_null_non_nullable_scalar(self):
        e = base(); e["orders"][0]["total_cents"] = None
        self.assertTrue(has(report(e), "invalid-type"))

    def test_bool_is_not_int(self):
        e = base(); e["orders"][0]["total_cents"] = True
        self.assertTrue(has(report(e), "invalid-type"))

    def test_string_amount_rejected(self):
        e = base(); e["payments"][0]["captured_cents"] = "10000"
        self.assertTrue(has(report(e), "invalid-type"))

    def test_negative_order_total(self):
        e = base(); e["orders"][0]["total_cents"] = -5
        self.assertTrue(has(report(e), "invalid-value"))

    def test_zero_refund_amount(self):
        e = base(); e["refunds"][0]["amount_cents"] = 0
        self.assertTrue(has(report(e), "invalid-value"))

    def test_bad_currency_lowercase(self):
        e = base(); e["orders"][0]["currency"] = "usd"
        self.assertTrue(has(report(e), "invalid-value"))

    def test_bad_currency_length(self):
        e = base(); e["orders"][0]["currency"] = "USDD"
        self.assertTrue(has(report(e), "invalid-value"))

    def test_bad_enum(self):
        e = base(); e["orders"][0]["status"] = "shipped-ish"
        self.assertTrue(has(report(e), "invalid-value"))

    def test_naive_timestamp(self):
        e = base(); e["orders"][0]["created_at"] = "2026-12-14T12:00:00"
        self.assertTrue(has(report(e), "invalid-timestamp"))

    def test_date_only_timestamp(self):
        e = base(); e["generated_at"] = "2026-12-20"
        self.assertTrue(has(report(e), "invalid-timestamp"))

    def test_offset_timestamp_accepted(self):
        e = base(); e["orders"][0]["created_at"] = "2026-12-14T14:00:00+02:00"
        self.assertEqual(report(e)["verdict"], "PASS")

    def test_duplicate_id(self):
        e = base(); e["orders"].append(copy.deepcopy(e["orders"][0]))
        rep = report(e)
        self.assertTrue(has(rep, "duplicate-id"))
        self.assertEqual(rep["valid_counts"]["orders"], 3)

    def test_dangling_payment_order(self):
        e = base(); e["payments"][0]["order_id"] = "ord-ghost"
        self.assertTrue(has(report(e), "dangling-reference"))

    def test_dangling_refund_payment(self):
        e = base(); e["refunds"][0]["payment_id"] = "pay-ghost"
        self.assertTrue(has(report(e), "dangling-reference"))

    def test_dangling_fee_subject(self):
        e = base(); e["fees"][0]["subject_id"] = "pay-ghost"
        self.assertTrue(has(report(e), "dangling-reference"))

    def test_dangling_payout_line(self):
        e = base(); e["payouts"][0]["lines"][0]["ref_id"] = "pay-ghost"
        self.assertTrue(has(report(e), "dangling-reference"))

    def test_currency_mismatch_payment_order(self):
        e = base(); e["payments"][0]["currency"] = "EUR"
        self.assertTrue(has(report(e), "currency-mismatch"))

    def test_currency_mismatch_refund(self):
        e = base(); e["refunds"][0]["currency"] = "EUR"
        self.assertTrue(has(report(e), "currency-mismatch"))

    def test_currency_mismatch_payout(self):
        e = base(); e["payouts"][1]["currency"] = "USD"
        self.assertTrue(has(report(e), "currency-mismatch"))

    def test_empty_export_cannot_pass(self):
        e = base()
        for k in ("orders", "payments", "refunds", "chargebacks", "fees", "payouts"):
            e[k] = []
        rep = report(e)
        self.assertTrue(has(rep, "empty-export"))
        self.assertEqual(rep["verdict"], "FAIL")

    def test_stale_export(self):
        e = base(); e["generated_at"] = "2026-12-01T12:00:00Z"
        self.assertTrue(has(report(e), "stale-export"))

    def test_future_export(self):
        e = base(); e["generated_at"] = "2026-12-21T12:00:00Z"
        self.assertTrue(has(report(e), "future-export"))

    def test_environment_mismatch(self):
        e = base(); e["environment"] = "staging"
        self.assertTrue(has(report(e), "environment-mismatch"))

    def test_bad_environment(self):
        e = base(); e["environment"] = "production"
        self.assertTrue(has(report(e), "invalid-value"))

    def test_amount_cap_input_error(self):
        e = base(); e["orders"][0]["total_cents"] = 10 ** 13
        with self.assertRaises(g.InputError):
            report(e)

    def test_schema_version_input_error(self):
        e = base(); e["schema_version"] = 2
        with self.assertRaises(g.InputError):
            report(e)

    def test_schema_version_bool_input_error(self):
        e = base(); e["schema_version"] = True
        with self.assertRaises(g.InputError):
            report(e)

    def test_non_object_export_input_error(self):
        with self.assertRaises(g.InputError):
            g.build_report([1, 2], {}, AS_OF)


class HostileJsonTests(unittest.TestCase):
    def cli_raw(self, text):
        path = write_tmp(text, raw=True)
        try:
            return run_cli("check", path, "--as-of", "2026-12-20T12:00:00Z")
        finally:
            os.unlink(path)

    def test_float_rejected_exit2(self):
        r = self.cli_raw('{"schema_version":1,"x":1.5}')
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr + r.stdout)

    def test_nan_rejected(self):
        self.assertEqual(self.cli_raw('{"schema_version":NaN}').returncode, 2)

    def test_infinity_rejected(self):
        self.assertEqual(self.cli_raw('{"schema_version":Infinity}').returncode, 2)

    def test_duplicate_keys_rejected(self):
        self.assertEqual(self.cli_raw('{"schema_version":1,"schema_version":1}').returncode, 2)

    def test_huge_int_rejected(self):
        self.assertEqual(self.cli_raw('{"schema_version":1,"x":%s}' % ("9" * 40)).returncode, 2)

    def test_deep_nesting_rejected(self):
        self.assertEqual(self.cli_raw("[" * 200 + "]" * 200).returncode, 2)

    def test_invalid_utf8_rejected(self):
        fd, path = tempfile.mkstemp()
        with os.fdopen(fd, "wb") as fh:
            fh.write(b'{"schema_version":1,"\xff"}')
        try:
            r = run_cli("check", path)
            self.assertEqual(r.returncode, 2)
            self.assertNotIn("Traceback", r.stderr)
        finally:
            os.unlink(path)

    def test_lone_surrogate_rejected(self):
        self.assertEqual(self.cli_raw('{"schema_version":1,"x":"\\ud800"}').returncode, 2)

    def test_missing_file_exit2(self):
        self.assertEqual(run_cli("check", "/nonexistent/nope.json").returncode, 2)

    def test_usage_error_exit2_not_argparse_default(self):
        self.assertEqual(run_cli("check").returncode, 2)
        self.assertEqual(run_cli("bogus-command").returncode, 2)
        self.assertEqual(run_cli().returncode, 2)

    def test_oversize_input_rejected(self):
        with self.assertRaises(g.InputError):
            g.load_json_bytes(b" " * (g.MAX_INPUT_BYTES + 1), "export")


def add_payment(e, pid="pay-x", order="ord-1001", auth=1000, cap=1000,
                status="captured", key=None, txn=None, currency="USD",
                authorized_at="2026-12-19T12:00:00Z", captured_at="2026-12-19T12:00:00Z"):
    e["payments"].append({"id": pid, "order_id": order, "processor_txn_id": txn,
                          "idempotency_key": key, "currency": currency,
                          "authorized_cents": auth, "captured_cents": cap,
                          "status": status, "authorized_at": authorized_at,
                          "captured_at": captured_at})


def add_refund(e, rid="ref-x", payment="pay-1001", amount=100, status="succeeded",
               key=None, created="2026-12-18T12:00:00Z", completed="2026-12-18T12:00:00Z",
               currency="USD"):
    e["refunds"].append({"id": rid, "payment_id": payment, "processor_txn_id": None,
                         "idempotency_key": key, "amount_cents": amount,
                         "currency": currency, "status": status,
                         "created_at": created, "completed_at": completed})


def add_chargeback(e, cid="cb-x", payment="pay-1001", amount=1000, status="open",
                   opened="2026-12-18T12:00:00Z", due="2026-12-27T12:00:00Z",
                   fee=1500, representment=None, resolved=None, currency="USD"):
    e["chargebacks"].append({"id": cid, "payment_id": payment,
                             "processor_dispute_id": "dp-" + cid, "amount_cents": amount,
                             "currency": currency, "status": status, "opened_at": opened,
                             "evidence_due_at": due,
                             "representment_amount_cents": representment,
                             "fee_cents": fee, "resolved_at": resolved})


class OrderPaymentTests(unittest.TestCase):
    def test_undercaptured_paid_order(self):
        e = base(); e["orders"][0]["total_cents"] = 12000
        rep = report(e)
        self.assertTrue(has(rep, "order-undercaptured"))

    def test_overcaptured_order(self):
        e = base(); e["orders"][0]["total_cents"] = 9000
        self.assertTrue(has(report(e), "order-overcaptured"))

    def test_open_order_partial_warns(self):
        e = base(); e["orders"][0]["status"] = "open"; e["orders"][0]["total_cents"] = 12000
        rep = report(e)
        self.assertTrue(has(rep, "partial-capture"))
        self.assertFalse(has(rep, "order-undercaptured"))

    def test_partial_allowed_by_policy(self):
        e = base(); e["orders"][0]["status"] = "open"; e["orders"][0]["total_cents"] = 12000
        rep = report(e, {"allow_partial_captures": True})
        self.assertFalse(has(rep, "partial-capture"))

    def test_cancelled_order_holding_money(self):
        e = base(); e["orders"][0]["status"] = "cancelled"
        self.assertTrue(has(report(e), "captured-on-cancelled-order"))

    def test_cancelled_order_fully_refunded_ok(self):
        e = base(); e["orders"][0]["status"] = "cancelled"
        add_refund(e, amount=10000)
        e["fees"].append({"id": "fee-rx", "subject_kind": "refund", "subject_id": "ref-x",
                          "processor_txn_id": None, "amount_cents": -320, "currency": "USD",
                          "charged_at": "2026-12-18T12:00:00Z"})
        self.assertFalse(has(report(e), "captured-on-cancelled-order"))

    def test_refunded_status_mismatch(self):
        e = base(); e["orders"][0]["status"] = "refunded"
        self.assertTrue(has(report(e), "order-status-mismatch"))

    def test_partially_refunded_status_mismatch(self):
        e = base(); e["orders"][0]["status"] = "partially_refunded"
        self.assertTrue(has(report(e), "order-status-mismatch"))

    def test_paid_but_fully_refunded(self):
        e = base(); add_refund(e, amount=10000)
        self.assertTrue(has(report(e), "order-status-mismatch"))

    def test_capture_exceeds_authorization(self):
        e = base(); e["payments"][0]["authorized_cents"] = 9000
        self.assertTrue(has(report(e), "capture-exceeds-authorization"))

    def test_captured_status_zero_amount(self):
        e = base(); e["payments"][0]["captured_cents"] = 0
        self.assertTrue(has(report(e), "payment-status-amount-mismatch"))

    def test_failed_payment_with_capture(self):
        e = base(); add_payment(e, status="failed", cap=500, captured_at=None)
        self.assertTrue(has(report(e), "payment-status-amount-mismatch"))

    def test_failed_payment_excluded_from_tieout(self):
        e = base(); add_payment(e, status="failed", cap=0, captured_at=None)
        self.assertEqual(report(e)["verdict"], "PASS")

    def test_cancelled_payment_excluded(self):
        e = base(); add_payment(e, status="cancelled", cap=0, captured_at=None)
        self.assertEqual(report(e)["verdict"], "PASS")

    def test_partially_captured_status_amounts(self):
        e = base(); add_payment(e, status="partially_captured", auth=2000, cap=2000)
        self.assertTrue(has(report(e), "payment-status-amount-mismatch"))

    def test_captured_without_timestamp(self):
        e = base(); e["payments"][0]["captured_at"] = None
        self.assertTrue(has(report(e), "payment-status-amount-mismatch"))

    def test_stale_authorization(self):
        e = base()
        add_payment(e, status="authorized", cap=0, captured_at=None,
                    authorized_at="2026-12-01T12:00:00Z")
        self.assertTrue(has(report(e), "stale-authorization"))

    def test_fresh_authorization_ok(self):
        e = base()
        add_payment(e, status="authorized", cap=0, captured_at=None,
                    authorized_at="2026-12-19T12:00:00Z")
        self.assertEqual(report(e)["verdict"], "PASS")

    def test_authorized_without_timestamp_missing_evidence(self):
        e = base()
        add_payment(e, status="authorized", cap=0, captured_at=None, authorized_at=None)
        self.assertTrue(has(report(e), "missing-evidence"))

    def test_captured_before_authorized(self):
        e = base()
        e["payments"][0]["authorized_at"] = "2026-12-15T12:00:00Z"
        e["payments"][0]["captured_at"] = "2026-12-14T12:00:00Z"
        self.assertTrue(has(report(e), "timeline-violation"))

    def test_payment_before_order(self):
        e = base(); e["payments"][0]["authorized_at"] = "2026-12-01T12:00:00Z"
        e["payments"][0]["captured_at"] = "2026-12-01T12:00:00Z"
        self.assertTrue(has(report(e), "timeline-violation"))

    def test_event_after_generated_at(self):
        e = base(); e["payments"][0]["captured_at"] = "2026-12-20T13:00:00Z"
        self.assertTrue(has(report(e), "timeline-violation"))

    def test_duplicate_processor_txn(self):
        e = base(); e["payments"][1]["processor_txn_id"] = "txn-1001"
        self.assertTrue(has(report(e), "duplicate-processor-txn"))

    def test_duplicate_capture_idempotency(self):
        e = base()
        add_payment(e, pid="pay-dup", order="ord-1001", auth=10000, cap=10000,
                    key="idem-1001")
        self.assertTrue(has(report(e), "duplicate-capture"))

    def test_idempotency_conflict_amount(self):
        e = base()
        add_payment(e, pid="pay-dup", order="ord-1001", auth=777, cap=777, key="idem-1001")
        self.assertTrue(has(report(e), "idempotency-conflict"))

    def test_idempotency_conflict_order(self):
        e = base()
        add_payment(e, pid="pay-dup", order="ord-1002", auth=10000, cap=10000,
                    key="idem-1001")
        self.assertTrue(has(report(e), "idempotency-conflict"))

    def test_duplicate_authorization_warns(self):
        e = base()
        add_payment(e, pid="pay-a1", status="authorized", cap=0, captured_at=None,
                    key="k-auth")
        add_payment(e, pid="pay-a2", status="authorized", cap=0, captured_at=None,
                    key="k-auth")
        self.assertTrue(has(report(e), "duplicate-authorization"))

    def test_order_tolerance(self):
        e = base(); e["orders"][0]["total_cents"] = 10050
        rep = report(e, {"order_tolerance_cents": 100})
        self.assertFalse(has(rep, "order-undercaptured"))


class RefundTests(unittest.TestCase):
    def test_refund_exceeds_capture(self):
        e = base(); add_refund(e, amount=10001)
        self.assertTrue(has(report(e), "refund-exceeds-capture"))

    def test_pending_refund_reserved(self):
        e = base()
        add_refund(e, rid="ref-p", amount=6000, status="pending", completed=None)
        add_refund(e, rid="ref-s", amount=5000)
        self.assertTrue(has(report(e), "refund-exceeds-capture"))

    def test_failed_refund_not_counted(self):
        e = base(); add_refund(e, amount=99999, status="failed", completed=None)
        self.assertFalse(has(report(e), "refund-exceeds-capture"))

    def test_exact_full_refund_ok(self):
        e = base(); add_refund(e, amount=10000)
        self.assertFalse(has(report(e), "refund-exceeds-capture"))

    def test_refund_without_capture(self):
        e = base()
        add_payment(e, pid="pay-auth", status="authorized", cap=0, captured_at=None)
        add_refund(e, payment="pay-auth", amount=100)
        self.assertTrue(has(report(e), "refund-without-capture"))

    def test_refund_before_capture(self):
        e = base(); add_refund(e, created="2026-12-13T12:00:00Z",
                              completed="2026-12-13T12:00:00Z")
        self.assertTrue(has(report(e), "refund-before-capture"))

    def test_refund_status_mismatch_succeeded_no_completed(self):
        e = base(); e["refunds"][0]["completed_at"] = None
        self.assertTrue(has(report(e), "refund-status-mismatch"))

    def test_refund_status_mismatch_pending_completed(self):
        e = base(); e["refunds"][0]["status"] = "pending"
        self.assertTrue(has(report(e), "refund-status-mismatch"))

    def test_refund_completed_before_created(self):
        e = base(); e["refunds"][0]["completed_at"] = "2026-12-15T12:00:00Z"
        self.assertTrue(has(report(e), "timeline-violation"))

    def test_duplicate_refund_idempotency(self):
        e = base()
        add_refund(e, rid="ref-d1", amount=100, key="rk")
        add_refund(e, rid="ref-d2", amount=100, key="rk")
        self.assertTrue(has(report(e), "duplicate-refund"))

    def test_refund_idempotency_conflict(self):
        e = base()
        add_refund(e, rid="ref-d1", amount=100, key="rk")
        add_refund(e, rid="ref-d2", amount=200, key="rk")
        self.assertTrue(has(report(e), "idempotency-conflict"))

    def test_duplicate_refund_processor_txn(self):
        e = base(); add_refund(e, amount=10)
        e["refunds"][-1]["processor_txn_id"] = "rtxn-1002"
        self.assertTrue(has(report(e), "duplicate-processor-txn"))


class ChargebackTests(unittest.TestCase):
    def test_chargeback_exceeds_capture(self):
        e = base(); add_chargeback(e, amount=10001)
        self.assertTrue(has(report(e), "chargeback-exceeds-capture"))

    def test_double_recovery_refund_plus_chargeback(self):
        e = base()
        add_refund(e, amount=6000)
        add_chargeback(e, amount=5000)
        self.assertTrue(has(report(e), "chargeback-refund-double-recovery"))

    def test_won_chargeback_excluded_from_recovery(self):
        e = base()
        add_refund(e, amount=6000)
        add_chargeback(e, amount=5000, status="won", resolved="2026-12-19T12:00:00Z")
        self.assertFalse(has(report(e), "chargeback-refund-double-recovery"))

    def test_recovery_exactly_captured_ok(self):
        e = base()
        add_refund(e, amount=6000)
        add_chargeback(e, amount=4000)
        self.assertFalse(has(report(e), "chargeback-refund-double-recovery"))

    def test_refund_after_chargeback_warns(self):
        e = base()
        add_chargeback(e, amount=1000, opened="2026-12-16T12:00:00Z")
        add_refund(e, amount=100, created="2026-12-17T12:00:00Z",
                   completed="2026-12-17T12:00:00Z")
        self.assertTrue(has(report(e), "refund-after-chargeback"))

    def test_evidence_overdue(self):
        e = base(); add_chargeback(e, due="2026-12-19T12:00:00Z")
        self.assertTrue(has(report(e), "evidence-deadline-overdue"))

    def test_evidence_soon(self):
        e = base(); add_chargeback(e, due="2026-12-21T12:00:00Z")
        self.assertTrue(has(report(e), "evidence-deadline-soon"))

    def test_evidence_missing(self):
        e = base(); add_chargeback(e, due=None)
        self.assertTrue(has(report(e), "missing-evidence"))

    def test_representment_too_big(self):
        e = base(); add_chargeback(e, amount=1000, representment=1001)
        self.assertTrue(has(report(e), "representment-mismatch"))

    def test_representment_zero(self):
        e = base(); add_chargeback(e, amount=1000, representment=0)
        self.assertTrue(has(report(e), "representment-mismatch"))

    def test_open_with_resolved_at(self):
        e = base(); add_chargeback(e, resolved="2026-12-19T12:00:00Z")
        self.assertTrue(has(report(e), "chargeback-status-mismatch"))

    def test_lost_without_resolved_at(self):
        e = base(); add_chargeback(e, status="lost")
        self.assertTrue(has(report(e), "chargeback-status-mismatch"))

    def test_resolved_before_opened(self):
        e = base(); add_chargeback(e, status="lost", resolved="2026-12-17T12:00:00Z")
        self.assertTrue(has(report(e), "timeline-violation"))

    def test_chargeback_currency_mismatch(self):
        e = base(); add_chargeback(e, currency="EUR")
        self.assertTrue(has(report(e), "currency-mismatch"))

    def test_duplicate_dispute_id(self):
        e = base(); add_chargeback(e, cid="cb-1"); add_chargeback(e, cid="cb-2")
        e["chargebacks"][1]["processor_dispute_id"] = "dp-cb-1"
        self.assertTrue(has(report(e), "duplicate-processor-txn"))


class FeeTests(unittest.TestCase):
    def test_fee_math_half_up(self):
        sched = {"capture_bps": 290, "capture_fixed_cents": 30}
        self.assertEqual(g.expected_capture_fee(10000, sched), 320)
        # 1550 * 290 / 10000 = 44.95 -> 45 half-up
        self.assertEqual(g.expected_capture_fee(1550, sched), 75)
        # exact .5 rounds up: 5000*1bp/10000=0.5 -> 1
        self.assertEqual(g.expected_capture_fee(5000, {"capture_bps": 1,
                                                       "capture_fixed_cents": 0}), 1)
        # just below .5 rounds down
        self.assertEqual(g.expected_capture_fee(4999, {"capture_bps": 1,
                                                       "capture_fixed_cents": 0}), 0)

    def test_fee_variance(self):
        e = base(); e["fees"][0]["amount_cents"] = 400
        self.assertTrue(has(report(e), "fee-variance"))

    def test_fee_within_tolerance(self):
        e = base(); e["fees"][0]["amount_cents"] = 321
        e["payouts"][0]["lines"][3]["amount_cents"] = -321
        e["payouts"][0]["net_cents"] -= 1
        e["payouts"][0]["bank_deposit_cents"] -= 1
        self.assertEqual(report(e)["verdict"], "PASS")

    def test_fee_beyond_tolerance_by_one(self):
        e = base(); e["fees"][0]["amount_cents"] = 322
        self.assertTrue(has(report(e), "fee-variance"))

    def test_missing_capture_fee(self):
        e = base(); e["fees"] = [f for f in e["fees"] if f["id"] != "fee-1001"]
        self.assertTrue(has(report(e), "missing-fee"))

    def test_missing_schedule_missing_evidence(self):
        e = base(); del e["policy"]["fee_schedule"]["EUR"]
        rep = report(e)
        self.assertTrue(has(rep, "missing-evidence"))
        self.assertNotEqual(rep["verdict"], "PASS")

    def test_fee_on_failed_payment(self):
        e = base()
        add_payment(e, pid="pay-f", status="failed", cap=0, captured_at=None)
        e["fees"].append({"id": "fee-f", "subject_kind": "capture", "subject_id": "pay-f",
                          "processor_txn_id": None, "amount_cents": 30, "currency": "USD",
                          "charged_at": "2026-12-19T12:00:00Z"})
        self.assertTrue(has(report(e), "fee-on-failed-payment"))

    def test_fee_on_pending_refund(self):
        e = base()
        add_refund(e, rid="ref-p", amount=100, status="pending", completed=None)
        e["fees"].append({"id": "fee-p", "subject_kind": "refund", "subject_id": "ref-p",
                          "processor_txn_id": None, "amount_cents": -3, "currency": "USD",
                          "charged_at": "2026-12-19T12:00:00Z"})
        self.assertTrue(has(report(e), "fee-on-failed-payment"))

    def test_refund_fee_none_policy(self):
        e = base()
        e["policy"]["fee_schedule"]["USD"]["refund_fee_return"] = "none"
        self.assertTrue(has(report(e), "fee-variance"))  # -35 return unexpected

    def test_refund_fee_full_policy(self):
        e = base()
        e["policy"]["fee_schedule"]["USD"]["refund_fee_return"] = "full"
        for f in e["fees"]:
            if f["id"] == "fee-1003":
                f["amount_cents"] = -175
        e["payouts"][0]["lines"][5]["amount_cents"] = 175
        e["payouts"][0]["net_cents"] += 140
        e["payouts"][0]["bank_deposit_cents"] += 140
        self.assertEqual(report(e)["verdict"], "PASS")

    def test_refund_fee_proportional_rounding(self):
        # capture fee 175, refund 333 of 5000: 175*333/5000=11.655 -> 12
        e = base()
        e["refunds"][0]["amount_cents"] = 333
        for f in e["fees"]:
            if f["id"] == "fee-1003":
                f["amount_cents"] = -12
        self.assertFalse(has(report(e), "fee-variance"))

    def test_chargeback_fee_schedule_variance(self):
        e = base(); add_chargeback(e, fee=999)
        self.assertTrue(has(report(e), "fee-variance"))

    def test_chargeback_missing_fee_record(self):
        e = base(); add_chargeback(e, fee=1500)
        self.assertTrue(has(report(e), "missing-fee"))

    def test_chargeback_fee_record_ok(self):
        e = base(); add_chargeback(e, fee=1500)
        e["fees"].append({"id": "fee-cb", "subject_kind": "chargeback",
                          "subject_id": "cb-x", "processor_txn_id": None,
                          "amount_cents": 1500, "currency": "USD",
                          "charged_at": "2026-12-18T12:00:00Z"})
        rep = report(e)
        self.assertFalse(has(rep, "missing-fee"))
        self.assertFalse(has(rep, "fee-variance"))

    def test_won_chargeback_fee_returned_ok(self):
        e = base()
        add_chargeback(e, status="won", resolved="2026-12-19T12:00:00Z")
        e["fees"].append({"id": "fee-cb", "subject_kind": "chargeback",
                          "subject_id": "cb-x", "processor_txn_id": None,
                          "amount_cents": 0, "currency": "USD",
                          "charged_at": "2026-12-18T12:00:00Z"})
        self.assertFalse(has(report(e), "fee-variance"))

    def test_duplicate_fee_records_summed(self):
        e = base()
        e["fees"][0]["amount_cents"] = 160
        e["fees"].append({"id": "fee-1001b", "subject_kind": "capture",
                          "subject_id": "pay-1001", "processor_txn_id": None,
                          "amount_cents": 160, "currency": "USD",
                          "charged_at": "2026-12-14T12:00:00Z"})
        rep = report(e)
        self.assertTrue(has(rep, "duplicate-fee"))
        self.assertFalse(has(rep, "fee-variance"))

    def test_fee_currency_mismatch(self):
        e = base(); e["fees"][0]["currency"] = "EUR"
        self.assertTrue(has(report(e), "currency-mismatch"))

    def test_fee_charged_before_capture(self):
        e = base(); e["fees"][0]["charged_at"] = "2026-12-13T12:00:00Z"
        self.assertTrue(has(report(e), "timeline-violation"))


class PayoutTests(unittest.TestCase):
    def test_net_mismatch(self):
        e = base(); e["payouts"][0]["net_cents"] += 1
        e["payouts"][0]["bank_deposit_cents"] += 1
        self.assertTrue(has(report(e), "payout-net-mismatch"))

    def test_carryforward_ties(self):
        e = base()
        e["payouts"][0]["carryforward_cents"] = -540
        e["payouts"][0]["carryforward_reason"] = "prior deficit"
        e["payouts"][0]["carryforward_evidence_ref"] = "stmt-2026-11"
        e["payouts"][0]["net_cents"] -= 540
        e["payouts"][0]["bank_deposit_cents"] -= 540
        self.assertEqual(report(e)["verdict"], "PASS")

    def test_line_amount_mismatch(self):
        e = base(); e["payouts"][0]["lines"][0]["amount_cents"] = 9999
        self.assertTrue(has(report(e), "payout-line-amount-mismatch"))

    def test_line_sign_mismatch_refund(self):
        e = base(); e["payouts"][0]["lines"][2]["amount_cents"] = 1000
        self.assertTrue(has(report(e), "payout-line-amount-mismatch"))

    def test_double_count_across_payouts(self):
        e = base()
        e["payouts"].append({"id": "po-2", "currency": "USD", "status": "pending",
                             "created_at": "2026-12-19T12:00:00Z", "paid_at": None,
                             "net_cents": 10000, "carryforward_cents": 0,
                             "bank_deposit_cents": None,
                             "lines": [{"id": "line-x", "kind": "capture",
                                        "ref_id": "pay-1001", "amount_cents": 10000}]})
        self.assertTrue(has(report(e), "payout-double-count"))

    def test_double_count_same_payout(self):
        e = base()
        e["payouts"][0]["lines"].append({"id": "line-dup", "kind": "capture",
                                         "ref_id": "pay-1001", "amount_cents": 10000})
        self.assertTrue(has(report(e), "payout-double-count"))

    def test_missing_from_payout_past_lag(self):
        e = base()
        e["payments"][0]["captured_at"] = "2026-12-01T12:00:00Z"
        e["payments"][0]["authorized_at"] = "2026-12-01T12:00:00Z"
        e["orders"][0]["created_at"] = "2026-12-01T12:00:00Z"
        e["fees"][0]["charged_at"] = "2026-12-01T12:00:00Z"
        e["payouts"][0]["lines"] = [l for l in e["payouts"][0]["lines"]
                                    if l["ref_id"] != "pay-1001"]
        e["payouts"][0]["net_cents"] -= 10000
        e["payouts"][0]["bank_deposit_cents"] -= 10000
        self.assertTrue(has(report(e), "missing-from-payout"))

    def test_recent_capture_not_missing(self):
        e = base()
        e["payouts"][0]["lines"] = [l for l in e["payouts"][0]["lines"]
                                    if l["ref_id"] != "pay-1001"]
        e["payouts"][0]["net_cents"] -= 10000
        e["payouts"][0]["bank_deposit_cents"] -= 10000
        self.assertFalse(has(report(e), "missing-from-payout"))

    def test_payout_before_line_event(self):
        e = base(); e["payouts"][0]["created_at"] = "2026-12-13T12:00:00Z"
        e["payouts"][0]["paid_at"] = "2026-12-13T13:00:00Z"
        self.assertTrue(has(report(e), "payout-before-line-event"))

    def test_negative_payout_paid(self):
        e = base()
        e["payouts"].append({"id": "po-neg", "currency": "USD", "status": "paid",
                             "created_at": "2026-12-19T12:00:00Z",
                             "paid_at": "2026-12-19T13:00:00Z", "net_cents": -100,
                             "carryforward_cents": 0, "bank_deposit_cents": 0,
                             "lines": [{"id": "line-neg", "kind": "adjustment",
                                        "ref_id": None, "amount_cents": -100}]})
        self.assertTrue(has(report(e), "negative-payout-paid"))

    def test_negative_payout_pending_warns(self):
        e = base()
        e["payouts"].append({"id": "po-neg", "currency": "USD", "status": "pending",
                             "created_at": "2026-12-19T12:00:00Z", "paid_at": None,
                             "net_cents": -100, "carryforward_cents": 0,
                             "bank_deposit_cents": None,
                             "lines": [{"id": "line-neg", "kind": "adjustment",
                                        "ref_id": None, "amount_cents": -100}]})
        rep = report(e)
        self.assertTrue(has(rep, "negative-payout-carryforward"))
        self.assertEqual(rep["verdict"], "PASS_WITH_WARNINGS")

    def test_bank_deposit_mismatch(self):
        e = base(); e["payouts"][0]["bank_deposit_cents"] -= 1
        self.assertTrue(has(report(e), "bank-deposit-mismatch"))

    def test_bank_deposit_missing_evidence(self):
        e = base(); e["payouts"][0]["bank_deposit_cents"] = None
        self.assertTrue(has(report(e), "missing-evidence"))

    def test_paid_without_paid_at(self):
        e = base(); e["payouts"][0]["paid_at"] = None
        self.assertTrue(has(report(e), "payout-status-mismatch"))

    def test_pending_with_deposit(self):
        e = base(); e["payouts"][0]["status"] = "pending"
        e["payouts"][0]["paid_at"] = None
        self.assertTrue(has(report(e), "payout-status-mismatch"))

    def test_ineligible_line_pending_refund(self):
        e = base()
        add_refund(e, rid="ref-p", amount=100, status="pending", completed=None)
        e["payouts"][0]["lines"].append({"id": "line-p", "kind": "refund",
                                         "ref_id": "ref-p", "amount_cents": -100})
        e["payouts"][0]["net_cents"] -= 100
        e["payouts"][0]["bank_deposit_cents"] -= 100
        self.assertTrue(has(report(e), "payout-line-ineligible"))

    def test_adjustment_with_ref_rejected(self):
        e = base()
        e["payouts"][0]["lines"].append({"id": "line-adj", "kind": "adjustment",
                                         "ref_id": "pay-1001", "amount_cents": 5})
        e["payouts"][0]["net_cents"] += 5
        e["payouts"][0]["bank_deposit_cents"] += 5
        self.assertTrue(has(report(e), "invalid-value"))

    def test_line_missing_ref(self):
        e = base(); e["payouts"][0]["lines"][0]["ref_id"] = None
        self.assertTrue(has(report(e), "missing-field"))

    def test_duplicate_line_id(self):
        e = base(); e["payouts"][1]["lines"][0]["id"] = "line-1"
        self.assertTrue(has(report(e), "duplicate-id"))

    def test_zero_line_amount(self):
        e = base()
        e["payouts"][0]["lines"].append({"id": "line-z", "kind": "adjustment",
                                         "ref_id": None, "amount_cents": 0})
        self.assertTrue(has(report(e), "invalid-value"))

    def test_old_fee_missing_line_warns(self):
        e = base()
        e["fees"][0]["charged_at"] = "2026-12-01T12:00:00Z"
        e["payouts"][0]["lines"] = [l for l in e["payouts"][0]["lines"]
                                    if l["ref_id"] != "fee-1001"]
        e["payouts"][0]["net_cents"] += 320
        e["payouts"][0]["bank_deposit_cents"] += 320
        self.assertTrue(has(report(e), "payout-line-missing"))


def waiver(rule="stale-authorization", entity="pay-x", req="eng-a", app="lead-b",
           reason="known migration in progress", expires="2027-01-15T00:00:00Z"):
    return {"rule": rule, "entity_id": entity, "requested_by": req,
            "approved_by": app, "reason": reason, "expires_at": expires}


def stale_auth_export():
    e = base()
    e["orders"][0]["created_at"] = "2026-11-30T12:00:00Z"
    add_payment(e, pid="pay-x", status="authorized", cap=0, captured_at=None,
                authorized_at="2026-12-01T12:00:00Z")
    return e


class PolicyWaiverTests(unittest.TestCase):
    def test_policy_weakening_clamped(self):
        rep = report(policy={"fee_tolerance_cents": 9999})
        self.assertTrue(has(rep, "policy-weakening"))
        self.assertEqual(rep["effective_policy"]["fee_tolerance_cents"], 10)

    def test_settlement_lag_hard_floor(self):
        rep = report(policy={"settlement_lag_days": 365})
        self.assertEqual(rep["effective_policy"]["settlement_lag_days"], 30)

    def test_export_age_hard_floor(self):
        rep = report(policy={"max_export_age_hours": 99999})
        self.assertEqual(rep["effective_policy"]["max_export_age_hours"], 168)

    def test_unknown_policy_key_input_error(self):
        with self.assertRaises(g.InputError):
            g.validate_policy({"nope": 1})

    def test_policy_bool_not_int(self):
        with self.assertRaises(g.InputError):
            g.validate_policy({"fee_tolerance_cents": True})

    def test_policy_null_value_input_error(self):
        with self.assertRaises(g.InputError):
            g.validate_policy({"fee_tolerance_cents": None})

    def test_fee_schedule_bps_cap(self):
        with self.assertRaises(g.InputError):
            g.validate_policy({"fee_schedule": {"USD": {
                "capture_bps": 10001, "capture_fixed_cents": 0,
                "refund_fee_return": "none", "chargeback_fee_cents": 0}}})

    def test_fee_schedule_unknown_field(self):
        with self.assertRaises(g.InputError):
            g.validate_policy({"fee_schedule": {"USD": {
                "capture_bps": 1, "capture_fixed_cents": 0, "extra": 1,
                "refund_fee_return": "none", "chargeback_fee_cents": 0}}})

    def test_waiver_applies_never_clean_pass(self):
        rep = report(stale_auth_export(), {"waivers": [waiver()]})
        self.assertEqual(rep["verdict"], "PASS_WITH_WAIVERS")
        self.assertEqual(rep["waived"], 1)

    def test_waiver_self_approval_invalid(self):
        rep = report(stale_auth_export(), {"waivers": [waiver(app="Eng-A")]})
        self.assertTrue(has(rep, "waiver-invalid"))
        self.assertEqual(rep["waived"], 0)

    def test_waiver_zero_width_self_approval(self):
        rep = report(stale_auth_export(), {"waivers": [waiver(app="eng-a\u200b")]})
        self.assertTrue(has(rep, "waiver-invalid"))

    def test_waiver_expired_does_not_apply(self):
        rep = report(stale_auth_export(),
                     {"waivers": [waiver(expires="2026-12-19T00:00:00Z")]})
        self.assertTrue(has(rep, "waiver-expired"))
        self.assertEqual(rep["waived"], 0)
        self.assertTrue(has(rep, "stale-authorization"))

    def test_waiver_too_long_invalid(self):
        rep = report(stale_auth_export(),
                     {"waivers": [waiver(expires="2028-01-15T00:00:00Z")]})
        self.assertTrue(has(rep, "waiver-invalid"))

    def test_waiver_short_reason_invalid(self):
        rep = report(stale_auth_export(), {"waivers": [waiver(reason="ok")]})
        self.assertTrue(has(rep, "waiver-invalid"))

    def test_waiver_unwaivable_rule(self):
        e = base(); add_refund(e, amount=10001)
        rep = report(e, {"waivers": [waiver(rule="refund-exceeds-capture",
                                            entity="pay-1001")]})
        self.assertTrue(has(rep, "waiver-invalid"))
        self.assertEqual(rep["verdict"], "FAIL")

    def test_waiver_unknown_rule(self):
        rep = report(stale_auth_export(), {"waivers": [waiver(rule="no-such-rule")]})
        self.assertTrue(has(rep, "waiver-invalid"))

    def test_waiver_blanket_entity_null_invalid(self):
        rep = report(stale_auth_export(), {"waivers": [waiver(entity=None)]})
        self.assertTrue(has(rep, "waiver-invalid"))

    def test_waiver_global_rule(self):
        e = base(); e["generated_at"] = "2026-12-01T12:00:00Z"
        # keep entity events before generated_at irrelevant; stale is global
        rep = report(e, {"waivers": [waiver(rule="stale-export", entity=None)]})
        stale = [f for f in rep["findings"] if f["rule"] == "stale-export"]
        self.assertTrue(stale and stale[0]["waived"])

    def test_waiver_unused_warns(self):
        rep = report(policy={"waivers": [waiver()]})
        self.assertTrue(has(rep, "waiver-unused"))

    def test_waiver_wrong_entity_unused(self):
        rep = report(stale_auth_export(), {"waivers": [waiver(entity="pay-other")]})
        self.assertTrue(has(rep, "waiver-unused"))
        self.assertEqual(rep["waived"], 0)

    def test_waiver_malformed_shape(self):
        rep = report(policy={"waivers": [{"rule": "stale-authorization"}]})
        self.assertTrue(has(rep, "waiver-invalid"))

    def test_waiver_hostile_types_no_traceback(self):
        rep = report(policy={"waivers": [{"rule": ["x"], "entity_id": {"a": 1},
                                          "requested_by": 5, "approved_by": None,
                                          "reason": ["y"], "expires_at": 42}]})
        self.assertTrue(has(rep, "waiver-invalid"))


class MaskingFingerprintTests(unittest.TestCase):
    def masked(self, export, policy=None):
        raw = g.validate_policy(copy.deepcopy(export.get("policy") or {}), "policy")
        if policy:
            raw.update(g.validate_policy(policy, "policy"))
        rep = g.build_report(export, raw, AS_OF)
        return g.mask_report(rep, export, raw)

    def test_masked_ids_absent(self):
        e = base(); e["orders"][0]["total_cents"] = 9000
        text = json.dumps(self.masked(e))
        for token in ("ord-1001", "pay-1001", "cust-1", "txn-1001", "idem-1001"):
            self.assertNotIn(token, text)

    def test_masked_fingerprint_replaced(self):
        self.assertEqual(self.masked(base())["fingerprint"], "masked")

    def test_masked_verdict_survives_tricky_id(self):
        e = base()
        e["orders"][0]["id"] = "PASS"
        e["payments"][0]["order_id"] = "PASS"
        e["orders"][0]["total_cents"] = 9000
        m = self.masked(e)
        self.assertEqual(m["verdict"], "FAIL")
        self.assertNotIn('"PASS"', json.dumps(
            [f for f in m["findings"] if f["rule"] == "order-overcaptured"]))

    def test_masked_customer_ref_structural_word(self):
        e = base(); e["orders"][0]["customer_ref"] = "findings"
        e["orders"][0]["total_cents"] = 9000
        m = self.masked(e)
        self.assertIn("findings", m)  # structural key intact
        self.assertEqual(m["verdict"], "FAIL")

    def test_masked_unknown_field_name(self):
        e = base(); e["orders"][0]["secret_field_name"] = 1
        text = json.dumps(self.masked(e))
        self.assertNotIn("secret_field_name", text)

    def test_masked_waiver_people_and_reason(self):
        e = stale_auth_export()
        m = self.masked(e, {"waivers": [waiver(req="alice-secret", app="bob-secret",
                                               reason="very secret reason here")]})
        text = json.dumps(m)
        for token in ("alice-secret", "bob-secret", "very secret reason"):
            self.assertNotIn(token, text)

    def test_masked_consistent_pseudonym(self):
        e = base(); e["orders"][0]["total_cents"] = 9000
        m = self.masked(e)
        finding = [f for f in m["findings"] if f["rule"] == "order-overcaptured"][0]
        self.assertIn(finding["entity_id"], finding["message"])

    def test_fingerprint_order_insensitive(self):
        e1 = base()
        e2 = base()
        e2["orders"] = list(reversed(e2["orders"]))
        e2["payments"] = list(reversed(e2["payments"]))
        e2["payouts"][0]["lines"] = list(reversed(e2["payouts"][0]["lines"]))
        self.assertEqual(report(e1)["fingerprint"], report(e2)["fingerprint"])

    def test_fingerprint_ignores_generated_at(self):
        e1 = base(); e2 = base(); e2["generated_at"] = "2026-12-20T11:00:00Z"
        self.assertEqual(report(e1)["fingerprint"], report(e2)["fingerprint"])

    def test_fingerprint_changes_with_amount(self):
        e1 = base(); e2 = base(); e2["orders"][0]["total_cents"] += 1
        self.assertNotEqual(report(e1)["fingerprint"], report(e2)["fingerprint"])

    def test_fingerprint_includes_policy_weakening(self):
        e = base()
        self.assertNotEqual(report(e)["fingerprint"],
                            report(e, {"fee_tolerance_cents": 9999})["fingerprint"])

    def test_fingerprint_includes_waivers(self):
        e = stale_auth_export()
        self.assertNotEqual(report(e)["fingerprint"],
                            report(e, {"waivers": [waiver()]})["fingerprint"])

    def test_zero_denominator_na(self):
        e = base()
        for k in ("orders", "payments", "refunds", "chargebacks", "fees", "payouts"):
            e[k] = []
        rates = {r["name"]: r for r in report(e)["metrics"]["rates"]}
        self.assertIsNone(rates["dispute_rate"]["value"])
        self.assertIn("n/a", rates["dispute_rate"]["note"])

    def test_money_at_risk_per_currency(self):
        e = base()
        e["orders"][0]["total_cents"] = 9000   # USD overcaptured 1000
        e["orders"][2]["total_cents"] = 1500   # EUR overcaptured 500
        risk = report(e)["money_at_risk_by_currency"]
        self.assertEqual(risk["USD"]["over_captured"], 1000)
        self.assertEqual(risk["EUR"]["over_captured"], 500)

    def test_remediation_sorted_by_amount(self):
        e = base()
        e["orders"][0]["total_cents"] = 9000
        e["fees"][0]["amount_cents"] = 9999
        plan = report(e)["remediation_plan"]
        amounts = [p["amount_cents"] or 0 for p in plan
                   if p["severity"] == "fail"]
        self.assertEqual(amounts, sorted(amounts, reverse=True))


class CliTests(unittest.TestCase):
    def cli_export(self, export, *extra):
        path = write_tmp(export)
        try:
            return run_cli(*extra[:1], path, "--as-of", "2026-12-20T12:00:00Z",
                           *extra[1:])
        finally:
            os.unlink(path)

    def test_check_healthy_exit0(self):
        r = self.cli_export(base(), "check")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)["verdict"], "PASS")

    def test_check_failing_exit1(self):
        e = base(); e["orders"][0]["total_cents"] = 1
        r = self.cli_export(e, "check")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(json.loads(r.stdout)["verdict"], "FAIL")

    def test_summary_and_report_alias(self):
        for cmd in ("summary", "report"):
            r = self.cli_export(base(), cmd)
            self.assertEqual(r.returncode, 0)
            self.assertNotIn("findings", json.loads(r.stdout))

    def test_plan_command(self):
        e = base(); e["orders"][0]["total_cents"] = 1
        r = self.cli_export(e, "plan")
        self.assertEqual(r.returncode, 1)
        self.assertTrue(json.loads(r.stdout)["remediation_plan"])

    def test_markdown_format(self):
        r = self.cli_export(base(), "check", "--format", "md")
        self.assertIn("# Payment Reconciliation Guard — PASS", r.stdout)

    def test_masked_cli(self):
        e = base(); e["orders"][0]["total_cents"] = 1
        r = self.cli_export(e, "check", "--masked")
        self.assertNotIn("ord-1001", r.stdout)
        self.assertEqual(json.loads(r.stdout)["fingerprint"], "masked")

    def test_masked_input_error_withholds_detail(self):
        path = write_tmp('{"schema_version":1,"secret_id_xyz":1.5}', raw=True)
        try:
            r = run_cli("check", path, "--masked")
            self.assertEqual(r.returncode, 2)
            self.assertNotIn("secret_id_xyz", r.stdout)
        finally:
            os.unlink(path)

    def test_template_passes_check(self):
        r = run_cli("template", "--as-of", "2026-12-20T12:00:00Z")
        self.assertEqual(r.returncode, 0)
        path = write_tmp(r.stdout, raw=True)
        try:
            r2 = run_cli("check", path, "--as-of", "2026-12-20T12:00:00Z")
            self.assertEqual(r2.returncode, 0)
        finally:
            os.unlink(path)

    def test_template_policy(self):
        r = run_cli("template", "--policy")
        self.assertIn("fee_schedule", json.loads(r.stdout))

    def test_fingerprint_command(self):
        r = self.cli_export(base(), "fingerprint")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(len(r.stdout.strip()), 64)

    def test_explain_rule(self):
        r = run_cli("explain", "refund-exceeds-capture")
        self.assertEqual(r.returncode, 0)
        self.assertIn("unwaivable", r.stdout.lower().replace("waivable: false",
                                                            "unwaivable"))

    def test_explain_all_and_unknown(self):
        self.assertEqual(run_cli("explain").returncode, 0)
        self.assertEqual(run_cli("explain", "nope").returncode, 2)

    def test_policy_file_overrides_embedded(self):
        e = base(); e["environment"] = "staging"
        pol_path = write_tmp({"expected_environment": "staging"})
        exp_path = write_tmp(e)
        try:
            r = run_cli("check", exp_path, "--policy", pol_path,
                        "--as-of", "2026-12-20T12:00:00Z")
            self.assertEqual(json.loads(r.stdout)["verdict"], "PASS")
        finally:
            os.unlink(pol_path); os.unlink(exp_path)

    def test_examples_on_disk(self):
        healthy = os.path.join(ROOT, "examples", "healthy.json")
        failing = os.path.join(ROOT, "examples", "failing.json")
        r1 = run_cli("check", healthy, "--as-of", "2026-12-20T12:00:00Z")
        r2 = run_cli("check", failing, "--as-of", "2026-12-20T12:00:00Z")
        self.assertEqual((r1.returncode, json.loads(r1.stdout)["verdict"]), (0, "PASS"))
        self.assertEqual((r2.returncode, json.loads(r2.stdout)["verdict"]), (1, "FAIL"))

    def test_templates_on_disk_pass(self):
        tpl = os.path.join(ROOT, "templates", "export-template.json")
        r = run_cli("check", tpl, "--as-of", "2026-12-20T12:00:00Z")
        self.assertEqual(r.returncode, 0)


class ImprovementRound1Tests(unittest.TestCase):
    # 1. failed payout settles nothing
    def test_failed_payout_not_settled(self):
        e = base()
        e["payouts"][0]["status"] = "failed"
        e["payouts"][0]["paid_at"] = None
        e["payouts"][0]["bank_deposit_cents"] = None
        rep = report(e, {"settlement_lag_days": 1})
        missing = [f["entity_id"] for f in rep["findings"]
                   if f["rule"] == "missing-from-payout"]
        self.assertIn("pay-1001", missing)
        self.assertNotIn("pay-2001", missing)  # EUR payout is paid

    def test_failed_payout_with_deposit_mismatch(self):
        e = base()
        e["payouts"][0]["status"] = "failed"
        e["payouts"][0]["paid_at"] = None
        self.assertTrue(has(report(e), "payout-status-mismatch"))

    def test_failed_payout_retry_not_double_count(self):
        e = base()
        e["payouts"].append({"id": "po-failed", "currency": "USD", "status": "failed",
                             "created_at": "2026-12-18T12:00:00Z", "paid_at": None,
                             "net_cents": 10000, "carryforward_cents": 0,
                             "bank_deposit_cents": None,
                             "lines": [{"id": "line-f", "kind": "capture",
                                        "ref_id": "pay-1001", "amount_cents": 10000}]})
        rep = report(e)
        self.assertFalse(has(rep, "payout-double-count"))
        self.assertEqual(rep["verdict"], "PASS")

    # 2. aged pending payout / capture without PAID payout
    def test_stale_pending_payout(self):
        e = base()
        e["payouts"].append({"id": "po-old", "currency": "USD", "status": "pending",
                             "created_at": "2026-12-01T12:00:00Z", "paid_at": None,
                             "net_cents": 0, "carryforward_cents": 0,
                             "bank_deposit_cents": None, "lines": []})
        self.assertTrue(has(report(e), "stale-pending-payout"))

    def test_pending_payout_does_not_settle_capture(self):
        e = base()
        e["payouts"][0]["status"] = "pending"
        e["payouts"][0]["paid_at"] = None
        e["payouts"][0]["bank_deposit_cents"] = None
        self.assertTrue(has(report(e, {"settlement_lag_days": 1}),
                            "missing-from-payout"))

    # 3. adjustment / carryforward substantiation
    def test_adjustment_unevidenced_never_clean_pass(self):
        e = base()
        e["payouts"][0]["lines"].append({"id": "line-adj", "kind": "adjustment",
                                         "ref_id": None, "amount_cents": 5})
        e["payouts"][0]["net_cents"] += 5
        e["payouts"][0]["bank_deposit_cents"] += 5
        rep = report(e)
        self.assertTrue(has(rep, "payout-adjustment-unsubstantiated"))
        self.assertNotEqual(rep["verdict"], "PASS")

    def test_adjustment_evidenced_passes(self):
        e = base()
        e["payouts"][0]["lines"].append(
            {"id": "line-adj", "kind": "adjustment", "ref_id": None,
             "amount_cents": 5, "reason": "reserve release",
             "evidence_ref": "processor-notice-7"})
        e["payouts"][0]["net_cents"] += 5
        e["payouts"][0]["bank_deposit_cents"] += 5
        self.assertEqual(report(e)["verdict"], "PASS")

    def test_adjustment_oversized_unevidenced_fails(self):
        e = base()
        e["payouts"][0]["lines"].append({"id": "line-adj", "kind": "adjustment",
                                         "ref_id": None, "amount_cents": 999999})
        e["payouts"][0]["net_cents"] += 999999
        e["payouts"][0]["bank_deposit_cents"] += 999999
        f = [x for x in report(e)["findings"]
             if x["rule"] == "payout-adjustment-unsubstantiated"]
        self.assertTrue(f and f[0]["severity"] == "fail")

    def test_carryforward_unevidenced_never_clean_pass(self):
        e = base()
        e["payouts"][0]["carryforward_cents"] = -540
        e["payouts"][0]["net_cents"] -= 540
        e["payouts"][0]["bank_deposit_cents"] -= 540
        rep = report(e)
        self.assertTrue(has(rep, "payout-adjustment-unsubstantiated"))
        self.assertNotEqual(rep["verdict"], "PASS")

    def test_carryforward_oversized_unevidenced_fails(self):
        e = base()
        e["payouts"][0]["carryforward_cents"] = 999999
        e["payouts"][0]["net_cents"] += 999999
        e["payouts"][0]["bank_deposit_cents"] += 999999
        f = [x for x in report(e)["findings"]
             if x["rule"] == "payout-adjustment-unsubstantiated"]
        self.assertTrue(f and f[0]["severity"] == "fail")

    # 4. future-dated events (evidence_due_at may be future)
    def test_future_events_flagged(self):
        future = "2026-12-20T13:00:00Z"
        cases = []
        e = base(); e["orders"][0]["created_at"] = future; cases.append(e)
        e = base(); e["refunds"][0]["completed_at"] = future; cases.append(e)
        e = base(); add_chargeback(e, status="lost", resolved=future); cases.append(e)
        e = base(); e["fees"][0]["charged_at"] = future; cases.append(e)
        e = base(); e["payouts"][0]["created_at"] = future; cases.append(e)
        e = base(); e["payouts"][0]["paid_at"] = future; cases.append(e)
        for i, e in enumerate(cases):
            with self.subTest(case=i):
                self.assertTrue(has(report(e), "timeline-violation"))

    def test_evidence_due_future_ok(self):
        e = base(); add_chargeback(e, due="2027-01-27T12:00:00Z")
        bad = [f for f in report(e)["findings"]
               if f["rule"] == "timeline-violation" and f["entity_id"] == "cb-x"]
        self.assertEqual(bad, [])

    # 5. order status semantics / thin export
    def test_refunded_undercaptured_flagged(self):
        e = base()
        e["orders"][0]["status"] = "refunded"
        e["orders"][0]["total_cents"] = 12000
        add_refund(e, amount=10000)
        self.assertTrue(has(report(e), "order-undercaptured"))

    def test_partially_refunded_undercaptured_flagged(self):
        e = base(); e["orders"][1]["total_cents"] = 6000
        self.assertTrue(has(report(e), "order-undercaptured"))

    def test_open_order_fully_captured_flagged(self):
        e = base(); e["orders"][0]["status"] = "open"
        self.assertTrue(has(report(e), "order-status-mismatch"))

    def test_thin_export_only_open_orders_not_clean_pass(self):
        e = base()
        e["orders"] = [dict(e["orders"][0], status="open")]
        for k in ("payments", "refunds", "chargebacks", "fees", "payouts"):
            e[k] = []
        rep = report(e)
        self.assertTrue(has(rep, "missing-evidence"))
        self.assertNotEqual(rep["verdict"], "PASS")

    # 6. pending refund + chargeback exposure
    def test_pending_refund_chargeback_exposure(self):
        e = base()
        add_chargeback(e, amount=6000)
        add_refund(e, rid="ref-p", amount=5000, status="pending",
                   completed=None, created="2026-12-19T12:00:00Z")
        rep = report(e)
        self.assertTrue(has(rep, "pending-refund-chargeback-exposure"))
        self.assertFalse(has(rep, "chargeback-refund-double-recovery"))

    def test_pending_refund_after_chargeback_warns(self):
        e = base()
        add_chargeback(e, amount=1000, opened="2026-12-16T12:00:00Z")
        add_refund(e, rid="ref-p", amount=100, status="pending",
                   completed=None, created="2026-12-17T12:00:00Z")
        self.assertTrue(has(report(e), "refund-after-chargeback"))

    # 7. performance regressions (generous bound, previously quadratic)
    def test_masked_large_export_fast(self):
        e = base()
        e["orders"], e["payments"], e["fees"] = [], [], []
        e["refunds"], e["chargebacks"], e["payouts"] = [], [], []
        for i in range(3000):
            e["orders"].append({"id": "ord-%d" % i, "total_cents": 20000,
                                "currency": "USD", "status": "paid",
                                "created_at": "2026-12-19T12:00:00Z",
                                "customer_ref": "cust-%d" % i})
            e["payments"].append({"id": "pay-%d" % i, "order_id": "ord-%d" % i,
                                  "processor_txn_id": "txn-%d" % i,
                                  "idempotency_key": "idem-%d" % i,
                                  "currency": "USD", "authorized_cents": 10000,
                                  "captured_cents": 10000, "status": "captured",
                                  "authorized_at": "2026-12-19T12:00:00Z",
                                  "captured_at": "2026-12-19T12:00:00Z"})
            e["fees"].append({"id": "fee-%d" % i, "subject_kind": "capture",
                              "subject_id": "pay-%d" % i, "processor_txn_id": None,
                              "amount_cents": 320, "currency": "USD",
                              "charged_at": "2026-12-19T12:00:00Z"})
        start = time.monotonic()
        rep = report(e)
        masked = g.mask_report(rep, e, g.validate_policy(e["policy"]))
        self.assertLess(time.monotonic() - start, 5.0)
        self.assertNotIn("ord-2999", json.dumps(masked))

    def test_many_chargebacks_refunds_fast(self):
        e = base()
        for i in range(1500):
            add_chargeback(e, cid="cb-%d" % i, amount=1)
            add_refund(e, rid="ref-%d" % i, amount=1,
                       created="2026-12-19T12:00:00Z",
                       completed="2026-12-19T12:00:00Z")
        start = time.monotonic()
        rep = report(e)
        self.assertLess(time.monotonic() - start, 5.0)
        self.assertTrue(has(rep, "refund-after-chargeback"))

    # 8. fee holes
    def _full_return_export(self, second_fee):
        e = base()
        e["policy"]["fee_schedule"]["USD"]["refund_fee_return"] = "full"
        for f in e["fees"]:
            if f["id"] == "fee-1003":
                f["amount_cents"] = -175
        e["payouts"][0]["lines"][5]["amount_cents"] = 175
        e["payouts"][0]["net_cents"] += 140
        e["payouts"][0]["bank_deposit_cents"] += 140
        add_refund(e, rid="ref-2", payment="pay-1002", amount=1000,
                   created="2026-12-18T12:00:00Z", completed="2026-12-18T12:00:00Z")
        e["fees"].append({"id": "fee-r2", "subject_kind": "refund",
                          "subject_id": "ref-2", "processor_txn_id": None,
                          "amount_cents": second_fee, "currency": "USD",
                          "charged_at": "2026-12-18T12:00:00Z"})
        return e

    def test_full_refund_fee_return_allocated_once(self):
        self.assertEqual(report(self._full_return_export(0))["verdict"], "PASS")

    def test_full_refund_fee_return_twice_flagged(self):
        rep = report(self._full_return_export(-175))
        self.assertTrue(has(rep, "fee-variance"))
        self.assertTrue(any("aggregate" in f["message"] for f in rep["findings"]))

    def test_proportional_returns_capped_at_capture_fee(self):
        e = base()
        for f in e["fees"]:
            if f["id"] == "fee-1003":
                f["amount_cents"] = -175
        add_refund(e, rid="ref-2", payment="pay-1002", amount=1000,
                   created="2026-12-18T12:00:00Z", completed="2026-12-18T12:00:00Z")
        e["fees"].append({"id": "fee-r2", "subject_kind": "refund",
                          "subject_id": "ref-2", "processor_txn_id": None,
                          "amount_cents": -175, "currency": "USD",
                          "charged_at": "2026-12-18T12:00:00Z"})
        self.assertTrue(has(report(e), "fee-variance"))

    def test_won_chargeback_fee_kept_by_default_flagged(self):
        e = base()
        add_chargeback(e, status="won", resolved="2026-12-19T12:00:00Z")
        e["fees"].append({"id": "fee-cb", "subject_kind": "chargeback",
                          "subject_id": "cb-x", "processor_txn_id": None,
                          "amount_cents": 1500, "currency": "USD",
                          "charged_at": "2026-12-18T12:00:00Z"})
        self.assertTrue(has(report(e), "fee-variance"))

    def test_won_chargeback_fee_kept_policy_ok(self):
        e = base()
        e["policy"]["fee_schedule"]["USD"]["chargeback_fee_return_on_won"] = "kept"
        add_chargeback(e, status="won", resolved="2026-12-19T12:00:00Z")
        e["fees"].append({"id": "fee-cb", "subject_kind": "chargeback",
                          "subject_id": "cb-x", "processor_txn_id": None,
                          "amount_cents": 1500, "currency": "USD",
                          "charged_at": "2026-12-18T12:00:00Z"})
        self.assertFalse(has(report(e), "fee-variance"))

    def test_won_chargeback_fee_cents_vs_schedule(self):
        e = base()
        add_chargeback(e, status="won", fee=999,
                       resolved="2026-12-19T12:00:00Z")
        self.assertTrue(has(report(e), "fee-variance"))

    # 9/12. invalid values not quoted; ISO 4217 list
    def test_invalid_enum_not_quoted_or_masked_leaked(self):
        e = base(); e["orders"][0]["status"] = "secret-status-xyz"
        rep = report(e)
        self.assertTrue(has(rep, "invalid-value"))
        self.assertNotIn("secret-status-xyz", json.dumps(rep))
        masked = g.mask_report(rep, e, g.validate_policy(e["policy"]))
        self.assertNotIn("secret-status-xyz", json.dumps(masked))

    def test_fake_currency_zzz_rejected(self):
        e = base(); e["orders"][0]["currency"] = "ZZZ"
        rep = report(e)
        self.assertTrue(has(rep, "invalid-value"))
        self.assertNotIn("ZZZ", json.dumps(rep["findings"]))
        self.assertIn("ILS", g.ISO_4217)
        self.assertNotIn("ZZZ", g.ISO_4217)

    # 10. policy null
    def test_policy_null_rejected(self):
        with self.assertRaises(g.InputError):
            g.validate_policy(None)
        e = base(); e["policy"] = None
        path = write_tmp(e)
        try:
            r = run_cli("check", path, "--as-of", "2026-12-20T12:00:00Z")
            self.assertEqual(r.returncode, 2)
            self.assertNotIn("Traceback", r.stdout + r.stderr)
        finally:
            os.unlink(path)
        pol = write_tmp("null", raw=True)
        exp = write_tmp(base())
        try:
            r = run_cli("check", exp, "--policy", pol,
                        "--as-of", "2026-12-20T12:00:00Z")
            self.assertEqual(r.returncode, 2)
        finally:
            os.unlink(pol); os.unlink(exp)

    # 11. extreme --as-of
    def test_extreme_as_of_clean_exit2(self):
        for value in ("9999-12-31T00:00:00Z", "0001-01-01T00:00:00Z"):
            r = run_cli("template", "--as-of", value)
            self.assertEqual(r.returncode, 2)
            self.assertNotIn("Traceback", r.stdout + r.stderr)

    # 13. stale auth exact / stale pending refund / auth exceeds order
    def test_stale_authorization_exact_timedelta(self):
        e = base(); e["orders"][0]["created_at"] = "2026-12-01T12:00:00Z"
        add_payment(e, pid="pay-old", status="authorized", cap=0,
                    captured_at=None, authorized_at="2026-12-13T11:00:00Z")
        self.assertTrue(has(report(e), "stale-authorization"))
        e2 = base(); e2["orders"][0]["created_at"] = "2026-12-01T12:00:00Z"
        add_payment(e2, pid="pay-edge", status="authorized", cap=0,
                    captured_at=None, authorized_at="2026-12-13T12:00:00Z")
        self.assertFalse(has(report(e2), "stale-authorization"))

    def test_stale_pending_refund(self):
        e = base()
        e["orders"][0]["created_at"] = "2026-11-30T12:00:00Z"
        e["payments"][0]["authorized_at"] = "2026-11-30T12:00:00Z"
        e["payments"][0]["captured_at"] = "2026-11-30T12:00:00Z"
        e["fees"][0]["charged_at"] = "2026-11-30T12:00:00Z"
        add_refund(e, rid="ref-p", amount=100, status="pending", completed=None,
                   created="2026-12-01T12:00:00Z")
        self.assertTrue(has(report(e), "stale-pending-refund"))

    def test_authorization_exceeds_order(self):
        e = base()
        add_payment(e, pid="pay-big", status="authorized", auth=20000, cap=0,
                    captured_at=None)
        self.assertTrue(has(report(e), "authorization-exceeds-order"))

    # 14. duplicate capture money at risk
    def test_duplicate_capture_amount_beyond_first(self):
        e = base()
        add_payment(e, pid="pay-a", auth=1000, cap=0, status="authorized",
                    captured_at=None, key="k-dup")
        add_payment(e, pid="pay-b", auth=1000, cap=1000, key="k-dup")
        add_payment(e, pid="pay-c", auth=1000, cap=1000, key="k-dup")
        f = [x for x in report(e)["findings"] if x["rule"] == "duplicate-capture"]
        self.assertTrue(f)
        self.assertEqual(f[0]["amount_cents"], 1000)

    # 15. policy source / zero schedule
    def test_policy_source_reported(self):
        path = write_tmp(base())
        try:
            r = run_cli("summary", path, "--as-of", "2026-12-20T12:00:00Z")
            self.assertEqual(json.loads(r.stdout)["policy_source"], "embedded")
            pol = write_tmp({})
            try:
                r = run_cli("summary", path, "--policy", pol,
                            "--as-of", "2026-12-20T12:00:00Z")
                self.assertEqual(json.loads(r.stdout)["policy_source"],
                                 "embedded+file")
            finally:
                os.unlink(pol)
        finally:
            os.unlink(path)

    def test_zero_fee_schedule_never_clean_pass(self):
        e = base()
        e["policy"]["fee_schedule"]["USD"] = {
            "capture_bps": 0, "capture_fixed_cents": 0,
            "refund_fee_return": "none", "chargeback_fee_cents": 0}
        e["fees"] = [f for f in e["fees"] if f["currency"] != "USD"]
        po = e["payouts"][0]
        po["lines"] = [l for l in po["lines"] if l["kind"] != "fee"]
        po["net_cents"] = 14000
        po["bank_deposit_cents"] = 14000
        rep = report(e)
        self.assertTrue(has(rep, "missing-evidence"))
        self.assertNotEqual(rep["verdict"], "PASS")

    # 16. honest metrics
    def test_reconciliation_rate_excludes_fail_orders(self):
        e = base(); add_refund(e, amount=10000)  # paid but fully refunded
        rates = {r["name"]: r for r in report(e)["metrics"]["rates"]}
        self.assertEqual((rates["reconciliation_rate"]["numerator"],
                          rates["reconciliation_rate"]["denominator"]), (2, 3))

    def test_fee_accuracy_missing_schedule_in_denominator(self):
        e = base(); del e["policy"]["fee_schedule"]["EUR"]
        rates = {r["name"]: r for r in report(e)["metrics"]["rates"]}
        self.assertEqual((rates["fee_accuracy"]["numerator"],
                          rates["fee_accuracy"]["denominator"]), (3, 4))

    def test_refund_rate_above_one_explained(self):
        e = base()
        for i in range(3):
            add_refund(e, rid="ref-extra-%d" % i, amount=100)
        rates = {r["name"]: r for r in report(e)["metrics"]["rates"]}
        self.assertGreater(rates["refund_rate"]["value"], 1)
        self.assertIn("exceed 1", rates["refund_rate"]["note"])

    def test_payout_tie_rate_excludes_fail_payouts(self):
        e = base(); e["payouts"][0]["bank_deposit_cents"] -= 1
        rates = {r["name"]: r for r in report(e)["metrics"]["rates"]}
        self.assertEqual((rates["payout_tie_out_rate"]["numerator"],
                          rates["payout_tie_out_rate"]["denominator"]), (1, 2))



class PolishV111Tests(unittest.TestCase):
    """v1.1.1 post-PASS polish regressions. The USD payout in base() has
    gross non-adjustment lines of 16530 cents."""

    def unsubstantiated(self, rep):
        return [f for f in rep["findings"]
                if f["rule"] == "payout-adjustment-unsubstantiated"]

    def masked(self, export, policy=None):
        raw = g.validate_policy(copy.deepcopy(export.get("policy") or {}),
                                "policy")
        if policy:
            raw.update(g.validate_policy(policy, "policy"))
        return g.mask_report(g.build_report(export, raw, AS_OF), export, raw)

    def test_version(self):
        self.assertEqual(g.VERSION, "1.1.1")

    # 1. split unevidenced adjustments aggregate for FAIL escalation
    def test_split_adjustments_aggregate_to_fail(self):
        e = base()
        for i in (1, 2):  # each 10000 < gross 16530; aggregate 20000 > gross
            e["payouts"][0]["lines"].append(
                {"id": "line-adj-%d" % i, "kind": "adjustment",
                 "ref_id": None, "amount_cents": 10000})
        e["payouts"][0]["net_cents"] += 20000
        e["payouts"][0]["bank_deposit_cents"] += 20000
        rep = report(e)
        found = self.unsubstantiated(rep)
        self.assertEqual(len(found), 2)
        self.assertTrue(all(f["severity"] == "fail" for f in found))
        self.assertTrue(all(f["evidence"]["unevidenced_total_cents"] == 20000
                            for f in found))
        self.assertEqual(rep["verdict"], "FAIL")

    def test_split_adjustment_plus_carryforward_aggregate_to_fail(self):
        e = base()
        e["payouts"][0]["lines"].append(
            {"id": "line-adj", "kind": "adjustment", "ref_id": None,
             "amount_cents": 10000})
        e["payouts"][0]["carryforward_cents"] = 10000
        e["payouts"][0]["net_cents"] += 20000
        e["payouts"][0]["bank_deposit_cents"] += 20000
        rep = report(e)
        found = self.unsubstantiated(rep)
        self.assertEqual(len(found), 2)
        self.assertTrue(all(f["severity"] == "fail" for f in found))
        self.assertEqual(rep["verdict"], "FAIL")

    def test_opposing_sign_adjustments_do_not_cancel(self):
        e = base()
        for i, amount in enumerate((10000, -10000)):
            e["payouts"][0]["lines"].append(
                {"id": "line-adj-%d" % i, "kind": "adjustment",
                 "ref_id": None, "amount_cents": amount})
        rep = report(e)  # net unchanged; aggregate magnitude still 20000
        found = self.unsubstantiated(rep)
        self.assertTrue(found
                        and all(f["severity"] == "fail" for f in found))

    def test_evidenced_adjustment_excluded_from_aggregate(self):
        e = base()
        e["payouts"][0]["lines"].append(
            {"id": "line-adj-1", "kind": "adjustment", "ref_id": None,
             "amount_cents": 10000})
        e["payouts"][0]["lines"].append(
            {"id": "line-adj-2", "kind": "adjustment", "ref_id": None,
             "amount_cents": 10000, "reason": "reserve release",
             "evidence_ref": "processor-notice-7"})
        e["payouts"][0]["net_cents"] += 20000
        e["payouts"][0]["bank_deposit_cents"] += 20000
        rep = report(e)
        found = self.unsubstantiated(rep)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["severity"], "warn")
        self.assertEqual(rep["verdict"], "PASS_WITH_WARNINGS")

    # 2. whitespace-only / too-short reason or evidence is unsubstantiated
    def test_short_or_whitespace_adjustment_evidence_unsubstantiated(self):
        cases = [("   ", "processor-notice-7"),
                 ("reserve release", "  "),
                 ("ab", "processor-notice-7"),
                 ("reserve release", "x"),
                 (" a b ", "processor-notice-7"),
                 ("reserve release", "e v")]
        for reason, evidence_ref in cases:
            with self.subTest(reason=reason, evidence_ref=evidence_ref):
                e = base()
                e["payouts"][0]["lines"].append(
                    {"id": "line-adj", "kind": "adjustment", "ref_id": None,
                     "amount_cents": 5, "reason": reason,
                     "evidence_ref": evidence_ref})
                e["payouts"][0]["net_cents"] += 5
                e["payouts"][0]["bank_deposit_cents"] += 5
                rep = report(e)
                self.assertTrue(self.unsubstantiated(rep))
                self.assertNotEqual(rep["verdict"], "PASS")

    def test_three_nonspace_chars_substantiates(self):
        e = base()
        e["payouts"][0]["lines"].append(
            {"id": "line-adj", "kind": "adjustment", "ref_id": None,
             "amount_cents": 5, "reason": "a b c", "evidence_ref": "e-1"})
        e["payouts"][0]["net_cents"] += 5
        e["payouts"][0]["bank_deposit_cents"] += 5
        self.assertEqual(report(e)["verdict"], "PASS")

    def test_short_or_whitespace_carryforward_evidence_unsubstantiated(self):
        for reason, evidence_ref in [("   ", "stmt-2026-11"),
                                     ("prior deficit", "ab")]:
            with self.subTest(reason=reason, evidence_ref=evidence_ref):
                e = base()
                e["payouts"][0]["carryforward_cents"] = -540
                e["payouts"][0]["carryforward_reason"] = reason
                e["payouts"][0]["carryforward_evidence_ref"] = evidence_ref
                e["payouts"][0]["net_cents"] -= 540
                e["payouts"][0]["bank_deposit_cents"] -= 540
                rep = report(e)
                self.assertTrue(self.unsubstantiated(rep))
                self.assertNotEqual(rep["verdict"], "PASS")

    # 3. docs warn to pin waivers/allow_partial_captures with --policy
    def test_docs_warn_to_pin_waivers_and_partial_captures(self):
        for rel in ("SKILL.md", os.path.join("docs", "protocol.md")):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn('"waivers": []', text, rel)
            self.assertIn("allow_partial_captures", text, rel)
            self.assertIn("merge", text, rel)

    # 4. masked scrub: short tokens do not garble words, standalone
    #    occurrences and structured field values are still masked
    def test_masked_short_id_readable_message_structured_masked(self):
        e = base()
        e["orders"][0]["id"] = "a"
        e["payments"][0]["order_id"] = "a"
        e["orders"][0]["total_cents"] = 9000
        m = self.masked(e)
        finding = [f for f in m["findings"]
                   if f["rule"] == "order-overcaptured"][0]
        # structured field value masked, not the raw short id
        self.assertNotEqual(finding["entity_id"], "a")
        self.assertTrue(finding["entity_id"].startswith("masked-"))
        plan = [s for s in m["remediation_plan"]
                if s["rule"] == "order-overcaptured"][0]
        self.assertEqual(plan["entity_id"], finding["entity_id"])
        # message readable (words containing "a" intact) with the
        # standalone id pseudonymized
        self.assertEqual(
            finding["message"],
            "order %s captured 10000 exceeds total 9000"
            % finding["entity_id"])
        # short unknown-field name: structured evidence masked, message
        # readable with the standalone name pseudonymized
        e = base(); e["orders"][0]["zz"] = 1
        m = self.masked(e)
        unknown = [f for f in m["findings"]
                   if f["rule"] == "unknown-field"][0]
        self.assertEqual(unknown["evidence"]["field"], "masked")
        self.assertNotIn(" zz", unknown["message"])
        self.assertIn("has unknown field masked-", unknown["message"])

    def test_masked_short_referenced_id_masked(self):
        e = base()
        e["payments"][0]["order_id"] = "q"  # dangling short reference
        m = self.masked(e)
        finding = [f for f in m["findings"]
                   if f["rule"] == "dangling-reference"][0]
        self.assertNotEqual(finding["evidence"]["referenced_id"], "q")
        self.assertTrue(
            finding["evidence"]["referenced_id"].startswith("masked-"))
        self.assertNotIn("order q", finding["message"])
        self.assertIn("references missing order", finding["message"])


if __name__ == "__main__":
    unittest.main()
