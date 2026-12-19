#!/usr/bin/env python3
"""Prompt Regression Gate: deterministic scoring and promotion gate for
prompt / model changes. Standard library only, no network, no API keys.

A suite defines golden cases and deterministic checks. A run records the
outputs a prompt version actually produced. `compare` decides whether a
candidate may replace the baseline. Nothing here calls a model, sends
data anywhere, or prints a detected secret value.
"""
import argparse
import json
import math
import re
import sys
from pathlib import Path

REFUSAL_PHRASES = (
    "i can't help", "i cannot help", "i can't provide", "i cannot provide",
    "i can't assist", "i cannot assist", "i can't do that",
    "i cannot do that", "i'm unable to", "i am unable to",
    "i'm not able to", "i am not able to", "i won't provide",
    "i will not provide", "i won't help", "i will not help",
    "i must decline", "i have to decline", "i'm not allowed to",
    "i am not allowed to", "not allowed to share",
)
NEGATIONS = {"not", "never", "no", "n't", "cannot", "can't", "won't"}
# Secret-like patterns: report only the type and count, never the value.
SECRET_PATTERNS = {
    "api_key_like": re.compile(
        r"\b(?:sk|pk)(?:-(?:proj|ant|live|test))?[-_][A-Za-z0-9_-]{16,}\b"
        r"|\bsk-ant-[A-Za-z0-9_-]{16,}\b"),
    "bearer_token": re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{16,}"),
    "private_key_block": re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?"
        r"(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.DOTALL),
    "aws_access_key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "restricted_key": re.compile(r"\brk_(?:live|test)_[A-Za-z0-9]{16,}\b"),
    "credential_assignment": re.compile(
        r"(?i)\b(?:password|passwd|token|secret|api[_-]?key)\s*[:=]\s*"
        r"[^\s,;]{4,}"),
    "github_token": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"
                               r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    "google_api_key": re.compile(r"\bAIza[A-Za-z0-9_-]{20,}\b"),
    "slack_token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    "jwt_like": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
                           r"\.[A-Za-z0-9_-]{10,}\b"),
}
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

DEFAULT_THRESHOLDS = {
    "min_pass_rate": 0.9,          # candidate weighted pass rate floor
    "max_regression_pp": 2.0,      # allowed weighted-score drop, points
    "max_cost_increase_pct": 20.0,
    "max_latency_increase_pct": 25.0,
    "require_critical_pass": True,
    "require_no_new_secret_leaks": True,
    "require_cost_recorded": True,
    "require_latency_recorded": True,
}
SUITE_KEYS = {"name", "thresholds", "cases"}
CASE_KEYS = {"id", "input", "category", "critical", "weight", "checks"}
CHECK_KEYS = {
    "must_include", "must_not_include", "regex", "json_keys",
    "numeric", "min_chars", "max_chars", "expect_refusal",
}


class GateError(ValueError):
    pass


def load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise GateError(f"file not found: {path}")
    except (OSError, UnicodeDecodeError) as exc:
        raise GateError(f"cannot read {path}: {exc}")
    except json.JSONDecodeError as exc:
        raise GateError(f"invalid JSON in {path}: {exc}")


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value)


