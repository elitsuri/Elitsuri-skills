import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "vendor_sla_guard.py"
spec = importlib.util.spec_from_file_location("vendor_sla_guard", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def vendor(**over):
    v = {
        "id": "vendor-a", "name": "Acme Cloud", "service": "hosting",
        "currency": "USD", "period_fee_cents": 100000,
        "sla_target_percent": 99.9, "measurement_window_days": 30,
        "credit_tiers": [{"below_percent": 99.9, "credit_percent": 10},
                         {"below_percent": 99, "credit_percent": 25},
                         {"below_percent": 95, "credit_percent": 50}],
        "credit_cap_percent": 50, "claim_deadline_days": 30,
        "allowed_exclusion_reasons": ["maintenance", "force majeure"],
        "chronic_breach": {"window_periods": 3, "breach_count": 2},
        "owner": "ops-lead", "contract_end_date": "2027-06-01",
        "auto_renew": True, "renewal_notice_days": 60,
    }
    v.update(over)
    return v


def claim(**over):
    c = {"status": "credited", "filed_at": "2026-12-05T09:00:00+00:00",
         "amount_cents": 10000, "evidence_ref": "credit-note-7",
         "denial_reason": None}
    c.update(over)
    return c


def period(**over):
    p = {
        "id": "2026-11-a", "vendor_id": "vendor-a",
        "start": "2026-11-01T00:00:00+00:00", "end": "2026-12-01T00:00:00+00:00",
        "total_minutes": 43200, "downtime_minutes": 200, "excluded_minutes": 50,
        "exclusions": [{"reason": "maintenance", "minutes": 50,
                        "evidence_ref": "maint-42"}],
        "incidents": [
            {"id": "inc-1", "start": "2026-11-05T10:00:00+00:00",
             "end": "2026-11-05T11:40:00+00:00", "counted": True,
             "exclusion_reason": None},
            {"id": "inc-2", "start": "2026-11-12T10:00:00+00:00",
             "end": "2026-11-12T10:50:00+00:00", "counted": True,
             "exclusion_reason": None},
            {"id": "inc-3", "start": "2026-11-20T02:00:00+00:00",
             "end": "2026-11-20T02:50:00+00:00", "counted": False,
             "exclusion_reason": "maintenance"},
        ],
        "declared_availability_percent": 99.6528,
        "declared_credit_cents": 10000,
        "claim": claim(),
    }
    p.update(over)
    return p


def export(vendors=None, periods=None, **top):
    data = {"generated_at": "2026-12-20T10:00:00+00:00",
            "vendors": vendors if vendors is not None else [vendor()],
            "periods": periods if periods is not None else [period()]}
    data.update(top)
    return data


def no_downtime_period(**over):
    base = period(downtime_minutes=0, excluded_minutes=0, exclusions=[],
                  incidents=[], declared_availability_percent=100,
                  declared_credit_cents=0,
                  claim=claim(status="not_filed", filed_at=None,
                              amount_cents=None, evidence_ref=None))
    base.update(over)
    return base


def evaluate(data, now=NOW, policy=None):
    # Round-trip through JSON so numbers become int/Decimal like the CLI.
    parsed = json.loads(json.dumps(data), parse_float=Decimal)
    evaluator = guard.Evaluator(parsed, policy, now)
    report = evaluator.run()
    report["_evaluator"] = evaluator
    return report


def rules(report):
    return {f["rule"] for f in report["findings"]}


def findings(report, rule):
    return [f for f in report["findings"] if f["rule"] == rule]


class GuardTest(unittest.TestCase):
    def assertRule(self, report, rule):
        self.assertIn(rule, rules(report),
                      f"{rule} not in {sorted(rules(report))}")

    def assertNoRule(self, report, rule):
        self.assertNotIn(rule, rules(report))


class TestHealthyAndVerdicts(GuardTest):
    def test_healthy_passes(self):
        report = evaluate(export())
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["findings"], [])

    def test_healthy_example_file_passes(self):
        data = guard.load_json_file(ROOT / "examples" / "healthy.json")
        report = guard.Evaluator(data, None, NOW).run()
        self.assertEqual(report["verdict"], "PASS")

    def test_breaking_example_fails_with_many_rules(self):
        data = guard.load_json_file(ROOT / "examples" / "breaking.json")
        report = guard.Evaluator(data, None, NOW).run()
        self.assertEqual(report["verdict"], "FAIL")
        self.assertGreaterEqual(len({f["rule"] for f in report["findings"]}), 25)

    def test_warning_only_verdict(self):
        report = evaluate(export(periods=[period(incidents=[])]))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_breach_rate_denominator(self):
        report = evaluate(export())
        self.assertEqual(report["summary"]["breach_rate"], "1/1")

    def test_incident_evidence_coverage(self):
        report = evaluate(export())
        self.assertEqual(report["summary"]["incident_evidence_coverage"], "1/1")

    def test_claim_recovery_rate(self):
        report = evaluate(export())
        rec = report["metrics"]["claim_recovery_by_currency"]["USD"]
        self.assertEqual(rec["rate"], "10000/10000")
        self.assertEqual(rec["percent"], "100.00")

    def test_skipped_checks_listed(self):
        report = evaluate(export())
        self.assertTrue(report["skipped"])
        self.assertEqual(report["summary"]["skipped_checks"],
                         sum(s["count"] for s in report["skipped"]))

    def test_remediation_sorted_by_deadline_then_cents(self):
        p = period(claim=claim(status="not_filed", filed_at=None,
                               amount_cents=None, evidence_ref=None))
        report = evaluate(export(periods=[p]),
                          now=datetime(2026, 12, 29, tzinfo=timezone.utc))
        deadlines = [i["deadline"] for i in report["remediation_plan"] if i["deadline"]]
        self.assertEqual(deadlines, sorted(deadlines))

    def test_period_detail_availability(self):
        report = evaluate(export())
        self.assertEqual(report["periods"][0]["availability_percent"], "99.6528")
        self.assertTrue(report["periods"][0]["breach"])


class TestSchema(GuardTest):
    def test_unknown_top_field(self):
        self.assertRule(evaluate(export(surprise=1)), "schema-validation")

    def test_unknown_vendor_field(self):
        v = vendor(); v["surprise"] = 1
        self.assertRule(evaluate(export(vendors=[v])), "schema-validation")

    def test_unknown_period_field(self):
        p = period(); p["surprise"] = 1
        self.assertRule(evaluate(export(periods=[p])), "schema-validation")

    def test_unknown_claim_field(self):
        p = period(claim={**claim(), "surprise": 1})
        self.assertRule(evaluate(export(periods=[p])), "schema-validation")

    def test_unknown_tier_field(self):
        v = vendor(credit_tiers=[{"below_percent": 99.9, "credit_percent": 10, "x": 1}])
        self.assertRule(evaluate(export(vendors=[v])), "schema-validation")

    def test_unknown_chronic_field(self):
        v = vendor(chronic_breach={"window_periods": 3, "breach_count": 2, "x": 1})
        self.assertRule(evaluate(export(vendors=[v])), "schema-validation")

    def test_unknown_exclusion_field(self):
        p = period(exclusions=[{"reason": "maintenance", "minutes": 50,
                                "evidence_ref": "e", "x": 1}])
        self.assertRule(evaluate(export(periods=[p])), "schema-validation")

    def test_unknown_incident_field(self):
        inc = [dict(period()["incidents"][0], x=1)] + period()["incidents"][1:]
        self.assertRule(evaluate(export(periods=[period(incidents=inc)])),
                        "schema-validation")

    def test_unknown_summary_field(self):
        self.assertRule(evaluate(export(declared_summary={"surprise": 1})),
                        "schema-validation")

    def test_missing_vendor_field(self):
        v = vendor(); del v["owner"]
        self.assertRule(evaluate(export(vendors=[v])), "schema-validation")

    def test_missing_period_field(self):
        p = period(); del p["claim"]
        self.assertRule(evaluate(export(periods=[p])), "schema-validation")

    def test_null_non_nullable(self):
        self.assertRule(evaluate(export(vendors=[vendor(name=None)])),
                        "schema-validation")

    def test_null_claim_object(self):
        self.assertRule(evaluate(export(periods=[period(claim=None)])),
                        "schema-validation")

    def test_bool_is_not_cents(self):
        self.assertRule(evaluate(export(vendors=[vendor(period_fee_cents=True)])),
                        "schema-validation")

    def test_bool_is_not_percent(self):
        self.assertRule(evaluate(export(vendors=[vendor(sla_target_percent=True)])),
                        "schema-validation")

    def test_bool_is_not_minutes(self):
        self.assertRule(evaluate(export(periods=[period(downtime_minutes=False)])),
                        "schema-validation")

    def test_auto_renew_must_be_bool(self):
        self.assertRule(evaluate(export(vendors=[vendor(auto_renew="yes")])),
                        "schema-validation")

    def test_counted_must_be_bool(self):
        inc = [dict(period()["incidents"][0], counted=1)] + period()["incidents"][1:]
        self.assertRule(evaluate(export(periods=[period(incidents=inc)])),
                        "schema-validation")

    def test_currency_lowercase_rejected(self):
        self.assertRule(evaluate(export(vendors=[vendor(currency="usd")])),
                        "schema-validation")

    def test_currency_wrong_length(self):
        self.assertRule(evaluate(export(vendors=[vendor(currency="US")])),
                        "schema-validation")

    def test_negative_fee(self):
        self.assertRule(evaluate(export(vendors=[vendor(period_fee_cents=-1)])),
                        "schema-validation")

    def test_negative_downtime(self):
        self.assertRule(evaluate(export(periods=[period(downtime_minutes=-5)])),
                        "schema-validation")

    def test_percent_precision(self):
        self.assertRule(evaluate(export(vendors=[vendor(sla_target_percent=99.12345)])),
                        "schema-validation")

    def test_target_over_100(self):
        self.assertRule(evaluate(export(vendors=[vendor(sla_target_percent=100.1)])),
                        "schema-validation")

    def test_chronic_count_over_window(self):
        v = vendor(chronic_breach={"window_periods": 2, "breach_count": 3})
        self.assertRule(evaluate(export(vendors=[v])), "schema-validation")

    def test_bad_claim_status(self):
        p = period(claim=claim(status="pending"))
        self.assertRule(evaluate(export(periods=[p])), "schema-validation")

    def test_naive_period_timestamp(self):
        p = period(start="2026-11-01T00:00:00")
        self.assertRule(evaluate(export(periods=[p])), "schema-validation")

    def test_end_before_start(self):
        p = period(end="2026-10-01T00:00:00+00:00")
        self.assertRule(evaluate(export(periods=[p])), "schema-validation")

    def test_duplicate_vendor_id(self):
        report = evaluate(export(vendors=[vendor(), vendor()]))
        self.assertRule(report, "duplicate-id")
        self.assertEqual(report["summary"]["vendors"], 1)

    def test_duplicate_period_id(self):
        report = evaluate(export(periods=[period(), period()]))
        self.assertRule(report, "duplicate-id")
        self.assertEqual(report["summary"]["periods_evaluated"], 1)

    def test_duplicate_incident_id(self):
        inc = period()["incidents"] + [dict(period()["incidents"][0])]
        self.assertRule(evaluate(export(periods=[period(incidents=inc)])),
                        "duplicate-id")

    def test_dangling_vendor(self):
        report = evaluate(export(periods=[period(vendor_id="ghost")]))
        self.assertRule(report, "dangling-reference")

    def test_empty_vendors(self):
        self.assertRule(evaluate(export(vendors=[])), "empty-export")

    def test_empty_periods(self):
        self.assertRule(evaluate(export(periods=[])), "empty-export")

    def test_stale_export(self):
        report = evaluate(export(generated_at="2026-11-01T00:00:00+00:00"))
        self.assertRule(report, "stale-export")

    def test_fresh_at_age_boundary(self):
        # Exactly 7 days old is not stale (strictly older fails).
        report = evaluate(export(generated_at="2026-12-13T12:00:00+00:00"))
        self.assertNoRule(report, "stale-export")

    def test_future_export(self):
        report = evaluate(export(generated_at="2026-12-25T00:00:00+00:00"))
        self.assertRule(report, "future-export")

    def test_future_within_tolerance(self):
        report = evaluate(export(generated_at="2026-12-20T12:30:00+00:00"))
        self.assertNoRule(report, "future-export")

    def test_missing_generated_at_is_input_error(self):
        data = export(); del data["generated_at"]
        with self.assertRaises(guard.InputError):
            evaluate(data)

    def test_naive_generated_at_is_input_error(self):
        with self.assertRaises(guard.InputError):
            evaluate(export(generated_at="2026-12-20T10:00:00"))

    def test_blank_vendor_id(self):
        self.assertRule(evaluate(export(vendors=[vendor(id="  ")])),
                        "schema-validation")

    def test_bad_contract_date(self):
        self.assertRule(evaluate(export(vendors=[vendor(contract_end_date="June 2027")])),
                        "schema-validation")


