#!/usr/bin/env python3
"""Vendor SLA Credit Recovery Guard.

Offline, read-only gate over a normalized JSON export of vendor contracts
and SLA measurement periods. Recomputes availability and service credits
from raw evidence, catches unclaimed/lost credits before claim deadlines,
exclusion abuse, chronic breaches, and exporter inconsistencies.

Exit codes: 0 = clean PASS only; 1 = FAIL / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS; 2 = input/usage error (clean message, never traceback).
No network, no file writes, stdlib only. Not legal advice: contract terms
are user-supplied data and are taken at face value.
"""
import argparse
import hashlib
import json
import re
import secrets
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone, date
from decimal import Decimal, InvalidOperation
from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024
MAX_DEPTH = 100
MAX_VENDORS = 1000
MAX_PERIODS = 10000
MAX_INCIDENTS_PER_PERIOD = 10000
MAX_INCIDENTS_TOTAL = 50000
MAX_EXCLUSIONS_PER_PERIOD = 1000
MAX_TIERS = 100
MAX_REASONS = 100
MAX_WAIVERS = 1000
MAX_CENTS = 10 ** 15
MAX_MINUTES = Decimal(10 * 366 * 24 * 60)  # ten years of minutes
MAX_STRING = 500
MAX_ID = 200

# rule -> (default severity, integrity/unwaivable, description)
RULES = {
    "schema-validation": ("fail", True, "Strict schema violation: unknown/missing field, wrong type (booleans are not numbers), present-but-null where not nullable, or out-of-range value."),
    "empty-export": ("fail", True, "Export has no vendors or no periods; empty proves nothing."),
    "stale-export": ("fail", True, "generated_at is older than the policy maximum export age."),
    "future-export": ("fail", True, "generated_at is in the future beyond the policy tolerance."),
    "duplicate-id": ("fail", True, "Duplicate vendor, period, or incident id; the first copy is kept."),
    "dangling-reference": ("fail", True, "A period references a vendor_id that does not exist."),
    "policy-weakening": ("fail", True, "Policy attempted to weaken a threshold past its hard floor/cap; the effective value was clamped."),
    "unknown-policy-field": ("fail", True, "Embedded policy contains an unknown field."),
    "total-minutes-mismatch": ("fail", True, "total_minutes does not match (end-start) within tolerance."),
    "excluded-exceeds-downtime": ("fail", True, "excluded_minutes exceeds gross downtime_minutes."),
    "downtime-exceeds-total": ("fail", True, "Gross downtime_minutes exceeds total_minutes for the period."),
    "exclusion-sum-mismatch": ("fail", True, "exclusions[] minutes do not sum to excluded_minutes."),
    "exclusion-reason-not-allowed": ("fail", False, "An exclusion reason is not in the vendor's allowed_exclusion_reasons."),
    "exclusion-evidence-missing": ("fail", False, "An exclusion has no evidence_ref (fail when material, warn when small)."),
    "exclusion-abuse": ("warn", False, "Excluded share of gross downtime is above the policy warn/fail threshold."),
    "incident-invalid-interval": ("fail", False, "Incident end is not after its start."),
    "incident-outside-period": ("fail", False, "Incident lies outside the period bounds."),
    "incident-union-mismatch": ("fail", True, "Union duration of counted incidents does not reconcile with effective downtime (or excluded-incident union with excluded_minutes). Overlapping incidents are merged, never double-counted."),
    "incident-counted-excluded": ("fail", False, "A counted incident carries an exclusion_reason, or an excluded incident is counted."),
    "incident-uncounted-unexplained": ("fail", False, "An incident is not counted but carries no exclusion_reason."),
    "missing-incident-evidence": ("warn", False, "Downtime is reported but no incidents were exported, so downtime cannot be reconciled."),
    "tier-gap": ("fail", False, "Availability breached the SLA target but no credit tier applies; the breach is uncompensated under the supplied terms."),
    "tier-duplicate": ("fail", False, "Two credit tiers share the same below_percent."),
    "tier-nonmonotonic": ("fail", False, "A lower availability tier yields a lower credit than a higher availability tier."),
    "tier-above-target": ("warn", False, "A credit tier triggers above the SLA target, paying credit without a breach."),
    "tier-exceeds-cap": ("fail", False, "A tier credit_percent exceeds credit_cap_percent; the cap is applied in recomputation."),
    "tier-credit-over-100": ("fail", False, "A tier credit_percent exceeds 100 percent of the period fee."),
    "missing-credit-tiers": ("warn", False, "Vendor has an SLA target but no credit tiers."),
    "declared-availability-mismatch": ("fail", True, "declared_availability_percent disagrees with recomputation beyond tolerance."),
    "declared-credit-mismatch": ("fail", True, "declared_credit_cents disagrees with recomputed credit."),
    "declared-summary-mismatch": ("fail", True, "declared_summary disagrees with recomputed totals."),
    "lost-credit": ("fail", False, "Credit was owed, never claimed, and the claim deadline has passed; the money is lost under the supplied terms."),
    "claim-deadline-soon": ("warn", False, "Unclaimed credit approaches its claim deadline (fail inside the urgent window)."),
    "claim-owner-missing": ("fail", False, "Vendor has unclaimed credit but no owner to file the claim."),
    "vendor-owner-missing": ("warn", False, "Vendor has no owner recorded."),
    "late-claim": ("fail", False, "Claim was filed after the claim deadline."),
    "under-claimed": ("fail", False, "Claimed/approved amount is less than the credit owed."),
    "stale-claim": ("warn", False, "Filed claim has aged beyond the policy limit without resolution."),
    "approved-uncredited": ("warn", False, "Claim was approved but the credit has not landed (fail when very old)."),
    "short-credit": ("fail", False, "Credited amount is less than the credit owed."),
    "over-credit": ("warn", False, "Claimed/credited amount exceeds the recomputed credit owed."),
    "denied-without-reason": ("fail", False, "Claim was denied with no denial_reason recorded."),
    "claim-denied": ("warn", False, "Claim was denied; the credit is lost unless appealed."),
    "claim-without-credit": ("warn", False, "A claim exists although no credit is owed for the period."),
    "claim-timestamp-invalid": ("fail", False, "Claim timestamp is missing where required, before period end, or in the future."),
    "claim-amount-missing": ("fail", False, "Claim status requires an amount but amount_cents is null."),
    "claim-evidence-missing": ("warn", False, "Filed/approved/credited claim has no evidence_ref."),
    "claim-state-inconsistent": ("warn", False, "Claim fields contradict the claim status (e.g. not_filed with a filed_at)."),
    "chronic-breach": ("warn", False, "Breach count in the chronic-breach window meets the supplied threshold (fail when credits are also unclaimed)."),
    "renewal-notice-risk": ("fail", False, "Auto-renewing contract is inside the renewal-notice window while the vendor is in chronic/repeated breach."),
    "renewal-notice-unknown": ("warn", False, "Auto-renewing contract has no renewal_notice_days recorded."),
    "period-after-contract-end": ("warn", False, "A measurement period starts after the contract end date, or (when the contract does not auto-renew) extends beyond it; fail when credit was claimed for post-contract time under a non-renewing contract."),
    "vendor-without-periods": ("fail", False, "Vendor has no evaluated measurement periods; an unmeasured vendor proves nothing (waivable, e.g. newly signed)."),
    "period-not-ended": ("warn", False, "Period end is after the evaluation instant, so availability/credit are provisional; fail when the period is already in breach against the full window or its claim state implies completion."),
    "overlapping-periods": ("fail", True, "Two periods for the same vendor overlap in time."),
    "measurement-window-mismatch": ("warn", False, "Period length differs from the vendor measurement_window_days by more than a day."),
    "vendor-concentration": ("warn", False, "One vendor accounts for more than the policy share of period fees in its currency."),
    "duplicate-exclusion-reason": ("warn", False, "allowed_exclusion_reasons contains duplicates after normalization."),
    "invalid-waiver": ("fail", True, "Waiver is expired, self-approved (name matching is token-order-insensitive), filler-reasoned, over-long, or references an unknown rule/vendor/period."),
    "waiver-integrity-attempt": ("fail", True, "A waiver attempted to waive an integrity finding; integrity findings are unwaivable."),
    "unused-waiver": ("warn", False, "A valid waiver matched no finding."),
}

# policy field -> (default, hard_min, hard_max, kind)
# Weakening = moving toward the permissive side; values are clamped to the
# hard bound and a policy-weakening finding is emitted. Stricter values are
# accepted as-is (within sanity bounds enforced as input errors for the
# external file / schema findings for embedded policy).
POLICY_SPEC = {
    "max_export_age_days": (Decimal("7"), Decimal("0"), Decimal("30"), "number"),
    "future_tolerance_hours": (Decimal("1"), Decimal("0"), Decimal("24"), "number"),
    "total_minutes_tolerance": (Decimal("2"), Decimal("0"), Decimal("60"), "number"),
    "incident_union_tolerance_minutes": (Decimal("2"), Decimal("0"), Decimal("60"), "number"),
    "declared_availability_tolerance_percent": (Decimal("0.01"), Decimal("0"), Decimal("0.1"), "number"),
    "exclusion_share_warn_percent": (Decimal("50"), Decimal("0"), Decimal("90"), "number"),
    "exclusion_share_fail_percent": (Decimal("80"), Decimal("0"), Decimal("95"), "number"),
    "material_exclusion_minutes": (Decimal("60"), Decimal("0"), Decimal("10080"), "number"),
    "claim_warn_days": (Decimal("14"), Decimal("3"), Decimal("365"), "number"),
    "claim_urgent_days": (Decimal("3"), Decimal("1"), Decimal("90"), "number"),
    "stale_claim_days": (Decimal("30"), Decimal("1"), Decimal("90"), "number"),
    "approved_uncredited_warn_days": (Decimal("14"), Decimal("1"), Decimal("60"), "number"),
    "approved_uncredited_fail_days": (Decimal("45"), Decimal("1"), Decimal("90"), "number"),
    "vendor_concentration_warn_percent": (Decimal("60"), Decimal("1"), Decimal("95"), "number"),
    "renewal_buffer_days": (Decimal("7"), Decimal("0"), Decimal("90"), "number"),
    "waiver_max_days": (Decimal("180"), Decimal("1"), Decimal("365"), "number"),
}
# Fields where a *lower* value is the weakening direction (hard floor binds);
# for all others a *higher* value weakens (hard cap binds).
POLICY_FLOOR_FIELDS = {"claim_warn_days", "claim_urgent_days", "renewal_buffer_days"}


class InputError(Exception):
    pass


def _reject_constant(name):
    raise InputError(f"invalid JSON constant: {name}")


def _parse_float(text):
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise InputError("invalid JSON number")
    if not value.is_finite() or abs(value) > Decimal(10) ** 18:
        raise InputError("JSON number magnitude exceeds plausibility cap")
    return value


def _parse_int(text):
    digits = text.lstrip("-")
    if len(digits) > 18:
        raise InputError("JSON integer magnitude exceeds plausibility cap")
    return int(text)


def _no_dup_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InputError("duplicate JSON object key")
        obj[key] = value
    return obj


def _check_depth_and_surrogates(node, depth=0):
    if depth > MAX_DEPTH:
        raise InputError("JSON nesting exceeds 100 levels")
    if isinstance(node, dict):
        for key, value in node.items():
            _check_string(key)
            _check_depth_and_surrogates(value, depth + 1)
    elif isinstance(node, list):
        for item in node:
            _check_depth_and_surrogates(item, depth + 1)
    elif isinstance(node, str):
        _check_string(node)


def _check_string(text):
    for ch in text:
        if 0xD800 <= ord(ch) <= 0xDFFF:
            raise InputError("lone surrogate in JSON string")


def load_json_file(path):
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise InputError(f"cannot read file: {exc.strerror or exc}")
    if len(raw) > MAX_BYTES:
        raise InputError("input exceeds 5 MB cap")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError("input is not valid UTF-8")
    try:
        data = json.loads(
            text,
            object_pairs_hook=_no_dup_keys,
            parse_float=_parse_float,
            parse_int=_parse_int,
            parse_constant=_reject_constant,
        )
    except InputError:
        raise
    except (json.JSONDecodeError, ValueError, RecursionError):
        raise InputError("invalid JSON")
    _check_depth_and_surrogates(data)
    return data


def parse_timestamp(value):
    """Return aware datetime or None."""
    if not isinstance(value, str):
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
    return dt


def parse_date(value):
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def format_ordinal_date(ordinal):
    """Proleptic Gregorian YYYY-MM-DD for any ordinal (1 == 0001-01-01).

    Unlike date.fromordinal, this also formats ordinals outside
    [date.min, date.max] -- e.g. a claim deadline past 9999-12-31 renders
    as 10000-01-30 and a renewal-notice date before 0001-01-01 renders
    with a zero/negative year -- so extreme-date arithmetic never raises
    OverflowError. Years 0..9999 are zero-padded to four digits.
    """
    # Civil-from-days algorithm (Howard Hinnant), epoch shifted so that
    # ordinal 719163 == 1970-01-01.
    z = ordinal - 719163 + 719468
    era = z // 146097
    doe = z - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    year = yoe + era * 400
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    day = doy - (153 * mp + 2) // 5 + 1
    month = mp + 3 if mp < 10 else mp - 9
    if month <= 2:
        year += 1
    year_text = f"{year:04d}" if year >= 0 else f"-{abs(year):04d}"
    return f"{year_text}-{month:02d}-{day:02d}"


