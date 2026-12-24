#!/usr/bin/env python3
"""Expense Policy Reimbursement Guard.

Offline, read-only gate over a normalized JSON export of employees,
expense reports, expenses, and approvals. Recomputes report/category/
summary totals, per-diem and mileage amounts from raw evidence; catches
duplicate receipts, split transactions evading approval limits,
self-approval, category-cap and evidence violations, and exporter
inconsistencies. Money is integer cents only; currencies are never
mixed or converted.

Exit codes: 0 = clean PASS only; 1 = FAIL / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS; 2 = input/usage error (clean message, never
traceback). No network, no file writes, stdlib only. Not legal advice:
the expense policy in the export is user-supplied data.
"""
import argparse
import copy
import hashlib
import json
import re
import secrets
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone, date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024
MAX_DEPTH = 100
MAX_EMPLOYEES = 5000
MAX_REPORTS = 20000
MAX_EXPENSES = 50000
MAX_APPROVALS = 50000
MAX_HOLIDAYS = 5000
MAX_WAIVERS = 1000
MAX_CAPS = 100
MAX_TIERS = 20
MAX_ATTENDEES = 100
MAX_CENTS = 10 ** 15
MAX_STRING = 500
MAX_ID = 200
MAX_DISTANCE_KM = Decimal(1000000)
MAX_RATE_CENTS = Decimal(1000000)

CATEGORIES = {
    "meals", "lodging", "travel", "transport", "mileage", "per_diem",
    "entertainment", "alcohol", "personal", "supplies", "software",
    "conference", "other",
}
REPORT_STATUSES = {"draft", "submitted", "approved", "rejected", "reimbursed"}
# Categories where a weekend/holiday date is ordinary (multi-day trips).
WEEKEND_EXEMPT = {"lodging", "per_diem", "travel"}

# rule -> (default severity, integrity/unwaivable, description)
RULES = {
    "schema-validation": ("fail", True, "Strict schema violation: unknown/missing field, wrong type (booleans are not numbers, floats are not cents), present-but-null where not nullable, or out-of-range value."),
    "empty-export": ("fail", True, "Export has no employees, no reports, or no expenses; empty proves nothing."),
    "stale-export": ("fail", True, "generated_at is older than the policy maximum export age."),
    "future-export": ("fail", True, "generated_at is in the future beyond the policy tolerance."),
    "duplicate-id": ("fail", True, "Duplicate employee, report, expense, or approval id; the first copy is kept."),
    "dangling-reference": ("fail", True, "A report/expense/approval references an employee, report, or approver that does not exist."),
    "policy-weakening": ("fail", True, "Policy attempted to weaken a threshold past its hard floor/cap; the effective value was clamped."),
    "unknown-policy-field": ("fail", True, "Embedded policy contains an unknown field."),
    "currency-mismatch": ("fail", True, "Expense currency differs from its report currency; currencies are never mixed or converted."),
    "declared-total-mismatch": ("fail", True, "A report's declared_total_cents disagrees with the recomputed sum of its expenses."),
    "declared-category-mismatch": ("fail", True, "A report's declared_category_totals disagrees with recomputed per-category sums."),
    "declared-summary-mismatch": ("fail", True, "declared_summary disagrees with recomputed counts/totals."),
    "per-diem-mismatch": ("fail", True, "Per-diem amount_cents does not equal days x rate_cents recomputed exactly."),
    "mileage-mismatch": ("fail", True, "Mileage amount_cents does not equal round-half-up(distance_km x rate_cents_per_km)."),
    "duplicate-expense": ("fail", False, "Same employee, amount, date, merchant, and currency claimed more than once in active reports."),
    "duplicate-receipt": ("fail", True, "The same receipt id or receipt hash (NFKC/zero-width/whitespace/casefold-normalized) is attached to more than one expense (across reports or employees)."),
    "near-duplicate-expense": ("warn", False, "Same employee, amount, merchant (incl. merchant-name variants), and currency within the near-duplicate window on different dates; or same employee/merchant/day/currency with amounts differing by at most 1 cent or 0.5%."),
    "split-transaction": ("fail", False, "Same employee and merchant with expense dates at most split_window_days apart: each item at/below the approval threshold but the sum crosses it, evading approval. A same-day cross-merchant aggregate of sub-threshold items crossing the threshold warns (mileage/per-diem included in that aggregate only; currencies never summed)."),
    "self-approval": ("fail", False, "Approver is the submitting employee (Unicode-aware identity folding incl. initials, homoglyphs, nicknames, token order, titles/suffixes, parenthetical/comma suffixes, and subset-token names), or approver_employee_id equals the report employee."),
    "approval-before-submission": ("fail", False, "Approval decision predates the report submission."),
    "approval-after-reimbursement": ("fail", False, "Approval decision is after the reimbursement payment."),
    "missing-approval": ("fail", False, "Approved/reimbursed report above the approval threshold (or any approved report) has no approving approval; or a submitted report above threshold awaits approval."),
    "approver-level-insufficient": ("fail", False, "No verified approval at or above the level required by the approval tiers for the report total."),
    "approver-level-inflated": ("fail", True, "Approval claims a level higher than the approver employee's recorded approval_level."),
    "approver-unverified": ("fail", False, "Approval tiers are supplied but an approving approval's approver_employee_id is null or unknown, so its claimed level cannot be verified and cannot satisfy a tier (fail); or the approver name does not match the approver employee record (warn)."),
    "approval-state-inconsistent": ("fail", False, "Approval/report/reimbursement fields contradict the report status (e.g. the latest decision is rejected on an approved/reimbursed report, approval on a draft, payment on a non-reimbursed report)."),
    "category-cap-exceeded": ("fail", False, "Per-employee category spend exceeds the daily or monthly category cap."),
    "per-diem-rate-exceeded": ("fail", False, "Per-diem rate_cents exceeds the policy maximum per-diem rate."),
    "per-diem-overlap": ("warn", False, "Two per-diem claims for one employee cover overlapping days."),
    "lodging-meals-cap": ("fail", False, "A single lodging or meals expense exceeds the category daily cap on its own (reported via category-cap-exceeded for aggregates; this rule is for single-item cap breaches)."),
    "restricted-category": ("fail", False, "Expense in a category listed in the export's restricted_categories (no category is restricted by default; alcohol/entertainment fail only when listed), or a personal expense claimed for reimbursement (always restricted)."),
    "receipt-missing": ("fail", False, "Expense above the receipt threshold has no receipt attached."),
    "receipt-incomplete": ("fail", False, "Expense above the receipt threshold has a receipt missing amount_cents or date; a hollow receipt shell is not evidence."),
    "receipt-mismatch": ("fail", False, "Receipt amount or date does not match the expense amount/date within tolerance."),
    "itemized-receipt-missing": ("fail", False, "Meals expense above the itemized threshold has a non-itemized receipt."),
    "attendees-purpose-missing": ("fail", False, "Entertainment/meals expense above the threshold lacks attendees or a business purpose."),
    "weekend-holiday-expense": ("warn", False, "Expense dated on a weekend or a supplied holiday (lodging/per-diem/travel exempt)."),
    "future-expense": ("fail", False, "Expense date is after the evaluation date."),
    "expense-outside-employment": ("fail", False, "Expense date is before employment_start or after employment_end."),
    "expense-after-submission": ("fail", True, "Expense date is after the report submission date."),
    "late-submission": ("warn", False, "Expense submitted more than the policy late-submission days after it was incurred (fail at twice the limit)."),
    "stale-approved-unreimbursed": ("warn", False, "Approved report still unreimbursed beyond the policy stale limit (fail at twice the limit)."),
    "pending-approval-stale": ("warn", False, "Submitted report awaiting a decision beyond the policy stale limit."),
    "reimbursement-before-approval": ("fail", False, "Reimbursement paid_at predates the approving approval (or no approval exists)."),
    "reimbursement-amount-mismatch": ("fail", False, "Reimbursement amount differs from the recomputed report total (over- or under-payment)."),
    "duplicate-payment-reference": ("fail", True, "The same payment_ref (NFKC/zero-width/whitespace/casefold-normalized) is used for more than one reimbursement."),
    "mileage-commute": ("fail", False, "Mileage claim flagged as commute; commuting is not reimbursable."),
    "mileage-odometer-mismatch": ("warn", False, "Odometer end-start does not match claimed distance_km within 1 km, or odometer runs backwards."),
    "mileage-rate-exceeded": ("fail", False, "Mileage rate_cents_per_km exceeds the policy maximum mileage rate."),
    "round-amount": ("warn", False, "Suspiciously round amount at/above the policy round-amount floor with no receipt, or an exact threshold-skirting amount just below the approval threshold."),
    "empty-report": ("fail", False, "Report has no expenses (warn for drafts)."),
    "employee-without-reports": ("warn", False, "Employee has no expense reports in the export (waivable)."),
    "employee-concentration": ("warn", False, "One employee accounts for more than the policy share of spend in a currency."),
    "invalid-waiver": ("fail", True, "Waiver is expired, self-approved (Unicode-aware folding; approver must also differ from the scoped employee, the report/expense owner, and the owner of every matched finding — including null-scope waivers), filler-reasoned, over-long, or references an unknown rule/employee/report/expense."),
    "waiver-integrity-attempt": ("fail", True, "A waiver attempted to waive an integrity finding; integrity findings are unwaivable."),
    "unused-waiver": ("warn", False, "A valid waiver matched no finding."),
}

# policy field -> (default, hard_min, hard_max)
# Weakening = moving toward the permissive side; values are clamped to the
# hard bound and a policy-weakening finding is emitted.
POLICY_SPEC = {
    "max_export_age_days": (Decimal("7"), Decimal("0"), Decimal("30")),
    "future_tolerance_hours": (Decimal("1"), Decimal("0"), Decimal("24")),
    "receipt_required_above_cents": (Decimal("2500"), Decimal("0"), Decimal("25000")),
    "approval_required_above_cents": (Decimal("10000"), Decimal("0"), Decimal("100000")),
    "split_window_days": (Decimal("3"), Decimal("1"), Decimal("365")),
    "near_duplicate_window_days": (Decimal("7"), Decimal("1"), Decimal("365")),
    "late_submission_days": (Decimal("30"), Decimal("1"), Decimal("90")),
    "stale_approved_days": (Decimal("30"), Decimal("1"), Decimal("90")),
    "pending_approval_days": (Decimal("14"), Decimal("1"), Decimal("60")),
    "entertainment_attendee_above_cents": (Decimal("5000"), Decimal("0"), Decimal("50000")),
    "itemized_meal_above_cents": (Decimal("5000"), Decimal("0"), Decimal("50000")),
    "per_diem_max_rate_cents": (Decimal("15000"), Decimal("0"), Decimal("100000")),
    "mileage_max_rate_cents_per_km": (Decimal("100"), Decimal("0"), Decimal("1000")),
    "receipt_amount_tolerance_cents": (Decimal("0"), Decimal("0"), Decimal("100")),
    "receipt_date_tolerance_days": (Decimal("7"), Decimal("0"), Decimal("30")),
    "round_amount_floor_cents": (Decimal("10000"), Decimal("0"), Decimal("1000000")),
    "employee_concentration_warn_percent": (Decimal("60"), Decimal("1"), Decimal("95")),
    "waiver_max_days": (Decimal("180"), Decimal("1"), Decimal("365")),
}
# Fields where a *lower* value weakens (hard floor binds); for all others
# a *higher* value weakens (hard cap binds).
POLICY_FLOOR_FIELDS = {"split_window_days", "near_duplicate_window_days"}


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
    if len(text.lstrip("-")) > 18:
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


_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def parse_date(value):
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value.strip()):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value):
    return isinstance(value, (int, Decimal)) and not isinstance(value, bool)


def as_decimal(value):
    return value if isinstance(value, Decimal) else Decimal(value)


_ZERO_WIDTH = dict.fromkeys(
    map(ord, "\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d"
             "\u202e\u2060\ufeff\u00ad"), None)


def normalize_ref(value):
    """Normalize a receipt/payment reference for duplicate detection:
    NFKC (fullwidth and compatibility respellings fold to ASCII),
    zero-width/format characters stripped, internal whitespace
    collapsed, stripped and casefolded. 'ｐａｙ-1', 'pay\\u200b-1' and
    ' PAY-1 ' are the same reference."""
    text = unicodedata.normalize("NFKC", value)
    text = text.translate(_ZERO_WIDTH)
    return " ".join(text.casefold().split())


def dec_str(value):
    if value == value.to_integral_value():
        return str(int(value))
    return format(value.normalize(), "f")


_HOMOGLYPHS = {}
for _src, _dst in (("аеорсхуАВЕКМНОРСТХ", "aeopcxyABEKMHOPCTX"),
                   ("αειορτυχΑΒΕΗΙΚΜΝΟΡΤΧΖ", "aeioppyxABEHIKMNOPTXZ"),
                   ("іјѕһІЈЅҺ", "ijshIJSH")):
    for _a, _b in zip(_src, _dst):
        _HOMOGLYPHS[_a] = _b
_NICKNAMES = {"bob": "robert", "rob": "robert", "bill": "william",
              "will": "william", "jim": "james", "jimmy": "james",
              "joe": "joseph", "mike": "michael", "mick": "michael",
              "dave": "david", "steve": "steven", "chris": "christopher",
              "tom": "thomas", "dan": "daniel", "sam": "samuel",
              "ben": "benjamin", "alex": "alexander", "nick": "nicholas",
              "kate": "katherine", "liz": "elizabeth", "beth": "elizabeth"}


_NAME_TITLES = {"dr", "mr", "mrs", "ms", "miss", "mx", "prof", "professor",
                "rev", "reverend", "hon", "sir", "madam", "madame", "fr",
                "rabbi", "doctor"}
_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "md", "phd", "edd", "dmd",
                  "dds", "do", "rn", "cpa", "esq", "esquire", "pe", "jd",
                  "mba", "bsc", "msc"}
_NAME_ROLES = {"manager", "director", "ceo", "cfo", "coo", "cto", "vp",
               "president", "supervisor", "approver", "finance", "head",
               "lead", "chief", "officer", "owner", "admin", "hr",
               "accounting", "controller", "partner", "founder"}