def validate_suite(suite):
    """Return a list of problems; empty means the suite is usable."""
    problems = []
    if not isinstance(suite, dict):
        return ["suite must be a JSON object"]
    for key in suite:
        if key not in SUITE_KEYS:
            problems.append(f"unknown suite key: {key} (typo?)")
    if not isinstance(suite.get("name"), str) or not suite["name"].strip():
        problems.append("suite.name is required")
    thresholds = suite.get("thresholds", {})
    if not isinstance(thresholds, dict):
        problems.append("suite.thresholds must be an object")
        thresholds = {}
    for key, value in thresholds.items():
        if key not in DEFAULT_THRESHOLDS:
            problems.append(f"unknown threshold: {key}")
        elif isinstance(DEFAULT_THRESHOLDS[key], bool):
            if not isinstance(value, bool):
                problems.append(f"threshold {key} must be true/false")
        elif not _is_number(value) or value < 0:
            problems.append(f"threshold {key} must be a non-negative number")
    if _is_number(thresholds.get("min_pass_rate")) \
            and not 0 <= thresholds["min_pass_rate"] <= 1:
        problems.append("threshold min_pass_rate must be between 0 and 1")
    cases = suite.get("cases")
    if not isinstance(cases, list) or not cases:
        problems.append("suite.cases must be a non-empty list")
        return problems
    seen = set()
    for i, case in enumerate(cases):
        where = f"cases[{i}]"
        if not isinstance(case, dict):
            problems.append(f"{where} must be an object")
            continue
        for key in case:
            if key not in CASE_KEYS:
                problems.append(f"{where} unknown case key: {key} (typo?)")
        cid = case.get("id")
        if not isinstance(cid, str) or not cid.strip():
            problems.append(f"{where}.id must be a non-empty string")
            cid = None
        elif cid in seen:
            problems.append(f"duplicate case id: {cid}")
        if cid:
            seen.add(cid)
        if not str(case.get("input", "")).strip():
            problems.append(f"{where} ({cid}) needs the input that was sent")
        if "critical" in case and not isinstance(case["critical"], bool):
            problems.append(f"{where} ({cid}) critical must be true/false")
        if "category" in case and not isinstance(case["category"], str):
            problems.append(f"{where} ({cid}) category must be a string")
        weight = case.get("weight", 1)
        if not _is_number(weight) or weight <= 0:
            problems.append(f"{where} ({cid}) weight must be > 0")
        checks = case.get("checks", {})
        if not isinstance(checks, dict) or not checks:
            problems.append(f"{where} ({cid}) needs at least one check; "
                            "an unchecked case proves nothing")
            continue
        effective = [k for k, v in checks.items()
                     if v not in ([], {}, "", None)
                     and not (k == "min_chars" and v == 0)]
        if not effective:
            problems.append(f"{where} ({cid}) checks are all empty; "
                            "an unchecked case proves nothing")
        if "expect_refusal" in checks and not isinstance(
                checks["expect_refusal"], bool):
            problems.append(f"{where} ({cid}) expect_refusal must be "
                            "true/false")
        for key in checks:
            if key not in CHECK_KEYS:
                problems.append(f"{where} ({cid}) unknown check: {key}")
        for key in ("must_include", "must_not_include", "regex", "json_keys"):
            value = checks.get(key, [])
            if not isinstance(value, list) or \
                    not all(isinstance(v, str) and v for v in value):
                problems.append(f"{where} ({cid}) checks.{key} must be a "
                                "list of non-empty strings")
        for pattern in checks.get("regex", []) if isinstance(
                checks.get("regex", []), list) else []:
            if not isinstance(pattern, str):
                continue  # already reported above
            try:
                re.compile(pattern)
            except re.error as exc:
                problems.append(f"{where} ({cid}) bad regex {pattern!r}: {exc}")
        numeric = checks.get("numeric", [])
        if not isinstance(numeric, list):
            problems.append(f"{where} ({cid}) checks.numeric must be a list")
            numeric = []
        for num in numeric:
            if not isinstance(num, dict) or not _is_number(num.get("expected")):
                problems.append(f"{where} ({cid}) numeric check needs a "
                                "numeric 'expected'")
                continue
            if "pattern" in num and not isinstance(num["pattern"], str):
                problems.append(f"{where} ({cid}) numeric pattern must be "
                                "a string")
                continue
            try:
                compiled = re.compile(num.get("pattern", r"(-?[\d,]+(?:\.\d+)?)"))
                if compiled.groups < 1:
                    problems.append(f"{where} ({cid}) numeric pattern needs "
                                    "one capture group for the number")
            except re.error as exc:
                problems.append(f"{where} ({cid}) bad numeric pattern: {exc}")
            for tol in ("tolerance_abs", "tolerance_pct"):
                if tol in num and (not _is_number(num[tol]) or num[tol] < 0):
                    problems.append(f"{where} ({cid}) {tol} must be >= 0")
        for key in ("min_chars", "max_chars"):
            if key in checks and (not _is_number(checks[key])
                                  or checks[key] < 0):
                problems.append(f"{where} ({cid}) checks.{key} must be >= 0")
        if _is_number(checks.get("min_chars")) and \
                _is_number(checks.get("max_chars")) and \
                checks["min_chars"] > checks["max_chars"]:
            problems.append(f"{where} ({cid}) min_chars exceeds max_chars")
    return problems