def deadline_sort_key(text):
    """Numeric (year, month, day) for a deadline string, incl. years
    outside 0001..9999 where lexicographic order would be wrong."""
    match = re.fullmatch(r"(-?\d+)-(\d{2})-(\d{2})", text or "")
    if not match:
        return (9999, 12, 31)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value):
    return (isinstance(value, (int, Decimal)) and not isinstance(value, bool))


def as_decimal(value):
    if isinstance(value, Decimal):
        return value
    return Decimal(value)


def dec_str(value):
    """Stable short string for a Decimal."""
    if value == value.to_integral_value():
        return str(int(value))
    return format(value.normalize(), "f")


def norm_reason(text):
    return " ".join(str(text).strip().casefold().split())


def fold_person(text):
    decomposed = unicodedata.normalize("NFKD", str(text))
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    cleaned = re.sub(r"[^0-9a-zA-Z ]+", " ", stripped.casefold())
    return " ".join(cleaned.split())


def _tokens_pair_up(ta, tb):
    """True when two equal-length token lists can be perfectly paired so
    each pair is equal or one side is a single-letter initial of the
    other. Pairing is order-insensitive ("Lee, Sam" == "Sam Lee",
    "Blair E." == "Emma Blair") but full given names must match exactly,
    so distinct people sharing a surname/initial ("Emma Blair" vs
    "Ethan Blair", "Ann Lee" vs "Anna Lee") are never merged. Nicknames
    and diminutives are deliberately not folded ("Samuel Lee" vs
    "Sam Lee" do not match); see docs/protocol.md."""
    if len(ta) != len(tb):
        return False
    if len(ta) > 8:
        # Bound the matching search on hostile many-token names; exact
        # token-multiset equality still applies.
        return sorted(ta) == sorted(tb)
    # Bipartite matching (token counts are tiny); prefer exact pairs.
    used = [False] * len(tb)

    def pair(i):
        if i == len(ta):
            return True
        x = ta[i]
        for exact_only in (True, False):
            for j, y in enumerate(tb):
                if used[j]:
                    continue
                if exact_only:
                    ok = x == y
                else:
                    ok = (len(x) == 1 and y.startswith(x)) or \
                        (len(y) == 1 and x.startswith(y))
                if ok:
                    used[j] = True
                    if pair(i + 1):
                        return True
                    used[j] = False
        return False

    return pair(0)


def persons_match(a, b):
    fa, fb = fold_person(a), fold_person(b)
    if not fa or not fb:
        return False
    if fa == fb or fa.replace(" ", "") == fb.replace(" ", ""):
        return True
    ta, tb = fa.split(), fb.split()
    # Token-order-insensitive full/initial matching: "Sam Lee" matches
    # "Lee Sam" / "Lee, Sam"; "S. Lee" matches "Lee, Sam".
    if _tokens_pair_up(ta, tb):
        return True
    # Surname + initial against a longer full name, either order:
    # "E. Blair" / "Blair, E." vs "Emma Jane Blair". One side must carry
    # the initial form; two full names are handled above and distinct
    # full given names (Emma vs Ethan) never merge here.
    for short, full in ((ta, tb), (tb, ta)):
        long_tokens = [t for t in short if len(t) > 1]
        initials = [t for t in short if len(t) == 1]
        if len(short) == 2 and len(long_tokens) == 1 and len(initials) == 1 \
                and len(full) > 2 and long_tokens[0] in full and \
                any(t != long_tokens[0] and t.startswith(initials[0])
                    for t in full):
            return True
    # Legacy surname + first-initial form for unequal token counts
    # (e.g. middle name present on one side only). Requires an initial
    # on one side or the same first name, so "Emma Blair" vs
    # "Ethan Blair" are not merged.
    if len(ta) >= 2 and len(tb) >= 2:
        def surname_initial(tokens):
            long_tokens = [t for t in tokens if len(t) > 1]
            surname = long_tokens[-1] if long_tokens else None
            initial = tokens[0][0] if tokens[0] else None
            return surname, initial
        sa, ia = surname_initial(ta)
        sb, ib = surname_initial(tb)
        if sa and sa == sb and ia and ib and ia == ib:
            if len(ta[0]) == 1 or len(tb[0]) == 1 or ta[0] == tb[0]:
                return True
    return False


FILLER_REASONS = {
    "ok", "okay", "approved", "approve", "waived", "waiver", "n/a", "na",
    "none", "test", "testing", "business reason", "business reasons",
    "as discussed", "per discussion", "see above", "tbd", "todo", "x",
    "accepted", "accept", "known issue", "not relevant", "irrelevant",
}


def filler_reason(text):
    if not isinstance(text, str):
        return True
    cleaned = " ".join(text.strip().casefold().split())
    if len(cleaned) < 12:
        return True
    if cleaned in FILLER_REASONS:
        return True
    words = cleaned.split()
    if len(set(words)) == 1:
        return True
    return False


class Finding:
    __slots__ = ("rule", "severity", "message", "vendor_id", "period_id",
                 "remediation", "deadline", "cents_at_risk", "currency",
                 "integrity", "waived")

    def __init__(self, rule, message, severity=None, vendor_id=None,
                 period_id=None, remediation="", deadline=None,
                 cents_at_risk=None, currency=None):
        self.rule = rule
        default_sev, integrity, _ = RULES[rule]
        self.severity = severity or default_sev
        self.integrity = integrity
        self.message = message
        self.vendor_id = vendor_id
        self.period_id = period_id
        self.remediation = remediation or "Review and correct the export or the underlying vendor record."
        self.deadline = deadline  # ISO string or None
        self.cents_at_risk = cents_at_risk
        self.currency = currency
        self.waived = False

    def to_dict(self):
        return {
            "rule": self.rule,
            "severity": self.severity,
            "integrity": self.integrity,
            "waived": self.waived,
            "vendor_id": self.vendor_id,
            "period_id": self.period_id,
            "message": self.message,
            "remediation": self.remediation,
            "deadline": self.deadline,
            "cents_at_risk": self.cents_at_risk,
            "currency": self.currency,
        }


TOP_FIELDS = {"generated_at", "vendors", "periods", "policy", "waivers", "declared_summary"}
VENDOR_FIELDS = {
    "id", "name", "service", "currency", "period_fee_cents",
    "sla_target_percent", "measurement_window_days", "credit_tiers",
    "credit_cap_percent", "claim_deadline_days", "allowed_exclusion_reasons",
    "chronic_breach", "owner", "contract_end_date", "auto_renew",
    "renewal_notice_days",
}
TIER_FIELDS = {"below_percent", "credit_percent"}
CHRONIC_FIELDS = {"window_periods", "breach_count"}
PERIOD_FIELDS = {
    "id", "vendor_id", "start", "end", "total_minutes", "downtime_minutes",
    "excluded_minutes", "exclusions", "incidents",
    "declared_availability_percent", "declared_credit_cents", "claim",
}
EXCLUSION_FIELDS = {"reason", "minutes", "evidence_ref"}
INCIDENT_FIELDS = {"id", "start", "end", "counted", "exclusion_reason"}
CLAIM_FIELDS = {"status", "filed_at", "amount_cents", "evidence_ref", "denial_reason"}
CLAIM_STATUSES = {"not_filed", "filed", "approved", "denied", "credited"}
WAIVER_FIELDS = {"rule", "vendor_id", "period_id", "approver", "requested_by",
                 "reason", "expires_at", "approved_at"}
SUMMARY_FIELDS = {"breach_period_count", "total_credit_owed_cents_by_currency",
                  "unclaimed_cents_by_currency"}