class TestAvailabilityAndCredit(GuardTest):
    def test_exactly_at_target_no_breach(self):
        p = period(downtime_minutes=43.2, excluded_minutes=0, exclusions=[],
                   incidents=[{"id": "i", "start": "2026-11-05T10:00:00+00:00",
                               "end": "2026-11-05T10:43:12+00:00",
                               "counted": True, "exclusion_reason": None}],
                   declared_availability_percent=99.9, declared_credit_cents=0,
                   claim=claim(status="not_filed", filed_at=None,
                               amount_cents=None, evidence_ref=None))
        report = evaluate(export(periods=[p]))
        self.assertFalse(report["periods"][0]["breach"])
        self.assertEqual(report["verdict"], "PASS")

    def test_just_below_target_breaches(self):
        p = period(downtime_minutes=44, excluded_minutes=0, exclusions=[],
                   incidents=[{"id": "i", "start": "2026-11-05T10:00:00+00:00",
                               "end": "2026-11-05T10:44:00+00:00",
                               "counted": True, "exclusion_reason": None}],
                   declared_availability_percent=None, declared_credit_cents=10000)
        report = evaluate(export(periods=[p]))
        self.assertTrue(report["periods"][0]["breach"])
        self.assertEqual(report["periods"][0]["credit_owed_cents"], 10000)

    def test_exactly_at_tier_threshold_does_not_trigger(self):
        # Availability exactly 99.0: below-99 tier (25%) must not trigger.
        p = period(downtime_minutes=432, excluded_minutes=0, exclusions=[],
                   incidents=[{"id": "i", "start": "2026-11-05T10:00:00+00:00",
                               "end": "2026-11-05T17:12:00+00:00",
                               "counted": True, "exclusion_reason": None}],
                   declared_availability_percent=99, declared_credit_cents=10000)
        report = evaluate(export(periods=[p]))
        self.assertEqual(report["periods"][0]["credit_owed_cents"], 10000)

    def test_just_below_tier_threshold_triggers(self):
        p = period(downtime_minutes=433, excluded_minutes=0, exclusions=[],
                   incidents=[{"id": "i", "start": "2026-11-05T10:00:00+00:00",
                               "end": "2026-11-05T17:13:00+00:00",
                               "counted": True, "exclusion_reason": None}],
                   declared_availability_percent=None, declared_credit_cents=25000,
                   claim=claim(amount_cents=25000))
        report = evaluate(export(periods=[p]))
        self.assertEqual(report["periods"][0]["credit_owed_cents"], 25000)

    def test_highest_applicable_tier_wins(self):
        report = evaluate(export())
        self.assertEqual(report["periods"][0]["credit_percent"], "10")

    def test_half_up_rounding(self):
        v = vendor(period_fee_cents=10005)  # 10% = 1000.5 -> 1001
        p = period(declared_credit_cents=1001, claim=claim(amount_cents=1001))
        report = evaluate(export(vendors=[v], periods=[p]))
        self.assertEqual(report["periods"][0]["credit_owed_cents"], 1001)
        self.assertEqual(report["verdict"], "PASS")

    def test_round_down_below_half(self):
        v = vendor(period_fee_cents=10004)  # 10% = 1000.4 -> 1000
        p = period(declared_credit_cents=1000, claim=claim(amount_cents=1000))
        report = evaluate(export(vendors=[v], periods=[p]))
        self.assertEqual(report["periods"][0]["credit_owed_cents"], 1000)

    def test_cap_applied(self):
        v = vendor(credit_tiers=[{"below_percent": 99.9, "credit_percent": 80}])
        p = period(declared_credit_cents=50000, claim=claim(amount_cents=50000))
        report = evaluate(export(vendors=[v], periods=[p]))
        self.assertEqual(report["periods"][0]["credit_owed_cents"], 50000)
        self.assertRule(report, "tier-exceeds-cap")

    def test_no_cap(self):
        v = vendor(credit_cap_percent=None,
                   credit_tiers=[{"below_percent": 99.9, "credit_percent": 80}])
        p = period(declared_credit_cents=80000, claim=claim(amount_cents=80000))
        report = evaluate(export(vendors=[v], periods=[p]))
        self.assertEqual(report["periods"][0]["credit_owed_cents"], 80000)
        self.assertNoRule(report, "tier-exceeds-cap")

    def test_tier_gap(self):
        v = vendor(credit_tiers=[{"below_percent": 99, "credit_percent": 25}])
        p = period(declared_credit_cents=0,
                   claim=claim(status="not_filed", filed_at=None,
                               amount_cents=None, evidence_ref=None))
        report = evaluate(export(vendors=[v], periods=[p]))
        self.assertRule(report, "tier-gap")
        self.assertEqual(report["periods"][0]["credit_owed_cents"], 0)

    def test_missing_tiers_warns_and_gaps(self):
        v = vendor(credit_tiers=[])
        p = period(declared_credit_cents=0,
                   claim=claim(status="not_filed", filed_at=None,
                               amount_cents=None, evidence_ref=None))
        report = evaluate(export(vendors=[v], periods=[p]))
        self.assertRule(report, "missing-credit-tiers")
        self.assertRule(report, "tier-gap")

    def test_tier_duplicate(self):
        v = vendor(credit_tiers=[{"below_percent": 99.9, "credit_percent": 10},
                                 {"below_percent": 99.9, "credit_percent": 10}])
        self.assertRule(evaluate(export(vendors=[v])), "tier-duplicate")

    def test_tier_nonmonotonic(self):
        v = vendor(credit_tiers=[{"below_percent": 99.9, "credit_percent": 25},
                                 {"below_percent": 99, "credit_percent": 10}])
        p = period(declared_credit_cents=25000, claim=claim(amount_cents=25000))
        self.assertRule(evaluate(export(vendors=[v], periods=[p])),
                        "tier-nonmonotonic")

    def test_tier_above_target_pays_without_breach(self):
        v = vendor(sla_target_percent=99.5,
                   credit_tiers=[{"below_percent": 99.9, "credit_percent": 10}])
        report = evaluate(export(vendors=[v]))
        self.assertRule(report, "tier-above-target")
        self.assertFalse(report["periods"][0]["breach"])
        self.assertEqual(report["periods"][0]["credit_owed_cents"], 10000)

    def test_tier_credit_over_100(self):
        v = vendor(credit_cap_percent=None,
                   credit_tiers=[{"below_percent": 99.9, "credit_percent": 120}])
        p = period(declared_credit_cents=120000, claim=claim(amount_cents=120000))
        report = evaluate(export(vendors=[v], periods=[p]))
        self.assertRule(report, "tier-credit-over-100")

    def test_total_minutes_mismatch(self):
        self.assertRule(evaluate(export(periods=[period(total_minutes=40000)])),
                        "total-minutes-mismatch")

    def test_total_minutes_within_tolerance(self):
        report = evaluate(export(periods=[period(total_minutes=43202)]))
        self.assertNoRule(report, "total-minutes-mismatch")

    def test_declared_availability_mismatch(self):
        p = period(declared_availability_percent=99.99)
        self.assertRule(evaluate(export(periods=[p])),
                        "declared-availability-mismatch")

    def test_declared_availability_tolerance_boundary(self):
        p = no_downtime_period(declared_availability_percent=99.99)
        self.assertNoRule(evaluate(export(periods=[p])),
                          "declared-availability-mismatch")
        p2 = no_downtime_period(declared_availability_percent=99.989)
        self.assertRule(evaluate(export(periods=[p2])),
                        "declared-availability-mismatch")

    def test_declared_credit_mismatch(self):
        p = period(declared_credit_cents=9999)
        report = evaluate(export(periods=[p]))
        self.assertRule(report, "declared-credit-mismatch")
        self.assertTrue(findings(report, "declared-credit-mismatch")[0]["integrity"])

    def test_declared_nulls_skipped_not_failed(self):
        p = period(declared_availability_percent=None, declared_credit_cents=None)
        report = evaluate(export(periods=[p]))
        self.assertEqual(report["verdict"], "PASS")
        skipped = {s["check"] for s in report["skipped"]}
        self.assertIn("declared-availability", skipped)
        self.assertIn("declared-credit", skipped)

    def test_summary_breach_count_mismatch(self):
        report = evaluate(export(declared_summary={"breach_period_count": 0}))
        self.assertRule(report, "declared-summary-mismatch")

    def test_summary_owed_mismatch(self):
        report = evaluate(export(declared_summary={
            "total_credit_owed_cents_by_currency": {"USD": 1}}))
        self.assertRule(report, "declared-summary-mismatch")

    def test_summary_omits_currency(self):
        report = evaluate(export(declared_summary={
            "total_credit_owed_cents_by_currency": {"EUR": 0}}))
        self.assertRule(report, "declared-summary-mismatch")

    def test_summary_unclaimed_mismatch(self):
        report = evaluate(export(declared_summary={
            "unclaimed_cents_by_currency": {"USD": 500}}))
        self.assertRule(report, "declared-summary-mismatch")

    def test_summary_correct_passes(self):
        report = evaluate(export(declared_summary={
            "breach_period_count": 1,
            "total_credit_owed_cents_by_currency": {"USD": 10000},
            "unclaimed_cents_by_currency": {"USD": 0}}))
        self.assertEqual(report["verdict"], "PASS")

    def test_multi_currency_never_mixed(self):
        v2 = vendor(id="vendor-b", currency="EUR", period_fee_cents=50000)
        p2 = period(id="2026-11-b", vendor_id="vendor-b",
                    declared_credit_cents=5000, claim=claim(amount_cents=5000))
        report = evaluate(export(vendors=[vendor(), v2], periods=[period(), p2]))
        buckets = {b["currency"]: b for b in report["metrics"]["per_currency"]}
        self.assertEqual(buckets["USD"]["credit_owed_cents"], 10000)
        self.assertEqual(buckets["EUR"]["credit_owed_cents"], 5000)
        self.assertEqual(report["verdict"], "PASS")