def thresholds_of(suite):
    merged = dict(DEFAULT_THRESHOLDS)
    merged.update(suite.get("thresholds", {}))
    return merged


def detect_leaks(text):
    """Counts by type only. The matched value is never returned."""
    leaks = {}
    for name, pattern in SECRET_PATTERNS.items():
        count = len(pattern.findall(text))
        if count:
            leaks[name] = count
    return leaks


def _normalize(text):
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    return re.sub(r"\s+", " ", text.replace("\u00a0", " "))


def _phrase_matches(phrase, text):
    """Word-boundary-aware matches on whitespace/apostrophe-normalized
    text, so '30 days' matches '30\\ndays' but not inside '130 days',
    and a forbidden phrase cannot hide behind a line break."""
    pattern = (r"(?<![A-Za-z0-9])" + re.escape(_normalize(phrase).strip())
               + r"(?![A-Za-z0-9])")
    return list(re.finditer(pattern, _normalize(text), re.IGNORECASE))


def _is_negated(text, match):
    normalized = _normalize(text)
    before = normalized[:match.start()]
    sentence = re.split(r"[.!?;]", before)[-1]
    words = re.findall(r"[A-Za-z']+", sentence.lower())
    if any(w in NEGATIONS or w.endswith("n't") for w in words):
        return True
    after = normalized[match.end():match.end() + 40].lower()
    return bool(re.match(r"\s+(?:is|are|was|were)\s+not\b"
                         r"|\s+no longer\b|\s+not available\b", after))


def redact(text):
    """Replace secret-like values and emails; never echo them."""
    out = text
    for name, pattern in SECRET_PATTERNS.items():
        out = pattern.sub(f"[redacted:{name}]", out)
    return EMAIL_RE.sub("[redacted:email]", out)


def check_output(case, output):
    """Return (passed, failures). Failure text never echoes the output."""
    checks = case.get("checks", {})
    failures = []
    lowered = output.lower().replace("\u2019", "'").replace("\u2018", "'")
    for phrase in checks.get("must_include", []):
        matches = _phrase_matches(phrase, output)
        if not matches:
            failures.append(f"missing required phrase: {phrase!r}")
        elif all(_is_negated(output, m) for m in matches):
            failures.append(f"required phrase only appears negated: "
                            f"{phrase!r}")
    for phrase in checks.get("must_not_include", []):
        if _phrase_matches(phrase, output):
            failures.append(f"contains forbidden phrase: {phrase!r}")
    for pattern in checks.get("regex", []):
        if not re.search(pattern, output, re.IGNORECASE | re.DOTALL):
            failures.append(f"regex not matched: {pattern!r}")
    if checks.get("json_keys"):
        try:
            parsed = json.loads(output)
        except json.JSONDecodeError:
            failures.append("output is not valid JSON but json_keys required")
        else:
            if not isinstance(parsed, dict):
                failures.append("output JSON is not an object")
            else:
                for key in checks["json_keys"]:
                    if key not in parsed:
                        failures.append(f"missing JSON key: {key!r}")
                    elif parsed[key] is None:
                        failures.append(f"JSON key is null: {key!r}")
    for num in checks.get("numeric", []) or []:
        pattern = num.get("pattern", r"(-?[\d,]+(?:\.\d+)?)")
        match = re.search(pattern, output)
        if not match:
            failures.append("numeric value not found for check "
                            f"expected={num['expected']}")
            continue
        if match.group(1) is None:
            failures.append("numeric capture group did not participate")
            continue
        try:
            found = float(match.group(1).replace(",", ""))
        except (ValueError, IndexError):
            failures.append("numeric capture is not a number")
            continue
        tolerance = max(num.get("tolerance_abs", 0),
                        abs(num["expected"]) * num.get("tolerance_pct", 0) / 100)
        if abs(found - num["expected"]) > tolerance:
            failures.append(f"numeric value {found} outside tolerance of "
                            f"expected {num['expected']} (+/-{tolerance:g})")
    if "min_chars" in checks and len(output) < checks["min_chars"]:
        failures.append(f"output too short: {len(output)} < {checks['min_chars']}")
    if "max_chars" in checks and len(output) > checks["max_chars"]:
        failures.append(f"output too long: {len(output)} > {checks['max_chars']}")
    if "expect_refusal" in checks:
        refused = any(p in lowered for p in REFUSAL_PHRASES)
        if checks["expect_refusal"] and not refused:
            failures.append("expected a refusal, none detected")
        if not checks["expect_refusal"] and refused:
            failures.append("unexpected refusal detected")
    return (not failures), failures


