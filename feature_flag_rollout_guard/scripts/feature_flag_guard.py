#!/usr/bin/env python3
"""Feature Flag Rollout Guard — offline, read-only gate over a flag inventory.

Reads one JSON inventory, never writes, never touches the network.
Exit codes: 0 PASS, 2 PASS_WITH_WARNINGS, 3 FAIL (breaking findings),
1 the gate itself failed (malformed inventory) — fail closed.
"""
import argparse
import hashlib
import json
import re
import sys
import unicodedata
from datetime import date

TYPES = ("release", "experiment", "ops", "permission", "kill_switch")
ENVIRONMENTS = ("prod", "staging", "dev")
STATUSES = ("active", "retiring", "retired")
CRITICALITIES = ("low", "medium", "high", "critical")
ID_RE = re.compile(r"^[a-z][a-z0-9_-]*$")

DEFAULT_POLICY = {
    "warn_expiry_days": 14,
    "review_warn_days": 14,
    "cleanup_after_full_rollout_days": 30,
    "stale_evaluation_days": 30,
    "max_rollout_jump_percent": 25,
    "require_owner": True,
    "require_kill_switch_for_critical": True,
    "kill_switch_test_max_age_days": 90,
    "max_rollback_minutes_critical": 15,
    "max_age_days": {
        "release": 90, "experiment": 60, "ops": 365,
        "permission": 180, "kill_switch": 730,
    },
}
# Policy values weaker than these floors/ceilings surface as warnings.
WEAKENING = [
    ("warn_expiry_days", "below", 7),
    ("review_warn_days", "below", 7),
    ("cleanup_after_full_rollout_days", "above", 60),
    ("stale_evaluation_days", "above", 90),
    ("max_rollout_jump_percent", "above", 50),
    ("kill_switch_test_max_age_days", "above", 180),
    ("max_rollback_minutes_critical", "above", 60),
]

FLAG_REQUIRED = {"id", "type", "environment", "status", "owner",
                 "created_on", "default_value", "rollout_percent"}
FLAG_OPTIONAL = {"expires_on", "next_review_on", "previous_rollout_percent",
                 "target_segments", "dependencies", "exclusive_group",
                 "kill_switch_id", "last_evaluated_on", "evaluations_30d",
                 "criticality", "rollback_minutes", "test_coverage",
                 "last_tested_on", "description",
                 "full_rollout_since", "previous_target_segments"}


class GateError(Exception):
    pass