class TestExclusionsAndIncidents(GuardTest):
    def test_excluded_exceeds_downtime(self):
        p = period(excluded_minutes=300,
                   exclusions=[{"reason": "maintenance", "minutes": 300,
                                "evidence_ref": "e"}])
        self.assertRule(evaluate(export(periods=[p])), "excluded-exceeds-downtime")

    def test_downtime_exceeds_total(self):
        p = period(downtime_minutes=50000, incidents=[],
                   declared_availability_percent=None, declared_credit_cents=None)
        self.assertRule(evaluate(export(periods=[p])), "downtime-exceeds-total")

    def test_exclusion_sum_mismatch(self):
        p = period(exclusions=[{"reason": "maintenance", "minutes": 40,
                                "evidence_ref": "e"}])
        self.assertRule(evaluate(export(periods=[p])), "exclusion-sum-mismatch")

    def test_exclusion_reason_normalized_allowed(self):
        p = period(exclusions=[{"reason": "  Maintenance ", "minutes": 50,
                                "evidence_ref": "e"}])
        report = evaluate(export(periods=[p]))
        self.assertNoRule(report, "exclusion-reason-not-allowed")

    def test_exclusion_reason_not_allowed(self):
        p = period(exclusions=[{"reason": "marketing", "minutes": 50,
                                "evidence_ref": "e"}])
        self.assertRule(evaluate(export(periods=[p])),
                        "exclusion-reason-not-allowed")

    def test_material_exclusion_evidence_missing_fails(self):
        p = period(downtime_minutes=300, excluded_minutes=200,
                   exclusions=[{"reason": "maintenance", "minutes": 200,
                                "evidence_ref": None}],
                   incidents=[{"id": "i1", "start": "2026-11-05T10:00:00+00:00",
                               "end": "2026-11-05T11:40:00+00:00", "counted": True,
                               "exclusion_reason": None},
                              {"id": "i2", "start": "2026-11-06T10:00:00+00:00",
                               "end": "2026-11-06T13:20:00+00:00", "counted": False,
                               "exclusion_reason": "maintenance"}],
                   declared_availability_percent=None)
        report = evaluate(export(periods=[p]))
        f = findings(report, "exclusion-evidence-missing")[0]
        self.assertEqual(f["severity"], "fail")

    def test_small_exclusion_evidence_missing_warns(self):
        p = period(exclusions=[{"reason": "maintenance", "minutes": 50,
                                "evidence_ref": None}])
        report = evaluate(export(periods=[p]))
        f = findings(report, "exclusion-evidence-missing")[0]
        self.assertEqual(f["severity"], "warn")

    def test_split_exclusions_cannot_evade_materiality(self):
        p = period(downtime_minutes=400, excluded_minutes=300,
                   exclusions=[{"reason": "maintenance", "minutes": 50,
                                "evidence_ref": None}] * 6,
                   incidents=[], declared_availability_percent=None)
        report = evaluate(export(periods=[p]))
        severities = {f["severity"] for f in findings(report, "exclusion-evidence-missing")}
        self.assertIn("fail", severities)

    def test_exclusion_share_warn(self):
        p = period(downtime_minutes=200, excluded_minutes=120,
                   exclusions=[{"reason": "maintenance", "minutes": 120,
                                "evidence_ref": "e"}],
                   incidents=[], declared_availability_percent=None,
                   declared_credit_cents=None)
        report = evaluate(export(periods=[p]))
        f = findings(report, "exclusion-abuse")[0]
        self.assertEqual(f["severity"], "warn")

    def test_exclusion_share_fail(self):
        p = period(downtime_minutes=200, excluded_minutes=180,
                   exclusions=[{"reason": "maintenance", "minutes": 180,
                                "evidence_ref": "e"}],
                   incidents=[], declared_availability_percent=None,
                   declared_credit_cents=None)
        report = evaluate(export(periods=[p]))
        f = findings(report, "exclusion-abuse")[0]
        self.assertEqual(f["severity"], "fail")

    def test_exclusion_share_at_warn_boundary_ok(self):
        p = period(downtime_minutes=200, excluded_minutes=100,
                   exclusions=[{"reason": "maintenance", "minutes": 100,
                                "evidence_ref": "e"}],
                   incidents=[], declared_availability_percent=None,
                   declared_credit_cents=None)
        self.assertNoRule(evaluate(export(periods=[p])), "exclusion-abuse")

    def test_exclusion_share_at_fail_boundary_warns(self):
        p = period(downtime_minutes=200, excluded_minutes=160,
                   exclusions=[{"reason": "maintenance", "minutes": 160,
                                "evidence_ref": "e"}],
                   incidents=[], declared_availability_percent=None,
                   declared_credit_cents=None)
        report = evaluate(export(periods=[p]))
        self.assertEqual(findings(report, "exclusion-abuse")[0]["severity"], "warn")

    def test_incident_overlap_union_reconciles(self):
        # Two overlapping counted incidents: naive 200, union 150 = effective.
        inc = [{"id": "i1", "start": "2026-11-05T10:00:00+00:00",
                "end": "2026-11-05T11:40:00+00:00", "counted": True,
                "exclusion_reason": None},
               {"id": "i2", "start": "2026-11-05T10:50:00+00:00",
                "end": "2026-11-05T12:30:00+00:00", "counted": True,
                "exclusion_reason": None},
               {"id": "i3", "start": "2026-11-20T02:00:00+00:00",
                "end": "2026-11-20T02:50:00+00:00", "counted": False,
                "exclusion_reason": "maintenance"}]
        report = evaluate(export(periods=[period(incidents=inc)]))
        self.assertNoRule(report, "incident-union-mismatch")
        self.assertEqual(report["periods"][0]["incident_union_minutes"], "150")
        self.assertEqual(report["periods"][0]["incident_naive_minutes"], "200")
        self.assertEqual(report["verdict"], "PASS")

    def test_incident_union_mismatch(self):
        inc = [dict(period()["incidents"][0])]
        self.assertRule(evaluate(export(periods=[period(incidents=inc)])),
                        "incident-union-mismatch")

    def test_excluded_incident_union_mismatch(self):
        inc = period()["incidents"][:2] + [
            {"id": "i3", "start": "2026-11-20T02:00:00+00:00",
             "end": "2026-11-20T02:10:00+00:00", "counted": False,
             "exclusion_reason": "maintenance"}]
        self.assertRule(evaluate(export(periods=[period(incidents=inc)])),
                        "incident-union-mismatch")

    def test_counted_incident_with_reason(self):
        inc = [dict(period()["incidents"][0], exclusion_reason="maintenance")] + \
            period()["incidents"][1:]
        self.assertRule(evaluate(export(periods=[period(incidents=inc)])),
                        "incident-counted-excluded")

    def test_uncounted_incident_without_reason(self):
        inc = period()["incidents"][:2] + [
            dict(period()["incidents"][2], exclusion_reason=None)]
        self.assertRule(evaluate(export(periods=[period(incidents=inc)])),
                        "incident-uncounted-unexplained")

    def test_incident_outside_period(self):
        inc = [dict(period()["incidents"][0],
                    start="2026-10-31T23:00:00+00:00",
                    end="2026-11-01T00:40:00+00:00")] + period()["incidents"][1:]
        self.assertRule(evaluate(export(periods=[period(incidents=inc)])),
                        "incident-outside-period")

    def test_incident_invalid_interval(self):
        inc = [dict(period()["incidents"][0],
                    end="2026-11-05T10:00:00+00:00")] + period()["incidents"][1:]
        self.assertRule(evaluate(export(periods=[period(incidents=inc)])),
                        "incident-invalid-interval")

    def test_missing_incident_evidence(self):
        report = evaluate(export(periods=[period(incidents=[])]))
        self.assertRule(report, "missing-incident-evidence")
        self.assertIn("incident-reconciliation",
                      {s["check"] for s in report["skipped"]})

    def test_no_downtime_no_incidents_ok(self):
        report = evaluate(export(periods=[no_downtime_period()]))
        self.assertEqual(report["verdict"], "PASS")

    def test_incident_exclusion_reason_not_allowed(self):
        inc = period()["incidents"][:2] + [
            dict(period()["incidents"][2], exclusion_reason="marketing")]
        self.assertRule(evaluate(export(periods=[period(incidents=inc)])),
                        "exclusion-reason-not-allowed")

    def test_duplicate_allowed_reason(self):
        v = vendor(allowed_exclusion_reasons=["maintenance", " Maintenance"])
        self.assertRule(evaluate(export(vendors=[v])),
                        "duplicate-exclusion-reason")

    def test_measurement_window_mismatch(self):
        v = vendor(measurement_window_days=7)
        self.assertRule(evaluate(export(vendors=[v])),
                        "measurement-window-mismatch")

    def test_overlapping_periods(self):
        p2 = period(id="2026-11-b", start="2026-11-15T00:00:00+00:00",
                    end="2026-12-15T00:00:00+00:00")
        self.assertRule(evaluate(export(periods=[period(), p2])),
                        "overlapping-periods")

    def test_adjacent_periods_ok(self):
        p2 = period(id="2026-12-a", start="2026-12-01T00:00:00+00:00",
                    end="2026-12-31T00:00:00+00:00",
                    incidents=[{"id": "x", "start": "2026-12-05T10:00:00+00:00",
                                "end": "2026-12-05T12:30:00+00:00",
                                "counted": True, "exclusion_reason": None},
                               {"id": "y", "start": "2026-12-06T10:00:00+00:00",
                                "end": "2026-12-06T10:50:00+00:00",
                                "counted": False,
                                "exclusion_reason": "maintenance"}],
                    claim=claim(filed_at="2027-01-05T09:00:00+00:00"))
        report = evaluate(export(periods=[period(), p2]),
                          now=datetime(2027, 1, 10, tzinfo=timezone.utc))
        self.assertNoRule(report, "overlapping-periods")