def fold_person(name):
    """Unicode-aware person-name folding: homoglyphs, accents, case,
    punctuation, 'Surname, First' order, bounded nicknames, leading
    titles (Dr/Mrs/Prof/...), trailing suffixes/credentials
    (Jr/Sr/II/MD/PhD/Esq/...), parenthetical suffixes, and comma role
    suffixes ('Dana Levi, Manager'). Returns a token list. Distinct
    full names (Ann/Anna, Emma/Ethan) stay distinct."""
    if not isinstance(name, str):
        return []
    text = "".join(_HOMOGLYPHS.get(ch, ch) for ch in name)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.casefold()
    # Parenthetical/bracketed suffixes carry roles, not identity:
    # "Dana Levi (Manager)" -> "dana levi".
    text = re.sub(r"\([^)]*\)", " ", text)
    text = re.sub(r"\[[^\]]*\]", " ", text)
    if "," in text:
        parts = [p.strip() for p in text.split(",", 1)]
        if len(parts) == 2 and all(parts):
            right_tokens = re.findall(r"[^\W_]+", parts[1], flags=re.UNICODE)
            if right_tokens and all(
                    t in _NAME_ROLES or t in _NAME_SUFFIXES
                    or t in _NAME_TITLES for t in right_tokens):
                text = parts[0]          # "Dana Levi, Manager"
            else:
                text = parts[1] + " " + parts[0]   # "Levi, Dana"
    tokens = re.findall(r"[^\W_]+", text, flags=re.UNICODE)
    while tokens and tokens[0] in _NAME_TITLES:
        tokens.pop(0)
    while tokens and tokens[-1] in _NAME_SUFFIXES:
        tokens.pop()
    # A role word left dangling at either end is not identity either.
    while len(tokens) > 2 and tokens[-1] in _NAME_ROLES:
        tokens.pop()
    return [_NICKNAMES.get(t, t) for t in tokens]


def _tokens_pair_up(ta, tb):
    """Order-insensitive pairing: each pair equal or one side a
    single-letter initial of the other. Full given names must match
    exactly (after nickname folding), so Emma Blair != Ethan Blair."""
    if len(ta) != len(tb):
        return False
    if len(ta) > 8:
        return sorted(ta) == sorted(tb)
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
    ta, tb = fold_person(a), fold_person(b)
    if not ta or not tb:
        return False
    if ta == tb or sorted(ta) == sorted(tb):
        return True
    if "".join(ta) == "".join(tb):
        return True
    if _tokens_pair_up(ta, tb):
        return True
    # Subset-token match: every token of the shorter name (>= 2 tokens)
    # pairs with a distinct token of the longer name, equal or a
    # single-letter initial. Catches extra middle/married/role tokens
    # ("Dana Levi" vs "Dana Levi Cohen") without merging distinct full
    # given names (Ann != Anna, Emma != Ethan) or a single common token
    # ("Levi" alone never matches "Dana Levi").
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(short) >= 2 and len(long_) > len(short) and len(long_) <= 10:
        used = [False] * len(long_)

        def pair_subset(i):
            if i == len(short):
                return True
            x = short[i]
            for exact_only in (True, False):
                for j, y in enumerate(long_):
                    if used[j]:
                        continue
                    if exact_only:
                        ok = x == y
                    else:
                        ok = (len(x) == 1 and y.startswith(x)) or \
                            (len(y) == 1 and x.startswith(y))
                    if ok:
                        used[j] = True
                        if pair_subset(i + 1):
                            return True
                        used[j] = False
            return False

        if pair_subset(0):
            return True
    # Surname + initial against a longer full name, either order.
    for short, full in ((ta, tb), (tb, ta)):
        long_tokens = [t for t in short if len(t) > 1]
        initials = [t for t in short if len(t) == 1]
        if len(short) == 2 and len(long_tokens) == 1 and len(initials) == 1 \
                and len(full) > 2 and long_tokens[0] in full and \
                any(t != long_tokens[0] and t.startswith(initials[0])
                    for t in full):
            return True
    # Surname + first-initial with an initial on one side (middle name
    # present on one side only). Two full distinct given names never merge.
    if len(ta) >= 2 and len(tb) >= 2:
        def surname_initial(tokens):
            long_tokens = [t for t in tokens if len(t) > 1]
            return (long_tokens[-1] if long_tokens else None,
                    tokens[0][0] if tokens[0] else None)
        sa, ia = surname_initial(ta)
        sb, ib = surname_initial(tb)
        if sa and sa == sb and ia and ib and ia == ib:
            if len(ta[0]) == 1 or len(tb[0]) == 1 or ta[0] == tb[0]:
                return True
    return False


_MERCHANT_SUFFIXES = {"inc", "llc", "ltd", "corp", "co", "company", "gmbh",
                      "plc", "bv", "sarl", "pty", "the"}
_MERCHANT_GENERIC = {"store", "stores", "shop", "branch", "location",
                     "outlet"}
_LEET = {"0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t",
         "@": "a", "$": "s"}


def norm_merchant(text):
    """Merchant normalization: homoglyphs/accents/case/punctuation,
    parenthetical location suffixes, leading 'the', trailing legal
    suffixes, generic store/branch words, store numbers ('#123',
    trailing digit runs, pure-number tokens), and leetspeak digits
    inside mixed alphanumeric tokens ('0ffice Dep0t' -> 'office depot')."""
    folded = "".join(_HOMOGLYPHS.get(ch, ch) for ch in str(text))
    folded = unicodedata.normalize("NFKD", folded)
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    folded = folded.casefold()
    folded = re.sub(r"\([^)]*\)", " ", folded)
    folded = re.sub(r"\[[^\]]*\]", " ", folded)
    tokens = []
    for token in re.findall(r"[^\W_]+", folded, flags=re.UNICODE):
        if token.isdigit():
            continue                      # store number / branch id
        token = re.sub(r"\d+$", "", token)   # "depot123" -> "depot"
        if any(ch.isdigit() for ch in token):
            token = "".join(_LEET.get(ch, ch) for ch in token)
        token = re.sub(r"[^0-9a-z]", "", token) \
            if token.isascii() else token
        if token:
            tokens.append(token)
    while tokens and tokens[0] == "the":
        tokens.pop(0)
    while tokens and tokens[-1] in _MERCHANT_SUFFIXES:
        tokens.pop()
    tokens = [t for t in tokens if t not in _MERCHANT_GENERIC] or tokens
    return " ".join(tokens)


def merchants_match(norm_a, norm_b):
    """True when two normalized merchants plausibly name the same
    merchant: equal, equal with spaces removed ('officedepot' vs
    'office depot'), or one token set a subset of the other
    ('office depot' vs 'office depot downtown')."""
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    if norm_a.replace(" ", "") == norm_b.replace(" ", ""):
        return True
    ta, tb = set(norm_a.split()), set(norm_b.split())
    return ta <= tb or tb <= ta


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
    __slots__ = ("rule", "severity", "message", "employee_id", "report_id",
                 "expense_id", "remediation", "deadline", "cents_at_risk",
                 "currency", "integrity", "waived")

    def __init__(self, rule, message, severity=None, employee_id=None,
                 report_id=None, expense_id=None, remediation="",
                 deadline=None, cents_at_risk=None, currency=None):
        self.rule = rule
        default_sev, integrity, _ = RULES[rule]
        self.severity = severity or default_sev
        self.integrity = integrity
        self.message = message
        self.employee_id = employee_id
        self.report_id = report_id
        self.expense_id = expense_id
        self.remediation = remediation or \
            "Review and correct the export or the underlying expense record."
        self.deadline = deadline
        self.cents_at_risk = cents_at_risk
        self.currency = currency
        self.waived = False

    def to_dict(self):
        return {
            "rule": self.rule,
            "severity": self.severity,
            "integrity": self.integrity,
            "waived": self.waived,
            "employee_id": self.employee_id,
            "report_id": self.report_id,
            "expense_id": self.expense_id,
            "message": self.message,
            "remediation": self.remediation,
            "deadline": self.deadline,
            "cents_at_risk": self.cents_at_risk,
            "currency": self.currency,
        }


TOP_FIELDS = {"generated_at", "employees", "reports", "expenses",
              "approvals", "holidays", "category_caps", "approval_tiers",
              "restricted_categories", "policy", "waivers",
              "declared_summary"}
EMPLOYEE_FIELDS = {"id", "name", "manager_name", "approval_level",
                   "employment_start", "employment_end", "home_currency"}
REPORT_FIELDS = {"id", "employee_id", "status", "submitted_at", "currency",
                 "declared_total_cents", "declared_category_totals",
                 "reimbursement"}
REIMBURSEMENT_FIELDS = {"paid_at", "amount_cents", "payment_ref"}
EXPENSE_FIELDS = {"id", "report_id", "date", "category", "merchant",
                  "amount_cents", "currency", "receipt", "attendees",
                  "business_purpose", "per_diem", "mileage", "description"}
RECEIPT_FIELDS = {"receipt_id", "receipt_hash", "amount_cents", "date",
                  "itemized"}
PER_DIEM_FIELDS = {"days", "rate_cents"}
MILEAGE_FIELDS = {"distance_km", "rate_cents_per_km", "commute",
                  "odometer_start_km", "odometer_end_km"}
APPROVAL_FIELDS = {"id", "report_id", "approver_name",
                   "approver_employee_id", "level", "decision", "decided_at"}
HOLIDAY_FIELDS = {"date", "name"}
CAP_FIELDS = {"category", "currency", "daily_cap_cents", "monthly_cap_cents"}
TIER_FIELDS = {"min_amount_cents", "required_level"}
WAIVER_FIELDS = {"rule", "employee_id", "report_id", "expense_id",
                 "approver", "requested_by", "reason", "expires_at",
                 "approved_at"}
SUMMARY_FIELDS = {"employee_count", "report_count", "expense_count",
                  "total_cents_by_currency",
                  "reimbursed_cents_by_currency"}
CURRENCY_RE = re.compile(r"[A-Z]{3}")