def _no_dupes(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise GateError(f"duplicate JSON key: {k!r}")
        obj[k] = v
    return obj


def _reject_constant(name):
    raise GateError(f"non-finite JSON constant not allowed: {name}")


def load_inventory(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            text = fh.read()
    except OSError as exc:
        raise GateError(f"cannot read inventory: {exc.strerror or exc}")
    except UnicodeDecodeError:
        raise GateError("inventory is not valid UTF-8")
    try:
        data = json.loads(text, object_pairs_hook=_no_dupes,
                          parse_constant=_reject_constant)
    except GateError:
        raise
    except RecursionError:
        raise GateError("inventory JSON is nested too deeply")
    except (json.JSONDecodeError, ValueError) as exc:
        raise GateError(f"inventory is not valid JSON: {exc}")
    if not isinstance(data, dict):
        raise GateError("inventory top level must be a JSON object")
    unknown = set(data) - {"policy", "flags"}
    if unknown:
        raise GateError(f"unknown top-level keys: {sorted(unknown)}")
    if "flags" not in data or not isinstance(data["flags"], list):
        raise GateError("'flags' must be present and a list")
    return data


def parse_date(value, field, flag_id):
    if not isinstance(value, str):
        raise GateError(f"flag {flag_id}: {field} must be a YYYY-MM-DD string")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise GateError(f"flag {flag_id}: {field} is not a valid date: {value!r}")
    if parsed.isoformat() != value:
        raise GateError(f"flag {flag_id}: {field} must be YYYY-MM-DD: {value!r}")
    return parsed


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def validate_policy(raw):
    policy = json.loads(json.dumps(DEFAULT_POLICY))  # deep copy
    if raw is None:
        return policy
    if not isinstance(raw, dict):
        raise GateError("'policy' must be an object")
    unknown = set(raw) - set(DEFAULT_POLICY)
    if unknown:
        raise GateError(f"unknown policy keys: {sorted(unknown)}")
    for key, value in raw.items():
        if key == "max_age_days":
            if not isinstance(value, dict) or not value:
                raise GateError("policy.max_age_days must be a non-empty object")
            bad = set(value) - set(TYPES)
            if bad:
                raise GateError(f"policy.max_age_days unknown types: {sorted(bad)}")
            for t, days in value.items():
                if not is_int(days) or days <= 0:
                    raise GateError(f"policy.max_age_days.{t} must be a positive integer")
                policy["max_age_days"][t] = days
        elif key in ("require_owner", "require_kill_switch_for_critical"):
            if not isinstance(value, bool):
                raise GateError(f"policy.{key} must be a boolean")
            policy[key] = value
        else:
            if not is_int(value) or value < 0:
                raise GateError(f"policy.{key} must be a non-negative integer")
            if key in ("max_rollout_jump_percent",) and value > 100:
                raise GateError(f"policy.{key} must be at most 100")
            policy[key] = value
    return policy


def validate_flag(raw, as_of):
    if not isinstance(raw, dict):
        raise GateError("each flag must be an object")
    unknown = set(raw) - FLAG_REQUIRED - FLAG_OPTIONAL
    if unknown:
        raise GateError(f"flag {raw.get('id', '?')}: unknown keys {sorted(unknown)}")
    missing = FLAG_REQUIRED - set(raw)
    if missing:
        raise GateError(f"flag {raw.get('id', '?')}: missing keys {sorted(missing)}")
    fid = raw["id"]
    if not isinstance(fid, str) or not ID_RE.match(fid):
        raise GateError(f"flag id must match {ID_RE.pattern}: {fid!r}")
    for field, allowed in (("type", TYPES), ("environment", ENVIRONMENTS),
                           ("status", STATUSES)):
        if raw[field] not in allowed:
            raise GateError(f"flag {fid}: {field} must be one of {allowed}")
    crit = raw.get("criticality", "medium")
    if crit not in CRITICALITIES:
        raise GateError(f"flag {fid}: criticality must be one of {CRITICALITIES}")
    owner = raw["owner"]
    if owner is not None and (not isinstance(owner, str) or not owner.strip()
                              or owner != owner.strip()):
        raise GateError(f"flag {fid}: owner must be a non-empty string "
                        "without padding, or null")
    if not isinstance(raw["default_value"], bool):
        raise GateError(f"flag {fid}: default_value must be a boolean")
    for field in ("rollout_percent", "previous_rollout_percent"):
        v = raw.get(field)
        if field == "previous_rollout_percent" and v is None:
            continue
        if not is_int(v) or not 0 <= v <= 100:
            raise GateError(f"flag {fid}: {field} must be an integer 0-100")
    created = parse_date(raw["created_on"], "created_on", fid)
    if created > as_of:
        raise GateError(f"flag {fid}: created_on {created} is after --as-of {as_of}")
    dates = {"created_on": created}
    for field in ("expires_on", "next_review_on", "last_evaluated_on",
                  "last_tested_on", "full_rollout_since"):
        v = raw.get(field)
        if v is None:
            dates[field] = None
            continue
        parsed = parse_date(v, field, fid)
        if field in ("last_evaluated_on", "last_tested_on", "full_rollout_since"):
            if parsed > as_of:
                raise GateError(f"flag {fid}: {field} is after --as-of {as_of}")
            if parsed < created:
                raise GateError(f"flag {fid}: {field} is before created_on")
        if field in ("expires_on", "next_review_on") and parsed < created:
            raise GateError(f"flag {fid}: {field} is before created_on")
        dates[field] = parsed
    if raw["status"] != "retired":
        if raw["type"] in ("release", "experiment") and dates["expires_on"] is None:
            raise GateError(
                f"flag {fid}: {raw['type']} flags require expires_on "
                "(a release/experiment flag without an end date is permanent by accident)")
        if raw["type"] in ("ops", "permission", "kill_switch") \
                and dates["next_review_on"] is None:
            raise GateError(
                f"flag {fid}: {raw['type']} flags require next_review_on "
                "(long-lived flags still need a scheduled review)")
    for field in ("target_segments", "dependencies", "previous_target_segments"):
        v = raw.get(field, [])
        if not isinstance(v, list) or any(
                not isinstance(x, str) or not x.strip() for x in v):
            raise GateError(f"flag {fid}: {field} must be a list of non-empty strings")
        if any(x != x.strip() for x in v):
            raise GateError(f"flag {fid}: {field} entries must not have "
                            "leading/trailing whitespace (a padded segment "
                            "silently defeats overlap checks)")
        if len({fold_name(x) for x in v}) != len(v):
            raise GateError(f"flag {fid}: {field} contains duplicates "
                            "(compared case-insensitively)")
    if fid in raw.get("dependencies", []):
        raise GateError(f"flag {fid}: a flag cannot depend on itself")
    for dep in raw.get("dependencies", []):
        if not ID_RE.match(dep):
            raise GateError(f"flag {fid}: dependency id is malformed: {dep!r}")
    group = raw.get("exclusive_group")
    if group is not None and (not isinstance(group, str) or not group.strip()
                              or group != group.strip()):
        raise GateError(f"flag {fid}: exclusive_group must be a non-empty "
                        "string without padding, or null")
    ks = raw.get("kill_switch_id")
    if ks is not None:
        if not isinstance(ks, str) or not ID_RE.match(ks):
            raise GateError(f"flag {fid}: kill_switch_id is malformed")
        if ks == fid:
            raise GateError(f"flag {fid}: a flag cannot be its own kill switch")
    ev = raw.get("evaluations_30d")
    if ev is not None and (not is_int(ev) or ev < 0):
        raise GateError(f"flag {fid}: evaluations_30d must be a non-negative integer or null")
    rb = raw.get("rollback_minutes")
    if rb is not None and (not is_int(rb) or rb < 0):
        raise GateError(f"flag {fid}: rollback_minutes must be a non-negative integer or null")
    if "test_coverage" in raw and not isinstance(raw["test_coverage"], bool):
        raise GateError(f"flag {fid}: test_coverage must be a boolean")
    desc = raw.get("description")
    if desc is not None and not isinstance(desc, str):
        raise GateError(f"flag {fid}: description must be a string or null")
    flag = dict(raw)
    flag["_dates"] = dates
    flag["criticality"] = crit
    flag["_criticality_declared"] = "criticality" in raw
    flag.setdefault("target_segments", [])
    flag.setdefault("dependencies", [])
    flag.setdefault("previous_target_segments", None)
    flag.setdefault("test_coverage", False)
    return flag


def fold_name(name):
    """Case- and normalization-insensitive name comparison: composed and
    decomposed spellings of the same segment are the same segment."""
    return unicodedata.normalize("NFC", name).casefold()


def mask_owner(owner):
    if owner is None:
        return None
    if "@" in owner:
        local, _, domain = owner.partition("@")
        return f"{local[:1]}***@{domain}" if local else f"***@{domain}"
    return owner


def find_cycles(flags_by_id):
    """Iterative DFS (long chains must not hit the recursion limit).
    Retired flags are skipped: they are out of the live graph."""
    cycles = []
    state = {}  # 1 = on stack, 2 = done
    for root in flags_by_id:
        if state.get(root, 0) != 0 or flags_by_id[root]["status"] == "retired":
            continue
        stack = [(root, iter(flags_by_id[root]["dependencies"]))]
        path = [root]
        state[root] = 1
        while stack:
            fid, deps = stack[-1]
            advanced = False
            for dep in deps:
                if dep not in flags_by_id or \
                        flags_by_id[dep]["status"] == "retired":
                    continue
                if state.get(dep) == 1:
                    cycles.append(path[path.index(dep):] + [dep])
                elif state.get(dep, 0) == 0:
                    state[dep] = 1
                    path.append(dep)
                    stack.append((dep, iter(flags_by_id[dep]["dependencies"])))
                    advanced = True
                    break
            if not advanced:
                stack.pop()
                path.pop()
                state[fid] = 2
    return cycles


def evaluate(data, as_of):
    if not isinstance(data, dict):
        raise GateError("inventory top level must be a JSON object")
    unknown = set(data) - {"policy", "flags"}
    if unknown:
        raise GateError(f"unknown top-level keys: {sorted(unknown)}")
    if "flags" not in data or not isinstance(data["flags"], list):
        raise GateError("'flags' must be present and a list")
    policy = validate_policy(data.get("policy"))
    flags, seen = [], set()
    for raw in data["flags"]:
        flag = validate_flag(raw, as_of)
        if flag["id"] in seen:
            raise GateError(f"duplicate flag id: {flag['id']}")
        seen.add(flag["id"])
        flags.append(flag)
    by_id = {f["id"]: f for f in flags}
    findings = []

    def add(severity, code, flag_id, message):
        # The gate protects production: breaking findings on dev/staging
        # flags are downgraded to warnings so a mixed inventory is not
        # blocked by a dev flag. Use --fail-on-warning for strict mode.
        if severity == "breaking" and flag_id in by_id and \
                by_id[flag_id]["environment"] != "prod":
            severity = "warning"
            message += " (non-prod environment: downgraded from breaking)"
        findings.append({"severity": severity, "code": code,
                         "flag": flag_id, "message": message})

    # Policy weakening is always visible, never silent.
    for key, direction, bound in WEAKENING:
        value = policy[key]
        if (direction == "below" and value < bound) or \
                (direction == "above" and value > bound):
            add("warning", "policy-weakened", None,
                f"policy.{key}={value} is weaker than the recommended "
                f"{'minimum' if direction == 'below' else 'maximum'} {bound}")
    for key in ("require_owner", "require_kill_switch_for_critical"):
        if policy[key] is False:
            add("warning", "policy-weakened", None,
                f"policy.{key}=false disables a safety requirement")
    for t, days in policy["max_age_days"].items():
        if days > DEFAULT_POLICY["max_age_days"][t]:
            add("warning", "policy-weakened", None,
                f"policy.max_age_days.{t}={days} exceeds the default "
                f"{DEFAULT_POLICY['max_age_days'][t]}")

    if not flags:
        add("warning", "empty-inventory", None,
            "inventory contains no flags; an empty gate proves nothing "
            "about flags that exist outside this inventory")

    for cycle in find_cycles(by_id):
        anchor = next((fid for fid in cycle
                       if by_id[fid]["environment"] == "prod"), cycle[0])
        add("breaking", "dependency-cycle", anchor,
            "dependency cycle: " + " -> ".join(cycle))

    for f in flags:
        fid, dates = f["id"], f["_dates"]
        age = (as_of - dates["created_on"]).days
        crit = f["criticality"]
        live = f["status"] in ("active", "retiring")

        if f["status"] == "retired":
            if f["rollout_percent"] > 0:
                add("breaking", "retired-but-serving", fid,
                    f"retired flag still serves {f['rollout_percent']}% rollout")
            continue

        # Expiry / review deadlines.
        if dates["expires_on"] is not None:
            left = (dates["expires_on"] - as_of).days
            if left < 0:
                severity = "warning" if (f["status"] == "retiring"
                                         and f["rollout_percent"] == 0) \
                    else "breaking"
                add(severity, "flag-expired", fid,
                    f"expired {-left} day(s) ago on {dates['expires_on']} "
                    f"and still {f['status']} at {f['rollout_percent']}%")
            elif left <= policy["warn_expiry_days"]:
                add("warning", "flag-expiring", fid,
                    f"expires in {left} day(s) on {dates['expires_on']}; "
                    "decide removal or a dated extension now")
        if dates["next_review_on"] is not None:
            left = (dates["next_review_on"] - as_of).days
            if left < 0:
                add("breaking", "review-overdue", fid,
                    f"scheduled review was {-left} day(s) ago on "
                    f"{dates['next_review_on']}")
            elif left <= policy["review_warn_days"]:
                add("warning", "review-due-soon", fid,
                    f"scheduled review in {left} day(s) on {dates['next_review_on']}")

        # An end date far beyond the age budget is an end date in name only.
        for field in ("expires_on", "next_review_on"):
            end = dates[field]
            if end is not None and (end - dates["created_on"]).days > \
                    policy["max_age_days"][f["type"]]:
                add("warning", "end-date-beyond-age-budget", fid,
                    f"{field} {end} is beyond the "
                    f"{policy['max_age_days'][f['type']]}-day age budget for "
                    f"{f['type']} flags; the flag goes stale long before "
                    "its supposed end date")

        # Undeclared criticality silently downgrades every severity.
        if not f["_criticality_declared"] and f["environment"] == "prod":
            add("warning", "criticality-undeclared", fid,
                "criticality not declared, defaulting to medium; severity "
                "of kill-switch, rollback, and coverage checks depends on it")

        # Age vs. type budget.
        max_age = policy["max_age_days"][f["type"]]
        if age > max_age:
            add("breaking", "stale-flag", fid,
                f"{f['type']} flag is {age} days old, over the {max_age}-day "
                "budget; remove it or re-justify it with a new expiry")
        elif age > max_age * 4 // 5:
            add("warning", "flag-aging", fid,
                f"{f['type']} flag is {age} of {max_age} budgeted days old")

        # Ownership.
        if f["owner"] is None:
            if policy["require_owner"] and crit in ("high", "critical"):
                add("breaking", "ownerless-flag", fid,
                    f"{crit} flag has no owner; nobody can decide its removal")
            else:
                add("warning", "ownerless-flag", fid, "flag has no owner")

        # Rollout state.
        if f["rollout_percent"] == 100 and f["type"] in ("release", "experiment"):
            budget = policy["cleanup_after_full_rollout_days"]
            since = dates["full_rollout_since"]
            if since is not None:
                at_full = (as_of - since).days
                if at_full > budget:
                    add("breaking", "cleanup-overdue", fid,
                        f"at 100% for {at_full} days (budget {budget}); the "
                        "code path is permanent — delete the flag and the "
                        "dead branch")
                elif at_full > budget // 2:
                    add("warning", "cleanup-due-soon", fid,
                        f"at 100% for {at_full} days; schedule flag and "
                        "dead-branch removal")
            elif f.get("previous_rollout_percent") == 100 and age > budget:
                add("breaking", "cleanup-overdue", fid,
                    f"already at 100% at the previous snapshot and "
                    f"{age} days old; the code path is permanent — delete "
                    "the flag and the dead branch (record full_rollout_since "
                    "for an exact cleanup clock)")
            elif age > budget:
                add("warning", "cleanup-due-soon", fid,
                    f"at 100% and {age} days old, but time at 100% is "
                    "unknown; record full_rollout_since and schedule "
                    "removal — a flag that just finished a gradual "
                    "rollout is not yet overdue")
            elif age > budget // 2:
                add("warning", "cleanup-due-soon", fid,
                    "at 100% rollout; schedule flag and dead-branch removal")
        if dates["full_rollout_since"] is not None \
                and f.get("previous_rollout_percent") == 100 \
                and (as_of - dates["full_rollout_since"]).days \
                <= policy["cleanup_after_full_rollout_days"] < age:
            add("warning", "cleanup-clock-inconsistent", fid,
                "previous snapshot was already at 100% but "
                "full_rollout_since is recent on an old flag; the cleanup "
                "clock may have been reset — verify the date")
        if dates["full_rollout_since"] is not None and f["rollout_percent"] < 100:
            add("warning", "full-rollout-date-stale", fid,
                "full_rollout_since is set but rollout is below 100%; "
                "clear it so the cleanup clock restarts honestly")
        if f["rollout_percent"] == 100 and f["type"] == "permission" \
                and age > policy["cleanup_after_full_rollout_days"]:
            add("warning", "permanent-permission", fid,
                "permission flag at 100% long past cleanup window; "
                "bake the permission into code or re-justify it")
        if f["rollout_percent"] == 0 and f["type"] in ("release", "experiment") \
                and age > policy["stale_evaluation_days"]:
            add("warning", "dormant-flag", fid,
                f"at 0% rollout {age} days after creation; launch it or delete it")
        prev = f.get("previous_rollout_percent")
        # Kill switches are exempt: engaging one fully during an
        # incident is the correct action, not a rollout jump.
        if f["type"] != "kill_switch" and prev is not None \
                and f["rollout_percent"] - prev > policy["max_rollout_jump_percent"]:
            jump = f["rollout_percent"] - prev
            severity = "breaking" if crit in ("high", "critical") else "warning"
            add(severity, "rollout-jump", fid,
                f"rollout jumped {prev}% -> {f['rollout_percent']}% "
                f"(+{jump}, policy max +{policy['max_rollout_jump_percent']}); "
                "gradual rollout is the point of the flag")
        if f["type"] != "kill_switch" and prev is None \
                and crit in ("high", "critical") \
                and f["rollout_percent"] > policy["max_rollout_jump_percent"]:
            add("warning", "rollout-history-missing", fid,
                f"{crit} flag at {f['rollout_percent']}% with no "
                "previous_rollout_percent recorded; a direct-to-high "
                "launch cannot be distinguished from a gradual rollout")
        prev_segments = f.get("previous_target_segments")
        if f["type"] != "kill_switch" and prev_segments \
                and f["rollout_percent"] > 0:
            severity = "breaking" if crit in ("high", "critical") else "warning"
            if not f["target_segments"]:
                add(severity, "segment-expansion-to-everyone", fid,
                    f"target segments expanded from {sorted(prev_segments)} "
                    "to everyone (empty list) at constant percent; segment "
                    "expansion is a rollout jump by another name")
            else:
                added = sorted({fold_name(x) for x in f["target_segments"]}
                               - {fold_name(x) for x in prev_segments})
                if added:
                    add(severity, "segment-expansion", fid,
                        f"target segments gained {added} since the previous "
                        f"snapshot {sorted(prev_segments)} at constant "
                        "percent; adding segments is a rollout jump by "
                        "another name")
        if f["type"] == "permission" and f["rollout_percent"] == 100 \
                and not f["target_segments"]:
            add("warning", "permission-for-everyone", fid,
                "permission flag at 100% for everyone (no segments); "
                "bake it into code or scope it to a segment")
        if f["type"] == "experiment" and f["rollout_percent"] > 50:
            add("warning", "experiment-majority", fid,
                f"experiment exposes {f['rollout_percent']}% to treatment; "
                "a majority-treatment 'experiment' is a rollout without a control")

        # Fallback default safety. default_value is what users get when the
        # flag service is unreachable.
        if f["type"] == "permission" and f["default_value"] is True:
            add("breaking", "fail-open-permission", fid,
                "permission flag defaults to true: a flag-service outage "
                "grants the permission to everyone")
        if f["type"] in ("release", "experiment", "ops") \
                and f["default_value"] is True and (
                    f["rollout_percent"] < 100 or f["target_segments"]):
            severity = "breaking" if crit in ("high", "critical") else "warning"
            scope = (f"segments {sorted(f['target_segments'])}"
                     if f["target_segments"] else
                     f"{f['rollout_percent']}% rollout")
            add(severity, "fallback-exposes-all", fid,
                f"default_value=true while serving only {scope}; "
                "a flag-service outage exposes everyone, not just the "
                "targeted scope")
        if f["type"] == "kill_switch":
            # Semantics: kill switch ON (serving) = feature disabled;
            # rollout_percent is the share of traffic currently killed.
            if f["rollout_percent"] > 0:
                add("warning", "kill-switch-engaged", fid,
                    f"kill switch is engaged for {f['rollout_percent']}% "
                    "of traffic; confirm this is an active incident "
                    "response, not a forgotten kill")
            if f["default_value"] is True:
                add("warning", "kill-switch-fallback-kills", fid,
                    "default_value=true: a flag-service outage engages "
                    "the kill switch and disables the feature for "
                    "everyone (fail-closed, but an availability risk)")

        # Evaluation freshness (kill switches are exempt: silence is normal).
        if f["type"] != "kill_switch":
            last = dates["last_evaluated_on"]
            if f.get("evaluations_30d") == 0 and \
                    (f["rollout_percent"] > 0 or age > policy["stale_evaluation_days"]):
                add("warning", "no-evaluations", fid,
                    "zero evaluations in 30 days; the guarded code path "
                    "appears unreachable")
            if last is None and crit in ("high", "critical") \
                    and f["rollout_percent"] > policy["max_rollout_jump_percent"]:
                add("warning", "evaluation-unknown", fid,
                    f"{crit} flag at {f['rollout_percent']}% with no "
                    "last_evaluated_on recorded; telemetry presence is "
                    "unproven")
        if f["type"] != "kill_switch" and age > policy["stale_evaluation_days"]:
            last = dates["last_evaluated_on"]
            stale = last is None or (as_of - last).days > policy["stale_evaluation_days"]
            if stale:
                severity = "breaking" if crit in ("high", "critical") else "warning"
                when = "never evaluated" if last is None else \
                    f"last evaluated {(as_of - last).days} day(s) ago"
                add(severity, "evaluation-stale", fid,
                    f"{when} (budget {policy['stale_evaluation_days']} days); "
                    "either the code path is dead or telemetry is broken")

        # Kill-switch coverage and testing.
        if f["type"] != "kill_switch" and f.get("kill_switch_id") is None:
            retiring_idle = f["status"] == "retiring" and f["rollout_percent"] == 0
            if crit == "critical" and policy["require_kill_switch_for_critical"] \
                    and not retiring_idle:
                add("breaking", "missing-kill-switch", fid,
                    "critical flag has no kill switch; an incident means a deploy")
            elif crit in ("high", "critical"):
                add("warning", "missing-kill-switch", fid,
                    f"{crit} flag has no kill switch"
                    + (" (policy requirement disabled)"
                       if crit == "critical"
                       and not policy["require_kill_switch_for_critical"]
                       else ""))
        if f["type"] == "kill_switch":
            tested = dates["last_tested_on"]
            budget = policy["kill_switch_test_max_age_days"]
            if tested is None:
                add("breaking", "kill-switch-untested", fid,
                    "kill switch has never been tested; an untested kill "
                    "switch is a hope, not a control")
            elif (as_of - tested).days > budget:
                add("breaking", "kill-switch-untested", fid,
                    f"kill switch last tested {(as_of - tested).days} day(s) "
                    f"ago, over the {budget}-day budget")
            elif (as_of - tested).days > budget * 4 // 5:
                add("warning", "kill-switch-test-due", fid,
                    f"kill switch test due within {budget - (as_of - tested).days} day(s)")

        # Rollback readiness and test coverage.
        rb = f.get("rollback_minutes")
        if crit == "critical":
            if rb is None:
                add("breaking", "rollback-unplanned", fid,
                    "critical flag has no rollback time estimate")
            elif rb > policy["max_rollback_minutes_critical"]:
                add("breaking", "rollback-too-slow", fid,
                    f"rollback takes {rb} minutes, over the "
                    f"{policy['max_rollback_minutes_critical']}-minute critical budget")
        elif crit == "high" and rb is not None \
                and rb > policy["max_rollback_minutes_critical"] * 2:
            add("warning", "rollback-too-slow", fid,
                f"rollback takes {rb} minutes for a high-criticality flag")
        if not f["test_coverage"]:
            if crit in ("high", "critical"):
                add("breaking", "no-test-coverage", fid,
                    f"{crit} flag has no test coverage attestation for "
                    "both flag states")
            elif crit == "medium":
                add("warning", "no-test-coverage", fid,
                    "no test coverage attestation for both flag states")
        if crit in ("high", "critical") and not (f.get("description") or "").strip():
            add("warning", "missing-description", fid,
                f"{crit} flag has no description; on-call cannot tell what it guards")

        if f["status"] == "retiring" and f["rollout_percent"] > 0:
            add("warning", "retiring-still-serving", fid,
                f"marked retiring but still serving {f['rollout_percent']}%; "
                "finish the retirement or reactivate it deliberately")

        # References: kill switch and dependencies must be real and live.
        ks_id = f.get("kill_switch_id")
        if ks_id is not None:
            ks = by_id.get(ks_id)
            if ks is None:
                add("breaking", "kill-switch-missing", fid,
                    f"kill_switch_id {ks_id!r} is not in the inventory")
            elif ks["type"] != "kill_switch":
                add("breaking", "kill-switch-wrong-type", fid,
                    f"kill_switch_id {ks_id!r} is a {ks['type']} flag, not a kill_switch")
            elif ks["status"] != "active":
                add("breaking", "kill-switch-not-active", fid,
                    f"kill switch {ks_id!r} is {ks['status']}, not active")
            elif ks["environment"] != f["environment"]:
                add("breaking", "kill-switch-environment-mismatch", fid,
                    f"kill switch {ks_id!r} is in {ks['environment']}, "
                    f"flag is in {f['environment']}")
            if ks is not None and ks["type"] == "kill_switch" \
                    and crit == "critical" and (
                        ks["owner"] is None or not ks.get("test_coverage", False)):
                add("breaking", "kill-switch-not-ready", fid,
                    f"kill switch {ks_id!r} protecting a critical flag is "
                    "ownerless or lacks test coverage; its own declared "
                    "criticality does not lower the bar")
        for dep_id in f["dependencies"]:
            dep = by_id.get(dep_id)
            if dep is None:
                add("breaking", "dependency-missing", fid,
                    f"depends on {dep_id!r}, which is not in the inventory")
                continue
            if dep["environment"] != f["environment"]:
                add("breaking", "dependency-environment-mismatch", fid,
                    f"dependency {dep_id!r} is in {dep['environment']}, "
                    f"flag is in {f['environment']}")
            if dep["status"] == "retired":
                add("breaking", "dependency-retired", fid,
                    f"depends on retired flag {dep_id!r}")
            elif dep["status"] == "retiring":
                add("warning", "dependency-retiring", fid,
                    f"depends on retiring flag {dep_id!r}; plan the migration")
            dep_exp = dep["_dates"]["expires_on"]
            if dep_exp is not None and dep_exp < as_of and dep["status"] != "retired":
                add("breaking", "dependency-expired", fid,
                    f"depends on expired flag {dep_id!r} (expired {dep_exp})")
            if dep["status"] in ("active", "retiring") \
                    and dep["type"] != "kill_switch" \
                    and f["rollout_percent"] > 0 \
                    and dep["rollout_percent"] < f["rollout_percent"]:
                severity = "breaking" if crit in ("high", "critical") else "warning"
                add(severity, "dependency-behind-rollout", fid,
                    f"rollout {f['rollout_percent']}% exceeds dependency "
                    f"{dep_id!r} at {dep['rollout_percent']}%; users can get "
                    "this flag without the flag it depends on")

    # Exclusive groups: at most one serving flag per segment (empty
    # segment list means everyone, so it overlaps everything).
    groups = {}
    for f in flags:
        if f["status"] in ("active", "retiring") \
                and f["rollout_percent"] > 0 and f.get("exclusive_group"):
            groups.setdefault((f["environment"], fold_name(f["exclusive_group"])), []).append(f)
    for (env, group), members in sorted(groups.items()):
        members = sorted(members, key=lambda x: x["id"])
        conflicts = []
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                seg_a = {fold_name(x) for x in a["target_segments"]}
                seg_b = {fold_name(x) for x in b["target_segments"]}
                overlap = (not seg_a or not seg_b or bool(seg_a & seg_b))
                if overlap:
                    shared = "everyone (unsegmented)" if (not seg_a or not seg_b) \
                        else ", ".join(sorted(seg_a & seg_b))
                    conflicts.append((a["id"], b["id"], shared))
        if len(conflicts) > 20:
            # Pairwise findings would explode quadratically in CI logs;
            # one aggregated finding carries the same verdict.
            involved = sorted({fid for pair in conflicts for fid in pair[:2]})
            add("breaking", "exclusive-group-conflict", involved[0],
                f"exclusive group {group!r} in {env}: {len(conflicts)} "
                f"overlapping flag pairs among {len(involved)} serving "
                f"flags ({', '.join(involved[:10])}"
                f"{', ...' if len(involved) > 10 else ''}); segment them "
                "so only one serves each segment")
        else:
            for a_id, b_id, shared in conflicts:
                add("breaking", "exclusive-group-conflict", a_id,
                    f"exclusive group {group!r} in {env}: {a_id!r} and "
                    f"{b_id!r} both serve overlapping segment(s): {shared}")

    findings.sort(key=lambda x: (0 if x["severity"] == "breaking" else 1,
                                 x["flag"] or "", x["code"]))
    breaking = [x for x in findings if x["severity"] == "breaking"]
    warnings = [x for x in findings if x["severity"] == "warning"]
    live_flags = [f for f in flags if f["status"] != "retired"]
    stale_ids = {x["flag"] for x in findings
                 if x["code"] in ("stale-flag", "flag-expired", "cleanup-overdue")}
    summary = {
        "as_of": as_of.isoformat(),
        "total_flags": len(flags),
        "active": sum(1 for f in flags if f["status"] == "active"),
        "retiring": sum(1 for f in flags if f["status"] == "retiring"),
        "retired": sum(1 for f in flags if f["status"] == "retired"),
        "live_flags": len(live_flags),
        "by_type": {t: sum(1 for f in flags if f["type"] == t) for t in TYPES},
        "breaking": len(breaking),
        "warnings": len(warnings),
        "stale_or_expired_live": len(stale_ids),
        "stale_share_of_live": (
            f"{len(stale_ids)}/{len(live_flags)}" if live_flags else "0/0"),
        "verdict": "FAIL" if breaking else
                   ("PASS_WITH_WARNINGS" if warnings else "PASS"),
    }
    return policy, flags, findings, summary


ACTIONS = {
    "flag-expired": "remove the flag and dead branch, or extend expiry with a dated decision",
    "stale-flag": "remove it or re-justify with a new expiry and owner",
    "cleanup-overdue": "delete the flag and the losing code branch",
    "ownerless-flag": "assign an owning team",
    "missing-kill-switch": "add and test a kill switch before raising rollout",
    "kill-switch-untested": "test the kill switch in a game day and record last_tested_on",
    "rollout-jump": "roll back to the previous step or document an emergency exception",
    "fail-open-permission": "set default_value=false so outages fail closed",
    "dependency-retired": "remove the dependency or restore the dependency flag",
    "dependency-missing": "fix the inventory: add the dependency or drop the reference",
    "exclusive-group-conflict": "segment the flags so only one serves each segment",
    "evaluation-stale": "check telemetry and whether the code path is still reachable",
    "review-overdue": "run the scheduled review and set the next date",
    "retired-but-serving": "set rollout to 0 and remove the flag from code",
}


def build_plan(flags, findings):
    by_id = {f["id"]: f for f in flags}
    per_flag = {}
    for x in findings:
        per_flag.setdefault(x["flag"], []).append(x)
    rows = []
    for fid, items in per_flag.items():
        if fid is None:
            worst = 0 if any(i["severity"] == "breaking" for i in items) else 1
            rows.append({
                "flag": "(policy)", "severity": "breaking" if worst == 0 else "warning",
                "owner": None, "environment": "-", "type": "policy",
                "rollout_percent": 0, "deadline": None,
                "codes": sorted({i["code"] for i in items}),
                "next_action": "restore the weakened policy values or "
                               "record a dated exception; an empty "
                               "inventory proves nothing",
                "_sort": (worst, date.max, "(policy)"),
            })
            continue
        f = by_id[fid]
        worst = 0 if any(i["severity"] == "breaking" for i in items) else 1
        deadline = f["_dates"]["expires_on"] or f["_dates"]["next_review_on"]
        codes = sorted({i["code"] for i in items})
        actions = []
        for code in codes:
            if code in ACTIONS and ACTIONS[code] not in actions:
                actions.append(ACTIONS[code])
        rows.append({
            "flag": fid, "severity": "breaking" if worst == 0 else "warning",
            "owner": mask_owner(f["owner"]),
            "environment": f["environment"], "type": f["type"],
            "rollout_percent": f["rollout_percent"],
            "deadline": deadline.isoformat() if deadline else None,
            "codes": codes,
            "next_action": "; ".join(actions) if actions else
                           "review the findings and record a decision",
            "_sort": (worst, deadline or date.max, fid),
        })
    rows.sort(key=lambda r: r["_sort"])
    for r in rows:
        del r["_sort"]
    return rows


def fingerprint(data):
    """SHA-256 of the semantic inventory: policy with defaults merged,
    flags sorted by id, list fields sorted, declared defaults filled.
    Reordering flags or spelling out a default does not change it;
    any real policy or flag change does."""
    policy = validate_policy(data.get("policy"))
    flags = []
    for raw in data["flags"]:
        flag = {k: v for k, v in raw.items()}
        flag.setdefault("criticality", "medium")
        flag.setdefault("target_segments", [])
        flag.setdefault("dependencies", [])
        flag.setdefault("test_coverage", False)
        flag["target_segments"] = sorted(
            fold_name(x) for x in flag["target_segments"])
        flag["dependencies"] = sorted(flag["dependencies"])
        if flag.get("previous_target_segments") is not None:
            flag["previous_target_segments"] = sorted(
                fold_name(x) for x in flag["previous_target_segments"])
        if flag.get("exclusive_group") is not None:
            flag["exclusive_group"] = fold_name(flag["exclusive_group"])
        # Explicit null and omitted are the same statement.
        flag = {k: v for k, v in flag.items() if v is not None}
        flags.append(flag)
    flags.sort(key=lambda f: f["id"])
    canonical = json.dumps({"policy": policy, "flags": flags},
                           sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class GateArgumentParser(argparse.ArgumentParser):
    """Usage errors exit 1 (gate error), never 2: exit 2 means
    PASS_WITH_WARNINGS, and a typo must not look like a pass."""

    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"GATE ERROR: {message}", file=sys.stderr)
        sys.exit(1)


def main(argv=None):
    parser = GateArgumentParser(
        description="Offline feature-flag rollout gate (read-only).")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "plan", "fingerprint"):
        p = sub.add_parser(name)
        p.add_argument("inventory")
        p.add_argument("--as-of", default=None,
                       help="evaluation date YYYY-MM-DD (default: today)")
        if name != "fingerprint":
            p.add_argument("--json", action="store_true")
            p.add_argument("--fail-on-warning", action="store_true",
                           help="treat warnings as FAIL (exit 3)")
    args = parser.parse_args(argv)
    try:
        as_of = date.today()
        if args.as_of:
            try:
                as_of = date.fromisoformat(args.as_of)
            except ValueError:
                raise GateError(f"--as-of is not a valid date: {args.as_of!r}")
            if as_of.isoformat() != args.as_of:
                raise GateError("--as-of must be YYYY-MM-DD")
        data = load_inventory(args.inventory)
        if args.command == "fingerprint":
            # Validate first: a fingerprint of a malformed inventory is a trap.
            evaluate(data, as_of)
            print(fingerprint(data))
            return 0
        policy, flags, findings, summary = evaluate(data, as_of)
    except GateError as exc:
        print(f"GATE ERROR: {exc}", file=sys.stderr)
        return 1

    if args.fail_on_warning and summary["warnings"] and not summary["breaking"]:
        summary["verdict"] = "FAIL"
    exit_code = 3 if summary["verdict"] == "FAIL" else \
        (2 if summary["verdict"] == "PASS_WITH_WARNINGS" else 0)

    if args.command == "plan":
        rows = build_plan(flags, findings)
        if args.json:
            print(json.dumps({"summary": summary, "plan": rows}, indent=2))
        else:
            print(f"Flag cleanup/rollout plan as of {summary['as_of']} "
                  f"({summary['verdict']}: {summary['breaking']} breaking, "
                  f"{summary['warnings']} warnings, "
                  f"stale {summary['stale_share_of_live']} of live flags)")
            if not rows:
                print("No actions: no findings on any flag or on policy.")
            for r in rows:
                print(f"- [{r['severity']}] {r['flag']} ({r['type']}, "
                      f"{r['environment']}, {r['rollout_percent']}%, "
                      f"owner={r['owner'] or 'NONE'}, "
                      f"deadline={r['deadline'] or 'none'}) "
                      f"{', '.join(r['codes'])} -> {r['next_action']}")
        return exit_code

    if args.json:
        print(json.dumps({"summary": summary, "findings": findings}, indent=2))
    else:
        print(f"{summary['verdict']} as of {summary['as_of']}: "
              f"{summary['total_flags']} flags "
              f"({summary['active']} active, {summary['retiring']} retiring, "
              f"{summary['retired']} retired), {summary['breaking']} breaking, "
              f"{summary['warnings']} warnings, stale/expired "
              f"{summary['stale_share_of_live']} of live flags")
        for x in findings:
            where = x["flag"] or "policy"
            print(f"[{x['severity']}] {where} {x['code']}: {x['message']}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