class Evaluator:
    def __init__(self, data, external_policy, now, masked=False):
        self.data = data
        self.external_policy = external_policy
        self.now = now
        self.masked = masked
        self.findings = []
        self.skipped = Counter()
        self.skipped_reasons = {}
        self.sensitive = []  # strings to pseudonymize in masked mode
        self.vendors = {}  # id -> vendor dict (valid enough)
        self.vendor_order = []
        self.periods = []  # evaluated period records
        self.policy = {}
        self.attempted_policy = {}
        self.generated_at = None
        self.metrics = {}

    # -- helpers ---------------------------------------------------------
    def add(self, rule, message, **kwargs):
        finding = Finding(rule, message, **kwargs)
        self.findings.append(finding)
        return finding

    def skip(self, check, reason):
        self.skipped[check] += 1
        self.skipped_reasons.setdefault(check, reason)

    def schema(self, message, vendor_id=None, period_id=None):
        return self.add("schema-validation", message, vendor_id=vendor_id,
                        period_id=period_id,
                        remediation="Fix the exporter to match docs/protocol.md exactly; unknown or mistyped fields fail closed.")

    def mark_sensitive(self, value):
        if isinstance(value, str) and value:
            self.sensitive.append(value)

    def check_fields(self, obj, allowed, where, vendor_id=None, period_id=None):
        ok = True
        if not isinstance(obj, dict):
            self.schema(f"{where} must be an object", vendor_id, period_id)
            return False
        for key in obj:
            if key not in allowed:
                self.mark_sensitive(key)
                self.schema(f"{where} has unknown field '{key}'", vendor_id, period_id)
                ok = False
        for key in sorted(allowed):
            if key not in obj:
                self.schema(f"{where} is missing required field '{key}'", vendor_id, period_id)
                ok = False
        return ok

    def valid_string(self, value, where, max_len=MAX_STRING, allow_blank=False,
                     vendor_id=None, period_id=None):
        if not isinstance(value, str):
            self.schema(f"{where} must be a string", vendor_id, period_id)
            return None
        if len(value) > max_len:
            raise InputError(f"{where} exceeds string length cap")
        if not allow_blank and not value.strip():
            self.schema(f"{where} must not be blank", vendor_id, period_id)
            return None
        return value

    def valid_cents(self, value, where, vendor_id=None, period_id=None):
        if not is_int(value):
            self.schema(f"{where} must be an integer number of cents", vendor_id, period_id)
            return None
        if abs(value) > MAX_CENTS:
            raise InputError(f"{where} exceeds cents plausibility cap")
        if value < 0:
            self.schema(f"{where} must not be negative", vendor_id, period_id)
            return None
        return value

    def valid_minutes(self, value, where, vendor_id=None, period_id=None):
        if not is_number(value):
            self.schema(f"{where} must be a number of minutes", vendor_id, period_id)
            return None
        dec = as_decimal(value)
        if abs(dec) > MAX_MINUTES:
            raise InputError(f"{where} exceeds minutes plausibility cap")
        if dec < 0:
            self.schema(f"{where} must not be negative", vendor_id, period_id)
            return None
        if -dec.as_tuple().exponent > 4:
            self.schema(f"{where} has implausible precision", vendor_id, period_id)
            return None
        return dec

    def valid_percent(self, value, where, max_value=Decimal(100),
                      allow_zero=True, vendor_id=None, period_id=None):
        if not is_number(value):
            self.schema(f"{where} must be a number (percent)", vendor_id, period_id)
            return None
        dec = as_decimal(value)
        if abs(dec) > Decimal(10000):
            raise InputError(f"{where} exceeds percent plausibility cap")
        if -dec.as_tuple().exponent > 4:
            self.schema(f"{where} has implausible precision (max 4 decimal places)",
                        vendor_id, period_id)
            return None
        if dec < 0 or (dec == 0 and not allow_zero) or dec > max_value:
            self.schema(f"{where}={dec_str(dec)} is outside the allowed percent range",
                        vendor_id, period_id)
            return None
        return dec

    def valid_int_range(self, value, where, lo, hi, vendor_id=None, period_id=None):
        if not is_int(value):
            self.schema(f"{where} must be an integer", vendor_id, period_id)
            return None
        if value < lo or value > hi:
            self.schema(f"{where}={value} is outside [{lo}, {hi}]", vendor_id, period_id)
            return None
        return value

    # -- policy ----------------------------------------------------------
    def resolve_policy(self):
        embedded = self.data.get("policy")
        attempted = {}
        if embedded is not None:
            if not isinstance(embedded, dict):
                self.schema("policy must be an object")
                embedded = {}
            for key, value in embedded.items():
                if key not in POLICY_SPEC:
                    self.mark_sensitive(key)
                    self.add("unknown-policy-field",
                             f"embedded policy has unknown field '{key}'",
                             remediation="Remove the unknown embedded policy field.")
                else:
                    attempted[key] = value
        if self.external_policy is not None:
            # Unknown external fields are an input error, checked by caller.
            attempted.update(self.external_policy)
        self.attempted_policy = dict(attempted)
        effective = {}
        for key, (default, hard_min, hard_max, _kind) in POLICY_SPEC.items():
            raw = attempted.get(key, default)
            if not is_number(raw):
                if key in (self.external_policy or {}):
                    raise InputError(f"policy field '{key}' must be a number")
                self.schema(f"policy.{key} must be a number")
                raw = default
            value = as_decimal(raw)
            if value < 0 and key not in POLICY_FLOOR_FIELDS:
                if key in (self.external_policy or {}):
                    raise InputError(f"policy field '{key}' is out of range")
                self.schema(f"policy.{key} is out of range")
                value = default
            clamped = value
            if key in POLICY_FLOOR_FIELDS:
                if value < hard_min:
                    clamped = hard_min
            else:
                if value > hard_max:
                    clamped = hard_max
            if clamped != value:
                self.add("policy-weakening",
                         f"policy {key}={dec_str(value)} attempts to weaken past the hard "
                         f"{'floor' if key in POLICY_FLOOR_FIELDS else 'cap'} "
                         f"{dec_str(clamped)}; clamped to {dec_str(clamped)}",
                         remediation=f"Set {key} within the hard bound in docs/protocol.md.")
            effective[key] = clamped
        # Cross-field sanity: urgent <= warn, warn share <= fail share,
        # approved warn <= fail. Violations clamp the stricter side.
        if effective["claim_urgent_days"] > effective["claim_warn_days"]:
            self.add("policy-weakening",
                     "claim_urgent_days exceeds claim_warn_days; urgent clamped to warn window",
                     remediation="Set claim_urgent_days <= claim_warn_days.")
            effective["claim_urgent_days"] = effective["claim_warn_days"]
        if effective["exclusion_share_warn_percent"] > effective["exclusion_share_fail_percent"]:
            self.add("policy-weakening",
                     "exclusion_share_warn_percent exceeds fail percent; warn clamped",
                     remediation="Set exclusion warn percent <= fail percent.")
            effective["exclusion_share_warn_percent"] = effective["exclusion_share_fail_percent"]
        if effective["approved_uncredited_warn_days"] > effective["approved_uncredited_fail_days"]:
            self.add("policy-weakening",
                     "approved_uncredited_warn_days exceeds fail days; warn clamped",
                     remediation="Set approved-uncredited warn days <= fail days.")
            effective["approved_uncredited_warn_days"] = effective["approved_uncredited_fail_days"]
        self.policy = effective

    def pol(self, key):
        return self.policy[key]

    # -- vendors ---------------------------------------------------------
    def load_vendors(self, raw_vendors):
        if len(raw_vendors) > MAX_VENDORS:
            raise InputError("vendors count exceeds plausibility cap")
        for index, raw in enumerate(raw_vendors):
            where = f"vendors[{index}]"
            if not isinstance(raw, dict):
                self.schema(f"{where} must be an object")
                continue
            vid = raw.get("id") if isinstance(raw.get("id"), str) else None
            self.check_fields(raw, VENDOR_FIELDS, where, vendor_id=vid)
            vid = self.valid_string(raw.get("id"), f"{where}.id", MAX_ID)
            if vid is None:
                continue
            self.mark_sensitive(vid)
            if vid in self.vendors:
                self.add("duplicate-id", f"duplicate vendor id '{vid}'; first copy kept",
                         vendor_id=vid,
                         remediation="Emit each vendor once with a unique id.")
                continue
            name = self.valid_string(raw.get("name"), f"{where}.name", vendor_id=vid)
            service = self.valid_string(raw.get("service"), f"{where}.service", vendor_id=vid)
            self.mark_sensitive(name)
            self.mark_sensitive(service)
            currency = raw.get("currency")
            if not (isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency)):
                self.schema(f"{where}.currency must be a 3-letter ISO code", vendor_id=vid)
                currency = None
            fee = self.valid_cents(raw.get("period_fee_cents"),
                                   f"{where}.period_fee_cents", vendor_id=vid)
            target = self.valid_percent(raw.get("sla_target_percent"),
                                        f"{where}.sla_target_percent",
                                        allow_zero=False, vendor_id=vid)
            window = self.valid_int_range(raw.get("measurement_window_days"),
                                          f"{where}.measurement_window_days",
                                          1, 3660, vendor_id=vid)
            tiers = self.load_tiers(raw.get("credit_tiers"), where, vid, target)
            cap_raw = raw.get("credit_cap_percent")
            cap = None
            if cap_raw is not None:
                cap = self.valid_percent(cap_raw, f"{where}.credit_cap_percent",
                                         max_value=Decimal(1000), vendor_id=vid)
            deadline_days = self.valid_int_range(raw.get("claim_deadline_days"),
                                                 f"{where}.claim_deadline_days",
                                                 0, 3650, vendor_id=vid)
            reasons = self.load_reasons(raw.get("allowed_exclusion_reasons"), where, vid)
            chronic = self.load_chronic(raw.get("chronic_breach"), where, vid)
            owner_raw = raw.get("owner")
            owner = None
            if owner_raw is not None:
                owner = self.valid_string(owner_raw, f"{where}.owner", vendor_id=vid)
                self.mark_sensitive(owner)
            contract_end = None
            if raw.get("contract_end_date") is not None:
                contract_end = parse_date(raw.get("contract_end_date"))
                if contract_end is None:
                    self.schema(f"{where}.contract_end_date must be a YYYY-MM-DD date",
                                vendor_id=vid)
            auto_renew = raw.get("auto_renew")
            if not isinstance(auto_renew, bool):
                self.schema(f"{where}.auto_renew must be a boolean", vendor_id=vid)
                auto_renew = False
            notice = None
            if raw.get("renewal_notice_days") is not None:
                notice = self.valid_int_range(raw.get("renewal_notice_days"),
                                              f"{where}.renewal_notice_days",
                                              0, 3650, vendor_id=vid)
            vendor = {
                "id": vid, "name": name, "service": service, "currency": currency,
                "period_fee_cents": fee, "sla_target_percent": target,
                "measurement_window_days": window, "credit_tiers": tiers,
                "credit_cap_percent": cap, "claim_deadline_days": deadline_days,
                "allowed_reasons_norm": reasons, "chronic_breach": chronic,
                "owner": owner, "contract_end_date": contract_end,
                "auto_renew": auto_renew, "renewal_notice_days": notice,
            }
            self.vendors[vid] = vendor
            self.vendor_order.append(vid)
            # Tier table sanity that does not need periods.
            self.check_tier_table(vendor)
            if not tiers:
                self.add("missing-credit-tiers",
                         f"vendor '{vid}' has an SLA target but no credit tiers",
                         vendor_id=vid,
                         remediation="Add the contractual credit tiers to the export, or record that breaches carry no credit.")
            if owner is None:
                self.add("vendor-owner-missing",
                         f"vendor '{vid}' has no owner recorded",
                         vendor_id=vid,
                         remediation="Assign an owner who files SLA credit claims.")
            if auto_renew and notice is None:
                self.add("renewal-notice-unknown",
                         f"vendor '{vid}' auto-renews but renewal_notice_days is null",
                         vendor_id=vid,
                         remediation="Record the contractual renewal notice period.")

    def load_tiers(self, raw, where, vid, target):
        tiers = []
        if not isinstance(raw, list):
            self.schema(f"{where}.credit_tiers must be a list", vendor_id=vid)
            return tiers
        if len(raw) > MAX_TIERS:
            raise InputError("credit_tiers count exceeds plausibility cap")
        for i, tier in enumerate(raw):
            tw = f"{where}.credit_tiers[{i}]"
            if not isinstance(tier, dict):
                self.schema(f"{tw} must be an object", vendor_id=vid)
                continue
            self.check_fields(tier, TIER_FIELDS, tw, vendor_id=vid)
            below = self.valid_percent(tier.get("below_percent"), f"{tw}.below_percent",
                                       allow_zero=False, vendor_id=vid)
            credit = self.valid_percent(tier.get("credit_percent"), f"{tw}.credit_percent",
                                        max_value=Decimal(1000), vendor_id=vid)
            if below is not None and credit is not None:
                tiers.append({"below_percent": below, "credit_percent": credit})
        return tiers

    def check_tier_table(self, vendor):
        vid = vendor["id"]
        tiers = vendor["credit_tiers"]
        seen = {}
        for tier in tiers:
            key = tier["below_percent"]
            if key in seen:
                self.add("tier-duplicate",
                         f"vendor '{vid}' has duplicate credit tier below_percent={dec_str(key)}",
                         vendor_id=vid,
                         remediation="Merge duplicate tiers, keeping the contractual credit.")
            seen[key] = tier
            if tier["credit_percent"] > 100:
                self.add("tier-credit-over-100",
                         f"vendor '{vid}' tier below {dec_str(key)}% pays "
                         f"{dec_str(tier['credit_percent'])}% of the fee (>100%)",
                         vendor_id=vid,
                         remediation="Correct the tier credit_percent from the contract.")
            cap = vendor["credit_cap_percent"]
            if cap is not None and tier["credit_percent"] > cap:
                self.add("tier-exceeds-cap",
                         f"vendor '{vid}' tier below {dec_str(key)}% pays "
                         f"{dec_str(tier['credit_percent'])}% above the cap "
                         f"{dec_str(cap)}%; cap applied in recomputation",
                         vendor_id=vid,
                         remediation="Align the tier table with the contractual cap.")
            target = vendor["sla_target_percent"]
            if target is not None and key > target:
                self.add("tier-above-target",
                         f"vendor '{vid}' tier below {dec_str(key)}% triggers above the "
                         f"SLA target {dec_str(target)}%, paying credit without a breach",
                         vendor_id=vid,
                         remediation="Verify the tier threshold against the contract.")
        ordered = sorted(tiers, key=lambda t: t["below_percent"], reverse=True)
        for higher, lower in zip(ordered, ordered[1:]):
            if lower["credit_percent"] < higher["credit_percent"]:
                self.add("tier-nonmonotonic",
                         f"vendor '{vid}' tier below {dec_str(lower['below_percent'])}% pays "
                         f"{dec_str(lower['credit_percent'])}%, less than tier below "
                         f"{dec_str(higher['below_percent'])}% paying "
                         f"{dec_str(higher['credit_percent'])}%",
                         vendor_id=vid,
                         remediation="Credit must not decrease as availability worsens; fix the tier table.")

    def load_reasons(self, raw, where, vid):
        reasons = set()
        if not isinstance(raw, list):
            self.schema(f"{where}.allowed_exclusion_reasons must be a list", vendor_id=vid)
            return reasons
        if len(raw) > MAX_REASONS:
            raise InputError("allowed_exclusion_reasons count exceeds plausibility cap")
        for i, reason in enumerate(raw):
            text = self.valid_string(reason, f"{where}.allowed_exclusion_reasons[{i}]",
                                     vendor_id=vid)
            if text is None:
                continue
            self.mark_sensitive(text)
            normalized = norm_reason(text)
            if normalized in reasons:
                self.add("duplicate-exclusion-reason",
                         f"vendor '{vid}' allowed_exclusion_reasons duplicates '{text}' after normalization",
                         vendor_id=vid,
                         remediation="Deduplicate allowed exclusion reasons.")
            reasons.add(normalized)
        return reasons

    def load_chronic(self, raw, where, vid):
        if raw is None:
            return None
        if not isinstance(raw, dict):
            self.schema(f"{where}.chronic_breach must be an object or null", vendor_id=vid)
            return None
        self.check_fields(raw, CHRONIC_FIELDS, f"{where}.chronic_breach", vendor_id=vid)
        window = self.valid_int_range(raw.get("window_periods"),
                                      f"{where}.chronic_breach.window_periods",
                                      1, 100, vendor_id=vid)
        count = self.valid_int_range(raw.get("breach_count"),
                                     f"{where}.chronic_breach.breach_count",
                                     1, 100, vendor_id=vid)
        if window is None or count is None:
            return None
        if count > window:
            self.schema(f"{where}.chronic_breach.breach_count exceeds window_periods",
                        vendor_id=vid)
            return None
        return {"window_periods": window, "breach_count": count}

    # -- periods ---------------------------------------------------------
    def load_periods(self, raw_periods):
        if len(raw_periods) > MAX_PERIODS:
            raise InputError("periods count exceeds plausibility cap")
        seen_ids = set()
        total_incidents = 0
        for index, raw in enumerate(raw_periods):
            where = f"periods[{index}]"
            if not isinstance(raw, dict):
                self.schema(f"{where} must be an object")
                continue
            pid = raw.get("id") if isinstance(raw.get("id"), str) else None
            vid = raw.get("vendor_id") if isinstance(raw.get("vendor_id"), str) else None
            self.check_fields(raw, PERIOD_FIELDS, where, vendor_id=vid, period_id=pid)
            pid = self.valid_string(raw.get("id"), f"{where}.id", MAX_ID)
            if pid is None:
                continue
            self.mark_sensitive(pid)
            if pid in seen_ids:
                self.add("duplicate-id", f"duplicate period id '{pid}'; first copy kept",
                         vendor_id=vid, period_id=pid,
                         remediation="Emit each period once with a unique id.")
                continue
            seen_ids.add(pid)
            vid = self.valid_string(raw.get("vendor_id"), f"{where}.vendor_id",
                                    MAX_ID, period_id=pid)
            if vid is None:
                continue
            self.mark_sensitive(vid)
            vendor = self.vendors.get(vid)
            if vendor is None:
                self.add("dangling-reference",
                         f"period '{pid}' references unknown vendor '{vid}'",
                         vendor_id=vid, period_id=pid,
                         remediation="Export the vendor contract or fix vendor_id.")
                continue
            start = parse_timestamp(raw.get("start"))
            end = parse_timestamp(raw.get("end"))
            if start is None:
                self.schema(f"{where}.start must be a timezone-aware ISO timestamp",
                            vendor_id=vid, period_id=pid)
            if end is None:
                self.schema(f"{where}.end must be a timezone-aware ISO timestamp",
                            vendor_id=vid, period_id=pid)
            if start is None or end is None:
                continue
            if end <= start:
                self.schema(f"{where}.end must be after start", vendor_id=vid, period_id=pid)
                continue
            total = self.valid_minutes(raw.get("total_minutes"), f"{where}.total_minutes",
                                       vid, pid)
            downtime = self.valid_minutes(raw.get("downtime_minutes"),
                                          f"{where}.downtime_minutes", vid, pid)
            excluded = self.valid_minutes(raw.get("excluded_minutes"),
                                          f"{where}.excluded_minutes", vid, pid)
            if total is None or downtime is None or excluded is None:
                continue
            if total <= 0:
                self.schema(f"{where}.total_minutes must be positive", vid, pid)
                continue
            exclusions = self.load_exclusions(raw.get("exclusions"), where, vid, pid)
            incidents, n_inc = self.load_incidents(raw.get("incidents"), where, vid, pid)
            total_incidents += n_inc
            if total_incidents > MAX_INCIDENTS_TOTAL:
                raise InputError("incidents count exceeds plausibility cap")
            declared_avail = None
            if raw.get("declared_availability_percent") is not None:
                declared_avail = self.valid_percent(
                    raw.get("declared_availability_percent"),
                    f"{where}.declared_availability_percent", vendor_id=vid, period_id=pid)
            declared_credit = None
            if raw.get("declared_credit_cents") is not None:
                declared_credit = self.valid_cents(raw.get("declared_credit_cents"),
                                                   f"{where}.declared_credit_cents", vid, pid)
            claim = self.load_claim(raw.get("claim"), where, vid, pid)
            record = {
                "id": pid, "vendor_id": vid, "vendor": vendor,
                "start": start, "end": end, "total_minutes": total,
                "downtime_minutes": downtime, "excluded_minutes": excluded,
                "exclusions": exclusions, "incidents": incidents,
                "declared_availability_percent": declared_avail,
                "declared_credit_cents": declared_credit, "claim": claim,
            }
            self.periods.append(record)

    def load_exclusions(self, raw, where, vid, pid):
        exclusions = []
        if not isinstance(raw, list):
            self.schema(f"{where}.exclusions must be a list", vid, pid)
            return exclusions
        if len(raw) > MAX_EXCLUSIONS_PER_PERIOD:
            raise InputError("exclusions count exceeds plausibility cap")
        for i, item in enumerate(raw):
            ew = f"{where}.exclusions[{i}]"
            if not isinstance(item, dict):
                self.schema(f"{ew} must be an object", vid, pid)
                continue
            self.check_fields(item, EXCLUSION_FIELDS, ew, vid, pid)
            reason = self.valid_string(item.get("reason"), f"{ew}.reason", vendor_id=vid, period_id=pid)
            minutes = self.valid_minutes(item.get("minutes"), f"{ew}.minutes", vid, pid)
            evidence = item.get("evidence_ref")
            if evidence is not None:
                evidence = self.valid_string(evidence, f"{ew}.evidence_ref",
                                             vendor_id=vid, period_id=pid)
                self.mark_sensitive(evidence)
            if reason is not None:
                self.mark_sensitive(reason)
            if reason is not None and minutes is not None:
                exclusions.append({"reason": reason, "minutes": minutes,
                                   "evidence_ref": evidence})
        return exclusions

    def load_incidents(self, raw, where, vid, pid):
        incidents = []
        if not isinstance(raw, list):
            self.schema(f"{where}.incidents must be a list", vid, pid)
            return incidents, 0
        if len(raw) > MAX_INCIDENTS_PER_PERIOD:
            raise InputError("incidents per period exceeds plausibility cap")
        seen = set()
        for i, item in enumerate(raw):
            iw = f"{where}.incidents[{i}]"
            if not isinstance(item, dict):
                self.schema(f"{iw} must be an object", vid, pid)
                continue
            self.check_fields(item, INCIDENT_FIELDS, iw, vid, pid)
            iid = self.valid_string(item.get("id"), f"{iw}.id", MAX_ID, vendor_id=vid, period_id=pid)
            if iid is not None:
                self.mark_sensitive(iid)
                if iid in seen:
                    self.add("duplicate-id",
                             f"duplicate incident id '{iid}' in period '{pid}'; first copy kept",
                             vendor_id=vid, period_id=pid,
                             remediation="Emit each incident once per period.")
                    continue
                seen.add(iid)
            start = parse_timestamp(item.get("start"))
            end = parse_timestamp(item.get("end"))
            if start is None or end is None:
                self.schema(f"{iw}.start/end must be timezone-aware ISO timestamps", vid, pid)
                continue
            counted = item.get("counted")
            if not isinstance(counted, bool):
                self.schema(f"{iw}.counted must be a boolean", vid, pid)
                continue
            reason = item.get("exclusion_reason")
            if reason is not None:
                reason = self.valid_string(reason, f"{iw}.exclusion_reason",
                                           vendor_id=vid, period_id=pid)
                self.mark_sensitive(reason)
            incidents.append({"id": iid, "start": start, "end": end,
                              "counted": counted, "exclusion_reason": reason})
        return incidents, len(raw)

    def load_claim(self, raw, where, vid, pid):
        claim = {"status": None, "filed_at": None, "amount_cents": None,
                 "evidence_ref": None, "denial_reason": None}
        if not isinstance(raw, dict):
            self.schema(f"{where}.claim must be an object", vid, pid)
            return claim
        self.check_fields(raw, CLAIM_FIELDS, f"{where}.claim", vid, pid)
        status = raw.get("status")
        if status not in CLAIM_STATUSES:
            self.schema(f"{where}.claim.status must be one of {sorted(CLAIM_STATUSES)}", vid, pid)
        else:
            claim["status"] = status
        if raw.get("filed_at") is not None:
            filed = parse_timestamp(raw.get("filed_at"))
            if filed is None:
                self.schema(f"{where}.claim.filed_at must be a timezone-aware ISO timestamp", vid, pid)
            claim["filed_at"] = filed
        if raw.get("amount_cents") is not None:
            claim["amount_cents"] = self.valid_cents(raw.get("amount_cents"),
                                                     f"{where}.claim.amount_cents", vid, pid)
        for field in ("evidence_ref", "denial_reason"):
            if raw.get(field) is not None:
                value = self.valid_string(raw.get(field), f"{where}.claim.{field}",
                                          vendor_id=vid, period_id=pid)
                claim[field] = value
                self.mark_sensitive(value)
        return claim

    # -- per-period checks ----------------------------------------------
    @staticmethod
    def union_minutes(intervals):
        """Merge (start,end) datetimes; return (union_minutes Decimal, naive sum)."""
        if not intervals:
            return Decimal(0), Decimal(0)
        spans = sorted(intervals)
        naive = sum(Decimal(str((e - s).total_seconds())) / 60 for s, e in spans)
        merged = []
        cur_s, cur_e = spans[0]
        for s, e in spans[1:]:
            if s <= cur_e:
                cur_e = max(cur_e, e)
            else:
                merged.append((cur_s, cur_e))
                cur_s, cur_e = s, e
        merged.append((cur_s, cur_e))
        union = sum(Decimal(str((e - s).total_seconds())) / 60 for s, e in merged)
        return union, naive

    def evaluate_period(self, rec):
        vendor = rec["vendor"]
        vid, pid = rec["vendor_id"], rec["id"]
        currency = vendor["currency"]
        total, downtime, excluded = (rec["total_minutes"], rec["downtime_minutes"],
                                     rec["excluded_minutes"])
        # total vs wall clock
        wall = Decimal(str((rec["end"] - rec["start"]).total_seconds())) / 60
        if abs(total - wall) > self.pol("total_minutes_tolerance"):
            self.add("total-minutes-mismatch",
                     f"period '{pid}' total_minutes={dec_str(total)} but end-start is "
                     f"{dec_str(wall)} minutes (tolerance {dec_str(self.pol('total_minutes_tolerance'))})",
                     vendor_id=vid, period_id=pid,
                     remediation="Recompute total_minutes from the period bounds.")
        if vendor["measurement_window_days"] is not None:
            window_minutes = Decimal(vendor["measurement_window_days"] * 1440)
            if abs(wall - window_minutes) > 1440:
                self.add("measurement-window-mismatch",
                         f"period '{pid}' spans {dec_str(wall / 1440)} days but vendor "
                         f"'{vid}' measurement_window_days={vendor['measurement_window_days']}",
                         vendor_id=vid, period_id=pid,
                         remediation="Align the period with the contractual measurement window.")
        if vendor["contract_end_date"] is not None:
            contract_end = vendor["contract_end_date"]
            claim_status = rec["claim"]["status"]
            credit_claimed = claim_status in ("filed", "approved", "denied", "credited")
            # A period ending at midnight at the start of the day after
            # contract_end covers the contract's last day exactly and
            # does not extend beyond it.
            end_day_diff = rec["end"].date().toordinal() - contract_end.toordinal()
            extends_beyond = end_day_diff > 1 or (
                end_day_diff == 1 and (rec["end"].hour, rec["end"].minute,
                                       rec["end"].second, rec["end"].microsecond) != (0, 0, 0, 0))
            if rec["start"].date() > contract_end:
                self.add("period-after-contract-end",
                         f"period '{pid}' starts {rec['start'].date().isoformat()} after contract "
                         f"end {contract_end.isoformat()} for vendor '{vid}'"
                         + (" and credit was claimed for post-contract time under a "
                            "non-renewing contract" if credit_claimed and not vendor["auto_renew"] else ""),
                         severity="fail" if credit_claimed and not vendor["auto_renew"] else "warn",
                         vendor_id=vid, period_id=pid,
                         remediation="Confirm whether the contract renewed or the period is erroneous.")
            elif extends_beyond and not vendor["auto_renew"]:
                self.add("period-after-contract-end",
                         f"period '{pid}' extends beyond contract end "
                         f"{contract_end.isoformat()} for vendor '{vid}' (period ends "
                         f"{rec['end'].date().isoformat()}, contract does not auto-renew)"
                         + (" and credit was claimed for post-contract time" if credit_claimed else ""),
                         severity="fail" if credit_claimed else "warn",
                         vendor_id=vid, period_id=pid,
                         remediation="Confirm whether the contract was extended/renewed, split the period at the contract end, or withdraw any claim for post-contract time.")
        if downtime > total:
            self.add("downtime-exceeds-total",
                     f"period '{pid}' downtime_minutes={dec_str(downtime)} exceeds "
                     f"total_minutes={dec_str(total)}",
                     vendor_id=vid, period_id=pid,
                     remediation="Gross downtime cannot exceed the period length; fix the export.")
        if excluded > downtime:
            self.add("excluded-exceeds-downtime",
                     f"period '{pid}' excluded_minutes={dec_str(excluded)} exceeds gross "
                     f"downtime_minutes={dec_str(downtime)}",
                     vendor_id=vid, period_id=pid,
                     remediation="Excluded minutes are a subset of gross downtime; fix the export.")
        # exclusions list
        excl_sum = sum((e["minutes"] for e in rec["exclusions"]), Decimal(0))
        if excl_sum != excluded:
            self.add("exclusion-sum-mismatch",
                     f"period '{pid}' exclusions sum to {dec_str(excl_sum)} minutes but "
                     f"excluded_minutes={dec_str(excluded)}",
                     vendor_id=vid, period_id=pid,
                     remediation="Itemize every excluded minute in exclusions[] with a reason.")
        material = self.pol("material_exclusion_minutes")
        for excl in rec["exclusions"]:
            if norm_reason(excl["reason"]) not in vendor["allowed_reasons_norm"]:
                self.add("exclusion-reason-not-allowed",
                         f"period '{pid}' exclusion reason '{excl['reason']}' "
                         f"({dec_str(excl['minutes'])} min) is not in vendor '{vid}' "
                         f"allowed_exclusion_reasons",
                         vendor_id=vid, period_id=pid,
                         remediation=f"Demand the contractual basis for excluding {dec_str(excl['minutes'])} minutes as '{excl['reason']}', or count them as downtime.")
            if not excl["evidence_ref"]:
                is_material = excl["minutes"] >= material or excluded >= material
                self.add("exclusion-evidence-missing",
                         f"period '{pid}' exclusion '{excl['reason']}' "
                         f"({dec_str(excl['minutes'])} min) has no evidence_ref",
                         severity="fail" if is_material else "warn",
                         vendor_id=vid, period_id=pid,
                         remediation=f"Demand evidence for the '{excl['reason']}' exclusion in period '{pid}'.")
        if downtime > 0:
            share = (excluded * 100) / downtime
            if share > self.pol("exclusion_share_fail_percent"):
                self.add("exclusion-abuse",
                         f"period '{pid}' excludes {dec_str(share.quantize(Decimal('0.01')))}% of "
                         f"gross downtime, above the fail threshold "
                         f"{dec_str(self.pol('exclusion_share_fail_percent'))}%",
                         severity="fail", vendor_id=vid, period_id=pid,
                         remediation="Audit every exclusion in this period against the contract before accepting the availability figure.")
            elif share > self.pol("exclusion_share_warn_percent"):
                self.add("exclusion-abuse",
                         f"period '{pid}' excludes {dec_str(share.quantize(Decimal('0.01')))}% of "
                         f"gross downtime, above the warn threshold "
                         f"{dec_str(self.pol('exclusion_share_warn_percent'))}%",
                         severity="warn", vendor_id=vid, period_id=pid,
                         remediation="Spot-check the exclusions in this period against the contract.")
        else:
            self.skip("exclusion-share", "no gross downtime in period")
        # incidents
        self.check_incidents(rec)
        # availability + credit
        effective = downtime - excluded
        availability = Decimal(100) * (total - effective) / total
        rec["effective_downtime_minutes"] = effective
        rec["availability_percent"] = availability
        target = vendor["sla_target_percent"]
        breach = target is not None and availability < target
        rec["breach"] = breach
        credit_cents, credit_percent = self.compute_credit(rec, availability, breach)
        rec["credit_owed_cents"] = credit_cents
        rec["credit_percent"] = credit_percent
        # declared cross-checks
        if rec["declared_availability_percent"] is None:
            self.skip("declared-availability", "declared_availability_percent is null")
        elif abs(rec["declared_availability_percent"] - availability) > self.pol("declared_availability_tolerance_percent"):
            self.add("declared-availability-mismatch",
                     f"period '{pid}' declared availability "
                     f"{dec_str(rec['declared_availability_percent'])}% but recomputed "
                     f"{dec_str(availability.quantize(Decimal('0.0001')))}%",
                     vendor_id=vid, period_id=pid,
                     remediation="The exporter disagrees with raw evidence; fix the exporter and re-export.")
        if rec["declared_credit_cents"] is None:
            self.skip("declared-credit", "declared_credit_cents is null")
        elif credit_cents is not None and rec["declared_credit_cents"] != credit_cents:
            self.add("declared-credit-mismatch",
                     f"period '{pid}' declared credit {rec['declared_credit_cents']} cents "
                     f"but recomputed {credit_cents} cents",
                     vendor_id=vid, period_id=pid, cents_at_risk=abs(credit_cents - rec["declared_credit_cents"]),
                     currency=currency,
                     remediation="The exporter disagrees with recomputation; fix the exporter and re-export.")
        rec["ended"] = rec["end"] <= self.now
        if not rec["ended"]:
            claim_status = rec["claim"]["status"]
            claimed = claim_status in ("filed", "approved", "denied", "credited")
            # Availability is computed against the full window, so a
            # breach already visible cannot heal: effective downtime
            # can only grow. A claim state beyond not_filed likewise
            # implies the period completed. Either fails; a merely
            # incomplete period warns. Never a clean PASS.
            severity = "fail" if (breach or claimed) else "warn"
            reasons = []
            if breach:
                reasons.append("already in breach against the full measurement window")
            if claimed:
                reasons.append(f"claim status '{claim_status}' implies the period completed")
            phase = "has not ended" if rec["start"] <= self.now else "has not started"
            self.add("period-not-ended",
                     f"period '{pid}' {phase}: end {rec['end'].isoformat()} is after "
                     f"evaluation time {self.now.isoformat()}; availability and credit "
                     f"are provisional"
                     + (f" ({'; '.join(reasons)})" if reasons else ""),
                     severity=severity, vendor_id=vid, period_id=pid,
                     cents_at_risk=credit_cents if (breach or claimed) else None,
                     currency=currency,
                     remediation="Export only completed measurement periods, or wait until this period closes before relying on its availability/credit; do not claim credit for an unfinished period.")
        self.check_claim(rec)

    def check_incidents(self, rec):
        vid, pid = rec["vendor_id"], rec["id"]
        incidents = rec["incidents"]
        downtime, excluded = rec["downtime_minutes"], rec["excluded_minutes"]
        effective = downtime - excluded
        if not incidents:
            if downtime > 0:
                self.add("missing-incident-evidence",
                         f"period '{pid}' reports {dec_str(downtime)} downtime minutes but "
                         f"exports no incidents",
                         vendor_id=vid, period_id=pid,
                         remediation="Export the incident list so downtime can be reconciled.")
                self.skip("incident-reconciliation", "no incidents exported for period with downtime")
            else:
                self.skip("incident-reconciliation", "no downtime and no incidents")
            rec["incident_union_minutes"] = None
            rec["incident_naive_minutes"] = None
            return
        counted_intervals, excluded_intervals = [], []
        for inc in incidents:
            if inc["end"] <= inc["start"]:
                self.add("incident-invalid-interval",
                         f"incident '{inc['id']}' in period '{pid}' ends at or before it starts",
                         vendor_id=vid, period_id=pid,
                         remediation="Fix the incident timestamps.")
                continue
            if inc["start"] < rec["start"] or inc["end"] > rec["end"]:
                self.add("incident-outside-period",
                         f"incident '{inc['id']}' in period '{pid}' lies outside the period bounds",
                         vendor_id=vid, period_id=pid,
                         remediation="Clip or reassign the incident to the correct period.")
            if inc["counted"] and inc["exclusion_reason"]:
                self.add("incident-counted-excluded",
                         f"incident '{inc['id']}' in period '{pid}' is counted but carries "
                         f"exclusion_reason '{inc['exclusion_reason']}'",
                         vendor_id=vid, period_id=pid,
                         remediation="Decide whether the incident counts toward downtime; it cannot be both.")
            if not inc["counted"] and not inc["exclusion_reason"]:
                self.add("incident-uncounted-unexplained",
                         f"incident '{inc['id']}' in period '{pid}' is not counted and has no exclusion_reason",
                         vendor_id=vid, period_id=pid,
                         remediation="Record why the incident is excluded, or count it.")
            if not inc["counted"] and inc["exclusion_reason"] and \
                    norm_reason(inc["exclusion_reason"]) not in rec["vendor"]["allowed_reasons_norm"]:
                self.add("exclusion-reason-not-allowed",
                         f"incident '{inc['id']}' in period '{pid}' exclusion reason "
                         f"'{inc['exclusion_reason']}' is not allowed for vendor '{vid}'",
                         vendor_id=vid, period_id=pid,
                         remediation="Demand the contractual basis for this exclusion.")
            if inc["counted"]:
                counted_intervals.append((inc["start"], inc["end"]))
            else:
                excluded_intervals.append((inc["start"], inc["end"]))
        union, naive = self.union_minutes(counted_intervals)
        rec["incident_union_minutes"] = union
        rec["incident_naive_minutes"] = naive
        tol = self.pol("incident_union_tolerance_minutes")
        if abs(union - effective) > tol:
            self.add("incident-union-mismatch",
                     f"period '{pid}' counted incidents union to {dec_str(union)} minutes "
                     f"(naive sum {dec_str(naive)}, overlaps merged) but effective downtime "
                     f"(downtime {dec_str(downtime)} - excluded {dec_str(excluded)}) is "
                     f"{dec_str(effective)} minutes",
                     vendor_id=vid, period_id=pid,
                     remediation="Reconcile incident durations with reported downtime; overlaps must not double-count.")
        if excluded_intervals:
            ex_union, ex_naive = self.union_minutes(excluded_intervals)
            if abs(ex_union - excluded) > tol:
                self.add("incident-union-mismatch",
                         f"period '{pid}' excluded incidents union to {dec_str(ex_union)} minutes "
                         f"(naive sum {dec_str(ex_naive)}) but excluded_minutes={dec_str(excluded)}",
                         vendor_id=vid, period_id=pid,
                         remediation="Reconcile excluded incident durations with excluded_minutes.")
        else:
            self.skip("excluded-incident-reconciliation", "no excluded incidents in period")

    def compute_credit(self, rec, availability, breach):
        vendor = rec["vendor"]
        vid, pid = rec["vendor_id"], rec["id"]
        if vendor["period_fee_cents"] is None or vendor["sla_target_percent"] is None:
            self.skip("credit-recomputation", "vendor fee or SLA target invalid")
            return None, None
        applicable = [t for t in vendor["credit_tiers"] if availability < t["below_percent"]]
        if not breach:
            # A tier above target may still pay; that is flagged tier-above-target
            # and the credit is real under supplied terms.
            if not applicable:
                return 0, Decimal(0)
        if breach and not applicable:
            self.add("tier-gap",
                     f"period '{pid}' availability {dec_str(availability.quantize(Decimal('0.0001')))}% "
                     f"breached target {dec_str(vendor['sla_target_percent'])}% but no credit tier applies",
                     vendor_id=vid, period_id=pid,
                     remediation="The supplied terms leave this breach uncompensated; renegotiate or record the gap explicitly.")
            return 0, Decimal(0)
        if not applicable:
            return 0, Decimal(0)
        best = max(applicable, key=lambda t: t["credit_percent"])
        credit_percent = best["credit_percent"]
        cap = vendor["credit_cap_percent"]
        if cap is not None:
            credit_percent = min(credit_percent, cap)
        # Exact integer math: percent has <=4 dp, scale by 10^4.
        scaled = int((credit_percent * 10000).to_integral_value())
        fee = vendor["period_fee_cents"]
        credit_cents = (fee * scaled + 500000) // 1000000  # half-up
        return credit_cents, credit_percent

    def check_claim(self, rec):
        vendor = rec["vendor"]
        vid, pid = rec["vendor_id"], rec["id"]
        currency = vendor["currency"]
        owed = rec["credit_owed_cents"]
        claim = rec["claim"]
        status = claim["status"]
        # Overflow-safe deadline handling: never construct end+days as a
        # datetime (period end 9999-12-31 + claim_deadline_days would
        # raise OverflowError). The deadline date is formatted from its
        # ordinal (may exceed year 9999, meaning effectively never due
        # at any representable evaluation/filing time), and all
        # comparisons use differences against timedelta(days<=3650).
        deadline_days = vendor["claim_deadline_days"]
        deadline_iso = None
        deadline_passed = False
        days_left = None
        if deadline_days is not None:
            deadline_iso = format_ordinal_date(
                rec["end"].date().toordinal() + deadline_days)
            delta = timedelta(days=deadline_days)
            deadline_passed = (self.now - rec["end"]) > delta
            days_left = Decimal(str((delta - (self.now - rec["end"])).total_seconds())) / 86400
        rec["claim_deadline"] = deadline_iso
        rec["claim_deadline_passed"] = deadline_passed
        if status is None or owed is None:
            self.skip("claim-lifecycle", "claim status or credit owed unknown")
            return
        filed_at, amount = claim["filed_at"], claim["amount_cents"]
        # Timestamp sanity for any filed_at present.
        if filed_at is not None:
            if filed_at < rec["end"]:
                self.add("claim-timestamp-invalid",
                         f"period '{pid}' claim filed_at {filed_at.isoformat()} is before period end {rec['end'].isoformat()}",
                         vendor_id=vid, period_id=pid,
                         remediation="A claim cannot be filed before the period closes; fix the timestamp.")
            if filed_at > self.now:
                self.add("claim-timestamp-invalid",
                         f"period '{pid}' claim filed_at {filed_at.isoformat()} is in the future",
                         vendor_id=vid, period_id=pid,
                         remediation="Fix the claim timestamp.")
        if status == "not_filed":
            if filed_at is not None or amount is not None:
                self.add("claim-state-inconsistent",
                         f"period '{pid}' claim is not_filed but carries filed_at/amount",
                         vendor_id=vid, period_id=pid,
                         remediation="Align claim fields with the claim status.")
            if claim["denial_reason"]:
                self.add("claim-state-inconsistent",
                         f"period '{pid}' claim is not_filed but carries a denial_reason",
                         vendor_id=vid, period_id=pid,
                         remediation="Align claim fields with the claim status.")
            if owed > 0:
                if vendor["owner"] is None:
                    self.add("claim-owner-missing",
                             f"vendor '{vid}' has {owed} cents unclaimed for period '{pid}' but no owner",
                             vendor_id=vid, period_id=pid, cents_at_risk=owed,
                             currency=currency, deadline=deadline_iso,
                             remediation=f"Assign an owner and file the {owed}-cent claim for period '{pid}' by {deadline_iso}.")
                if deadline_iso is not None:
                    if deadline_passed:
                        self.add("lost-credit",
                                 f"period '{pid}' credit of {owed} cents was never claimed and the "
                                 f"claim deadline {deadline_iso} has passed",
                                 vendor_id=vid, period_id=pid, cents_at_risk=owed,
                                 currency=currency, deadline=deadline_iso,
                                 remediation=f"Ask vendor '{vid}' for a goodwill credit of {owed} cents for period '{pid}'; otherwise record the loss and calendar future deadlines.")
                    else:
                        if days_left <= self.pol("claim_urgent_days"):
                            self.add("claim-deadline-soon",
                                     f"period '{pid}' unclaimed credit {owed} cents; claim deadline "
                                     f"{deadline_iso} is within {dec_str(self.pol('claim_urgent_days'))} days",
                                     severity="fail", vendor_id=vid, period_id=pid,
                                     cents_at_risk=owed, currency=currency, deadline=deadline_iso,
                                     remediation=f"File the {owed}-cent claim for period '{pid}' by {deadline_iso}.")
                        elif days_left <= self.pol("claim_warn_days"):
                            self.add("claim-deadline-soon",
                                     f"period '{pid}' unclaimed credit {owed} cents; claim deadline "
                                     f"{deadline_iso} is within {dec_str(self.pol('claim_warn_days'))} days",
                                     severity="warn", vendor_id=vid, period_id=pid,
                                     cents_at_risk=owed, currency=currency, deadline=deadline_iso,
                                     remediation=f"File the {owed}-cent claim for period '{pid}' by {deadline_iso}.")
            return
        # status in filed/approved/denied/credited
        if owed == 0:
            self.add("claim-without-credit",
                     f"period '{pid}' claim status is {status} but no credit is owed",
                     vendor_id=vid, period_id=pid, cents_at_risk=amount,
                     currency=currency,
                     remediation="Verify the claim; no credit is owed under the supplied terms.")
        if filed_at is None:
            self.add("claim-timestamp-invalid",
                     f"period '{pid}' claim status is {status} but filed_at is null",
                     vendor_id=vid, period_id=pid,
                     remediation="Record when the claim was filed.")
        elif deadline_days is not None and \
                (filed_at - rec["end"]) > timedelta(days=deadline_days):
            self.add("late-claim",
                     f"period '{pid}' claim filed {filed_at.date().isoformat()} after the "
                     f"claim deadline {deadline_iso}",
                     vendor_id=vid, period_id=pid, cents_at_risk=owed or amount,
                     currency=currency, deadline=deadline_iso,
                     remediation=f"Appeal the late filing for period '{pid}' with evidence of the breach; calendar the deadline next period.")
        if status in ("filed", "approved", "credited") and amount is None:
            self.add("claim-amount-missing",
                     f"period '{pid}' claim status is {status} but amount_cents is null",
                     vendor_id=vid, period_id=pid, cents_at_risk=owed, currency=currency,
                     remediation="Record the claimed/credited amount.")
        if status in ("filed", "approved", "credited") and not claim["evidence_ref"]:
            self.add("claim-evidence-missing",
                     f"period '{pid}' {status} claim has no evidence_ref",
                     vendor_id=vid, period_id=pid,
                     remediation="Attach the claim submission/credit note reference.")
        if claim["denial_reason"] and status != "denied":
            self.add("claim-state-inconsistent",
                     f"period '{pid}' claim status is {status} but carries a denial_reason",
                     vendor_id=vid, period_id=pid,
                     remediation="Align claim fields with the claim status.")
        if amount is not None and owed > 0:
            if status in ("filed", "approved") and amount < owed:
                self.add("under-claimed",
                         f"period '{pid}' {status} amount {amount} cents is below the "
                         f"{owed} cents owed (short {owed - amount})",
                         vendor_id=vid, period_id=pid, cents_at_risk=owed - amount,
                         currency=currency, deadline=deadline_iso,
                         remediation=f"Amend the claim for period '{pid}' to {owed} cents before {deadline_iso}.")
            if status == "credited" and amount < owed:
                self.add("short-credit",
                         f"period '{pid}' credited {amount} cents but {owed} cents were owed "
                         f"(short {owed - amount})",
                         vendor_id=vid, period_id=pid, cents_at_risk=owed - amount,
                         currency=currency, deadline=deadline_iso,
                         remediation=f"Demand the remaining {owed - amount} cents for period '{pid}' from vendor '{vid}'.")
            if amount > owed and status in ("filed", "approved", "credited"):
                self.add("over-credit",
                         f"period '{pid}' {status} amount {amount} cents exceeds the "
                         f"{owed} cents owed",
                         vendor_id=vid, period_id=pid, cents_at_risk=amount - owed,
                         currency=currency,
                         remediation="Verify the amount against the contract; over-claiming risks denial.")
        if status == "filed" and filed_at is not None:
            age_days = Decimal(str((self.now - filed_at).total_seconds())) / 86400
            if age_days > self.pol("stale_claim_days"):
                self.add("stale-claim",
                         f"period '{pid}' claim filed {filed_at.date().isoformat()} has been "
                         f"unresolved for over {dec_str(self.pol('stale_claim_days'))} days",
                         vendor_id=vid, period_id=pid, cents_at_risk=amount or owed,
                         currency=currency,
                         remediation=f"Chase vendor '{vid}' for a decision on the period '{pid}' claim.")
        if status == "approved" and filed_at is not None:
            age_days = Decimal(str((self.now - filed_at).total_seconds())) / 86400
            if age_days > self.pol("approved_uncredited_fail_days"):
                self.add("approved-uncredited",
                         f"period '{pid}' claim approved (filed {filed_at.date().isoformat()}) "
                         f"still not credited after {dec_str(self.pol('approved_uncredited_fail_days'))} days",
                         severity="fail", vendor_id=vid, period_id=pid,
                         cents_at_risk=amount or owed, currency=currency,
                         remediation=f"Demand the approved credit for period '{pid}' on the next invoice from vendor '{vid}'.")
            elif age_days > self.pol("approved_uncredited_warn_days"):
                self.add("approved-uncredited",
                         f"period '{pid}' claim approved (filed {filed_at.date().isoformat()}) "
                         f"not yet credited after {dec_str(self.pol('approved_uncredited_warn_days'))} days",
                         severity="warn", vendor_id=vid, period_id=pid,
                         cents_at_risk=amount or owed, currency=currency,
                         remediation=f"Confirm the approved credit for period '{pid}' lands on the next invoice.")
        if status == "denied":
            if not claim["denial_reason"]:
                self.add("denied-without-reason",
                         f"period '{pid}' claim was denied with no denial_reason recorded",
                         vendor_id=vid, period_id=pid, cents_at_risk=owed, currency=currency,
                         deadline=deadline_iso,
                         remediation=f"Demand the denial reason for period '{pid}' in writing, then appeal if the terms support it.")
            else:
                self.add("claim-denied",
                         f"period '{pid}' claim of {owed} cents was denied: {claim['denial_reason']}",
                         vendor_id=vid, period_id=pid, cents_at_risk=owed, currency=currency,
                         deadline=deadline_iso,
                         remediation=f"Appeal the denial for period '{pid}' before {deadline_iso} if the supplied terms support the claim; otherwise record the {owed}-cent loss.")

    # -- cross-period checks --------------------------------------------
    def check_overlaps_and_chronic(self):
        by_vendor = defaultdict(list)
        for rec in self.periods:
            by_vendor[rec["vendor_id"]].append(rec)
        for vid in self.vendor_order:
            if vid not in by_vendor:
                # Fail closed (waivable): a vendor with no evaluated
                # periods -- none exported, or every period invalid /
                # dangling / duplicate-skipped -- must not clean-PASS.
                self.add("vendor-without-periods",
                         f"vendor '{vid}' has no evaluated measurement periods",
                         vendor_id=vid,
                         remediation=f"Export at least one measurement period for vendor '{vid}', or waive this rule for that vendor if it was newly signed and has no completed period yet.")
                self.skip("chronic-breach", "vendor has no evaluated periods")
        chronic_vendors = set()
        repeated_vendors = set()
        for vid, records in by_vendor.items():
            records.sort(key=lambda r: (r["start"], r["id"]))
            for prev, cur in zip(records, records[1:]):
                if cur["start"] < prev["end"]:
                    self.add("overlapping-periods",
                             f"periods '{prev['id']}' and '{cur['id']}' for vendor '{vid}' overlap",
                             vendor_id=vid, period_id=cur["id"],
                             remediation="Measurement periods for one vendor must not overlap; fix the export.")
            vendor = self.vendors[vid]
            breaches = [r for r in records if r.get("breach")]
            if len(breaches) >= 2:
                repeated_vendors.add(vid)
            chronic = vendor["chronic_breach"]
            if chronic is None:
                self.skip("chronic-breach", "vendor has no chronic_breach terms")
                continue
            window_records = records[-chronic["window_periods"]:]
            breach_in_window = [r for r in window_records if r.get("breach")]
            if len(breach_in_window) >= chronic["breach_count"]:
                chronic_vendors.add(vid)
                unclaimed = sum(r["credit_owed_cents"] or 0 for r in breach_in_window
                                if r["claim"]["status"] == "not_filed")
                self.add("chronic-breach",
                         f"vendor '{vid}' breached in {len(breach_in_window)}/{len(window_records)} "
                         f"of the last {chronic['window_periods']} periods, meeting the supplied "
                         f"chronic threshold ({chronic['breach_count']} breaches); termination-right "
                         f"threshold met per supplied terms"
                         + (f"; {unclaimed} cents still unclaimed" if unclaimed else ""),
                         severity="fail" if unclaimed else "warn",
                         vendor_id=vid, cents_at_risk=unclaimed or None,
                         currency=vendor["currency"],
                         remediation=f"Evaluate termination/renegotiation rights for vendor '{vid}' under the supplied chronic-breach terms"
                                     + (f" and file the {unclaimed} cents of unclaimed credits first." if unclaimed else "."))
        # Renewal risk
        for vid in self.vendor_order:
            vendor = self.vendors[vid]
            if not vendor["auto_renew"] or vendor["contract_end_date"] is None:
                self.skip("renewal-notice", "vendor does not auto-renew or has no contract end date")
                continue
            if vendor["renewal_notice_days"] is None:
                self.skip("renewal-notice", "renewal_notice_days unknown")
                continue
            # Overflow-safe ordinal arithmetic: contract_end 0001-01-01
            # minus renewal_notice_days (and a huge renewal_buffer_days,
            # which has no hard cap) must not raise OverflowError. A
            # notice date before year 1 is simply long past.
            contract_ordinal = vendor["contract_end_date"].toordinal()
            notice_ordinal = contract_ordinal - vendor["renewal_notice_days"]
            buffer_days = int(self.pol("renewal_buffer_days"))
            window_start_ordinal = notice_ordinal - buffer_days
            today_ordinal = self.now.date().toordinal()
            at_risk = vid in chronic_vendors or vid in repeated_vendors
            if at_risk and window_start_ordinal <= today_ordinal <= contract_ordinal:
                notice_iso = format_ordinal_date(notice_ordinal)
                self.add("renewal-notice-risk",
                         f"vendor '{vid}' auto-renews on {vendor['contract_end_date'].isoformat()}; "
                         f"renewal notice is due by {notice_iso} and the vendor is "
                         f"in {'chronic' if vid in chronic_vendors else 'repeated'} breach",
                         vendor_id=vid, deadline=notice_iso,
                         remediation=f"Give renewal/termination notice to vendor '{vid}' by {notice_iso} or consciously accept renewal.")
            elif not at_risk:
                self.skip("renewal-notice", "vendor not in chronic/repeated breach")
        return chronic_vendors

    def compute_metrics(self, raw_period_count):
        per_currency = {}
        def bucket(currency):
            return per_currency.setdefault(currency, {
                "currency": currency, "periods": 0, "breach_periods": 0,
                "fee_exposure_cents": 0, "credit_owed_cents": 0,
                "credited_cents": 0, "unclaimed_cents": 0,
                "lost_cents": 0, "approved_uncredited_cents": 0,
                "under_claimed_cents": 0, "filed_pending_cents": 0,
            })
        vendor_fees = defaultdict(int)  # (currency, vendor) -> fee cents
        evidence_periods = 0
        downtime_periods = 0
        for rec in self.periods:
            vendor = rec["vendor"]
            currency = vendor["currency"] or "???"
            b = bucket(currency)
            b["periods"] += 1
            if rec.get("breach"):
                b["breach_periods"] += 1
            fee = vendor["period_fee_cents"] or 0
            b["fee_exposure_cents"] += fee
            vendor_fees[(currency, rec["vendor_id"])] += fee
            owed = rec["credit_owed_cents"] or 0
            b["credit_owed_cents"] += owed
            claim = rec["claim"]
            status, amount = claim["status"], claim["amount_cents"]
            if status == "credited" and amount is not None:
                b["credited_cents"] += amount
                if amount < owed:
                    b["lost_cents"] += owed - amount
            elif status == "not_filed" and owed > 0:
                b["unclaimed_cents"] += owed
                if rec.get("claim_deadline_passed"):
                    b["lost_cents"] += owed
            elif status == "denied" and owed > 0:
                b["lost_cents"] += owed
            elif status == "approved":
                b["approved_uncredited_cents"] += amount if amount is not None else owed
                if amount is not None and amount < owed:
                    b["under_claimed_cents"] += owed - amount
            elif status == "filed":
                b["filed_pending_cents"] += amount if amount is not None else owed
                if amount is not None and amount < owed:
                    b["under_claimed_cents"] += owed - amount
            if rec["downtime_minutes"] > 0:
                downtime_periods += 1
                if rec["incidents"]:
                    evidence_periods += 1
        # Concentration per currency
        currencies_vendors = defaultdict(set)
        for (currency, vid) in vendor_fees:
            currencies_vendors[currency].add(vid)
        for currency, b in per_currency.items():
            total_fee = b["fee_exposure_cents"]
            vendors_in_currency = currencies_vendors[currency]
            if len(vendors_in_currency) < 2 or total_fee <= 0:
                self.skip("vendor-concentration",
                          "fewer than two vendors or no fees in currency")
                continue
            for vid in sorted(vendors_in_currency):
                share = Decimal(vendor_fees[(currency, vid)] * 100) / Decimal(total_fee)
                if share > self.pol("vendor_concentration_warn_percent"):
                    self.add("vendor-concentration",
                             f"vendor '{vid}' is {dec_str(share.quantize(Decimal('0.01')))}% of "
                             f"{currency} period fees, above the "
                             f"{dec_str(self.pol('vendor_concentration_warn_percent'))}% warn threshold",
                             vendor_id=vid, currency=currency,
                             remediation=f"Review concentration risk on vendor '{vid}' ({currency}).")
        total_periods = len(self.periods)
        breach_periods = sum(1 for r in self.periods if r.get("breach"))
        recovery = {}
        for currency, b in per_currency.items():
            owed = b["credit_owed_cents"]
            recovery[currency] = {
                "credited_cents": b["credited_cents"],
                "owed_cents": owed,
                "rate": (f"{b['credited_cents']}/{owed}" if owed else "0/0 (no credit owed)"),
                "percent": (format((Decimal(b["credited_cents"] * 100) / Decimal(owed)).quantize(Decimal("0.01")), "f")
                            if owed else None),
            }
        self.metrics = {
            "periods_evaluated": total_periods,
            "periods_in_export": raw_period_count,
            "vendors": len(self.vendors),
            "breach_periods": breach_periods,
            "breach_rate": f"{breach_periods}/{total_periods}",
            "incident_evidence_coverage": f"{evidence_periods}/{downtime_periods}",
            "per_currency": [per_currency[c] for c in sorted(per_currency)],
            "claim_recovery_by_currency": recovery,
        }
        return per_currency

    def check_declared_summary(self, per_currency):
        summary = self.data.get("declared_summary")
        if summary is None:
            self.skip("declared-summary", "declared_summary absent")
            return
        if not isinstance(summary, dict):
            self.schema("declared_summary must be an object")
            return
        for key in summary:
            if key not in SUMMARY_FIELDS:
                self.mark_sensitive(key)
                self.schema(f"declared_summary has unknown field '{key}'")
        if "breach_period_count" in summary and summary["breach_period_count"] is not None:
            declared = summary["breach_period_count"]
            if not is_int(declared):
                self.schema("declared_summary.breach_period_count must be an integer")
            elif declared != self.metrics["breach_periods"]:
                self.add("declared-summary-mismatch",
                         f"declared_summary breach_period_count={declared} but recomputed "
                         f"{self.metrics['breach_periods']}",
                         remediation="Fix the exporter summary and re-export.")
        else:
            self.skip("declared-summary-breach-count", "field absent or null")
        for field, metric_key in (
                ("total_credit_owed_cents_by_currency", "credit_owed_cents"),
                ("unclaimed_cents_by_currency", "unclaimed_cents")):
            if field not in summary or summary[field] is None:
                self.skip(f"declared-summary-{field}", "field absent or null")
                continue
            declared_map = summary[field]
            if not isinstance(declared_map, dict):
                self.schema(f"declared_summary.{field} must be an object")
                continue
            recomputed = {c: b[metric_key] for c, b in per_currency.items()}
            for currency, value in declared_map.items():
                if not re.fullmatch(r"[A-Z]{3}", currency or ""):
                    self.mark_sensitive(currency)
                    self.schema(f"declared_summary.{field} has an invalid currency key")
                    continue
                if not is_int(value) or abs(value) > MAX_CENTS:
                    if is_int(value):
                        raise InputError("declared_summary cents exceeds plausibility cap")
                    self.schema(f"declared_summary.{field}.{currency} must be integer cents")
                    continue
                if recomputed.get(currency, 0) != value:
                    self.add("declared-summary-mismatch",
                             f"declared_summary {field}[{currency}]={value} but recomputed "
                             f"{recomputed.get(currency, 0)}",
                             currency=currency,
                             cents_at_risk=abs(value - recomputed.get(currency, 0)),
                             remediation="Fix the exporter summary and re-export.")
            for currency, value in recomputed.items():
                if currency not in declared_map and value != 0:
                    self.add("declared-summary-mismatch",
                             f"declared_summary {field} omits {currency} with recomputed {value} cents",
                             currency=currency, cents_at_risk=value,
                             remediation="Fix the exporter summary and re-export.")

    def apply_waivers(self):
        raw_waivers = self.data.get("waivers")
        if raw_waivers is None:
            self.skip("waivers", "no waivers in export")
            return
        if not isinstance(raw_waivers, list):
            self.schema("waivers must be a list")
            return
        if len(raw_waivers) > MAX_WAIVERS:
            raise InputError("waivers count exceeds plausibility cap")
        period_ids = {r["id"] for r in self.periods}
        valid_waivers = []
        for index, raw in enumerate(raw_waivers):
            where = f"waivers[{index}]"
            if not isinstance(raw, dict):
                self.schema(f"{where} must be an object")
                continue
            self.check_fields(raw, WAIVER_FIELDS, where,
                              vendor_id=raw.get("vendor_id") if isinstance(raw.get("vendor_id"), str) else None,
                              period_id=raw.get("period_id") if isinstance(raw.get("period_id"), str) else None)
            for field in ("approver", "requested_by", "reason"):
                self.mark_sensitive(raw.get(field))
            problems = []
            rule = raw.get("rule")
            if rule not in RULES:
                self.mark_sensitive(rule)
                problems.append("unknown rule")
            vendor_id, period_id = raw.get("vendor_id"), raw.get("period_id")
            for label, value in (("vendor_id", vendor_id), ("period_id", period_id)):
                if value is not None and not isinstance(value, str):
                    problems.append(f"{label} must be a string or null")
            if isinstance(vendor_id, str):
                self.mark_sensitive(vendor_id)
                if vendor_id not in self.vendors:
                    problems.append("dangling vendor_id")
            if isinstance(period_id, str):
                self.mark_sensitive(period_id)
                if period_id not in period_ids:
                    problems.append("dangling period_id")
            approver, requester = raw.get("approver"), raw.get("requested_by")
            if not isinstance(approver, str) or not approver.strip():
                problems.append("approver missing")
            if not isinstance(requester, str) or not requester.strip():
                problems.append("requested_by missing")
            if isinstance(approver, str) and isinstance(requester, str) and \
                    persons_match(approver, requester):
                problems.append("self-approved (approver matches requested_by)")
            if filler_reason(raw.get("reason")):
                problems.append("filler or too-short reason")
            expires = parse_timestamp(raw.get("expires_at"))
            approved = parse_timestamp(raw.get("approved_at"))
            if expires is None:
                problems.append("expires_at missing or not timezone-aware")
            elif expires <= self.now:
                problems.append("expired")
            if approved is None:
                problems.append("approved_at missing or not timezone-aware")
            else:
                if approved > self.now:
                    problems.append("approved_at in the future")
                if expires is not None and approved >= expires:
                    problems.append("approved_at at or after expires_at")
                if expires is not None and \
                        (expires - approved) > timedelta(days=float(self.pol("waiver_max_days"))):
                    problems.append(f"duration exceeds waiver_max_days={dec_str(self.pol('waiver_max_days'))}")
            if problems:
                self.add("invalid-waiver",
                         f"{where} for rule '{rule}' is invalid: {'; '.join(problems)}",
                         vendor_id=vendor_id if isinstance(vendor_id, str) else None,
                         period_id=period_id if isinstance(period_id, str) else None,
                         remediation="Replace with an independently approved, scoped, expiring waiver with a substantive reason.")
                continue
            valid_waivers.append({"rule": rule, "vendor_id": vendor_id,
                                  "period_id": period_id, "used": False})
        for waiver in valid_waivers:
            for finding in self.findings:
                if finding.rule != waiver["rule"] or finding.waived:
                    continue
                if waiver["vendor_id"] is not None and finding.vendor_id != waiver["vendor_id"]:
                    continue
                if waiver["period_id"] is not None and finding.period_id != waiver["period_id"]:
                    continue
                if finding.integrity:
                    waiver["used"] = True
                    self.add("waiver-integrity-attempt",
                             f"waiver attempted to waive integrity finding '{finding.rule}'"
                             + (f" for period '{finding.period_id}'" if finding.period_id else ""),
                             vendor_id=finding.vendor_id, period_id=finding.period_id,
                             remediation="Integrity findings cannot be waived; fix the underlying data.")
                    continue
                finding.waived = True
                waiver["used"] = True
        for waiver in valid_waivers:
            if not waiver["used"]:
                self.add("unused-waiver",
                         f"valid waiver for rule '{waiver['rule']}' matched no finding",
                         vendor_id=waiver["vendor_id"], period_id=waiver["period_id"],
                         remediation="Remove the unused waiver from the export.")

    # -- top level --------------------------------------------------------
    def run(self):
        data = self.data
        for key in data:
            if key not in TOP_FIELDS:
                self.mark_sensitive(key)
                self.schema(f"export has unknown top-level field '{key}'")
        generated = parse_timestamp(data.get("generated_at"))
        if generated is None:
            raise InputError("generated_at is required and must be timezone-aware")
        self.generated_at = generated
        self.resolve_policy()
        age = self.now - generated
        if age > timedelta(days=float(self.pol("max_export_age_days"))):
            self.add("stale-export",
                     f"export generated_at {generated.isoformat()} is older than "
                     f"max_export_age_days={dec_str(self.pol('max_export_age_days'))}",
                     remediation="Re-export fresh vendor SLA data.")
        if age < -timedelta(hours=float(self.pol("future_tolerance_hours"))):
            self.add("future-export",
                     f"export generated_at {generated.isoformat()} is in the future beyond "
                     f"future_tolerance_hours={dec_str(self.pol('future_tolerance_hours'))}",
                     remediation="Fix the exporter clock and re-export.")
        raw_vendors, raw_periods = data.get("vendors"), data.get("periods")
        if not isinstance(raw_vendors, list) or not isinstance(raw_periods, list):
            raise InputError("vendors and periods are required lists")
        if not raw_vendors or not raw_periods:
            self.add("empty-export",
                     f"export has {len(raw_vendors)} vendors and {len(raw_periods)} periods; "
                     f"empty proves nothing",
                     remediation="Export at least one vendor contract and one measurement period.")
        self.load_vendors(raw_vendors)
        self.load_periods(raw_periods)
        for rec in self.periods:
            self.evaluate_period(rec)
        self.check_overlaps_and_chronic()
        per_currency = self.compute_metrics(len(raw_periods))
        self.check_declared_summary(per_currency)
        self.apply_waivers()
        return self.report()

    def verdict(self):
        unwaived = [f for f in self.findings if not f.waived]
        if any(f.severity == "fail" for f in unwaived):
            return "FAIL"
        if any(f.waived for f in self.findings):
            return "PASS_WITH_WAIVERS"
        if any(f.severity == "warn" for f in unwaived):
            return "PASS_WITH_WARNINGS"
        return "PASS"

    def remediation_plan(self):
        items = [f for f in self.findings if not f.waived]
        def sort_key(f):
            # Deadline urgency first (past/soonest), then cents at risk desc.
            deadline_rank = (0, deadline_sort_key(f.deadline)) if f.deadline else (1, (9999, 12, 31))
            return (deadline_rank, -(f.cents_at_risk or 0),
                    0 if f.severity == "fail" else 1, f.rule)
        plan = []
        for f in sorted(items, key=sort_key):
            plan.append({
                "rule": f.rule, "severity": f.severity,
                "vendor_id": f.vendor_id, "period_id": f.period_id,
                "action": f.remediation, "deadline": f.deadline,
                "cents_at_risk": f.cents_at_risk, "currency": f.currency,
            })
        return plan

    def report(self):
        verdict = self.verdict()
        counts = Counter()
        for f in self.findings:
            counts["waived" if f.waived else f.severity] += 1
        periods_detail = []
        for rec in sorted(self.periods, key=lambda r: (r["vendor_id"], r["start"], r["id"])):
            periods_detail.append({
                "period_id": rec["id"], "vendor_id": rec["vendor_id"],
                "start": rec["start"].isoformat(), "end": rec["end"].isoformat(),
                "availability_percent": dec_str(rec["availability_percent"].quantize(Decimal("0.0001"))),
                "breach": rec["breach"],
                "credit_percent": dec_str(rec["credit_percent"]) if rec["credit_percent"] is not None else None,
                "credit_owed_cents": rec["credit_owed_cents"],
                "claim_status": rec["claim"]["status"],
                "claim_deadline": rec.get("claim_deadline"),
                "incident_union_minutes": dec_str(rec["incident_union_minutes"]) if rec.get("incident_union_minutes") is not None else None,
                "incident_naive_minutes": dec_str(rec["incident_naive_minutes"]) if rec.get("incident_naive_minutes") is not None else None,
            })
        return {
            "verdict": verdict,
            "generated_at": self.generated_at.isoformat(),
            "evaluated_at": self.now.isoformat(),
            "masked": self.masked,
            "summary": {
                "vendors": len(self.vendors),
                "periods_evaluated": self.metrics.get("periods_evaluated", 0),
                "periods_in_export": self.metrics.get("periods_in_export", 0),
                "breach_rate": self.metrics.get("breach_rate", "0/0"),
                "incident_evidence_coverage": self.metrics.get("incident_evidence_coverage", "0/0"),
                "findings_fail": counts.get("fail", 0),
                "findings_warn": counts.get("warn", 0),
                "findings_waived": counts.get("waived", 0),
                "skipped_checks": sum(self.skipped.values()),
            },
            "metrics": self.metrics,
            "policy": {
                "effective": {k: dec_str(v) for k, v in sorted(self.policy.items())},
                "attempted": {k: (dec_str(as_decimal(v)) if is_number(v) else str(type(v).__name__))
                              for k, v in sorted(self.attempted_policy.items())},
            },
            "periods": periods_detail,
            "findings": [f.to_dict() for f in self.findings],
            "remediation_plan": self.remediation_plan(),
            "skipped": [{"check": check, "count": count,
                         "reason": self.skipped_reasons.get(check, "")}
                        for check, count in sorted(self.skipped.items())],
        }