def unclaimed_period(**over):
    return period(claim=claim(status="not_filed", filed_at=None,
                              amount_cents=None, evidence_ref=None), **over)


class TestClaims(GuardTest):
    def test_unclaimed_warn_window(self):
        # Deadline Dec 31; Dec 20 is 11 days out -> warn.
        report = evaluate(export(periods=[unclaimed_period()]))
        f = findings(report, "claim-deadline-soon")[0]
        self.assertEqual(f["severity"], "warn")
        self.assertEqual(f["cents_at_risk"], 10000)
        self.assertEqual(f["deadline"], "2026-12-31")

    def test_unclaimed_urgent_window_fails(self):
        report = evaluate(export(periods=[unclaimed_period()]),
                          now=datetime(2026, 12, 29, tzinfo=timezone.utc))
        self.assertEqual(findings(report, "claim-deadline-soon")[0]["severity"],
                         "fail")

    def test_unclaimed_on_deadline_day_not_lost(self):
        report = evaluate(export(periods=[unclaimed_period()]),
                          now=datetime(2026, 12, 31, tzinfo=timezone.utc))
        self.assertNoRule(report, "lost-credit")
        self.assertRule(report, "claim-deadline-soon")

    def test_unclaimed_after_deadline_lost(self):
        report = evaluate(export(periods=[unclaimed_period()]),
                          now=datetime(2027, 1, 1, tzinfo=timezone.utc))
        self.assertRule(report, "lost-credit")
        bucket = report["metrics"]["per_currency"][0]
        self.assertEqual(bucket["lost_cents"], 10000)
        self.assertEqual(bucket["unclaimed_cents"], 10000)

    def test_unclaimed_far_from_deadline_quiet(self):
        report = evaluate(export(periods=[unclaimed_period()],
                                 generated_at="2026-12-04T10:00:00+00:00"),
                          now=datetime(2026, 12, 5, tzinfo=timezone.utc))
        self.assertNoRule(report, "claim-deadline-soon")
        self.assertEqual(report["verdict"], "PASS")

    def test_claim_owner_missing(self):
        report = evaluate(export(vendors=[vendor(owner=None)],
                                 periods=[unclaimed_period()]))
        self.assertRule(report, "claim-owner-missing")

    def test_vendor_owner_missing_warns(self):
        report = evaluate(export(vendors=[vendor(owner=None)]))
        self.assertRule(report, "vendor-owner-missing")
        self.assertNoRule(report, "claim-owner-missing")

    def test_late_claim(self):
        p = period(claim=claim(filed_at="2027-01-05T09:00:00+00:00"))
        report = evaluate(export(periods=[p]),
                          now=datetime(2027, 1, 10, tzinfo=timezone.utc))
        self.assertRule(report, "late-claim")

    def test_filed_exactly_at_deadline_on_time(self):
        p = period(claim=claim(filed_at="2026-12-31T00:00:00+00:00"))
        report = evaluate(export(periods=[p]),
                          now=datetime(2027, 1, 2, tzinfo=timezone.utc))
        self.assertNoRule(report, "late-claim")

    def test_under_claimed(self):
        p = period(claim=claim(status="filed", amount_cents=4000))
        report = evaluate(export(periods=[p]))
        f = findings(report, "under-claimed")[0]
        self.assertEqual(f["cents_at_risk"], 6000)

    def test_under_approved(self):
        p = period(claim=claim(status="approved", amount_cents=4000))
        self.assertRule(evaluate(export(periods=[p])), "under-claimed")

    def test_short_credit(self):
        p = period(claim=claim(amount_cents=9000))
        report = evaluate(export(periods=[p]))
        self.assertRule(report, "short-credit")
        self.assertEqual(report["metrics"]["per_currency"][0]["lost_cents"], 1000)

    def test_over_credit(self):
        p = period(claim=claim(amount_cents=11000))
        self.assertRule(evaluate(export(periods=[p])), "over-credit")

    def test_stale_claim(self):
        p = period(claim=claim(status="filed"))
        report = evaluate(export(periods=[p]),
                          now=datetime(2027, 1, 6, 9, tzinfo=timezone.utc))
        self.assertRule(report, "stale-claim")

    def test_stale_claim_boundary(self):
        p = period(claim=claim(status="filed"))
        report = evaluate(export(periods=[p]),
                          now=datetime(2027, 1, 4, 9, tzinfo=timezone.utc))
        self.assertNoRule(report, "stale-claim")

    def test_approved_uncredited_warn(self):
        p = period(claim=claim(status="approved"))
        report = evaluate(export(periods=[p]),
                          now=datetime(2026, 12, 25, 9, tzinfo=timezone.utc))
        f = findings(report, "approved-uncredited")[0]
        self.assertEqual(f["severity"], "warn")

    def test_approved_uncredited_fail(self):
        p = period(claim=claim(status="approved"))
        report = evaluate(export(periods=[p]),
                          now=datetime(2027, 2, 1, tzinfo=timezone.utc))
        f = findings(report, "approved-uncredited")[0]
        self.assertEqual(f["severity"], "fail")
        self.assertEqual(report["metrics"]["per_currency"][0]
                         ["approved_uncredited_cents"], 10000)

    def test_denied_without_reason(self):
        p = period(claim=claim(status="denied", amount_cents=None))
        self.assertRule(evaluate(export(periods=[p])), "denied-without-reason")

    def test_denied_with_reason_warns_and_loses(self):
        p = period(claim=claim(status="denied", amount_cents=None,
                               denial_reason="maintenance window applied"))
        report = evaluate(export(periods=[p]))
        self.assertRule(report, "claim-denied")
        self.assertEqual(report["metrics"]["per_currency"][0]["lost_cents"], 10000)

    def test_claim_without_credit(self):
        p = no_downtime_period(claim=claim(amount_cents=500))
        self.assertRule(evaluate(export(periods=[p])), "claim-without-credit")

    def test_claim_filed_before_period_end(self):
        p = period(claim=claim(filed_at="2026-11-15T09:00:00+00:00"))
        self.assertRule(evaluate(export(periods=[p])),
                        "claim-timestamp-invalid")

    def test_claim_filed_in_future(self):
        p = period(claim=claim(filed_at="2026-12-25T09:00:00+00:00"))
        self.assertRule(evaluate(export(periods=[p])),
                        "claim-timestamp-invalid")

    def test_claim_missing_filed_at(self):
        p = period(claim=claim(status="filed", filed_at=None))
        self.assertRule(evaluate(export(periods=[p])),
                        "claim-timestamp-invalid")

    def test_claim_amount_missing(self):
        p = period(claim=claim(status="filed", amount_cents=None))
        self.assertRule(evaluate(export(periods=[p])), "claim-amount-missing")

    def test_claim_evidence_missing(self):
        p = period(claim=claim(status="filed", evidence_ref=None))
        self.assertRule(evaluate(export(periods=[p])), "claim-evidence-missing")

    def test_not_filed_with_amount_inconsistent(self):
        p = period(claim=claim(status="not_filed", filed_at=None))
        self.assertRule(evaluate(export(periods=[p])),
                        "claim-state-inconsistent")

    def test_denial_reason_on_credited_inconsistent(self):
        p = period(claim=claim(denial_reason="nope"))
        self.assertRule(evaluate(export(periods=[p])),
                        "claim-state-inconsistent")

    def test_recovery_rate_partial(self):
        p = period(claim=claim(amount_cents=5000))
        report = evaluate(export(periods=[p]))
        rec = report["metrics"]["claim_recovery_by_currency"]["USD"]
        self.assertEqual(rec["percent"], "50.00")


