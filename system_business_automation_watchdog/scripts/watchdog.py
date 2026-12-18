#!/usr/bin/env python3
"""Automation Watchdog: score live automations, triage, report honestly.

Local only, no network, no dependencies, read-only: this tool never
fixes, re-runs, sends, charges or deletes anything. It reads a JSON
snapshot of automation health (metadata only) and returns a score,
a severity (P1-P4 / ok / unknown), findings and the next action.

Core rules:
- Missing data is "unknown", never healthy and never zero.
- Silence is a signal: no successful run well past the expected
  cadence is a failure even with an empty error log.
- Auth errors and irreversible actions are never safe to auto-retry.
- Secret-looking values are redacted from output and flagged P1.
- Monthly percentages always carry their denominator; MTTR with no
  incidents is undefined, not 0.
"""
import argparse
import json
import re
import statistics
import sys
from datetime import datetime, timezone

CRITICALITIES = {"critical", "important", "low"}
AUTH_CODES = {401, 403}
INVALID_CODES = {400, 422}
TRANSIENT_CODES = {408, 429, 500, 502, 503, 504}
SECRET_PATTERNS = (
    re.compile(r"(?i)\b(bearer|token|api[_-]?key|password|secret|authorization)\b\s*[:=]?\s*\S+"),
    re.compile(r"\b(sk|pk|ghp|github_pat|xox[baprs])[-_][A-Za-z0-9_\-]{8,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"://[^/\s:@]+:[^/\s@]+@"),
    re.compile(r"\bAKIA[A-Z0-9]{16}\b"),
)


def redact(text):
    """Replace secret-looking substrings; never echo them back."""
    if not isinstance(text, str):
        return text
    for pat in SECRET_PATTERNS:
        text = pat.sub("[REDACTED]", text)
    return text
SEVERITY_ORDER = {"P1": 0, "P2": 1, "P3": 2, "P4": 3, "ok": 4, "unknown": 5}


def parse_time(value):
    """Parse an ISO-8601 timestamp; return aware datetime or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def find_secrets(obj, path=""):
    """Return paths of secret-looking strings anywhere in the snapshot."""
    hits = []
    if isinstance(obj, dict):
        for key, val in obj.items():
            if isinstance(key, str) and any(p.search(key) for p in SECRET_PATTERNS):
                hits.append(f"{path}.(key)" if path else "(key)")
            hits += find_secrets(val, f"{path}.{key}" if path else str(key))
    elif isinstance(obj, list):
        for i, val in enumerate(obj):
            hits += find_secrets(val, f"{path}[{i}]")
    elif isinstance(obj, str):
        if any(p.search(obj) for p in SECRET_PATTERNS):
            hits.append(path or "(root)")
    return hits


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def check_automation(auto, now):
    """Score one automation snapshot. Returns a result dict."""
    findings = []  # (severity, code, message)
    name = redact(auto.get("name")) if isinstance(auto.get("name"), str) else "(unnamed)"
    criticality = auto.get("criticality") if auto.get("criticality") in CRITICALITIES else "important"
    interval = _num(auto.get("expected_interval_hours"))
    last_success = parse_time(auto.get("last_success_at"))
    runs = _num(auto.get("runs_24h"))
    failures = _num(auto.get("failures_24h"))
    consecutive = _num(auto.get("consecutive_failures")) or 0
    error_code = auto.get("last_error_code")
    if isinstance(error_code, str) and error_code.strip().isdigit():
        error_code = int(error_code.strip())
    error_code = int(error_code) if isinstance(error_code, (int, float)) and not isinstance(error_code, bool) else None
    volume_pct = _num(auto.get("volume_vs_baseline_pct"))
    expires = parse_time(auto.get("connection_expires_at"))

    secret_paths = find_secrets(auto)
    if secret_paths:
        findings.append(("P1", "secret_exposed",
                         f"secret-looking value in snapshot at {', '.join(secret_paths)}: "
                         "stop sharing, rotate/revoke it, delete the log"))
    if last_success is not None and last_success > now:
        findings.append(("unknown", "invalid_timestamp",
                         "last_success_at is in the future: data is invalid, verify the source"))
        last_success = None
    if runs is not None and failures is not None and (runs < 0 or failures < 0 or failures > runs):
        findings.append(("unknown", "invalid_counts",
                         "run/failure counts are inconsistent: verify the source"))
        runs = failures = None

    has_evidence = last_success is not None or (runs is not None and failures is not None)
    if not has_evidence and not secret_paths:
        return {"name": name, "criticality": criticality, "score": None,
                "severity": "unknown", "alert_client": False, "client_action_needed": False, "safe_retry": False,
                "findings": [{"severity": "unknown", "code": "no_data",
                              "message": "no verified run data: status is unknown, not healthy; "
                                         "state what access is missing"}],
                "next_action": "get access to run logs / scenario history, then re-check"}

    # Silent failure: expected cadence missed.
    if interval and interval > 0 and last_success is not None:
        age_h = (now - last_success).total_seconds() / 3600
        if age_h > 4 * interval:
            sev = "P1" if criticality == "critical" else "P2"
            findings.append((sev, "silent_failure",
                             f"no success for {age_h:.1f}h vs expected every {interval:g}h"))
        elif age_h > 2 * interval:
            sev = "P2" if criticality == "critical" else "P3"
            findings.append((sev, "silent_failure",
                             f"no success for {age_h:.1f}h vs expected every {interval:g}h"))
        elif age_h > 1.5 * interval:
            findings.append(("P4", "late_run",
                             f"last success {age_h:.1f}h ago vs expected every {interval:g}h"))
    if interval and interval > 0 and last_success is None and runs == 0:
        sev = "P1" if criticality == "critical" else "P2"
        findings.append((sev, "silent_failure",
                         "zero runs in 24h for a scheduled automation and no last success on record"))

    # Error-based findings.
    if error_code in AUTH_CODES:
        sev = "P1" if criticality == "critical" else "P2"
        findings.append((sev, "auth_expired",
                         f"last error {error_code}: connection expired/revoked, needs re-authorisation; never auto-retry"))
    elif error_code in INVALID_CODES:
        findings.append(("P3", "invalid_data",
                         f"last error {error_code}: invalid data, fix the input mapping; never auto-retry as-is"))
    if consecutive >= 3:
        sev = "P1" if criticality == "critical" else "P2"
        findings.append((sev, "repeated_failure",
                         f"{int(consecutive)} consecutive failures: stop retrying, preserve state, diagnose"))
    failure_rate = None
    if runs and failures is not None and runs > 0:
        failure_rate = failures / runs
        if failure_rate > 0.2 and runs >= 5:
            findings.append(("P2" if criticality != "low" else "P3", "high_failure_rate",
                             f"{int(failures)}/{int(runs)} runs failed in 24h ({failure_rate:.0%})"))
        elif failures > 0:
            findings.append(("P4", "some_failures",
                             f"{int(failures)}/{int(runs)} runs failed in 24h"))
    if volume_pct is not None and volume_pct < 50:
        sev = "P2" if volume_pct < 10 and criticality != "low" else "P3"
        findings.append((sev, "volume_drop",
                         f"volume at {volume_pct:g}% of baseline: check for a silent upstream break"))
    if expires is not None:
        days = (expires - now).total_seconds() / 86400
        if days < 0:
            findings.append(("P2", "connection_expired", "connection already expired"))
        elif days < 7:
            findings.append(("P3", "connection_expiring",
                             f"connection expires in {days:.0f} days: re-authorise before it breaks"))

    if findings:
        severity = min((f[0] for f in findings), key=lambda s: SEVERITY_ORDER[s])
    else:
        severity = "ok"
    deductions = {"P1": 70, "P2": 45, "P3": 25, "P4": 10, "unknown": 0}
    score = 100 - sum(deductions[f[0]] for f in findings if f[0] != "unknown")
    if any(f[0] == "unknown" for f in findings) and severity == "unknown":
        score = None
    else:
        score = max(0, min(100, score))

    irreversible = auto.get("irreversible") is not False  # missing = assume irreversible
    actually_failed = consecutive >= 1 or (failures or 0) > 0
    safe_retry = (
        not irreversible and actually_failed
        and error_code in TRANSIENT_CODES and consecutive < 3
        and not secret_paths and severity in ("P3", "P4"))
    alert_client = severity in ("P1", "P2")
    actions = {
        "P1": "stop/contain first, alert client now in plain Hebrew, update every ~30 min",
        "P2": "diagnose within ~1 working hour, alert client, fix or workaround today",
        "P3": "handle within one working day; internal log, client summary if impact",
        "P4": "weekly queue; log internally, do not disturb the client",
        "ok": "no action; record the verified check time",
        "unknown": "verify the data source before claiming any status",
    }
    return {"name": name, "criticality": criticality, "score": score,
            "severity": severity, "alert_client": alert_client,
            "client_action_needed": any(f[1] in ("auth_expired", "connection_expiring", "connection_expired") for f in findings),
            "safe_retry": bool(safe_retry),
            "findings": [{"severity": s, "code": c, "message": m} for s, c, m in findings],
            "next_action": actions[severity]}


def check_snapshot(data, now=None):
    now = now or parse_time(data.get("checked_at")) or datetime.now(timezone.utc)
    autos = data.get("automations")
    if not isinstance(autos, list) or not autos:
        return {"checked_at": now.isoformat(), "results": [],
                "overall": "unknown",
                "message": "no automations in snapshot: nothing was checked, do not report healthy"}
    results = [check_automation(a if isinstance(a, dict) else {}, now) for a in autos]
    overall = min((r["severity"] for r in results), key=lambda s: SEVERITY_ORDER[s])
    unchecked = sum(1 for r in results if r["severity"] == "unknown")
    if unchecked and overall not in ("P1", "P2"):
        overall = "unknown"
    out = {"checked_at": now.isoformat(), "results": results, "overall": overall,
           "unchecked_count": unchecked}
    real_now = datetime.now(timezone.utc)
    if now > real_now or (real_now - now).total_seconds() > 24 * 3600:
        out["stale_snapshot"] = True
        out["message"] = "checked_at is stale or in the future: verdicts describe that moment, not now"
        if out["overall"] not in ("P1", "P2"):
            out["overall"] = "unknown"
    return out


def monthly_report(data):
    """Honest monthly numbers: denominators always, MTTR median+range+n."""
    planned = _num(data.get("planned_runs"))
    clean = _num(data.get("succeeded_clean"))
    rescued = _num(data.get("failed_rescued"))
    impacted = _num(data.get("failed_impacted"))
    incidents = data.get("incidents") if isinstance(data.get("incidents"), list) else []
    if None in (planned, clean, rescued, impacted) or planned <= 0:
        return {"status": "unknown",
                "message": "planned/clean/rescued/impacted counts missing: report לא נמדד, do not invent"}
    if any(v < 0 or v != int(v) for v in (planned, clean, rescued, impacted)) or clean > planned:
        return {"status": "invalid",
                "message": "counts must be non-negative whole runs, none above planned"}
    if clean + rescued + impacted != planned:
        return {"status": "invalid",
                "message": f"counts do not add up: {clean:g}+{rescued:g}+{impacted:g} != {planned:g} planned"}
    effective = clean + rescued
    durations = []
    signatures = {}
    for inc in incidents:
        if not isinstance(inc, dict):
            continue
        detected, restored = parse_time(inc.get("detected_at")), parse_time(inc.get("restored_at"))
        if detected and restored and restored >= detected:
            durations.append((restored - detected).total_seconds() / 60)
        sig = inc.get("signature")
        if isinstance(sig, str) and sig.strip():
            sig = redact(sig.strip())
            signatures[sig] = signatures.get(sig, 0) + 1
    if durations:
        mttr = {"median_minutes": round(statistics.median(durations), 1),
                "range_minutes": [round(min(durations), 1), round(max(durations), 1)],
                "n": len(durations)}
    else:
        mttr = {"median_minutes": None, "note": "not defined — no incidents with verified times"}
    failed_first = rescued + impacted
    return {
        "status": "ok",
        "planned_runs": int(planned),
        "succeeded_clean": int(clean),
        "failed_rescued": int(rescued),
        "failed_impacted": int(impacted),
        "effective_availability": f"{int(effective)}/{int(planned)} = {effective / planned:.1%}",
        "rescue_rate": (f"{int(rescued)}/{int(failed_first)} = {rescued / failed_first:.1%}"
                        if failed_first else "not defined — nothing failed"),
        "mttr": mttr,
        "recurring_faults": [{"signature": s, "occurrences": c}
                             for s, c in sorted(signatures.items()) if c >= 2],
        "note": "percentages carry denominators; do not extrapolate a small month to a year",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd in ("check", "report"):
        p = sub.add_parser(cmd)
        p.add_argument("file", help="JSON snapshot / monthly counts file")
    args = parser.parse_args(argv)
    try:
        with open(args.file, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "unknown", "message": f"cannot read snapshot: {exc}"},
                         ensure_ascii=False))
        return 2
    if not isinstance(data, dict):
        print(json.dumps({"status": "unknown", "message": "snapshot must be a JSON object"},
                         ensure_ascii=False))
        return 2
    out = check_snapshot(data) if args.command == "check" else monthly_report(data)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