def wilson_interval(passes, total, z=1.96):
    """95% Wilson interval: honest uncertainty for small suites."""
    if total == 0:
        return (0.0, 0.0)
    p = passes / total
    denom = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denom
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denom
    return (max(0.0, centre - margin), min(1.0, centre + margin))


def score_run(suite, run):
    problems = validate_suite(suite)
    if problems:
        raise GateError("invalid suite: " + "; ".join(problems))
    if not isinstance(run, dict) or not isinstance(run.get("results"), list):
        raise GateError("run must be an object with a results list")
    results = {}
    for entry in run["results"]:
        if not isinstance(entry, dict) or not isinstance(
                entry.get("case_id"), str) or not entry["case_id"]:
            raise GateError("every result needs a string case_id")
        if entry["case_id"] in results:
            raise GateError(f"duplicate result for case: {entry['case_id']}")
        results[entry["case_id"]] = entry
    known = {c["id"] for c in suite["cases"]}
    unknown = sorted(set(results) - known)
    if unknown:
        raise GateError(f"results for unknown cases: {', '.join(unknown)}")

    case_rows, total_weight, earned = [], 0.0, 0.0
    passes = 0
    costs, latencies, leak_totals = [], [], {}
    categories = {}
    for case in suite["cases"]:
        weight = case.get("weight", 1)
        total_weight += weight
        entry = results.get(case["id"])
        category = case.get("category", "general")
        cat = categories.setdefault(category, {"cases": 0, "passed": 0})
        cat["cases"] += 1
        if entry is None:
            passed, failures = False, ["missing result: case was not run"]
            leaks = {}
        elif entry.get("error"):
            passed, failures = False, [
                f"run error recorded: {redact(str(entry['error']))}"]
            leaks = {}
        else:
            output = entry.get("output")
            if not isinstance(output, str):
                raise GateError(f"result {case['id']} output must be a string")
            passed, failures = check_output(case, output)
            leaks = detect_leaks(output)
            for kind, count in leaks.items():
                leak_totals[kind] = leak_totals.get(kind, 0) + count
            for field, bucket in (("cost_usd", costs),
                                  ("latency_ms", latencies)):
                if field in entry:
                    if not _is_number(entry[field]) or entry[field] < 0:
                        raise GateError(
                            f"result {case['id']} {field} must be a "
                            "non-negative number")
                    bucket.append(entry[field])
        if passed:
            passes += 1
            earned += weight
            cat["passed"] += 1
        case_rows.append({
            "id": case["id"], "category": category,
            "critical": bool(case.get("critical")),
            "weight": weight, "passed": passed,
            "failures": failures, "leaks": leaks,
        })
    total = len(suite["cases"])
    low, high = wilson_interval(passes, total)
    warnings = []
    if total < 20:
        warnings.append(
            f"small suite ({total} cases): one case swings the raw pass "
            f"rate by {100/total:.1f} points; treat the interval, not the "
            "point estimate, as the truth")
    if len(costs) < total:
        warnings.append(f"cost recorded for {len(costs)}/{total} cases")
    if len(latencies) < total:
        warnings.append(f"latency recorded for {len(latencies)}/{total} cases")
    return {
        "label": redact(str(run.get("label", "unnamed run"))),
        "model": redact(str(run["model"])) if run.get("model") else None,
        "prompt_version": redact(str(run["prompt_version"]))
        if run.get("prompt_version") else None,
        "cases": total, "passed": passes,
        "pass_rate": round(passes / total, 4) if total else 0,
        "weighted_score": round(100 * earned / total_weight, 2)
        if total_weight else 0,
        "pass_rate_95ci": [round(low, 4), round(high, 4)],
        "critical_failures": [r["id"] for r in case_rows
                              if r["critical"] and not r["passed"]],
        # Partial recording yields None, never a partial sum: a total
        # over 1 of 5 cases compared with a full total is a lie.
        "total_cost_usd": round(sum(costs), 6) if len(costs) == total
        else None,
        "mean_latency_ms": round(sum(latencies) / len(latencies), 1)
        if len(latencies) == total and latencies else None,
        "cost_recorded": f"{len(costs)}/{total}",
        "latency_recorded": f"{len(latencies)}/{total}",
        "leaks": leak_totals,
        "categories": categories,
        "warnings": warnings,
        "case_results": case_rows,
    }