def breach_period(pid, start, end, claim_obj=None, incident_day="05"):
    month = start[:7]
    return period(
        id=pid, start=start, end=end,
        incidents=[
            {"id": f"{pid}-i1", "start": f"{month}-{incident_day}T10:00:00+00:00",
             "end": f"{month}-{incident_day}T11:40:00+00:00", "counted": True,
             "exclusion_reason": None},
            {"id": f"{pid}-i2", "start": f"{month}-12T10:00:00+00:00",
             "end": f"{month}-12T10:50:00+00:00", "counted": True,
             "exclusion_reason": None},
            {"id": f"{pid}-i3", "start": f"{month}-20T02:00:00+00:00",
             "end": f"{month}-20T02:50:00+00:00", "counted": False,
             "exclusion_reason": "maintenance"}],
        claim=claim_obj or claim(filed_at=end[:8] + "05T09:00:00+00:00"))


class TestChronicRenewalConcentration(GuardTest):
    def three_breaches(self, last_claim=None):
        return [
            breach_period("2026-09-a", "2026-09-01T00:00:00+00:00",
                          "2026-10-01T00:00:00+00:00"),
            breach_period("2026-10-a", "2026-10-01T00:00:00+00:00",
                          "2026-11-01T00:00:00+00:00"),
            breach_period("2026-11-a", "2026-11-01T00:00:00+00:00",
                          "2026-12-01T00:00:00+00:00", claim_obj=last_claim),
        ]

    def test_chronic_breach_warns_when_credited(self):
        # Oct period is 31 days: total_minutes must match.
        periods = self.three_breaches()
        periods[1]["total_minutes"] = 44640
        periods[1]["declared_availability_percent"] = None
        report = evaluate(export(periods=periods))
        f = findings(report, "chronic-breach")[0]
        self.assertEqual(f["severity"], "warn")
        self.assertIn("termination-right", f["message"])

    def test_chronic_breach_fails_when_unclaimed(self):
        periods = self.three_breaches(
            last_claim=claim(status="not_filed", filed_at=None,
                             amount_cents=None, evidence_ref=None))
        periods[1]["total_minutes"] = 44640
        periods[1]["declared_availability_percent"] = None
        report = evaluate(export(periods=periods))
        self.assertEqual(findings(report, "chronic-breach")[0]["severity"], "fail")

    def test_single_breach_not_chronic(self):
        self.assertNoRule(evaluate(export()), "chronic-breach")

    def test_no_chronic_terms_skipped(self):
        report = evaluate(export(vendors=[vendor(chronic_breach=None)]))
        self.assertIn("chronic-breach", {s["check"] for s in report["skipped"]})

    def test_renewal_notice_risk(self):
        periods = self.three_breaches()
        periods[1]["total_minutes"] = 44640
        periods[1]["declared_availability_percent"] = None
        v = vendor(contract_end_date="2026-12-31", renewal_notice_days=30)
        report = evaluate(export(vendors=[v], periods=periods))
        self.assertRule(report, "renewal-notice-risk")
        f = findings(report, "renewal-notice-risk")[0]
        self.assertEqual(f["deadline"], "2026-12-01")

    def test_renewal_no_risk_without_breaches(self):
        v = vendor(contract_end_date="2026-12-31", renewal_notice_days=30)
        report = evaluate(export(vendors=[v],
                                 periods=[no_downtime_period()]))
        self.assertNoRule(report, "renewal-notice-risk")

    def test_renewal_notice_unknown(self):
        v = vendor(renewal_notice_days=None)
        self.assertRule(evaluate(export(vendors=[v])),
                        "renewal-notice-unknown")

    def test_period_after_contract_end(self):
        v = vendor(contract_end_date="2026-10-31", auto_renew=False,
                   renewal_notice_days=None)
        self.assertRule(evaluate(export(vendors=[v])),
                        "period-after-contract-end")

    def test_concentration_warns(self):
        v2 = vendor(id="vendor-b", period_fee_cents=10000)
        p2 = no_downtime_period(id="2026-11-b", vendor_id="vendor-b")
        p1 = no_downtime_period()
        report = evaluate(export(vendors=[vendor(period_fee_cents=90000), v2],
                                 periods=[p1, p2]))
        self.assertRule(report, "vendor-concentration")

    def test_concentration_balanced_ok(self):
        v2 = vendor(id="vendor-b")
        p2 = no_downtime_period(id="2026-11-b", vendor_id="vendor-b")
        report = evaluate(export(vendors=[vendor(), v2],
                                 periods=[no_downtime_period(), p2]))
        self.assertNoRule(report, "vendor-concentration")

    def test_concentration_single_vendor_skipped(self):
        report = evaluate(export())
        self.assertIn("vendor-concentration",
                      {s["check"] for s in report["skipped"]})
        self.assertNoRule(report, "vendor-concentration")


class TestPolicy(GuardTest):
    def test_embedded_unknown_policy_field(self):
        report = evaluate(export(policy={"bogus": 1}))
        self.assertRule(report, "unknown-policy-field")

    def test_policy_weakening_cap_clamped(self):
        report = evaluate(export(policy={"max_export_age_days": 999}))
        self.assertRule(report, "policy-weakening")
        self.assertEqual(report["policy"]["effective"]["max_export_age_days"], "30")

    def test_policy_weakening_floor_clamped(self):
        report = evaluate(export(policy={"claim_warn_days": 1}))
        self.assertRule(report, "policy-weakening")
        self.assertEqual(report["policy"]["effective"]["claim_warn_days"], "3")

    def test_stricter_policy_accepted(self):
        report = evaluate(export(policy={"max_export_age_days": 1,
                                         "claim_warn_days": 30}))
        self.assertNoRule(report, "policy-weakening")

    def test_external_policy_wins(self):
        report = evaluate(export(policy={"claim_warn_days": 30}),
                          policy={"claim_warn_days": Decimal(5)})
        self.assertEqual(report["policy"]["effective"]["claim_warn_days"], "5")

    def test_external_policy_weakening_clamped(self):
        report = evaluate(export(), policy={"stale_claim_days": Decimal(999)})
        self.assertRule(report, "policy-weakening")
        self.assertEqual(report["policy"]["effective"]["stale_claim_days"], "90")

    def test_cross_field_urgent_clamped(self):
        report = evaluate(export(policy={"claim_warn_days": 5,
                                         "claim_urgent_days": 10}))
        self.assertRule(report, "policy-weakening")
        self.assertEqual(report["policy"]["effective"]["claim_urgent_days"], "5")

    def test_cross_field_exclusion_share_clamped(self):
        report = evaluate(export(policy={"exclusion_share_warn_percent": 90,
                                         "exclusion_share_fail_percent": 80}))
        self.assertRule(report, "policy-weakening")

    def test_embedded_policy_wrong_type(self):
        report = evaluate(export(policy={"claim_warn_days": "soon"}))
        self.assertRule(report, "schema-validation")

    def test_policy_attempted_recorded(self):
        report = evaluate(export(policy={"max_export_age_days": 999}))
        self.assertEqual(report["policy"]["attempted"]["max_export_age_days"], "999")

    def test_stale_uses_clamped_policy(self):
        # Age 40 days: stale even though export tried to allow 999.
        report = evaluate(export(generated_at="2026-11-10T12:00:00+00:00",
                                 policy={"max_export_age_days": 999}))
        self.assertRule(report, "stale-export")


# Every capped/floored policy field rejects weakening past its hard bound.
for _field, _bad in [
        ("future_tolerance_hours", 100), ("total_minutes_tolerance", 600),
        ("incident_union_tolerance_minutes", 600),
        ("declared_availability_tolerance_percent", 5),
        ("exclusion_share_warn_percent", 99),
        ("exclusion_share_fail_percent", 99),
        ("material_exclusion_minutes", 999999),
        ("stale_claim_days", 999), ("approved_uncredited_warn_days", 999),
        ("approved_uncredited_fail_days", 999),
        ("vendor_concentration_warn_percent", 99),
        ("waiver_max_days", 9999)]:
    def _make(field=_field, bad=_bad):
        def test(self):
            report = evaluate(export(policy={field: bad}))
            self.assertRule(report, "policy-weakening")
        return test
    setattr(TestPolicy, f"test_weakening_{_field}", _make())
for _field, _bad in [("claim_urgent_days", 0), ("renewal_buffer_days", -1)]:
    def _make(field=_field, bad=_bad):
        def test(self):
            report = evaluate(export(policy={field: bad}))
            self.assertRule(report, "policy-weakening")
        return test
    setattr(TestPolicy, f"test_weakening_floor_{_field}", _make())


def waiver(**over):
    w = {"rule": "missing-incident-evidence", "vendor_id": "vendor-a",
         "period_id": "2026-11-a", "approver": "Priya Nair",
         "requested_by": "Sam Lee",
         "reason": "incident export outage documented in ticket 441",
         "expires_at": "2027-03-01T00:00:00+00:00",
         "approved_at": "2026-12-15T00:00:00+00:00"}
    w.update(over)
    return w


def warn_export(**top):
    return export(periods=[period(incidents=[])], **top)