# -- fingerprint -----------------------------------------------------------

def canonical(node):
    """Type-tagged canonical form; int and float stay distinct."""
    if isinstance(node, dict):
        return ["dict", [[key, canonical(node[key])] for key in sorted(node)]]
    if isinstance(node, list):
        return ["list", [canonical(item) for item in node]]
    if isinstance(node, bool):
        return ["bool", node]
    if isinstance(node, int):
        return ["int", node]
    if isinstance(node, Decimal):
        return ["float", format(node.normalize(), "f") if node != 0 else "0"]
    if node is None:
        return ["null"]
    return ["str", node]


def canonical_json(node):
    return json.dumps(canonical(node), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def sort_export_for_fingerprint(data):
    """Order-insensitive copy: entities sorted by id/content."""
    import copy
    result = copy.deepcopy(data)
    result.pop("generated_at", None)
    def by_id(items):
        return sorted(items, key=lambda item: (
            str(item.get("id", "")) if isinstance(item, dict) else "",
            canonical_json(item)))
    if isinstance(result.get("vendors"), list):
        for vendor in result["vendors"]:
            if isinstance(vendor, dict):
                if isinstance(vendor.get("credit_tiers"), list):
                    vendor["credit_tiers"] = sorted(
                        vendor["credit_tiers"], key=canonical_json)
                if isinstance(vendor.get("allowed_exclusion_reasons"), list):
                    vendor["allowed_exclusion_reasons"] = sorted(
                        vendor["allowed_exclusion_reasons"], key=lambda x: str(x))
        result["vendors"] = by_id(result["vendors"])
    if isinstance(result.get("periods"), list):
        for period in result["periods"]:
            if isinstance(period, dict):
                if isinstance(period.get("incidents"), list):
                    period["incidents"] = by_id(period["incidents"])
                if isinstance(period.get("exclusions"), list):
                    period["exclusions"] = sorted(
                        period["exclusions"], key=canonical_json)
        result["periods"] = by_id(result["periods"])
    if isinstance(result.get("waivers"), list):
        result["waivers"] = sorted(result["waivers"], key=canonical_json)
    return result


def compute_fingerprint(data, external_policy, masked=False):
    evaluator = Evaluator(data, external_policy, datetime.now(timezone.utc), masked)
    # Resolve policy only (collects findings we ignore here) so the
    # fingerprint binds effective + attempted policy.
    try:
        evaluator.resolve_policy()
    except InputError:
        raise
    payload = {
        "export": sort_export_for_fingerprint(data),
        "effective_policy": {k: dec_str(v) for k, v in evaluator.policy.items()},
        "attempted_policy": evaluator.attempted_policy,
    }
    digest = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
    if masked:
        salt = secrets.token_hex(16)
        digest = hashlib.sha256(f"{salt}:{digest}".encode("utf-8")).hexdigest()
    return digest


# -- masking ---------------------------------------------------------------

PROTECTED_VALUE_KEYS = {
    "verdict", "rule", "severity", "currency", "claim_status", "check",
    "generated_at", "evaluated_at", "deadline", "claim_deadline", "start",
    "end", "breach_rate", "incident_evidence_coverage", "rate",
}


def mask_report(report, sensitive_values):
    """Pseudonymize sensitive strings in values; structural keys untouched."""
    pseudonyms = {}
    ordered = []
    for value in sensitive_values:
        if isinstance(value, str) and value and value not in pseudonyms:
            pseudonyms[value] = f"redacted-{len(pseudonyms) + 1}"
            ordered.append(value)
    # Longest first so dotted/compound ids are replaced before their parts.
    ordered.sort(key=len, reverse=True)
    variants = []
    for value in ordered:
        forms = {value}
        forms.add(repr(value)[1:-1])  # repr-escaped form
        forms.add(json.dumps(value, ensure_ascii=True)[1:-1])  # \uXXXX form
        for form in forms:
            if form:
                variants.append((form, pseudonyms[value]))
    variants.sort(key=lambda pair: len(pair[0]), reverse=True)

    def scrub(text):
        for form, pseudo in variants:
            if form in text:
                text = text.replace(form, pseudo)
        return text

    def walk(node, key=None):
        if isinstance(node, dict):
            return {k: walk(v, k) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(item, key) for item in node]
        if isinstance(node, str):
            if key in PROTECTED_VALUE_KEYS:
                return node
            if node in pseudonyms:
                return pseudonyms[node]
            return scrub(node)
        return node

    masked = walk(report)
    masked["masked"] = True
    return masked


# -- rendering -------------------------------------------------------------

def render_text(report, fingerprint):
    lines = []
    lines.append(f"Verdict: {report['verdict']}")
    lines.append(f"Fingerprint: {fingerprint}")
    s = report["summary"]
    lines.append(
        f"Vendors: {s['vendors']}  Periods evaluated: {s['periods_evaluated']}/{s['periods_in_export']}  "
        f"Breach periods: {s['breach_rate']}  Incident evidence: {s['incident_evidence_coverage']}")
    lines.append(
        f"Findings: {s['findings_fail']} fail, {s['findings_warn']} warn, "
        f"{s['findings_waived']} waived; skipped checks: {s['skipped_checks']}")
    for bucket in report["metrics"].get("per_currency", []):
        lines.append(
            f"[{bucket['currency']}] periods {bucket['periods']} breaches {bucket['breach_periods']} "
            f"fee exposure {bucket['fee_exposure_cents']}c owed {bucket['credit_owed_cents']}c "
            f"credited {bucket['credited_cents']}c unclaimed {bucket['unclaimed_cents']}c "
            f"lost {bucket['lost_cents']}c approved-uncredited {bucket['approved_uncredited_cents']}c "
            f"under-claimed {bucket['under_claimed_cents']}c filed-pending {bucket['filed_pending_cents']}c")
    if report["findings"]:
        lines.append("")
        lines.append("Findings:")
        for f in report["findings"]:
            tag = "WAIVED" if f["waived"] else f["severity"].upper()
            lines.append(f"- [{tag}] {f['rule']}: {f['message']}")
    if report["remediation_plan"]:
        lines.append("")
        lines.append("Remediation plan (deadline urgency, then cents at risk):")
        for i, item in enumerate(report["remediation_plan"], 1):
            money = f" [{item['cents_at_risk']}c {item['currency']}]" if item["cents_at_risk"] else ""
            when = f" by {item['deadline']}" if item["deadline"] else ""
            lines.append(f"{i}. ({item['rule']}){money}{when} {item['action']}")
    if report["skipped"]:
        lines.append("")
        lines.append("Skipped checks (not applicable / evidence absent, never silently passed):")
        for item in report["skipped"]:
            lines.append(f"- {item['check']} x{item['count']}: {item['reason']}")
    return "\n".join(lines) + "\n"


def render_markdown(report, fingerprint):
    lines = [f"# Vendor SLA Credit Recovery Guard — {report['verdict']}", ""]
    lines.append(f"- Fingerprint: `{fingerprint}`")
    s = report["summary"]
    lines.append(f"- Vendors: {s['vendors']}; periods evaluated "
                 f"{s['periods_evaluated']}/{s['periods_in_export']}; breach periods "
                 f"{s['breach_rate']}; incident evidence {s['incident_evidence_coverage']}")
    lines.append(f"- Findings: {s['findings_fail']} fail, {s['findings_warn']} warn, "
                 f"{s['findings_waived']} waived; skipped checks {s['skipped_checks']}")
    lines.append("")
    lines.append("## Money at risk by currency (cents, never converted)")
    lines.append("")
    lines.append("| Currency | Periods | Breaches | Fee exposure | Owed | Credited | Unclaimed | Lost | Approved-uncredited | Under-claimed |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for b in report["metrics"].get("per_currency", []):
        lines.append(f"| {b['currency']} | {b['periods']} | {b['breach_periods']} | "
                     f"{b['fee_exposure_cents']} | {b['credit_owed_cents']} | {b['credited_cents']} | "
                     f"{b['unclaimed_cents']} | {b['lost_cents']} | {b['approved_uncredited_cents']} | "
                     f"{b['under_claimed_cents']} |")
    lines.append("")
    lines.append("## Findings")
    lines.append("")
    if report["findings"]:
        for f in report["findings"]:
            tag = "WAIVED" if f["waived"] else f["severity"].upper()
            lines.append(f"- **[{tag}] {f['rule']}**: {f['message']}")
    else:
        lines.append("No findings.")
    lines.append("")
    lines.append("## Remediation plan")
    lines.append("")
    if report["remediation_plan"]:
        for i, item in enumerate(report["remediation_plan"], 1):
            money = f" [{item['cents_at_risk']}c {item['currency']}]" if item["cents_at_risk"] else ""
            when = f" by {item['deadline']}" if item["deadline"] else ""
            lines.append(f"{i}. ({item['rule']}){money}{when} {item['action']}")
    else:
        lines.append("Nothing to remediate.")
    lines.append("")
    lines.append("## Skipped checks")
    lines.append("")
    if report["skipped"]:
        for item in report["skipped"]:
            lines.append(f"- {item['check']} x{item['count']}: {item['reason']}")
    else:
        lines.append("None.")
    return "\n".join(lines) + "\n"


# -- CLI -------------------------------------------------------------------

def load_external_policy(path, masked):
    if path is None:
        return None
    policy = load_json_file(path)
    if not isinstance(policy, dict):
        raise InputError("policy file must contain a JSON object")
    unknown = [k for k in policy if k not in POLICY_SPEC]
    if unknown:
        # Never echo unknown field names (they may be sensitive).
        raise InputError(f"policy file has {len(unknown)} unknown field(s)")
    for key, value in policy.items():
        if not is_number(value):
            raise InputError(f"policy field '{key}' must be a number")
    return policy


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="vendor_sla_guard.py",
        description="Offline vendor SLA credit recovery gate (read-only).")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="evaluate an export")
    check.add_argument("export")
    check.add_argument("--policy")
    check.add_argument("--now", help="evaluation time, ISO with offset")
    check.add_argument("--format", choices=("text", "json", "md"), default="text")
    check.add_argument("--masked", action="store_true")
    finger = sub.add_parser("fingerprint", help="canonical fingerprint of an export")
    finger.add_argument("export")
    finger.add_argument("--policy")
    finger.add_argument("--masked", action="store_true")
    explain = sub.add_parser("explain", help="explain a rule id")
    explain.add_argument("rule")
    args = parser.parse_args(argv)
    try:
        if args.command == "explain":
            rule = RULES.get(args.rule)
            if rule is None:
                print(f"error: unknown rule '{args.rule}'", file=sys.stderr)
                return 2
            severity, integrity, description = rule
            print(f"{args.rule}")
            print(f"default severity: {severity}")
            print(f"integrity (unwaivable): {'yes' if integrity else 'no'}")
            print(description)
            return 0
        data = load_json_file(args.export)
        if not isinstance(data, dict):
            raise InputError("export must be a JSON object")
        external_policy = load_external_policy(args.policy, getattr(args, "masked", False))
        if args.command == "fingerprint":
            print(compute_fingerprint(data, external_policy, masked=args.masked))
            return 0
        if args.now:
            now = parse_timestamp(args.now)
            if now is None:
                raise InputError("--now must be a timezone-aware ISO timestamp")
        else:
            now = datetime.now(timezone.utc)
        evaluator = Evaluator(data, external_policy, now, masked=args.masked)
        report = evaluator.run()
        fingerprint = compute_fingerprint(data, external_policy, masked=args.masked)
        if args.masked:
            report = mask_report(report, evaluator.sensitive)
        report["fingerprint"] = fingerprint
        if args.format == "json":
            print(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True))
        elif args.format == "md":
            sys.stdout.write(render_markdown(report, fingerprint))
        else:
            sys.stdout.write(render_text(report, fingerprint))
        return 0 if report["verdict"] == "PASS" else 1
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 2


if __name__ == "__main__":
    sys.exit(main())