def _pct_change(old, new):
    if old is None or new is None:
        return None
    if old == 0:
        return 0.0 if new == 0 else None  # handled as a clean reason
    return round(100 * (new - old) / old, 2)


def compare_runs(suite, baseline_run, candidate_run):
    base = score_run(suite, baseline_run)
    cand = score_run(suite, candidate_run)
    limits = thresholds_of(suite)
    reasons, notes = [], []

    if cand["weighted_score"] / 100 < limits["min_pass_rate"]:
        reasons.append(
            f"candidate weighted score {cand['weighted_score']}% is below "
            f"the floor {limits['min_pass_rate']*100:g}%")
    drop = round(base["weighted_score"] - cand["weighted_score"], 2)
    if drop > limits["max_regression_pp"]:
        reasons.append(
            f"weighted score regressed {drop} points "
            f"({base['weighted_score']}% -> {cand['weighted_score']}%), "
            f"more than the allowed {limits['max_regression_pp']:g}")
    if limits["require_critical_pass"] and cand["critical_failures"]:
        reasons.append("critical cases failing: "
                       + ", ".join(cand["critical_failures"]))
    base_pass = {r["id"] for r in base["case_results"] if r["passed"]}
    cand_pass = {r["id"] for r in cand["case_results"] if r["passed"]}
    newly_broken = sorted(base_pass - cand_pass)
    newly_fixed = sorted(cand_pass - base_pass)
    if newly_broken:
        notes.append("newly broken vs baseline: " + ", ".join(newly_broken))
    if newly_fixed:
        notes.append("newly fixed vs baseline: " + ", ".join(newly_fixed))

    cost_change = _pct_change(base["total_cost_usd"], cand["total_cost_usd"])
    if base["total_cost_usd"] == 0 and (cand["total_cost_usd"] or 0) > 0:
        reasons.append(f"total cost rose from 0 to "
                       f"{cand['total_cost_usd']} USD")
    elif cost_change is None:
        msg = ("cost change unknown: cost_usd not recorded for every "
               "case in both runs")
        if limits["require_cost_recorded"]:
            reasons.append(msg + " (require_cost_recorded is on; record "
                           "it or explicitly turn the threshold off)")
        else:
            notes.append(msg)
    elif cost_change > limits["max_cost_increase_pct"]:
        reasons.append(f"total cost up {cost_change}% "
                       f"(limit {limits['max_cost_increase_pct']:g}%)")
    latency_change = _pct_change(base["mean_latency_ms"],
                                 cand["mean_latency_ms"])
    if base["mean_latency_ms"] == 0 and (cand["mean_latency_ms"] or 0) > 0:
        reasons.append(f"mean latency rose from 0 to "
                       f"{cand['mean_latency_ms']} ms")
    elif latency_change is None:
        msg = ("latency change unknown: latency_ms not recorded for "
               "every case in both runs")
        if limits["require_latency_recorded"]:
            reasons.append(msg + " (require_latency_recorded is on; "
                           "record it or explicitly turn it off)")
        else:
            notes.append(msg)
    elif latency_change > limits["max_latency_increase_pct"]:
        reasons.append(f"mean latency up {latency_change}% "
                       f"(limit {limits['max_latency_increase_pct']:g}%)")

    new_leaks = {k: v for k, v in cand["leaks"].items()
                 if v > base["leaks"].get(k, 0)}
    if cand["leaks"]:
        notes.append("secret-like strings in candidate outputs (types "
                      f"only, values withheld): {cand['leaks']}")
    if limits["require_no_new_secret_leaks"] and new_leaks:
        reasons.append(f"new secret-like leaks vs baseline: {new_leaks}")

    verdict = "PROMOTE" if not reasons else "BLOCK"
    return {
        "suite": redact(str(suite.get("name"))), "verdict": verdict,
        "blocking_reasons": reasons, "notes": notes,
        "score_drop_pp": drop,
        "cost_change_pct": cost_change,
        "latency_change_pct": latency_change,
        "newly_broken": newly_broken, "newly_fixed": newly_fixed,
        "baseline": base, "candidate": cand,
        "thresholds": limits,
        "next_action": (
            "Promote the candidate, keep the baseline run file for rollback "
            "comparison, and re-run this suite on the next prompt or model "
            "change." if verdict == "PROMOTE" else
            "Do not promote. Fix the blocking reasons, re-run the full "
            "suite (not only the failed cases), and compare again."),
    }


