import copy
import json
import math
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import ml_drift_guard as g

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
HEALTHY = json.loads((ROOT / "examples" / "healthy.json").read_text())
BREAKING = json.loads((ROOT / "examples" / "breaking.json").read_text())


def healthy():
    return copy.deepcopy(HEALTHY)


def evaluate(export, policy=None):
    return g.evaluate(export, policy_file_raw=policy, now=NOW)


def rules(report):
    return [f["rule"] for f in report["findings"]]


def has(report, rule, subject=None):
    return any(f["rule"] == rule
               and (subject is None or f["subject_id"] == subject)
               for f in report["findings"])


class MathTests(unittest.TestCase):
    def test_psi_identical_is_zero(self):
        self.assertAlmostEqual(g.psi_from_counts([10, 30, 60],
                                                 [10, 30, 60]), 0.0)

    def test_psi_hand_computed(self):
        # p=(.5,.5) q=(.25,.75): .25*ln(2)+.25*ln(1.5)=.25*ln(3)
        self.assertAlmostEqual(g.psi_from_counts([50, 50], [25, 75]),
                               0.25 * math.log(3), places=12)

    def test_psi_scale_invariant(self):
        self.assertAlmostEqual(g.psi_from_counts([50, 50], [25, 75]),
                               g.psi_from_counts([500, 500], [250, 750]))

    def test_psi_zero_bin_epsilon(self):
        eps = 1e-4
        expected = ((0.5 - 1.0) * math.log(0.5 / 1.0)
                    + (0.5 - eps) * math.log(0.5 / eps))
        self.assertAlmostEqual(g.psi_from_counts([100, 0], [50, 50]),
                               expected, places=12)

    def test_psi_symmetric(self):
        self.assertAlmostEqual(g.psi_from_counts([80, 20], [30, 70]),
                               g.psi_from_counts([30, 70], [80, 20]))

    def test_psi_length_mismatch_none(self):
        self.assertIsNone(g.psi_from_counts([1, 2], [1]))

    def test_psi_empty_none(self):
        self.assertIsNone(g.psi_from_counts([], []))

    def test_psi_zero_total_none(self):
        self.assertIsNone(g.psi_from_counts([0, 0], [1, 1]))
        self.assertIsNone(g.psi_from_counts([1, 1], [0, 0]))

    def test_ks_identical_zero(self):
        self.assertEqual(g.ks_from_samples([1, 2, 3], [3, 2, 1]), 0.0)

    def test_ks_hand_computed(self):
        self.assertAlmostEqual(g.ks_from_samples([1, 2, 3], [2, 3, 4]),
                               1 / 3)

    def test_ks_disjoint_one(self):
        self.assertEqual(g.ks_from_samples([1, 2], [3, 4]), 1.0)

    def test_ks_ties(self):
        self.assertAlmostEqual(g.ks_from_samples([1, 1, 2], [1, 2, 2]),
                               1 / 3)

    def test_ks_empty_none(self):
        self.assertIsNone(g.ks_from_samples([], [1]))

    def test_ks_cdf_hand(self):
        ref = [(0, 0.0), (1, 0.5), (2, 1.0)]
        cur = [(0, 0.0), (1, 0.25), (2, 1.0)]
        self.assertAlmostEqual(g.ks_from_cdf(ref, cur), 0.25)

    def test_ks_cdf_step_between_points(self):
        ref = [(1, 1.0)]
        cur = [(2, 1.0)]
        self.assertEqual(g.ks_from_cdf(ref, cur), 1.0)

    def test_tvd_identical_zero(self):
        self.assertEqual(g.total_variation([0.2, 0.8], [0.2, 0.8]), 0.0)

    def test_tvd_disjoint_one(self):
        self.assertEqual(g.total_variation([1, 0], [0, 1]), 1.0)

    def test_tvd_hand(self):
        self.assertAlmostEqual(g.total_variation([0.5, 0.3, 0.2],
                                                 [0.1, 0.3, 0.6]), 0.4)

    def test_jsd_identical_zero(self):
        self.assertAlmostEqual(g.jensen_shannon([0.3, 0.7], [0.3, 0.7]),
                               0.0)

    def test_jsd_disjoint_ln2(self):
        self.assertAlmostEqual(g.jensen_shannon([1, 0], [0, 1]),
                               math.log(2))

    def test_jsd_symmetric_and_bounded(self):
        value = g.jensen_shannon([0.9, 0.1], [0.1, 0.9])
        self.assertAlmostEqual(value,
                               g.jensen_shannon([0.1, 0.9], [0.9, 0.1]))
        self.assertLessEqual(value, math.log(2))

    def test_confusion_hand(self):
        m = g.confusion_metrics(tp=80, fp=20, tn=70, fn=30)
        self.assertAlmostEqual(m["accuracy"], 0.75)
        self.assertAlmostEqual(m["precision"], 0.8)
        self.assertAlmostEqual(m["recall"], 80 / 110)
        self.assertAlmostEqual(m["fpr"], 20 / 90)
        self.assertAlmostEqual(m["fnr"], 30 / 110)
        self.assertAlmostEqual(
            m["f1"], 2 * 0.8 * (80 / 110) / (0.8 + 80 / 110))

    def test_confusion_zero_denominators(self):
        m = g.confusion_metrics(0, 0, 10, 0)
        self.assertIsNone(m["precision"])
        self.assertIsNone(m["recall"])
        self.assertEqual(m["accuracy"], 1.0)

    def test_calibration_hand(self):
        bins = [{"count": 100, "mean_predicted": 0.2, "observed_rate": 0.3},
                {"count": 300, "mean_predicted": 0.8, "observed_rate": 0.7}]
        cal = g.calibration_metrics(bins)
        self.assertAlmostEqual(cal["ece"], 0.25 * 0.1 + 0.75 * 0.1)
        self.assertAlmostEqual(cal["mce"], 0.1)
        expected_brier = (100 * (0.3 * 0.64 + 0.7 * 0.04)
                          + 300 * (0.7 * 0.04 + 0.3 * 0.64)) / 400
        self.assertAlmostEqual(cal["brier"], expected_brier)

    def test_calibration_perfect(self):
        bins = [{"count": 10, "mean_predicted": 0.0, "observed_rate": 0.0},
                {"count": 10, "mean_predicted": 1.0, "observed_rate": 1.0}]
        cal = g.calibration_metrics(bins)
        self.assertEqual((cal["ece"], cal["mce"], cal["brier"]),
                         (0.0, 0.0, 0.0))

    def test_calibration_zero_total_none(self):
        self.assertIsNone(g.calibration_metrics(
            [{"count": 0, "mean_predicted": 0.5, "observed_rate": 0.5}]))

    def test_wilson_hand(self):
        lo, hi = g.wilson_interval(50, 100)
        self.assertAlmostEqual(lo, 0.4038, places=3)
        self.assertAlmostEqual(hi, 0.5962, places=3)

    def test_wilson_shrinks_with_n(self):
        small = g.wilson_interval(5, 10)
        large = g.wilson_interval(500, 1000)
        self.assertGreater(small[1] - small[0], large[1] - large[0])

    def test_wilson_edges(self):
        self.assertEqual(g.wilson_interval(0, 10)[0], 0.0)
        self.assertEqual(g.wilson_interval(10, 10)[1], 1.0)
        self.assertIsNone(g.wilson_interval(1, 0))
        self.assertIsNone(g.wilson_interval(11, 10))

    def test_proportions(self):
        self.assertEqual(g.proportions([1, 3]), [0.25, 0.75])
        self.assertIsNone(g.proportions([0, 0]))


class IdentityTests(unittest.TestCase):
    def test_same_person_variants(self):
        for a, b in [("Alice Smith", "alice smith"),
                     ("Alice Smith", "A. Smith"),
                     ("Alice Smith", "Alice"),
                     ("Alice Smith", "alice1 smith"),
                     ("Álice Smith", "Alice Smith"),
                     ("Аlice Smith", "Alice Smith"),  # Cyrillic А
                     ("Alice Smith", "Alice S."),
                     ("", "Alice"), ("!!!", "Alice")]:
            self.assertTrue(g.same_person(a, b), (a, b))

    def test_distinct_people(self):
        for a, b in [("Alice Smith", "Alice Jones"),
                     ("Alice Smith", "Bob Smith"),
                     ("A. Jones", "Alice Smith")]:
            self.assertFalse(g.same_person(a, b), (a, b))

    def test_substantive_reason(self):
        self.assertTrue(g.substantive_reason(
            "upstream pipeline migration finishes next week"))
        for bad in ["aaaaaaaaaaaa", "foo bar baz qux", "aaa bbb ccc ddd",
                    "short", "abcd efgh ijkl", "test test test test", None,
                    42]:
            self.assertFalse(g.substantive_reason(bad), bad)


class HealthyBreakingTests(unittest.TestCase):
    def test_healthy_passes_clean(self):
        report = evaluate(healthy())
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["summary"]["skipped_checks"], {})

    def test_breaking_fails_with_many_findings(self):
        report = evaluate(copy.deepcopy(BREAKING))
        self.assertEqual(report["verdict"], "FAIL")
        self.assertGreaterEqual(report["summary"]["failures"], 50)
        for rule in ("schema-validation", "duplicate-id", "feature-drift",
                     "bin-edge-mismatch", "feature-type-change",
                     "missing-feature", "label-leakage",
                     "schema-hash-mismatch", "score-drift", "metric-floor",
                     "segment-floor", "calibration-error",
                     "train-test-overlap", "preprocessing-leakage",
                     "temporal-leakage", "immature-labels",
                     "declared-summary-mismatch", "canary-evidence",
                     "rollback-plan", "release-approval",
                     "monitoring-plan", "dangling-reference"):
            self.assertTrue(has(report, rule), rule)

    def test_checks_and_denominators_reported(self):
        report = evaluate(healthy())
        self.assertGreater(report["summary"]["checks_run"], 100)
        self.assertEqual(report["summary"]["evaluation_rows"], 2000)
        self.assertEqual(report["metrics"]["performance"]["total"], 2000)