class TestWaivers(GuardTest):
    def test_valid_waiver_pass_with_waivers(self):
        report = evaluate(warn_export(waivers=[waiver()]))
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")
        self.assertTrue(findings(report, "missing-incident-evidence")[0]["waived"])

    def test_waiver_scoped_to_other_vendor_unused(self):
        report = evaluate(warn_export(waivers=[waiver(vendor_id="vendor-a",
                                                      period_id=None,
                                                      rule="exclusion-abuse")]))
        self.assertRule(report, "unused-waiver")
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_waiver_global_scope(self):
        report = evaluate(warn_export(waivers=[waiver(vendor_id=None,
                                                      period_id=None)]))
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")

    def test_expired_waiver_invalid(self):
        report = evaluate(warn_export(waivers=[
            waiver(expires_at="2026-12-01T00:00:00+00:00",
                   approved_at="2026-11-01T00:00:00+00:00")]))
        self.assertRule(report, "invalid-waiver")

    def test_self_approved_invalid(self):
        report = evaluate(warn_export(waivers=[waiver(approver="Sam Lee")]))
        self.assertRule(report, "invalid-waiver")

    def test_self_approved_initial_invalid(self):
        report = evaluate(warn_export(waivers=[waiver(approver="S. Lee")]))
        self.assertRule(report, "invalid-waiver")

    def test_self_approved_casefold_invalid(self):
        report = evaluate(warn_export(waivers=[waiver(approver="SAM  LEE")]))
        self.assertRule(report, "invalid-waiver")

    def test_distinct_people_same_initial_ok(self):
        report = evaluate(warn_export(waivers=[
            waiver(approver="Sofia Lee", requested_by="Sam Lee")]))
        self.assertNoRule(report, "invalid-waiver")

    def test_filler_reason_invalid(self):
        report = evaluate(warn_export(waivers=[waiver(reason="ok")]))
        self.assertRule(report, "invalid-waiver")

    def test_generic_reason_invalid(self):
        report = evaluate(warn_export(waivers=[
            waiver(reason="business reason")]))
        self.assertRule(report, "invalid-waiver")

    def test_unknown_rule_waiver_invalid(self):
        report = evaluate(warn_export(waivers=[waiver(rule="no-such-rule")]))
        self.assertRule(report, "invalid-waiver")

    def test_dangling_vendor_waiver_invalid(self):
        report = evaluate(warn_export(waivers=[waiver(vendor_id="ghost")]))
        self.assertRule(report, "invalid-waiver")

    def test_dangling_period_waiver_invalid(self):
        report = evaluate(warn_export(waivers=[waiver(period_id="ghost")]))
        self.assertRule(report, "invalid-waiver")

    def test_overlong_waiver_invalid(self):
        report = evaluate(warn_export(waivers=[
            waiver(expires_at="2028-01-01T00:00:00+00:00")]))
        self.assertRule(report, "invalid-waiver")

    def test_approved_in_future_invalid(self):
        report = evaluate(warn_export(waivers=[
            waiver(approved_at="2026-12-25T00:00:00+00:00")]))
        self.assertRule(report, "invalid-waiver")

    def test_integrity_waiver_attempt(self):
        p = period(declared_credit_cents=1)
        report = evaluate(export(periods=[p], waivers=[
            waiver(rule="declared-credit-mismatch")]))
        self.assertRule(report, "waiver-integrity-attempt")
        self.assertFalse(findings(report, "declared-credit-mismatch")[0]["waived"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_unknown_waiver_field(self):
        w = waiver(); w["surprise"] = 1
        report = evaluate(warn_export(waivers=[w]))
        self.assertRule(report, "schema-validation")

    def test_persons_match_units(self):
        self.assertTrue(guard.persons_match("José Ruiz", "Jose Ruiz"))
        self.assertTrue(guard.persons_match("E. Blair", "Emma Blair"))
        self.assertFalse(guard.persons_match("Emma Blair", "Ethan Blair"))
        self.assertFalse(guard.persons_match("Priya Nair", "Sam Lee"))


class TestMaskedAndFingerprint(GuardTest):
    def masked_report(self, data):
        parsed = json.loads(json.dumps(data), parse_float=Decimal)
        evaluator = guard.Evaluator(parsed, None, NOW, masked=True)
        report = evaluator.run()
        return guard.mask_report(report, evaluator.sensitive)

    def test_masked_hides_ids_and_names(self):
        report = self.masked_report(export(periods=[period(incidents=[])]))
        text = json.dumps(report)
        for secret in ("vendor-a", "Acme Cloud", "2026-11-a", "ops-lead",
                       "maint-42", "credit-note-7"):
            self.assertNotIn(secret, text)
        self.assertIn("redacted-", text)

    def test_masked_keeps_rules_amounts_currency(self):
        report = self.masked_report(export(periods=[period(incidents=[])]))
        text = json.dumps(report)
        self.assertIn("missing-incident-evidence", text)
        self.assertIn("USD", text)
        self.assertIn("10000", text)

    def test_masked_dotted_id(self):
        v = vendor(id="acme.cloud.hosting")
        p = period(vendor_id="acme.cloud.hosting", incidents=[])
        report = self.masked_report(export(vendors=[v], periods=[p]))
        self.assertNotIn("acme.cloud.hosting", json.dumps(report))
        self.assertNotIn("acme.cloud", json.dumps(report))

    def test_masked_id_equal_structural_word(self):
        v = vendor(id="findings")
        p = period(vendor_id="findings", incidents=[])
        report = self.masked_report(export(vendors=[v], periods=[p]))
        self.assertIn("findings", report)  # structural key intact
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")
        for f in report["findings"]:
            self.assertNotEqual(f["vendor_id"], "findings")

    def test_masked_unknown_field_name(self):
        report = self.masked_report(export(secret_field_xyz=1))
        self.assertNotIn("secret_field_xyz", json.dumps(report))

    def test_masked_waiver_people_and_reason(self):
        report = self.masked_report(warn_export(waivers=[waiver()]))
        text = json.dumps(report)
        for secret in ("Priya Nair", "Sam Lee", "ticket 441"):
            self.assertNotIn(secret, text)

    def test_masked_repr_escaped_form(self):
        report = {"verdict": "FAIL", "findings": [
            {"rule": "x", "message": "reason 'a\\'b\\\\c' leaked"}]}
        masked = guard.mask_report(report, ["a'b\\c"])
        self.assertNotIn("a'b", json.dumps(masked))
        self.assertNotIn("b\\\\c", json.dumps(masked))

    def test_masked_unicode_escaped_form(self):
        name = "café-owner"
        report = {"verdict": "FAIL", "findings": [
            {"rule": "x", "message": "owner caf\\u00e9-owner leaked"}]}
        masked = guard.mask_report(report, [name])
        self.assertNotIn("caf\\u00e9-owner", json.dumps(masked))

    def test_fingerprint_order_insensitive(self):
        v2 = vendor(id="vendor-b", currency="EUR")
        p2 = period(id="2026-11-b", vendor_id="vendor-b")
        a = export(vendors=[vendor(), v2], periods=[period(), p2])
        b = export(vendors=[v2, vendor()], periods=[p2, period()])
        fa = guard.compute_fingerprint(json.loads(json.dumps(a), parse_float=Decimal), None)
        fb = guard.compute_fingerprint(json.loads(json.dumps(b), parse_float=Decimal), None)
        self.assertEqual(fa, fb)

    def test_fingerprint_tier_order_insensitive(self):
        v = vendor()
        v2 = vendor(credit_tiers=list(reversed(vendor()["credit_tiers"])))
        fa = guard.compute_fingerprint(
            json.loads(json.dumps(export(vendors=[v])), parse_float=Decimal), None)
        fb = guard.compute_fingerprint(
            json.loads(json.dumps(export(vendors=[v2])), parse_float=Decimal), None)
        self.assertEqual(fa, fb)

    def test_fingerprint_ignores_generated_at(self):
        a = export()
        b = export(generated_at="2026-01-01T00:00:00+00:00")
        fa = guard.compute_fingerprint(json.loads(json.dumps(a), parse_float=Decimal), None)
        fb = guard.compute_fingerprint(json.loads(json.dumps(b), parse_float=Decimal), None)
        self.assertEqual(fa, fb)

    def test_fingerprint_content_sensitive(self):
        a = export()
        b = export(vendors=[vendor(period_fee_cents=100001)])
        fa = guard.compute_fingerprint(json.loads(json.dumps(a), parse_float=Decimal), None)
        fb = guard.compute_fingerprint(json.loads(json.dumps(b), parse_float=Decimal), None)
        self.assertNotEqual(fa, fb)

    def test_fingerprint_policy_sensitive(self):
        a = json.loads(json.dumps(export()), parse_float=Decimal)
        fa = guard.compute_fingerprint(a, None)
        fb = guard.compute_fingerprint(
            json.loads(json.dumps(export()), parse_float=Decimal),
            {"claim_warn_days": Decimal(5)})
        self.assertNotEqual(fa, fb)

    def test_fingerprint_attempted_policy_bound(self):
        # Two different weakening attempts clamp to the same effective value
        # but must not collide.
        a = json.loads(json.dumps(export(policy={"max_export_age_days": 999})),
                       parse_float=Decimal)
        b = json.loads(json.dumps(export(policy={"max_export_age_days": 500})),
                       parse_float=Decimal)
        self.assertNotEqual(guard.compute_fingerprint(a, None),
                            guard.compute_fingerprint(b, None))

    def test_fingerprint_int_float_distinguished(self):
        a = json.loads('{"policy": {"claim_warn_days": 14}}', parse_float=Decimal)
        b = json.loads('{"policy": {"claim_warn_days": 14.0}}', parse_float=Decimal)
        self.assertNotEqual(guard.compute_fingerprint(a, None),
                            guard.compute_fingerprint(b, None))

    def test_masked_fingerprint_salted(self):
        a = json.loads(json.dumps(export()), parse_float=Decimal)
        plain = guard.compute_fingerprint(a, None)
        m1 = guard.compute_fingerprint(
            json.loads(json.dumps(export()), parse_float=Decimal), None, masked=True)
        m2 = guard.compute_fingerprint(
            json.loads(json.dumps(export()), parse_float=Decimal), None, masked=True)
        self.assertNotEqual(m1, plain)
        self.assertNotEqual(m1, m2)


class TestCLIAndHostile(GuardTest):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args],
                              capture_output=True, text=True, timeout=60)

    def write_tmp(self, content, binary=False):
        tmp = tempfile.NamedTemporaryFile(
            "wb" if binary else "w", suffix=".json", delete=False)
        tmp.write(content)
        tmp.close()
        self.addCleanup(Path(tmp.name).unlink, missing_ok=True)
        return tmp.name

    def healthy_path(self):
        return self.write_tmp(json.dumps(export()))

    def test_cli_healthy_exit_0(self):
        result = self.run_cli("check", str(ROOT / "examples" / "healthy.json"),
                              "--now", "2026-12-20T12:00:00+00:00")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PASS", result.stdout)

    def test_cli_breaking_exit_1(self):
        result = self.run_cli("check", str(ROOT / "examples" / "breaking.json"),
                              "--now", "2026-12-20T12:00:00+00:00")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL", result.stdout)

    def test_cli_json_format(self):
        result = self.run_cli("check", self.healthy_path(),
                              "--now", "2026-12-20T12:00:00+00:00",
                              "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        parsed = json.loads(result.stdout)
        self.assertEqual(parsed["verdict"], "PASS")
        self.assertIn("fingerprint", parsed)

    def test_cli_md_format(self):
        result = self.run_cli("check", self.healthy_path(),
                              "--now", "2026-12-20T12:00:00+00:00",
                              "--format", "md")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Money at risk", result.stdout)

    def test_cli_masked(self):
        result = self.run_cli("check", str(ROOT / "examples" / "breaking.json"),
                              "--now", "2026-12-20T12:00:00+00:00", "--masked")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("vendor-x", result.stdout)
        self.assertNotIn("Xyzzy", result.stdout)

    def test_cli_fingerprint(self):
        result = self.run_cli("fingerprint", self.healthy_path())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout.strip(), r"^[0-9a-f]{64}$")

    def test_cli_explain_known(self):
        result = self.run_cli("explain", "lost-credit")
        self.assertEqual(result.returncode, 0)
        self.assertIn("lost-credit", result.stdout)

    def test_cli_explain_unknown_exit_2(self):
        result = self.run_cli("explain", "no-such-rule")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)

    def test_cli_missing_file_exit_2(self):
        result = self.run_cli("check", "/nonexistent/export.json")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)

    def test_cli_naive_now_exit_2(self):
        result = self.run_cli("check", self.healthy_path(),
                              "--now", "2026-12-20T12:00:00")
        self.assertEqual(result.returncode, 2)

    def test_cli_unknown_policy_field_exit_2_no_echo(self):
        policy = self.write_tmp(json.dumps({"secret_knob": 1}))
        result = self.run_cli("check", self.healthy_path(),
                              "--policy", policy, "--masked")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("secret_knob", result.stderr)

    def test_cli_policy_file_applies(self):
        policy = self.write_tmp(json.dumps({"claim_warn_days": 5}))
        result = self.run_cli("check", self.healthy_path(),
                              "--policy", policy,
                              "--now", "2026-12-20T12:00:00+00:00",
                              "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        parsed = json.loads(result.stdout)
        self.assertEqual(parsed["policy"]["effective"]["claim_warn_days"], "5")

    def assert_hostile_exit_2(self, content, binary=False):
        path = self.write_tmp(content, binary=binary)
        result = self.run_cli("check", path,
                              "--now", "2026-12-20T12:00:00+00:00")
        self.assertEqual(result.returncode, 2,
                         f"{result.stdout} {result.stderr}")
        self.assertNotIn("Traceback", result.stderr)

    def test_hostile_duplicate_keys(self):
        self.assert_hostile_exit_2('{"generated_at": "x", "generated_at": "y"}')

    def test_hostile_nan(self):
        self.assert_hostile_exit_2('{"generated_at": NaN}')

    def test_hostile_infinity(self):
        self.assert_hostile_exit_2('{"generated_at": Infinity}')

    def test_hostile_1e999(self):
        self.assert_hostile_exit_2('{"generated_at": 1e999}')

    def test_hostile_lone_surrogate(self):
        self.assert_hostile_exit_2('{"generated_at": "\\ud800"}')

    def test_hostile_invalid_utf8(self):
        self.assert_hostile_exit_2(b'{"generated_at": "\xff"}', binary=True)

    def test_hostile_deep_nesting(self):
        self.assert_hostile_exit_2("[" * 150 + "]" * 150)

    def test_hostile_huge_int(self):
        self.assert_hostile_exit_2('{"generated_at": ' + "9" * 5000 + "}")

    def test_hostile_oversize(self):
        self.assert_hostile_exit_2('{"pad": "' + "x" * (5 * 1024 * 1024) + '"}')

    def test_hostile_invalid_json(self):
        self.assert_hostile_exit_2("{not json")

    def test_hostile_top_level_list(self):
        self.assert_hostile_exit_2("[]")

    def test_cents_cap_exit_2(self):
        data = export(vendors=[vendor(period_fee_cents=10 ** 16)])
        path = self.write_tmp(json.dumps(data))
        result = self.run_cli("check", path,
                              "--now", "2026-12-20T12:00:00+00:00")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)

    def test_minutes_cap_exit_2(self):
        data = export(periods=[period(downtime_minutes=10 ** 9)])
        path = self.write_tmp(json.dumps(data))
        result = self.run_cli("check", path,
                              "--now", "2026-12-20T12:00:00+00:00")
        self.assertEqual(result.returncode, 2)

    def test_bool_cents_is_fail_not_crash(self):
        data = export(vendors=[vendor(period_fee_cents=True)])
        path = self.write_tmp(json.dumps(data))
        result = self.run_cli("check", path,
                              "--now", "2026-12-20T12:00:00+00:00")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)