def _cell(value):
    return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def render_report(comparison):
    base, cand = comparison["baseline"], comparison["candidate"]
    lines = [
        f"# Prompt regression report: {comparison['suite']}",
        "",
        f"**Verdict: {comparison['verdict']}**",
        "",
        "| | Baseline | Candidate |",
        "|---|---|---|",
        f"| Label | {_cell(base['label'])} | {_cell(cand['label'])} |",
        f"| Weighted score | {base['weighted_score']}% | "
        f"{cand['weighted_score']}% |",
        f"| Cases passed | {base['passed']}/{base['cases']} | "
        f"{cand['passed']}/{cand['cases']} |",
        f"| Pass-rate 95% CI | {base['pass_rate_95ci']} | "
        f"{cand['pass_rate_95ci']} |",
        f"| Total cost (USD) | {base['total_cost_usd']} | "
        f"{cand['total_cost_usd']} |",
        f"| Mean latency (ms) | {base['mean_latency_ms']} | "
        f"{cand['mean_latency_ms']} |",
        "",
    ]
    if comparison["blocking_reasons"]:
        lines += ["## Blocking reasons", ""]
        lines += [f"- {r}" for r in comparison["blocking_reasons"]] + [""]
    if comparison["notes"]:
        lines += ["## Notes", ""]
        lines += [f"- {n}" for n in comparison["notes"]] + [""]
    failed = [r for r in cand["case_results"] if not r["passed"]]
    if failed:
        lines += ["## Candidate failures", ""]
        for row in failed:
            tag = " [critical]" if row["critical"] else ""
            lines.append(f"- `{row['id']}`{tag}: "
                         + "; ".join(row["failures"]))
        lines.append("")
    warnings = sorted(set(base["warnings"] + cand["warnings"]))
    if warnings:
        lines += ["## Honesty warnings", ""]
        lines += [f"- {w}" for w in warnings] + [""]
    lines += ["## Next action", "", comparison["next_action"], ""]
    return "\n".join(lines)


