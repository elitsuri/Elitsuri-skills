#!/usr/bin/env python3
"""Delivery tracker for System Business client projects.

Reads one project JSON file, validates its shape, reports progress,
overdue and blocked milestones, and enforces the go-live gates.
Secrets must never be stored in the project file; their presence is
an error, not a convenience.
"""
import argparse
import json
import re
import sys
from datetime import date

STAGES = ["kickoff", "access", "build", "internal_qa", "client_uat",
          "go_live", "handover", "support"]
STATUSES = {"pending", "done", "blocked"}
OWNERS = {"us", "client"}

GO_LIVE_GATES = ["scope_approved", "deposit_paid", "secure_access",
                 "backup_ready", "rollback_plan", "uat_signed",
                 "final_payment_terms_clear"]
ALL_GATES = GO_LIVE_GATES + ["test_data_only_until_uat", "handover_docs",
                             "training_done", "support_window_defined",
                             "access_revocation_planned"]

SECRET_HINTS = ("password", "passwd", "secret", "token", "api_key",
                "apikey", "private_key", "credential", "auth", "bearer",
                "otp", "session", "cookie")
SECRET_VALUE_PATTERNS = (re.compile(r"\bsk-[A-Za-z0-9]"),
                         re.compile(r"(?i)\bbearer\s+\S+"),
                         re.compile(r"(?i)password\s+is\s+\S+"),
                         re.compile(r"הסיסמה\s+היא\s+\S+"))
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PRE_GO_LIVE_STAGES = STAGES[:STAGES.index("go_live")]


def find_secrets(obj, path=""):
    """Return paths of secret-looking keys holding a non-empty value."""
    found = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            here = f"{path}.{key}" if path else str(key)
            if any(h in str(key).lower() for h in SECRET_HINTS) \
                    and value not in (None, "", [], {}):
                found.append(here)
            found.extend(find_secrets(value, here))
    elif isinstance(obj, str):
        if any(p.search(obj) for p in SECRET_VALUE_PATTERNS):
            found.append(path or "<value>")
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            found.extend(find_secrets(value, f"{path}[{i}]"))
    return found


def parse_date(value):
    if not isinstance(value, str) or not DATE_RE.match(value):
        raise ValueError("date must be YYYY-MM-DD")
    return date.fromisoformat(value)


def safe_milestones(project):
    if not isinstance(project, dict):
        return []
    ms = project.get("milestones")
    return [m for m in ms if isinstance(m, dict)] if isinstance(ms, list) else []


def safe_gates(project):
    if not isinstance(project, dict):
        return {}
    g = project.get("gates")
    return g if isinstance(g, dict) else {}


def validate(project):
    errors = []
    if not isinstance(project, dict):
        return ["project file must be a JSON object"]
    for field in ("client_label", "deliverable", "milestones", "gates"):
        if field not in project:
            errors.append(f"missing field: {field}")
    for secret_path in find_secrets(project):
        errors.append(f"secret stored in project file at {secret_path}; "
                      "remove it and rotate the credential")
    gates = safe_gates(project)
    if not isinstance(gates, dict):
        errors.append("gates must be an object")
        gates = {}
    for gate in ALL_GATES:
        if gate in gates and not isinstance(gates[gate], bool):
            errors.append(f"gate {gate} must be true or false")
    milestones = project.get("milestones", [])
    if not isinstance(milestones, list) or not milestones:
        errors.append("milestones must be a non-empty list")
        milestones = []
    seen_ids = set()
    for m in milestones:
        if not isinstance(m, dict):
            errors.append("each milestone must be an object")
            continue
        mid = m.get("id")
        if not isinstance(mid, str) or not mid.strip():
            errors.append("each milestone needs a non-empty string id")
            mid = "<no id>"
        if mid in seen_ids:
            errors.append(f"duplicate milestone id: {mid}")
        seen_ids.add(mid)
        if m.get("stage") not in STAGES:
            errors.append(f"milestone {mid}: unknown stage {m.get('stage')!r}")
        if m.get("status") not in STATUSES:
            errors.append(f"milestone {mid}: unknown status {m.get('status')!r}")
        if m.get("owner") not in OWNERS:
            errors.append(f"milestone {mid}: owner must be 'us' or 'client'")
        try:
            parse_date(m.get("due", ""))
        except (ValueError, TypeError):
            errors.append(f"milestone {mid}: due must be YYYY-MM-DD")
        blocker = m.get("blocker")
        if m.get("status") == "blocked" and not (
                isinstance(blocker, str) and blocker.strip()):
            errors.append(f"milestone {mid}: blocked without a named blocker")
    return errors