class TestExtremeDates(GuardTest):
    """Review round 1, finding 1: no traceback on schema-valid extremes."""

    def test_format_ordinal_date_matches_fromordinal(self):
        from datetime import date
        for ordinal in list(range(1, 3652060, 9973)) + [1, 3652059]:
            self.assertEqual(guard.format_ordinal_date(ordinal),
                             date.fromordinal(ordinal).isoformat())
        self.assertEqual(guard.format_ordinal_date(3652059 + 30), "10000-01-30")
        self.assertEqual(guard.format_ordinal_date(0), "0000-12-31")
        self.assertEqual(guard.format_ordinal_date(1 - 3650), "-0009-01-04")

    def test_period_end_year_9999_deadline_beyond_max(self):
        p = no_downtime_period(id="9999-12-a",
                               start="9999-12-01T00:00:00+00:00",
                               end="9999-12-31T00:00:00+00:00")
        report = evaluate(export(periods=[p]))
        self.assertEqual(report["periods"][0]["claim_deadline"], "10000-01-30")
        self.assertEqual(findings(report, "period-not-ended")[0]["severity"], "warn")
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_year_9999_breach_unclaimed_cap_deadline_days(self):
        v = vendor(claim_deadline_days=3650)
        p = period(id="9999-12-a", start="9999-12-01T00:00:00+00:00",
                   end="9999-12-31T00:00:00+00:00", incidents=[],
                   declared_availability_percent=None, declared_credit_cents=None,
                   claim=claim(status="not_filed", filed_at=None,
                               amount_cents=None, evidence_ref=None))
        report = evaluate(export(vendors=[v], periods=[p]))
        self.assertEqual(report["periods"][0]["claim_deadline"], "10009-12-28")
        self.assertEqual(findings(report, "period-not-ended")[0]["severity"], "fail")
        self.assertNoRule(report, "lost-credit")
        self.assertNoRule(report, "claim-deadline-soon")
        self.assertEqual(report["verdict"], "FAIL")

    def test_contract_year_0001_notice_cap_no_overflow(self):
        v = vendor(contract_end_date="0001-01-01", auto_renew=True,
                   renewal_notice_days=3650)
        report = evaluate(export(vendors=[v]))
        self.assertNoRule(report, "renewal-notice-risk")
        self.assertEqual(findings(report, "period-after-contract-end")[0]["severity"],
                         "warn")
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_renewal_notice_deadline_before_year_1(self):
        v = vendor(contract_end_date="0001-12-31", auto_renew=True,
                   renewal_notice_days=3650)
        p1 = breach_period("0001-11-a", "0001-11-01T00:00:00+00:00",
                           "0001-12-01T00:00:00+00:00")
        p2 = breach_period("0001-12-a", "0001-12-01T00:00:00+00:00",
                           "0001-12-31T00:00:00+00:00",
                           claim_obj=claim(filed_at="0001-12-31T09:00:00+00:00"))
        data = export(vendors=[v], periods=[p1, p2],
                      generated_at="0001-12-31T10:00:00+00:00")
        report = evaluate(data, now=datetime(1, 12, 31, 12, tzinfo=timezone.utc))
        f = findings(report, "renewal-notice-risk")[0]
        self.assertEqual(f["deadline"], "-0008-01-03")
        self.assertEqual(report["verdict"], "FAIL")

    def test_huge_renewal_buffer_policy_no_overflow(self):
        periods = [
            breach_period("2026-09-a", "2026-09-01T00:00:00+00:00",
                          "2026-10-01T00:00:00+00:00"),
            breach_period("2026-10-a", "2026-10-01T00:00:00+00:00",
                          "2026-11-01T00:00:00+00:00"),
            breach_period("2026-11-a", "2026-11-01T00:00:00+00:00",
                          "2026-12-01T00:00:00+00:00"),
        ]
        periods[1]["total_minutes"] = 44640
        periods[1]["declared_availability_percent"] = None
        report = evaluate(export(periods=periods),
                          policy={"renewal_buffer_days": 10 ** 12})
        f = findings(report, "renewal-notice-risk")[0]
        self.assertEqual(f["deadline"], "2027-04-02")

    def test_huge_claim_warn_policy_no_overflow(self):
        p = period(claim=claim(status="not_filed", filed_at=None,
                               amount_cents=None, evidence_ref=None))
        report = evaluate(export(periods=[p]),
                          policy={"claim_warn_days": 10 ** 12})
        self.assertRule(report, "claim-deadline-soon")

    def test_cli_extreme_dates_no_traceback(self):
        p = no_downtime_period(id="9999-12-a",
                               start="9999-12-01T00:00:00+00:00",
                               end="9999-12-31T00:00:00+00:00")
        v = vendor(contract_end_date="0001-01-01", renewal_notice_days=3650)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tmp:
            tmp.write(json.dumps(export(vendors=[v], periods=[p])))
            path = tmp.name
        self.addCleanup(Path(path).unlink, missing_ok=True)
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "check", path,
             "--now", "2026-12-20T12:00:00+00:00"],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn("Traceback", result.stderr)