class DriftTests(unittest.TestCase):
    def mutate_feature(self, fn, index=0):
        export = healthy()
        fn(export["features"][index])
        export.pop("declared_summary")
        export["features"][index].pop("declared_psi", None)
        return evaluate(export)

    def test_psi_warn_band(self):
        # PSI for [200,300,300,150,50]->shifted moderately
        report = self.mutate_feature(
            lambda f: f["current_bins"].update(
                counts=[120, 250, 330, 200, 100]))
        self.assertTrue(has(report, "feature-drift-warn")
                        or has(report, "feature-drift"))

    def test_psi_fail_band(self):
        report = self.mutate_feature(
            lambda f: f["current_bins"].update(
                counts=[10, 50, 200, 400, 340]))
        self.assertTrue(has(report, "feature-drift", "age_years"))

    def test_bin_edge_mismatch_integrity(self):
        report = self.mutate_feature(
            lambda f: f["current_bins"].update(
                bin_edges=[0, 10, 40, 60, 80, 100]))
        finding = [x for x in report["findings"]
                   if x["rule"] == "bin-edge-mismatch"][0]
        self.assertTrue(finding["integrity"])

    def test_bin_count_length_mismatch(self):
        report = self.mutate_feature(
            lambda f: f["current_bins"].update(counts=[1, 2, 3]))
        self.assertTrue(has(report, "bin-edge-mismatch"))

    def test_zero_total_bins_fail(self):
        report = self.mutate_feature(
            lambda f: f["current_bins"].update(counts=[0, 0, 0, 0, 0]))
        self.assertTrue(has(report, "zero-bin-evidence"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_many_zero_bins_warn(self):
        report = self.mutate_feature(lambda f: (
            f["reference_bins"].update(counts=[1000, 0, 0, 0, 0]),
            f["current_bins"].update(counts=[1000, 0, 0, 0, 0])))
        self.assertTrue(has(report, "zero-bin-evidence"))

    def test_missing_drift_evidence_warns_not_pass(self):
        def strip(f):
            f.pop("reference_bins"); f.pop("current_bins")
        report = self.mutate_feature(strip)
        self.assertTrue(has(report, "missing-drift-evidence"))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_ks_from_samples(self):
        def add(f):
            f["reference_sample"] = [1.0] * 50 + [2.0] * 50
            f["current_sample"] = [9.0] * 100
        report = self.mutate_feature(add)
        self.assertTrue(has(report, "feature-drift", "age_years"))
        feat = report["metrics"]["features"][0]
        self.assertEqual(feat["ks"], 1.0)

    def test_ks_from_cdf(self):
        def add(f):
            f["reference_cdf"] = [{"x": 0, "cdf": 0.0}, {"x": 1, "cdf": 1.0}]
            f["current_cdf"] = [{"x": 0, "cdf": 0.0}, {"x": 1, "cdf": 0.2},
                                {"x": 2, "cdf": 1.0}]
        report = self.mutate_feature(add)
        self.assertEqual(report["metrics"]["features"][0]["ks"], 0.8)

    def test_categorical_drift(self):
        report = self.mutate_feature(
            lambda f: [c.update(current_count=v) for c, v in
                       zip(f["categories"], [50, 50, 900])], index=2)
        self.assertTrue(has(report, "feature-drift", "channel"))
        feat = report["metrics"]["features"][2]
        self.assertGreater(feat["tvd"], 0.5)

    def test_type_change(self):
        report = self.mutate_feature(
            lambda f: f.update(current_type="categorical"))
        self.assertTrue(has(report, "feature-type-change"))

    def test_missing_and_new_feature(self):
        export = healthy(); export.pop("declared_summary")
        export["features"][0]["in_current"] = False
        export["features"].append({"feature_id": "new-one",
                                   "type": "numeric",
                                   "in_reference": False,
                                   "in_current": True})
        report = evaluate(export)
        self.assertTrue(has(report, "missing-feature"))
        self.assertTrue(has(report, "new-feature"))

    def test_score_drift_bins(self):
        export = healthy(); export.pop("declared_summary")
        export["score_distribution"]["current_bins"]["counts"] = \
            [10, 50, 200, 400, 340]
        self.assertTrue(has(evaluate(export), "score-drift"))

    def test_score_missing_warns(self):
        export = healthy(); export.pop("score_distribution")
        export.pop("declared_summary")
        report = evaluate(export)
        self.assertTrue(has(report, "missing-drift-evidence",
                            "score_distribution"))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_score_mean_and_positive_shift(self):
        export = healthy(); export.pop("declared_summary")
        export["score_distribution"]["current_mean"] = 0.9
        export["score_distribution"]["current_positive_rate"] = 0.9
        report = evaluate(export)
        self.assertTrue(has(report, "score-drift", "score_mean"))
        self.assertTrue(has(report, "score-drift", "positive_rate"))

    def test_quantile_shift_and_nonmonotone(self):
        export = healthy(); export.pop("declared_summary")
        export["score_distribution"]["current_quantiles"] = {
            "p50": 0.9, "p90": 0.8, "p99": 0.99}
        report = evaluate(export)
        self.assertTrue(has(report, "score-drift", "score_p50"))
        self.assertTrue(has(report, "schema-validation",
                            "score_distribution"))

    def test_declared_psi_mismatch_integrity(self):
        export = healthy()
        export["features"][0]["declared_psi"] = 0.9
        report = evaluate(export)
        self.assertTrue(has(report, "declared-summary-mismatch",
                            "age_years"))


class SkewLeakageTests(unittest.TestCase):
    def mutate(self, fn, index=0):
        export = healthy(); export.pop("declared_summary")
        fn(export["features"][index])
        return evaluate(export)

    def test_missing_rate_shift(self):
        self.assertTrue(has(self.mutate(
            lambda f: f.update(current_missing_rate=0.5)),
            "missing-value-shift"))

    def test_out_of_range_and_unseen(self):
        report = self.mutate(lambda f: f.update(
            out_of_range_rate=0.5, unseen_category_rate=0.5))
        self.assertEqual(rules(report).count("out-of-range-rate"), 2)

    def test_staleness(self):
        self.assertTrue(has(self.mutate(
            lambda f: f.update(freshness_hours=999)), "feature-staleness"))

    def test_mean_skew(self):
        self.assertTrue(has(self.mutate(
            lambda f: f.update(serving_mean=200)), "training-serving-skew"))

    def test_std_skew(self):
        self.assertTrue(has(self.mutate(
            lambda f: f.update(serving_std=100)), "training-serving-skew"))

    def test_zero_training_std_skew(self):
        self.assertTrue(has(self.mutate(
            lambda f: f.update(training_std=0, serving_mean=51)),
            "training-serving-skew"))

    def test_schema_hash_mismatch(self):
        export = healthy()
        export["skew"]["serving_schema_hash"] = "other"
        self.assertTrue(has(evaluate(export), "schema-hash-mismatch"))

    def test_leakage_unavailable(self):
        self.assertTrue(has(self.mutate(
            lambda f: f.update(available_at_prediction=False)),
            "label-leakage"))

    def test_leakage_delay(self):
        self.assertTrue(has(self.mutate(
            lambda f: f.update(availability_delay_hours=1)),
            "label-leakage"))

    def test_leakage_importance_auc(self):
        self.assertTrue(has(self.mutate(
            lambda f: f.update(importance=0.9, univariate_auc=0.99)),
            "label-leakage"))

    def test_leakage_importance_correlation(self):
        self.assertTrue(has(self.mutate(
            lambda f: f.update(importance=0.9, correlation=-0.99)),
            "label-leakage"))

    def test_high_importance_alone_not_leakage(self):
        self.assertFalse(has(self.mutate(
            lambda f: f.update(importance=0.9)), "label-leakage"))

    def test_near_perfect_auc_alone(self):
        self.assertTrue(has(self.mutate(
            lambda f: f.update(univariate_auc=0.9995)), "label-leakage"))

    def test_id_like_warns(self):
        report = self.mutate(lambda f: f.update(is_id_like=True))
        self.assertTrue(has(report, "id-like-feature"))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")


class PerformanceTests(unittest.TestCase):
    def mutate_perf(self, fn):
        export = healthy(); export.pop("declared_summary")
        fn(export["performance"])
        export["data_quality"]["eval_rows"] = sum(
            export["performance"]["confusion"].values())
        return evaluate(export)

    def test_metric_floors(self):
        report = self.mutate_perf(lambda p: p.update(
            confusion={"tp": 100, "fp": 400, "tn": 500, "fn": 1000}))
        for metric in ("accuracy", "precision", "recall", "f1", "fpr",
                       "fnr"):
            self.assertTrue(has(report, "metric-floor", metric), metric)

    def test_undefined_metric_fails(self):
        report = self.mutate_perf(lambda p: p.update(
            confusion={"tp": 0, "fp": 0, "tn": 1000, "fn": 1000}))
        self.assertTrue(has(report, "metric-floor", "precision"))

    def test_regression_abs_and_rel(self):
        report = self.mutate_perf(lambda p: p.update(
            baseline_confusion={"tp": 990, "fp": 10, "tn": 990, "fn": 10}))
        self.assertTrue(has(report, "performance-regression"))

    def test_small_drop_not_regression(self):
        report = self.mutate_perf(lambda p: p.update(
            baseline_confusion={"tp": 805, "fp": 100, "tn": 900, "fn": 195}))
        self.assertFalse(has(report, "performance-regression"))

    def test_auc_unverifiable_warns(self):
        report = self.mutate_perf(lambda p: p.update(declared_auc=0.9))
        self.assertTrue(has(report, "unverifiable-auc"))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_segment_floor(self):
        def fn(p):
            p["segments"][0]["confusion"] = {"tp": 100, "fp": 400,
                                             "tn": 100, "fn": 400}
        report = self.mutate_perf(fn)
        self.assertTrue(has(report, "segment-floor",
                            "segment-a:recall"))

    def test_small_segment_warns_not_pass(self):
        def fn(p):
            p["segments"][0] = {"segment_id": "tiny",
                                "confusion": {"tp": 5, "fp": 0, "tn": 5,
                                              "fn": 0}, "row_count": 10}
        report = self.mutate_perf(fn)
        self.assertTrue(has(report, "small-segment", "tiny"))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_empty_segment_fails(self):
        def fn(p):
            p["segments"].append({"segment_id": "empty",
                                  "confusion": {"tp": 0, "fp": 0, "tn": 0,
                                                "fn": 0}, "row_count": 0})
        self.assertTrue(has(self.mutate_perf(fn), "segment-floor",
                            "empty"))

    def test_no_segments_warns(self):
        report = self.mutate_perf(lambda p: p.update(segments=[]))
        self.assertTrue(has(report, "small-segment", "segments"))

    def test_segment_row_count_mismatch(self):
        report = self.mutate_perf(
            lambda p: p["segments"][0].update(row_count=999))
        self.assertTrue(has(report, "data-quality", "segment-a"))

    def test_disparity_gap_and_ratio(self):
        def fn(p):
            p["segments"][1]["confusion"] = {"tp": 200, "fp": 50,
                                             "tn": 450, "fn": 300}
        report = self.mutate_perf(fn)
        self.assertTrue(has(report, "segment-disparity"))

    def test_calibration_budgets(self):
        report = self.mutate_perf(lambda p: p.update(calibration_bins=[
            {"count": 1000, "mean_predicted": 0.9, "observed_rate": 0.1}]))
        for metric in ("ece", "mce", "brier"):
            self.assertTrue(has(report, "calibration-error", metric))

    def test_missing_calibration_warns(self):
        report = self.mutate_perf(lambda p: p.update(calibration_bins=[]))
        self.assertTrue(has(report, "missing-calibration-evidence"))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_zero_calibration_bins(self):
        report = self.mutate_perf(lambda p: p.update(calibration_bins=[
            {"count": 0, "mean_predicted": 0.5, "observed_rate": 0.5}]))
        self.assertTrue(has(report, "calibration-error", "calibration"))

    def test_slope_intercept_implausible(self):
        report = self.mutate_perf(lambda p: p.update(
            calibration_slope=0.1, calibration_intercept=2.0))
        self.assertTrue(has(report, "calibration-implausible",
                            "calibration_slope"))
        self.assertTrue(has(report, "calibration-implausible",
                            "calibration_intercept"))

    def test_wilson_sample_size(self):
        report = self.mutate_perf(lambda p: p.update(
            confusion={"tp": 8, "fp": 1, "tn": 9, "fn": 2}))
        self.assertTrue(has(report, "sample-size"))

    def test_no_confusion_fails(self):
        export = healthy(); export.pop("performance")
        export.pop("declared_summary")
        report = evaluate(export)
        self.assertTrue(has(report, "empty-export"))
        self.assertEqual(report["verdict"], "FAIL")


class DataQualityReleaseTests(unittest.TestCase):
    def mutate(self, section, fn):
        export = healthy(); export.pop("declared_summary")
        fn(export[section])
        return evaluate(export)

    def test_immature_labels_rate(self):
        self.assertTrue(has(self.mutate(
            "data_quality", lambda d: d.update(label_maturity_rate=0.5)),
            "immature-labels"))

    def test_immature_labels_delay(self):
        self.assertTrue(has(self.mutate(
            "data_quality", lambda d: d.update(evaluation_age_hours=1)),
            "immature-labels"))

    def test_missing_labels_and_eval_rows(self):
        report = self.mutate("data_quality", lambda d: d.update(
            missing_label_rate=0.5, eval_rows=10))
        self.assertTrue(has(report, "data-quality"))

    def test_class_balance_warn_and_fail(self):
        warn = self.mutate("data_quality", lambda d: d.update(
            current_positive_label_rate=0.65))
        finding = [f for f in warn["findings"]
                   if f["rule"] == "class-balance-shift"][0]
        self.assertEqual(finding["severity"], "warn")
        fail = self.mutate("data_quality", lambda d: d.update(
            current_positive_label_rate=0.95))
        finding = [f for f in fail["findings"]
                   if f["rule"] == "class-balance-shift"][0]
        self.assertEqual(finding["severity"], "fail")

    def test_overlap_duplicates_preprocessing_temporal(self):
        report = self.mutate("data_quality", lambda d: d.update(
            train_test_overlap_count=1, duplicate_rows_across_splits=1,
            preprocessing_fit_on_full_data=True,
            training_end="2026-12-10T00:00:00Z"))
        for rule in ("train-test-overlap", "preprocessing-leakage",
                     "temporal-leakage"):
            self.assertTrue(has(report, rule), rule)
            self.assertIn(rule, g.INTEGRITY_RULES)

    def test_canary_missing(self):
        export = healthy()
        export["release"].pop("canary")
        self.assertTrue(has(evaluate(export), "canary-evidence"))

    def test_shadow_substitute_ok(self):
        export = healthy()
        export["release"].pop("canary")
        export["release"]["shadow"] = {"duration_hours": 48,
                                       "row_count": 10000,
                                       "score_mean_delta": 0.001}
        self.assertEqual(evaluate(export)["verdict"], "PASS")

    def test_token_canary_fails(self):
        report = self.mutate("release", lambda r: r["canary"].update(
            share=0.0001, duration_hours=0.01, row_count=3))
        self.assertTrue(has(report, "canary-evidence"))

    def test_canary_error_latency(self):
        report = self.mutate("release", lambda r: r["canary"].update(
            error_rate=0.5, latency_p95_ms=5000))
        self.assertTrue(has(report, "canary-evidence", "canary_error"))
        self.assertTrue(has(report, "canary-evidence", "canary_latency"))

    def test_rollback_untested(self):
        self.assertTrue(has(self.mutate(
            "release", lambda r: r.update(rollback_tested=False)),
            "rollback-plan"))

    def test_artifact_pinning(self):
        export = healthy()
        export["model"]["artifact_hash"] = None
        export["model"]["training_data_snapshot_id"] = ""
        report = evaluate(export)
        self.assertTrue(has(report, "artifact-pinning", "artifact_hash"))
        self.assertTrue(has(report, "artifact-pinning",
                            "training_data_snapshot_id"))

    def test_reproducibility_warn_and_fail(self):
        warn = self.mutate("release", lambda r: r.update(
            reproducibility={"seed_pinned": False,
                             "environment_pinned": True,
                             "rerun_metric_delta": 0.0}))
        self.assertTrue(has(warn, "reproducibility"))
        fail = self.mutate("release", lambda r: r["reproducibility"].update(
            rerun_metric_delta=0.5))
        finding = [f for f in fail["findings"]
                   if f["rule"] == "reproducibility"][0]
        self.assertEqual(finding["severity"], "fail")

    def test_self_approval_and_expiry(self):
        report = self.mutate("release", lambda r: r["approval"].update(
            approver="A. Author", expires_at="2026-01-01T00:00:00Z"))
        self.assertTrue(has(report, "release-approval", "approval"))
        self.assertTrue(has(report, "release-approval",
                            "approval_expiry"))

    def test_monitoring_incomplete_and_coverage(self):
        report = self.mutate("release", lambda r: r["monitoring"].update(
            owner=None, drift_alert_psi_threshold=9,
            monitored_feature_ids=["age_years", "ghost"]))
        self.assertTrue(has(report, "monitoring-plan", "monitoring"))
        self.assertTrue(has(report, "monitoring-plan",
                            "monitored_coverage"))
        self.assertTrue(has(report, "dangling-reference", "ghost"))

    def test_no_release_section(self):
        export = healthy(); export.pop("release")
        report = evaluate(export)
        for rule in ("canary-evidence", "rollback-plan",
                     "release-approval", "monitoring-plan"):
            self.assertTrue(has(report, rule), rule)

    def test_stale_and_future_export(self):
        export = healthy()
        export["generated_at"] = "2026-12-01T00:00:00Z"
        self.assertTrue(has(evaluate(export), "stale-export"))
        export["generated_at"] = "2027-01-01T00:00:00Z"
        self.assertTrue(has(evaluate(export), "future-export"))

    def test_window_inconsistency(self):
        export = healthy()
        export["current_window"]["end"] = "2026-11-01T00:00:00Z"
        self.assertTrue(has(evaluate(export), "window-inconsistency"))

    def test_declared_summary_mismatch(self):
        export = healthy()
        export["declared_summary"]["accuracy"] = 0.99
        export["declared_summary"]["drifted_feature_count"] = 3
        report = evaluate(export)
        self.assertTrue(has(report, "declared-summary-mismatch",
                            "accuracy"))
        self.assertTrue(has(report, "declared-summary-mismatch",
                            "drifted_feature_count"))


class SchemaTests(unittest.TestCase):
    def test_unknown_top_field(self):
        export = healthy(); export["surprise"] = 1
        self.assertTrue(has(evaluate(export), "schema-validation"))

    def test_boolean_is_not_number(self):
        export = healthy()
        export["features"][0]["freshness_hours"] = True
        self.assertTrue(has(evaluate(export), "schema-validation"))

    def test_present_but_null_object(self):
        export = healthy(); export["performance"] = None
        self.assertTrue(has(evaluate(export), "schema-validation"))

    def test_present_but_null_list(self):
        export = healthy(); export["features"] = None
        report = evaluate(export)
        self.assertTrue(has(report, "schema-validation"))
        self.assertTrue(has(report, "empty-export"))

    def test_duplicate_feature_and_segment(self):
        export = healthy()
        export["features"].append(copy.deepcopy(export["features"][0]))
        export["performance"]["segments"].append(
            copy.deepcopy(export["performance"]["segments"][0]))
        report = evaluate(export)
        self.assertEqual(rules(report).count("duplicate-id"), 2)

    def test_duplicate_category(self):
        export = healthy()
        export["features"][2]["categories"].append(
            {"category": "web", "reference_count": 1, "current_count": 1})
        self.assertTrue(has(evaluate(export), "duplicate-id"))

    def test_negative_counts_rejected(self):
        export = healthy()
        export["performance"]["confusion"]["tp"] = -5
        self.assertTrue(has(evaluate(export), "schema-validation"))

    def test_rate_out_of_range(self):
        export = healthy()
        export["features"][0]["current_missing_rate"] = 1.5
        self.assertTrue(has(evaluate(export), "schema-validation"))

    def test_naive_timestamp_rejected(self):
        export = healthy()
        export["generated_at"] = "2026-12-20T10:00:00"
        self.assertTrue(has(evaluate(export), "schema-validation"))

    def test_bin_edges_not_increasing(self):
        export = healthy()
        export["features"][0]["reference_bins"]["bin_edges"] = \
            [0, 40, 20, 60, 80, 100]
        self.assertTrue(has(evaluate(export), "schema-validation"))

    def test_cdf_not_monotone(self):
        export = healthy()
        export["features"][0]["reference_cdf"] = [
            {"x": 0, "cdf": 0.9}, {"x": 1, "cdf": 0.1}]
        self.assertTrue(has(evaluate(export), "schema-validation"))

    def test_empty_export(self):
        report = evaluate({"generated_at": "2026-12-20T10:00:00Z"})
        self.assertTrue(has(report, "empty-export"))
        self.assertEqual(report["verdict"], "FAIL")


class PolicyWaiverTests(unittest.TestCase):
    def drifted_export(self):
        export = healthy(); export.pop("declared_summary")
        export["features"][0]["current_bins"]["counts"] = \
            [10, 50, 200, 400, 340]
        export["features"][0].pop("declared_psi")
        # Keep declared moments consistent with the drifted bins
        # (midpoint mean ~70.1) so only the drift finding remains:
        # serving mean follows the bins, stds at the Popoviciu
        # bound keep skew at exactly the 0.5 limit.
        export["features"][0].update(serving_mean=70,
                                     training_std=50, serving_std=50)
        return export

    def waiver(self, **over):
        base = {"rule": "feature-drift", "subject_type": "feature",
                "subject_id": "age_years",
                "reason": "upstream pipeline migration finishes next week",
                "requested_by": "Alice Author",
                "approved_by": "Bob Reviewer",
                "expires_on": "2027-01-15"}
        base.update(over)
        return base

    def test_valid_waiver_never_clean_pass(self):
        report = evaluate(self.drifted_export(),
                          {"waivers": [self.waiver()]})
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")
        self.assertEqual(report["summary"]["waived"], 1)

    def test_waiver_self_approval_initial(self):
        report = evaluate(self.drifted_export(), {"waivers": [
            self.waiver(approved_by="A. Author")]})
        self.assertTrue(has(report, "waiver-invalid"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_waiver_homoglyph_self_approval(self):
        report = evaluate(self.drifted_export(), {"waivers": [
            self.waiver(approved_by="Аlice Author")]})  # Cyrillic А
        self.assertTrue(has(report, "waiver-invalid"))

    def test_waiver_filler_reason(self):
        report = evaluate(self.drifted_export(), {"waivers": [
            self.waiver(reason="foo bar baz qux")]})
        self.assertTrue(has(report, "waiver-invalid"))

    def test_waiver_expired_and_too_long(self):
        for expiry in ("2026-12-20", "2027-12-31", "20-01-2027",
                       "2027-02-30"):
            report = evaluate(self.drifted_export(), {"waivers": [
                self.waiver(expires_on=expiry)]})
            self.assertTrue(has(report, "waiver-invalid"), expiry)

    def test_waiver_integrity_rule_rejected(self):
        report = evaluate(self.drifted_export(), {"waivers": [
            self.waiver(rule="label-leakage")]})
        self.assertTrue(has(report, "waiver-invalid"))

    def test_waiver_unknown_rule_and_field(self):
        report = evaluate(self.drifted_export(), {"waivers": [
            self.waiver(rule="nope", extra=1)]})
        self.assertTrue(has(report, "waiver-invalid"))

    def test_waiver_wrong_subject_unused(self):
        report = evaluate(self.drifted_export(), {"waivers": [
            self.waiver(subject_id="other_feature")]})
        self.assertTrue(has(report, "waiver-unused"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_one_waiver_one_finding(self):
        export = self.drifted_export()
        export["features"][0]["freshness_hours"] = 999
        report = evaluate(export, {"waivers": [self.waiver()]})
        self.assertEqual(report["summary"]["waived"], 1)
        self.assertEqual(report["verdict"], "FAIL")  # staleness remains

    def test_embedded_policy_weakening_clamped(self):
        export = self.drifted_export()
        export["policy"] = {"psi_fail": 99}
        report = evaluate(export)
        self.assertTrue(has(report, "policy-hard-floor", "psi_fail"))
        self.assertTrue(has(report, "feature-drift"))

    def test_policy_file_overrides_embedded(self):
        export = self.drifted_export()
        export["policy"] = {"psi_fail": 0.5}
        report = evaluate(export, {"psi_fail": 0.25, "waivers": []})
        self.assertEqual(report["policy_source"], "file")
        self.assertTrue(has(report, "feature-drift"))

    def test_warn_above_fail_clamped(self):
        report = evaluate(healthy(), {"psi_warn": 0.9, "psi_fail": 0.25})
        self.assertTrue(has(report, "policy-hard-floor", "psi_warn"))

    def test_invalid_policy_file_is_input_error(self):
        with self.assertRaises(g.InputError):
            evaluate(healthy(), {"psi_fail": "high"})
        with self.assertRaises(g.InputError):
            evaluate(healthy(), {"unknown_key": 1})

    def test_embedded_policy_malformed_finding(self):
        export = healthy()
        export["policy"] = {"psi_fail": "high", "mystery": 1}
        self.assertTrue(has(evaluate(export), "policy-validation"))


class FingerprintMaskingTests(unittest.TestCase):
    def test_fingerprint_stable_and_order_insensitive(self):
        a = evaluate(healthy())["fingerprint"]
        export = healthy()
        export["features"] = list(reversed(export["features"]))
        export["generated_at"] = "2026-12-20T11:00:00Z"
        self.assertEqual(a, evaluate(export)["fingerprint"])

    def test_fingerprint_changes_with_data(self):
        export = healthy()
        export["features"][0]["current_bins"]["counts"][0] += 1
        self.assertNotEqual(evaluate(healthy())["fingerprint"],
                            evaluate(export)["fingerprint"])

    def test_fingerprint_changes_with_weakening_attempt(self):
        a = evaluate(healthy())["fingerprint"]
        b = evaluate(healthy(), {"psi_fail": 99})["fingerprint"]
        self.assertNotEqual(a, b)

    def test_fingerprint_waiver_order_insensitive(self):
        w1 = {"rule": "feature-drift", "subject_type": "feature",
              "subject_id": "x", "reason": "upstream migration pending",
              "requested_by": "A One", "approved_by": "B Two",
              "expires_on": "2027-01-15"}
        w2 = dict(w1, subject_id="y")
        a = evaluate(healthy(), {"waivers": [w1, w2]})["fingerprint"]
        b = evaluate(healthy(), {"waivers": [w2, w1]})["fingerprint"]
        self.assertEqual(a, b)

    def test_masked_hides_identifiers(self):
        report = g.mask_report(evaluate(copy.deepcopy(BREAKING)))
        blob = json.dumps(report)
        for secret in ("age_years", '"channel"', "segment-a", "tiny.segment",
                       "brand.new.feature", "churn-model", "Alice Author",
                       "prod-eu.secret", "unknown_exporter_field",
                       "ghost.feature", "sha256:aaa111"):
            self.assertNotIn(secret, blob, secret)
        self.assertEqual(report["fingerprint"], "masked")
        # boundary-aware: structural "alert_channel" is not corrupted
        self.assertIn("alert_channel", blob)
        self.assertEqual(report["verdict"], "FAIL")

    def test_masked_structural_keys_uncorrupted(self):
        export = healthy()
        export["features"][0]["feature_id"] = "verdict"
        export["release"]["monitoring"]["monitored_feature_ids"][0] = \
            "verdict"
        report = g.mask_report(evaluate(export))
        self.assertIn("verdict", report)
        self.assertEqual(report["verdict"], "PASS")
        self.assertIn("findings", report)

    def test_masked_dotted_and_escaped(self):
        export = healthy()
        export["features"][0]["feature_id"] = "a.b.c.d.e"
        export["release"]["monitoring"]["monitored_feature_ids"][0] = \
            "a.b.c.d.e"
        export["weird\\field"] = 1
        report = g.mask_report(evaluate(export))
        blob = json.dumps(report)
        self.assertNotIn("a.b.c.d.e", blob)
        self.assertNotIn("weird", blob)


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "ml_drift_guard.py"),
             *args], capture_output=True, text=True)

    def write_tmp(self, content):
        tmp = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False)
        tmp.write(content if isinstance(content, str)
                  else json.dumps(content))
        tmp.close()
        return tmp.name

    def test_healthy_exit_0(self):
        result = self.run_cli("check", str(ROOT / "examples" / "healthy.json"),
                              "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(result.returncode, 0)
        self.assertIn("PASS", result.stdout)

    def test_breaking_exit_1(self):
        result = self.run_cli("check",
                              str(ROOT / "examples" / "breaking.json"),
                              "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL", result.stdout)

    def test_json_and_md_formats(self):
        result = self.run_cli("check", str(ROOT / "examples" / "healthy.json"),
                              "--now", "2026-12-20T12:00:00Z",
                              "--format", "json")
        self.assertEqual(json.loads(result.stdout)["verdict"], "PASS")
        result = self.run_cli("check", str(ROOT / "examples" / "healthy.json"),
                              "--now", "2026-12-20T12:00:00Z",
                              "--format", "md")
        self.assertTrue(result.stdout.startswith("# "))

    def test_masked_cli(self):
        result = self.run_cli("check",
                              str(ROOT / "examples" / "breaking.json"),
                              "--now", "2026-12-20T12:00:00Z", "--masked")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("age_years", result.stdout)
        self.assertIn("masked", result.stdout)

    def test_explain(self):
        result = self.run_cli("explain", "label-leakage")
        self.assertEqual(result.returncode, 0)
        self.assertIn("unwaivable", result.stdout)
        self.assertEqual(self.run_cli("explain", "nope").returncode, 2)

    def test_fingerprint_cli(self):
        result = self.run_cli("fingerprint",
                              str(ROOT / "examples" / "healthy.json"))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(result.stdout.strip()), 64)
        masked = self.run_cli("fingerprint",
                              str(ROOT / "examples" / "healthy.json"),
                              "--masked")
        self.assertEqual(masked.stdout.strip(), "masked")

    def test_invalid_json_exit_2(self):
        path = self.write_tmp("{not json")
        result = self.run_cli("check", path)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)

    def test_duplicate_keys_exit_2(self):
        path = self.write_tmp('{"a": 1, "a": 2}')
        self.assertEqual(self.run_cli("check", path).returncode, 2)

    def test_nan_and_huge_int_exit_2(self):
        for content in ('{"x": NaN}', '{"x": 1e999}',
                        '{"x": ' + "9" * 5000 + "}",
                        '{"x": 10000000000000000000}'):
            path = self.write_tmp(content)
            result = self.run_cli("check", path)
            self.assertEqual(result.returncode, 2, content[:30])
            self.assertNotIn("Traceback", result.stderr)

    def test_deep_nesting_exit_2(self):
        path = self.write_tmp("[" * 150 + "]" * 150)
        self.assertEqual(self.run_cli("check", path).returncode, 2)

    def test_missing_file_exit_2(self):
        self.assertEqual(self.run_cli("check", "/nonexistent.json")
                         .returncode, 2)

    def test_naive_now_exit_2(self):
        result = self.run_cli("check", str(ROOT / "examples" / "healthy.json"),
                              "--now", "2026-12-20T12:00:00")
        self.assertEqual(result.returncode, 2)

    def test_top_level_not_object_exit_2(self):
        path = self.write_tmp("[1,2,3]")
        self.assertEqual(self.run_cli("check", path).returncode, 2)

    def test_policy_file_cli(self):
        policy = self.write_tmp({"waivers": []})
        result = self.run_cli("check", str(ROOT / "examples" / "healthy.json"),
                              "--policy", policy,
                              "--now", "2026-12-20T12:00:00Z")
        self.assertEqual(result.returncode, 0)
        self.assertIn("policy source: file", result.stdout)

    def test_masked_unknown_policy_field_not_echoed(self):
        policy = self.write_tmp({"secret_field_name": 1})
        result = self.run_cli("check", str(ROOT / "examples" / "healthy.json"),
                              "--policy", policy, "--masked")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("secret_field_name", result.stderr)

class RequiredEvidenceTests(unittest.TestCase):
    """v1.1.0: omitted evidence never earns a clean PASS."""

    def mutate(self, fn):
        export = healthy()
        fn(export)
        return evaluate(export)

    def test_windows_omitted_fail(self):
        for key in ("reference_window", "current_window",
                    "evaluation_window"):
            report = self.mutate(lambda e, k=key: e.pop(k))
            self.assertTrue(has(report, "missing-evidence", key), key)
            self.assertEqual(report["verdict"], "FAIL", key)

    def test_window_fields_omitted_fail(self):
        for field in ("start", "end", "row_count"):
            report = self.mutate(
                lambda e, f=field: e["current_window"].pop(f))
            self.assertTrue(has(report, "missing-evidence",
                                f"current_window.{field}"), field)
            self.assertEqual(report["verdict"], "FAIL", field)

    def test_skew_omitted_fails(self):
        report = self.mutate(lambda e: e.pop("skew"))
        self.assertTrue(has(report, "missing-evidence", "skew"))
        self.assertEqual(report["verdict"], "FAIL")
        report = self.mutate(
            lambda e: e["skew"].pop("serving_schema_hash"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_feature_stripped_not_clean(self):
        def strip(e):
            feat = e["features"][0]
            for key in list(feat):
                if key not in ("feature_id", "type", "reference_bins",
                               "current_bins"):
                    feat.pop(key)
        report = self.mutate(strip)
        self.assertNotEqual(report["verdict"], "PASS")
        self.assertTrue(has(report, "missing-evidence", "age_years"))

    def test_data_quality_fields_omitted_fail(self):
        for field in ("label_maturity_rate", "label_delay_hours",
                      "evaluation_age_hours", "train_test_overlap_count",
                      "duplicate_rows_across_splits",
                      "preprocessing_fit_on_full_data", "training_end",
                      "test_start", "missing_label_rate", "train_rows",
                      "test_rows", "eval_rows",
                      "reference_positive_label_rate",
                      "current_positive_label_rate"):
            report = self.mutate(
                lambda e, f=field: e["data_quality"].pop(f))
            self.assertTrue(has(report, "missing-evidence", field),
                            field)
            self.assertEqual(report["verdict"], "FAIL", field)

    def test_baseline_omitted_warns(self):
        report = self.mutate(
            lambda e: e["performance"].pop("baseline_confusion"))
        self.assertTrue(has(report, "missing-evidence",
                            "baseline_confusion"))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_slope_intercept_omitted_warn(self):
        report = self.mutate(lambda e: (
            e["performance"].pop("calibration_slope"),
            e["performance"].pop("calibration_intercept")))
        self.assertTrue(has(report, "missing-evidence",
                            "calibration_slope"))
        self.assertTrue(has(report, "missing-evidence",
                            "calibration_intercept"))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_declared_summary_omitted_or_empty_warns(self):
        for fn in (lambda e: e.pop("declared_summary"),
                   lambda e: e.update(declared_summary={}),
                   lambda e: e["declared_summary"].pop("accuracy")):
            report = self.mutate(fn)
            self.assertTrue(has(report, "missing-evidence"))
            self.assertNotEqual(report["verdict"], "PASS")

    def test_single_feature_warns(self):
        def fn(e):
            e["features"] = e["features"][:1]
            e["release"]["monitoring"]["monitored_feature_ids"] = [
                "age_years"]
            e.pop("declared_summary")
        report = self.mutate(fn)
        self.assertTrue(has(report, "missing-evidence", "features"))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_availability_omitted_fails(self):
        def fn(e):
            e["features"][0].update(importance=0.49,
                                    univariate_auc=0.97)
            e["features"][0].pop("available_at_prediction")
        report = self.mutate(fn)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertTrue(has(report, "missing-evidence", "age_years"))

    def test_importance_omitted_high_auc_fails(self):
        def fn(e):
            e["features"][0].pop("importance")
            e["features"][0]["univariate_auc"] = 0.995
        report = self.mutate(fn)
        self.assertEqual(report["verdict"], "FAIL")

    def test_importance_omitted_alone_warns(self):
        report = self.mutate(lambda e: e["features"][0].pop(
            "importance"))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_environment_baseline_model_author_omitted_warn(self):
        for fn in (lambda e: e.pop("environment"),
                   lambda e: e.pop("baseline_model"),
                   lambda e: e["model"].pop("author"),
                   lambda e: e["model"].pop("trained_at")):
            self.assertNotEqual(self.mutate(fn)["verdict"], "PASS")

    def test_score_fields_omitted_warn(self):
        for field in ("reference_mean", "current_mean",
                      "reference_positive_rate",
                      "current_positive_rate", "reference_quantiles",
                      "current_quantiles"):
            report = self.mutate(
                lambda e, f=field: e["score_distribution"].pop(f))
            self.assertTrue(has(report, "missing-evidence",
                                "score_distribution"), field)
            self.assertNotEqual(report["verdict"], "PASS", field)

    def test_segment_row_count_and_monitored_ids_omitted_warn(self):
        report = self.mutate(
            lambda e: e["performance"]["segments"][0].pop("row_count"))
        self.assertNotEqual(report["verdict"], "PASS")
        report = self.mutate(lambda e: e["release"]["monitoring"].pop(
            "monitored_feature_ids"))
        self.assertTrue(has(report, "missing-evidence",
                            "monitored_feature_ids"))


class TokenEvidenceTests(unittest.TestCase):
    def mutate(self, fn):
        export = healthy()
        export.pop("declared_summary")
        fn(export)
        return evaluate(export)

    def test_calibration_one_row_fails(self):
        report = self.mutate(lambda e: e["performance"].update(
            calibration_bins=[{"count": 1, "mean_predicted": 0.5,
                               "observed_rate": 0.5}]))
        self.assertTrue(has(report, "insufficient-evidence",
                            "calibration_bins"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_calibration_fraction_warn_band(self):
        report = self.mutate(lambda e: e["performance"].update(
            calibration_bins=[
                {"count": 300, "mean_predicted": p, "observed_rate": o}
                for p, o in ((0.1, 0.11), (0.3, 0.29), (0.6, 0.61),
                             (0.9, 0.89))]))
        self.assertTrue(has(report, "insufficient-evidence",
                            "calibration_bins"))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_calibration_two_bins_warns(self):
        report = self.mutate(lambda e: e["performance"].update(
            calibration_bins=[
                {"count": 1000, "mean_predicted": 0.25,
                 "observed_rate": 0.25},
                {"count": 1000, "mean_predicted": 0.75,
                 "observed_rate": 0.75}]))
        self.assertTrue(has(report, "insufficient-evidence",
                            "calibration_bins"))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_shadow_token_fails(self):
        def fn(e):
            e["release"].pop("canary")
            e["release"]["shadow"] = {"duration_hours": 0.001,
                                      "row_count": 1,
                                      "score_mean_delta": 0}
        report = self.mutate(fn)
        self.assertTrue(has(report, "canary-evidence", "shadow_duration"))
        self.assertTrue(has(report, "canary-evidence", "shadow_rows"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_shadow_delta_omitted_fails(self):
        def fn(e):
            e["release"].pop("canary")
            e["release"]["shadow"] = {"duration_hours": 48,
                                      "row_count": 10000}
        report = self.mutate(fn)
        self.assertTrue(has(report, "canary-evidence", "shadow_delta"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_shadow_token_beside_canary_fails(self):
        report = self.mutate(lambda e: e["release"].update(shadow={
            "duration_hours": 0.001, "row_count": 1,
            "score_mean_delta": 0}))
        self.assertEqual(report["verdict"], "FAIL")

    def test_canary_rows_token_fails(self):
        report = self.mutate(lambda e: e["release"]["canary"].update(
            row_count=1))
        self.assertTrue(has(report, "canary-evidence", "canary_rows"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_canary_error_latency_pairs_required(self):
        for keys in (("error_rate", "latency_p95_ms"),
                     ("baseline_error_rate",
                      "baseline_latency_p95_ms")):
            def fn(e, ks=keys):
                for k in ks:
                    e["release"]["canary"].pop(k)
            report = self.mutate(fn)
            self.assertTrue(has(report, "canary-evidence",
                                "canary_error"), keys)
            self.assertTrue(has(report, "canary-evidence",
                                "canary_latency"), keys)
            self.assertEqual(report["verdict"], "FAIL", keys)

    def test_canary_extreme_without_baseline_fails(self):
        def fn(e):
            e["release"]["canary"].update(error_rate=0.99,
                                          latency_p95_ms=999999)
            e["release"]["canary"].pop("baseline_error_rate")
            e["release"]["canary"].pop("baseline_latency_p95_ms")
        self.assertEqual(self.mutate(fn)["verdict"], "FAIL")

    def test_cdf_single_point_fails(self):
        report = self.mutate(lambda e: e["features"][0].update(
            reference_cdf=[{"x": 0, "cdf": 0.5}],
            current_cdf=[{"x": 0, "cdf": 0.5}]))
        self.assertTrue(has(report, "insufficient-evidence",
                            "age_years"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_cdf_truncated_fails(self):
        points = [{"x": i, "cdf": 0.1 * i} for i in range(6)]
        report = self.mutate(lambda e: e["features"][0].update(
            reference_cdf=points, current_cdf=points))
        self.assertTrue(has(report, "insufficient-evidence",
                            "age_years"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_sample_too_small_fails(self):
        report = self.mutate(lambda e: e["features"][0].update(
            reference_sample=[1.0], current_sample=[1.0]))
        self.assertTrue(has(report, "insufficient-evidence",
                            "age_years"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_single_bin_feature_fails(self):
        report = self.mutate(lambda e: e["features"][0].update(
            reference_bins={"bin_edges": [0, 100], "counts": [1000]},
            current_bins={"bin_edges": [0, 100], "counts": [1000]}))
        self.assertTrue(has(report, "insufficient-evidence",
                            "age_years"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_bin_total_token_vs_window_fails(self):
        bins = {"bin_edges": [0, 20, 40, 60, 80, 100],
                "counts": [1, 1, 1, 1, 1]}
        report = self.mutate(lambda e: e["features"][0].update(
            reference_bins=copy.deepcopy(bins),
            current_bins=copy.deepcopy(bins)))
        self.assertTrue(has(report, "insufficient-evidence",
                            "age_years"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_score_bin_total_token_fails(self):
        bins = {"bin_edges": [0, 0.2, 0.4, 0.6, 0.8, 1.0],
                "counts": [1, 1, 1, 1, 1]}
        report = self.mutate(lambda e: e["score_distribution"].update(
            reference_bins=copy.deepcopy(bins),
            current_bins=copy.deepcopy(bins)))
        self.assertTrue(has(report, "insufficient-evidence",
                            "score_distribution"))


class CrossConsistencyTests(unittest.TestCase):
    def mutate(self, fn):
        export = healthy()
        export.pop("declared_summary")
        fn(export)
        return evaluate(export)

    def test_segment_sum_vs_eval(self):
        report = self.mutate(
            lambda e: e["performance"]["segments"][0].update(
                confusion={"tp": 800, "fp": 100, "tn": 900, "fn": 200},
                row_count=2000))
        self.assertTrue(has(report, "cross-consistency", "segments"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_calibration_prevalence_vs_confusion(self):
        report = self.mutate(lambda e: e["performance"].update(
            calibration_bins=[{"count": 500, "mean_predicted": 0.01,
                               "observed_rate": 0.01}] * 4))
        self.assertTrue(has(report, "cross-consistency",
                            "calibration_prevalence"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_calibration_total_exceeds_eval(self):
        report = self.mutate(lambda e: e["performance"].update(
            calibration_bins=[
                {"count": 1000, "mean_predicted": p, "observed_rate": o}
                for p, o in ((0.1, 0.11), (0.3, 0.29), (0.6, 0.61),
                             (0.9, 0.89))]))
        self.assertTrue(has(report, "cross-consistency",
                            "calibration_bins"))

    def test_bin_total_exceeds_window(self):
        report = self.mutate(
            lambda e: e["features"][0]["reference_bins"].update(
                counts=[20000, 30000, 30000, 15000, 5000]))
        self.assertTrue(has(report, "cross-consistency", "age_years"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_score_mean_positive_vs_bins(self):
        report = self.mutate(lambda e: e["score_distribution"].update(
            current_mean=0.99, current_positive_rate=0.99))
        self.assertTrue(has(report, "cross-consistency",
                            "score_current_mean_vs_bins"))
        self.assertTrue(has(
            report, "cross-consistency",
            "score_current_positive_rate_vs_bins"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_prevalence_vs_label_rate(self):
        report = self.mutate(lambda e: e["data_quality"].update(
            reference_positive_label_rate=0.05,
            current_positive_label_rate=0.05))
        self.assertTrue(has(report, "cross-consistency",
                            "current_positive_label_rate"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_future_windows_fail(self):
        def fn(e):
            for key in ("reference_window", "current_window",
                        "evaluation_window"):
                e[key].update(start="2027-01-01T00:00:00Z",
                              end="2027-02-01T00:00:00Z")
        report = self.mutate(fn)
        self.assertTrue(has(report, "window-inconsistency"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_trained_at_future_fails(self):
        report = self.mutate(lambda e: e["model"].update(
            trained_at="2027-01-01T00:00:00Z"))
        self.assertTrue(has(report, "cross-consistency", "trained_at"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_approval_before_training_fails(self):
        report = self.mutate(lambda e: e["release"]["approval"].update(
            approved_at="2026-12-01T00:00:00Z"))
        self.assertTrue(has(report, "release-approval",
                            "approval_before_training"))

    def test_eval_window_before_training_end_fails(self):
        report = self.mutate(lambda e: e["evaluation_window"].update(
            start="2026-11-01T00:00:00Z", end="2026-11-20T00:00:00Z"))
        self.assertTrue(has(report, "temporal-leakage",
                            "training_vs_evaluation"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_window_row_counts_token_fail(self):
        def fn(e):
            for key in ("reference_window", "current_window",
                        "evaluation_window"):
                e[key]["row_count"] = 5
        self.assertEqual(self.mutate(fn)["verdict"], "FAIL")

    def test_train_test_rows_zero_fail(self):
        report = self.mutate(lambda e: e["data_quality"].update(
            train_rows=0, test_rows=0))
        self.assertTrue(has(report, "data-quality", "train_rows"))
        self.assertTrue(has(report, "data-quality", "test_rows"))

    def test_feature_in_neither_window_fails(self):
        report = self.mutate(lambda e: e["features"][0].update(
            in_reference=False, in_current=False))
        self.assertTrue(has(report, "cross-consistency", "age_years"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_type_contradicts_reference_current(self):
        report = self.mutate(lambda e: e["features"][0].update(
            reference_type="categorical", current_type="categorical"))
        self.assertTrue(has(report, "cross-consistency", "age_years"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_numeric_only_categories_fails(self):
        def fn(e):
            feat = e["features"][0]
            feat.pop("reference_bins"); feat.pop("current_bins")
            feat.pop("declared_psi")
            feat["categories"] = [
                {"category": "a", "reference_count": 500,
                 "current_count": 500},
                {"category": "b", "reference_count": 500,
                 "current_count": 500}]
        report = self.mutate(fn)
        self.assertTrue(has(report, "cross-consistency", "age_years"))

    def test_categorical_only_bins_fails(self):
        def fn(e):
            feat = e["features"][2]
            feat.pop("categories"); feat.pop("declared_psi")
            bins = {"bin_edges": [0, 1, 2, 3, 4], "counts": [250] * 4}
            feat["reference_bins"] = copy.deepcopy(bins)
            feat["current_bins"] = copy.deepcopy(bins)
        report = self.mutate(fn)
        self.assertTrue(has(report, "cross-consistency", "channel"))


class V120RegressionTests(unittest.TestCase):
    """v1.2.0: evidence/moment/window/segment/identity consistency."""

    def mutate(self, fn):
        export = healthy()
        fn(export)
        return evaluate(export)

    # Finding 1: evidence totals vs missing rate
    def test_missing_rate_contradicts_bin_totals(self):
        report = self.mutate(lambda e: e["features"][0].update(
            reference_missing_rate=0.99, current_missing_rate=0.99))
        self.assertTrue(has(report, "cross-consistency", "age_years"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_missing_rate_contradicts_category_totals(self):
        report = self.mutate(lambda e: e["features"][2].update(
            reference_missing_rate=0.99, current_missing_rate=0.99))
        self.assertTrue(has(report, "cross-consistency", "channel"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_missing_rate_contradicts_sample_size(self):
        def fn(e):
            e["features"][0].update(
                reference_missing_rate=0.99,
                reference_sample=[45.0] * 600)
        self.assertTrue(has(self.mutate(fn), "cross-consistency",
                            "age_years"))

    # Finding 2: mean/std vs bin support
    def test_mean_outside_bin_support_fails(self):
        report = self.mutate(lambda e: e["features"][0].update(
            training_mean=9999, serving_mean=9999))
        self.assertTrue(has(report, "cross-consistency", "age_years"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_std_above_popoviciu_bound_fails(self):
        # Support width 100 -> std <= 50 (plus tolerance); 10000 and
        # even 60 are implausible and must not hide serving shift.
        for std in (10000, 60):
            report = self.mutate(lambda e, s=std: e["features"][0]
                                 .update(training_std=s,
                                         serving_std=s))
            self.assertTrue(has(report, "cross-consistency",
                                "age_years"), std)
            self.assertEqual(report["verdict"], "FAIL", std)

    def test_mean_far_from_bin_midpoint_fails(self):
        report = self.mutate(lambda e: e["features"][0].update(
            serving_mean=95))
        self.assertTrue(has(report, "cross-consistency", "age_years"))

    # Finding 3: samples/CDF vs declared moments
    def test_feature_sample_mean_contradicts_declared(self):
        report = self.mutate(lambda e: e["features"][0].update(
            reference_sample=[0.0] * 600,
            current_sample=[0.0] * 600))
        self.assertTrue(has(report, "cross-consistency", "age_years"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_consistent_feature_sample_stays_clean(self):
        def fn(e):
            e["features"][0].update(
                reference_sample=[35.0, 45.0, 55.0] * 200,
                current_sample=[35.0, 45.0, 55.0] * 200)
        report = self.mutate(fn)
        self.assertEqual(report["verdict"], "PASS", report["findings"])

    def test_score_sample_contradicts_declared(self):
        report = self.mutate(lambda e: e["score_distribution"].update(
            reference_sample=[0.9] * 600,
            current_sample=[0.9] * 600))
        for subject in ("score_reference_sample_mean",
                        "score_reference_sample_positive_rate",
                        "score_reference_sample_p50",
                        "score_current_sample_mean"):
            self.assertTrue(has(report, "cross-consistency", subject),
                            subject)
        self.assertEqual(report["verdict"], "FAIL")

    def test_consistent_score_sample_stays_clean(self):
        sample = ([0.1] * 294 + [0.28] * 6 + [0.35] * 120
                  + [0.72] * 120 + [0.8] * 48 + [0.95] * 12)
        report = self.mutate(lambda e: e["score_distribution"].update(
            reference_sample=list(sample),
            current_sample=list(sample)))
        self.assertEqual(report["verdict"], "PASS", report["findings"])

    def test_cdf_mass_contradicts_declared_mean(self):
        points = [{"x": x, "cdf": c} for x, c in
                  [(0, 0), (25, 0), (50, 0), (75, 0), (100, 1)]]
        report = self.mutate(lambda e: e["features"][0].update(
            reference_cdf=copy.deepcopy(points),
            current_cdf=copy.deepcopy(points)))
        self.assertTrue(has(report, "cross-consistency", "age_years"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_cdf_mean_bounds_math(self):
        # Mass 0.5 in (0,10], 0.5 in (10,20]: mean in [5, 15].
        self.assertEqual(g.cdf_mean_bounds(
            [(0, 0.0), (10, 0.5), (20, 1.0)]), (5.0, 15.0))
        self.assertEqual(g.sample_quantile([1, 2, 3, 4], 0.5), 2)
        mean, std = g.sample_mean_std([2.0, 4.0])
        self.assertEqual((mean, std), (3.0, 1.0))

    # Finding 4: token sample/CDF evidence, degenerate samples
    def test_token_feature_sample_warns_not_clean(self):
        def fn(e):
            feat = e["features"][0]
            feat.pop("reference_bins"); feat.pop("current_bins")
            feat.pop("declared_psi")
            feat.update(reference_sample=[45.0] * 30,
                        current_sample=[45.0] * 30)
            e.pop("declared_summary")
        report = self.mutate(fn)
        self.assertTrue(any(
            f["rule"] == "insufficient-evidence"
            and f["severity"] == "warn" for f in report["findings"]))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_token_cdf_warns_not_clean(self):
        points = [{"x": x, "cdf": c} for x, c in
                  [(0, 0), (25, 0.25), (50, 0.5), (75, 0.75),
                   (100, 1)]]
        def fn(e):
            feat = e["features"][0]
            feat.pop("reference_bins"); feat.pop("current_bins")
            feat.pop("declared_psi")
            feat.update(reference_cdf=copy.deepcopy(points),
                        current_cdf=copy.deepcopy(points))
            e.pop("declared_summary")
        report = self.mutate(fn)
        self.assertTrue(any(
            f["rule"] == "insufficient-evidence"
            and f["severity"] == "warn" for f in report["findings"]))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_token_constant_score_sample_not_clean(self):
        def fn(e):
            e["score_distribution"].pop("reference_bins")
            e["score_distribution"].pop("current_bins")
            e["score_distribution"].update(
                reference_sample=[0.32] * 30,
                current_sample=[0.325] * 30)
        report = self.mutate(fn)
        self.assertTrue(has(report, "insufficient-evidence",
                            "score_distribution"))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_degenerate_sample_warns_even_when_large(self):
        report = self.mutate(lambda e: e["features"][0].update(
            reference_sample=[45.0] * 600,
            current_sample=[45.5] * 600))
        self.assertTrue(any(
            f["rule"] == "insufficient-evidence"
            and "degenerate" in f["message"]
            for f in report["findings"]))
        self.assertNotEqual(report["verdict"], "PASS")

    # Finding 5: identical / overlapping windows
    def test_identical_windows_fail(self):
        report = self.mutate(lambda e: e.update(
            current_window=copy.deepcopy(e["reference_window"])))
        self.assertTrue(has(report, "window-inconsistency",
                            "current_window"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_overlapping_windows_fail(self):
        report = self.mutate(lambda e: e["current_window"].update(
            start="2026-11-15T00:00:00Z"))
        self.assertTrue(has(report, "window-inconsistency",
                            "current_window"))
        self.assertEqual(report["verdict"], "FAIL")

    # Finding 6: single segment
    def test_single_segment_warns_not_clean(self):
        def fn(e):
            e["performance"]["segments"] = [{
                "segment_id": "only",
                "confusion": copy.deepcopy(
                    e["performance"]["confusion"]),
                "row_count": 2000}]
            e["declared_summary"]["segment_count"] = 1
        report = self.mutate(fn)
        self.assertTrue(has(report, "small-segment", "segments"))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    # Finding 7: diminutive self-approval
    def test_diminutive_same_person(self):
        for a, b in [("Al", "Alice Author"),
                     ("Al Smith", "Alice Smith"),
                     ("Alice Smith", "Al"),
                     ("Jo Smith", "Joseph Smith")]:
            self.assertTrue(g.same_person(a, b), (a, b))

    def test_longer_prefix_names_stay_distinct(self):
        for a, b in [("Ann Smith", "Anna Smith"),
                     ("Chris Smith", "Christopher Smith"),
                     ("Al Jones", "Alice Smith"),
                     ("Ann", "Anna"), ("Chris", "Christopher")]:
            self.assertFalse(g.same_person(a, b), (a, b))

    def test_diminutive_approver_is_self_approval(self):
        report = self.mutate(lambda e: e["release"]["approval"]
                             .update(approver="Al"))
        self.assertTrue(has(report, "release-approval", "approval"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_diminutive_waiver_approver_invalid(self):
        export = healthy(); export.pop("declared_summary")
        export["features"][0]["current_bins"]["counts"] = \
            [10, 50, 200, 400, 340]
        export["features"][0].pop("declared_psi")
        export["features"][0].update(serving_mean=70,
                                     training_std=50, serving_std=50)
        waiver = {"rule": "feature-drift", "subject_type": "feature",
                  "subject_id": "age_years",
                  "reason": "upstream pipeline migration finishes "
                            "next week",
                  "requested_by": "Alice Smith",
                  "approved_by": "Al Smith",
                  "expires_on": "2027-01-15"}
        report = evaluate(export, {"waivers": [waiver]})
        self.assertTrue(has(report, "waiver-invalid"))
        self.assertEqual(report["verdict"], "FAIL")

    # Finding 8: declared_psi omission + wired policy keys
    def test_declared_psi_omitted_warns(self):
        report = self.mutate(lambda e: [f.pop("declared_psi")
                                        for f in e["features"]])
        for fid in ("age_years", "monthly_income", "channel",
                    "tenure_months"):
            self.assertTrue(has(report, "missing-evidence", fid), fid)
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_leakage_alone_thresholds_wired(self):
        for update in ({"univariate_auc": 0.995},
                       {"correlation": -0.995}):
            report = self.mutate(
                lambda e, u=update: e["features"][0].update(**u))
            self.assertTrue(any(
                f["rule"] == "label-leakage"
                and f["severity"] == "fail"
                for f in report["findings"]), update)
        report = self.mutate(lambda e: e["features"][0].update(
            univariate_auc=0.985))
        self.assertTrue(any(
            f["rule"] == "label-leakage" and f["severity"] == "warn"
            for f in report["findings"]))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_canary_absolute_caps_and_share_rows_wired(self):
        report = self.mutate(lambda e: e["release"]["canary"].update(
            error_rate=0.2, baseline_error_rate=0.19))
        self.assertTrue(has(report, "canary-evidence",
                            "canary_error_rate"))
        report = self.mutate(lambda e: e["release"]["canary"].update(
            latency_p95_ms=9000, baseline_latency_p95_ms=8000))
        self.assertTrue(has(report, "canary-evidence",
                            "canary_latency_p95"))
        report = self.mutate(lambda e: e["release"]["canary"].update(
            row_count=5000))
        self.assertTrue(has(report, "canary-evidence",
                            "canary_share_rows"))

    def test_min_train_test_rows_wired(self):
        report = self.mutate(lambda e: e["data_quality"].update(
            train_rows=100, test_rows=50))
        self.assertTrue(has(report, "data-quality", "train_rows"))
        self.assertTrue(has(report, "data-quality", "test_rows"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_docs_registry_template_sync(self):
        protocol = (ROOT / "docs" / "protocol.md").read_text()
        catalog = protocol.split("## Rule catalog")[1] \
            .split("Some rules escalate")[0]
        catalog_rules = {line.split("`")[1] for line in
                         catalog.splitlines()
                         if line.startswith("| `")}
        self.assertEqual(catalog_rules, set(g.RULES))
        policy_section = protocol.split("## Policy")[1] \
            .split("## Waivers")[0]
        policy_keys = {line.split("`")[1] for line in
                       policy_section.splitlines()
                       if line.startswith("| `")}
        self.assertEqual(policy_keys, set(g.DEFAULT_POLICY))
        template = json.loads(
            (ROOT / "templates" / "policy-template.json").read_text())
        self.assertEqual(template, g.DEFAULT_POLICY)
        for name in ("SKILL.md", "README.md", "docs/protocol.md",
                     "examples/walkthrough.md"):
            self.assertIn(g.VERSION, (ROOT / name).read_text(), name)
        for rule, (_, _, title, action) in g.RULES.items():
            self.assertTrue(title and action, rule)


class EmbeddedPolicyTests(unittest.TestCase):
    def test_embedded_weakening_warns(self):
        export = healthy()
        export["policy"] = {"psi_fail": 0.4}
        report = evaluate(export)
        self.assertTrue(has(report, "embedded-policy-weakening",
                            "psi_fail"))
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_embedded_stricter_or_default_no_warn(self):
        for policy in ({"psi_fail": 0.2}, {"psi_fail": 0.25},
                       {"min_accuracy": 0.8}):
            export = healthy()
            export["policy"] = policy
            self.assertEqual(evaluate(export)["verdict"], "PASS",
                             policy)

    def test_embedded_require_false_warns_and_downgrades(self):
        export = healthy()
        export["policy"] = {"require_canary": False}
        export["release"].pop("canary")
        report = evaluate(export)
        self.assertTrue(has(report, "embedded-policy-weakening",
                            "require_canary"))
        finding = [f for f in report["findings"]
                   if f["rule"] == "canary-evidence"][0]
        self.assertEqual(finding["severity"], "warn")
        self.assertNotEqual(report["verdict"], "PASS")

    def test_policy_file_weakening_within_floors_trusted(self):
        report = evaluate(healthy(), {"psi_fail": 0.4, "waivers": []})
        self.assertFalse(has(report, "embedded-policy-weakening"))
        self.assertEqual(report["verdict"], "PASS")

    def test_old_hard_bounds_now_clamp(self):
        export = healthy()
        export["policy"] = {"psi_fail": 1.0, "min_accuracy": 0.1,
                            "max_ece": 0.5,
                            "min_label_maturity_rate": 0.5,
                            "leakage_auc_threshold": 0.999,
                            "max_feature_freshness_hours": 8760,
                            "max_skew_std_units": 5,
                            "segment_min_rows": 10000}
        report = evaluate(export)
        for key in export["policy"]:
            self.assertTrue(has(report, "policy-hard-floor", key), key)
        self.assertEqual(report["verdict"], "FAIL")

    def test_terrible_model_at_bounds_fails(self):
        export = healthy()
        export.pop("declared_summary")
        export["policy"] = {
            "psi_fail": 0.5, "min_accuracy": 0.3, "min_recall": 0.3,
            "min_precision": 0.3, "min_f1": 0.3, "max_ece": 0.25,
            "min_label_maturity_rate": 0.8,
            "max_missing_label_rate": 0.5,
            "leakage_importance_threshold": 0.9,
            "leakage_auc_threshold": 0.99,
            "max_feature_freshness_hours": 720,
            "max_skew_std_units": 3, "calibration_slope_max": 2,
            "segment_min_rows": 1000}
        export["performance"]["confusion"] = {
            "tp": 100, "fp": 900, "tn": 100, "fn": 900}
        export["performance"]["calibration_bins"] = [
            {"count": 500, "mean_predicted": 0.1, "observed_rate": 0.5},
            {"count": 500, "mean_predicted": 0.3, "observed_rate": 0.7},
            {"count": 500, "mean_predicted": 0.6, "observed_rate": 0.2},
            {"count": 500, "mean_predicted": 0.9, "observed_rate": 0.5}]
        export["features"][0].update(importance=0.98,
                                     univariate_auc=0.998)
        report = evaluate(export)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertTrue(has(report, "embedded-policy-weakening"))


class BrierSkillTests(unittest.TestCase):
    def mutate_bins(self, bins):
        export = healthy()
        export.pop("declared_summary")
        export["performance"]["calibration_bins"] = bins
        return evaluate(export)

    def test_calibrated_uncertain_no_brier_fail(self):
        report = self.mutate_bins(
            [{"count": 500, "mean_predicted": 0.5,
              "observed_rate": 0.5}] * 4)
        self.assertFalse(any(
            f["rule"] == "calibration-error"
            and f["subject_id"] == "brier"
            and f["severity"] == "fail" for f in report["findings"]))
        self.assertTrue(has(report, "calibration-error", "brier_skill"))
        self.assertEqual(report["metrics"]["calibration"]["brier"],
                         0.25)
        self.assertEqual(
            report["metrics"]["calibration"]["brier_skill"], 0.0)

    def test_worse_than_prevalence_baseline_fails(self):
        report = self.mutate_bins([
            {"count": 500, "mean_predicted": 0.9, "observed_rate": 0.5},
            {"count": 500, "mean_predicted": 0.1, "observed_rate": 0.5},
            {"count": 500, "mean_predicted": 0.9, "observed_rate": 0.5},
            {"count": 500, "mean_predicted": 0.1, "observed_rate": 0.5}])
        finding = [f for f in report["findings"]
                   if f["rule"] == "calibration-error"
                   and f["subject_id"] == "brier"][0]
        self.assertEqual(finding["severity"], "fail")

    def test_low_prevalence_useless_warns(self):
        # Prevalence 0.01, constant p=0.01: brier == baseline, skill 0.
        export = healthy()
        export.pop("declared_summary")
        export["performance"]["confusion"] = {
            "tp": 16, "fp": 4, "tn": 1960, "fn": 20}
        export["performance"]["baseline_confusion"] = {
            "tp": 16, "fp": 4, "tn": 1960, "fn": 20}
        export["performance"]["segments"] = [
            {"segment_id": "segment-a",
             "confusion": {"tp": 8, "fp": 2, "tn": 980, "fn": 10},
             "row_count": 1000},
            {"segment_id": "segment-b",
             "confusion": {"tp": 8, "fp": 2, "tn": 980, "fn": 10},
             "row_count": 1000}]
        export["data_quality"].update(
            reference_positive_label_rate=0.018,
            current_positive_label_rate=0.018)
        export["performance"]["calibration_bins"] = [
            {"count": 500, "mean_predicted": 0.018,
             "observed_rate": 0.018}] * 4
        report = evaluate(export)
        self.assertTrue(has(report, "calibration-error", "brier_skill"))


class TokenStringAndMaskingTests(unittest.TestCase):
    def test_token_pins_and_people_fail(self):
        export = healthy()
        export["model"].update(artifact_hash="x",
                               training_data_snapshot_id="x",
                               code_commit="x")
        export["release"]["monitoring"].update(owner="x", on_call="x")
        export["release"]["approval"].update(
            approver="x", expires_at="2099-01-01T00:00:00Z")
        report = evaluate(export)
        for subject in ("artifact_hash", "training_data_snapshot_id",
                        "code_commit"):
            self.assertTrue(has(report, "artifact-pinning", subject),
                            subject)
        self.assertTrue(has(report, "monitoring-plan", "monitoring"))
        self.assertTrue(has(report, "release-approval", "approver"))
        self.assertTrue(has(report, "release-approval",
                            "approval_expiry_cap"))
        self.assertEqual(report["verdict"], "FAIL")

    def test_repeated_char_hash_fails(self):
        export = healthy()
        export["model"]["artifact_hash"] = "aaaaaaaaaaaa"
        self.assertTrue(has(evaluate(export), "artifact-pinning",
                            "artifact_hash"))

    def test_approval_expiry_cap_boundary(self):
        export = healthy()
        export["release"]["approval"]["expires_at"] = \
            "2027-06-17T00:00:00Z"  # 180 days after 2026-12-19
        self.assertFalse(has(evaluate(export), "release-approval",
                             "approval_expiry_cap"))
        export["release"]["approval"]["expires_at"] = \
            "2027-06-19T00:00:00Z"
        self.assertTrue(has(evaluate(export), "release-approval",
                            "approval_expiry_cap"))

    def test_masked_structural_valued_ids(self):
        for name in ("PASS", "FAIL", "feature-drift", "accuracy"):
            export = healthy()
            export.pop("declared_summary")
            export["features"][0]["feature_id"] = name
            export["release"]["monitoring"][
                "monitored_feature_ids"][0] = name
            export["performance"]["segments"][0]["segment_id"] = name
            export["features"][0]["current_bins"]["counts"] = [
                10, 50, 200, 400, 340]
            report = g.mask_report(evaluate(export))
            self.assertNotEqual(
                report["metrics"]["features"][0]["feature_id"], name)
            self.assertNotEqual(
                report["metrics"]["segments"][0]["segment_id"], name)
            for finding in report["findings"]:
                if finding["subject_type"] == "feature":
                    self.assertNotEqual(finding["subject_id"], name)
            for item in report["remediation"]:
                for subject in item["subjects"]:
                    self.assertNotEqual(subject, f"feature:{name}")
            self.assertIn(report["verdict"],
                          ("FAIL", "PASS_WITH_WARNINGS"))


class RegressionHonestyTests(unittest.TestCase):
    def test_abs_drop_warn_band(self):
        export = healthy()
        export.pop("declared_summary")
        export["performance"].update(
            confusion={"tp": 960, "fp": 40, "tn": 960, "fn": 40},
            baseline_confusion={"tp": 990, "fp": 10, "tn": 990,
                                "fn": 10})
        report = evaluate(export)
        self.assertTrue(has(report, "performance-regression-warn",
                            "accuracy"))
        self.assertFalse(has(report, "performance-regression"))
        self.assertNotEqual(report["verdict"], "PASS")

    def test_tiny_baseline_cannot_hard_fail(self):
        export = healthy()
        export["performance"]["baseline_confusion"] = {
            "tp": 2, "fp": 0, "tn": 2, "fn": 0}
        report = evaluate(export)
        self.assertTrue(has(report, "sample-size", "baseline"))
        self.assertFalse(has(report, "performance-regression"))
        self.assertNotEqual(report["verdict"], "FAIL")
        self.assertNotEqual(report["verdict"], "PASS")


# --- Generated coverage: every hard floor, unknown field at each level,
# --- and invalid policy value type must fail closed. ---
def _hard_floor_test(key, bound, direction):
    def test(self):
        weakening = bound + max(1, abs(bound)) if direction == "max" \
            else bound - max(0.01, abs(bound) * 0.5)
        if direction == "min" and weakening < 0:
            weakening = 0
        report = evaluate(healthy(), {key: weakening})
        self.assertTrue(has(report, "policy-hard-floor", key),
                        (key, weakening))
    return test


for _key, (_bound, _direction) in g.HARD_FLOORS.items():
    setattr(PolicyWaiverTests, f"test_hard_floor_{_key}",
            _hard_floor_test(_key, _bound, _direction))


def _unknown_field_test(path):
    def test(self):
        export = healthy()
        node = export
        for step in path:
            node = node[step]
        node["zzz_unknown"] = 1
        self.assertTrue(has(evaluate(export), "schema-validation"), path)
    return test


for _name, _path in {
        "model": ["model"], "window": ["reference_window"],
        "feature": ["features", 0], "bins": ["features", 0,
                                             "reference_bins"],
        "category": ["features", 2, "categories", 0],
        "score": ["score_distribution"],
        "quantiles": ["score_distribution", "reference_quantiles"],
        "performance": ["performance"],
        "confusion": ["performance", "confusion"],
        "calibration": ["performance", "calibration_bins", 0],
        "segment": ["performance", "segments", 0],
        "data_quality": ["data_quality"], "skew": ["skew"],
        "release": ["release"], "canary": ["release", "canary"],
        "approval": ["release", "approval"],
        "monitoring": ["release", "monitoring"],
        "declared": ["declared_summary"],
}.items():
    setattr(SchemaTests, f"test_unknown_field_{_name}",
            _unknown_field_test(_path))


def _bad_policy_type_test(key):
    def test(self):
        with self.assertRaises(g.InputError):
            evaluate(healthy(), {key: "not-a-number"})
    return test


for _key in list(g.DEFAULT_POLICY)[:20]:
    if _key != "waivers":
        setattr(PolicyWaiverTests, f"test_bad_policy_type_{_key}",
                _bad_policy_type_test(_key))


if __name__ == "__main__":
    unittest.main()