def progress(project):
    milestones = safe_milestones(project)
    done = sum(1 for m in milestones if m.get("status") == "done")
    total = len(milestones)
    return done, total, (round(100 * done / total) if total else 0)


def overdue(project, today):
    out = []
    for m in safe_milestones(project):
        if m.get("status") != "done":
            try:
                if parse_date(m["due"]) < today:
                    out.append(m)
            except (ValueError, TypeError, KeyError):
                pass
    return sorted(out, key=lambda m: m.get("due", ""))


def blocked(project):
    return [m for m in safe_milestones(project)
            if m.get("status") == "blocked"]


def next_action(project):
    open_items = [m for m in safe_milestones(project)
                  if m.get("status") != "done"]
    if not open_items:
        return None
    return sorted(open_items,
                  key=lambda m: (STAGES.index(m["stage"])
                                 if m.get("stage") in STAGES else 99,
                                 str(m.get("due", "9999-12-31"))))[0]


def go_live_blockers(project):
    """Everything that must be fixed before go-live. Empty list = go."""
    blockers = list(validate(project))
    gates = safe_gates(project)
    for gate in GO_LIVE_GATES:
        if gates.get(gate) is not True:
            blockers.append(f"gate not green: {gate}")
    for m in safe_milestones(project):
        if m.get("stage") in PRE_GO_LIVE_STAGES and m.get("status") != "done":
            blockers.append(
                f"pre-go-live milestone not done: {m.get('id', '<no id>')} "
                f"[{m.get('stage')}]")
    qa = [m for m in safe_milestones(project)
          if m.get("stage") == "internal_qa"]
    if not qa:
        blockers.append("no internal_qa milestone defined")
    elif any(m.get("status") != "done" for m in qa):
        blockers.append("internal QA milestones are not all done")
    for m in blocked(project):
        blockers.append(f"blocked milestone {m.get('id')}: "
                        f"{m.get('blocker', 'no blocker named')}")
    return blockers


def status_report(project, today):
    done, total, pct = progress(project)
    label = project.get("client_label", "?") if isinstance(project, dict) else "?"
    deliverable = project.get("deliverable", "?") if isinstance(project, dict) else "?"
    lines = [f"Project: {label} — {deliverable}",
             f"Progress: {done}/{total} milestones ({pct}%)"]
    for m in overdue(project, today):
        lines.append(f"OVERDUE [{m.get('due', '?')}] {m.get('id', '?')} "
                     f"({m.get('owner', '?')}): {m.get('title', '')}")
    for m in blocked(project):
        lines.append(f"BLOCKED {m.get('id', '?')}: {m.get('blocker', '')}")
    nxt = next_action(project)
    if nxt:
        lines.append(f"Next: {nxt.get('id', '?')} [{nxt.get('stage', '?')}] "
                     f"due {nxt.get('due', '?')} owner={nxt.get('owner', '?')} "
                     f"— {nxt.get('title', '')}")
    else:
        lines.append("Next: none — all milestones done")
    blockers = go_live_blockers(project)
    lines.append("Go-live: READY" if not blockers
                 else "Go-live: NOT READY")
    for b in blockers:
        lines.append(f"  - {b}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["status", "gate", "validate"])
    parser.add_argument("project_file")
    parser.add_argument("--today", help="YYYY-MM-DD (default: today)")
    args = parser.parse_args(argv)
    try:
        with open(args.project_file, encoding="utf-8") as fh:
            project = json.load(fh)
        today = parse_date(args.today) if args.today else date.today()
    except (OSError, ValueError) as exc:
        print(f"error: {exc}")
        return 2

    if args.command == "validate":
        errors = validate(project)
        if errors:
            print("\n".join(errors))
            return 2
        print("valid")
        return 0
    if args.command == "gate":
        blockers = go_live_blockers(project)
        if blockers:
            print("NOT READY for go-live:")
            print("\n".join(f"- {b}" for b in blockers))
            return 2
        print("READY for go-live")
        return 0
    print(status_report(project, today))
    return 0


if __name__ == "__main__":
    sys.exit(main())