class Evaluator:
    def __init__(self, data, external_policy, now, masked=False):
        self.data = data
        self.external_policy = external_policy
        self.now = now
        self.masked = masked
        self.findings = []
        self.skipped = Counter()
        self.skipped_reasons = {}
        self.sensitive = []
        self.employees = {}
        self.reports = {}
        self.expenses = []          # evaluated expense records
        self.expense_by_id = {}
        self.approvals = []
        self.holidays = set()       # date ordinals
        self.category_caps = []     # validated cap records
        self.approval_tiers = None  # None = absent (check skipped)
        self.restricted = set()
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

    def schema(self, message, **ids):
        return self.add(
            "schema-validation", message,
            remediation="Fix the exporter to match docs/protocol.md exactly; "
                        "unknown or mistyped fields fail closed.", **ids)

    def mark_sensitive(self, value):
        if isinstance(value, str) and value:
            self.sensitive.append(value)

    def check_fields(self, obj, allowed, where, required=None, **ids):
        """Unknown fields fail; missing required fields fail. Optional
        fields (allowed - required) may be absent but not mistyped."""
        if required is None:
            required = allowed
        ok = True
        if not isinstance(obj, dict):
            self.schema(f"{where} must be an object", **ids)
            return False
        for key in obj:
            if key not in allowed:
                self.mark_sensitive(key)
                self.schema(f"{where} has unknown field '{key}'", **ids)
                ok = False
        for key in sorted(required):
            if key not in obj:
                self.schema(f"{where} is missing required field '{key}'", **ids)
                ok = False
        return ok

    def valid_string(self, value, where, max_len=MAX_STRING,
                     allow_blank=False, **ids):
        if not isinstance(value, str):
            self.schema(f"{where} must be a string", **ids)
            return None
        if len(value) > max_len:
            raise InputError(f"{where} exceeds string length cap")
        if not allow_blank and not value.strip():
            self.schema(f"{where} must not be blank", **ids)
            return None
        return value

    def valid_cents(self, value, where, allow_zero=True, **ids):
        if not is_int(value):
            self.schema(f"{where} must be an integer number of cents "
                        f"(floats are not money)", **ids)
            return None
        if abs(value) > MAX_CENTS:
            raise InputError(f"{where} exceeds cents plausibility cap")
        if value < 0 or (value == 0 and not allow_zero):
            self.schema(f"{where} must be {'non-negative' if allow_zero else 'positive'}",
                        **ids)
            return None
        return value

    def valid_int_range(self, value, where, lo, hi, **ids):
        if not is_int(value):
            self.schema(f"{where} must be an integer", **ids)
            return None
        if value < lo or value > hi:
            self.schema(f"{where}={value} is outside [{lo}, {hi}]", **ids)
            return None
        return value

    def valid_currency(self, value, where, **ids):
        if not isinstance(value, str) or not CURRENCY_RE.fullmatch(value):
            self.mark_sensitive(value)
            self.schema(f"{where} must be a 3-letter uppercase currency code",
                        **ids)
            return None
        return value

    def valid_decimal(self, value, where, lo, hi, max_places=4, **ids):
        if not is_number(value):
            self.schema(f"{where} must be a number", **ids)
            return None
        dec = as_decimal(value)
        if abs(dec) > hi:
            raise InputError(f"{where} exceeds plausibility cap")
        if -dec.as_tuple().exponent > max_places:
            self.schema(f"{where} has implausible precision "
                        f"(max {max_places} decimal places)", **ids)
            return None
        if dec < lo:
            self.schema(f"{where}={dec_str(dec)} is below {dec_str(lo)}", **ids)
            return None
        return dec

    # -- policy ----------------------------------------------------------
    def resolve_policy(self):
        embedded = self.data.get("policy")
        attempted = {}
        if "policy" in self.data and embedded is None:
            self.schema("policy is present but null; omit the field or "
                        "supply an object")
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
            attempted.update(self.external_policy)
        self.attempted_policy = dict(attempted)
        effective = {}
        for key, (default, hard_min, hard_max) in POLICY_SPEC.items():
            raw = attempted.get(key, default)
            supplied = key in attempted
            if not is_number(raw):
                if key in (self.external_policy or {}):
                    raise InputError(f"policy field '{key}' must be a number")
                self.schema(f"policy.{key} must be a number")
                raw = default
                supplied = False
            value = as_decimal(raw)
            if supplied and isinstance(raw, Decimal):
                # JSON floats parse to Decimal; every policy field is
                # integer cents/days/percent/hours, so any float value
                # is rejected — fractional (2500.5) and integral
                # (2500.0) alike — never rounded or truncated.
                if key in (self.external_policy or {}):
                    raise InputError(
                        f"policy field '{key}' must be an integer")
                self.schema(f"policy.{key} must be an integer "
                            f"(float policy values, including integral "
                            f"floats like 2500.0, are rejected)")
                value = default
            if value < 0:
                if key in (self.external_policy or {}):
                    raise InputError(f"policy field '{key}' is out of range")
                self.schema(f"policy.{key} is out of range")
                value = default
            clamped = value
            if key in POLICY_FLOOR_FIELDS:
                if value < hard_min:
                    clamped = hard_min
            elif value > hard_max:
                clamped = hard_max
            if clamped != value:
                self.add("policy-weakening",
                         f"policy {key}={dec_str(value)} attempts to weaken past the hard "
                         f"{'floor' if key in POLICY_FLOOR_FIELDS else 'cap'} "
                         f"{dec_str(clamped)}; clamped to {dec_str(clamped)}",
                         remediation=f"Set {key} within the hard bound in docs/protocol.md.")
            effective[key] = clamped
        # Receipt evidence must not be weaker than the approval gate.
        if effective["receipt_required_above_cents"] > \
                effective["approval_required_above_cents"]:
            self.add("policy-weakening",
                     "receipt_required_above_cents exceeds approval_required_above_cents; "
                     "receipt threshold clamped to the approval threshold",
                     remediation="Set receipt_required_above_cents <= approval_required_above_cents.")
            effective["receipt_required_above_cents"] = \
                effective["approval_required_above_cents"]
        self.policy = effective

    def pol(self, key):
        return self.policy[key]

    def pol_int(self, key):
        return int(self.policy[key])

    # -- loaders ---------------------------------------------------------
    def load_employees(self, raw_list):
        if len(raw_list) > MAX_EMPLOYEES:
            raise InputError("employees count exceeds plausibility cap")
        for index, raw in enumerate(raw_list):
            where = f"employees[{index}]"
            if not isinstance(raw, dict):
                self.schema(f"{where} must be an object")
                continue
            eid = raw.get("id") if isinstance(raw.get("id"), str) else None
            self.check_fields(raw, EMPLOYEE_FIELDS, where, employee_id=eid)
            eid = self.valid_string(raw.get("id"), f"{where}.id", MAX_ID)
            if eid is None:
                continue
            self.mark_sensitive(eid)
            if eid in self.employees:
                self.add("duplicate-id",
                         f"duplicate employee id '{eid}'; first copy kept",
                         employee_id=eid,
                         remediation="Emit each employee once with a unique id.")
                continue
            name = self.valid_string(raw.get("name"), f"{where}.name",
                                     employee_id=eid)
            self.mark_sensitive(name)
            manager = raw.get("manager_name")
            if manager is not None:
                manager = self.valid_string(manager, f"{where}.manager_name",
                                            employee_id=eid)
                self.mark_sensitive(manager)
            level = self.valid_int_range(raw.get("approval_level"),
                                         f"{where}.approval_level", 0, 10,
                                         employee_id=eid)
            start = end = None
            for field in ("employment_start", "employment_end"):
                value = raw.get(field)
                if value is not None:
                    parsed = parse_date(value)
                    if parsed is None:
                        self.schema(f"{where}.{field} must be a YYYY-MM-DD date or null",
                                    employee_id=eid)
                    elif field == "employment_start":
                        start = parsed
                    else:
                        end = parsed
            if start and end and end < start:
                self.schema(f"{where}.employment_end is before employment_start",
                            employee_id=eid)
            currency = self.valid_currency(raw.get("home_currency"),
                                           f"{where}.home_currency",
                                           employee_id=eid)
            self.employees[eid] = {
                "id": eid, "name": name, "manager_name": manager,
                "approval_level": level, "employment_start": start,
                "employment_end": end, "home_currency": currency,
            }

    def load_reports(self, raw_list):
        if len(raw_list) > MAX_REPORTS:
            raise InputError("reports count exceeds plausibility cap")
        for index, raw in enumerate(raw_list):
            where = f"reports[{index}]"
            if not isinstance(raw, dict):
                self.schema(f"{where} must be an object")
                continue
            rid = raw.get("id") if isinstance(raw.get("id"), str) else None
            self.check_fields(raw, REPORT_FIELDS, where, report_id=rid)
            rid = self.valid_string(raw.get("id"), f"{where}.id", MAX_ID)
            if rid is None:
                continue
            self.mark_sensitive(rid)
            if rid in self.reports:
                self.add("duplicate-id",
                         f"duplicate report id '{rid}'; first copy kept",
                         report_id=rid,
                         remediation="Emit each report once with a unique id.")
                continue
            employee_id = self.valid_string(raw.get("employee_id"),
                                            f"{where}.employee_id", MAX_ID,
                                            report_id=rid)
            self.mark_sensitive(employee_id)
            if employee_id is not None and employee_id not in self.employees:
                self.add("dangling-reference",
                         f"report '{rid}' references unknown employee '{employee_id}'",
                         report_id=rid, employee_id=employee_id,
                         remediation="Export the employee or fix employee_id.")
            status = raw.get("status")
            if status not in REPORT_STATUSES:
                self.mark_sensitive(status)
                self.schema(f"{where}.status must be one of "
                            f"{'|'.join(sorted(REPORT_STATUSES))}", report_id=rid)
                status = None
            submitted = None
            raw_submitted = raw.get("submitted_at")
            if raw_submitted is not None:
                submitted = parse_timestamp(raw_submitted)
                if submitted is None:
                    self.schema(f"{where}.submitted_at must be a timezone-aware "
                                f"timestamp or null", report_id=rid)
            currency = self.valid_currency(raw.get("currency"),
                                           f"{where}.currency", report_id=rid)
            declared_total = raw.get("declared_total_cents")
            if declared_total is not None:
                declared_total = self.valid_cents(
                    declared_total, f"{where}.declared_total_cents",
                    report_id=rid)
            declared_cats = raw.get("declared_category_totals")
            if declared_cats is not None:
                if not isinstance(declared_cats, dict):
                    self.schema(f"{where}.declared_category_totals must be an "
                                f"object or null", report_id=rid)
                    declared_cats = None
                else:
                    cleaned = {}
                    for cat, value in declared_cats.items():
                        if cat not in CATEGORIES:
                            self.mark_sensitive(cat)
                            self.schema(f"{where}.declared_category_totals has "
                                        f"unknown category '{cat}'", report_id=rid)
                            continue
                        cents = self.valid_cents(
                            value, f"{where}.declared_category_totals.{cat}",
                            report_id=rid)
                        if cents is not None:
                            cleaned[cat] = cents
                    declared_cats = cleaned
            reimbursement = self.load_reimbursement(raw.get("reimbursement"),
                                                   where, rid)
            self.reports[rid] = {
                "id": rid, "employee_id": employee_id, "status": status,
                "submitted_at": submitted, "currency": currency,
                "declared_total_cents": declared_total,
                "declared_category_totals": declared_cats,
                "reimbursement": reimbursement,
                "expenses": [], "total_cents": 0, "category_totals": {},
            }

    def load_reimbursement(self, raw, where, rid):
        empty = {"paid_at": None, "amount_cents": None, "payment_ref": None}
        if raw is None:
            return empty
        if not isinstance(raw, dict):
            self.schema(f"{where}.reimbursement must be an object or null",
                        report_id=rid)
            return empty
        self.check_fields(raw, REIMBURSEMENT_FIELDS,
                          f"{where}.reimbursement", report_id=rid)
        paid_at = None
        if raw.get("paid_at") is not None:
            paid_at = parse_timestamp(raw.get("paid_at"))
            if paid_at is None:
                self.schema(f"{where}.reimbursement.paid_at must be a "
                            f"timezone-aware timestamp or null", report_id=rid)
        amount = raw.get("amount_cents")
        if amount is not None:
            amount = self.valid_cents(amount,
                                      f"{where}.reimbursement.amount_cents",
                                      report_id=rid)
        ref = raw.get("payment_ref")
        if ref is not None:
            ref = self.valid_string(ref, f"{where}.reimbursement.payment_ref",
                                    report_id=rid)
            self.mark_sensitive(ref)
        return {"paid_at": paid_at, "amount_cents": amount, "payment_ref": ref}

    def load_expenses(self, raw_list):
        if len(raw_list) > MAX_EXPENSES:
            raise InputError("expenses count exceeds plausibility cap")
        for index, raw in enumerate(raw_list):
            where = f"expenses[{index}]"
            if not isinstance(raw, dict):
                self.schema(f"{where} must be an object")
                continue
            xid = raw.get("id") if isinstance(raw.get("id"), str) else None
            self.check_fields(raw, EXPENSE_FIELDS, where, expense_id=xid)
            xid = self.valid_string(raw.get("id"), f"{where}.id", MAX_ID)
            if xid is None:
                continue
            self.mark_sensitive(xid)
            if xid in self.expense_by_id:
                self.add("duplicate-id",
                         f"duplicate expense id '{xid}'; first copy kept",
                         expense_id=xid,
                         remediation="Emit each expense once with a unique id.")
                continue
            report_id = self.valid_string(raw.get("report_id"),
                                          f"{where}.report_id", MAX_ID,
                                          expense_id=xid)
            self.mark_sensitive(report_id)
            report = self.reports.get(report_id) if report_id else None
            if report_id is not None and report is None:
                self.add("dangling-reference",
                         f"expense '{xid}' references unknown report '{report_id}'",
                         expense_id=xid, report_id=report_id,
                         remediation="Export the report or fix report_id.")
            ids = {"expense_id": xid, "report_id": report_id,
                   "employee_id": report["employee_id"] if report else None}
            exp_date = parse_date(raw.get("date"))
            if exp_date is None:
                self.schema(f"{where}.date must be a YYYY-MM-DD date", **ids)
            category = raw.get("category")
            if category not in CATEGORIES:
                self.mark_sensitive(category)
                self.schema(f"{where}.category must be one of "
                            f"{'|'.join(sorted(CATEGORIES))}", **ids)
                category = None
            merchant = self.valid_string(raw.get("merchant"),
                                         f"{where}.merchant", **ids)
            self.mark_sensitive(merchant)
            amount = self.valid_cents(raw.get("amount_cents"),
                                      f"{where}.amount_cents",
                                      allow_zero=False, **ids)
            currency = self.valid_currency(raw.get("currency"),
                                           f"{where}.currency", **ids)
            receipt = self.load_receipt(raw.get("receipt"), where, ids)
            attendees = raw.get("attendees")
            if not isinstance(attendees, list):
                self.schema(f"{where}.attendees must be a list", **ids)
                attendees = []
            elif len(attendees) > MAX_ATTENDEES:
                raise InputError("attendees count exceeds plausibility cap")
            else:
                cleaned = []
                for person in attendees:
                    name = self.valid_string(person, f"{where}.attendees[]",
                                             **ids)
                    if name is not None:
                        cleaned.append(name)
                        self.mark_sensitive(name)
                attendees = cleaned
            purpose = raw.get("business_purpose")
            if purpose is not None:
                purpose = self.valid_string(purpose,
                                            f"{where}.business_purpose", **ids)
                self.mark_sensitive(purpose)
            description = raw.get("description")
            if description is not None:
                description = self.valid_string(description,
                                                f"{where}.description", **ids)
                self.mark_sensitive(description)
            per_diem = self.load_per_diem(raw.get("per_diem"), where, ids)
            mileage = self.load_mileage(raw.get("mileage"), where, ids)
            if category == "per_diem" and raw.get("per_diem") is None:
                self.schema(f"{where} category per_diem requires a per_diem "
                            f"object", **ids)
            if category == "mileage" and raw.get("mileage") is None:
                self.schema(f"{where} category mileage requires a mileage "
                            f"object", **ids)
            rec = {
                "id": xid, "report_id": report_id, "report": report,
                "employee_id": ids["employee_id"], "date": exp_date,
                "category": category, "merchant": merchant,
                "merchant_norm": norm_merchant(merchant) if merchant else "",
                "amount_cents": amount, "currency": currency,
                "receipt": receipt, "attendees": attendees,
                "business_purpose": purpose, "description": description,
                "per_diem": per_diem, "mileage": mileage,
            }
            self.expenses.append(rec)
            self.expense_by_id[xid] = rec
            if report is not None:
                report["expenses"].append(rec)
                if amount is not None:
                    report["total_cents"] += amount
                    if category is not None:
                        report["category_totals"][category] = \
                            report["category_totals"].get(category, 0) + amount

    def load_receipt(self, raw, where, ids):
        if raw is None:
            return None
        if not isinstance(raw, dict):
            self.schema(f"{where}.receipt must be an object or null", **ids)
            return None
        self.check_fields(raw, RECEIPT_FIELDS, f"{where}.receipt", **ids)
        receipt_id = raw.get("receipt_id")
        if receipt_id is not None:
            receipt_id = self.valid_string(receipt_id,
                                           f"{where}.receipt.receipt_id", **ids)
            self.mark_sensitive(receipt_id)
        receipt_hash = raw.get("receipt_hash")
        if receipt_hash is not None:
            receipt_hash = self.valid_string(receipt_hash,
                                             f"{where}.receipt.receipt_hash",
                                             **ids)
            self.mark_sensitive(receipt_hash)
        if receipt_id is None and receipt_hash is None:
            self.schema(f"{where}.receipt needs a receipt_id or receipt_hash",
                        **ids)
        amount = raw.get("amount_cents")
        if amount is not None:
            amount = self.valid_cents(amount, f"{where}.receipt.amount_cents",
                                      allow_zero=False, **ids)
        receipt_date = None
        if raw.get("date") is not None:
            receipt_date = parse_date(raw.get("date"))
            if receipt_date is None:
                self.schema(f"{where}.receipt.date must be YYYY-MM-DD or null",
                            **ids)
        itemized = raw.get("itemized")
        if not isinstance(itemized, bool):
            self.schema(f"{where}.receipt.itemized must be a boolean", **ids)
            itemized = None
        return {"receipt_id": receipt_id, "receipt_hash": receipt_hash,
                "amount_cents": amount, "date": receipt_date,
                "itemized": itemized}

    def load_per_diem(self, raw, where, ids):
        if raw is None:
            return None
        if not isinstance(raw, dict):
            self.schema(f"{where}.per_diem must be an object or null", **ids)
            return None
        self.check_fields(raw, PER_DIEM_FIELDS, f"{where}.per_diem", **ids)
        days = self.valid_int_range(raw.get("days"), f"{where}.per_diem.days",
                                    1, 366, **ids)
        rate = self.valid_cents(raw.get("rate_cents"),
                                f"{where}.per_diem.rate_cents",
                                allow_zero=False, **ids)
        if days is None or rate is None:
            return None
        return {"days": days, "rate_cents": rate}

    def load_mileage(self, raw, where, ids):
        if raw is None:
            return None
        if not isinstance(raw, dict):
            self.schema(f"{where}.mileage must be an object or null", **ids)
            return None
        self.check_fields(raw, MILEAGE_FIELDS, f"{where}.mileage", **ids)
        distance = self.valid_decimal(raw.get("distance_km"),
                                      f"{where}.mileage.distance_km",
                                      Decimal(0), MAX_DISTANCE_KM, **ids)
        if distance is not None and distance == 0:
            self.schema(f"{where}.mileage.distance_km must be positive", **ids)
            distance = None
        rate = self.valid_decimal(raw.get("rate_cents_per_km"),
                                  f"{where}.mileage.rate_cents_per_km",
                                  Decimal(0), MAX_RATE_CENTS, **ids)
        if rate is not None and rate == 0:
            self.schema(f"{where}.mileage.rate_cents_per_km must be positive",
                        **ids)
            rate = None
        commute = raw.get("commute")
        if not isinstance(commute, bool):
            self.schema(f"{where}.mileage.commute must be a boolean", **ids)
            commute = None
        odo = {}
        for field in ("odometer_start_km", "odometer_end_km"):
            value = raw.get(field)
            if value is None:
                odo[field] = None
            else:
                odo[field] = self.valid_decimal(
                    value, f"{where}.mileage.{field}", Decimal(0),
                    Decimal(10000000), **ids)
        if distance is None or rate is None:
            return None
        return {"distance_km": distance, "rate_cents_per_km": rate,
                "commute": commute,
                "odometer_start_km": odo["odometer_start_km"],
                "odometer_end_km": odo["odometer_end_km"]}

    def load_approvals(self, raw_list):
        if len(raw_list) > MAX_APPROVALS:
            raise InputError("approvals count exceeds plausibility cap")
        seen = set()
        for index, raw in enumerate(raw_list):
            where = f"approvals[{index}]"
            if not isinstance(raw, dict):
                self.schema(f"{where} must be an object")
                continue
            self.check_fields(raw, APPROVAL_FIELDS, where,
                              report_id=raw.get("report_id")
                              if isinstance(raw.get("report_id"), str) else None)
            aid = self.valid_string(raw.get("id"), f"{where}.id", MAX_ID)
            if aid is None:
                continue
            self.mark_sensitive(aid)
            if aid in seen:
                self.add("duplicate-id",
                         f"duplicate approval id '{aid}'; first copy kept",
                         remediation="Emit each approval once with a unique id.")
                continue
            seen.add(aid)
            report_id = self.valid_string(raw.get("report_id"),
                                          f"{where}.report_id", MAX_ID)
            self.mark_sensitive(report_id)
            report = self.reports.get(report_id) if report_id else None
            if report_id is not None and report is None:
                self.add("dangling-reference",
                         f"approval '{aid}' references unknown report '{report_id}'",
                         report_id=report_id,
                         remediation="Export the report or fix report_id.")
            ids = {"report_id": report_id,
                   "employee_id": report["employee_id"] if report else None}
            approver = self.valid_string(raw.get("approver_name"),
                                         f"{where}.approver_name", **ids)
            self.mark_sensitive(approver)
            approver_emp = raw.get("approver_employee_id")
            if approver_emp is not None:
                approver_emp = self.valid_string(
                    approver_emp, f"{where}.approver_employee_id", MAX_ID, **ids)
                self.mark_sensitive(approver_emp)
                if approver_emp is not None and \
                        approver_emp not in self.employees:
                    self.add("dangling-reference",
                             f"approval '{aid}' references unknown approver "
                             f"employee '{approver_emp}'",
                             employee_id=approver_emp, report_id=report_id,
                             remediation="Export the approver employee or fix "
                                         "approver_employee_id.")
            level = self.valid_int_range(raw.get("level"), f"{where}.level",
                                         0, 10, **ids)
            decision = raw.get("decision")
            if decision not in ("approved", "rejected"):
                self.mark_sensitive(decision)
                self.schema(f"{where}.decision must be approved|rejected", **ids)
                decision = None
            decided = parse_timestamp(raw.get("decided_at"))
            if decided is None:
                self.schema(f"{where}.decided_at must be a timezone-aware "
                            f"timestamp", **ids)
            self.approvals.append({
                "id": aid, "report_id": report_id, "report": report,
                "approver_name": approver,
                "approver_employee_id": approver_emp,
                "level": level, "decision": decision, "decided_at": decided,
            })

    def load_reference_data(self):
        # Optional sections may be omitted, never present-but-null:
        # null would silently disable the checks they feed.
        for field in ("holidays", "category_caps", "approval_tiers",
                      "restricted_categories"):
            if field in self.data and self.data[field] is None:
                self.schema(f"{field} is present but null; omit the field "
                            f"or supply a list")
        holidays = self.data.get("holidays")
        if holidays is not None:
            if not isinstance(holidays, list):
                self.schema("holidays must be a list")
            elif len(holidays) > MAX_HOLIDAYS:
                raise InputError("holidays count exceeds plausibility cap")
            else:
                for index, raw in enumerate(holidays):
                    where = f"holidays[{index}]"
                    if not isinstance(raw, dict):
                        self.schema(f"{where} must be an object")
                        continue
                    self.check_fields(raw, HOLIDAY_FIELDS, where)
                    day = parse_date(raw.get("date"))
                    if day is None:
                        self.schema(f"{where}.date must be YYYY-MM-DD")
                    else:
                        self.holidays.add(day.toordinal())
                    name = raw.get("name")
                    if name is not None:
                        self.valid_string(name, f"{where}.name")
                        self.mark_sensitive(name)
        caps = self.data.get("category_caps")
        if caps is not None:
            if not isinstance(caps, list):
                self.schema("category_caps must be a list")
            elif len(caps) > MAX_CAPS:
                raise InputError("category_caps count exceeds plausibility cap")
            else:
                seen = set()
                for index, raw in enumerate(caps):
                    where = f"category_caps[{index}]"
                    if not isinstance(raw, dict):
                        self.schema(f"{where} must be an object")
                        continue
                    self.check_fields(raw, CAP_FIELDS, where)
                    category = raw.get("category")
                    if category not in CATEGORIES:
                        self.mark_sensitive(category)
                        self.schema(f"{where}.category is not a known category")
                        continue
                    currency = self.valid_currency(raw.get("currency"),
                                                   f"{where}.currency")
                    daily = raw.get("daily_cap_cents")
                    if daily is not None:
                        daily = self.valid_cents(daily,
                                                 f"{where}.daily_cap_cents")
                    monthly = raw.get("monthly_cap_cents")
                    if monthly is not None:
                        monthly = self.valid_cents(monthly,
                                                   f"{where}.monthly_cap_cents")
                    if daily is None and monthly is None:
                        self.schema(f"{where} needs a daily or monthly cap")
                        continue
                    key = (category, currency)
                    if key in seen:
                        self.schema(f"{where} duplicates the cap for "
                                    f"{category}/{currency}")
                        continue
                    seen.add(key)
                    self.category_caps.append({
                        "category": category, "currency": currency,
                        "daily_cap_cents": daily,
                        "monthly_cap_cents": monthly})
        tiers = self.data.get("approval_tiers")
        if tiers is not None:
            if not isinstance(tiers, list):
                self.schema("approval_tiers must be a list")
            elif len(tiers) > MAX_TIERS:
                raise InputError("approval_tiers count exceeds plausibility cap")
            else:
                parsed = []
                for index, raw in enumerate(tiers):
                    where = f"approval_tiers[{index}]"
                    if not isinstance(raw, dict):
                        self.schema(f"{where} must be an object")
                        continue
                    self.check_fields(raw, TIER_FIELDS, where)
                    minimum = self.valid_cents(raw.get("min_amount_cents"),
                                               f"{where}.min_amount_cents")
                    level = self.valid_int_range(raw.get("required_level"),
                                                 f"{where}.required_level",
                                                 0, 10)
                    if minimum is not None and level is not None:
                        parsed.append({"min_amount_cents": minimum,
                                       "required_level": level})
                self.approval_tiers = parsed
        restricted = self.data.get("restricted_categories")
        if restricted is not None:
            if not isinstance(restricted, list):
                self.schema("restricted_categories must be a list")
            elif len(restricted) > len(CATEGORIES):
                raise InputError("restricted_categories exceeds plausibility cap")
            else:
                for cat in restricted:
                    if cat not in CATEGORIES:
                        self.mark_sensitive(cat)
                        self.schema(f"restricted_categories has unknown "
                                    f"category '{cat}'")
                    else:
                        self.restricted.add(cat)

    # -- per-expense checks ----------------------------------------------
    def active(self, rec):
        """Expense counts toward fraud checks unless its report is rejected."""
        report = rec["report"]
        return report is not None and report["status"] != "rejected"

    def check_expense(self, rec):
        report = rec["report"]
        ids = {"expense_id": rec["id"], "report_id": rec["report_id"],
               "employee_id": rec["employee_id"]}
        amount, currency = rec["amount_cents"], rec["currency"]
        money = {"cents_at_risk": amount, "currency": currency}
        if report is not None and currency is not None and \
                report["currency"] is not None and \
                currency != report["currency"]:
            self.add("currency-mismatch",
                     f"expense '{rec['id']}' currency {currency} differs from "
                     f"report '{rec['report_id']}' currency {report['currency']}",
                     remediation="Split mixed-currency reports; never convert.",
                     **ids, **money)
        category = rec["category"]
        if category == "personal":
            self.add("restricted-category",
                     f"expense '{rec['id']}' is category personal and is not "
                     f"reimbursable",
                     remediation="Remove personal expenses from the report.",
                     **ids, **money)
        elif category in self.restricted:
            self.add("restricted-category",
                     f"expense '{rec['id']}' category {category} is restricted "
                     f"by policy",
                     remediation="Remove the restricted expense or obtain a "
                                 "documented exception before claiming.",
                     **ids, **money)
        # Evidence.
        receipt = rec["receipt"]
        if amount is not None and receipt is None and \
                category not in ("mileage", "per_diem") and \
                amount > self.pol_int("receipt_required_above_cents"):
            self.add("receipt-missing",
                     f"expense '{rec['id']}' of {amount}c {currency} exceeds the "
                     f"receipt threshold "
                     f"{self.pol_int('receipt_required_above_cents')}c with no receipt",
                     remediation="Attach the receipt or remove the expense.",
                     **ids, **money)
        if amount is not None and receipt is not None and \
                category not in ("mileage", "per_diem") and \
                amount > self.pol_int("receipt_required_above_cents") and \
                (receipt["amount_cents"] is None or receipt["date"] is None):
            missing = [name for name, value in
                       (("amount_cents", receipt["amount_cents"]),
                        ("date", receipt["date"])) if value is None]
            self.add("receipt-incomplete",
                     f"expense '{rec['id']}' of {amount}c {currency} exceeds "
                     f"the receipt threshold but its receipt lacks "
                     f"{' and '.join(missing)}; a hollow receipt shell is "
                     f"not evidence",
                     remediation="Export the receipt amount and date, or "
                                 "remove the expense.",
                     **ids, **money)
        if receipt is not None and amount is not None:
            if receipt["amount_cents"] is not None and abs(
                    receipt["amount_cents"] - amount) > \
                    self.pol_int("receipt_amount_tolerance_cents"):
                self.add("receipt-mismatch",
                         f"expense '{rec['id']}' amount {amount}c but receipt "
                         f"amount {receipt['amount_cents']}c",
                         remediation="Correct the claimed amount to the receipt "
                                     "or attach the right receipt.",
                         **ids, cents_at_risk=abs(receipt["amount_cents"] - amount),
                         currency=currency)
            if receipt["date"] is not None and rec["date"] is not None and \
                    abs((receipt["date"] - rec["date"]).days) > \
                    self.pol_int("receipt_date_tolerance_days"):
                self.add("receipt-mismatch",
                         f"expense '{rec['id']}' dated {rec['date']} but receipt "
                         f"dated {receipt['date']}",
                         remediation="Correct the expense date or attach the "
                                     "right receipt.",
                         **ids, **money)
        if category == "meals" and amount is not None and \
                amount > self.pol_int("itemized_meal_above_cents"):
            if receipt is not None and receipt["itemized"] is False:
                self.add("itemized-receipt-missing",
                         f"meals expense '{rec['id']}' of {amount}c exceeds the "
                         f"itemized threshold but the receipt is not itemized",
                         remediation="Attach the itemized receipt.",
                         **ids, **money)
            elif receipt is None:
                self.skip("itemized-receipt",
                          "no receipt attached (receipt-missing covers it)")
        if category in ("entertainment", "meals") and amount is not None and \
                amount > self.pol_int("entertainment_attendee_above_cents"):
            missing = []
            if not rec["attendees"]:
                missing.append("attendees")
            if not rec["business_purpose"]:
                missing.append("business_purpose")
            if missing:
                self.add("attendees-purpose-missing",
                         f"{category} expense '{rec['id']}' of {amount}c lacks "
                         f"{' and '.join(missing)}",
                         remediation="Record who attended and the business "
                                     "purpose, or remove the expense.",
                         **ids, **money)
        # Per-diem recomputation.
        if rec["per_diem"] is not None and amount is not None:
            expected = rec["per_diem"]["days"] * rec["per_diem"]["rate_cents"]
            if expected != amount:
                self.add("per-diem-mismatch",
                         f"expense '{rec['id']}' per-diem {rec['per_diem']['days']}d x "
                         f"{rec['per_diem']['rate_cents']}c = {expected}c but claimed "
                         f"{amount}c",
                         remediation="Fix the exporter per-diem math and re-export.",
                         **ids, cents_at_risk=abs(expected - amount),
                         currency=currency)
            if rec["per_diem"]["rate_cents"] > \
                    self.pol_int("per_diem_max_rate_cents"):
                self.add("per-diem-rate-exceeded",
                         f"expense '{rec['id']}' per-diem rate "
                         f"{rec['per_diem']['rate_cents']}c/day exceeds policy max "
                         f"{self.pol_int('per_diem_max_rate_cents')}c/day",
                         remediation="Claim at or below the policy per-diem rate.",
                         **ids,
                         cents_at_risk=(rec["per_diem"]["rate_cents"] -
                                        self.pol_int("per_diem_max_rate_cents"))
                         * rec["per_diem"]["days"],
                         currency=currency)
        # Mileage recomputation.
        if rec["mileage"] is not None and amount is not None:
            m = rec["mileage"]
            expected = int((m["distance_km"] * m["rate_cents_per_km"])
                           .quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            if expected != amount:
                self.add("mileage-mismatch",
                         f"expense '{rec['id']}' mileage {dec_str(m['distance_km'])}km x "
                         f"{dec_str(m['rate_cents_per_km'])}c/km = {expected}c but "
                         f"claimed {amount}c",
                         remediation="Fix the exporter mileage math and re-export.",
                         **ids, cents_at_risk=abs(expected - amount),
                         currency=currency)
            if m["commute"] is True:
                self.add("mileage-commute",
                         f"expense '{rec['id']}' mileage is flagged as commute",
                         remediation="Remove commuting mileage from the claim.",
                         **ids, **money)
            if m["rate_cents_per_km"] > self.pol("mileage_max_rate_cents_per_km"):
                self.add("mileage-rate-exceeded",
                         f"expense '{rec['id']}' mileage rate "
                         f"{dec_str(m['rate_cents_per_km'])}c/km exceeds policy max "
                         f"{dec_str(self.pol('mileage_max_rate_cents_per_km'))}c/km",
                         remediation="Claim at or below the policy mileage rate.",
                         **ids, **money)
            start, end = m["odometer_start_km"], m["odometer_end_km"]
            if start is not None and end is not None:
                if end < start:
                    self.add("mileage-odometer-mismatch",
                             f"expense '{rec['id']}' odometer runs backwards "
                             f"({dec_str(start)} -> {dec_str(end)})",
                             remediation="Correct the odometer readings.",
                             **ids, **money)
                elif abs((end - start) - m["distance_km"]) > Decimal(1):
                    self.add("mileage-odometer-mismatch",
                             f"expense '{rec['id']}' odometer delta "
                             f"{dec_str(end - start)}km but claimed distance "
                             f"{dec_str(m['distance_km'])}km",
                             remediation="Reconcile distance with odometer readings.",
                             **ids, **money)
            else:
                self.skip("mileage-odometer", "odometer readings absent")
        # Timing.
        exp_date = rec["date"]
        if exp_date is not None:
            if exp_date.toordinal() > self.now.date().toordinal():
                self.add("future-expense",
                         f"expense '{rec['id']}' is dated {exp_date} after the "
                         f"evaluation date {self.now.date()}",
                         remediation="Correct the expense date; future expenses "
                                     "cannot be claimed.",
                         **ids, **money)
            employee = self.employees.get(rec["employee_id"] or "")
            if employee is not None:
                start, end = employee["employment_start"], \
                    employee["employment_end"]
                if start is None and end is None:
                    self.skip("employment-window",
                              "employment dates not supplied")
                elif (start and exp_date < start) or (end and exp_date > end):
                    self.add("expense-outside-employment",
                             f"expense '{rec['id']}' dated {exp_date} is outside "
                             f"the employment window "
                             f"{start or '...'}..{end or '...'}",
                             remediation="Remove expenses outside the "
                                         "employment window.",
                             **ids, **money)
            if category not in WEEKEND_EXEMPT and self.active(rec):
                if exp_date.weekday() >= 5:
                    self.add("weekend-holiday-expense",
                             f"expense '{rec['id']}' ({category}) is dated on a "
                             f"weekend ({exp_date})",
                             remediation="Confirm the business purpose for a "
                                         "weekend expense.",
                             **ids, **money)
                elif exp_date.toordinal() in self.holidays:
                    self.add("weekend-holiday-expense",
                             f"expense '{rec['id']}' ({category}) is dated on a "
                             f"supplied holiday ({exp_date})",
                             remediation="Confirm the business purpose for a "
                                         "holiday expense.",
                             **ids, **money)
            if report is not None and report["submitted_at"] is not None:
                submitted_date = report["submitted_at"].date()
                if exp_date > submitted_date:
                    self.add("expense-after-submission",
                             f"expense '{rec['id']}' dated {exp_date} is after "
                             f"report submission {submitted_date}",
                             remediation="Fix the exporter dates and re-export.",
                             **ids, **money)
                elif report["status"] in ("submitted", "approved", "reimbursed"):
                    lag = (submitted_date - exp_date).days
                    limit = self.pol_int("late_submission_days")
                    if lag > limit:
                        self.add("late-submission",
                                 f"expense '{rec['id']}' incurred {exp_date} was "
                                 f"submitted {lag} days later (policy {limit})",
                                 severity="fail" if lag > 2 * limit else "warn",
                                 remediation="Submit expenses within the policy "
                                             "window; late claims may be denied.",
                                 **ids, **money)
        # Round / threshold-skirting amounts.
        if amount is not None and self.active(rec):
            floor = self.pol_int("round_amount_floor_cents")
            threshold = self.pol_int("approval_required_above_cents")
            if amount >= floor and amount % 10000 == 0 and receipt is None:
                self.add("round-amount",
                         f"expense '{rec['id']}' is an exact round {amount}c "
                         f"with no receipt",
                         remediation="Attach evidence for round-amount claims.",
                         **ids, **money)
            elif threshold > 0 and threshold - max(1, threshold // 100) <= \
                    amount <= threshold and category not in ("per_diem", "mileage"):
                self.add("round-amount",
                         f"expense '{rec['id']}' amount {amount}c sits just at/"
                         f"below the approval threshold {threshold}c",
                         remediation="Confirm this is not threshold-skirting; "
                                     "route through approval if in doubt.",
                         **ids, **money)

    # -- cross-expense checks --------------------------------------------
    def check_duplicates_and_splits(self):
        active = [r for r in self.expenses if self.active(r)
                  and r["amount_cents"] is not None and r["date"] is not None
                  and r["merchant_norm"] and r["employee_id"]]
        # Exact duplicates.
        groups = defaultdict(list)
        for rec in active:
            groups[(rec["employee_id"], rec["amount_cents"],
                    rec["date"].toordinal(), rec["merchant_norm"],
                    rec["currency"])].append(rec)
        exact_ids = set()
        for key, members in groups.items():
            if len(members) < 2:
                continue
            members.sort(key=lambda r: r["id"])
            for extra in members[1:]:
                exact_ids.add(extra["id"])
                self.add("duplicate-expense",
                         f"expense '{extra['id']}' duplicates '{members[0]['id']}': "
                         f"same employee, {extra['amount_cents']}c "
                         f"{extra['currency']}, {extra['date']}, merchant "
                         f"'{extra['merchant']}'",
                         employee_id=extra["employee_id"],
                         report_id=extra["report_id"], expense_id=extra["id"],
                         cents_at_risk=extra["amount_cents"],
                         currency=extra["currency"],
                         remediation="Remove the duplicate claim; keep one copy.")
        # Receipt reuse (any report status except rejected).
        for field in ("receipt_id", "receipt_hash"):
            by_receipt = defaultdict(list)
            for rec in self.expenses:
                if not self.active(rec) or rec["receipt"] is None:
                    continue
                value = rec["receipt"].get(field)
                if value:
                    by_receipt[normalize_ref(value)].append(rec)
            for members in by_receipt.values():
                if len(members) < 2:
                    continue
                members.sort(key=lambda r: r["id"])
                for extra in members[1:]:
                    self.add("duplicate-receipt",
                             f"receipt {field} '{extra['receipt'][field]}' "
                             f"on expense "
                             f"'{extra['id']}' is already used by expense "
                             f"'{members[0]['id']}'",
                             employee_id=extra["employee_id"],
                             report_id=extra["report_id"],
                             expense_id=extra["id"],
                             cents_at_risk=extra["amount_cents"],
                             currency=extra["currency"],
                             remediation="One receipt supports one expense; "
                                         "remove the reuse.")
        # Near-duplicates: same employee/amount/merchant/currency,
        # different dates within the window (exact dupes excluded).
        window = self.pol_int("near_duplicate_window_days")
        by_key = defaultdict(list)
        for rec in active:
            by_key[(rec["employee_id"], rec["amount_cents"],
                    rec["merchant_norm"], rec["currency"])].append(rec)
        for members in by_key.values():
            if len(members) < 2:
                continue
            members.sort(key=lambda r: (r["date"].toordinal(), r["id"]))
            for i, later in enumerate(members):
                for earlier in members[:i]:
                    gap = later["date"].toordinal() - \
                        earlier["date"].toordinal()
                    if 0 < gap <= window and later["id"] not in exact_ids:
                        self.add("near-duplicate-expense",
                                 f"expense '{later['id']}' ({later['date']}) "
                                 f"near-duplicates '{earlier['id']}' "
                                 f"({earlier['date']}): same employee, "
                                 f"{later['amount_cents']}c {later['currency']}, "
                                 f"merchant '{later['merchant']}', {gap} day(s) apart",
                                 employee_id=later["employee_id"],
                                 report_id=later["report_id"],
                                 expense_id=later["id"],
                                 cents_at_risk=later["amount_cents"],
                                 currency=later["currency"],
                                 remediation="Confirm these are distinct "
                                             "purchases, not a resubmission.")
                        break
        # Merchant-variant near-duplicates: same employee/amount/currency
        # within the near-duplicate window (same or different dates) at
        # merchants that match only as variants (token subset or joined
        # words), not after normalization. Warn, not fail: distinct
        # branches can legitimately share an amount.
        variant_buckets = defaultdict(list)
        for rec in active:
            variant_buckets[(rec["employee_id"], rec["amount_cents"],
                             rec["currency"])].append(rec)
        for members in variant_buckets.values():
            norms = sorted({m["merchant_norm"] for m in members})
            if len(norms) < 2:
                continue
            if len(norms) > 500 or len(members) > 2000:
                self.skip("merchant-variant-duplicate",
                          "employee/amount/currency bucket too large for "
                          "pairwise merchant-variant comparison")
                continue
            members.sort(key=lambda r: (r["date"].toordinal(), r["id"]))
            reported = set()
            for i, later in enumerate(members):
                for earlier in members[:i]:
                    gap = later["date"].toordinal() - \
                        earlier["date"].toordinal()
                    if gap > window:
                        continue
                    if earlier["merchant_norm"] == later["merchant_norm"]:
                        continue
                    if not merchants_match(earlier["merchant_norm"],
                                           later["merchant_norm"]):
                        continue
                    if later["id"] in reported:
                        continue
                    reported.add(later["id"])
                    self.add("near-duplicate-expense",
                             f"expense '{later['id']}' ({later['date']}) "
                             f"near-duplicates '{earlier['id']}' "
                             f"({earlier['date']}): same employee, "
                             f"{later['amount_cents']}c {later['currency']}, "
                             f"merchant variants '{earlier['merchant']}' / "
                             f"'{later['merchant']}'",
                             employee_id=later["employee_id"],
                             report_id=later["report_id"],
                             expense_id=later["id"],
                             cents_at_risk=later["amount_cents"],
                             currency=later["currency"],
                             remediation="Confirm these are distinct "
                                         "purchases, not a resubmission "
                                         "under a merchant-name variant.")
                    break
        # Near-amount duplicates: same employee/merchant/day/currency,
        # amounts differing by at most 1 cent or 0.5% (adjacent amounts
        # in sorted order carry the minimum difference, so adjacent
        # pairs suffice to detect every such cluster).
        by_day = defaultdict(list)
        for rec in active:
            by_day[(rec["employee_id"], rec["date"].toordinal(),
                    rec["currency"])].append(rec)
        for members in by_day.values():
            if len(members) < 2:
                continue
            members.sort(key=lambda r: (r["amount_cents"], r["id"]))
            for idx, later in enumerate(members):
                for earlier in members[max(0, idx - 8):idx]:
                    diff = later["amount_cents"] - earlier["amount_cents"]
                    if diff == 0:
                        continue
                    if diff > 1 and diff * 200 > later["amount_cents"]:
                        continue
                    if not merchants_match(earlier["merchant_norm"],
                                           later["merchant_norm"]):
                        continue
                    self.add("near-duplicate-expense",
                             f"expense '{later['id']}' ({later['amount_cents']}c) "
                             f"near-duplicates '{earlier['id']}' "
                             f"({earlier['amount_cents']}c) on {later['date']}: "
                             f"same employee and merchant "
                             f"'{later['merchant']}', amounts differ by "
                             f"{diff}c",
                             employee_id=later["employee_id"],
                             report_id=later["report_id"],
                             expense_id=later["id"],
                             cents_at_risk=later["amount_cents"],
                             currency=later["currency"],
                             remediation="Confirm these are distinct purchases, "
                                         "not one claim resubmitted with a "
                                         "tweaked amount.")
                    break
        # Split transactions: rolling window per employee+merchant+currency.
        threshold = self.pol_int("approval_required_above_cents")
        split_window = self.pol_int("split_window_days")
        if threshold <= 0:
            self.skip("split-transaction", "approval threshold is zero")
        else:
            by_merchant = defaultdict(list)
            for rec in active:
                if rec["category"] not in ("per_diem", "mileage"):
                    by_merchant[(rec["employee_id"], rec["merchant_norm"],
                                 rec["currency"])].append(rec)
            for members in by_merchant.values():
                members.sort(key=lambda r: (r["date"].toordinal(), r["id"]))
                i = 0
                while i < len(members):
                    j = i
                    total = 0
                    # Window boundary: expense dates at most
                    # split_window_days apart (difference <= window).
                    while j < len(members) and members[j]["date"].toordinal() \
                            - members[i]["date"].toordinal() <= split_window:
                        total += members[j]["amount_cents"]
                        j += 1
                    window_members = members[i:j]
                    if len(window_members) >= 2 and total > threshold and \
                            all(m["amount_cents"] <= threshold
                                for m in window_members) and \
                            not all(m["date"] == window_members[0]["date"]
                                    and m["amount_cents"] ==
                                    window_members[0]["amount_cents"]
                                    for m in window_members):
                        first = window_members[0]
                        self.add("split-transaction",
                                 f"{len(window_members)} expenses by employee "
                                 f"'{first['employee_id']}' at merchant "
                                 f"'{first['merchant']}' with dates at most "
                                 f"{split_window} day(s) apart sum to "
                                 f"{total}c {first['currency']}, "
                                 f"crossing the approval threshold {threshold}c "
                                 f"while each item is at/below it: "
                                 + ", ".join(m["id"] for m in window_members),
                                 employee_id=first["employee_id"],
                                 report_id=first["report_id"],
                                 expense_id=first["id"],
                                 cents_at_risk=total,
                                 currency=first["currency"],
                                 remediation="Route the combined purchase "
                                             "through approval; splitting to "
                                             "evade limits is a policy breach.")
                        i = j
                    else:
                        i += 1
        # Cross-merchant same-day aggregate: sub-threshold items at
        # >= 2 merchants for one employee on one day summing over the
        # approval threshold warn (splitting across merchants evades
        # the same-merchant split check). Mileage/per-diem are included
        # here (unlike the same-merchant split fail); currencies are
        # never summed, so mixed-currency days are skipped per currency.
        if threshold > 0:
            by_emp_day = defaultdict(list)
            currencies_by_emp_day = defaultdict(set)
            for rec in active:
                key = (rec["employee_id"], rec["date"].toordinal())
                currencies_by_emp_day[key].add(rec["currency"])
                if rec["amount_cents"] <= threshold:
                    by_emp_day[(rec["employee_id"],
                                rec["date"].toordinal(),
                                rec["currency"])].append(rec)
            for currencies in currencies_by_emp_day.values():
                if len(currencies) > 1:
                    self.skip("cross-merchant-split-currency",
                              "same employee/day spans multiple "
                              "currencies; aggregates are per currency, "
                              "never summed or converted")
            for members in by_emp_day.values():
                merchants = {m["merchant_norm"] for m in members}
                total = sum(m["amount_cents"] for m in members)
                if len(members) >= 2 and len(merchants) >= 2 and \
                        total > threshold:
                    members.sort(key=lambda r: r["id"])
                    first = members[0]
                    self.add("split-transaction",
                             f"{len(members)} sub-threshold expenses by "
                             f"employee '{first['employee_id']}' across "
                             f"{len(merchants)} merchants on "
                             f"{first['date']} sum to {total}c "
                             f"{first['currency']}, crossing the approval "
                             f"threshold {threshold}c: "
                             + ", ".join(m["id"] for m in members),
                             severity="warn",
                             employee_id=first["employee_id"],
                             report_id=first["report_id"],
                             expense_id=first["id"],
                             cents_at_risk=total - threshold,
                             currency=first["currency"],
                             remediation="Confirm this is not one purchase "
                                         "split across merchants to evade "
                                         "approval; route the combined "
                                         "amount through approval if so.")
        # Per-diem overlap.
        per_diems = [r for r in active if r["per_diem"] is not None]
        by_employee = defaultdict(list)
        for rec in per_diems:
            by_employee[rec["employee_id"]].append(rec)
        for members in by_employee.values():
            members.sort(key=lambda r: (r["date"].toordinal(), r["id"]))
            for i, later in enumerate(members):
                for earlier in members[:i]:
                    start_e = earlier["date"].toordinal()
                    end_e = start_e + earlier["per_diem"]["days"] - 1
                    start_l = later["date"].toordinal()
                    end_l = start_l + later["per_diem"]["days"] - 1
                    if start_l <= end_e and start_e <= end_l:
                        self.add("per-diem-overlap",
                                 f"per-diem expense '{later['id']}' overlaps "
                                 f"'{earlier['id']}' for the same employee",
                                 employee_id=later["employee_id"],
                                 report_id=later["report_id"],
                                 expense_id=later["id"],
                                 cents_at_risk=later["amount_cents"],
                                 currency=later["currency"],
                                 remediation="Claim per-diem once per day.")
                        break

    def check_category_caps(self):
        if not self.category_caps:
            self.skip("category-caps", "no category_caps in export")
            return
        caps = {(c["category"], c["currency"]): c
                for c in self.category_caps}
        daily = defaultdict(int)
        monthly = defaultdict(int)
        daily_members = defaultdict(list)
        monthly_members = defaultdict(list)
        unmatched = 0
        for rec in self.expenses:
            if not self.active(rec) or rec["amount_cents"] is None or \
                    rec["date"] is None or rec["category"] is None:
                continue
            cap = caps.get((rec["category"], rec["currency"]))
            if cap is None:
                if any(c["category"] == rec["category"]
                       for c in self.category_caps):
                    unmatched += 1
                continue
            dkey = (rec["employee_id"], rec["category"], rec["currency"],
                    rec["date"].toordinal())
            mkey = (rec["employee_id"], rec["category"], rec["currency"],
                    rec["date"].year, rec["date"].month)
            daily[dkey] += rec["amount_cents"]
            monthly[mkey] += rec["amount_cents"]
            daily_members[dkey].append(rec)
            monthly_members[mkey].append(rec)
            # Single-item lodging/meals cap breach gets its own rule.
            if rec["category"] in ("lodging", "meals") and \
                    cap["daily_cap_cents"] is not None and \
                    rec["amount_cents"] > cap["daily_cap_cents"]:
                self.add("lodging-meals-cap",
                         f"{rec['category']} expense '{rec['id']}' of "
                         f"{rec['amount_cents']}c {rec['currency']} alone "
                         f"exceeds the daily cap {cap['daily_cap_cents']}c",
                         employee_id=rec["employee_id"],
                         report_id=rec["report_id"], expense_id=rec["id"],
                         cents_at_risk=rec["amount_cents"] -
                         cap["daily_cap_cents"],
                         currency=rec["currency"],
                         remediation="Claim at most the daily cap or obtain "
                                     "a documented exception.")
        if unmatched:
            self.skip("category-cap-currency",
                      f"{unmatched} expense(s) in a capped category but a "
                      f"currency with no cap; never converted")
        for key, total in sorted(daily.items()):
            employee_id, category, currency, ordinal = key
            cap = caps[(category, currency)]["daily_cap_cents"]
            if cap is not None and total > cap:
                members = daily_members[key]
                if len(members) == 1 and category in ("lodging", "meals"):
                    continue  # already reported as lodging-meals-cap
                self.add("category-cap-exceeded",
                         f"employee '{employee_id}' {category} spend on "
                         f"{date.fromordinal(ordinal)} totals {total}c "
                         f"{currency}, over the daily cap {cap}c",
                         employee_id=employee_id,
                         report_id=members[0]["report_id"],
                         expense_id=members[0]["id"],
                         cents_at_risk=total - cap, currency=currency,
                         remediation="Reduce the claim to the daily cap or "
                                     "obtain a documented exception.")
        for key, total in sorted(monthly.items()):
            employee_id, category, currency, year, month = key
            cap = caps[(category, currency)]["monthly_cap_cents"]
            if cap is not None and total > cap:
                members = monthly_members[key]
                self.add("category-cap-exceeded",
                         f"employee '{employee_id}' {category} spend in "
                         f"{year:04d}-{month:02d} totals {total}c {currency}, "
                         f"over the monthly cap {cap}c",
                         employee_id=employee_id,
                         report_id=members[0]["report_id"],
                         expense_id=members[0]["id"],
                         cents_at_risk=total - cap, currency=currency,
                         remediation="Reduce the claim to the monthly cap or "
                                     "obtain a documented exception.")

    # -- report / approval / reimbursement checks ------------------------
    def required_level(self, total_cents):
        if not self.approval_tiers:
            return None
        required = None
        for tier in self.approval_tiers:
            if total_cents >= tier["min_amount_cents"]:
                if required is None or tier["required_level"] > required:
                    required = tier["required_level"]
        return required

    def check_reports(self):
        approvals_by_report = defaultdict(list)
        for approval in self.approvals:
            approvals_by_report[approval["report_id"]].append(approval)
        threshold = self.pol_int("approval_required_above_cents")
        for report in self.reports.values():
            rid = report["id"]
            ids = {"report_id": rid, "employee_id": report["employee_id"]}
            total, currency = report["total_cents"], report["currency"]
            money = {"cents_at_risk": total, "currency": currency}
            employee = self.employees.get(report["employee_id"] or "")
            if not report["expenses"]:
                self.add("empty-report",
                         f"report '{rid}' has no expenses",
                         severity="warn" if report["status"] == "draft"
                         else "fail",
                         remediation="Add expenses or remove the empty report.",
                         **ids)
            if report["declared_total_cents"] is not None and \
                    report["declared_total_cents"] != total:
                self.add("declared-total-mismatch",
                         f"report '{rid}' declared_total_cents="
                         f"{report['declared_total_cents']} but recomputed {total}",
                         remediation="Fix the exporter total and re-export.",
                         **ids,
                         cents_at_risk=abs(report["declared_total_cents"] - total),
                         currency=currency)
            elif report["declared_total_cents"] is None:
                self.skip("declared-report-total", "declared_total_cents null")
            if report["declared_category_totals"] is not None:
                declared = report["declared_category_totals"]
                recomputed = report["category_totals"]
                for cat in sorted(set(declared) | set(recomputed)):
                    if declared.get(cat, 0) != recomputed.get(cat, 0):
                        self.add("declared-category-mismatch",
                                 f"report '{rid}' declared category {cat}="
                                 f"{declared.get(cat, 0)}c but recomputed "
                                 f"{recomputed.get(cat, 0)}c",
                                 remediation="Fix the exporter category totals "
                                             "and re-export.",
                                 **ids,
                                 cents_at_risk=abs(declared.get(cat, 0) -
                                                   recomputed.get(cat, 0)),
                                 currency=currency)
            else:
                self.skip("declared-category-totals",
                          "declared_category_totals null")
            approvals = approvals_by_report.get(rid, [])
            approving = [a for a in approvals if a["decision"] == "approved"]
            rejecting = [a for a in approvals if a["decision"] == "rejected"]
            status = report["status"]
            reimbursement = report["reimbursement"]
            # Approval integrity per approval record.
            for approval in approvals:
                aids = dict(ids)
                if approval["approver_employee_id"] is not None and \
                        approval["approver_employee_id"] == \
                        report["employee_id"]:
                    self.add("self-approval",
                             f"approval '{approval['id']}' on report '{rid}' "
                             f"is by the submitting employee",
                             remediation="Route approval to an independent "
                                         "approver.",
                             **aids, **money)
                elif employee is not None and employee["name"] and \
                        approval["approver_name"] and persons_match(
                            approval["approver_name"], employee["name"]):
                    self.add("self-approval",
                             f"approval '{approval['id']}' approver "
                             f"'{approval['approver_name']}' matches submitter "
                             f"'{employee['name']}'",
                             remediation="Route approval to an independent "
                                         "approver.",
                             **aids, **money)
                approver_emp = self.employees.get(
                    approval["approver_employee_id"] or "")
                if approval["decision"] == "approved" and \
                        self.approval_tiers is not None and \
                        approver_emp is None:
                    self.add("approver-unverified",
                             f"approval '{approval['id']}' on report '{rid}' "
                             f"claims level {approval['level']} but "
                             f"approver_employee_id is "
                             f"{'null' if approval['approver_employee_id'] is None else 'unknown'}; "
                             f"with approval_tiers supplied an unverified "
                             f"approver cannot satisfy a tier",
                             remediation="Export the approver as an employee "
                                         "record and reference it by "
                                         "approver_employee_id.",
                             **aids, **money)
                if approver_emp is not None and approver_emp["name"] and \
                        approval["approver_name"] and not persons_match(
                            approval["approver_name"], approver_emp["name"]):
                    self.add("approver-unverified",
                             f"approval '{approval['id']}' approver_name "
                             f"'{approval['approver_name']}' does not match "
                             f"approver employee '{approver_emp['name']}'",
                             severity="warn",
                             remediation="Reconcile approver_name with the "
                                         "approver employee record.",
                             **aids, **money)
                if approver_emp is not None and approval["level"] is not None \
                        and approver_emp["approval_level"] is not None and \
                        approval["level"] > approver_emp["approval_level"]:
                    self.add("approver-level-inflated",
                             f"approval '{approval['id']}' claims level "
                             f"{approval['level']} but approver employee "
                             f"approval_level is "
                             f"{approver_emp['approval_level']}",
                             remediation="Fix the exporter approval level.",
                             **aids, **money)
                if approval["decided_at"] is not None:
                    if report["submitted_at"] is not None and \
                            approval["decided_at"] < report["submitted_at"]:
                        self.add("approval-before-submission",
                                 f"approval '{approval['id']}' decided "
                                 f"{approval['decided_at'].isoformat()} before "
                                 f"submission "
                                 f"{report['submitted_at'].isoformat()}",
                                 remediation="Investigate the approval "
                                             "timestamps; approval must follow "
                                             "submission.",
                                 **aids, **money)
                    if reimbursement["paid_at"] is not None and \
                            approval["decided_at"] > reimbursement["paid_at"]:
                        self.add("approval-after-reimbursement",
                                 f"approval '{approval['id']}' decided after "
                                 f"reimbursement was paid",
                                 remediation="Investigate pay-before-approve "
                                             "ordering.",
                                 **aids, **money)
                    if approval["decided_at"] > self.now:
                        self.add("approval-state-inconsistent",
                                 f"approval '{approval['id']}' decided_at is "
                                 f"in the future",
                                 remediation="Fix the exporter clock/timestamps.",
                                 **aids, **money)
            # Status consistency.
            if status == "draft" and approvals:
                self.add("approval-state-inconsistent",
                         f"draft report '{rid}' already has approval decisions",
                         remediation="Submit before approval, or remove the "
                                     "decisions.",
                         **ids, **money)
            if status in ("approved", "reimbursed") and rejecting and \
                    not approving:
                self.add("approval-state-inconsistent",
                         f"report '{rid}' status is {status} but the only "
                         f"decision is rejected",
                         remediation="Reconcile report status with decisions.",
                         **ids, **money)
            # Latest decision wins: an earlier approval does not rescue a
            # report whose most recent decision is a rejection (and a
            # rejection after reimbursement is also caught as
            # approval-after-reimbursement above).
            decided = [a for a in approvals if a["decided_at"] is not None
                       and a["decision"] in ("approved", "rejected")]
            if decided and status in ("approved", "reimbursed", "rejected",
                                      "submitted"):
                latest_at = max(a["decided_at"] for a in decided)
                latest = {a["decision"] for a in decided
                          if a["decided_at"] == latest_at}
                if len(latest) > 1:
                    self.add("approval-state-inconsistent",
                             f"report '{rid}' has conflicting approved and "
                             f"rejected decisions at the same latest "
                             f"timestamp {latest_at.isoformat()}",
                             remediation="Reconcile the conflicting "
                                         "decisions; the latest decision "
                                         "must be unambiguous.",
                             **ids, **money)
                elif latest == {"rejected"} and (
                        status == "submitted" or
                        (status in ("approved", "reimbursed") and approving)):
                    self.add("approval-state-inconsistent",
                             f"report '{rid}' status is {status} but the "
                             f"latest decision ({latest_at.isoformat()}) "
                             f"is rejected",
                             remediation="Reconcile report status with the "
                                         "latest decision; recover any "
                                         "payment made after rejection.",
                             **ids, **money)
                elif latest == {"approved"} and status == "rejected":
                    self.add("approval-state-inconsistent",
                             f"report '{rid}' status is rejected but the "
                             f"latest decision ({latest_at.isoformat()}) "
                             f"is approved",
                             remediation="Reconcile report status with the "
                                         "latest decision.",
                             **ids, **money)
            if status == "rejected" and reimbursement["paid_at"] is not None:
                self.add("approval-state-inconsistent",
                         f"rejected report '{rid}' was reimbursed",
                         remediation="Recover the payment or correct the status.",
                         **ids, **money)
            if status in ("submitted", "approved", "reimbursed") and \
                    report["submitted_at"] is None:
                self.add("approval-state-inconsistent",
                         f"report '{rid}' status is {status} but submitted_at "
                         f"is null",
                         remediation="Export the submission timestamp.",
                         **ids, **money)
            if status == "draft" and report["submitted_at"] is not None:
                self.add("approval-state-inconsistent",
                         f"draft report '{rid}' has a submitted_at",
                         remediation="Reconcile status and submission time.",
                         **ids, **money)
            # Missing / insufficient approval.
            if status in ("approved", "reimbursed"):
                if not approving and total > threshold:
                    self.add("missing-approval",
                             f"report '{rid}' total {total}c {currency} exceeds "
                             f"the approval threshold {threshold}c but has no "
                             f"approving approval",
                             remediation="Obtain and export an independent "
                                         "approval.",
                             **ids, **money)
                elif not approving:
                    self.add("missing-approval",
                             f"report '{rid}' is {status} with no approving "
                             f"approval on record",
                             severity="warn",
                             remediation="Export the approval record.",
                             **ids, **money)
                required = self.required_level(total)
                if required is None:
                    self.skip("approval-tier-level",
                              "no approval_tiers covering this total")
                elif approving:
                    # Only a verified approver (exported employee) can
                    # satisfy a tier; an unverified claimed level is
                    # reported as approver-unverified, never counted.
                    verified_levels = [
                        a["level"] or 0 for a in approving
                        if a["approver_employee_id"] in self.employees]
                    unverified_levels = [
                        a["level"] or 0 for a in approving
                        if a["approver_employee_id"] not in self.employees]
                    verified_max = max(verified_levels, default=-1)
                    if verified_max < required and (
                            not unverified_levels or
                            max(unverified_levels) < required):
                        self.add("approver-level-insufficient",
                                 f"report '{rid}' total {total}c requires "
                                 f"approval level {required} but highest "
                                 f"verified approving level is "
                                 f"{max(verified_max, 0)}",
                                 remediation="Route to a verified approver "
                                             "at the required level.",
                                 **ids, **money)
            if status == "submitted":
                if total > threshold and not approving and not rejecting:
                    self.add("missing-approval",
                             f"submitted report '{rid}' total {total}c "
                             f"{currency} exceeds the approval threshold "
                             f"{threshold}c but has no approving approval",
                             remediation="Obtain and export an independent "
                                         "approval before payment.",
                             **ids, **money)
                if report["submitted_at"] is not None:
                    age_days = (self.now - report["submitted_at"]).days
                    limit = self.pol_int("pending_approval_days")
                    if age_days > limit and not approving and not rejecting:
                        self.add("pending-approval-stale",
                                 f"report '{rid}' submitted {age_days} days ago "
                                 f"with no decision (policy {limit})",
                                 remediation="Chase the approver for a decision.",
                                 **ids, **money)
            # Reimbursement checks.
            paid_at = reimbursement["paid_at"]
            paid_amount = reimbursement["amount_cents"]
            if status == "reimbursed":
                if paid_at is None or paid_amount is None or \
                        not reimbursement["payment_ref"]:
                    self.add("approval-state-inconsistent",
                             f"report '{rid}' is reimbursed but paid_at/"
                             f"amount_cents/payment_ref is incomplete",
                             remediation="Export the full payment record.",
                             **ids, **money)
                if paid_amount is not None and paid_amount != total:
                    self.add("reimbursement-amount-mismatch",
                             f"report '{rid}' reimbursed {paid_amount}c but "
                             f"recomputed total is {total}c",
                             remediation="Correct the payment to the approved "
                                         "total; recover any overpayment.",
                             **ids, cents_at_risk=abs(paid_amount - total),
                             currency=currency)
                if paid_at is not None:
                    if not approving:
                        self.add("reimbursement-before-approval",
                                 f"report '{rid}' was reimbursed with no "
                                 f"approving approval on record",
                                 remediation="Investigate payment without "
                                             "approval.",
                                 **ids, **money)
                    elif [a["decided_at"] for a in approving
                          if a["decided_at"]] and min(
                            a["decided_at"] for a in approving
                            if a["decided_at"]) > paid_at:
                        self.add("reimbursement-before-approval",
                                 f"report '{rid}' reimbursed "
                                 f"{paid_at.isoformat()} before the earliest "
                                 f"approval",
                                 remediation="Investigate pay-before-approve "
                                             "ordering.",
                                 **ids, **money)
            elif paid_at is not None or paid_amount is not None:
                self.add("approval-state-inconsistent",
                         f"report '{rid}' status is {status} but a "
                         f"reimbursement payment is recorded",
                         remediation="Reconcile status and payment record.",
                         **ids, **money)
            if status == "approved" and approving:
                decided = [a["decided_at"] for a in approving
                           if a["decided_at"]]
                if decided:
                    age_days = (self.now - max(decided)).days
                    limit = self.pol_int("stale_approved_days")
                    if age_days > limit:
                        self.add("stale-approved-unreimbursed",
                                 f"report '{rid}' approved {age_days} days ago "
                                 f"and still unreimbursed (policy {limit})",
                                 severity="fail" if age_days > 2 * limit
                                 else "warn",
                                 remediation="Pay the approved report or "
                                             "document why it is held.",
                                 **ids, **money)
        # Duplicate payment references.
        by_ref = defaultdict(list)
        for report in self.reports.values():
            ref = report["reimbursement"]["payment_ref"]
            if ref:
                by_ref[normalize_ref(ref)].append(report)
        for members in by_ref.values():
            if len(members) < 2:
                continue
            members.sort(key=lambda r: r["id"])
            for extra in members[1:]:
                self.add("duplicate-payment-reference",
                         f"payment_ref '{extra['reimbursement']['payment_ref']}' "
                         f"on report '{extra['id']}' is "
                         f"already used by report '{members[0]['id']}'",
                         report_id=extra["id"],
                         employee_id=extra["employee_id"],
                         cents_at_risk=extra["reimbursement"]["amount_cents"],
                         currency=extra["currency"],
                         remediation="One payment reference per payment; "
                                     "investigate double payment.")
        # Employees without reports.
        with_reports = {r["employee_id"] for r in self.reports.values()}
        for employee_id in sorted(self.employees):
            if employee_id not in with_reports:
                self.add("employee-without-reports",
                         f"employee '{employee_id}' has no expense reports",
                         employee_id=employee_id,
                         remediation="Confirm the employee truly claimed "
                                     "nothing, or waive for new joiners.")

    # -- metrics / declared summary ---------------------------------------
    def compute_metrics(self, raw_counts):
        per_currency = {}

        def bucket(currency):
            return per_currency.setdefault(currency, {
                "currency": currency, "expenses": 0, "total_cents": 0,
                "approved_cents": 0, "reimbursed_cents": 0,
                "pending_cents": 0, "reports": 0,
            })

        for rec in self.expenses:
            if rec["currency"] is None or rec["amount_cents"] is None:
                continue
            b = bucket(rec["currency"])
            b["expenses"] += 1
            b["total_cents"] += rec["amount_cents"]
        for report in self.reports.values():
            if report["currency"] is None:
                continue
            b = bucket(report["currency"])
            b["reports"] += 1
            if report["status"] in ("approved", "reimbursed"):
                b["approved_cents"] += report["total_cents"]
            if report["status"] == "submitted":
                b["pending_cents"] += report["total_cents"]
            if report["status"] == "reimbursed" and \
                    report["reimbursement"]["amount_cents"] is not None:
                b["reimbursed_cents"] += \
                    report["reimbursement"]["amount_cents"]
        # Employee concentration per currency.
        spend = defaultdict(int)
        for rec in self.expenses:
            if self.active(rec) and rec["amount_cents"] is not None and \
                    rec["currency"] is not None and rec["employee_id"]:
                spend[(rec["currency"], rec["employee_id"])] += \
                    rec["amount_cents"]
        currencies = {c for c, _ in spend}
        for currency in sorted(currencies):
            total = sum(v for (c, _), v in spend.items() if c == currency)
            employees_here = [e for (c, e) in spend if c == currency]
            if len(employees_here) < 2 or total <= 0:
                self.skip("employee-concentration",
                          "fewer than two employees in currency")
                continue
            top_employee, top = max(
                ((e, v) for (c, e), v in spend.items() if c == currency),
                key=lambda pair: pair[1])
            share = Decimal(top) * 100 / Decimal(total)
            if share > self.pol("employee_concentration_warn_percent"):
                self.add("employee-concentration",
                         f"employee '{top_employee}' accounts for "
                         f"{dec_str(share.quantize(Decimal('0.1')))}% of "
                         f"{currency} spend ({top}c of {total}c)",
                         employee_id=top_employee, cents_at_risk=top,
                         currency=currency,
                         remediation="Review concentration for policy abuse "
                                     "or a single point of failure.")
        threshold = self.pol_int("receipt_required_above_cents")
        receipt_eligible = [r for r in self.expenses
                            if r["amount_cents"] is not None
                            and r["category"] not in ("mileage", "per_diem")
                            and r["amount_cents"] > threshold]
        receipt_covered = [r for r in receipt_eligible
                           if r["receipt"] is not None
                           and r["receipt"]["amount_cents"] is not None
                           and r["receipt"]["date"] is not None]
        approval_eligible = [r for r in self.reports.values()
                             if r["status"] in ("approved", "reimbursed")]
        approved_ids = {a["report_id"] for a in self.approvals
                        if a["decision"] == "approved"}
        approval_covered = [r for r in approval_eligible
                            if r["id"] in approved_ids]
        duplicate_findings = sum(1 for f in self.findings
                                 if f.rule in ("duplicate-expense",
                                               "duplicate-receipt"))
        self.metrics = {
            "employees": len(self.employees),
            "reports_evaluated": len(self.reports),
            "reports_in_export": raw_counts["reports"],
            "expenses_evaluated": len(self.expenses),
            "expenses_in_export": raw_counts["expenses"],
            "receipt_coverage": f"{len(receipt_covered)}/{len(receipt_eligible)}",
            "approval_coverage": f"{len(approval_covered)}/{len(approval_eligible)}",
            "duplicate_findings": duplicate_findings,
            "per_currency": [per_currency[c] for c in sorted(per_currency)],
        }
        return per_currency

    def check_declared_summary(self, per_currency):
        summary = self.data.get("declared_summary")
        if summary is None:
            if "declared_summary" in self.data:
                self.schema("declared_summary is present but null; omit "
                            "the field or supply an object")
            else:
                self.skip("declared-summary", "declared_summary absent")
            return
        if not isinstance(summary, dict):
            self.schema("declared_summary must be an object")
            return
        for key in summary:
            if key not in SUMMARY_FIELDS:
                self.mark_sensitive(key)
                self.schema(f"declared_summary has unknown field '{key}'")
        counts = {"employee_count": len(self.employees),
                   "report_count": len(self.reports),
                   "expense_count": len(self.expenses)}
        for field, recomputed in counts.items():
            if field not in summary or summary[field] is None:
                self.skip(f"declared-summary-{field}", "field absent or null")
                continue
            declared = summary[field]
            if not is_int(declared):
                self.schema(f"declared_summary.{field} must be an integer")
            elif declared != recomputed:
                self.add("declared-summary-mismatch",
                         f"declared_summary {field}={declared} but recomputed "
                         f"{recomputed}",
                         remediation="Fix the exporter summary and re-export.")
        for field, metric_key in (
                ("total_cents_by_currency", "total_cents"),
                ("reimbursed_cents_by_currency", "reimbursed_cents")):
            if field not in summary or summary[field] is None:
                self.skip(f"declared-summary-{field}", "field absent or null")
                continue
            declared_map = summary[field]
            if not isinstance(declared_map, dict):
                self.schema(f"declared_summary.{field} must be an object")
                continue
            recomputed = {c: b[metric_key] for c, b in per_currency.items()}
            for currency, value in declared_map.items():
                if not CURRENCY_RE.fullmatch(currency or ""):
                    self.mark_sensitive(currency)
                    self.schema(f"declared_summary.{field} has an invalid "
                                f"currency key")
                    continue
                if not is_int(value):
                    self.schema(f"declared_summary.{field}.{currency} must be "
                                f"integer cents")
                    continue
                if abs(value) > MAX_CENTS:
                    raise InputError("declared_summary cents exceeds "
                                     "plausibility cap")
                if recomputed.get(currency, 0) != value:
                    self.add("declared-summary-mismatch",
                             f"declared_summary {field}[{currency}]={value} "
                             f"but recomputed {recomputed.get(currency, 0)}",
                             currency=currency,
                             cents_at_risk=abs(value -
                                               recomputed.get(currency, 0)),
                             remediation="Fix the exporter summary and re-export.")
            for currency, value in recomputed.items():
                if currency not in declared_map and value != 0:
                    self.add("declared-summary-mismatch",
                             f"declared_summary {field} omits {currency} with "
                             f"recomputed {value} cents",
                             currency=currency, cents_at_risk=value,
                             remediation="Fix the exporter summary and re-export.")

    # -- waivers -----------------------------------------------------------
    def apply_waivers(self):
        raw_waivers = self.data.get("waivers")
        if raw_waivers is None:
            if "waivers" in self.data:
                self.schema("waivers is present but null; omit the field "
                            "or supply a list")
            else:
                self.skip("waivers", "no waivers in export")
            return
        if not isinstance(raw_waivers, list):
            self.schema("waivers must be a list")
            return
        if len(raw_waivers) > MAX_WAIVERS:
            raise InputError("waivers count exceeds plausibility cap")
        valid_waivers = []
        for index, raw in enumerate(raw_waivers):
            where = f"waivers[{index}]"
            if not isinstance(raw, dict):
                self.schema(f"{where} must be an object")
                continue
            self.check_fields(raw, WAIVER_FIELDS, where,
                              employee_id=raw.get("employee_id")
                              if isinstance(raw.get("employee_id"), str) else None,
                              report_id=raw.get("report_id")
                              if isinstance(raw.get("report_id"), str) else None,
                              expense_id=raw.get("expense_id")
                              if isinstance(raw.get("expense_id"), str) else None)
            for field in ("approver", "requested_by", "reason"):
                self.mark_sensitive(raw.get(field))
            problems = []
            rule = raw.get("rule")
            if rule not in RULES:
                self.mark_sensitive(rule)
                problems.append("unknown rule")
            scopes = {}
            for label, known in (("employee_id", self.employees),
                                 ("report_id", self.reports),
                                 ("expense_id", self.expense_by_id)):
                value = raw.get(label)
                scopes[label] = value
                if value is not None and not isinstance(value, str):
                    problems.append(f"{label} must be a string or null")
                elif isinstance(value, str):
                    self.mark_sensitive(value)
                    if value not in known:
                        problems.append(f"dangling {label}")
            approver, requester = raw.get("approver"), raw.get("requested_by")
            if not isinstance(approver, str) or not approver.strip():
                problems.append("approver missing")
            if not isinstance(requester, str) or not requester.strip():
                problems.append("requested_by missing")
            if isinstance(approver, str) and isinstance(requester, str) and \
                    persons_match(approver, requester):
                problems.append("self-approved (approver matches requested_by)")
            # The beneficiary cannot approve their own waiver either:
            # approver must differ from the scoped employee and from the
            # owner of the scoped report/expense.
            if isinstance(approver, str) and approver.strip():
                beneficiary_ids = []
                if isinstance(scopes["employee_id"], str):
                    beneficiary_ids.append(scopes["employee_id"])
                scoped_report = self.reports.get(scopes["report_id"] or "")
                if scoped_report is not None:
                    beneficiary_ids.append(scoped_report["employee_id"])
                scoped_expense = self.expense_by_id.get(
                    scopes["expense_id"] or "")
                if scoped_expense is not None:
                    beneficiary_ids.append(scoped_expense["employee_id"])
                for beneficiary_id in beneficiary_ids:
                    beneficiary = self.employees.get(beneficiary_id or "")
                    if beneficiary is not None and beneficiary["name"] and \
                            persons_match(approver, beneficiary["name"]):
                        problems.append(
                            "approver is the waiver beneficiary "
                            "(scoped employee/report/expense owner)")
                        break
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
                if expires is not None and (expires - approved) > \
                        timedelta(days=float(self.pol("waiver_max_days"))):
                    problems.append(
                        f"duration exceeds waiver_max_days="
                        f"{dec_str(self.pol('waiver_max_days'))}")
            if problems:
                self.add("invalid-waiver",
                         f"{where} for rule '{rule}' is invalid: "
                         f"{'; '.join(problems)}",
                         employee_id=scopes["employee_id"]
                         if isinstance(scopes["employee_id"], str) else None,
                         report_id=scopes["report_id"]
                         if isinstance(scopes["report_id"], str) else None,
                         expense_id=scopes["expense_id"]
                         if isinstance(scopes["expense_id"], str) else None,
                         remediation="Replace with an independently approved, "
                                     "scoped, expiring waiver with a "
                                     "substantive reason.")
                continue
            valid_waivers.append({"rule": rule, **scopes,
                                  "approver": approver, "used": False})
        for waiver in valid_waivers:
            matched = []
            for finding in list(self.findings):
                if finding.rule != waiver["rule"] or finding.waived:
                    continue
                if waiver["employee_id"] is not None and \
                        finding.employee_id != waiver["employee_id"]:
                    continue
                if waiver["report_id"] is not None and \
                        finding.report_id != waiver["report_id"]:
                    continue
                if waiver["expense_id"] is not None and \
                        finding.expense_id != waiver["expense_id"]:
                    continue
                matched.append(finding)
            # A waiver whose scopes are all null has no scoped
            # beneficiary to check up front, so the beneficiary check
            # must also run against the owners of the findings it
            # actually matches: the approver may never waive their
            # own finding, scoped or not.
            beneficiary = None
            for finding in matched:
                owner_ids = [finding.employee_id]
                matched_report = self.reports.get(finding.report_id or "")
                if matched_report is not None:
                    owner_ids.append(matched_report["employee_id"])
                matched_expense = self.expense_by_id.get(
                    finding.expense_id or "")
                if matched_expense is not None:
                    owner_ids.append(matched_expense["employee_id"])
                for owner_id in owner_ids:
                    owner = self.employees.get(owner_id or "")
                    if owner is not None and owner["name"] and \
                            persons_match(waiver["approver"],
                                          owner["name"]):
                        beneficiary = finding
                        break
                if beneficiary is not None:
                    break
            if beneficiary is not None:
                waiver["used"] = True
                self.add("invalid-waiver",
                         f"waiver for rule '{waiver['rule']}' is invalid: "
                         f"approver is the beneficiary of a matched "
                         f"finding (employee/report/expense owner)",
                         employee_id=beneficiary.employee_id,
                         report_id=beneficiary.report_id,
                         expense_id=beneficiary.expense_id,
                         remediation="Replace with an independently "
                                     "approved, scoped, expiring waiver "
                                     "with a substantive reason.")
                continue
            for finding in matched:
                if finding.integrity:
                    waiver["used"] = True
                    self.add("waiver-integrity-attempt",
                             f"waiver attempted to waive integrity finding "
                             f"'{finding.rule}'",
                             employee_id=finding.employee_id,
                             report_id=finding.report_id,
                             expense_id=finding.expense_id,
                             remediation="Integrity findings cannot be waived; "
                                         "fix the underlying data.")
                    continue
                finding.waived = True
                waiver["used"] = True
        for waiver in valid_waivers:
            if not waiver["used"]:
                self.add("unused-waiver",
                         f"valid waiver for rule '{waiver['rule']}' matched "
                         f"no finding",
                         employee_id=waiver["employee_id"],
                         report_id=waiver["report_id"],
                         expense_id=waiver["expense_id"],
                         remediation="Remove the unused waiver from the export.")

    # -- top level ---------------------------------------------------------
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
                     f"export generated_at {generated.isoformat()} is older "
                     f"than max_export_age_days="
                     f"{dec_str(self.pol('max_export_age_days'))}",
                     remediation="Re-export fresh expense data.")
        if age < -timedelta(hours=float(self.pol("future_tolerance_hours"))):
            self.add("future-export",
                     f"export generated_at {generated.isoformat()} is in the "
                     f"future beyond future_tolerance_hours="
                     f"{dec_str(self.pol('future_tolerance_hours'))}",
                     remediation="Fix the exporter clock and re-export.")
        raw = {}
        for field in ("employees", "reports", "expenses", "approvals"):
            value = data.get(field)
            if not isinstance(value, list):
                raise InputError(f"{field} is a required list")
            raw[field] = value
        if not raw["employees"] or not raw["reports"] or not raw["expenses"]:
            self.add("empty-export",
                     f"export has {len(raw['employees'])} employees, "
                     f"{len(raw['reports'])} reports, {len(raw['expenses'])} "
                     f"expenses; empty proves nothing",
                     remediation="Export at least one employee, report, and "
                                 "expense.")
        self.load_employees(raw["employees"])
        self.load_reports(raw["reports"])
        self.load_expenses(raw["expenses"])
        self.load_approvals(raw["approvals"])
        self.load_reference_data()
        for rec in self.expenses:
            self.check_expense(rec)
        self.check_duplicates_and_splits()
        self.check_category_caps()
        self.check_reports()
        per_currency = self.compute_metrics(
            {"reports": len(raw["reports"]),
             "expenses": len(raw["expenses"])})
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
        # Ordered by money at risk (desc), failures before warnings on ties.
        items.sort(key=lambda f: (-(f.cents_at_risk or 0),
                                  0 if f.severity == "fail" else 1,
                                  f.rule, f.expense_id or "",
                                  f.report_id or ""))
        return [{
            "rule": f.rule, "severity": f.severity,
            "employee_id": f.employee_id, "report_id": f.report_id,
            "expense_id": f.expense_id, "action": f.remediation,
            "deadline": f.deadline, "cents_at_risk": f.cents_at_risk,
            "currency": f.currency,
        } for f in items]

    def report(self):
        verdict = self.verdict()
        counts = Counter()
        for f in self.findings:
            counts["waived" if f.waived else f.severity] += 1
        reports_detail = []
        for report in sorted(self.reports.values(), key=lambda r: r["id"]):
            reports_detail.append({
                "report_id": report["id"],
                "employee_id": report["employee_id"],
                "status": report["status"],
                "currency": report["currency"],
                "expenses": len(report["expenses"]),
                "total_cents": report["total_cents"],
                "category_totals": dict(sorted(
                    report["category_totals"].items())),
            })
        return {
            "verdict": verdict,
            "generated_at": self.generated_at.isoformat(),
            "evaluated_at": self.now.isoformat(),
            "masked": self.masked,
            "summary": {
                "employees": len(self.employees),
                "reports_evaluated": self.metrics.get("reports_evaluated", 0),
                "reports_in_export": self.metrics.get("reports_in_export", 0),
                "expenses_evaluated": self.metrics.get("expenses_evaluated", 0),
                "expenses_in_export": self.metrics.get("expenses_in_export", 0),
                "receipt_coverage": self.metrics.get("receipt_coverage", "0/0"),
                "approval_coverage": self.metrics.get("approval_coverage", "0/0"),
                "findings_fail": counts.get("fail", 0),
                "findings_warn": counts.get("warn", 0),
                "findings_waived": counts.get("waived", 0),
                "skipped_checks": sum(self.skipped.values()),
            },
            "metrics": self.metrics,
            "policy": {
                "effective": {k: dec_str(v)
                              for k, v in sorted(self.policy.items())},
                "attempted": {k: (dec_str(as_decimal(v)) if is_number(v)
                                  else str(type(v).__name__))
                              for k, v in sorted(self.attempted_policy.items())},
            },
            "reports": reports_detail,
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
    result = copy.deepcopy(data)
    result.pop("generated_at", None)

    def by_id(items):
        return sorted(items, key=lambda item: (
            str(item.get("id", "")) if isinstance(item, dict) else "",
            canonical_json(item)))

    for field in ("employees", "reports", "expenses", "approvals"):
        if isinstance(result.get(field), list):
            result[field] = by_id(result[field])
    for field in ("holidays", "category_caps", "approval_tiers", "waivers"):
        if isinstance(result.get(field), list):
            result[field] = sorted(result[field], key=canonical_json)
    if isinstance(result.get("restricted_categories"), list):
        result["restricted_categories"] = sorted(
            result["restricted_categories"], key=lambda x: str(x))
    if isinstance(result.get("expenses"), list):
        for expense in result["expenses"]:
            if isinstance(expense, dict) and \
                    isinstance(expense.get("attendees"), list):
                expense["attendees"] = sorted(expense["attendees"],
                                              key=lambda x: str(x))
    return result


def compute_fingerprint(data, external_policy, masked=False):
    evaluator = Evaluator(data, external_policy,
                          datetime.now(timezone.utc), masked)
    evaluator.resolve_policy()
    payload = {
        "export": sort_export_for_fingerprint(data),
        "effective_policy": {k: dec_str(v)
                             for k, v in evaluator.policy.items()},
        "attempted_policy": evaluator.attempted_policy,
    }
    digest = hashlib.sha256(
        canonical_json(payload).encode("utf-8")).hexdigest()
    if masked:
        salt = secrets.token_hex(16)
        digest = hashlib.sha256(f"{salt}:{digest}".encode("utf-8")).hexdigest()
    return digest


# -- masking ---------------------------------------------------------------

PROTECTED_VALUE_KEYS = {
    "verdict", "rule", "severity", "currency", "status", "category",
    "check", "generated_at", "evaluated_at", "deadline",
    "receipt_coverage", "approval_coverage",
}


def mask_report(report, sensitive_values):
    """Pseudonymize sensitive strings in values; structural keys untouched."""
    pseudonyms = {}
    ordered = []
    for value in sensitive_values:
        if isinstance(value, str) and value and value not in pseudonyms:
            pseudonyms[value] = f"redacted-{len(pseudonyms) + 1}"
            ordered.append(value)
    ordered.sort(key=len, reverse=True)
    variants = []
    for value in ordered:
        forms = {value, repr(value)[1:-1],
                 json.dumps(value, ensure_ascii=True)[1:-1]}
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
    lines = [f"Verdict: {report['verdict']}",
             f"Fingerprint: {fingerprint}"]
    s = report["summary"]
    lines.append(
        f"Employees: {s['employees']}  Reports: "
        f"{s['reports_evaluated']}/{s['reports_in_export']}  Expenses: "
        f"{s['expenses_evaluated']}/{s['expenses_in_export']}  Receipt "
        f"coverage: {s['receipt_coverage']}  Approval coverage: "
        f"{s['approval_coverage']}")
    lines.append(
        f"Findings: {s['findings_fail']} fail, {s['findings_warn']} warn, "
        f"{s['findings_waived']} waived; skipped checks: {s['skipped_checks']}")
    for bucket in report["metrics"].get("per_currency", []):
        lines.append(
            f"[{bucket['currency']}] expenses {bucket['expenses']} total "
            f"{bucket['total_cents']}c approved {bucket['approved_cents']}c "
            f"reimbursed {bucket['reimbursed_cents']}c pending "
            f"{bucket['pending_cents']}c")
    if report["findings"]:
        lines.append("")
        lines.append("Findings:")
        for f in report["findings"]:
            tag = "WAIVED" if f["waived"] else f["severity"].upper()
            lines.append(f"- [{tag}] {f['rule']}: {f['message']}")
    if report["remediation_plan"]:
        lines.append("")
        lines.append("Remediation plan (money at risk, descending):")
        for i, item in enumerate(report["remediation_plan"], 1):
            money = f" [{item['cents_at_risk']}c {item['currency']}]" \
                if item["cents_at_risk"] else ""
            lines.append(f"{i}. ({item['rule']}){money} {item['action']}")
    if report["skipped"]:
        lines.append("")
        lines.append("Skipped checks (not applicable / evidence absent, "
                     "never silently passed):")
        for item in report["skipped"]:
            lines.append(f"- {item['check']} x{item['count']}: {item['reason']}")
    return "\n".join(lines) + "\n"


def render_markdown(report, fingerprint):
    lines = [f"# Expense Policy Reimbursement Guard — {report['verdict']}", ""]
    lines.append(f"- Fingerprint: `{fingerprint}`")
    s = report["summary"]
    lines.append(f"- Employees: {s['employees']}; reports "
                 f"{s['reports_evaluated']}/{s['reports_in_export']}; "
                 f"expenses {s['expenses_evaluated']}/"
                 f"{s['expenses_in_export']}; receipt coverage "
                 f"{s['receipt_coverage']}; approval coverage "
                 f"{s['approval_coverage']}")
    lines.append(f"- Findings: {s['findings_fail']} fail, "
                 f"{s['findings_warn']} warn, {s['findings_waived']} waived; "
                 f"skipped checks {s['skipped_checks']}")
    lines.append("")
    lines.append("## Money by currency (cents, never converted)")
    lines.append("")
    lines.append("| Currency | Expenses | Total | Approved | Reimbursed | Pending |")
    lines.append("|---|---|---|---|---|---|")
    for b in report["metrics"].get("per_currency", []):
        lines.append(f"| {b['currency']} | {b['expenses']} | "
                     f"{b['total_cents']} | {b['approved_cents']} | "
                     f"{b['reimbursed_cents']} | {b['pending_cents']} |")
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
    lines.append("## Remediation plan (money at risk, descending)")
    lines.append("")
    if report["remediation_plan"]:
        for i, item in enumerate(report["remediation_plan"], 1):
            money = f" [{item['cents_at_risk']}c {item['currency']}]" \
                if item["cents_at_risk"] else ""
            lines.append(f"{i}. ({item['rule']}){money} {item['action']}")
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

def load_external_policy(path):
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
        prog="expense_guard.py",
        description="Offline expense policy reimbursement gate (read-only).")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="evaluate an export")
    check.add_argument("export")
    check.add_argument("--policy")
    check.add_argument("--now", help="evaluation time, ISO with offset")
    check.add_argument("--format", choices=("text", "json", "md"),
                       default="text")
    check.add_argument("--masked", "--shareable", action="store_true",
                       dest="masked")
    finger = sub.add_parser("fingerprint",
                            help="canonical fingerprint of an export")
    finger.add_argument("export")
    finger.add_argument("--policy")
    finger.add_argument("--masked", "--shareable", action="store_true",
                        dest="masked")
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
        external_policy = load_external_policy(args.policy)
        if args.command == "fingerprint":
            print(compute_fingerprint(data, external_policy,
                                      masked=args.masked))
            return 0
        if args.now:
            now = parse_timestamp(args.now)
            if now is None:
                raise InputError("--now must be a timezone-aware ISO timestamp")
        else:
            now = datetime.now(timezone.utc)
        evaluator = Evaluator(data, external_policy, now, masked=args.masked)
        report = evaluator.run()
        fingerprint = compute_fingerprint(data, external_policy,
                                          masked=args.masked)
        if args.masked:
            report = mask_report(report, evaluator.sensitive)
        report["fingerprint"] = fingerprint
        if args.format == "json":
            print(json.dumps(report, indent=2, ensure_ascii=False,
                             sort_keys=True))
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
