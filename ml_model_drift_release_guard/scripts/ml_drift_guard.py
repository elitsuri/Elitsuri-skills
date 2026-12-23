#!/usr/bin/env python3
"""ML Model Drift & Release Guard.

Offline, read-only gate over a normalized JSON export describing a
candidate model release versus a reference (training / previous
production) window and a current production window. Feature and score
drift (PSI, KS, total variation, Jensen-Shannon), confusion-matrix
metrics, calibration (ECE/MCE/Brier), segment floors, leakage signals,
training-serving skew, data quality, and release safety are recomputed
from raw evidence; declared aggregates are cross-checked, never trusted.

Stdlib only. No network, no API keys, no file writes.

Exit codes:
  0  PASS (clean: no failures, no warnings, no waived findings)
  1  FAIL / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS
  2  usage or input error (malformed JSON, hostile magnitudes, bad policy
     file, naive timestamps, ...) -- always a clean message, no traceback
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

VERSION = "1.2.1"
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_DEPTH = 100
MAX_FEATURES = 2_000
MAX_SEGMENTS = 500
MAX_BINS = 200
MAX_CATEGORIES = 500
MAX_SAMPLE = 5_000
MAX_CALIBRATION_BINS = 100
MAX_ID_LEN = 256
MAX_STR_LEN = 2_000
MAX_ABS_INT = 10 ** 15
MAX_INT_DIGITS = 18
PSI_EPSILON = 1e-4

# rule -> (default severity, integrity/unwaivable, title, remediation)
RULES = {
    "schema-validation": ("fail", True, "Export violates the strict schema",
        "Fix the exporter to emit the documented schema; unknown, mistyped, or null fields are never ignored."),
    "duplicate-id": ("fail", True, "Duplicate identifier in a collection",
        "Make ids unique per collection; duplicates make drift attribution ambiguous."),
    "dangling-reference": ("fail", True, "Reference to an undeclared feature/segment",
        "Export every referenced feature/segment, or remove the dangling reference."),
    "empty-export": ("fail", True, "Export has no features or no evaluation rows",
        "Export a real feature set and evaluation window; empty proves nothing."),
    "stale-export": ("fail", False, "Export is older than the policy age limit",
        "Re-export fresh drift/performance evidence."),
    "future-export": ("fail", True, "Export timestamp is in the future",
        "Fix the exporter clock; future-dated evidence cannot be trusted."),
    "policy-hard-floor": ("fail", True, "Policy attempts to weaken a hard floor",
        "Bring the policy value inside the hard-floor bound; the attempted value was clamped, not applied."),
    "policy-validation": ("fail", True, "Embedded policy is malformed",
        "Fix the embedded policy types/ranges, or pin a valid policy with --policy."),
    "waiver-invalid": ("fail", True, "Waiver is malformed, expired, or not independently approved",
        "Give the waiver an exact rule+subject, a substantive reason, an approver different from the requester, and a future expiry within the cap."),
    "waiver-unused": ("warn", False, "Waiver matches no finding",
        "Remove the stale waiver, or check that its rule and subject still match a real finding."),
    "feature-drift": ("fail", False, "Feature drift (PSI/KS/TVD/JSD) above threshold",
        "Investigate the drifting feature upstream; retrain, re-bin, or roll back before release."),
    "feature-drift-warn": ("warn", False, "Feature drift in the warning band",
        "Watch this feature; drift is material but below the fail band."),
    "score-drift": ("fail", False, "Prediction/score distribution drift above threshold",
        "Compare score distributions against reference; a shifted score stream changes every downstream threshold."),
    "score-drift-warn": ("warn", False, "Score drift in the warning band",
        "Watch the score distribution; shift is material but below the fail band."),
    "bin-edge-mismatch": ("fail", True, "Reference and current bin edges differ",
        "Re-bin reference and current on identical edges; PSI over different bins is meaningless."),
    "missing-feature": ("fail", False, "Reference feature missing from current window",
        "Restore the feature pipeline or explicitly retire the feature and retrain without it."),
    "new-feature": ("warn", False, "Feature present in current but not reference",
        "Confirm the new feature was in training; unseen inputs change model behavior."),
    "feature-type-change": ("fail", True, "Feature changed type numeric<->categorical",
        "Fix the schema contract; a type flip invalidates training statistics."),
    "missing-drift-evidence": ("warn", False, "Feature has no usable drift evidence",
        "Export bin counts, category counts, CDF points, or bounded samples for every feature."),
    "zero-bin-evidence": ("warn", False, "Bins/categories with zero total evidence",
        "Zero-count bins carry no information; widen the window or merge bins."),
    "training-serving-skew": ("fail", False, "Training vs serving statistics mismatch",
        "Align serving preprocessing with training; skew silently degrades the model."),
    "schema-hash-mismatch": ("fail", True, "Training and serving schema hashes differ",
        "Serve exactly the training schema; investigate the hash difference before release."),
    "missing-value-shift": ("fail", False, "Missing-value rate shifted beyond tolerance",
        "Fix the upstream pipeline producing missing values. Bin/category/sample evidence totals must not exceed the non-missing rows implied by the missing rate."),
    "out-of-range-rate": ("fail", False, "Out-of-range / unseen-category rate too high",
        "Handle out-of-range values and unseen categories explicitly (clip, bucket, retrain)."),
    "feature-staleness": ("fail", False, "Feature freshness exceeds the limit",
        "Restore feature pipeline freshness; stale features are silent drift."),
    "metric-floor": ("fail", False, "Overall performance metric below its floor",
        "Improve the model or revisit the floor in the pinned policy; do not ship below floor."),
    "segment-floor": ("fail", False, "A segment is below its performance floor",
        "Investigate the failing segment; a strong average must not hide a broken slice."),
    "small-segment": ("warn", False, "Segment too small to gate confidently",
        "Collect more labeled segment rows; tiny segments cannot pass silently, and a single segment carries no disparity information, so it warns like zero segments."),
    "segment-disparity": ("fail", False, "Worst-segment vs overall gap / disparity too large",
        "Close the segment gap before release; disparity this large is a fairness and quality risk."),
    "performance-regression": ("fail", False, "Candidate regressed versus baseline model",
        "Investigate per-metric losses versus baseline before shipping."),
    "calibration-error": ("fail", False, "Calibration error (ECE/MCE/Brier) above budget",
        "Recalibrate (Platt/isotonic) on a held-out set; miscalibrated scores mislead thresholds."),
    "missing-calibration-evidence": ("warn", False, "No calibration bins exported",
        "Export calibration bins (count, mean predicted, observed rate) so calibration can be gated."),
    "calibration-implausible": ("fail", False, "Calibration slope/intercept implausible",
        "Refit calibration; slope far from 1 or intercept far from 0 means systematic miscalibration."),
    "unverifiable-auc": ("warn", False, "AUC is declared-only and cannot be recomputed",
        "Export score/label evidence or treat AUC as unverified; confusion counts gate what can be checked."),
    "label-leakage": ("fail", True, "Label/target leakage signal",
        "Remove the leaking feature and retrain; leaked metrics are invalid. Near-perfect univariate AUC/correlation fails alone regardless of importance, with a warn band below the alone threshold."),
    "temporal-leakage": ("fail", True, "Temporal leakage (future data in training/features)",
        "Rebuild training data with a strict time cutoff before the test window."),
    "train-test-overlap": ("fail", True, "Train/test overlap or duplicate rows across splits",
        "Deduplicate across splits and re-evaluate; overlap inflates every metric."),
    "preprocessing-leakage": ("fail", True, "Preprocessing fit on the full dataset",
        "Fit preprocessing on training folds only; full-data fitting leaks test statistics."),
    "id-like-feature": ("warn", False, "ID-like feature used as model input",
        "Drop identifier features; they memorize instead of generalizing."),
    "data-quality": ("fail", False, "Data quality below threshold (labels, rows, balance)",
        "Fix label collection / window sizing (train/test/eval rows must meet min_train_rows/min_test_rows/min_eval_rows) before trusting performance claims."),
    "immature-labels": ("fail", False, "Labels not yet mature for the evaluation window",
        "Wait for label maturity or shrink the evaluation window; immature labels cannot prove performance."),
    "sample-size": ("warn", False, "Sample too small for the claimed metric precision",
        "Widen the evaluation window; Wilson intervals show the claim is not yet precise."),
    "class-balance-shift": ("warn", False, "Class balance shifted versus reference",
        "Confirm the prevalence shift is real; thresholds tuned to old prevalence may misfire."),
    "canary-evidence": ("fail", False, "Shadow/canary evidence missing or unsafe",
        "Run a bounded canary with error/latency comparison (delta and absolute caps) and share/rows consistent with the current window before full release. require_canary=false downgrades canary/shadow deficiencies to warnings, never a clean PASS."),
    "rollback-plan": ("fail", False, "Rollback plan missing or untested",
        "Document and test rollback to the previous artifact before release. require_rollback_tested=false downgrades an untested (but present) plan to a warning, never a clean PASS; a missing plan still fails."),
    "artifact-pinning": ("fail", False, "Model artifact / data / code not pinned",
        "Pin artifact hash, training-data snapshot id, and code commit for reproducibility."),
    "reproducibility": ("warn", False, "Reproducibility evidence weak",
        "Pin seed and environment and record a rerun metric delta."),
    "release-approval": ("fail", False, "Release approval missing, self-approved, or expired",
        "Get an independent approver (not the author) with a future expiry."),
    "monitoring-plan": ("fail", False, "Monitoring plan incomplete",
        "Configure drift/performance alerts with an owner and on-call before release. require_monitoring=false downgrades monitoring deficiencies to warnings, never a clean PASS."),
    "declared-summary-mismatch": ("fail", True, "Declared summary does not match recomputation",
        "Fix the exporter's summary computation; declared aggregates are cross-checked, never trusted."),
    "window-inconsistency": ("fail", True, "Window timestamps/counts are inconsistent",
        "Fix window definitions; the current window must start at or after the reference window ends — identical or overlapping windows invalidate comparisons."),
    "missing-evidence": ("warn", False, "Required evidence was not exported",
        "Export the missing evidence; omitted leakage/maturity/window/skew evidence fails, other omissions (including per-feature declared_psi) warn — neither earns a clean PASS."),
    "insufficient-evidence": ("fail", False, "Evidence denominator too small to gate",
        "Widen the window/sample or export fuller bins; token denominators (1-row calibration, 1-point CDF, 1-row canary) prove nothing. Sample/CDF evidence below min_evidence_fraction of window rows and degenerate zero-variance samples warn and never earn a clean PASS."),
    "cross-consistency": ("fail", True, "Export sections contradict each other",
        "Reconcile segment/calibration/bin totals, evidence totals vs missing rates, declared means/stds vs bin support (Popoviciu bound), sample/CDF-implied moments vs declared means/rates/quantiles, prevalence, timestamps, and type/presence flags across sections."),
    "embedded-policy-weakening": ("warn", False, "Embedded policy weakens a default threshold",
        "Pin each weakened key in the --policy file to trust it; every embedded key the pinned file does not explicitly set is exporter-controlled and a weakening value never earns a clean PASS."),
    "performance-regression-warn": ("warn", False, "Candidate drop exceeds one regression tolerance",
        "Absolute or relative drop vs baseline exceeds tolerance (not both); investigate before shipping."),
}
INTEGRITY_RULES = {r for r, (_, i, _, _) in RULES.items() if i}
SUBJECT_TYPES = {"feature", "segment", "model", "export", "metric", "policy", "release"}

DEFAULT_POLICY = {
    "psi_warn": 0.1, "psi_fail": 0.25,
    "ks_warn": 0.1, "ks_fail": 0.2,
    "tvd_warn": 0.1, "tvd_fail": 0.2,
    "jsd_warn": 0.05, "jsd_fail": 0.1,
    "score_psi_warn": 0.1, "score_psi_fail": 0.25,
    "score_ks_warn": 0.1, "score_ks_fail": 0.2,
    "max_positive_rate_shift": 0.05,
    "max_score_mean_shift": 0.05,
    "max_quantile_shift": 0.1,
    "max_missing_rate_delta": 0.02,
    "max_out_of_range_rate": 0.01,
    "max_unseen_category_rate": 0.01,
    "max_feature_freshness_hours": 24,
    "max_skew_std_units": 0.5,
    "min_accuracy": 0.7, "min_precision": 0.6, "min_recall": 0.6,
    "min_f1": 0.6, "max_fpr": 0.2, "max_fnr": 0.4,
    "segment_min_recall": 0.5, "segment_min_precision": 0.5,
    "segment_min_f1": 0.5, "segment_min_rows": 100,
    "max_segment_gap": 0.2, "max_disparity_ratio": 1.5,
    "max_metric_drop_abs": 0.02, "max_metric_drop_rel": 0.05,
    "max_ece": 0.05, "max_mce": 0.15, "max_brier": 0.2,
    "calibration_slope_min": 0.8, "calibration_slope_max": 1.25,
    "max_calibration_intercept_abs": 0.25,
    "leakage_importance_threshold": 0.5,
    "leakage_auc_threshold": 0.98,
    "leakage_correlation_threshold": 0.95,
    "leakage_auc_alone_threshold": 0.99,
    "leakage_correlation_alone_threshold": 0.99,
    "max_missing_label_rate": 0.05,
    "min_label_maturity_rate": 0.95,
    "max_class_balance_shift": 0.1,
    "min_eval_rows": 500,
    "max_wilson_half_width": 0.05,
    "min_canary_share": 0.01, "max_canary_share": 0.25,
    "min_canary_duration_hours": 1,
    "max_canary_error_delta": 0.01,
    "max_canary_latency_ratio": 1.2,
    "max_canary_error_rate": 0.05,
    "max_canary_latency_p95_ms": 5000,
    "canary_row_tolerance": 1.0,
    "require_canary": True, "require_rollback_tested": True,
    "require_monitoring": True,
    "min_features": 2, "min_bins": 4, "min_calibration_bins": 4,
    "min_sample_size": 30, "min_cdf_points": 5,
    "min_evidence_fraction": 0.05, "min_calibration_fraction": 0.5,
    "consistency_tolerance": 0.05,
    "min_canary_rows": 100, "min_baseline_rows": 100,
    "min_train_rows": 500, "min_test_rows": 200,
    "approval_max_days": 180, "min_brier_skill": 0.02,
    "declared_metric_tolerance": 0.001,
    "max_export_age_hours": 72, "future_tolerance_minutes": 5,
    "waiver_max_days": 90,
    "waivers": [],
}
# (bound, direction): "max" value<=bound, "min" value>=bound. Attempts
# beyond are clamped and reported; the export cannot weaken these.
HARD_FLOORS = {
    # Tightened in v1.1.0: bounds are defensible outer limits, not
    # "anything goes" — a policy at every bound still cannot clean-PASS
    # a terrible model, and embedded weakening vs defaults warns.
    "psi_warn": (0.25, "max"), "psi_fail": (0.5, "max"),
    "ks_warn": (0.25, "max"), "ks_fail": (0.4, "max"),
    "tvd_warn": (0.25, "max"), "tvd_fail": (0.4, "max"),
    "jsd_warn": (0.15, "max"), "jsd_fail": (0.3, "max"),
    "score_psi_warn": (0.25, "max"), "score_psi_fail": (0.5, "max"),
    "score_ks_warn": (0.25, "max"), "score_ks_fail": (0.4, "max"),
    "max_positive_rate_shift": (0.2, "max"),
    "max_score_mean_shift": (0.2, "max"),
    "max_quantile_shift": (0.3, "max"),
    "max_missing_rate_delta": (0.1, "max"),
    "max_out_of_range_rate": (0.1, "max"),
    "max_unseen_category_rate": (0.1, "max"),
    "max_feature_freshness_hours": (720, "max"),
    "max_skew_std_units": (3, "max"),
    "min_accuracy": (0.3, "min"), "min_precision": (0.3, "min"),
    "min_recall": (0.3, "min"), "min_f1": (0.3, "min"),
    "max_fpr": (0.5, "max"), "max_fnr": (0.7, "max"),
    "segment_min_recall": (0.3, "min"),
    "segment_min_precision": (0.3, "min"),
    "segment_min_f1": (0.3, "min"),
    "segment_min_rows": (1000, "max"),
    "max_segment_gap": (0.5, "max"), "max_disparity_ratio": (3, "max"),
    "max_metric_drop_abs": (0.1, "max"), "max_metric_drop_rel": (0.25, "max"),
    "max_ece": (0.25, "max"), "max_mce": (0.5, "max"),
    "max_brier": (0.5, "max"),
    "calibration_slope_min": (0.5, "min"),
    "calibration_slope_max": (2, "max"),
    "max_calibration_intercept_abs": (1, "max"),
    "leakage_importance_threshold": (0.9, "max"),
    "leakage_auc_threshold": (0.99, "max"),
    "leakage_correlation_threshold": (0.99, "max"),
    "leakage_auc_alone_threshold": (0.995, "max"),
    "leakage_correlation_alone_threshold": (0.995, "max"),
    "max_missing_label_rate": (0.5, "max"),
    "min_label_maturity_rate": (0.8, "min"),
    "max_class_balance_shift": (0.3, "max"),
    "min_eval_rows": (100000, "max"),
    "max_wilson_half_width": (0.25, "max"),
    "min_canary_share": (0.5, "max"), "max_canary_share": (0.5, "max"),
    "min_canary_duration_hours": (8760, "max"),
    "max_canary_error_delta": (0.1, "max"),
    "max_canary_latency_ratio": (2, "max"),
    "max_canary_error_rate": (0.25, "max"),
    "max_canary_latency_p95_ms": (60000, "max"),
    "canary_row_tolerance": (4, "max"),
    "min_features": (1, "min"), "min_bins": (2, "min"),
    "min_calibration_bins": (2, "min"),
    "min_sample_size": (10, "min"), "min_cdf_points": (3, "min"),
    "min_evidence_fraction": (0.01, "min"),
    "min_calibration_fraction": (0.1, "min"),
    "consistency_tolerance": (0.25, "max"),
    "min_canary_rows": (10, "min"), "min_baseline_rows": (10, "min"),
    "min_train_rows": (100, "min"), "min_test_rows": (50, "min"),
    "approval_max_days": (365, "max"),
    "min_brier_skill": (0.001, "min"),
    "declared_metric_tolerance": (0.01, "max"),
    "max_export_age_hours": (168, "max"),
    "future_tolerance_minutes": (60, "max"),
    "waiver_max_days": (90, "max"),
}
# Direction in which a value WEAKENS the gate vs the default. Used for
# embedded-policy weakening warnings (exporter-controlled policy).
# require_* are NOT hard-floored: False downgrades the corresponding
# deficiencies to warnings (never a clean PASS, never a failure for
# that deficiency) and, embedded and not overridden, warns here too.
# canary_row_tolerance / segment_min_rows weaken when higher (a wider
# tolerance / a higher small-segment exemption), handled above/below.
WEAKENS_WHEN = {}
for _k in DEFAULT_POLICY:
    if _k == "waivers":
        continue
    if _k.startswith("require_"):
        WEAKENS_WHEN[_k] = "false"
    elif _k in ("segment_min_rows", "calibration_slope_max"):
        WEAKENS_WHEN[_k] = "higher"
    elif _k.startswith("min_") or _k == "calibration_slope_min":
        WEAKENS_WHEN[_k] = "lower"
    else:
        WEAKENS_WHEN[_k] = "higher"
BOOL_POLICY = {"require_canary", "require_rollback_tested", "require_monitoring"}
WAIVER_FIELDS = {"rule", "subject_type", "subject_id", "reason",
                 "requested_by", "approved_by", "expires_on"}


class InputError(Exception):
    """Clean usage/input error -> exit 2."""


def is_int(v):
    return (isinstance(v, int) and not isinstance(v, bool)
            and abs(v) <= MAX_ABS_INT)


def is_num(v):
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return abs(v) <= MAX_ABS_INT
    return isinstance(v, float) and math.isfinite(v)


def parse_timestamp(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def fmt_ts(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


# Homoglyphs that must not let "Аlice" (Cyrillic А) evade self-approval.
_CONFUSABLES = {
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x",
    "к": "k", "м": "m", "н": "h", "т": "t", "в": "b", "і": "i", "ј": "j",
    "ѕ": "s", "һ": "h", "ԁ": "d", "ɡ": "g", "ο": "o", "α": "a", "е": "e",
    "ι": "i", "κ": "k", "ν": "v", "ρ": "p", "τ": "t", "υ": "u", "χ": "x",
    "ω": "w", "ß": "ss", "æ": "ae", "ø": "o", "đ": "d", "ł": "l",
}


def _fold_text(name):
    decomposed = unicodedata.normalize("NFKD", name)
    stripped = "".join(c for c in decomposed
                       if unicodedata.category(c) != "Mn")
    folded = stripped.casefold()
    return "".join(_CONFUSABLES.get(c, c) for c in folded)


def fold_person(name):
    return "".join(c for c in _fold_text(name) if c.isalnum())


def person_tokens(name):
    return [t for t in re.split(r"[^\w]+", _fold_text(name), flags=re.UNICODE)
            if t and any(c.isalnum() for c in t)]


def _diminutive_match(x, y):
    """Bounded nickname folding: a 2-character token that prefixes a
    longer name counts as its diminutive (Al/Alice, Jo/Joseph), so a
    diminutive cannot evade self-approval. Longer prefixes do NOT
    fold: Ann/Anna and Chris/Christopher stay distinct people."""
    x, y = x.rstrip("0123456789"), y.rstrip("0123456789")
    if not x or not y or x == y:
        return False
    short, long_ = (x, y) if len(x) < len(y) else (y, x)
    return len(short) == 2 and len(long_) > 2 \
        and long_.startswith(short)


def _token_matches(x, y):
    x, y = x.rstrip("0123456789"), y.rstrip("0123456789")
    if not x or not y:
        return False
    return x == y or (len(x) == 1 and y.startswith(x)) \
        or (len(y) == 1 and x.startswith(y)) \
        or _diminutive_match(x, y)


def same_person(a, b):
    """Conservative identity check: equal folds, digit-suffix variants,
    token containment, and initial folding count as the same person;
    distinct full names sharing a first name do not. Unidentifiable
    names fail closed (same)."""
    if not isinstance(a, str) or not isinstance(b, str):
        return True
    fa, fb = fold_person(a), fold_person(b)
    if not fa or not fb:
        return True
    if fa == fb:
        return True
    sa, sb = fa.rstrip("0123456789"), fb.rstrip("0123456789")
    if sa and sa == sb:
        return True
    la, lb = person_tokens(a), person_tokens(b)
    # Diminutive first name (Al vs Alice Author): same person when
    # the surname matches or is absent on one side; a different
    # surname keeps them distinct (Al Jones vs Alice Smith).
    if la and lb and _diminutive_match(la[0], lb[0]):
        if len(la) == 1 or len(lb) == 1 \
                or _token_matches(la[-1], lb[-1]):
            return True
    ta, tb = set(la), set(lb)
    if ta and tb and (ta <= tb or tb <= ta):
        return True
    if not la or not lb:
        return True
    if len(la) == len(lb) and all(_token_matches(x, y)
                                  for x, y in zip(la, lb)):
        return True
    short, long_ = (la, lb) if len(la) < len(lb) else (lb, la)
    if len(short) >= 2:
        pos, anchored = 0, False
        for token in short:
            while pos < len(long_) and not _token_matches(token, long_[pos]):
                pos += 1
            if pos >= len(long_):
                return False
            if len(token) > 1 and len(long_[pos]) > 1:
                anchored = True
            pos += 1
        return anchored
    return False


FILLER_WORDS = {
    "foo", "bar", "baz", "qux", "quux", "lorem", "ipsum", "dolor",
    "amet", "asdf", "qwerty", "xxxx", "yyyy", "zzzz", "xxx", "yyy",
    "zzz", "tbd", "todo", "placeholder", "example", "sample",
    "testing", "test", "abc", "def", "ghi", "jkl", "mno", "pqr",
    "stu", "vwx", "abcd", "efgh", "ijkl", "mnop", "qrst", "uvwx",
}


def _is_sequential_run(word):
    return len(word) >= 3 and all(
        ord(word[i + 1]) - ord(word[i]) == 1 for i in range(len(word) - 1))


def substantive_reason(reason):
    if not isinstance(reason, str) or len(reason.strip()) < 12:
        return False
    words = [w for w in re.split(r"[^\w]+", reason.casefold(),
                                 flags=re.UNICODE) if len(w) >= 2]
    distinct = set(words)
    if len(distinct) < 3:
        return False
    if sum(1 for w in distinct if len(w) >= 4) < 2:
        return False
    if len({c for c in reason.casefold() if c.isalnum()}) < 8:
        return False
    if sum(1 for w in distinct if len(set(w)) == 1) * 2 >= len(distinct):
        return False
    filler = sum(1 for w in distinct
                 if w in FILLER_WORDS or _is_sequential_run(w))
    return filler * 2 <= len(distinct)


def token_string(value, min_len):
    """True when a pinning/identity string is token evidence: too
    short, a single repeated character, or a filler word."""
    if not isinstance(value, str):
        return True
    text = value.strip()
    if len(text) < min_len:
        return True
    alnum = [c for c in text.casefold() if c.isalnum()]
    if len(set(alnum)) <= 1:
        return True
    if text.casefold() in FILLER_WORDS:
        return True
    return False


# --------------------------------------------------------------------------
# Pure math (hand-verifiable)
# --------------------------------------------------------------------------
def proportions(counts):
    total = sum(counts)
    if total <= 0:
        return None
    return [c / total for c in counts]


def psi_from_counts(reference_counts, current_counts, epsilon=PSI_EPSILON):
    """Population Stability Index sum((q-p)*ln(q/p)) over bins, where
    p/q are reference/current proportions each floored at epsilon
    (default 1e-4, no renormalization) so zero bins stay finite."""
    if len(reference_counts) != len(current_counts) or not reference_counts:
        return None
    p, q = proportions(reference_counts), proportions(current_counts)
    if p is None or q is None:
        return None
    total = 0.0
    for pi, qi in zip(p, q):
        pi, qi = max(pi, epsilon), max(qi, epsilon)
        total += (qi - pi) * math.log(qi / pi)
    return total


def ks_from_samples(a, b):
    """Two-sample Kolmogorov-Smirnov statistic sup|F_a - F_b|."""
    if not a or not b:
        return None
    sa, sb = sorted(a), sorted(b)
    i = j = 0
    best = 0.0
    while i < len(sa) or j < len(sb):
        nxt = min(sa[i] if i < len(sa) else math.inf,
                  sb[j] if j < len(sb) else math.inf)
        while i < len(sa) and sa[i] <= nxt:
            i += 1
        while j < len(sb) and sb[j] <= nxt:
            j += 1
        best = max(best, abs(i / len(sa) - j / len(sb)))
    return best


def ks_from_cdf(reference_points, current_points):
    """KS from CDF points [(x, cdf), ...]: sup gap at every supplied x,
    each side read as a right-continuous step function."""
    if not reference_points or not current_points:
        return None

    def cdf_at(points, x):
        value = 0.0
        for px, pc in sorted(points):
            if px <= x:
                value = pc
            else:
                break
        return value

    xs = sorted({x for x, _ in reference_points}
                | {x for x, _ in current_points})
    return max(abs(cdf_at(reference_points, x)
                   - cdf_at(current_points, x)) for x in xs)


def sample_mean_std(sample):
    """(mean, population std) of a bounded sample, or (None, None)."""
    if not sample:
        return None, None
    mean = sum(sample) / len(sample)
    var = sum((v - mean) ** 2 for v in sample) / len(sample)
    return mean, math.sqrt(var)


def sample_quantile(sample, q):
    """Nearest-rank sample quantile: the ceil(q*n)-th smallest value
    (1-indexed, clamped), so p99 of 100 points is the 99th value."""
    if not sample:
        return None
    ordered = sorted(sample)
    rank = min(len(ordered), max(1, math.ceil(q * len(ordered))))
    return ordered[rank - 1]


def cdf_mean_bounds(points):
    """Bounds on the mean implied by CDF points [(x, cdf), ...].

    The increment F(x_i)-F(x_{i-1}) is mass in (x_{i-1}, x_i], so the
    mean lies between placing each increment at its left endpoint
    and at its right endpoint. Initial mass F(x_0) is placed at x_0
    and residual mass 1-F(x_last) at x_last (both are <= 0.01 in a
    non-truncated CDF; the caller adds a consistency-tolerance
    slack). Returns (lower, upper) or None."""
    if not points:
        return None
    ordered = sorted(points)
    lower = upper = ordered[0][1] * ordered[0][0]
    prev_x, prev_f = ordered[0]
    for x, cdf in ordered[1:]:
        mass = max(0.0, cdf - prev_f)
        lower += mass * prev_x
        upper += mass * x
        prev_x, prev_f = x, cdf
    residual = max(0.0, 1.0 - prev_f)
    lower += residual * prev_x
    upper += residual * prev_x
    return lower, upper


def total_variation(p, q):
    """TVD = 0.5 * sum|p-q| over aligned proportion vectors."""
    if len(p) != len(q) or not p:
        return None
    return 0.5 * sum(abs(a - b) for a, b in zip(p, q))


def jensen_shannon(p, q):
    """Jensen-Shannon divergence (natural log; 0..ln2)."""
    if len(p) != len(q) or not p:
        return None
    total = 0.0
    for a, b in zip(p, q):
        m = 0.5 * (a + b)
        if m <= 0:
            continue
        if a > 0:
            total += 0.5 * a * math.log(a / m)
        if b > 0:
            total += 0.5 * b * math.log(b / m)
    return total


def confusion_metrics(tp, fp, tn, fn):
    total = tp + fp + tn + fn
    def ratio(num, den):
        return num / den if den > 0 else None
    precision, recall = ratio(tp, tp + fp), ratio(tp, tp + fn)
    f1 = (2 * precision * recall / (precision + recall)
          if precision is not None and recall is not None
          and precision + recall > 0 else None)
    return {
        "accuracy": ratio(tp + tn, total), "precision": precision,
        "recall": recall, "f1": f1,
        "fpr": ratio(fp, fp + tn), "fnr": ratio(fn, fn + tp),
        "specificity": ratio(tn, tn + fp),
        "positive_rate": ratio(tp + fp, total),
        "prevalence": ratio(tp + fn, total), "total": total,
    }


def calibration_metrics(bins):
    """ECE/MCE/Brier from bins {count, mean_predicted, observed_rate}.
    Brier assumes every prediction in a bin equals mean_predicted:
    count-weighted mean of ybar*(1-p)^2 + (1-ybar)*p^2."""
    total = sum(b["count"] for b in bins)
    if total <= 0 or not bins:
        return None
    ece = sum(b["count"] / total
              * abs(b["observed_rate"] - b["mean_predicted"]) for b in bins)
    mce = max(abs(b["observed_rate"] - b["mean_predicted"]) for b in bins)
    brier = sum(b["count"] * (b["observed_rate"]
                              * (1 - b["mean_predicted"]) ** 2
                              + (1 - b["observed_rate"])
                              * b["mean_predicted"] ** 2)
                for b in bins) / total
    prevalence = sum(b["count"] * b["observed_rate"]
                     for b in bins) / total
    mean_predicted = sum(b["count"] * b["mean_predicted"]
                         for b in bins) / total
    # Brier is gated relative to the constant-prevalence predictor
    # (baseline brier pbar*(1-pbar)): a perfectly calibrated but
    # uncertain model (all p=0.5, prevalence 0.5, brier 0.25) has
    # skill 0 and must not fail an absolute cap; worse-than-baseline
    # (negative skill) fails. See protocol.md.
    baseline_brier = prevalence * (1 - prevalence)
    skill = (1 - brier / baseline_brier) if baseline_brier > 0 else None
    return {"ece": ece, "mce": mce, "brier": brier, "total": total,
            "prevalence": prevalence, "mean_predicted": mean_predicted,
            "brier_baseline": baseline_brier, "brier_skill": skill}


def wilson_interval(successes, n, z=1.96):
    """Wilson score interval for a binomial proportion."""
    if n <= 0 or successes < 0 or successes > n:
        return None
    phat = successes / n
    denom = 1 + z * z / n
    center = (phat + z * z / (2 * n)) / denom
    half = z * math.sqrt(phat * (1 - phat) / n
                         + z * z / (4 * n * n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def _round(value, digits=6):
    if isinstance(value, float):
        if not math.isfinite(value):
            # Overflowed ratios/differences (e.g. 1e308 / 1e-308) must
            # render as a bounded marker, never crash round() or leak
            # a bare inf/nan into messages or JSON.
            return "overflow" if value > 0 else "-overflow"
        return round(value, digits)
    return value


def _fmt(value):
    """Message rendering for possibly-overflowed magnitudes."""
    if isinstance(value, float) and not math.isfinite(value):
        return "overflow (beyond float range)"
    if isinstance(value, float) and abs(value) >= 1e6:
        return f"{value:.3g}"
    return str(_round(value))


# --------------------------------------------------------------------------
# Findings + schema helpers
# --------------------------------------------------------------------------
class Findings:
    def __init__(self):
        self.items = []
        self.checks_run = 0
        self.skipped = {}

    def add(self, rule, subject_type, subject_id, message,
            evidence=None, severity=None):
        sev = severity or RULES[rule][0]
        self.items.append({
            "rule": rule, "severity": sev,
            "integrity": rule in INTEGRITY_RULES,
            "subject_type": subject_type, "subject_id": str(subject_id),
            "message": message, "evidence": evidence or {},
            "waived": False, "waiver": None,
        })

    def check(self, n=1):
        self.checks_run += n

    def skip(self, reason, n=1):
        self.skipped[reason] = self.skipped.get(reason, 0) + n


def check_unknown(findings, obj, allowed, stype, sid, where):
    unknown = sorted(set(obj) - set(allowed))
    if unknown:
        findings.add("schema-validation", stype, sid,
                     f"unknown fields in {where}: {unknown}",
                     evidence={"unknown_fields": unknown, "where": where})
    return unknown


def _bad(findings, stype, sid, where, detail):
    findings.add("schema-validation", stype, sid,
                 f"invalid {where}: {detail}", evidence={"where": where})


def opt_obj(findings, obj, key, allowed, stype, sid, where):
    """Optional nested object; present-but-null / wrong type fails."""
    if key not in obj:
        return None
    value = obj[key]
    if not isinstance(value, dict):
        _bad(findings, stype, sid, f"{where}.{key}",
             "must be an object (present-but-null is not allowed)")
        return None
    check_unknown(findings, value, allowed, stype, sid, f"{where}.{key}")
    return value


def opt_list(findings, obj, key, stype, sid, where, cap):
    if key not in obj:
        return None
    value = obj[key]
    if not isinstance(value, list):
        _bad(findings, stype, sid, f"{where}.{key}",
             "must be a list (present-but-null is not allowed)")
        return None
    if len(value) > cap:
        _bad(findings, stype, sid, f"{where}.{key}",
             f"exceeds cap of {cap} entries")
        return value[:cap]
    return value


def opt_num(findings, obj, key, stype, sid, where,
            lo=None, hi=None, nullable=False):
    if key not in obj:
        return None
    value = obj[key]
    if value is None and nullable:
        return None
    if not is_num(value):
        _bad(findings, stype, sid, f"{where}.{key}",
             "must be a finite number (booleans are not numbers)")
        return None
    value = float(value)
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        _bad(findings, stype, sid, f"{where}.{key}",
             f"out of range [{lo}, {hi}]")
        return None
    return value


def opt_int(findings, obj, key, stype, sid, where, lo=None, hi=None):
    if key not in obj:
        return None
    value = obj[key]
    if not is_int(value):
        _bad(findings, stype, sid, f"{where}.{key}",
             "must be an integer (booleans are not numbers)")
        return None
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        _bad(findings, stype, sid, f"{where}.{key}",
             f"out of range [{lo}, {hi}]")
        return None
    return value


def opt_str(findings, obj, key, stype, sid, where, nullable=False):
    if key not in obj:
        return None
    value = obj[key]
    if value is None and nullable:
        return None
    if not isinstance(value, str) or len(value) > MAX_STR_LEN:
        _bad(findings, stype, sid, f"{where}.{key}",
             "must be a string within length cap")
        return None
    return value


def opt_bool(findings, obj, key, stype, sid, where):
    if key not in obj:
        return None
    value = obj[key]
    if not isinstance(value, bool):
        _bad(findings, stype, sid, f"{where}.{key}", "must be a boolean")
        return None
    return value


def opt_ts(findings, obj, key, stype, sid, where):
    raw = opt_str(findings, obj, key, stype, sid, where)
    if raw is None:
        return None
    parsed = parse_timestamp(raw)
    if parsed is None:
        _bad(findings, stype, sid, f"{where}.{key}",
             "must be ISO-8601 with a UTC offset")
    return parsed


def valid_id(findings, value, stype, sid, where):
    if (not isinstance(value, str) or not value.strip()
            or len(value) > MAX_ID_LEN):
        _bad(findings, stype, sid, where,
             "id must be a non-empty string within length cap")
        return None
    return value


def num_list(findings, value, stype, sid, where, cap, lo=None, hi=None,
             integers=False):
    if not isinstance(value, list):
        _bad(findings, stype, sid, where, "must be a list of numbers")
        return None
    if len(value) > cap:
        _bad(findings, stype, sid, where, f"exceeds cap of {cap} entries")
        value = value[:cap]
    out = []
    for i, item in enumerate(value):
        ok = is_int(item) if integers else is_num(item)
        if not ok or (lo is not None and item < lo) \
                or (hi is not None and item > hi):
            _bad(findings, stype, sid, f"{where}[{i}]",
                 "must be a number in range (booleans are not numbers)")
            return None
        out.append(item)
    return out


# --------------------------------------------------------------------------
# Policy resolution
# --------------------------------------------------------------------------
def validate_policy_dict(raw, source, redact_unknown=False):
    """Returns (clean dict, problems list). Unknown fields are problems;
    in masked mode their names are never echoed."""
    clean, problems = {}, []
    if raw is None:
        return clean, problems
    if not isinstance(raw, dict):
        return clean, [f"{source} policy must be an object"]
    for key in sorted(set(raw) - set(DEFAULT_POLICY)):
        problems.append("unknown policy field <redacted-value>"
                        if redact_unknown
                        else f"unknown policy field {key!r}")
    for key, value in raw.items():
        if key not in DEFAULT_POLICY:
            continue
        if key == "waivers":
            if not isinstance(value, list) or len(value) > 200:
                problems.append("waivers must be a list of at most 200")
            else:
                clean[key] = value
        elif key in BOOL_POLICY:
            if not isinstance(value, bool):
                problems.append(f"{key} must be a boolean")
            else:
                clean[key] = value
        elif not is_num(value):
            problems.append(f"{key} must be a finite number")
        elif value < 0 and key not in ("calibration_slope_min",
                                       "min_brier_skill"):
            problems.append(f"{key} must be >= 0")
        else:
            clean[key] = value
    return clean, problems


def resolve_policy(embedded_raw, file_raw, findings,
                   redact_unknown=False):
    """Merge defaults <- embedded <- file, clamp hard floors.
    Returns (effective, attempted, source)."""
    embedded, emb_problems = validate_policy_dict(
        embedded_raw, "embedded", redact_unknown)
    filed, file_problems = validate_policy_dict(
        file_raw, "file", redact_unknown)
    if file_problems:
        raise InputError("invalid --policy file: "
                         + "; ".join(file_problems))
    for problem in emb_problems:
        findings.add("policy-validation", "policy", "embedded", problem)
    attempted = dict(DEFAULT_POLICY)
    attempted.update(embedded)
    attempted.update(filed)
    effective = dict(attempted)
    for key, (bound, direction) in HARD_FLOORS.items():
        value = effective.get(key)
        if not is_num(value):
            continue
        if direction == "max" and value > bound:
            findings.add("policy-hard-floor", "policy", key,
                         f"policy {key}={value} exceeds hard floor "
                         f"max {bound}; clamped to {bound}",
                         evidence={"attempted": value, "bound": bound})
            effective[key] = bound
        elif direction == "min" and value < bound:
            findings.add("policy-hard-floor", "policy", key,
                         f"policy {key}={value} below hard floor "
                         f"min {bound}; clamped to {bound}",
                         evidence={"attempted": value, "bound": bound})
            effective[key] = bound
    # Warn/fail band coherence: warn must not exceed fail.
    for warn_key, fail_key in (("psi_warn", "psi_fail"),
                               ("ks_warn", "ks_fail"),
                               ("tvd_warn", "tvd_fail"),
                               ("jsd_warn", "jsd_fail"),
                               ("score_psi_warn", "score_psi_fail"),
                               ("score_ks_warn", "score_ks_fail")):
        if effective[warn_key] > effective[fail_key]:
            findings.add("policy-hard-floor", "policy", warn_key,
                         f"policy {warn_key} exceeds {fail_key}; "
                         f"clamped to {effective[fail_key]}",
                         evidence={"attempted": effective[warn_key],
                                   "bound": effective[fail_key]})
            effective[warn_key] = effective[fail_key]
    source = "file" if file_raw is not None else (
        "embedded" if embedded_raw is not None else "default")
    if embedded:
        # Embedded policy is exporter-controlled. Trust is per key:
        # only keys the pinned --policy file explicitly sets are
        # trusted. Every other embedded key that weakens its default
        # (direction-aware, even inside hard floors) warns and blocks
        # a clean PASS -- a partial or empty --policy file does NOT
        # launder the embedded values it leaves unset. Embedded
        # waivers the file does not override warn the same way (a
        # waived run is never clean regardless).
        for key in sorted(embedded):
            if key in filed:
                continue
            if key == "waivers":
                if embedded[key]:
                    findings.add(
                        "embedded-policy-weakening", "policy", key,
                        f"embedded policy carries "
                        f"{len(embedded[key])} waiver(s) not "
                        "overridden by the pinned policy; embedded "
                        "waivers are exporter-controlled and never "
                        "earn a clean PASS",
                        evidence={"attempted":
                                  f"{len(embedded[key])} waiver(s)",
                                  "default": []})
                continue
            direction = WEAKENS_WHEN.get(key)
            value, default = embedded[key], DEFAULT_POLICY[key]
            weaker = (
                (direction == "higher" and is_num(value)
                 and value > default)
                or (direction == "lower" and is_num(value)
                    and value < default)
                or (direction == "false" and value is False
                    and default is True))
            if weaker:
                findings.add(
                    "embedded-policy-weakening", "policy", key,
                    f"embedded policy {key}={value} weakens the "
                    f"default {default} and is not overridden by "
                    "the pinned policy; pin this key with --policy "
                    "to trust it",
                    evidence={"attempted": value, "default": default})
    return effective, attempted, source


# --------------------------------------------------------------------------
# Export schema
# --------------------------------------------------------------------------
TOP_FIELDS = {"generated_at", "environment", "model", "baseline_model",
              "reference_window", "current_window", "evaluation_window",
              "features", "score_distribution", "performance",
              "data_quality", "skew", "release", "declared_summary",
              "policy"}
MODEL_FIELDS = {"model_id", "version", "artifact_hash",
                "training_data_snapshot_id", "code_commit", "author",
                "trained_at"}
WINDOW_FIELDS = {"start", "end", "row_count"}
FEATURE_FIELDS = {
    "feature_id", "type", "reference_type", "current_type",
    "in_reference", "in_current",
    "reference_bins", "current_bins", "categories",
    "reference_sample", "current_sample",
    "reference_cdf", "current_cdf",
    "reference_missing_rate", "current_missing_rate",
    "training_mean", "serving_mean", "training_std", "serving_std",
    "out_of_range_rate", "unseen_category_rate", "freshness_hours",
    "importance", "univariate_auc", "correlation",
    "available_at_prediction", "availability_delay_hours",
    "is_id_like", "declared_psi",
}
BIN_FIELDS = {"bin_edges", "counts"}
CATEGORY_FIELDS = {"category", "reference_count", "current_count"}
CDF_FIELDS = {"x", "cdf"}
SCORE_FIELDS = {"reference_bins", "current_bins", "reference_sample",
                "current_sample", "reference_mean", "current_mean",
                "reference_positive_rate", "current_positive_rate",
                "reference_quantiles", "current_quantiles"}
QUANTILE_FIELDS = {"p50", "p90", "p99"}
PERFORMANCE_FIELDS = {"confusion", "baseline_confusion", "declared_auc",
                      "baseline_auc", "calibration_bins",
                      "calibration_slope", "calibration_intercept",
                      "segments"}
CONFUSION_FIELDS = {"tp", "fp", "tn", "fn"}
CALIBRATION_FIELDS = {"count", "mean_predicted", "observed_rate"}
SEGMENT_FIELDS = {"segment_id", "confusion", "row_count"}
DATA_QUALITY_FIELDS = {
    "train_rows", "test_rows", "eval_rows", "missing_label_rate",
    "label_maturity_rate", "label_delay_hours", "evaluation_age_hours",
    "reference_positive_label_rate", "current_positive_label_rate",
    "train_test_overlap_count", "duplicate_rows_across_splits",
    "preprocessing_fit_on_full_data", "training_end", "test_start",
}
SKEW_FIELDS = {"training_schema_hash", "serving_schema_hash"}
RELEASE_FIELDS = {"canary", "shadow", "rollback_plan_present",
                  "rollback_tested", "reproducibility", "approval",
                  "monitoring"}
CANARY_FIELDS = {"share", "duration_hours", "error_rate",
                 "baseline_error_rate", "latency_p95_ms",
                 "baseline_latency_p95_ms", "row_count"}
SHADOW_FIELDS = {"duration_hours", "row_count", "score_mean_delta"}
REPRO_FIELDS = {"seed_pinned", "environment_pinned", "rerun_metric_delta"}
APPROVAL_FIELDS = {"approver", "approved_at", "expires_at"}
MONITORING_FIELDS = {"owner", "on_call", "drift_alert_psi_threshold",
                     "performance_alert_configured",
                     "alert_channel_present", "monitored_feature_ids"}
DECLARED_FIELDS = {"feature_count", "drifted_feature_count", "worst_psi",
                   "accuracy", "precision", "recall", "f1",
                   "current_positive_rate", "ece", "segment_count"}
KNOWN_FIELD_NAMES = (TOP_FIELDS | MODEL_FIELDS | WINDOW_FIELDS
                     | FEATURE_FIELDS | BIN_FIELDS | CATEGORY_FIELDS
                     | CDF_FIELDS | SCORE_FIELDS | QUANTILE_FIELDS
                     | PERFORMANCE_FIELDS | CONFUSION_FIELDS
                     | CALIBRATION_FIELDS | SEGMENT_FIELDS
                     | DATA_QUALITY_FIELDS | SKEW_FIELDS | RELEASE_FIELDS
                     | CANARY_FIELDS | SHADOW_FIELDS | REPRO_FIELDS
                     | APPROVAL_FIELDS | MONITORING_FIELDS
                     | DECLARED_FIELDS | WAIVER_FIELDS
                     | set(DEFAULT_POLICY))


def parse_bins(findings, raw, stype, sid, where):
    if raw is None:
        return None
    edges = counts = None
    if "bin_edges" in raw:
        edges = num_list(findings, raw["bin_edges"], stype, sid,
                         f"{where}.bin_edges", MAX_BINS + 1)
    if "counts" in raw:
        counts = num_list(findings, raw["counts"], stype, sid,
                          f"{where}.counts", MAX_BINS, lo=0, integers=True)
    if counts is not None and edges is not None \
            and len(edges) != len(counts) + 1:
        _bad(findings, stype, sid, where,
             "bin_edges must have exactly counts+1 entries")
    if edges is not None and any(b <= a for a, b in zip(edges, edges[1:])):
        _bad(findings, stype, sid, f"{where}.bin_edges",
             "bin_edges must be strictly increasing")
    return {"bin_edges": edges, "counts": counts}


def parse_confusion(findings, raw, stype, sid, where):
    if raw is None:
        return None
    out = {}
    for key in ("tp", "fp", "tn", "fn"):
        value = opt_int(findings, raw, key, stype, sid, where, lo=0)
        if value is None and key not in raw:
            _bad(findings, stype, sid, f"{where}.{key}", "is required")
        out[key] = value
    if any(v is None for v in out.values()):
        return None
    return out


def parse_cdf(findings, raw_list, stype, sid, where):
    if raw_list is None:
        return None
    points = []
    for i, item in enumerate(raw_list):
        if not isinstance(item, dict):
            _bad(findings, stype, sid, f"{where}[{i}]", "must be an object")
            continue
        check_unknown(findings, item, CDF_FIELDS, stype, sid,
                      f"{where}[{i}]")
        x = opt_num(findings, item, "x", stype, sid, f"{where}[{i}]")
        cdf = opt_num(findings, item, "cdf", stype, sid, f"{where}[{i}]",
                      lo=0, hi=1)
        if x is None or cdf is None:
            _bad(findings, stype, sid, f"{where}[{i}]",
                 "x and cdf are required")
            continue
        points.append((x, cdf))
    points.sort()
    if any(b[1] < a[1] for a, b in zip(points, points[1:])):
        _bad(findings, stype, sid, where, "cdf must be non-decreasing in x")
    return points or None


def normalize_export(raw, findings):
    data = {"embedded_policy": raw.get("policy")}
    check_unknown(findings, raw, TOP_FIELDS, "export", "export", "export")
    if "policy" in raw and not isinstance(raw["policy"], dict):
        _bad(findings, "export", "export", "export.policy",
             "must be an object")
        data["embedded_policy"] = None
    data["generated_at_raw"] = opt_str(
        findings, raw, "generated_at", "export", "export", "export")
    data["generated_at"] = parse_timestamp(data["generated_at_raw"]) \
        if data["generated_at_raw"] else None
    if data["generated_at"] is None:
        _bad(findings, "export", "export", "export.generated_at",
             "is required, ISO-8601 with a UTC offset")
    data["environment"] = opt_str(findings, raw, "environment",
                                  "export", "export", "export")

    def parse_model(key):
        obj = opt_obj(findings, raw, key, MODEL_FIELDS,
                      "model", key, "export")
        if obj is None:
            return None
        return {
            "model_id": valid_id(findings, obj.get("model_id"),
                                 "model", key, f"export.{key}.model_id")
            if "model_id" in obj else None,
            "version": opt_str(findings, obj, "version", "model", key, key,
                               nullable=True),
            "artifact_hash": opt_str(findings, obj, "artifact_hash",
                                     "model", key, key, nullable=True),
            "training_data_snapshot_id": opt_str(
                findings, obj, "training_data_snapshot_id",
                "model", key, key, nullable=True),
            "code_commit": opt_str(findings, obj, "code_commit",
                                   "model", key, key, nullable=True),
            "author": opt_str(findings, obj, "author", "model", key, key,
                              nullable=True),
            "trained_at": opt_ts(findings, obj, "trained_at",
                                 "model", key, key),
        }

    data["model"] = parse_model("model")
    data["baseline_model"] = parse_model("baseline_model")

    def parse_window(key):
        obj = opt_obj(findings, raw, key, WINDOW_FIELDS,
                      "export", key, "export")
        if obj is None:
            return None
        return {"start": opt_ts(findings, obj, "start", "export", key, key),
                "end": opt_ts(findings, obj, "end", "export", key, key),
                "row_count": opt_int(findings, obj, "row_count",
                                     "export", key, key, lo=0)}

    for key in ("reference_window", "current_window", "evaluation_window"):
        data[key] = parse_window(key)

    # Features
    features, seen = [], set()
    raw_features = opt_list(findings, raw, "features", "export", "export",
                            "export", MAX_FEATURES)
    for i, item in enumerate(raw_features or []):
        where = f"features[{i}]"
        if not isinstance(item, dict):
            _bad(findings, "feature", where, where, "must be an object")
            continue
        fid = valid_id(findings, item.get("feature_id"), "feature", where,
                       f"{where}.feature_id")
        sid = fid or where
        check_unknown(findings, item, FEATURE_FIELDS, "feature", sid, where)
        if fid is not None:
            if fid in seen:
                findings.add("duplicate-id", "feature", fid,
                             f"duplicate feature_id {fid!r}; first copy kept")
                continue
            seen.add(fid)
        ftype = opt_str(findings, item, "type", "feature", sid, where)
        if ftype is not None and ftype not in ("numeric", "categorical"):
            _bad(findings, "feature", sid, f"{where}.type",
                 "must be numeric or categorical")
            ftype = None
        categories = None
        raw_cats = opt_list(findings, item, "categories", "feature", sid,
                            where, MAX_CATEGORIES)
        if raw_cats is not None:
            categories, cat_seen = [], set()
            for j, cat in enumerate(raw_cats):
                cwhere = f"{where}.categories[{j}]"
                if not isinstance(cat, dict):
                    _bad(findings, "feature", sid, cwhere,
                         "must be an object")
                    continue
                check_unknown(findings, cat, CATEGORY_FIELDS,
                              "feature", sid, cwhere)
                name = valid_id(findings, cat.get("category"),
                                "feature", sid, f"{cwhere}.category")
                if name is not None and name in cat_seen:
                    findings.add("duplicate-id", "feature", sid,
                                 f"duplicate category {name!r} in {sid}")
                    continue
                if name is not None:
                    cat_seen.add(name)
                categories.append({
                    "category": name,
                    "reference_count": opt_int(
                        findings, cat, "reference_count", "feature", sid,
                        cwhere, lo=0),
                    "current_count": opt_int(
                        findings, cat, "current_count", "feature", sid,
                        cwhere, lo=0),
                })
        def sample(key):
            if key not in item:
                return None
            return num_list(findings, item[key], "feature", sid,
                            f"{where}.{key}", MAX_SAMPLE)
        features.append({
            "feature_id": fid, "type": ftype,
            "reference_type": opt_str(findings, item, "reference_type",
                                      "feature", sid, where),
            "current_type": opt_str(findings, item, "current_type",
                                    "feature", sid, where),
            "in_reference": opt_bool(findings, item, "in_reference",
                                     "feature", sid, where),
            "in_current": opt_bool(findings, item, "in_current",
                                   "feature", sid, where),
            "reference_bins": parse_bins(
                findings,
                opt_obj(findings, item, "reference_bins", BIN_FIELDS,
                        "feature", sid, where),
                "feature", sid, f"{where}.reference_bins"),
            "current_bins": parse_bins(
                findings,
                opt_obj(findings, item, "current_bins", BIN_FIELDS,
                        "feature", sid, where),
                "feature", sid, f"{where}.current_bins"),
            "categories": categories,
            "reference_sample": sample("reference_sample"),
            "current_sample": sample("current_sample"),
            "reference_cdf": parse_cdf(
                findings,
                opt_list(findings, item, "reference_cdf", "feature", sid,
                         where, MAX_BINS),
                "feature", sid, f"{where}.reference_cdf"),
            "current_cdf": parse_cdf(
                findings,
                opt_list(findings, item, "current_cdf", "feature", sid,
                         where, MAX_BINS),
                "feature", sid, f"{where}.current_cdf"),
            "reference_missing_rate": opt_num(
                findings, item, "reference_missing_rate", "feature", sid,
                where, 0, 1),
            "current_missing_rate": opt_num(
                findings, item, "current_missing_rate", "feature", sid,
                where, 0, 1),
            "training_mean": opt_num(findings, item, "training_mean",
                                     "feature", sid, where),
            "serving_mean": opt_num(findings, item, "serving_mean",
                                    "feature", sid, where),
            "training_std": opt_num(findings, item, "training_std",
                                    "feature", sid, where, lo=0),
            "serving_std": opt_num(findings, item, "serving_std",
                                   "feature", sid, where, lo=0),
            "out_of_range_rate": opt_num(findings, item, "out_of_range_rate",
                                         "feature", sid, where, 0, 1),
            "unseen_category_rate": opt_num(
                findings, item, "unseen_category_rate", "feature", sid,
                where, 0, 1),
            "freshness_hours": opt_num(findings, item, "freshness_hours",
                                       "feature", sid, where, lo=0),
            "importance": opt_num(findings, item, "importance",
                                  "feature", sid, where, 0, 1),
            "univariate_auc": opt_num(findings, item, "univariate_auc",
                                      "feature", sid, where, 0, 1),
            "correlation": opt_num(findings, item, "correlation",
                                   "feature", sid, where, -1, 1),
            "available_at_prediction": opt_bool(
                findings, item, "available_at_prediction",
                "feature", sid, where),
            "availability_delay_hours": opt_num(
                findings, item, "availability_delay_hours",
                "feature", sid, where),
            "is_id_like": opt_bool(findings, item, "is_id_like",
                                   "feature", sid, where),
            "declared_psi": opt_num(findings, item, "declared_psi",
                                    "feature", sid, where, lo=0),
        })
    data["features"] = features

    # Score distribution
    score = opt_obj(findings, raw, "score_distribution", SCORE_FIELDS,
                    "metric", "score_distribution", "export")
    if score is None:
        data["score"] = None
    else:
        def quantiles(key):
            obj = opt_obj(findings, score, key, QUANTILE_FIELDS,
                          "metric", "score_distribution",
                          "score_distribution")
            if obj is None:
                return None
            return {q: opt_num(findings, obj, q, "metric",
                               "score_distribution", key, 0, 1)
                    for q in ("p50", "p90", "p99")}
        data["score"] = {
            "reference_bins": parse_bins(
                findings, opt_obj(findings, score, "reference_bins",
                                  BIN_FIELDS, "metric", "score_distribution",
                                  "score_distribution"),
                "metric", "score_distribution",
                "score_distribution.reference_bins"),
            "current_bins": parse_bins(
                findings, opt_obj(findings, score, "current_bins",
                                  BIN_FIELDS, "metric", "score_distribution",
                                  "score_distribution"),
                "metric", "score_distribution",
                "score_distribution.current_bins"),
            "reference_sample": num_list(
                findings, score["reference_sample"], "metric",
                "score_distribution", "score_distribution.reference_sample",
                MAX_SAMPLE, 0, 1) if "reference_sample" in score else None,
            "current_sample": num_list(
                findings, score["current_sample"], "metric",
                "score_distribution", "score_distribution.current_sample",
                MAX_SAMPLE, 0, 1) if "current_sample" in score else None,
            "reference_mean": opt_num(findings, score, "reference_mean",
                                      "metric", "score_distribution",
                                      "score_distribution", 0, 1),
            "current_mean": opt_num(findings, score, "current_mean",
                                    "metric", "score_distribution",
                                    "score_distribution", 0, 1),
            "reference_positive_rate": opt_num(
                findings, score, "reference_positive_rate", "metric",
                "score_distribution", "score_distribution", 0, 1),
            "current_positive_rate": opt_num(
                findings, score, "current_positive_rate", "metric",
                "score_distribution", "score_distribution", 0, 1),
            "reference_quantiles": quantiles("reference_quantiles"),
            "current_quantiles": quantiles("current_quantiles"),
        }

    # Performance
    perf = opt_obj(findings, raw, "performance", PERFORMANCE_FIELDS,
                   "metric", "performance", "export")
    if perf is None:
        data["performance"] = None
    else:
        segments, seg_seen = [], set()
        raw_segs = opt_list(findings, perf, "segments", "segment",
                            "performance", "performance", MAX_SEGMENTS)
        for i, item in enumerate(raw_segs or []):
            where = f"performance.segments[{i}]"
            if not isinstance(item, dict):
                _bad(findings, "segment", where, where, "must be an object")
                continue
            seg_id = valid_id(findings, item.get("segment_id"),
                              "segment", where, f"{where}.segment_id")
            sid = seg_id or where
            check_unknown(findings, item, SEGMENT_FIELDS, "segment", sid,
                          where)
            if seg_id is not None:
                if seg_id in seg_seen:
                    findings.add("duplicate-id", "segment", seg_id,
                                 f"duplicate segment_id {seg_id!r}; "
                                 "first copy kept")
                    continue
                seg_seen.add(seg_id)
            segments.append({
                "segment_id": seg_id,
                "confusion": parse_confusion(
                    findings,
                    opt_obj(findings, item, "confusion", CONFUSION_FIELDS,
                            "segment", sid, where),
                    "segment", sid, f"{where}.confusion"),
                "row_count": opt_int(findings, item, "row_count",
                                     "segment", sid, where, lo=0),
            })
        calib, raw_calib = None, opt_list(
            findings, perf, "calibration_bins", "metric", "performance",
            "performance", MAX_CALIBRATION_BINS)
        if raw_calib is not None:
            calib = []
            for i, item in enumerate(raw_calib):
                where = f"performance.calibration_bins[{i}]"
                if not isinstance(item, dict):
                    _bad(findings, "metric", "performance", where,
                         "must be an object")
                    continue
                check_unknown(findings, item, CALIBRATION_FIELDS,
                              "metric", "performance", where)
                count = opt_int(findings, item, "count", "metric",
                                "performance", where, lo=0)
                mean_pred = opt_num(findings, item, "mean_predicted",
                                    "metric", "performance", where, 0, 1)
                observed = opt_num(findings, item, "observed_rate",
                                   "metric", "performance", where, 0, 1)
                if count is None or mean_pred is None or observed is None:
                    _bad(findings, "metric", "performance", where,
                         "count, mean_predicted and observed_rate "
                         "are required")
                    continue
                calib.append({"count": count,
                              "mean_predicted": mean_pred,
                              "observed_rate": observed})
        data["performance"] = {
            "confusion": parse_confusion(
                findings,
                opt_obj(findings, perf, "confusion", CONFUSION_FIELDS,
                        "metric", "performance", "performance"),
                "metric", "performance", "performance.confusion"),
            "baseline_confusion": parse_confusion(
                findings,
                opt_obj(findings, perf, "baseline_confusion",
                        CONFUSION_FIELDS, "metric", "performance",
                        "performance"),
                "metric", "performance", "performance.baseline_confusion"),
            "declared_auc": opt_num(findings, perf, "declared_auc",
                                    "metric", "performance", "performance",
                                    0, 1, nullable=True),
            "baseline_auc": opt_num(findings, perf, "baseline_auc",
                                    "metric", "performance", "performance",
                                    0, 1, nullable=True),
            "calibration_bins": calib,
            "calibration_slope": opt_num(findings, perf, "calibration_slope",
                                         "metric", "performance",
                                         "performance", nullable=True),
            "calibration_intercept": opt_num(
                findings, perf, "calibration_intercept", "metric",
                "performance", "performance", nullable=True),
            "segments": segments if raw_segs is not None else None,
        }

    dq = opt_obj(findings, raw, "data_quality", DATA_QUALITY_FIELDS,
                 "export", "data_quality", "export")
    data["data_quality"] = None if dq is None else {
        "train_rows": opt_int(findings, dq, "train_rows", "export",
                              "data_quality", "data_quality", lo=0),
        "test_rows": opt_int(findings, dq, "test_rows", "export",
                             "data_quality", "data_quality", lo=0),
        "eval_rows": opt_int(findings, dq, "eval_rows", "export",
                             "data_quality", "data_quality", lo=0),
        "missing_label_rate": opt_num(findings, dq, "missing_label_rate",
                                      "export", "data_quality",
                                      "data_quality", 0, 1),
        "label_maturity_rate": opt_num(findings, dq, "label_maturity_rate",
                                       "export", "data_quality",
                                       "data_quality", 0, 1),
        "label_delay_hours": opt_num(findings, dq, "label_delay_hours",
                                     "export", "data_quality",
                                     "data_quality", lo=0),
        "evaluation_age_hours": opt_num(findings, dq, "evaluation_age_hours",
                                        "export", "data_quality",
                                        "data_quality", lo=0),
        "reference_positive_label_rate": opt_num(
            findings, dq, "reference_positive_label_rate", "export",
            "data_quality", "data_quality", 0, 1),
        "current_positive_label_rate": opt_num(
            findings, dq, "current_positive_label_rate", "export",
            "data_quality", "data_quality", 0, 1),
        "train_test_overlap_count": opt_int(
            findings, dq, "train_test_overlap_count", "export",
            "data_quality", "data_quality", lo=0),
        "duplicate_rows_across_splits": opt_int(
            findings, dq, "duplicate_rows_across_splits", "export",
            "data_quality", "data_quality", lo=0),
        "preprocessing_fit_on_full_data": opt_bool(
            findings, dq, "preprocessing_fit_on_full_data", "export",
            "data_quality", "data_quality"),
        "training_end": opt_ts(findings, dq, "training_end", "export",
                               "data_quality", "data_quality"),
        "test_start": opt_ts(findings, dq, "test_start", "export",
                             "data_quality", "data_quality"),
    }

    skew = opt_obj(findings, raw, "skew", SKEW_FIELDS,
                   "export", "skew", "export")
    data["skew"] = None if skew is None else {
        "training_schema_hash": opt_str(findings, skew,
                                        "training_schema_hash", "export",
                                        "skew", "skew", nullable=True),
        "serving_schema_hash": opt_str(findings, skew, "serving_schema_hash",
                                       "export", "skew", "skew",
                                       nullable=True),
    }

    rel = opt_obj(findings, raw, "release", RELEASE_FIELDS,
                  "release", "release", "export")
    if rel is None:
        data["release"] = None
    else:
        canary = opt_obj(findings, rel, "canary", CANARY_FIELDS,
                         "release", "release", "release")
        shadow = opt_obj(findings, rel, "shadow", SHADOW_FIELDS,
                         "release", "release", "release")
        repro = opt_obj(findings, rel, "reproducibility", REPRO_FIELDS,
                        "release", "release", "release")
        approval = opt_obj(findings, rel, "approval", APPROVAL_FIELDS,
                           "release", "release", "release")
        monitoring = opt_obj(findings, rel, "monitoring", MONITORING_FIELDS,
                             "release", "release", "release")
        monitored = None
        if monitoring is not None and "monitored_feature_ids" in monitoring:
            raw_ids = opt_list(findings, monitoring, "monitored_feature_ids",
                               "release", "release", "release.monitoring",
                               MAX_FEATURES)
            monitored = []
            for i, value in enumerate(raw_ids or []):
                fid = valid_id(findings, value, "release", "release",
                               f"release.monitoring."
                               f"monitored_feature_ids[{i}]")
                if fid is not None:
                    monitored.append(fid)
        data["release"] = {
            "canary": None if canary is None else {
                "share": opt_num(findings, canary, "share", "release",
                                 "release", "release.canary", 0, 1),
                "duration_hours": opt_num(findings, canary, "duration_hours",
                                          "release", "release",
                                          "release.canary", lo=0),
                "error_rate": opt_num(findings, canary, "error_rate",
                                      "release", "release",
                                      "release.canary", 0, 1),
                "baseline_error_rate": opt_num(
                    findings, canary, "baseline_error_rate", "release",
                    "release", "release.canary", 0, 1),
                "latency_p95_ms": opt_num(findings, canary, "latency_p95_ms",
                                          "release", "release",
                                          "release.canary", lo=0),
                "baseline_latency_p95_ms": opt_num(
                    findings, canary, "baseline_latency_p95_ms", "release",
                    "release", "release.canary", lo=0),
                "row_count": opt_int(findings, canary, "row_count",
                                     "release", "release",
                                     "release.canary", lo=0),
            },
            "shadow": None if shadow is None else {
                "duration_hours": opt_num(findings, shadow, "duration_hours",
                                          "release", "release",
                                          "release.shadow", lo=0),
                "row_count": opt_int(findings, shadow, "row_count",
                                     "release", "release",
                                     "release.shadow", lo=0),
                "score_mean_delta": opt_num(findings, shadow,
                                            "score_mean_delta", "release",
                                            "release", "release.shadow"),
            },
            "rollback_plan_present": opt_bool(
                findings, rel, "rollback_plan_present", "release",
                "release", "release"),
            "rollback_tested": opt_bool(findings, rel, "rollback_tested",
                                        "release", "release", "release"),
            "reproducibility": None if repro is None else {
                "seed_pinned": opt_bool(findings, repro, "seed_pinned",
                                        "release", "release",
                                        "release.reproducibility"),
                "environment_pinned": opt_bool(
                    findings, repro, "environment_pinned", "release",
                    "release", "release.reproducibility"),
                "rerun_metric_delta": opt_num(
                    findings, repro, "rerun_metric_delta", "release",
                    "release", "release.reproducibility", lo=0),
            },
            "approval": None if approval is None else {
                "approver": opt_str(findings, approval, "approver",
                                    "release", "release",
                                    "release.approval", nullable=True),
                "approved_at": opt_ts(findings, approval, "approved_at",
                                      "release", "release",
                                      "release.approval"),
                "expires_at": opt_ts(findings, approval, "expires_at",
                                     "release", "release",
                                     "release.approval"),
            },
            "monitoring": None if monitoring is None else {
                "owner": opt_str(findings, monitoring, "owner", "release",
                                 "release", "release.monitoring",
                                 nullable=True),
                "on_call": opt_str(findings, monitoring, "on_call",
                                   "release", "release",
                                   "release.monitoring", nullable=True),
                "drift_alert_psi_threshold": opt_num(
                    findings, monitoring, "drift_alert_psi_threshold",
                    "release", "release", "release.monitoring", lo=0),
                "performance_alert_configured": opt_bool(
                    findings, monitoring, "performance_alert_configured",
                    "release", "release", "release.monitoring"),
                "alert_channel_present": opt_bool(
                    findings, monitoring, "alert_channel_present",
                    "release", "release", "release.monitoring"),
                "monitored_feature_ids": monitored,
            },
        }

    declared = opt_obj(findings, raw, "declared_summary", DECLARED_FIELDS,
                       "export", "declared_summary", "export")
    data["declared_summary"] = None if declared is None else {
        "feature_count": opt_int(findings, declared, "feature_count",
                                 "export", "declared_summary",
                                 "declared_summary", lo=0),
        "drifted_feature_count": opt_int(
            findings, declared, "drifted_feature_count", "export",
            "declared_summary", "declared_summary", lo=0),
        "worst_psi": opt_num(findings, declared, "worst_psi", "export",
                             "declared_summary", "declared_summary", lo=0),
        "accuracy": opt_num(findings, declared, "accuracy", "export",
                            "declared_summary", "declared_summary", 0, 1),
        "precision": opt_num(findings, declared, "precision", "export",
                             "declared_summary", "declared_summary", 0, 1),
        "recall": opt_num(findings, declared, "recall", "export",
                          "declared_summary", "declared_summary", 0, 1),
        "f1": opt_num(findings, declared, "f1", "export",
                      "declared_summary", "declared_summary", 0, 1),
        "current_positive_rate": opt_num(
            findings, declared, "current_positive_rate", "export",
            "declared_summary", "declared_summary", 0, 1),
        "ece": opt_num(findings, declared, "ece", "export",
                       "declared_summary", "declared_summary", 0, 1),
        "segment_count": opt_int(findings, declared, "segment_count",
                                 "export", "declared_summary",
                                 "declared_summary", lo=0),
    }
    return data


def _band(findings, value, warn_at, fail_at, fail_rule, warn_rule,
          stype, sid, label):
    findings.check()
    if value is None:
        return False
    if value >= fail_at:
        findings.add(fail_rule, stype, sid,
                     f"{label} {_round(value)} >= fail threshold {fail_at}",
                     evidence={"value": _round(value), "threshold": fail_at})
        return True
    if value >= warn_at:
        findings.add(warn_rule, stype, sid,
                     f"{label} {_round(value)} >= warn threshold {warn_at}",
                     evidence={"value": _round(value), "threshold": warn_at})
    return False


def evaluate(raw_export, policy_file_raw=None, now=None,
             redact_unknown_policy_fields=False):
    findings = Findings()
    data = normalize_export(raw_export, findings)
    embedded = data["embedded_policy"] \
        if isinstance(data["embedded_policy"], dict) else None
    policy, attempted, policy_source = resolve_policy(
        embedded, policy_file_raw, findings,
        redact_unknown=redact_unknown_policy_fields)
    now = now or datetime.now(timezone.utc)
    tol = policy["declared_metric_tolerance"]
    ctol = policy["consistency_tolerance"]
    future_tol = timedelta(minutes=policy["future_tolerance_minutes"])

    def missing(stype, sid, what, severity="warn"):
        findings.check()
        findings.add("missing-evidence", stype, sid,
                     f"{what} not exported; the corresponding check "
                     "cannot run and omitted evidence never earns a "
                     "clean PASS", severity=severity,
                     evidence={"field": what})

    def evidence_vs_window(stype, sid, label, total, window):
        """Bin/category totals are counts of window rows (a subsample
        is allowed): too small a fraction is token evidence, more
        than the window (beyond tolerance) is a contradiction."""
        if total is None or not window or not window.get("row_count"):
            return
        findings.check()
        rows = window["row_count"]
        if total > rows * (1 + ctol):
            findings.add("cross-consistency", stype, sid,
                         f"{label} total {total} exceeds window "
                         f"row_count {rows} beyond tolerance")
        elif total < rows * policy["min_evidence_fraction"]:
            findings.add("insufficient-evidence", stype, sid,
                         f"{label} total {total} is below "
                         f"{policy['min_evidence_fraction']} of window "
                         f"row_count {rows}; token denominator")

    def check_bins_evidence(stype, sid, label, bins, window):
        if not bins or bins.get("counts") is None:
            return
        findings.check()
        if len(bins["counts"]) < policy["min_bins"]:
            findings.add("insufficient-evidence", stype, sid,
                         f"{label} has {len(bins['counts'])} bin(s) "
                         f"< min_bins {policy['min_bins']}; a "
                         "single-bin histogram proves no drift shape",
                         severity="fail" if len(bins["counts"]) <= 1
                         else "warn")
        evidence_vs_window(stype, sid, label, sum(bins["counts"]),
                           window)

    def check_sample_evidence(stype, sid, label, sample, window=None):
        if sample is None:
            return
        findings.check()
        if len(sample) < policy["min_sample_size"]:
            findings.add("insufficient-evidence", stype, sid,
                         f"{label} sample n={len(sample)} < "
                         f"min_sample_size {policy['min_sample_size']}")
        # Token drift evidence: the absolute minimum is only a
        # validity floor. A sample covering less than
        # min_evidence_fraction of its window rows warns and never
        # earns a clean PASS, exactly like token bin totals.
        if window and window.get("row_count") \
                and len(sample) < window["row_count"] \
                * policy["min_evidence_fraction"]:
            findings.add("insufficient-evidence", stype, sid,
                         f"{label} sample n={len(sample)} is below "
                         f"{policy['min_evidence_fraction']} of window "
                         f"row_count {window['row_count']}; token "
                         "drift evidence", severity="warn")
        if len(sample) >= 2 and min(sample) == max(sample):
            findings.add("insufficient-evidence", stype, sid,
                         f"{label} sample is degenerate "
                         f"(zero variance, all values "
                         f"{_fmt(float(sample[0]))}); a constant "
                         "sample proves no distribution shape",
                         severity="warn")

    def check_cdf_evidence(stype, sid, label, points, window=None):
        if points is None:
            return
        findings.check()
        # CDF points carry no row denominator, so the point count
        # itself is the evidence count against the window fraction:
        # a 5-point CDF over a 10,000-row window is token evidence
        # and warns, never a clean PASS.
        if window and window.get("row_count") \
                and len(points) < window["row_count"] \
                * policy["min_evidence_fraction"]:
            findings.add("insufficient-evidence", stype, sid,
                         f"{label} CDF has {len(points)} point(s), "
                         f"below {policy['min_evidence_fraction']} "
                         f"of window row_count "
                         f"{window['row_count']}; token drift "
                         "evidence", severity="warn")
        if len(points) < policy["min_cdf_points"]:
            findings.add("insufficient-evidence", stype, sid,
                         f"{label} CDF has {len(points)} point(s) < "
                         f"min_cdf_points {policy['min_cdf_points']}",
                         severity="fail" if len(points) < 3 else "warn")
        if points and points[-1][1] < 0.99:
            findings.add("insufficient-evidence", stype, sid,
                         f"{label} CDF reaches only "
                         f"{_round(points[-1][1])}, not ~1.0; "
                         "truncated CDF evidence")
        if points and points[0][1] > 0.01:
            findings.add("insufficient-evidence", stype, sid,
                         f"{label} CDF starts at "
                         f"{_round(points[0][1])} > 0.01; left tail "
                         "truncated", severity="warn")

    def consistency(stype, sid, label, diff, warn_at=None, fail_at=None):
        """Warn/fail bands for cross-section numeric disagreement."""
        warn_at = ctol if warn_at is None else warn_at
        fail_at = 2 * ctol if fail_at is None else fail_at
        findings.check()
        if diff > fail_at:
            findings.add("cross-consistency", stype, sid,
                         f"{label} disagree by {_round(diff)} "
                         f"> {fail_at}")
        elif diff > warn_at:
            findings.add("cross-consistency", stype, sid,
                         f"{label} disagree by {_round(diff)} "
                         f"> {warn_at}", severity="warn")

    def evidence_vs_missing(stype, sid, label, total, window,
                            missing_rate):
        """Evidence totals count non-missing values. A subsample
        below the non-missing population is allowed (down to
        min_evidence_fraction, checked separately), but a total
        above (1-missing_rate)*window_rows beyond the consistency
        tolerance (plus one row of rounding slack) contradicts the
        declared missing rate: e.g. missing_rate 0.99 over 10,000
        rows leaves ~100 non-missing values, not 1,000 bin counts."""
        if total is None or missing_rate is None or not window \
                or not window.get("row_count"):
            return
        findings.check()
        expected = (1 - missing_rate) * window["row_count"]
        if total > expected * (1 + ctol) + 1:
            findings.add("cross-consistency", stype, sid,
                         f"{label} total {total} exceeds the "
                         f"non-missing rows implied by missing_rate "
                         f"{missing_rate} over window row_count "
                         f"{window['row_count']} "
                         f"({_round(expected)} expected) beyond "
                         f"tolerance {ctol}")

    def sample_mean_consistency(stype, sid, label, sample,
                                declared_mean, scale):
        """Sample mean vs declared mean. Tolerance accounts for
        sample size: max(consistency_tolerance*scale,
        4*sample_std/sqrt(n)) warns, twice that fails. The observed
        sample std is used (not the declared std) so an inflated
        declared std cannot widen the tolerance and hide a shift;
        a constant sample gets only the scale floor."""
        if not sample or declared_mean is None:
            return
        mean, std = sample_mean_std(sample)
        tol_mean = max(ctol * scale,
                       4 * std / math.sqrt(len(sample)))
        consistency(stype, sid,
                    f"{label} sample mean {_round(mean)} "
                    f"(n={len(sample)}) vs declared mean "
                    f"{_round(declared_mean)}",
                    abs(mean - declared_mean),
                    warn_at=tol_mean, fail_at=2 * tol_mean)

    # Export freshness / emptiness
    findings.check(3)
    generated = data["generated_at"]
    if generated is not None:
        age_hours = (now - generated).total_seconds() / 3600
        if age_hours > policy["max_export_age_hours"]:
            findings.add("stale-export", "export", "export",
                         f"export age {_round(age_hours)}h exceeds "
                         f"{policy['max_export_age_hours']}h")
        if -age_hours * 60 > policy["future_tolerance_minutes"]:
            findings.add("future-export", "export", "export",
                         "generated_at is in the future beyond tolerance")
    perf = data["performance"]
    confusion = perf["confusion"] if perf else None
    eval_total = sum(confusion.values()) if confusion else 0
    if not data["features"] or eval_total == 0:
        findings.add("empty-export", "export", "export",
                     f"features={len(data['features'])} "
                     f"evaluation rows from confusion={eval_total}; "
                     "empty proves nothing")
    if data["environment"] is None:
        missing("export", "environment", "environment")
    if len(data["features"]) < policy["min_features"] \
            and data["features"]:
        findings.add("missing-evidence", "export", "features",
                     f"only {len(data['features'])} feature(s) "
                     f"exported < min_features "
                     f"{policy['min_features']}; a one-feature export "
                     "cannot prove the feature set")
    for key in ("reference_window", "current_window", "evaluation_window"):
        window = data[key]
        findings.check()
        if window is None:
            missing("export", key, key, severity="fail")
            findings.skip(f"{key}_missing")
            continue
        for field in ("start", "end", "row_count"):
            if window[field] is None:
                missing("export", f"{key}.{field}", f"{key}.{field}",
                        severity="fail")
        if window["start"] and window["end"] \
                and window["start"] >= window["end"]:
            findings.add("window-inconsistency", "export", key,
                         f"{key} start is not before end")
        if window["row_count"] == 0:
            findings.add("window-inconsistency", "export", key,
                         f"{key} row_count is zero")
        for field in ("start", "end"):
            if window[field] and window[field] > now + future_tol:
                findings.add("window-inconsistency", "export",
                             f"{key}.{field}",
                             f"{key} {field} is in the future")
    ref_w, cur_w = data["reference_window"], data["current_window"]
    eval_w = data["evaluation_window"]
    if ref_w and cur_w and ref_w["start"] and cur_w["start"] \
            and cur_w["start"] < ref_w["start"]:
        findings.add("window-inconsistency", "export", "current_window",
                     "current window starts before reference window")
    # Strict ordering: current must start at or after the reference
    # window ends. Identical windows (or any overlap) compare a
    # window against itself and prove no drift.
    if ref_w and cur_w and ref_w["end"] and cur_w["start"] \
            and cur_w["start"] < ref_w["end"]:
        findings.add("window-inconsistency", "export", "current_window",
                     "current window overlaps the reference window "
                     "(identical windows included); current must "
                     "start at or after the reference window ends")
    if eval_w and eval_w["row_count"] and eval_total:
        consistency("export", "evaluation_window.row_count",
                    "evaluation_window row_count vs confusion total",
                    abs(eval_w["row_count"] - eval_total) / eval_total)

    # ---- Feature drift / skew / leakage ----
    feature_metrics, drifted, worst_psi = [], 0, None
    for feat in data["features"]:
        fid = feat["feature_id"] or "unknown-feature"
        metrics = {"feature_id": fid, "type": feat["type"],
                   "psi": None, "ks": None, "tvd": None, "jsd": None}
        is_drifted = False
        findings.check(4)
        if feat["reference_type"] and feat["current_type"] \
                and feat["reference_type"] != feat["current_type"]:
            findings.add("feature-type-change", "feature", fid,
                         f"type changed {feat['reference_type']} -> "
                         f"{feat['current_type']}")
        if feat["in_reference"] and feat["in_current"] is False:
            findings.add("missing-feature", "feature", fid,
                         "feature in reference but missing from current")
        if feat["in_current"] and feat["in_reference"] is False:
            findings.add("new-feature", "feature", fid,
                         "feature in current but not in reference")
        # Required-evidence matrix (per feature). FAIL: type and
        # prediction-time availability (leakage cannot be ruled out).
        # WARN: quality/skew/importance stats. Neither is clean.
        if feat["type"] is None:
            missing("feature", fid, "type", severity="fail")
        for field in ("reference_type", "current_type",
                      "in_reference", "in_current",
                      "reference_missing_rate", "current_missing_rate",
                      "out_of_range_rate", "unseen_category_rate",
                      "freshness_hours", "importance",
                      "univariate_auc", "correlation",
                      "availability_delay_hours", "is_id_like"):
            if feat[field] is None:
                missing("feature", fid, field)
        if feat["available_at_prediction"] is None:
            missing("feature", fid, "available_at_prediction",
                    severity="fail")
        if feat["type"] == "numeric":
            for field in ("training_mean", "serving_mean",
                          "training_std", "serving_std"):
                if feat[field] is None:
                    missing("feature", fid, field)
        # Type / presence cross-consistency
        for field in ("reference_type", "current_type"):
            if feat[field] is not None and feat[field] not in (
                    "numeric", "categorical"):
                findings.add("schema-validation", "feature", fid,
                             f"{field} must be numeric or categorical")
            elif feat["type"] and feat[field] \
                    and feat[field] != feat["type"]:
                findings.add("cross-consistency", "feature", fid,
                             f"type {feat['type']} contradicts "
                             f"{field} {feat[field]}")
        if feat["in_reference"] is False \
                and feat["in_current"] is False:
            findings.add("cross-consistency", "feature", fid,
                         "feature is in neither reference nor current "
                         "window")
        has_bins = bool(feat["reference_bins"] or feat["current_bins"])
        has_cats = bool(feat["categories"])
        has_numeric_evidence = bool(
            has_bins or feat["reference_sample"]
            or feat["current_sample"] or feat["reference_cdf"]
            or feat["current_cdf"])
        if feat["type"] == "numeric" and has_cats \
                and not has_numeric_evidence:
            findings.add("cross-consistency", "feature", fid,
                         "numeric feature exported with only category "
                         "counts")
        if feat["type"] == "categorical" and has_bins and not has_cats:
            findings.add("cross-consistency", "feature", fid,
                         "categorical feature exported with only "
                         "numeric bins")
        if feat["type"] == "categorical" and has_bins and has_cats:
            findings.add("cross-consistency", "feature", fid,
                         "categorical feature also exports numeric "
                         "bins", severity="warn")
        if feat["type"] == "numeric" and has_cats \
                and has_numeric_evidence:
            findings.add("cross-consistency", "feature", fid,
                         "numeric feature also exports category counts",
                         severity="warn")
        ref_evidence_total = (
            sum(feat["reference_bins"]["counts"])
            if feat["reference_bins"]
            and feat["reference_bins"]["counts"] else 0) + sum(
            c["reference_count"] or 0 for c in feat["categories"] or [])
        cur_evidence_total = (
            sum(feat["current_bins"]["counts"])
            if feat["current_bins"]
            and feat["current_bins"]["counts"] else 0) + sum(
            c["current_count"] or 0 for c in feat["categories"] or [])
        if feat["in_reference"] is False and ref_evidence_total > 0:
            findings.add("cross-consistency", "feature", fid,
                         "in_reference is false but reference evidence "
                         "counts are present", severity="warn")
        if feat["in_current"] is False and cur_evidence_total > 0:
            findings.add("cross-consistency", "feature", fid,
                         "in_current is false but current evidence "
                         "counts are present", severity="warn")
        check_bins_evidence("feature", fid, "reference_bins",
                            feat["reference_bins"], ref_w)
        check_bins_evidence("feature", fid, "current_bins",
                            feat["current_bins"], cur_w)
        check_sample_evidence("feature", fid, "reference_sample",
                              feat["reference_sample"], ref_w)
        check_sample_evidence("feature", fid, "current_sample",
                              feat["current_sample"], cur_w)
        check_cdf_evidence("feature", fid, "reference_cdf",
                           feat["reference_cdf"], ref_w)
        check_cdf_evidence("feature", fid, "current_cdf",
                           feat["current_cdf"], cur_w)
        # Evidence totals vs declared missing rates (both numeric
        # bins/samples and categorical counts).
        for label, bins, sample, window, rate in (
                ("reference_bins", feat["reference_bins"],
                 feat["reference_sample"], ref_w,
                 feat["reference_missing_rate"]),
                ("current_bins", feat["current_bins"],
                 feat["current_sample"], cur_w,
                 feat["current_missing_rate"])):
            if bins and bins.get("counts") is not None:
                evidence_vs_missing("feature", fid, label,
                                    sum(bins["counts"]), window, rate)
            if sample is not None:
                evidence_vs_missing(
                    "feature", fid,
                    label.replace("_bins", "_sample"),
                    len(sample), window, rate)
        if feat["categories"] is not None:
            evidence_vs_missing(
                "feature", fid, "categories reference",
                sum(c["reference_count"] or 0
                    for c in feat["categories"]),
                ref_w, feat["reference_missing_rate"])
            evidence_vs_missing(
                "feature", fid, "categories current",
                sum(c["current_count"] or 0
                    for c in feat["categories"]),
                cur_w, feat["current_missing_rate"])
        if feat["categories"] is not None:
            findings.check()
            if len(feat["categories"]) < 2:
                findings.add("insufficient-evidence", "feature", fid,
                             "fewer than 2 categories exported; "
                             "categorical drift is unprovable")
            evidence_vs_window(
                "feature", fid, "categories reference",
                sum(c["reference_count"] or 0
                    for c in feat["categories"]), ref_w)
            evidence_vs_window(
                "feature", fid, "categories current",
                sum(c["current_count"] or 0
                    for c in feat["categories"]), cur_w)
        # Binned PSI
        rb, cb = feat["reference_bins"], feat["current_bins"]
        if rb and cb and rb["counts"] is not None \
                and cb["counts"] is not None:
            edges_differ = (
                rb["bin_edges"] is not None and cb["bin_edges"] is not None
                and (len(rb["bin_edges"]) != len(cb["bin_edges"]) or any(
                    abs(a - b) > 1e-12
                    for a, b in zip(rb["bin_edges"], cb["bin_edges"]))))
            if edges_differ or len(rb["counts"]) != len(cb["counts"]):
                findings.add("bin-edge-mismatch", "feature", fid,
                             "reference/current bin edges or bin counts "
                             "differ; PSI not computed")
                findings.skip("psi_bin_edge_mismatch")
            elif sum(rb["counts"]) == 0 or sum(cb["counts"]) == 0:
                findings.add("zero-bin-evidence", "feature", fid,
                             "bin counts total zero on one side; "
                             "no drift evidence", severity="fail")
                findings.skip("psi_zero_counts")
            else:
                psi = psi_from_counts(rb["counts"], cb["counts"])
                metrics["psi"] = _round(psi)
                zero_share = sum(1 for a, b in zip(rb["counts"],
                                                   cb["counts"])
                                 if a == 0 or b == 0) / len(rb["counts"])
                if zero_share > 0.5:
                    findings.add("zero-bin-evidence", "feature", fid,
                                 f"{_round(zero_share)} of bins are zero "
                                 "on at least one side")
                is_drifted |= _band(findings, psi, policy["psi_warn"],
                                    policy["psi_fail"], "feature-drift",
                                    "feature-drift-warn", "feature", fid,
                                    "PSI")
        # KS from samples or CDF points
        ks = None
        if feat["reference_sample"] and feat["current_sample"]:
            ks = ks_from_samples(feat["reference_sample"],
                                 feat["current_sample"])
        elif feat["reference_cdf"] and feat["current_cdf"]:
            ks = ks_from_cdf(feat["reference_cdf"], feat["current_cdf"])
        if ks is not None:
            metrics["ks"] = _round(ks)
            is_drifted |= _band(findings, ks, policy["ks_warn"],
                                policy["ks_fail"], "feature-drift",
                                "feature-drift-warn", "feature", fid, "KS")
        # Categorical TVD / JSD / PSI
        if feat["categories"]:
            cats = feat["categories"]
            if any(c["reference_count"] is None
                   or c["current_count"] is None for c in cats):
                findings.add("missing-drift-evidence", "feature", fid,
                             "category counts incomplete")
                findings.skip("categorical_counts_incomplete")
            else:
                ref_counts = [c["reference_count"] for c in cats]
                cur_counts = [c["current_count"] for c in cats]
                p, q = proportions(ref_counts), proportions(cur_counts)
                if p is None or q is None:
                    findings.add("zero-bin-evidence", "feature", fid,
                                 "category counts total zero on one side",
                                 severity="fail")
                    findings.skip("categorical_zero_counts")
                else:
                    tvd, jsd = total_variation(p, q), jensen_shannon(p, q)
                    metrics["tvd"], metrics["jsd"] = _round(tvd), _round(jsd)
                    if metrics["psi"] is None:
                        metrics["psi"] = _round(
                            psi_from_counts(ref_counts, cur_counts))
                        is_drifted |= _band(
                            findings, metrics["psi"], policy["psi_warn"],
                            policy["psi_fail"], "feature-drift",
                            "feature-drift-warn", "feature", fid,
                            "categorical PSI")
                    is_drifted |= _band(findings, tvd, policy["tvd_warn"],
                                        policy["tvd_fail"], "feature-drift",
                                        "feature-drift-warn", "feature",
                                        fid, "TVD")
                    is_drifted |= _band(findings, jsd, policy["jsd_warn"],
                                        policy["jsd_fail"], "feature-drift",
                                        "feature-drift-warn", "feature",
                                        fid, "JSD")
        if metrics["psi"] is None and metrics["ks"] is None \
                and metrics["tvd"] is None:
            if not (rb and cb):
                findings.add("missing-drift-evidence", "feature", fid,
                             "no bins, categories, CDF points, or samples; "
                             "drift unchecked")
            findings.skip("feature_drift_no_evidence")
        if metrics["psi"] is not None:
            worst_psi = metrics["psi"] if worst_psi is None \
                else max(worst_psi, metrics["psi"])
        if feat["declared_psi"] is not None:
            findings.check()
            if metrics["psi"] is None or abs(
                    feat["declared_psi"] - metrics["psi"]) > tol:
                findings.add("declared-summary-mismatch", "feature", fid,
                             f"declared_psi {feat['declared_psi']} != "
                             f"recomputed {metrics['psi']}")
        else:
            # Like declared-summary omission: missing declared
            # evidence warns, never a clean PASS.
            missing("feature", fid, "declared_psi")
        # Declared moments vs evidence. Bin edges are finite in this
        # schema (no open-ended outer bins), so the support is
        # [edges[0], edges[-1]]: the declared mean must lie inside
        # it (consistency_tolerance*width slack for out-of-range
        # tails) and the declared std must satisfy Popoviciu's
        # bound std <= width/2 (same slack for sample std). An
        # inflated training_std therefore cannot hide serving
        # shift. Sample means and CDF-implied mean bounds are
        # cross-checked against the same declared means.
        if feat["type"] == "numeric":
            for side, mean_key, std_key, bins, other_bins, sample, \
                    cdf in (
                    ("reference", "training_mean", "training_std",
                     feat["reference_bins"], feat["current_bins"],
                     feat["reference_sample"], feat["reference_cdf"]),
                    ("current", "serving_mean", "serving_std",
                     feat["current_bins"], feat["reference_bins"],
                     feat["current_sample"], feat["current_cdf"])):
                support_bins = bins if bins and bins.get("bin_edges") \
                    and len(bins["bin_edges"]) >= 2 else (
                    other_bins if other_bins
                    and other_bins.get("bin_edges")
                    and len(other_bins["bin_edges"]) >= 2 else None)
                scale = None
                if support_bins is not None:
                    edges = support_bins["bin_edges"]
                    lo, hi = edges[0], edges[-1]
                    width = hi - lo
                    scale = width
                    findings.check(2)
                    mean, std = feat[mean_key], feat[std_key]
                    if mean is not None and width > 0 and (
                            mean < lo - ctol * width
                            or mean > hi + ctol * width):
                        findings.add(
                            "cross-consistency", "feature", fid,
                            f"{mean_key} {_fmt(mean)} lies outside "
                            f"the {side} bin-edge support "
                            f"[{_fmt(float(lo))}, {_fmt(float(hi))}] "
                            f"beyond tolerance {ctol} of the "
                            "support width")
                    if std is not None and width > 0 and \
                            std > (width / 2) * (1 + ctol):
                        findings.add(
                            "cross-consistency", "feature", fid,
                            f"{std_key} {_fmt(std)} exceeds the "
                            f"Popoviciu bound width/2 = "
                            f"{_round(width / 2)} for {side} "
                            f"bin-edge support "
                            f"[{_fmt(float(lo))}, {_fmt(float(hi))}] "
                            f"beyond tolerance {ctol}")
                    # Bin-midpoint mean vs declared mean (same
                    # allowance as score bins: half the widest
                    # bin, plus consistency tolerance of width).
                    if bins and bins.get("counts") \
                            and bins.get("bin_edges") \
                            and len(bins["bin_edges"]) \
                            == len(bins["counts"]) + 1 \
                            and sum(bins["counts"]) > 0 \
                            and feat[mean_key] is not None:
                        bedges, counts = bins["bin_edges"], \
                            bins["counts"]
                        approx = sum(
                            c * (bedges[i] + bedges[i + 1]) / 2
                            for i, c in enumerate(counts)) \
                            / sum(counts)
                        bound = max(bedges[i + 1] - bedges[i]
                                    for i in range(len(counts))) / 2
                        consistency(
                            "feature", fid,
                            f"{mean_key} vs {side} bin-midpoint "
                            f"mean {_round(approx)}",
                            abs(feat[mean_key] - approx),
                            warn_at=bound + ctol * width,
                            fail_at=bound + 2 * ctol * width)
                if scale is None:
                    scale = max(
                        abs(feat[mean_key] or 0),
                        feat[std_key] or 0,
                        (max(sample) - min(sample)) if sample else 0,
                        (cdf[-1][0] - cdf[0][0]) if cdf else 0, 1.0)
                sample_mean_consistency(
                    "feature", fid, f"{side}_sample", sample,
                    feat[mean_key], scale)
                if cdf and feat[mean_key] is not None:
                    bounds = cdf_mean_bounds(cdf)
                    if bounds is not None:
                        findings.check()
                        cdf_lo, cdf_hi = bounds
                        slack = ctol * scale
                        mean = feat[mean_key]
                        if mean < cdf_lo - slack \
                                or mean > cdf_hi + slack:
                            findings.add(
                                "cross-consistency", "feature", fid,
                                f"{mean_key} {_fmt(mean)} lies "
                                f"outside the {side} CDF-implied "
                                f"mean bounds [{_round(cdf_lo)}, "
                                f"{_round(cdf_hi)}] beyond "
                                f"tolerance {_round(slack)}")
                        elif mean < cdf_lo or mean > cdf_hi:
                            findings.add(
                                "cross-consistency", "feature", fid,
                                f"{mean_key} {_fmt(mean)} lies "
                                f"outside the {side} CDF-implied "
                                f"mean bounds [{_round(cdf_lo)}, "
                                f"{_round(cdf_hi)}]",
                                severity="warn")
        drifted += 1 if is_drifted else 0
        metrics["drifted"] = is_drifted
        feature_metrics.append(metrics)

        # Skew / quality per feature
        findings.check(6)
        if feat["reference_missing_rate"] is not None \
                and feat["current_missing_rate"] is not None:
            delta = abs(feat["current_missing_rate"]
                        - feat["reference_missing_rate"])
            if delta > policy["max_missing_rate_delta"]:
                findings.add("missing-value-shift", "feature", fid,
                             f"missing-rate delta {_round(delta)} > "
                             f"{policy['max_missing_rate_delta']}")
        else:
            findings.skip("missing_rate_not_exported")
        if feat["out_of_range_rate"] is not None \
                and feat["out_of_range_rate"] > policy["max_out_of_range_rate"]:
            findings.add("out-of-range-rate", "feature", fid,
                         f"out-of-range rate {feat['out_of_range_rate']} > "
                         f"{policy['max_out_of_range_rate']}")
        if feat["unseen_category_rate"] is not None and \
                feat["unseen_category_rate"] > policy["max_unseen_category_rate"]:
            findings.add("out-of-range-rate", "feature", fid,
                         f"unseen-category rate "
                         f"{feat['unseen_category_rate']} > "
                         f"{policy['max_unseen_category_rate']}")
        if feat["freshness_hours"] is not None and \
                feat["freshness_hours"] > policy["max_feature_freshness_hours"]:
            findings.add("feature-staleness", "feature", fid,
                         f"freshness {feat['freshness_hours']}h > "
                         f"{policy['max_feature_freshness_hours']}h")
        if feat["training_mean"] is not None \
                and feat["serving_mean"] is not None:
            scale = feat["training_std"] if feat["training_std"] else None
            if scale:
                skew_units = abs(feat["serving_mean"]
                                 - feat["training_mean"]) / scale
                if skew_units > policy["max_skew_std_units"]:
                    findings.add("training-serving-skew", "feature", fid,
                                 f"serving mean is {_round(skew_units)} "
                                 "training std from training mean")
            elif feat["serving_mean"] != feat["training_mean"]:
                findings.add("training-serving-skew", "feature", fid,
                             "training std is zero/missing but serving "
                             "mean differs from training mean")
        if feat["training_std"] and feat["serving_std"] is not None:
            ratio = feat["serving_std"] / feat["training_std"]
            if ratio < 0.5 or ratio > 2.0:
                findings.add("training-serving-skew", "feature", fid,
                             f"serving/training std ratio {_round(ratio)} "
                             "outside [0.5, 2.0]")

        # Leakage signals
        findings.check(4)
        if feat["available_at_prediction"] is False:
            findings.add("label-leakage", "feature", fid,
                         "feature is not available at prediction time")
        if feat["availability_delay_hours"] is not None \
                and feat["availability_delay_hours"] > 0:
            findings.add("label-leakage", "feature", fid,
                         f"feature arrives "
                         f"{feat['availability_delay_hours']}h after "
                         "prediction time")
        importance = feat["importance"] or 0
        auc, corr = feat["univariate_auc"], feat["correlation"]
        if importance >= policy["leakage_importance_threshold"] and (
                (auc is not None and auc >= policy["leakage_auc_threshold"])
                or (corr is not None
                    and abs(corr) >= policy["leakage_correlation_threshold"])):
            findings.add("label-leakage", "feature", fid,
                         f"importance {importance} with univariate "
                         f"AUC {auc} / correlation {corr}: leakage signal")
        elif (auc is not None
              and auc >= policy["leakage_auc_alone_threshold"]) or (
                corr is not None and abs(corr)
                >= policy["leakage_correlation_alone_threshold"]):
            # Near-perfect univariate signal fails alone, whatever
            # the importance (leakage_*_alone_threshold).
            findings.add("label-leakage", "feature", fid,
                         f"univariate AUC {auc} / correlation {corr} "
                         "is near-perfect alone (alone thresholds "
                         f"{policy['leakage_auc_alone_threshold']} / "
                         f"{policy['leakage_correlation_alone_threshold']})")
        elif feat["importance"] is None and (
                (auc is not None
                 and auc >= policy["leakage_auc_threshold"])
                or (corr is not None and abs(corr)
                    >= policy["leakage_correlation_threshold"])):
            findings.add("missing-evidence", "feature", fid,
                         "importance not exported while univariate "
                         f"AUC {auc} / correlation {corr} is at the "
                         "leakage threshold; leakage cannot be ruled "
                         "out", severity="fail",
                         evidence={"field": "importance"})
        elif (auc is not None
              and policy["leakage_auc_threshold"] <= auc
              < policy["leakage_auc_alone_threshold"]) or (
                corr is not None
                and policy["leakage_correlation_threshold"]
                <= abs(corr)
                < policy["leakage_correlation_alone_threshold"]):
            # Warn band below the alone threshold: at the leakage
            # threshold but low importance.
            findings.add("label-leakage", "feature", fid,
                         f"univariate AUC {auc} / correlation {corr} "
                         "is at the leakage threshold with low "
                         f"importance {importance}; below the alone "
                         "threshold but not clean",
                         severity="warn")
        if feat["is_id_like"]:
            findings.add("id-like-feature", "feature", fid,
                         "ID-like feature used as model input")

    # Schema hash skew
    findings.check()
    skew = data["skew"]
    if skew and skew["training_schema_hash"] and skew["serving_schema_hash"]:
        if skew["training_schema_hash"] != skew["serving_schema_hash"]:
            findings.add("schema-hash-mismatch", "export", "skew",
                         "training and serving schema hashes differ")
        for field in ("training_schema_hash", "serving_schema_hash"):
            if token_string(skew[field], 3):
                findings.add("insufficient-evidence", "export",
                             f"skew.{field}",
                             f"{field} is a token string; pin a real "
                             "schema hash/version")
    else:
        missing("export", "skew", "skew training/serving schema "
                "hashes", severity="fail")
        findings.skip("schema_hash_not_exported")

    # ---- Score drift ----
    score_metrics = {"psi": None, "ks": None, "mean_shift": None,
                     "positive_rate_shift": None}
    score = data["score"]
    if score is None:
        findings.add("missing-drift-evidence", "metric",
                     "score_distribution",
                     "no score distribution exported; score drift unchecked")
        findings.skip("score_distribution_missing")
    else:
        rb, cb = score["reference_bins"], score["current_bins"]
        for field in ("reference_mean", "current_mean",
                      "reference_positive_rate",
                      "current_positive_rate",
                      "reference_quantiles", "current_quantiles"):
            if score[field] is None:
                missing("metric", "score_distribution", field)
        check_bins_evidence("metric", "score_distribution",
                            "score reference_bins", rb, ref_w)
        check_bins_evidence("metric", "score_distribution",
                            "score current_bins", cb, cur_w)
        check_sample_evidence("metric", "score_distribution",
                              "score reference_sample",
                              score["reference_sample"], ref_w)
        check_sample_evidence("metric", "score_distribution",
                              "score current_sample",
                              score["current_sample"], cur_w)
        # Score sample vs declared mean / positive rate (threshold
        # 0.5) / quantiles. Tolerances account for sample size:
        # mean max(ctol, 4*sample_std/sqrt(n)); positive rate
        # max(ctol, 4*sqrt(p(1-p)/n)) with declared p; quantiles
        # max(ctol, 1/sqrt(n)). Warn at the tolerance, fail at 2x.
        for label, sample, mean_key, rate_key, quant_key in (
                ("reference", score["reference_sample"],
                 "reference_mean", "reference_positive_rate",
                 "reference_quantiles"),
                ("current", score["current_sample"],
                 "current_mean", "current_positive_rate",
                 "current_quantiles")):
            if not sample:
                continue
            sample_mean_consistency(
                "metric", f"score_{label}_sample_mean",
                f"score {label}_sample", sample,
                score[mean_key], 1.0)
            if score[rate_key] is not None:
                rate = score[rate_key]
                sample_rate = sum(1 for v in sample if v >= 0.5) \
                    / len(sample)
                tol_rate = max(ctol, 4 * math.sqrt(
                    rate * (1 - rate) / len(sample)))
                consistency(
                    "metric", f"score_{label}_sample_positive_rate",
                    f"score {label}_sample positive rate "
                    f"{_round(sample_rate)} (n={len(sample)}) vs "
                    f"declared {rate}",
                    abs(sample_rate - rate),
                    warn_at=tol_rate, fail_at=2 * tol_rate)
            quantiles = score[quant_key]
            if quantiles:
                tol_q = max(ctol, 1 / math.sqrt(len(sample)))
                for qname, q in (("p50", 0.5), ("p90", 0.9),
                                 ("p99", 0.99)):
                    if quantiles[qname] is not None:
                        sample_q = sample_quantile(sample, q)
                        consistency(
                            "metric",
                            f"score_{label}_sample_{qname}",
                            f"score {label}_sample {qname} "
                            f"{_round(sample_q)} (n={len(sample)}) "
                            f"vs declared {quantiles[qname]}",
                            abs(sample_q - quantiles[qname]),
                            warn_at=tol_q, fail_at=2 * tol_q)
        # Declared mean / positive rate vs the bins themselves. Mean
        # approximation error is bounded by half the widest bin;
        # positive rate (threshold 0.5) must lie between the share
        # strictly above 0.5 and that plus the straddling bin share.
        for label, bins, mean_key, rate_key in (
                ("reference", rb, "reference_mean",
                 "reference_positive_rate"),
                ("current", cb, "current_mean",
                 "current_positive_rate")):
            if not bins or not bins.get("counts") \
                    or not bins.get("bin_edges") \
                    or len(bins["bin_edges"]) != len(bins["counts"]) + 1 \
                    or sum(bins["counts"]) == 0:
                continue
            edges, counts = bins["bin_edges"], bins["counts"]
            total = sum(counts)
            if score[mean_key] is not None:
                approx = sum(c * (edges[i] + edges[i + 1]) / 2
                             for i, c in enumerate(counts)) / total
                bound = max(edges[i + 1] - edges[i]
                            for i in range(len(counts))) / 2
                consistency(
                    "metric", f"score_{label}_mean_vs_bins",
                    f"score {label}_mean vs bin-midpoint mean "
                    f"{_round(approx)}",
                    abs(score[mean_key] - approx),
                    warn_at=bound + ctol, fail_at=bound + 2 * ctol)
            if score[rate_key] is not None:
                above = sum(c for i, c in enumerate(counts)
                            if edges[i] >= 0.5) / total
                straddle = sum(c for i, c in enumerate(counts)
                               if edges[i] < 0.5 < edges[i + 1]) / total
                rate = score[rate_key]
                outside = max(above - rate,
                              rate - (above + straddle), 0.0)
                consistency(
                    "metric", f"score_{label}_positive_rate_vs_bins",
                    f"score {label}_positive_rate vs bins above 0.5 "
                    f"[{_round(above)}, {_round(above + straddle)}]",
                    outside, warn_at=ctol, fail_at=2 * ctol)
            if edges[0] > 0 or edges[-1] < 1:
                findings.add("cross-consistency", "metric",
                             "score_distribution",
                             f"score {label} bin edges "
                             f"[{edges[0]}, {edges[-1]}] do not cover "
                             "[0, 1]", severity="warn")
        if rb and cb and rb["counts"] is not None \
                and cb["counts"] is not None:
            findings.check()
            edges_differ = (
                rb["bin_edges"] is not None and cb["bin_edges"] is not None
                and (len(rb["bin_edges"]) != len(cb["bin_edges"]) or any(
                    abs(a - b) > 1e-12
                    for a, b in zip(rb["bin_edges"], cb["bin_edges"]))))
            if edges_differ or len(rb["counts"]) != len(cb["counts"]):
                findings.add("bin-edge-mismatch", "metric",
                             "score_distribution",
                             "score bin edges/counts differ")
            elif sum(rb["counts"]) == 0 or sum(cb["counts"]) == 0:
                findings.add("zero-bin-evidence", "metric",
                             "score_distribution",
                             "score bin counts total zero on one side",
                             severity="fail")
            else:
                psi = psi_from_counts(rb["counts"], cb["counts"])
                score_metrics["psi"] = _round(psi)
                _band(findings, psi, policy["score_psi_warn"],
                      policy["score_psi_fail"], "score-drift",
                      "score-drift-warn", "metric", "score_distribution",
                      "score PSI")
        if score["reference_sample"] and score["current_sample"]:
            ks = ks_from_samples(score["reference_sample"],
                                 score["current_sample"])
            score_metrics["ks"] = _round(ks)
            _band(findings, ks, policy["score_ks_warn"],
                  policy["score_ks_fail"], "score-drift",
                  "score-drift-warn", "metric", "score_distribution",
                  "score KS")
        if score_metrics["psi"] is None and score_metrics["ks"] is None:
            findings.add("missing-drift-evidence", "metric",
                         "score_distribution",
                         "no score bins or samples; score drift unchecked")
            findings.skip("score_drift_no_evidence")
        findings.check(3)
        if score["reference_mean"] is not None \
                and score["current_mean"] is not None:
            shift = abs(score["current_mean"] - score["reference_mean"])
            score_metrics["mean_shift"] = _round(shift)
            if shift > policy["max_score_mean_shift"]:
                findings.add("score-drift", "metric", "score_mean",
                             f"score mean shift {_round(shift)} > "
                             f"{policy['max_score_mean_shift']}")
        if score["reference_positive_rate"] is not None \
                and score["current_positive_rate"] is not None:
            shift = abs(score["current_positive_rate"]
                        - score["reference_positive_rate"])
            score_metrics["positive_rate_shift"] = _round(shift)
            if shift > policy["max_positive_rate_shift"]:
                findings.add("score-drift", "metric", "positive_rate",
                             f"positive-rate shift {_round(shift)} > "
                             f"{policy['max_positive_rate_shift']}")
        rq, cq = score["reference_quantiles"], score["current_quantiles"]
        for label, quantiles in (("reference", rq), ("current", cq)):
            if quantiles and None not in quantiles.values():
                findings.check()
                if not (quantiles["p50"] <= quantiles["p90"]
                        <= quantiles["p99"]):
                    findings.add("schema-validation", "metric",
                                 "score_distribution",
                                 f"{label} quantiles not monotone "
                                 "p50<=p90<=p99")
        if rq and cq:
            for q in ("p50", "p90", "p99"):
                if rq[q] is not None and cq[q] is not None:
                    findings.check()
                    shift = abs(cq[q] - rq[q])
                    if shift > policy["max_quantile_shift"]:
                        findings.add("score-drift", "metric",
                                     f"score_{q}",
                                     f"score {q} shift {_round(shift)} > "
                                     f"{policy['max_quantile_shift']}")

    # ---- Performance / segments / calibration ----
    overall = confusion_metrics(**confusion) if confusion else None
    segment_metrics = []
    calibration = None
    if perf is None or confusion is None:
        findings.add("data-quality", "metric", "performance",
                     "no confusion counts exported; performance unproven")
        findings.skip("confusion_missing")
    else:
        findings.check(6)
        for metric, floor_key in (("accuracy", "min_accuracy"),
                                  ("precision", "min_precision"),
                                  ("recall", "min_recall"),
                                  ("f1", "min_f1")):
            value = overall[metric]
            if value is None:
                findings.add("metric-floor", "metric", metric,
                             f"{metric} undefined (zero denominator)")
            elif value < policy[floor_key]:
                findings.add("metric-floor", "metric", metric,
                             f"{metric} {_round(value)} < floor "
                             f"{policy[floor_key]}")
        for metric, cap_key in (("fpr", "max_fpr"), ("fnr", "max_fnr")):
            value = overall[metric]
            if value is not None and value > policy[cap_key]:
                findings.add("metric-floor", "metric", metric,
                             f"{metric} {_round(value)} > cap "
                             f"{policy[cap_key]}")
        # Wilson precision of recall/precision claims
        for metric, successes, n in (
                ("recall", confusion["tp"], confusion["tp"] + confusion["fn"]),
                ("precision", confusion["tp"],
                 confusion["tp"] + confusion["fp"])):
            findings.check()
            interval = wilson_interval(successes, n)
            if interval is None:
                findings.add("sample-size", "metric", metric,
                             f"{metric} has zero denominator; "
                             "no precision claim possible")
            elif (interval[1] - interval[0]) / 2 \
                    > policy["max_wilson_half_width"]:
                findings.add("sample-size", "metric", metric,
                             f"{metric} Wilson half-width "
                             f"{_round((interval[1] - interval[0]) / 2)} > "
                             f"{policy['max_wilson_half_width']} "
                             f"({successes}/{n})")
        # Baseline regression: fail when BOTH absolute and relative
        # drops exceed tolerance; warn when exactly one does (a
        # 0.99 -> 0.96 drop is material even at <=5% relative). A
        # tiny baseline cannot hard-fail a candidate: below
        # min_baseline_rows the comparison warns instead.
        baseline = perf["baseline_confusion"]
        if baseline:
            base_metrics = confusion_metrics(**baseline)
            baseline_tiny = base_metrics["total"] \
                < policy["min_baseline_rows"]
            if baseline_tiny:
                findings.add("sample-size", "metric", "baseline",
                             f"baseline n={base_metrics['total']} < "
                             f"min_baseline_rows "
                             f"{policy['min_baseline_rows']}; regression "
                             "comparison is not confident and cannot "
                             "hard-fail the candidate")
            for metric in ("accuracy", "precision", "recall", "f1"):
                findings.check()
                cand, base = overall[metric], base_metrics[metric]
                if cand is None or base is None or base <= 0:
                    continue
                drop_abs, drop_rel = base - cand, (base - cand) / base
                over_abs = drop_abs > policy["max_metric_drop_abs"]
                over_rel = drop_rel > policy["max_metric_drop_rel"]
                if over_abs and over_rel and not baseline_tiny:
                    findings.add("performance-regression", "metric", metric,
                                 f"{metric} dropped {_round(drop_abs)} abs "
                                 f"/ {_round(drop_rel)} rel vs baseline")
                elif over_abs or over_rel:
                    findings.add("performance-regression-warn", "metric",
                                 metric,
                                 f"{metric} dropped {_round(drop_abs)} "
                                 f"abs / {_round(drop_rel)} rel vs "
                                 "baseline; exceeds one regression "
                                 "tolerance"
                                 + (" (tiny baseline)" if baseline_tiny
                                    else ""))
        else:
            missing("metric", "baseline_confusion",
                    "baseline_confusion")
            findings.skip("baseline_confusion_missing")
        if perf["declared_auc"] is not None:
            findings.check()
            findings.add("unverifiable-auc", "metric", "auc",
                         f"declared AUC {perf['declared_auc']} cannot be "
                         "recomputed from confusion counts")
            if perf["baseline_auc"] is not None and \
                    perf["baseline_auc"] - perf["declared_auc"] \
                    > policy["max_metric_drop_abs"]:
                findings.add("performance-regression", "metric", "auc",
                             "declared AUC dropped vs baseline beyond "
                             "tolerance")
        # Segments
        segments = perf["segments"]
        if not segments:
            findings.add("small-segment", "segment", "segments",
                         "no segments exported; segment floors unchecked")
            findings.skip("segments_missing")
        else:
            if len(segments) == 1:
                # One segment (even identical to the overall
                # confusion) carries zero disparity information.
                findings.add("small-segment", "segment", "segments",
                             "only one segment exported; segment "
                             "disparity is unprovable and a single "
                             "segment never earns a clean PASS",
                             severity="warn")
            worst_recall = None
            for seg in segments:
                sid = seg["segment_id"] or "unknown-segment"
                findings.check(4)
                if seg["confusion"] is None:
                    findings.add("segment-floor", "segment", sid,
                                 "segment has no confusion counts")
                    segment_metrics.append({"segment_id": sid})
                    continue
                seg_metrics = confusion_metrics(**seg["confusion"])
                if seg["row_count"] is None:
                    missing("segment", sid, "row_count")
                rows = seg["row_count"] if seg["row_count"] is not None \
                    else seg_metrics["total"]
                if seg["row_count"] is not None \
                        and seg["row_count"] != seg_metrics["total"]:
                    findings.add("data-quality", "segment", sid,
                                 f"row_count {seg['row_count']} != "
                                 f"confusion total {seg_metrics['total']}")
                entry = {"segment_id": sid, "rows": rows,
                         **{k: _round(seg_metrics[k]) for k in
                            ("accuracy", "precision", "recall", "f1")}}
                segment_metrics.append(entry)
                if seg_metrics["total"] == 0:
                    findings.add("segment-floor", "segment", sid,
                                 "segment confusion total is zero; "
                                 "empty segment proves nothing")
                    continue
                if rows < policy["segment_min_rows"]:
                    findings.add("small-segment", "segment", sid,
                                 f"segment rows {rows} < "
                                 f"{policy['segment_min_rows']}; floor not "
                                 "confidently gateable")
                    continue
                for metric, floor_key in (
                        ("recall", "segment_min_recall"),
                        ("precision", "segment_min_precision"),
                        ("f1", "segment_min_f1")):
                    value = seg_metrics[metric]
                    if value is None or value < policy[floor_key]:
                        findings.add("segment-floor", "segment",
                                     f"{sid}:{metric}",
                                     f"segment {metric} "
                                     f"{_round(value) if value is not None else None} "
                                     f"< floor {policy[floor_key]}")
                if seg_metrics["recall"] is not None:
                    worst_recall = seg_metrics["recall"] \
                        if worst_recall is None else min(
                            worst_recall, seg_metrics["recall"])
            findings.check(2)
            if worst_recall is not None and overall["recall"] is not None:
                gap = overall["recall"] - worst_recall
                if gap > policy["max_segment_gap"]:
                    findings.add("segment-disparity", "segment", "recall",
                                 f"overall-worst segment recall gap "
                                 f"{_round(gap)} > "
                                 f"{policy['max_segment_gap']}")
                if worst_recall > 0:
                    ratio = overall["recall"] / worst_recall
                    if ratio > policy["max_disparity_ratio"]:
                        findings.add("segment-disparity", "segment",
                                     "recall_ratio",
                                     f"overall/worst recall ratio "
                                     f"{_round(ratio)} > "
                                     f"{policy['max_disparity_ratio']}")
                elif overall["recall"] > 0:
                    findings.add("segment-disparity", "segment",
                                 "recall_ratio",
                                 "worst segment recall is zero while "
                                 "overall recall is positive")
            seg_total = sum(
                (seg["confusion"] and sum(seg["confusion"].values()))
                or 0 for seg in segments)
            if eval_total:
                consistency("segment", "segments",
                            "segment confusion totals vs evaluation "
                            "rows (segments are a partition)",
                            abs(seg_total - eval_total) / eval_total)
        # Calibration
        bins = perf["calibration_bins"]
        if not bins:
            findings.add("missing-calibration-evidence", "metric",
                         "calibration",
                         "no calibration bins exported; calibration "
                         "unchecked")
            findings.skip("calibration_bins_missing")
        else:
            findings.check(4)
            if any(b["count"] == 0 for b in bins):
                findings.add("zero-bin-evidence", "metric", "calibration",
                             "calibration bins with zero count present")
            if len(bins) < policy["min_calibration_bins"]:
                findings.add("insufficient-evidence", "metric",
                             "calibration_bins",
                             f"{len(bins)} calibration bin(s) < "
                             f"min_calibration_bins "
                             f"{policy['min_calibration_bins']}",
                             severity="fail" if len(bins) <= 1
                             else "warn")
            calibration = calibration_metrics(bins)
            if calibration is None:
                findings.add("calibration-error", "metric", "calibration",
                             "calibration bins total zero; no evidence")
            else:
                if eval_total:
                    fraction = calibration["total"] / eval_total
                    findings.check()
                    if fraction > 1 + ctol:
                        findings.add("cross-consistency", "metric",
                                     "calibration_bins",
                                     f"calibration total "
                                     f"{calibration['total']} exceeds "
                                     f"evaluation rows {eval_total}")
                    elif fraction < policy["min_calibration_fraction"]:
                        findings.add("insufficient-evidence", "metric",
                                     "calibration_bins",
                                     f"calibration total "
                                     f"{calibration['total']} is "
                                     f"{_round(fraction)} of evaluation "
                                     f"rows {eval_total} < "
                                     f"min_calibration_fraction "
                                     f"{policy['min_calibration_fraction']}")
                    elif fraction < 0.9:
                        findings.add("insufficient-evidence", "metric",
                                     "calibration_bins",
                                     f"calibration covers only "
                                     f"{_round(fraction)} of evaluation "
                                     "rows", severity="warn")
                    if overall and overall["prevalence"] is not None:
                        consistency(
                            "metric", "calibration_prevalence",
                            "calibration weighted observed rate vs "
                            "confusion prevalence",
                            abs(calibration["prevalence"]
                                - overall["prevalence"]))
                for metric, cap_key in (("ece", "max_ece"),
                                        ("mce", "max_mce")):
                    if calibration[metric] > policy[cap_key]:
                        findings.add("calibration-error", "metric", metric,
                                     f"{metric} "
                                     f"{_round(calibration[metric])} > "
                                     f"{policy[cap_key]}")
                # Brier vs prevalence baseline (skill), not an
                # absolute cap alone: calibrated uncertainty
                # (p=0.5, prevalence 0.5, brier 0.25, skill 0)
                # warns for no skill but does not fail; worse than
                # the constant-prevalence predictor fails.
                findings.check()
                brier, baseline_brier = calibration["brier"], \
                    calibration["brier_baseline"]
                skill = calibration["brier_skill"]
                if brier > max(policy["max_brier"], baseline_brier) \
                        or (baseline_brier > 0
                            and brier > baseline_brier * 1.05):
                    findings.add("calibration-error", "metric", "brier",
                                 f"brier {_round(brier)} exceeds "
                                 f"max(max_brier {policy['max_brier']}, "
                                 f"prevalence baseline "
                                 f"{_round(baseline_brier)}); skill "
                                 f"{_round(skill) if skill is not None else None}")
                elif skill is not None \
                        and skill < policy["min_brier_skill"]:
                    findings.add("calibration-error", "metric",
                                 "brier_skill",
                                 f"brier skill {_round(skill)} < "
                                 f"min_brier_skill "
                                 f"{policy['min_brier_skill']}; no "
                                 "skill over the prevalence baseline",
                                 severity="warn")
        findings.check(2)
        slope, intercept = perf["calibration_slope"], \
            perf["calibration_intercept"]
        if slope is None:
            missing("metric", "calibration_slope", "calibration_slope")
        if intercept is None:
            missing("metric", "calibration_intercept",
                    "calibration_intercept")
        if slope is not None and not (
                policy["calibration_slope_min"] <= slope
                <= policy["calibration_slope_max"]):
            findings.add("calibration-implausible", "metric",
                         "calibration_slope",
                         f"slope {slope} outside "
                         f"[{policy['calibration_slope_min']}, "
                         f"{policy['calibration_slope_max']}]")
        if intercept is not None and abs(intercept) \
                > policy["max_calibration_intercept_abs"]:
            findings.add("calibration-implausible", "metric",
                         "calibration_intercept",
                         f"|intercept| {abs(intercept)} > "
                         f"{policy['max_calibration_intercept_abs']}")

    # ---- Data quality / leakage across splits ----
    dq = data["data_quality"]
    if dq is None:
        findings.add("data-quality", "export", "data_quality",
                     "no data-quality evidence exported")
        findings.skip("data_quality_missing")
    else:
        findings.check(8)
        # Required data-quality evidence: maturity, overlap,
        # preprocessing and split timestamps FAIL when omitted —
        # those checks are the leakage/maturity gate itself.
        for field in ("train_rows", "test_rows", "eval_rows",
                      "missing_label_rate", "label_maturity_rate",
                      "label_delay_hours", "evaluation_age_hours",
                      "reference_positive_label_rate",
                      "current_positive_label_rate",
                      "train_test_overlap_count",
                      "duplicate_rows_across_splits",
                      "preprocessing_fit_on_full_data",
                      "training_end", "test_start"):
            if dq[field] is None:
                missing("export", field, f"data_quality.{field}",
                        severity="fail")
        for field, floor_key in (("train_rows", "min_train_rows"),
                                 ("test_rows", "min_test_rows")):
            if dq[field] == 0:
                findings.add("data-quality", "export", field,
                             f"{field} is zero; no split evidence")
            elif dq[field] is not None \
                    and dq[field] < policy[floor_key]:
                findings.add("data-quality", "export", field,
                             f"{field} {dq[field]} < {floor_key} "
                             f"{policy[floor_key]}; split too small "
                             "to prove the claim")
        eval_rows = dq["eval_rows"] if dq["eval_rows"] is not None \
            else eval_total
        if eval_rows < policy["min_eval_rows"]:
            findings.add("data-quality", "export", "eval_rows",
                         f"eval rows {eval_rows} < "
                         f"{policy['min_eval_rows']}")
        if dq["eval_rows"] is not None and confusion \
                and dq["eval_rows"] != eval_total:
            findings.add("data-quality", "export", "eval_rows",
                         f"eval_rows {dq['eval_rows']} != confusion "
                         f"total {eval_total}")
        if dq["missing_label_rate"] is not None and \
                dq["missing_label_rate"] > policy["max_missing_label_rate"]:
            findings.add("data-quality", "export", "missing_label_rate",
                         f"missing label rate {dq['missing_label_rate']} "
                         f"> {policy['max_missing_label_rate']}")
        if dq["label_maturity_rate"] is not None and \
                dq["label_maturity_rate"] < policy["min_label_maturity_rate"]:
            findings.add("immature-labels", "export", "label_maturity",
                         f"label maturity {dq['label_maturity_rate']} < "
                         f"{policy['min_label_maturity_rate']}; performance "
                         "claims are premature")
        if dq["label_delay_hours"] is not None \
                and dq["evaluation_age_hours"] is not None \
                and dq["evaluation_age_hours"] < dq["label_delay_hours"]:
            findings.add("immature-labels", "export", "label_delay",
                         "evaluation window is younger than the label "
                         "delay; labels cannot be mature")
        if dq["reference_positive_label_rate"] is not None \
                and dq["current_positive_label_rate"] is not None:
            shift = abs(dq["current_positive_label_rate"]
                        - dq["reference_positive_label_rate"])
            if shift > policy["max_class_balance_shift"]:
                findings.add("class-balance-shift", "export",
                             "class_balance",
                             f"positive label rate shift {_round(shift)} "
                             f"> {policy['max_class_balance_shift']}",
                             severity="fail" if shift
                             > 2 * policy["max_class_balance_shift"]
                             else "warn")
        if dq["train_test_overlap_count"]:
            findings.add("train-test-overlap", "export", "overlap",
                         f"{dq['train_test_overlap_count']} rows overlap "
                         "train/test")
        if dq["duplicate_rows_across_splits"]:
            findings.add("train-test-overlap", "export", "duplicates",
                         f"{dq['duplicate_rows_across_splits']} duplicate "
                         "rows across splits")
        if dq["preprocessing_fit_on_full_data"]:
            findings.add("preprocessing-leakage", "export",
                         "preprocessing",
                         "preprocessing was fit on the full dataset")
        if dq["training_end"] and dq["test_start"] \
                and dq["training_end"] > dq["test_start"]:
            findings.add("temporal-leakage", "export", "training_window",
                         "training data extends past test start")
        for field in ("training_end", "test_start"):
            if dq[field] and dq[field] > now + future_tol:
                findings.add("temporal-leakage", "export", field,
                             f"{field} is in the future")
        if dq["training_end"] and eval_w and eval_w["start"] \
                and dq["training_end"] > eval_w["start"]:
            findings.add("temporal-leakage", "export",
                         "training_vs_evaluation",
                         "training data extends into the evaluation "
                         "window")
        if dq["test_start"] and eval_w and eval_w["start"] \
                and eval_w["start"] < dq["test_start"]:
            findings.add("cross-consistency", "export",
                         "evaluation_vs_test_start",
                         "evaluation window starts before test_start")
        if overall and overall["prevalence"] is not None \
                and dq["current_positive_label_rate"] is not None:
            consistency("export", "current_positive_label_rate",
                        "confusion prevalence vs "
                        "current_positive_label_rate",
                        abs(overall["prevalence"]
                            - dq["current_positive_label_rate"]))
        baseline_conf = perf["baseline_confusion"] if perf else None
        if baseline_conf and sum(baseline_conf.values()) \
                and dq["reference_positive_label_rate"] is not None:
            base_prev = (baseline_conf["tp"] + baseline_conf["fn"]) \
                / sum(baseline_conf.values())
            consistency("export", "reference_positive_label_rate",
                        "baseline prevalence vs "
                        "reference_positive_label_rate",
                        abs(base_prev
                            - dq["reference_positive_label_rate"]))

    # ---- Release safety ----
    model = data["model"]
    findings.check(4)
    if model is None:
        findings.add("artifact-pinning", "model", "model",
                     "no model identity exported")
    else:
        for key in ("model_id", "version", "artifact_hash",
                    "training_data_snapshot_id", "code_commit"):
            if not model[key]:
                findings.add("artifact-pinning", "model", key,
                             f"model {key} is not pinned")
        # Token pins ("x") prove nothing: hashes/snapshots need
        # >= 8 chars, commits >= 7 (short SHA), ids/versions >= 2,
        # none a single repeated character or filler word.
        for key, min_len in (("artifact_hash", 8),
                             ("training_data_snapshot_id", 8),
                             ("code_commit", 7), ("model_id", 2),
                             ("version", 2)):
            if model[key] and token_string(model[key], min_len):
                findings.add("artifact-pinning", "model", key,
                             f"model {key} is a token string "
                             f"(< {min_len} chars, repeated character, "
                             "or filler); pin a real value")
        if not model["author"]:
            missing("model", "author", "model.author")
        elif token_string(model["author"], 2):
            findings.add("missing-evidence", "model", "author",
                         "model author is a token string; "
                         "self-approval cannot be checked",
                         severity="fail", evidence={"field": "author"})
        if model["trained_at"] is None:
            missing("model", "trained_at", "model.trained_at")
        elif model["trained_at"] > now + future_tol:
            findings.add("cross-consistency", "model", "trained_at",
                         "model trained_at is in the future")
    if data["baseline_model"] is None:
        missing("model", "baseline_model", "baseline_model")
    rel = data["release"]
    if rel is None:
        findings.add("canary-evidence", "release", "release",
                     "no release evidence exported")
        findings.add("rollback-plan", "release", "release",
                     "no rollback evidence exported")
        findings.add("release-approval", "release", "release",
                     "no approval evidence exported")
        findings.add("monitoring-plan", "release", "release",
                     "no monitoring evidence exported")
        findings.skip("release_missing")
    else:
        findings.check(8)
        canary, shadow = rel["canary"], rel["shadow"]
        if canary is None and shadow is None:
            findings.add("canary-evidence", "release", "canary",
                         "no shadow or canary evidence",
                         severity="fail" if policy["require_canary"]
                         else "warn")
        if canary is not None:
            if canary["share"] is None or canary["duration_hours"] is None \
                    or not canary["row_count"]:
                findings.add("canary-evidence", "release", "canary",
                             "canary share/duration/row_count incomplete; "
                             "token canary proves nothing")
            else:
                if canary["share"] < policy["min_canary_share"] \
                        or canary["share"] > policy["max_canary_share"]:
                    findings.add("canary-evidence", "release",
                                 "canary_share",
                                 f"canary share {canary['share']} outside "
                                 f"[{policy['min_canary_share']}, "
                                 f"{policy['max_canary_share']}]")
                if canary["duration_hours"] \
                        < policy["min_canary_duration_hours"]:
                    findings.add("canary-evidence", "release",
                                 "canary_duration",
                                 f"canary duration "
                                 f"{canary['duration_hours']}h < "
                                 f"{policy['min_canary_duration_hours']}h")
                if canary["row_count"] < policy["min_canary_rows"]:
                    findings.add("canary-evidence", "release",
                                 "canary_rows",
                                 f"canary row_count "
                                 f"{canary['row_count']} < "
                                 f"min_canary_rows "
                                 f"{policy['min_canary_rows']}; token "
                                 "canary proves nothing")
            # Error/latency evidence is required as value+baseline
            # pairs: a value without its baseline (or vice versa)
            # cannot be gated and must not pass silently.
            for value_key, base_key, subject in (
                    ("error_rate", "baseline_error_rate", "canary_error"),
                    ("latency_p95_ms", "baseline_latency_p95_ms",
                     "canary_latency")):
                if canary[value_key] is None \
                        or canary[base_key] is None:
                    findings.add("canary-evidence", "release", subject,
                                 f"canary {value_key}/"
                                 f"{base_key} incomplete; both the "
                                 "value and its baseline are required")
            if canary["error_rate"] is not None \
                    and canary["baseline_error_rate"] is not None \
                    and canary["error_rate"] - canary["baseline_error_rate"] \
                    > policy["max_canary_error_delta"]:
                findings.add("canary-evidence", "release", "canary_error",
                             "canary error rate exceeds baseline beyond "
                             "tolerance")
            if canary["latency_p95_ms"] is not None \
                    and canary["baseline_latency_p95_ms"] is not None:
                if not canary["baseline_latency_p95_ms"]:
                    findings.add("canary-evidence", "release",
                                 "canary_latency",
                                 "baseline latency is zero; ratio "
                                 "undefined")
                else:
                    ratio = canary["latency_p95_ms"] \
                        / canary["baseline_latency_p95_ms"]
                    if ratio > policy["max_canary_latency_ratio"]:
                        findings.add("canary-evidence", "release",
                                     "canary_latency",
                                     f"canary latency ratio "
                                     f"{_round(ratio)} > "
                                     f"{policy['max_canary_latency_ratio']}")
            # Absolute caps, not only deltas vs baseline: a canary
            # matching a terrible baseline is still terrible.
            findings.check(3)
            if canary["error_rate"] is not None \
                    and canary["error_rate"] \
                    > policy["max_canary_error_rate"]:
                findings.add("canary-evidence", "release",
                             "canary_error_rate",
                             f"canary error_rate "
                             f"{canary['error_rate']} > "
                             f"max_canary_error_rate "
                             f"{policy['max_canary_error_rate']}")
            if canary["latency_p95_ms"] is not None \
                    and canary["latency_p95_ms"] \
                    > policy["max_canary_latency_p95_ms"]:
                findings.add("canary-evidence", "release",
                             "canary_latency_p95",
                             f"canary latency_p95_ms "
                             f"{canary['latency_p95_ms']} > "
                             f"max_canary_latency_p95_ms "
                             f"{policy['max_canary_latency_p95_ms']}")
            # Share/rows consistency with the current window:
            # row_count must approximate share*current rows within
            # canary_row_tolerance as a relative deviation
            # (1.0 = within a factor of two either way).
            if canary["share"] and canary["row_count"] \
                    and cur_w and cur_w.get("row_count"):
                expected_rows = canary["share"] * cur_w["row_count"]
                deviation = abs(canary["row_count"] - expected_rows) \
                    / expected_rows
                if deviation > policy["canary_row_tolerance"]:
                    findings.add("canary-evidence", "release",
                                 "canary_share_rows",
                                 f"canary row_count "
                                 f"{canary['row_count']} deviates "
                                 f"{_round(deviation)} from share "
                                 f"{canary['share']} x current "
                                 f"window rows {cur_w['row_count']} "
                                 f"= {_round(expected_rows)} beyond "
                                 f"canary_row_tolerance "
                                 f"{policy['canary_row_tolerance']}")
        if shadow is not None:
            # Shadow is validated whenever exported, with the same
            # minimum duration/rows as a canary.
            if not shadow["duration_hours"] or not shadow["row_count"]:
                findings.add("canary-evidence", "release", "shadow",
                             "shadow duration/row_count missing or zero")
            else:
                if shadow["duration_hours"] \
                        < policy["min_canary_duration_hours"]:
                    findings.add("canary-evidence", "release",
                                 "shadow_duration",
                                 f"shadow duration "
                                 f"{shadow['duration_hours']}h < "
                                 f"{policy['min_canary_duration_hours']}h")
                if shadow["row_count"] < policy["min_canary_rows"]:
                    findings.add("canary-evidence", "release",
                                 "shadow_rows",
                                 f"shadow row_count "
                                 f"{shadow['row_count']} < "
                                 f"min_canary_rows "
                                 f"{policy['min_canary_rows']}")
            if shadow["score_mean_delta"] is None:
                findings.add("canary-evidence", "release",
                             "shadow_delta",
                             "shadow score_mean_delta not exported; "
                             "shadow divergence unchecked")
            elif abs(shadow["score_mean_delta"]) \
                    > policy["max_score_mean_shift"]:
                findings.add("canary-evidence", "release", "shadow_delta",
                             "shadow score mean delta beyond tolerance")
        if not rel["rollback_plan_present"]:
            findings.add("rollback-plan", "release", "rollback",
                         "rollback plan not present")
        elif policy["require_rollback_tested"] \
                and not rel["rollback_tested"]:
            findings.add("rollback-plan", "release", "rollback_tested",
                         "rollback plan present but not tested")
        repro = rel["reproducibility"]
        if repro is None or not repro["seed_pinned"] \
                or not repro["environment_pinned"] \
                or repro["rerun_metric_delta"] is None:
            findings.add("reproducibility", "release", "reproducibility",
                         "seed/environment/rerun-delta evidence incomplete")
        elif repro["rerun_metric_delta"] > policy["max_metric_drop_abs"]:
            findings.add("reproducibility", "release", "rerun_delta",
                         "rerun metric delta beyond tolerance",
                         severity="fail")
        approval = rel["approval"]
        author = model["author"] if model else None
        if approval is None or not approval["approver"]:
            findings.add("release-approval", "release", "approval",
                         "no independent approver recorded")
        else:
            if author and same_person(author, approval["approver"]):
                findings.add("release-approval", "release", "approval",
                             "approver is the model author (self-approval)")
            if token_string(approval["approver"], 2):
                findings.add("release-approval", "release", "approver",
                             "approver is a token string; a named "
                             "independent approver is required")
            if approval["expires_at"] is None \
                    or approval["expires_at"] <= now:
                findings.add("release-approval", "release",
                             "approval_expiry",
                             "approval expiry missing or in the past")
            if approval["approved_at"] is None:
                findings.add("release-approval", "release",
                             "approval_time",
                             "approved_at not exported; approval "
                             "ordering/expiry cap cannot be checked")
            elif approval["approved_at"] > now + future_tol:
                findings.add("release-approval", "release",
                             "approval_time",
                             "approval timestamp is in the future")
            if approval["approved_at"] and model \
                    and model["trained_at"] \
                    and approval["approved_at"] < model["trained_at"]:
                findings.add("release-approval", "release",
                             "approval_before_training",
                             "approval predates model training; it "
                             "cannot approve this artifact")
            if approval["expires_at"] is not None:
                cap = timedelta(days=policy["approval_max_days"])
                anchor = approval["approved_at"] or now
                if approval["expires_at"] > anchor + cap \
                        or approval["expires_at"] > now + cap:
                    findings.add("release-approval", "release",
                                 "approval_expiry_cap",
                                 f"approval expiry exceeds the "
                                 f"{policy['approval_max_days']}-day "
                                 "cap from approval/as-of")
        monitoring = rel["monitoring"]
        if monitoring is None:
            findings.add("monitoring-plan", "release", "monitoring",
                         "no monitoring plan",
                         severity="fail" if policy["require_monitoring"]
                         else "warn")
        else:
            problems = []
            if not monitoring["owner"] \
                    or token_string(monitoring["owner"], 2):
                problems.append("owner")
            if not monitoring["on_call"] \
                    or token_string(monitoring["on_call"], 2):
                problems.append("on_call")
            if monitoring["drift_alert_psi_threshold"] is None:
                problems.append("drift_alert_psi_threshold")
            elif monitoring["drift_alert_psi_threshold"] \
                    > policy["psi_fail"]:
                problems.append("drift_alert_threshold_above_psi_fail")
            if not monitoring["performance_alert_configured"]:
                problems.append("performance_alert")
            if not monitoring["alert_channel_present"]:
                problems.append("alert_channel")
            if problems:
                findings.add("monitoring-plan", "release", "monitoring",
                             "monitoring incomplete: "
                             + ", ".join(problems),
                             severity="fail" if policy["require_monitoring"]
                             else "warn")
            monitored = monitoring["monitored_feature_ids"]
            if monitored is None:
                missing("release", "monitored_feature_ids",
                        "monitoring.monitored_feature_ids")
            if monitored is not None:
                known = {f["feature_id"] for f in data["features"]}
                for fid in monitored:
                    findings.check()
                    if fid not in known:
                        findings.add("dangling-reference", "feature", fid,
                                     "monitored feature is not exported")
                if data["features"] and len(set(monitored) & known) \
                        < len(known):
                    findings.add("monitoring-plan", "release",
                                 "monitored_coverage",
                                 f"only {len(set(monitored) & known)}/"
                                 f"{len(known)} features monitored")

    # ---- Declared summary integrity ----
    declared = data["declared_summary"]
    if declared is None:
        missing("export", "declared_summary", "declared_summary")
        findings.skip("declared_summary_missing")
    else:
        for field, value in declared.items():
            if value is None:
                missing("export", f"declared_summary.{field}",
                        f"declared_summary.{field}")
        recomputed = {
            "feature_count": len(data["features"]),
            "drifted_feature_count": drifted,
            "worst_psi": worst_psi,
            "segment_count": len(segment_metrics),
            "current_positive_rate": score["current_positive_rate"]
            if score else None,
            "ece": _round(calibration["ece"]) if calibration else None,
        }
        if overall:
            for metric in ("accuracy", "precision", "recall", "f1"):
                recomputed[metric] = _round(overall[metric]) \
                    if overall[metric] is not None else None
        for key, value in declared.items():
            if value is None:
                continue
            findings.check()
            actual = recomputed.get(key)
            if actual is None or abs(value - actual) > tol:
                findings.add("declared-summary-mismatch", "export", key,
                             f"declared {key}={value} != recomputed "
                             f"{actual}")

    apply_waivers(findings, policy, now.date())
    failures = sum(1 for f in findings.items
                   if f["severity"] == "fail" and not f["waived"])
    warnings = sum(1 for f in findings.items
                   if f["severity"] == "warn" and not f["waived"])
    waived = sum(1 for f in findings.items if f["waived"])
    if failures:
        verdict = "FAIL"
    elif waived:
        verdict = "PASS_WITH_WAIVERS"
    elif warnings:
        verdict = "PASS_WITH_WARNINGS"
    else:
        verdict = "PASS"
    report = {
        "tool": "ml-model-drift-release-guard", "version": VERSION,
        "verdict": verdict, "as_of": fmt_ts(now),
        "generated_at": fmt_ts(generated),
        "environment": data["environment"],
        "policy_source": policy_source,
        "fingerprint": fingerprint(raw_export, policy, attempted),
        "summary": {
            "checks_run": findings.checks_run,
            "skipped_checks": findings.skipped,
            "failures": failures, "warnings": warnings, "waived": waived,
            "features": len(data["features"]),
            "drifted_features": drifted, "worst_psi": worst_psi,
            "segments": len(segment_metrics),
            "evaluation_rows": eval_total,
        },
        "metrics": {
            "features": feature_metrics,
            "score": score_metrics,
            "performance": {k: _round(v) for k, v in overall.items()}
            if overall else None,
            "segments": segment_metrics,
            "calibration": {k: _round(v) for k, v in calibration.items()}
            if calibration else None,
        },
        "findings": findings.items,
        "remediation": remediation_plan(findings.items),
        "_identifiers": collect_identifiers(data, policy, findings.items),
    }
    return report


def apply_waivers(findings, policy, as_of):
    used = set()
    for waiver in policy.get("waivers") or []:
        problems = []
        if not isinstance(waiver, dict):
            problems.append("waiver must be an object")
            waiver = {}
        unknown = sorted(set(waiver) - WAIVER_FIELDS)
        if unknown:
            problems.append(f"unknown waiver fields {unknown}")
        rule, stype = waiver.get("rule"), waiver.get("subject_type")
        sid, reason = waiver.get("subject_id"), waiver.get("reason")
        requested, approved = waiver.get("requested_by"), \
            waiver.get("approved_by")
        expires_raw = waiver.get("expires_on")
        if rule not in RULES:
            problems.append(f"unknown rule {rule!r}")
        elif rule in INTEGRITY_RULES:
            problems.append(f"rule {rule} is an integrity finding and "
                            "can never be waived")
        if stype not in SUBJECT_TYPES:
            problems.append("subject_type must be one of "
                            f"{sorted(SUBJECT_TYPES)}")
        if not isinstance(sid, str) or not sid:
            problems.append("subject_id must be a non-empty string")
        if not substantive_reason(reason):
            problems.append("reason must be substantive (>= 12 characters, "
                            ">= 3 distinct words, >= 2 words of >= 4 "
                            "characters, >= 8 distinct alphanumeric "
                            "characters; filler fails)")
        if not isinstance(requested, str) or not requested.strip() \
                or not isinstance(approved, str) or not approved.strip():
            problems.append("requested_by and approved_by are required")
        elif same_person(requested, approved):
            problems.append("approved_by must differ from requested_by")
        expires = None
        if isinstance(expires_raw, str) \
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", expires_raw):
            try:
                expires = date.fromisoformat(expires_raw)
            except ValueError:
                expires = None
        if expires is None:
            problems.append("expires_on must be a strict YYYY-MM-DD date")
        elif expires <= as_of:
            problems.append(f"waiver expired on {expires_raw}")
        elif expires > as_of + timedelta(days=policy["waiver_max_days"]):
            problems.append(f"expires_on {expires_raw} exceeds the "
                            f"{policy['waiver_max_days']}-day waiver cap")
        label = f"{rule}:{stype}:{sid}"
        if problems:
            findings.add("waiver-invalid", "export", label,
                         "invalid waiver: " + "; ".join(problems),
                         evidence={
                             "rule": rule if isinstance(rule, str) else None,
                             "unknown_fields": unknown,
                             "subject_id": sid if isinstance(sid, str)
                             else None})
            continue
        matched = None
        for i, finding in enumerate(findings.items):
            if i in used or finding["waived"]:
                continue
            if finding["rule"] == rule \
                    and finding["subject_type"] == stype \
                    and finding["subject_id"] == sid:
                matched = i
                break
        if matched is None:
            findings.add("waiver-unused", "export", label,
                         f"waiver for {rule} on {stype} {sid} matches "
                         "no finding")
        else:
            used.add(matched)
            findings.items[matched]["waived"] = True
            findings.items[matched]["waiver"] = {
                "reason": reason, "requested_by": requested,
                "approved_by": approved, "expires_on": expires_raw}


def remediation_plan(items):
    priority = {rule: i for i, rule in enumerate(RULES)}
    grouped = {}
    for f in items:
        if not f["waived"]:
            grouped.setdefault((f["severity"], f["rule"]), []).append(f)
    plan = []
    for (severity, rule), group in sorted(
            grouped.items(),
            key=lambda kv: (0 if kv[0][0] == "fail" else 1,
                            priority.get(kv[0][1], 999), kv[0][1])):
        plan.append({"severity": severity, "rule": rule,
                     "count": len(group),
                     "subjects": [f"{f['subject_type']}:{f['subject_id']}"
                                  for f in group[:5]],
                     "action": RULES[rule][3]})
    return plan


# --------------------------------------------------------------------------
# Fingerprint (canonical; order-insensitive where order is not semantic)
# --------------------------------------------------------------------------
def _canonical(value, key=None):
    if isinstance(value, dict):
        return {k: _canonical(v, k) for k, v in sorted(value.items())}
    if isinstance(value, list):
        items = [_canonical(v) for v in value]
        if key in ("waivers", "calibration_bins", "categories"):
            return sorted(items, key=lambda v: json.dumps(
                v, sort_keys=True, ensure_ascii=False, default=str))
        if items and all(isinstance(v, dict) for v in items):
            for id_key in ("feature_id", "segment_id", "category",
                           "model_id"):
                if all(id_key in v for v in items):
                    return sorted(items, key=lambda v: str(v[id_key]))
        return items  # bin counts / samples / edges: order is semantic
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and abs(value) > MAX_ABS_INT:
        return {"__huge_int__": [1 if value > 0 else -1,
                                 value.bit_length()]}
    if isinstance(value, float):
        if not math.isfinite(value):
            return {"__non_finite__": str(value)}
        if value == int(value) and abs(value) < 1e15:
            return int(value)
    return value


def fingerprint(raw_export, effective_policy, attempted_policy):
    export_part = {k: v for k, v in raw_export.items()
                   if k not in ("generated_at", "policy")} \
        if isinstance(raw_export, dict) else raw_export
    payload = {"export": _canonical(export_part),
               "effective_policy": _canonical(dict(effective_policy)),
               "attempted_policy": _canonical(dict(attempted_policy))}
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8", "surrogatepass")).hexdigest()


# --------------------------------------------------------------------------
# Masking (shareable report): structural, values only -- dict keys are
# never rewritten, so an id equal to a structural key cannot corrupt
# the report shape. Longest-token-first single pass per string.
# --------------------------------------------------------------------------
STRUCTURAL_VALUES = {"PASS", "FAIL", "PASS_WITH_WARNINGS",
                     "PASS_WITH_WAIVERS", "fail", "warn", "text", "json",
                     "md", "numeric", "categorical"} | set(RULES) \
    | SUBJECT_TYPES


def collect_identifiers(data, policy, findings_items=None):
    ids = {"model": set(), "feature": set(), "segment": set(),
           "person": set(), "other": set()}
    for model in (data.get("model"), data.get("baseline_model")):
        if model:
            for key in ("model_id", "version", "artifact_hash",
                        "training_data_snapshot_id", "code_commit"):
                if model.get(key):
                    ids["model"].add(model[key])
            if model.get("author"):
                ids["person"].add(model["author"])
    if data.get("environment"):
        ids["other"].add(data["environment"])
    for feat in data.get("features") or []:
        if feat.get("feature_id"):
            ids["feature"].add(feat["feature_id"])
        for cat in feat.get("categories") or []:
            if cat.get("category"):
                ids["other"].add(cat["category"])
    perf = data.get("performance") or {}
    for seg in perf.get("segments") or []:
        if seg.get("segment_id"):
            ids["segment"].add(seg["segment_id"])
    skew = data.get("skew") or {}
    for key in ("training_schema_hash", "serving_schema_hash"):
        if skew.get(key):
            ids["other"].add(skew[key])
    rel = data.get("release") or {}
    approval = rel.get("approval") or {}
    if approval.get("approver"):
        ids["person"].add(approval["approver"])
    monitoring = rel.get("monitoring") or {}
    for key in ("owner", "on_call"):
        if monitoring.get(key):
            ids["person"].add(monitoring[key])
    for fid in monitoring.get("monitored_feature_ids") or []:
        ids["feature"].add(fid)
    for waiver in policy.get("waivers") or []:
        if isinstance(waiver, dict):
            for key in ("requested_by", "approved_by", "reason",
                        "subject_id"):
                if isinstance(waiver.get(key), str) and waiver[key]:
                    ids["person" if key.endswith("_by") else "other"].add(
                        waiver[key])
    for finding in findings_items or []:
        evidence = finding.get("evidence") or {}
        for name in evidence.get("unknown_fields") or []:
            if isinstance(name, str):
                ids["other"].add(name)
        # Invalid-waiver rule names / subjects are exporter free-form.
        if finding["rule"] == "waiver-invalid":
            if isinstance(evidence.get("rule"), str):
                ids["other"].add(evidence["rule"])
            if isinstance(evidence.get("subject_id"), str):
                ids["other"].add(evidence["subject_id"])
    return ids


def mask_report(report):
    identifiers = report.pop("_identifiers", {})
    # Typed labels cover EVERY identifier, including ones equal to
    # structural values (a feature literally named "PASS" or
    # "feature-drift"): typed id fields are pseudonymized by
    # position, never by value matching. Free-text scrubbing still
    # skips structural values so verdict/rule text survives.
    typed_labels = {}
    labels = {}
    for kind in ("model", "feature", "segment", "person", "other"):
        for i, token in enumerate(sorted(identifiers.get(kind) or []), 1):
            label = f"{kind}-{i}" if kind != "other" \
                else "<redacted-value>"
            typed_labels[(kind, token)] = label
            if token in STRUCTURAL_VALUES or token in KNOWN_FIELD_NAMES:
                continue
            labels[token] = label
            escaped = repr(token)[1:-1]
            if escaped != token:
                labels[escaped] = label
    tokens = sorted(labels, key=len, reverse=True)
    # Word-boundary aware: a feature named "channel" must not corrupt
    # "alert_channel", nor "store" corrupt "Restore".
    pattern = re.compile(
        "|".join(r"(?<![A-Za-z0-9_])" + re.escape(t)
                 + r"(?![A-Za-z0-9_])" for t in tokens)) if tokens else None
    # Quoted structural-valued identifiers in messages, e.g.
    # duplicate feature_id 'PASS' — the quotes mark it as an id.
    quoted = {}
    for (kind, token), label in typed_labels.items():
        if token in STRUCTURAL_VALUES or token in KNOWN_FIELD_NAMES:
            quoted[token] = label
            quoted[repr(token)[1:-1]] = label
    quoted_pattern = re.compile(
        "'(" + "|".join(re.escape(t) for t in
                        sorted(quoted, key=len, reverse=True)) + ")'"
    ) if quoted else None

    typed_keys = {"feature_id": "feature", "segment_id": "segment",
                  "model_id": "model", "category": "other"}
    subject_kinds = {"feature": "feature", "segment": "segment",
                     "model": "model"}

    def typed_label(kind, value):
        if not isinstance(value, str):
            return value
        if (kind, value) in typed_labels:
            return typed_labels[(kind, value)]
        # Segment-floor subjects carry ":metric"; waiver subjects and
        # monitored ids may not be in the identifier sets.
        if ":" in value:
            head, _, tail = value.partition(":")
            if (kind, head) in typed_labels:
                return f"{typed_labels[(kind, head)]}:{tail}"
        for other_kind in ("feature", "segment", "model", "person",
                           "other"):
            if (other_kind, value) in typed_labels:
                return typed_labels[(other_kind, value)]
        return value

    def scrub(value, key=None):
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if k in typed_keys and isinstance(v, str):
                    out[k] = typed_label(typed_keys[k], v)
                elif k == "subject_id" and isinstance(v, str):
                    kind = subject_kinds.get(value.get("subject_type"),
                                             "other")
                    label = typed_label(kind, v)
                    # A subject id that is an identifier (incl.
                    # structural-valued) is always pseudonymized;
                    # plain metric/policy subjects stay readable.
                    out[k] = label if label != v else v
                elif k == "monitored_feature_ids" and isinstance(v, list):
                    out[k] = [typed_label("feature", item)
                              if isinstance(item, str) else item
                              for item in v]
                elif k == "subjects" and isinstance(v, list):
                    cleaned = []
                    for item in v:
                        if isinstance(item, str) and ":" in item:
                            stype, _, sid = item.partition(":")
                            kind = subject_kinds.get(stype, "other")
                            cleaned.append(
                                f"{stype}:{typed_label(kind, sid)}")
                        else:
                            cleaned.append(scrub(item))
                    out[k] = cleaned
                else:
                    out[k] = scrub(v, k)
            return out
        if isinstance(value, list):
            return [scrub(v, key) for v in value]
        if isinstance(value, str):
            if value in STRUCTURAL_VALUES:
                return value
            if quoted_pattern is not None:
                value = quoted_pattern.sub(
                    lambda m: "'" + quoted[m.group(1)] + "'", value)
            if pattern is not None:
                value = pattern.sub(lambda m: labels[m.group(0)], value)
            return value
        return value

    masked = scrub(report)
    masked["fingerprint"] = "masked"
    return masked


# --------------------------------------------------------------------------
# Input loading (hostile-input safe)
# --------------------------------------------------------------------------
def _reject_constant(name):
    raise InputError(f"non-finite number {name} is not allowed in JSON input")


def _check_finite_and_depth(value, depth=0):
    if depth > MAX_DEPTH:
        raise InputError(f"JSON nesting exceeds {MAX_DEPTH} levels")
    if isinstance(value, float) and not math.isfinite(value):
        raise InputError("non-finite numbers are not allowed in JSON input")
    if isinstance(value, int) and not isinstance(value, bool) \
            and abs(value) > MAX_ABS_INT:
        raise InputError(
            f"integer magnitude exceeds the {MAX_ABS_INT} plausibility cap")
    if isinstance(value, str):
        if any(0xD800 <= ord(c) <= 0xDFFF for c in value):
            raise InputError("lone surrogates are not allowed in JSON input")
    elif isinstance(value, dict):
        for k, v in value.items():
            _check_finite_and_depth(k, depth + 1)
            _check_finite_and_depth(v, depth + 1)
    elif isinstance(value, list):
        for v in value:
            _check_finite_and_depth(v, depth + 1)


def load_json_file(path, label, redact_keys=False):
    try:
        raw_bytes = Path(path).read_bytes()
    except OSError as exc:
        raise InputError(f"cannot read {label} file: {exc.strerror or exc}")
    if len(raw_bytes) > MAX_FILE_BYTES:
        raise InputError(f"{label} file exceeds the 5 MB cap")
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InputError(f"{label} file is not valid UTF-8")

    def no_duplicates(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                shown = "<redacted-value>" if redact_keys else repr(k)
                raise InputError(f"duplicate JSON key {shown} in {label} file")
            obj[k] = v
        return obj

    def parse_int(text_int):
        digits = text_int.lstrip("-").lstrip("0") or "0"
        if len(digits) > MAX_INT_DIGITS:
            raise InputError(
                f"integer with {len(digits)} digits in {label} file "
                f"exceeds the {MAX_INT_DIGITS}-digit plausibility cap")
        return int(text_int)

    try:
        value = json.loads(text, object_pairs_hook=no_duplicates,
                           parse_constant=_reject_constant,
                           parse_int=parse_int)
    except InputError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise InputError(f"{label} file is not valid JSON: {exc}")
    _check_finite_and_depth(value)
    return value


# --------------------------------------------------------------------------
# Rendering + CLI
# --------------------------------------------------------------------------
def render_text(report):
    s, m = report["summary"], report["metrics"]
    lines = [
        f"ML Model Drift & Release Guard — {report['verdict']}",
        f"as-of: {report['as_of']} · generated_at: {report['generated_at']}"
        f" · environment: {report['environment']}"
        f" · policy source: {report['policy_source']}"
        f" · fingerprint: {report['fingerprint']}",
        f"checks run: {s['checks_run']} · skipped: "
        f"{sum(s['skipped_checks'].values())} {s['skipped_checks'] or ''}",
        f"failures: {s['failures']} · warnings: {s['warnings']}"
        f" · waived: {s['waived']} · features: {s['features']}"
        f" ({s['drifted_features']} drifted, worst PSI {s['worst_psi']})"
        f" · segments: {s['segments']}"
        f" · evaluation rows: {s['evaluation_rows']}",
        "",
        "Feature drift (PSI / KS / TVD / JSD)",
    ]
    for feat in m["features"]:
        lines.append(f"- {feat['feature_id']} ({feat['type']}): "
                     f"PSI {feat['psi']} · KS {feat['ks']}"
                     f" · TVD {feat['tvd']} · JSD {feat['jsd']}"
                     f"{' · DRIFTED' if feat['drifted'] else ''}")
    lines += ["", f"Score drift: PSI {m['score']['psi']} · "
                  f"KS {m['score']['ks']} · mean shift "
                  f"{m['score']['mean_shift']} · positive-rate shift "
                  f"{m['score']['positive_rate_shift']}"]
    if m["performance"]:
        p = m["performance"]
        lines.append(f"Performance: accuracy {p['accuracy']} · precision "
                     f"{p['precision']} · recall {p['recall']} · F1 {p['f1']}"
                     f" · FPR {p['fpr']} · FNR {p['fnr']} "
                     f"(n={p['total']})")
    for seg in m["segments"]:
        lines.append(f"- segment {seg.get('segment_id')}: rows "
                     f"{seg.get('rows')} · recall {seg.get('recall')}"
                     f" · precision {seg.get('precision')}"
                     f" · F1 {seg.get('f1')}")
    if m["calibration"]:
        c = m["calibration"]
        lines.append(f"Calibration: ECE {c['ece']} · MCE {c['mce']}"
                     f" · Brier {c['brier']} (n={c['total']})")
    lines += ["", "Findings"]
    if report["findings"]:
        for f in report["findings"]:
            lines.append(f"- [{f['severity']}"
                         f"{' waived' if f['waived'] else ''}] {f['rule']} "
                         f"{f['subject_type']}:{f['subject_id']} — "
                         f"{f['message']}")
    else:
        lines.append("- none")
    lines += ["", "Remediation plan (failures first)"]
    if report["remediation"]:
        for item in report["remediation"]:
            lines.append(f"- [{item['severity']}] {item['rule']} "
                         f"x{item['count']} "
                         f"({', '.join(item['subjects'])}): {item['action']}")
    else:
        lines.append("- Nothing to remediate.")
    return "\n".join(lines) + "\n"


def render_md(report):
    text = render_text(report)
    head, _, rest = text.partition("\n")
    return f"# {head}\n\n```text\n{rest}```\n"


def build_parser():
    parser = argparse.ArgumentParser(
        prog="ml_drift_guard.py",
        description="Offline ML model drift & release gate over a "
                    "JSON export.")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="gate an export")
    check.add_argument("export")
    check.add_argument("--policy")
    check.add_argument("--now",
                       help="ISO-8601 with UTC offset (default: now)")
    check.add_argument("--format", choices=("text", "json", "md"),
                       default="text")
    check.add_argument("--masked", action="store_true",
                       help="pseudonymize identifiers for sharing")
    fp = sub.add_parser("fingerprint", help="print the canonical fingerprint")
    fp.add_argument("export")
    fp.add_argument("--policy")
    fp.add_argument("--masked", action="store_true")
    ex = sub.add_parser("explain", help="explain a rule")
    ex.add_argument("rule")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "explain":
            rule = args.rule.strip().lower()
            if rule not in RULES:
                print(f"error: unknown rule {args.rule!r}; known rules: "
                      + ", ".join(sorted(RULES)), file=sys.stderr)
                return 2
            severity, integrity, title, action = RULES[rule]
            print(f"{rule}: {title}")
            print(f"default severity: {severity} · integrity "
                  f"(unwaivable): {'yes' if integrity else 'no'}")
            print(f"remediation: {action}")
            return 0
        raw_export = load_json_file(args.export, "export",
                                    redact_keys=args.masked)
        if not isinstance(raw_export, dict):
            raise InputError("export top level must be a JSON object")
        policy_raw = load_json_file(args.policy, "policy",
                                    redact_keys=args.masked) \
            if args.policy else None
        if policy_raw is not None and not isinstance(policy_raw, dict):
            raise InputError("policy file must contain a JSON object")
        if args.command == "fingerprint":
            findings = Findings()
            data = normalize_export(raw_export, findings)
            embedded = data["embedded_policy"] \
                if isinstance(data["embedded_policy"], dict) else None
            policy, attempted, _ = resolve_policy(
                embedded, policy_raw, findings,
                redact_unknown=args.masked)
            print("masked" if args.masked
                  else fingerprint(raw_export, policy, attempted))
            return 0
        now = datetime.now(timezone.utc)
        if args.now:
            now = parse_timestamp(args.now)
            if now is None:
                raise InputError("--now must be ISO-8601 with a UTC offset")
        report = evaluate(raw_export, policy_file_raw=policy_raw, now=now,
                          redact_unknown_policy_fields=args.masked)
        if args.masked:
            report = mask_report(report)
        else:
            report.pop("_identifiers", None)
        if args.format == "json":
            print(json.dumps(report, indent=2, ensure_ascii=False))
        elif args.format == "md":
            print(render_md(report), end="")
        else:
            print(render_text(report), end="")
        return 0 if report["verdict"] == "PASS" else 1
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 2


if __name__ == "__main__":
    sys.exit(main())