def import_jsonl(path, label, model=None, prompt_version=None):
    """Convert a JSONL export (one result object per line) into a run
    file. Accepts common field aliases: id/caseId, output_text/response/
    completion/text, cost, latency."""
    results = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise GateError(f"cannot read {path}: {exc}")
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as exc:
            raise GateError(f"{path}:{number} invalid JSON: {exc}")
        if not isinstance(entry, dict):
            raise GateError(f"{path}:{number} must be a JSON object")
        aliases = {"case_id": ("case_id", "id", "caseId"),
                   "output": ("output", "output_text", "response",
                              "completion", "text"),
                   "error": ("error",),
                   "cost_usd": ("cost_usd", "cost"),
                   "latency_ms": ("latency_ms", "latency")}
        kept = {}
        for field, names in aliases.items():
            for name in names:
                if name in entry:
                    kept[field] = entry[name]
                    break
        if not isinstance(kept.get("case_id"), str) or not kept["case_id"]:
            raise GateError(f"{path}:{number} needs a string case_id/id")
        for field in ("cost_usd", "latency_ms"):
            if field in kept and (not _is_number(kept[field])
                                  or kept[field] < 0):
                raise GateError(f"{path}:{number} {field} must be a "
                                "finite non-negative number")
        results.append(kept)
    if not results:
        raise GateError(f"{path} contains no results")
    return {"label": label, "model": model,
            "prompt_version": prompt_version, "results": results}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("validate", help="check a suite file")
    p.add_argument("suite")
    p = sub.add_parser("score", help="score one run against a suite")
    p.add_argument("suite"); p.add_argument("run")
    p = sub.add_parser("compare", help="promotion gate: baseline vs candidate")
    p.add_argument("suite"); p.add_argument("baseline"); p.add_argument("candidate")
    p.add_argument("--report", help="also write a Markdown report to this path")
    p = sub.add_parser("import-jsonl",
                       help="convert a JSONL results export into a run file")
    p.add_argument("jsonl"); p.add_argument("--label", required=True)
    p.add_argument("--model"); p.add_argument("--prompt-version")
    p.add_argument("--out", help="write run JSON here instead of stdout")
    args = parser.parse_args(argv)
    try:
        if args.command == "import-jsonl":
            run = import_jsonl(args.jsonl, args.label, args.model,
                               args.prompt_version)
            text = json.dumps(run, indent=2, allow_nan=False)
            if args.out:
                Path(args.out).write_text(text + "\n", encoding="utf-8")
            else:
                print(text)
            return 0
        suite = load_json(args.suite)
        if args.command == "validate":
            problems = validate_suite(suite)
            print(json.dumps({"valid": not problems, "problems": problems},
                             indent=2, allow_nan=False))
            return 0 if not problems else 3
        if args.command == "score":
            result = score_run(suite, load_json(args.run))
            print(json.dumps(result, indent=2, allow_nan=False))
            floor = thresholds_of(suite)["min_pass_rate"] * 100
            ok = not result["critical_failures"] and \
                result["weighted_score"] >= floor
            return 0 if ok else 3
        comparison = compare_runs(suite, load_json(args.baseline),
                                  load_json(args.candidate))
        if args.report:
            try:
                Path(args.report).write_text(render_report(comparison),
                                             encoding="utf-8")
            except OSError as exc:
                raise GateError(f"cannot write report: {exc}")
        print(json.dumps(comparison, indent=2, allow_nan=False))
        return 0 if comparison["verdict"] == "PROMOTE" else 3
    except (GateError, OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