class TestNameOrderSelfApproval(GuardTest):
    """Review round 1, finding 2: token-order-insensitive identity."""

    def test_persons_match_name_order_units(self):
        self.assertTrue(guard.persons_match("Sam Lee", "Lee Sam"))
        self.assertTrue(guard.persons_match("Sam Lee", "Lee, Sam"))
        self.assertTrue(guard.persons_match("Emma Blair", "Blair Emma"))
        self.assertTrue(guard.persons_match("Emma Blair", "Blair, E."))
        self.assertTrue(guard.persons_match("Sam Lee", "Lee, S."))
        self.assertTrue(guard.persons_match("José Ruiz", "Ruiz, Jose"))
        self.assertTrue(guard.persons_match("Emma Jane Blair", "Blair, E."))

    def test_persons_match_distinct_people_stay_distinct(self):
        self.assertFalse(guard.persons_match("Emma Blair", "Ethan Blair"))
        self.assertFalse(guard.persons_match("Blair Emma", "Blair Ethan"))
        self.assertFalse(guard.persons_match("Ann Lee", "Anna Lee"))
        self.assertFalse(guard.persons_match("Chris Lee", "Christopher Lee"))
        # Nicknames/diminutives are a documented limitation, not folded.
        self.assertFalse(guard.persons_match("Samuel Lee", "Sam Lee"))
        self.assertFalse(guard.persons_match("Sofia Lee", "Sam Lee"))

    def test_persons_match_many_tokens_bounded(self):
        many = " ".join(f"name{i}" for i in range(40))
        self.assertTrue(guard.persons_match(many, " ".join(reversed(many.split()))))
        initials = " ".join("n" for _ in range(40))
        self.assertFalse(guard.persons_match(many, initials))

    def test_self_approved_name_order_invalid(self):
        for approver in ("Lee Sam", "Lee, Sam"):
            report = evaluate(warn_export(waivers=[waiver(approver=approver)]))
            self.assertRule(report, "invalid-waiver")


class TestCoverageEvasions(GuardTest):
    """Review round 1, findings 3-4: clean-PASS evasions closed."""

    def test_vendor_without_periods_fails(self):
        v2 = vendor(id="vendor-b", currency="EUR")
        report = evaluate(export(vendors=[vendor(), v2], periods=[period()]))
        f = findings(report, "vendor-without-periods")[0]
        self.assertEqual(f["severity"], "fail")
        self.assertEqual(f["vendor_id"], "vendor-b")
        self.assertFalse(f["integrity"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_vendor_without_periods_waivable(self):
        v2 = vendor(id="vendor-b", currency="EUR")
        w = waiver(rule="vendor-without-periods", vendor_id="vendor-b",
                   period_id=None,
                   reason="vendor signed this week, first period not complete")
        report = evaluate(export(vendors=[vendor(), v2], periods=[period()],
                                 waivers=[w]))
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")
        self.assertTrue(findings(report, "vendor-without-periods")[0]["waived"])

    def test_vendor_periods_all_dangling_fails(self):
        report = evaluate(export(periods=[period(vendor_id="ghost")]))
        self.assertRule(report, "dangling-reference")
        self.assertRule(report, "vendor-without-periods")

    def test_future_period_healthy_warns_not_clean_pass(self):
        p = no_downtime_period(id="2027-01-a",
                               start="2027-01-01T00:00:00+00:00",
                               end="2027-01-31T00:00:00+00:00")
        report = evaluate(export(periods=[p]))
        f = findings(report, "period-not-ended")[0]
        self.assertEqual(f["severity"], "warn")
        self.assertIn("has not started", f["message"])
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_running_period_healthy_warns(self):
        p = no_downtime_period(id="2026-12-a",
                               start="2026-12-01T00:00:00+00:00",
                               end="2026-12-31T00:00:00+00:00")
        report = evaluate(export(periods=[p]))
        f = findings(report, "period-not-ended")[0]
        self.assertEqual(f["severity"], "warn")
        self.assertIn("has not ended", f["message"])
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_running_period_in_breach_unclaimed_fails(self):
        p = period(id="2026-12-a", start="2026-12-01T00:00:00+00:00",
                   end="2026-12-31T00:00:00+00:00",
                   incidents=[
                       {"id": "i1", "start": "2026-12-05T10:00:00+00:00",
                        "end": "2026-12-05T11:40:00+00:00", "counted": True,
                        "exclusion_reason": None},
                       {"id": "i2", "start": "2026-12-12T10:00:00+00:00",
                        "end": "2026-12-12T10:50:00+00:00", "counted": True,
                        "exclusion_reason": None},
                       {"id": "i3", "start": "2026-12-15T02:00:00+00:00",
                        "end": "2026-12-15T02:50:00+00:00", "counted": False,
                        "exclusion_reason": "maintenance"}],
                   claim=claim(status="not_filed", filed_at=None,
                               amount_cents=None, evidence_ref=None))
        report = evaluate(export(periods=[p]))
        self.assertEqual(findings(report, "period-not-ended")[0]["severity"], "fail")
        self.assertNoRule(report, "lost-credit")
        self.assertEqual(report["verdict"], "FAIL")

    def test_future_period_breach_unclaimed_fails(self):
        p = period(id="2027-01-a", start="2027-01-01T00:00:00+00:00",
                   end="2027-01-31T00:00:00+00:00", incidents=[],
                   declared_availability_percent=None, declared_credit_cents=None,
                   claim=claim(status="not_filed", filed_at=None,
                               amount_cents=None, evidence_ref=None))
        report = evaluate(export(periods=[p]))
        self.assertEqual(findings(report, "period-not-ended")[0]["severity"], "fail")
        self.assertEqual(report["verdict"], "FAIL")

    def test_running_period_claimed_fails_without_breach(self):
        p = no_downtime_period(
            id="2026-12-a", start="2026-12-01T00:00:00+00:00",
            end="2026-12-31T00:00:00+00:00",
            claim=claim(status="credited",
                        filed_at="2026-12-15T09:00:00+00:00", amount_cents=0))
        report = evaluate(export(periods=[p]))
        self.assertEqual(findings(report, "period-not-ended")[0]["severity"], "fail")

    def test_period_ending_exactly_at_now_is_ended(self):
        p = no_downtime_period(start="2026-11-20T12:00:00+00:00",
                               end="2026-12-20T12:00:00+00:00")
        report = evaluate(export(periods=[p]))
        self.assertNoRule(report, "period-not-ended")
        self.assertEqual(report["verdict"], "PASS")

    def test_contract_ends_mid_period_non_renewing_warns(self):
        v = vendor(contract_end_date="2026-11-15", auto_renew=False,
                   renewal_notice_days=None)
        report = evaluate(export(vendors=[v], periods=[no_downtime_period()]))
        f = findings(report, "period-after-contract-end")[0]
        self.assertEqual(f["severity"], "warn")
        self.assertIn("extends beyond", f["message"])
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_contract_ends_mid_period_claimed_fails(self):
        v = vendor(contract_end_date="2026-11-15", auto_renew=False,
                   renewal_notice_days=None)
        report = evaluate(export(vendors=[v], periods=[period()]))
        f = findings(report, "period-after-contract-end")[0]
        self.assertEqual(f["severity"], "fail")
        self.assertEqual(report["verdict"], "FAIL")

    def test_contract_ends_mid_period_auto_renew_ok(self):
        v = vendor(contract_end_date="2026-11-15", auto_renew=True,
                   renewal_notice_days=60)
        report = evaluate(export(vendors=[v], periods=[period()]))
        self.assertNoRule(report, "period-after-contract-end")
        self.assertEqual(report["verdict"], "PASS")

    def test_period_ending_midnight_after_contract_last_day_ok(self):
        v = vendor(contract_end_date="2026-11-30", auto_renew=False,
                   renewal_notice_days=None)
        report = evaluate(export(vendors=[v], periods=[period()]))
        self.assertNoRule(report, "period-after-contract-end")
        self.assertEqual(report["verdict"], "PASS")

    def test_start_after_contract_non_renewing_claimed_fails(self):
        v = vendor(contract_end_date="2026-10-31", auto_renew=False,
                   renewal_notice_days=None)
        report = evaluate(export(vendors=[v], periods=[period()]))
        self.assertEqual(findings(report, "period-after-contract-end")[0]["severity"],
                         "fail")

    def test_start_after_contract_auto_renew_claimed_warns(self):
        v = vendor(contract_end_date="2026-10-31", auto_renew=True,
                   renewal_notice_days=60)
        report = evaluate(export(vendors=[v], periods=[period()]))
        self.assertEqual(findings(report, "period-after-contract-end")[0]["severity"],
                         "warn")
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")


class TestDocumentedSemantics(GuardTest):
    """Review round 1, finding 5: documented semantics pinned by tests."""

    def test_summary_zero_currency_omission_and_addition_pass(self):
        summary = {"breach_period_count": 1,
                   "total_credit_owed_cents_by_currency":
                       {"USD": 10000, "EUR": 0, "ZZZ": 0},
                   "unclaimed_cents_by_currency": {"EUR": 0}}
        report = evaluate(export(declared_summary=summary))
        self.assertNoRule(report, "declared-summary-mismatch")
        self.assertEqual(report["verdict"], "PASS")

    def test_currency_is_format_only(self):
        report = evaluate(export(vendors=[vendor(currency="ZZZ")]))
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["metrics"]["per_currency"][0]["currency"], "ZZZ")

    def test_fingerprint_explicit_default_policy_differs_from_absent(self):
        def parsed(data):
            return json.loads(json.dumps(data), parse_float=Decimal)
        absent = guard.compute_fingerprint(parsed(export()), None)
        embedded_default = guard.compute_fingerprint(
            parsed(export(policy={"max_export_age_days": 7})), None)
        external_default = guard.compute_fingerprint(
            parsed(export()), {"max_export_age_days": 7})
        self.assertNotEqual(absent, embedded_default)
        self.assertNotEqual(absent, external_default)


if __name__ == "__main__":
    unittest.main()
