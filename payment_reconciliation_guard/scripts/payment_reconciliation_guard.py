#!/usr/bin/env python3
"""Payment Reconciliation Guard.

Offline, read-only, stdlib-only gate over a normalized JSON export of
orders, payments, refunds, chargebacks, processor fees and payouts.
All money is integer cents; currencies are never mixed or converted;
floats are rejected at the JSON layer. See docs/protocol.md.
"""
import argparse
import copy
import hashlib
import json
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone

VERSION = "1.1.1"

MAX_INPUT_BYTES = 5_000_000
MAX_DEPTH = 100
MAX_ENTITIES_PER_LIST = 20_000
MAX_ENTITIES_TOTAL = 50_000
MAX_AMOUNT_CENTS = 10 ** 12          # $10bn in cents; above = hostile
MAX_STRING = 256
MAX_BPS = 10_000
MAX_FIXED_CENTS = 100_000

CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
# ISO 4217 alphabetic codes (current list, incl. fund/metal codes and a few
# recently withdrawn codes such as HRK/SLL/ZWL so legacy exports do not
# false-fail; invented codes such as ZZZ are rejected). Embedded snapshot,
# reviewed 2026-12; update deliberately, never accept unknown codes.
ISO_4217 = frozenset("""
AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB
BOV BRL BSD BTN BWP BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP COU CRC CUP
CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ
GYD HKD HNL HRK HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF
KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU
MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR
PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SLL SOS SRD SSP
STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD USN UYI UYU
UYW UZS VED VES VND VUV WST XAF XAG XAU XCD XDR XOF XPD XPF XPT YER ZAR ZMW
ZWG ZWL
""".split())

# rule id -> (default severity, waivable, money-at-risk category, summary, fix)
RULES = {
    "unknown-field": ("fail", False, None, "Field not in the schema", "Remove the field or extend the exporter schema deliberately."),
    "missing-field": ("fail", False, None, "Required field absent", "Fix the exporter to emit the field; absence is never treated as zero/null."),
    "invalid-type": ("fail", False, None, "Field has the wrong JSON type (booleans are not integers; present-but-null objects/arrays are errors)", "Emit the documented type; only named nullable scalars may be null."),
    "invalid-value": ("fail", False, None, "Enum/range/currency-format violation", "Correct the value at the source system."),
    "invalid-timestamp": ("fail", False, None, "Timestamp is not ISO-8601 with a UTC offset", "Emit timezone-aware ISO-8601 timestamps."),
    "duplicate-id": ("fail", False, None, "Two entities of one kind share an id", "Deduplicate at the exporter; the later copy is excluded from all math."),
    "dangling-reference": ("fail", False, None, "Reference to an entity that does not exist", "Export the referenced entity or remove the orphan record."),
    "currency-mismatch": ("fail", False, None, "Related entities disagree on currency", "Never convert silently; fix the currency at the source."),
    "empty-export": ("fail", False, None, "Export contains no orders and no payments", "An empty export proves nothing; fix the exporter window."),
    "stale-export": ("fail", True, None, "generated_at is older than policy allows", "Re-export before month-end close / payout release."),
    "future-export": ("fail", True, None, "generated_at is in the future", "Fix clock/exporter timestamping."),
    "environment-mismatch": ("fail", False, None, "Export environment differs from the policy pin", "Do not relabel a prod export to downgrade severities."),
    "policy-weakening": ("fail", False, None, "Policy value exceeds a hard floor and was clamped", "Tighten the policy to at most the hard floor."),
    "missing-evidence": ("warn", True, None, "Evidence needed for a clean PASS is absent (fee schedule, deposit, deadline, ...)", "Supply the missing evidence; thin exports cannot earn a clean PASS."),
    "order-undercaptured": ("fail", True, "unreconciled", "Paid/fulfilled order captured less than its total", "Capture the remainder or correct the order total/status."),
    "order-overcaptured": ("fail", False, "over_captured", "Captures exceed the order total", "Refund the excess capture immediately."),
    "captured-on-cancelled-order": ("fail", False, "over_captured", "Cancelled order still holds net captured money", "Refund the capture in full."),
    "order-status-mismatch": ("fail", True, "unreconciled", "Order status disagrees with captured/refunded amounts", "Reconcile order status with money movement."),
    "partial-capture": ("warn", True, "unreconciled", "Order only partially captured and policy disallows partial captures", "Capture the remainder or enable allow_partial_captures deliberately."),
    "stale-authorization": ("warn", True, None, "Authorization older than policy with no capture", "Capture, void, or let it expire; stale holds anger customers."),
    "capture-exceeds-authorization": ("fail", False, "over_captured", "Captured more than authorized", "Refund the excess; processors may reject over-capture."),
    "payment-status-amount-mismatch": ("fail", False, None, "Payment status disagrees with authorized/captured amounts or timestamps", "Fix status/amounts at the processor export."),
    "duplicate-capture": ("fail", False, "duplicate_capture", "Same order+amount+idempotency key captured twice", "Refund one capture; enforce idempotency at the API layer."),
    "duplicate-authorization": ("warn", True, None, "Same idempotency key authorized twice with identical parameters", "Void the duplicate authorization."),
    "idempotency-conflict": ("fail", False, None, "Idempotency key reused with different order/amount", "Keys must be unique per logical operation; investigate immediately."),
    "duplicate-processor-txn": ("fail", False, None, "Processor transaction/dispute id appears twice", "Exporter duplicated a record or the processor double-processed; investigate."),
    "refund-exceeds-capture": ("fail", False, "refund_excess", "Succeeded+pending refunds exceed captured amount", "Cancel pending excess refunds; recover over-refunds."),
    "refund-without-capture": ("fail", False, "refund_excess", "Refund against a payment with no capture", "Void the refund; there is nothing to return."),
    "refund-before-capture": ("fail", False, None, "Refund created before the capture", "Timeline is impossible; check exporter clocks/joins."),
    "refund-after-chargeback": ("warn", True, None, "Refund issued after a chargeback opened (within captured total)", "Review for double recovery before releasing funds."),
    "duplicate-refund": ("fail", False, "refund_excess", "Same refund idempotency key used twice identically", "Cancel one refund."),
    "refund-status-mismatch": ("fail", True, None, "Refund status disagrees with completed_at", "Fix refund status/timestamps."),
    "chargeback-exceeds-capture": ("fail", False, "double_recovery", "Chargeback amount exceeds captured amount", "Dispute the excess with the processor."),
    "chargeback-refund-double-recovery": ("fail", False, "double_recovery", "Refunds + open/lost chargebacks exceed captured amount", "Customer recovered twice; represent or recover the excess."),
    "evidence-deadline-overdue": ("fail", True, "open_dispute_exposure", "Open dispute evidence deadline has passed", "Submit evidence now or accept the loss."),
    "evidence-deadline-soon": ("warn", True, "open_dispute_exposure", "Open dispute evidence deadline within 48 hours", "Submit evidence before the deadline."),
    "representment-mismatch": ("fail", True, None, "Representment amount exceeds dispute amount or is non-positive", "Correct the representment amount."),
    "chargeback-status-mismatch": ("fail", True, None, "Chargeback status disagrees with resolved_at", "Fix dispute status/timestamps."),
    "fee-variance": ("fail", True, "fee_variance", "Actual fee differs from recomputed schedule fee beyond tolerance", "Claim the difference from the processor or fix the schedule."),
    "missing-fee": ("fail", True, "fee_variance", "Expected fee record is absent", "Export fee records or correct the schedule."),
    "fee-on-failed-payment": ("fail", True, "fee_variance", "Fee charged on a payment/refund with no successful money movement", "Claim the fee back."),
    "duplicate-fee": ("warn", True, "fee_variance", "Multiple fee records for one subject (summed for variance)", "Confirm the processor really split the fee."),
    "payout-net-mismatch": ("fail", False, "unreconciled", "Payout net != sum(lines) + carryforward", "Do not release; find the missing/extra line."),
    "payout-line-amount-mismatch": ("fail", False, "unreconciled", "Payout line amount/sign disagrees with its referenced entity", "Correct the line; lines must mirror entity amounts exactly."),
    "payout-double-count": ("fail", False, "unreconciled", "Same entity appears in payout lines more than once", "Remove the duplicate line before release."),
    "payout-line-ineligible": ("fail", False, None, "Payout line references an entity in a non-payable state", "Only captured payments, succeeded refunds, open/lost chargebacks and fees may settle."),
    "missing-from-payout": ("fail", True, "missing_from_payout", "Settled capture absent from every payout past the settlement lag", "Chase the processor payout or export the missing payout."),
    "payout-line-missing": ("warn", True, "missing_from_payout", "Succeeded refund / open-lost chargeback / fee absent from payouts past lag", "Confirm the item settled."),
    "payout-before-line-event": ("fail", False, None, "Payout created before one of its line events", "Timeline is impossible; check exporter joins."),
    "negative-payout-paid": ("fail", False, "unreconciled", "Negative-net payout marked paid", "Negative balances carry forward; they are not paid out."),
    "negative-payout-carryforward": ("warn", True, None, "Negative-net payout pending; must carry forward", "Confirm the deficit is carried into the next payout."),
    "bank-deposit-mismatch": ("fail", False, "unreconciled", "Bank deposit amount differs from payout net", "Reconcile against the bank statement before close."),
    "payout-status-mismatch": ("fail", True, None, "Payout status disagrees with paid_at/deposit", "Fix payout status/timestamps."),
    "timeline-violation": ("fail", False, None, "Events out of order or after the export was generated", "Check clocks and exporter joins; impossible timelines hide bugs."),
    "stale-pending-payout": ("warn", True, "missing_from_payout", "Pending payout older than the settlement lag", "Chase the processor; a pending payout past lag is not settled money."),
    "stale-pending-refund": ("warn", True, None, "Pending refund older than the settlement lag", "Chase the processor; pending refunds reserve captured funds."),
    "authorization-exceeds-order": ("warn", True, None, "Uncaptured authorization exceeds the order total", "Void the excess hold; customers see the full authorization."),
    "pending-refund-chargeback-exposure": ("warn", True, "double_recovery", "Pending refunds + succeeded refunds + open/lost chargebacks exceed captured (in-flight double recovery)", "Cancel the pending refund or expect to recover the excess if both settle."),
    "payout-adjustment-unsubstantiated": ("warn", True, "unreconciled", "Adjustment/carryforward without substantive reason+evidence, or aggregate unevidenced magnitude beyond gross lines", "Supply a substantive reason and evidence_ref, or remove the adjustment/carryforward."),
    "waiver-invalid": ("fail", False, None, "Waiver malformed, self-approved, over-long, unknown/unwaivable rule, or wrong scope", "Fix the waiver; invalid waivers never apply."),
    "waiver-expired": ("warn", False, None, "Waiver expired and therefore did not apply", "Renew with fresh approval or fix the finding."),
    "waiver-unused": ("warn", False, None, "Waiver matches no finding", "Remove the stale waiver."),
}

GLOBAL_RULES = {"stale-export", "future-export", "empty-export", "environment-mismatch"}

DEFAULT_POLICY = {
    "fee_schedule": {},
    "fee_tolerance_cents": 1,
    "order_tolerance_cents": 0,
    "settlement_lag_days": 7,
    "auth_stale_days": 7,
    "max_export_age_hours": 48,
    "max_waiver_days": 90,
    "allow_partial_captures": False,
    "expected_environment": None,
    "waivers": [],
}
# Hard floors: policy may tighten, never weaken past these (clamped + finding).
HARD_FLOORS = {
    "fee_tolerance_cents": 10,
    "order_tolerance_cents": 100,
    "settlement_lag_days": 30,
    "auth_stale_days": 30,
    "max_export_age_hours": 168,
    "max_waiver_days": 90,
}
POLICY_INT_RANGES = {
    "fee_tolerance_cents": (0, 10 ** 6),
    "order_tolerance_cents": (0, 10 ** 6),
    "settlement_lag_days": (0, 3650),
    "auth_stale_days": (0, 3650),
    "max_export_age_hours": (1, 10 ** 6),
    "max_waiver_days": (1, 3650),
}
REFUND_FEE_RETURNS = ("full", "none", "proportional")
CHARGEBACK_FEE_RETURNS_ON_WON = ("returned", "kept")


class InputError(Exception):
    pass


# ---------------------------------------------------------------- JSON input
def _check_depth(text):
    depth = 0
    in_str = False
    esc = False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                raise InputError("JSON nesting exceeds %d levels" % MAX_DEPTH)
        elif ch in "]}":
            depth -= 1


def _reject_constant(v):
    raise InputError("non-finite JSON constant %s is not allowed" % v)


def _parse_int(text):
    if len(text.lstrip("-")) > 15:
        raise InputError("integer magnitude beyond plausibility cap")
    return int(text)


def _parse_float(text):
    raise InputError("floating-point numbers are not allowed (money is integer cents): %s" % text[:40])


def _no_dup_keys(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise InputError("duplicate JSON object key: %s" % k[:80])
        obj[k] = v
    return obj


def _check_surrogates(node):
    if isinstance(node, str):
        for ch in node:
            if 0xD800 <= ord(ch) <= 0xDFFF:
                raise InputError("lone surrogate in string")
    elif isinstance(node, dict):
        for k, v in node.items():
            _check_surrogates(k)
            _check_surrogates(v)
    elif isinstance(node, list):
        for v in node:
            _check_surrogates(v)


def load_json_bytes(raw, label):
    if len(raw) > MAX_INPUT_BYTES:
        raise InputError("%s exceeds %d bytes" % (label, MAX_INPUT_BYTES))
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError("%s is not valid UTF-8" % label)
    _check_depth(text)
    try:
        data = json.loads(text, parse_constant=_reject_constant,
                          parse_int=_parse_int, parse_float=_parse_float,
                          object_pairs_hook=_no_dup_keys)
    except InputError:
        raise
    except (ValueError, RecursionError) as e:
        raise InputError("%s is not valid JSON: %s" % (label, str(e)[:200]))
    _check_surrogates(data)
    return data


def load_json_file(path, label):
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_INPUT_BYTES + 1)
    except OSError as e:
        raise InputError("cannot read %s %s: %s" % (label, path, e.strerror or e))
    return load_json_bytes(raw, label)


def parse_time(value):
    """Return aware datetime or None. Requires time + UTC offset."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    text = value.strip()
    if "T" not in text and " " not in text:
        return None
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.astimezone(timezone.utc)


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def half_up_div(numerator, denominator):
    """round(numerator/denominator) half-up for numerator >= 0."""
    return (2 * numerator + denominator) // (2 * denominator)


def expected_capture_fee(captured_cents, schedule):
    return half_up_div(captured_cents * schedule["capture_bps"], 10_000) + schedule["capture_fixed_cents"]


# ------------------------------------------------------------------- policy
def validate_policy(raw, label="policy"):
    """Policy malformation is an input error (exit 2), never a finding."""
    if raw is None:
        raise InputError("%s must be a JSON object, not null" % label)
    if not isinstance(raw, dict):
        raise InputError("%s must be a JSON object" % label)
    for key in raw:
        if key not in DEFAULT_POLICY:
            raise InputError("%s: unknown key %r" % (label, key[:80]))
    out = {}
    for key, val in raw.items():
        if key == "fee_schedule":
            out[key] = _validate_fee_schedule(val, label)
        elif key == "waivers":
            if not isinstance(val, list) or len(val) > 1000:
                raise InputError("%s.waivers must be a list of at most 1000" % label)
            out[key] = val
        elif key == "allow_partial_captures":
            if not isinstance(val, bool):
                raise InputError("%s.allow_partial_captures must be boolean" % label)
            out[key] = val
        elif key == "expected_environment":
            if val is not None and val not in ("prod", "staging", "test"):
                raise InputError("%s.expected_environment must be prod|staging|test|null" % label)
            out[key] = val
        else:
            lo, hi = POLICY_INT_RANGES[key]
            if not is_int(val) or not (lo <= val <= hi):
                raise InputError("%s.%s must be an integer in [%d,%d]" % (label, key, lo, hi))
            out[key] = val
    return out


def _validate_fee_schedule(val, label):
    if not isinstance(val, dict) or len(val) > 64:
        raise InputError("%s.fee_schedule must be an object keyed by currency" % label)
    required = {"capture_bps", "capture_fixed_cents", "refund_fee_return", "chargeback_fee_cents"}
    optional = {"chargeback_fee_return_on_won"}
    out = {}
    for cur, sched in val.items():
        if not CURRENCY_RE.match(cur) or cur not in ISO_4217:
            raise InputError("%s.fee_schedule has a key that is not an ISO 4217 currency code" % label)
        if not isinstance(sched, dict) or not (required <= set(sched) <= required | optional):
            raise InputError("%s.fee_schedule.%s must have %s plus optional %s"
                             % (label, cur, sorted(required), sorted(optional)))
        if sched.get("chargeback_fee_return_on_won", "returned") not in CHARGEBACK_FEE_RETURNS_ON_WON:
            raise InputError("%s.fee_schedule.%s.chargeback_fee_return_on_won must be one of %s"
                             % (label, cur, CHARGEBACK_FEE_RETURNS_ON_WON))
        if not is_int(sched["capture_bps"]) or not (0 <= sched["capture_bps"] <= MAX_BPS):
            raise InputError("%s.fee_schedule.%s.capture_bps out of range" % (label, cur))
        for f in ("capture_fixed_cents", "chargeback_fee_cents"):
            if not is_int(sched[f]) or not (0 <= sched[f] <= MAX_FIXED_CENTS):
                raise InputError("%s.fee_schedule.%s.%s out of range" % (label, cur, f))
        if sched["refund_fee_return"] not in REFUND_FEE_RETURNS:
            raise InputError("%s.fee_schedule.%s.refund_fee_return must be one of %s"
                             % (label, cur, REFUND_FEE_RETURNS))
        out[cur] = dict(sched)
    return out


def effective_policy(raw_policy, auditor):
    eff = copy.deepcopy(DEFAULT_POLICY)
    eff.update(copy.deepcopy(raw_policy))
    for key, cap in HARD_FLOORS.items():
        if eff[key] > cap:
            auditor.add("policy-weakening", None,
                        "policy %s=%d exceeds hard floor %d; clamped to %d"
                        % (key, eff[key], cap, cap),
                        evidence={"key": key, "requested": eff[key], "hard_floor": cap})
            eff[key] = cap
    return eff


# ------------------------------------------------------------------ auditor
class Auditor:
    def __init__(self):
        self.findings = []
        self.checks_run = 0
        self.checks_skipped = 0

    def add(self, rule, entity_id, message, severity=None, amount_cents=None,
            currency=None, evidence=None):
        sev, waivable, category, _summary, fix = RULES[rule]
        self.findings.append({
            "rule": rule,
            "severity": severity or sev,
            "waivable": waivable,
            "entity_id": entity_id,
            "message": message,
            "amount_cents": amount_cents,
            "currency": currency,
            "category": category,
            "evidence": evidence or {},
            "remediation": fix,
            "waived": False,
        })

    def check(self, n=1):
        self.checks_run += n

    def skip(self, n=1):
        self.checks_skipped += n


# ------------------------------------------------------------ schema checks
# field spec: (kind, nullable, extra) kind in str/int/ts/enum/currency/list
ENTITY_SPECS = {
    "orders": {
        "id": ("str", False, None), "total_cents": ("int", False, (0, MAX_AMOUNT_CENTS)),
        "currency": ("currency", False, None),
        "status": ("enum", False, ("open", "paid", "fulfilled", "cancelled", "refunded", "partially_refunded")),
        "created_at": ("ts", False, None), "customer_ref": ("str", True, None),
    },
    "payments": {
        "id": ("str", False, None), "order_id": ("str", False, None),
        "processor_txn_id": ("str", True, None), "idempotency_key": ("str", True, None),
        "currency": ("currency", False, None),
        "authorized_cents": ("int", False, (0, MAX_AMOUNT_CENTS)),
        "captured_cents": ("int", False, (0, MAX_AMOUNT_CENTS)),
        "status": ("enum", False, ("authorized", "captured", "partially_captured", "failed", "cancelled", "voided")),
        "authorized_at": ("ts", True, None), "captured_at": ("ts", True, None),
    },
    "refunds": {
        "id": ("str", False, None), "payment_id": ("str", False, None),
        "processor_txn_id": ("str", True, None), "idempotency_key": ("str", True, None),
        "amount_cents": ("int", False, (1, MAX_AMOUNT_CENTS)),
        "currency": ("currency", False, None),
        "status": ("enum", False, ("pending", "succeeded", "failed", "cancelled")),
        "created_at": ("ts", False, None), "completed_at": ("ts", True, None),
    },
    "chargebacks": {
        "id": ("str", False, None), "payment_id": ("str", False, None),
        "processor_dispute_id": ("str", True, None),
        "amount_cents": ("int", False, (1, MAX_AMOUNT_CENTS)),
        "currency": ("currency", False, None),
        "status": ("enum", False, ("open", "won", "lost")),
        "opened_at": ("ts", False, None), "evidence_due_at": ("ts", True, None),
        "representment_amount_cents": ("int", True, (0, MAX_AMOUNT_CENTS)),
        "fee_cents": ("int", False, (0, MAX_AMOUNT_CENTS)),
        "resolved_at": ("ts", True, None),
    },
    "fees": {
        "id": ("str", False, None),
        "subject_kind": ("enum", False, ("capture", "refund", "chargeback")),
        "subject_id": ("str", False, None),
        "processor_txn_id": ("str", True, None),
        "amount_cents": ("int", False, (-MAX_AMOUNT_CENTS, MAX_AMOUNT_CENTS)),
        "currency": ("currency", False, None), "charged_at": ("ts", False, None),
    },
    "payouts": {
        "id": ("str", False, None), "currency": ("currency", False, None),
        "status": ("enum", False, ("pending", "paid", "failed")),
        "created_at": ("ts", False, None), "paid_at": ("ts", True, None),
        "net_cents": ("int", False, (-MAX_AMOUNT_CENTS, MAX_AMOUNT_CENTS)),
        "carryforward_cents": ("int", False, (-MAX_AMOUNT_CENTS, MAX_AMOUNT_CENTS)),
        "bank_deposit_cents": ("int", True, (0, MAX_AMOUNT_CENTS)),
        "carryforward_reason": ("str", True, None),
        "carryforward_evidence_ref": ("str", True, None),
        "lines": ("list", False, None),
    },
}
LINE_SPEC = {
    "id": ("str", False, None),
    "kind": ("enum", False, ("capture", "refund", "chargeback", "fee", "adjustment")),
    "ref_id": ("str", True, None),
    "amount_cents": ("int", False, (-MAX_AMOUNT_CENTS, MAX_AMOUNT_CENTS)),
    "reason": ("str", True, None),
    "evidence_ref": ("str", True, None),
}
# Optional (may be absent entirely, not only null): evidence fields added
# in 1.1.0 so older exports stay readable; absence is handled by the
# substantiation checks, never silently treated as evidence.
OPTIONAL_FIELDS = {
    "payouts": {"carryforward_reason", "carryforward_evidence_ref"},
    "payout line": {"reason", "evidence_ref"},
}
TOP_LEVEL = {"schema_version", "generated_at", "environment", "policy"} | set(ENTITY_SPECS)
SINGULAR = {"orders": "order", "payments": "payment", "refunds": "refund",
            "chargebacks": "chargeback", "fees": "fee", "payouts": "payout"}


def _validate_entity(aud, kind, obj, spec, times):
    """Return True if structurally valid. Records findings; raises InputError
    only on plausibility-cap breaches (hostile magnitudes)."""
    label = SINGULAR.get(kind, kind)
    eid = obj.get("id") if isinstance(obj, dict) and isinstance(obj.get("id"), str) else None
    where = "%s %s" % (label, eid) if eid else label
    if not isinstance(obj, dict):
        aud.add("invalid-type", None, "%s entry is not an object" % label)
        return False
    ok = True
    for field in obj:
        aud.check()
        if field not in spec:
            aud.add("unknown-field", eid, "%s has unknown field %s" % (where, field),
                    evidence={"field": field})
            ok = False
    for field, (ftype, nullable, extra) in spec.items():
        aud.check()
        if field not in obj:
            if field in OPTIONAL_FIELDS.get(kind, ()):
                continue
            aud.add("missing-field", eid, "%s is missing required field %s" % (where, field),
                    evidence={"field": field})
            ok = False
            continue
        val = obj[field]
        if val is None:
            if nullable:
                continue
            aud.add("invalid-type", eid, "%s.%s is null but not nullable" % (where, field),
                    evidence={"field": field})
            ok = False
            continue
        if ftype == "str":
            if not isinstance(val, str) or val == "":
                aud.add("invalid-type", eid, "%s.%s must be a non-empty string" % (where, field),
                        evidence={"field": field})
                ok = False
            elif len(val) > MAX_STRING:
                raise InputError("%s.%s exceeds %d characters" % (where, field, MAX_STRING))
        elif ftype == "int":
            if not is_int(val):
                aud.add("invalid-type", eid, "%s.%s must be an integer (cents), got %s"
                        % (where, field, type(val).__name__), evidence={"field": field})
                ok = False
            elif abs(val) > MAX_AMOUNT_CENTS:
                raise InputError("%s.%s magnitude beyond plausibility cap" % (where, field))
            elif not (extra[0] <= val <= extra[1]):
                aud.add("invalid-value", eid, "%s.%s=%d outside [%d,%d]"
                        % (where, field, val, extra[0], extra[1]), evidence={"field": field})
                ok = False
        elif ftype == "currency":
            if not isinstance(val, str) or not CURRENCY_RE.match(val) or val not in ISO_4217:
                # never quote the raw invalid value (masked-report hygiene)
                aud.add("invalid-value", eid, "%s.currency is not a known uppercase ISO 4217 code" % where,
                        evidence={"field": field})
                ok = False
        elif ftype == "enum":
            if val not in extra:
                aud.add("invalid-value", eid, "%s.%s is not one of %s"
                        % (where, field, list(extra)),
                        evidence={"field": field})
                ok = False
        elif ftype == "ts":
            dt = parse_time(val)
            if dt is None:
                aud.add("invalid-timestamp", eid,
                        "%s.%s must be ISO-8601 with time and UTC offset" % (where, field),
                        evidence={"field": field})
                ok = False
            elif not (2000 <= dt.year <= 2100):
                raise InputError("%s.%s year outside plausibility range" % (where, field))
            else:
                times[(kind, eid, field)] = dt
        elif ftype == "list":
            if not isinstance(val, list):
                aud.add("invalid-type", eid, "%s.%s must be a list (present-but-null is an error)"
                        % (where, field), evidence={"field": field})
                ok = False
            elif len(val) > MAX_ENTITIES_PER_LIST:
                raise InputError("%s.%s exceeds %d entries" % (where, field, MAX_ENTITIES_PER_LIST))
    return ok


def _substantiated(reason, evidence_ref):
    """Reason+evidence count only when each carries at least 3
    non-whitespace characters: whitespace-only or token values such as
    "ok"/"x" substantiate nothing."""
    return all(isinstance(v, str)
               and sum(1 for ch in v if not ch.isspace()) >= 3
               for v in (reason, evidence_ref))


# -------------------------------------------------------------------- audit
def audit(export, raw_policy, as_of):
    aud = Auditor()
    if not isinstance(export, dict):
        raise InputError("export must be a JSON object")
    if export.get("schema_version") != 1 or isinstance(export.get("schema_version"), bool):
        raise InputError("schema_version must be the integer 1")
    pol = effective_policy(raw_policy, aud)
    times = {}

    for field in export:
        aud.check()
        if field not in TOP_LEVEL:
            aud.add("unknown-field", None, "export has unknown top-level field %s" % field,
                    evidence={"field": field})
    generated_at = None
    aud.check()
    if "generated_at" not in export:
        aud.add("missing-field", None, "export is missing generated_at", evidence={"field": "generated_at"})
    else:
        generated_at = parse_time(export["generated_at"])
        if generated_at is None:
            aud.add("invalid-timestamp", None, "generated_at must be ISO-8601 with UTC offset",
                    evidence={"field": "generated_at"})
    environment = export.get("environment")
    aud.check()
    if environment not in ("prod", "staging", "test"):
        aud.add("invalid-value", None, "environment must be prod|staging|test",
                evidence={"field": "environment"})
        environment = None
    if pol["expected_environment"] and environment and environment != pol["expected_environment"]:
        aud.check()
        aud.add("environment-mismatch", None,
                "export environment %s != policy pin %s" % (environment, pol["expected_environment"]))

    # ---- structural validation + duplicate ids
    valid = {}       # kind -> {id: entity} (first occurrence, structurally valid)
    known_ids = {}   # kind -> set of ids present at all
    raw_counts = {}
    total = 0
    for kind, spec in ENTITY_SPECS.items():
        valid[kind] = {}
        known_ids[kind] = set()
        raw = export.get(kind)
        aud.check()
        if raw is None and kind not in export:
            aud.add("missing-field", None, "export is missing %s" % kind, evidence={"field": kind})
            raw = []
        elif not isinstance(raw, list):
            aud.add("invalid-type", None, "%s must be a list (present-but-null is an error)" % kind,
                    evidence={"field": kind})
            raw = []
        if len(raw) > MAX_ENTITIES_PER_LIST:
            raise InputError("%s exceeds %d entries" % (kind, MAX_ENTITIES_PER_LIST))
        total += len(raw)
        if total > MAX_ENTITIES_TOTAL:
            raise InputError("export exceeds %d entities" % MAX_ENTITIES_TOTAL)
        raw_counts[kind] = len(raw)
        for obj in raw:
            ok = _validate_entity(aud, kind, obj, spec, times)
            if not isinstance(obj, dict) or not isinstance(obj.get("id"), str):
                aud.skip()
                continue
            eid = obj["id"]
            aud.check()
            if eid in known_ids[kind]:
                aud.add("duplicate-id", eid, "duplicate %s id %s; later copy excluded from math"
                        % (SINGULAR[kind], eid))
                continue
            known_ids[kind].add(eid)
            if ok:
                valid[kind][eid] = obj
            else:
                aud.skip()

    orders, payments = valid["orders"], valid["payments"]
    refunds, chargebacks = valid["refunds"], valid["chargebacks"]
    fees, payouts = valid["fees"], valid["payouts"]

    def t(kind, eid, field):
        return times.get((kind, eid, field))

    def ref(kind, eid, from_label, from_id):
        """Resolve reference: entity, 'invalid' (present but broken), or None (dangling)."""
        aud.check()
        if eid in valid[kind]:
            return valid[kind][eid]
        if eid in known_ids[kind]:
            aud.skip()
            return "invalid"
        aud.add("dangling-reference", from_id,
                "%s %s references missing %s %s" % (from_label, from_id, SINGULAR[kind], eid),
                evidence={"referenced_kind": kind, "referenced_id": eid})
        return None

    def currency_check(a_cur, b_cur, label, eid, amount=None):
        aud.check()
        if a_cur != b_cur:
            aud.add("currency-mismatch", eid, "%s currency %s != %s" % (label, a_cur, b_cur),
                    amount_cents=amount, currency=a_cur)
            return False
        return True

    # ---- export freshness / emptiness
    aud.check()
    if not orders and not payments:
        aud.add("empty-export", None, "export has no valid orders or payments; nothing is proven")
    if generated_at is not None:
        aud.check(2)
        age_hours = (as_of - generated_at).total_seconds() / 3600.0
        if age_hours < -5 / 60.0:
            aud.add("future-export", None, "generated_at is %.2f hours after as-of" % -age_hours)
        elif age_hours > pol["max_export_age_hours"]:
            aud.add("stale-export", None,
                    "export age %.1f hours exceeds policy max %d hours"
                    % (age_hours, pol["max_export_age_hours"]))
    else:
        aud.skip(2)

    # ---- future-dated events: nothing that already happened may be dated
    # after generated_at. evidence_due_at is a deadline and may be future.
    if generated_at is not None:
        event_fields = {
            "orders": ("created_at",),
            "payments": ("authorized_at", "captured_at"),
            "refunds": ("created_at", "completed_at"),
            "chargebacks": ("opened_at", "resolved_at"),
            "fees": ("charged_at",),
            "payouts": ("created_at", "paid_at"),
        }
        for kind, fields in event_fields.items():
            for eid in valid[kind]:
                for field in fields:
                    aud.check()
                    when = t(kind, eid, field)
                    if when and when > generated_at:
                        aud.add("timeline-violation", eid,
                                "%s %s %s is after generated_at" % (SINGULAR[kind], eid, field),
                                evidence={"field": field})
    else:
        aud.skip()

    # ---- payments: status/amount, references, timeline, duplicates
    captured_payments = {}
    for pid, p in payments.items():
        order = ref("orders", p["order_id"], "payment", pid)
        if isinstance(order, dict):
            currency_check(p["currency"], order["currency"],
                           "payment %s vs order %s" % (pid, p["order_id"]), pid, p["captured_cents"])
            aud.check()
            if (p["status"] in ("authorized", "partially_captured")
                    and p["authorized_cents"] > order["total_cents"] + pol["order_tolerance_cents"]):
                aud.add("authorization-exceeds-order", pid,
                        "payment %s authorized %d exceeds order %s total %d"
                        % (pid, p["authorized_cents"], p["order_id"], order["total_cents"]),
                        amount_cents=p["authorized_cents"] - order["total_cents"],
                        currency=p["currency"])
            oc, pc = t("orders", p["order_id"], "created_at"), t("payments", pid, "authorized_at") or t("payments", pid, "captured_at")
            aud.check()
            if oc and pc and pc < oc:
                aud.add("timeline-violation", pid, "payment %s predates its order %s" % (pid, p["order_id"]))
        aud.check(4)
        st, auth, cap = p["status"], p["authorized_cents"], p["captured_cents"]
        if cap > auth and auth > 0 or (cap > 0 and auth == 0 and st in ("captured", "partially_captured")):
            # direct capture (auth==cap) is fine; cap>auth is not
            if cap > auth:
                aud.add("capture-exceeds-authorization", pid,
                        "payment %s captured %d > authorized %d" % (pid, cap, auth),
                        amount_cents=cap - auth, currency=p["currency"])
        if st == "captured" and cap <= 0:
            aud.add("payment-status-amount-mismatch", pid, "payment %s captured but captured_cents=0" % pid)
        if st == "partially_captured" and not (0 < cap < auth):
            aud.add("payment-status-amount-mismatch", pid,
                    "payment %s partially_captured but captured %d vs authorized %d" % (pid, cap, auth))
        if st in ("authorized", "failed", "cancelled", "voided") and cap != 0:
            aud.add("payment-status-amount-mismatch", pid,
                    "payment %s is %s but captured_cents=%d" % (pid, st, cap),
                    amount_cents=cap, currency=p["currency"])
        if st in ("captured", "partially_captured"):
            if cap > 0:
                captured_payments[pid] = p
            if p["captured_at"] is None:
                aud.add("payment-status-amount-mismatch", pid,
                        "payment %s captured but captured_at is null" % pid)
        if st in ("failed", "cancelled", "voided") and p["captured_at"] is not None:
            aud.add("payment-status-amount-mismatch", pid,
                    "payment %s is %s but captured_at is set" % (pid, st))
        at, ct = t("payments", pid, "authorized_at"), t("payments", pid, "captured_at")
        aud.check()
        if at and ct and ct < at:
            aud.add("timeline-violation", pid, "payment %s captured before it was authorized" % pid)
        if st == "authorized":
            aud.check()
            if at and as_of - at > timedelta(days=pol["auth_stale_days"]):
                aud.add("stale-authorization", pid,
                        "payment %s authorized %.1f days ago, still uncaptured (policy %d)"
                        % (pid, (as_of - at).total_seconds() / 86400.0, pol["auth_stale_days"]),
                        amount_cents=auth, currency=p["currency"])
            elif at is None:
                aud.add("missing-evidence", pid,
                        "payment %s authorized but authorized_at is null; staleness unverifiable" % pid)

    _duplicate_keys(aud, payments, "processor_txn_id", "duplicate-processor-txn", "payment")
    _duplicate_keys(aud, refunds, "processor_txn_id", "duplicate-processor-txn", "refund")
    _duplicate_keys(aud, chargebacks, "processor_dispute_id", "duplicate-processor-txn", "chargeback")
    _duplicate_keys(aud, fees, "processor_txn_id", "duplicate-processor-txn", "fee")

    # idempotency: payments
    by_key = {}
    for pid, p in payments.items():
        if p["idempotency_key"]:
            by_key.setdefault(p["idempotency_key"], []).append(p)
    for key, group in by_key.items():
        if len(group) < 2:
            continue
        aud.check()
        sigs = {(g["order_id"], g["authorized_cents"], g["currency"]) for g in group}
        ids = sorted(g["id"] for g in group)
        if len(sigs) > 1:
            aud.add("idempotency-conflict", ids[0],
                    "idempotency key %s reused with different order/amount across payments %s"
                    % (key, ", ".join(ids)), evidence={"payment_ids": ids})
        elif sum(1 for g in group if g["id"] in captured_payments) > 1:
            caps = [payments[i]["captured_cents"] for i in ids if i in captured_payments]
            aud.add("duplicate-capture", ids[0],
                    "payments %s share idempotency key %s and more than one captured"
                    % (", ".join(ids), key),
                    amount_cents=sum(caps[1:]), currency=group[0]["currency"],
                    evidence={"payment_ids": ids, "captured_cents_list": caps})
        else:
            aud.add("duplicate-authorization", ids[0],
                    "payments %s share idempotency key %s" % (", ".join(ids), key),
                    evidence={"payment_ids": ids})
    # duplicate capture by order+amount+key is covered above; also flag
    # exact order+amount+processor duplicates via processor txn rule.

    # ---- refunds
    refunds_by_payment = {}
    for rid, r in refunds.items():
        pay = ref("payments", r["payment_id"], "refund", rid)
        refunds_by_payment.setdefault(r["payment_id"], []).append(r)
        aud.check(3)
        if r["status"] == "succeeded" and r["completed_at"] is None:
            aud.add("refund-status-mismatch", rid, "refund %s succeeded but completed_at is null" % rid)
        if r["status"] in ("pending", "failed", "cancelled") and r["completed_at"] is not None:
            aud.add("refund-status-mismatch", rid,
                    "refund %s is %s but completed_at is set" % (rid, r["status"]))
        created, completed = t("refunds", rid, "created_at"), t("refunds", rid, "completed_at")
        if created and completed and completed < created:
            aud.add("timeline-violation", rid, "refund %s completed before it was created" % rid)
        if r["status"] == "pending" and created and \
                as_of - created > timedelta(days=pol["settlement_lag_days"]):
            aud.add("stale-pending-refund", rid,
                    "refund %s pending %.1f days (settlement lag %d)"
                    % (rid, (as_of - created).total_seconds() / 86400.0,
                       pol["settlement_lag_days"]),
                    amount_cents=r["amount_cents"], currency=r["currency"])
        if isinstance(pay, dict):
            currency_check(r["currency"], pay["currency"],
                           "refund %s vs payment %s" % (rid, r["payment_id"]), rid, r["amount_cents"])
            cap_at = t("payments", r["payment_id"], "captured_at")
            aud.check()
            if cap_at and created and created < cap_at:
                aud.add("refund-before-capture", rid,
                        "refund %s created before payment %s was captured" % (rid, r["payment_id"]),
                        amount_cents=r["amount_cents"], currency=r["currency"])
            if pay["captured_cents"] <= 0 and r["status"] in ("pending", "succeeded"):
                aud.add("refund-without-capture", rid,
                        "refund %s against uncaptured payment %s" % (rid, r["payment_id"]),
                        amount_cents=r["amount_cents"], currency=r["currency"])
    # refund idempotency
    by_key = {}
    for rid, r in refunds.items():
        if r["idempotency_key"]:
            by_key.setdefault(r["idempotency_key"], []).append(r)
    for key, group in by_key.items():
        if len(group) < 2:
            continue
        aud.check()
        sigs = {(g["payment_id"], g["amount_cents"], g["currency"]) for g in group}
        ids = sorted(g["id"] for g in group)
        if len(sigs) > 1:
            aud.add("idempotency-conflict", ids[0],
                    "refund idempotency key %s reused with different payment/amount across %s"
                    % (key, ", ".join(ids)), evidence={"refund_ids": ids})
        elif sum(1 for g in group if g["status"] in ("pending", "succeeded")) > 1:
            amounts = [r["amount_cents"] for r in sorted(group, key=lambda g: g["id"])
                       if r["status"] in ("pending", "succeeded")]
            aud.add("duplicate-refund", ids[0],
                    "refunds %s share idempotency key %s" % (", ".join(ids), key),
                    amount_cents=sum(amounts[1:]), currency=group[0]["currency"],
                    evidence={"refund_ids": ids})

    def refund_sums(pid):
        succ = sum(r["amount_cents"] for r in refunds_by_payment.get(pid, []) if r["status"] == "succeeded")
        pend = sum(r["amount_cents"] for r in refunds_by_payment.get(pid, []) if r["status"] == "pending")
        return succ, pend

    for pid, p in payments.items():
        if pid not in refunds_by_payment:
            continue
        succ, pend = refund_sums(pid)
        aud.check()
        if succ + pend > p["captured_cents"] and p["captured_cents"] > 0:
            aud.add("refund-exceeds-capture", pid,
                    "payment %s refunds succeeded %d + pending %d exceed captured %d"
                    % (pid, succ, pend, p["captured_cents"]),
                    amount_cents=succ + pend - p["captured_cents"], currency=p["currency"],
                    evidence={"succeeded_cents": succ, "pending_cents": pend,
                              "captured_cents": p["captured_cents"]})

    # ---- chargebacks
    cb_by_payment = {}
    for cid, c in chargebacks.items():
        pay = ref("payments", c["payment_id"], "chargeback", cid)
        cb_by_payment.setdefault(c["payment_id"], []).append(c)
        aud.check(4)
        if c["status"] == "open" and c["resolved_at"] is not None:
            aud.add("chargeback-status-mismatch", cid, "chargeback %s open but resolved_at is set" % cid)
        if c["status"] in ("won", "lost") and c["resolved_at"] is None:
            aud.add("chargeback-status-mismatch", cid,
                    "chargeback %s is %s but resolved_at is null" % (cid, c["status"]))
        opened, resolved = t("chargebacks", cid, "opened_at"), t("chargebacks", cid, "resolved_at")
        due = t("chargebacks", cid, "evidence_due_at")
        if opened and resolved and resolved < opened:
            aud.add("timeline-violation", cid, "chargeback %s resolved before it opened" % cid)
        if c["representment_amount_cents"] is not None and not (0 < c["representment_amount_cents"] <= c["amount_cents"]):
            aud.add("representment-mismatch", cid,
                    "chargeback %s representment %d vs dispute amount %d"
                    % (cid, c["representment_amount_cents"], c["amount_cents"]),
                    amount_cents=c["amount_cents"], currency=c["currency"])
        if c["status"] == "open":
            if due is None:
                aud.add("missing-evidence", cid,
                        "open chargeback %s has no evidence_due_at" % cid,
                        amount_cents=c["amount_cents"], currency=c["currency"])
            elif due < as_of:
                aud.add("evidence-deadline-overdue", cid,
                        "chargeback %s evidence was due %s" % (cid, c["evidence_due_at"]),
                        amount_cents=c["amount_cents"], currency=c["currency"])
            elif due - as_of <= timedelta(hours=48):
                aud.add("evidence-deadline-soon", cid,
                        "chargeback %s evidence due within 48 hours (%s)" % (cid, c["evidence_due_at"]),
                        amount_cents=c["amount_cents"], currency=c["currency"])
        if isinstance(pay, dict):
            currency_check(c["currency"], pay["currency"],
                           "chargeback %s vs payment %s" % (cid, c["payment_id"]), cid, c["amount_cents"])
            cap_at = t("payments", c["payment_id"], "captured_at")
            aud.check()
            if cap_at and opened and opened < cap_at:
                aud.add("timeline-violation", cid,
                        "chargeback %s opened before payment %s was captured" % (cid, c["payment_id"]))
            if c["amount_cents"] > pay["captured_cents"]:
                aud.add("chargeback-exceeds-capture", cid,
                        "chargeback %s amount %d exceeds captured %d"
                        % (cid, c["amount_cents"], pay["captured_cents"]),
                        amount_cents=c["amount_cents"] - pay["captured_cents"], currency=c["currency"])
    for pid, group in cb_by_payment.items():
        pay = payments.get(pid)
        if not pay:
            aud.skip()
            continue
        succ, pend = refund_sums(pid)
        # Definition: customer recovery = succeeded refunds + open/lost
        # chargebacks (won = funds returned, excluded). It may never
        # exceed the captured amount. Pending refunds are not yet customer
        # money, but pending + recovery > captured is in-flight exposure.
        cb_open_lost = sum(c["amount_cents"] for c in group if c["status"] in ("open", "lost"))
        recovery = succ + cb_open_lost
        aud.check(2)
        double_recovery = recovery > pay["captured_cents"] and pay["captured_cents"] > 0
        if double_recovery:
            aud.add("chargeback-refund-double-recovery", pid,
                    "payment %s customer recovery %d (refunds %d + open/lost chargebacks %d) exceeds captured %d"
                    % (pid, recovery, succ, cb_open_lost, pay["captured_cents"]),
                    amount_cents=recovery - pay["captured_cents"], currency=pay["currency"],
                    evidence={"succeeded_refunds_cents": succ, "recovery_cents": recovery,
                              "captured_cents": pay["captured_cents"]})
        elif pend and recovery + pend > pay["captured_cents"] and pay["captured_cents"] > 0:
            aud.add("pending-refund-chargeback-exposure", pid,
                    "payment %s in-flight recovery %d (succeeded refunds %d + pending refunds %d + open/lost chargebacks %d) exceeds captured %d"
                    % (pid, recovery + pend, succ, pend, cb_open_lost, pay["captured_cents"]),
                    amount_cents=recovery + pend - pay["captured_cents"], currency=pay["currency"],
                    evidence={"succeeded_refunds_cents": succ, "pending_cents": pend,
                              "recovery_cents": recovery,
                              "captured_cents": pay["captured_cents"]})
        # Linear: only the earliest open/lost chargeback matters per refund.
        earliest = None
        for c in group:
            if c["status"] in ("open", "lost"):
                opened = t("chargebacks", c["id"], "opened_at")
                if opened and (earliest is None or opened < earliest[0]):
                    earliest = (opened, c["id"])
        if earliest and not double_recovery:
            for r in refunds_by_payment.get(pid, []):
                aud.check()
                rc = t("refunds", r["id"], "created_at")
                if r["status"] in ("succeeded", "pending") and rc and rc > earliest[0]:
                    aud.add("refund-after-chargeback", r["id"],
                            "refund %s (%s) issued after chargeback %s opened on payment %s"
                            % (r["id"], r["status"], earliest[1], pid),
                            amount_cents=r["amount_cents"], currency=r["currency"])

    # ---- order tie-out
    payments_by_order = {}
    for pid, p in payments.items():
        payments_by_order.setdefault(p["order_id"], []).append(p)
    order_metrics = {"eligible": 0, "tied": 0, "eligible_ids": []}
    for oid, o in orders.items():
        group = payments_by_order.get(oid, [])
        captured = sum(p["captured_cents"] for p in group if p["id"] in captured_payments)
        succ_refunds = sum(refund_sums(p["id"])[0] for p in group)
        net = captured - succ_refunds
        tol = pol["order_tolerance_cents"]
        aud.check(3)
        if o["status"] in ("paid", "fulfilled", "refunded", "partially_refunded"):
            order_metrics["eligible"] += 1
            order_metrics["eligible_ids"].append(oid)
        tied = True
        if captured - o["total_cents"] > tol:
            aud.add("order-overcaptured", oid,
                    "order %s captured %d exceeds total %d" % (oid, captured, o["total_cents"]),
                    amount_cents=captured - o["total_cents"], currency=o["currency"],
                    evidence={"captured_cents": captured, "total_cents": o["total_cents"]})
            tied = False
        if o["status"] in ("paid", "fulfilled"):
            if o["total_cents"] - captured > tol:
                aud.add("order-undercaptured", oid,
                        "order %s is %s but captured %d of total %d"
                        % (oid, o["status"], captured, o["total_cents"]),
                        amount_cents=o["total_cents"] - captured, currency=o["currency"],
                        evidence={"captured_cents": captured, "total_cents": o["total_cents"]})
                tied = False
            elif captured > 0 and succ_refunds >= captured:
                aud.add("order-status-mismatch", oid,
                        "order %s is %s but fully refunded (%d of %d)"
                        % (oid, o["status"], succ_refunds, captured),
                        amount_cents=succ_refunds, currency=o["currency"])
                tied = False
        elif o["status"] == "cancelled":
            if net > tol:
                aud.add("captured-on-cancelled-order", oid,
                        "cancelled order %s still holds net %d (captured %d, refunded %d)"
                        % (oid, net, captured, succ_refunds),
                        amount_cents=net, currency=o["currency"])
                tied = False
        elif o["status"] in ("refunded", "partially_refunded"):
            # Relabeling cannot hide under-capture: these statuses claim the
            # order was paid in full before money came back.
            if o["total_cents"] - captured > tol:
                aud.add("order-undercaptured", oid,
                        "order %s is %s but captured %d of total %d"
                        % (oid, o["status"], captured, o["total_cents"]),
                        amount_cents=o["total_cents"] - captured, currency=o["currency"],
                        evidence={"captured_cents": captured, "total_cents": o["total_cents"]})
                tied = False
            if o["status"] == "refunded" and not (captured > 0 and succ_refunds >= captured - tol):
                aud.add("order-status-mismatch", oid,
                        "order %s marked refunded but refunded %d of captured %d"
                        % (oid, succ_refunds, captured),
                        amount_cents=abs(captured - succ_refunds), currency=o["currency"])
                tied = False
            if o["status"] == "partially_refunded" and not (0 < succ_refunds < captured):
                aud.add("order-status-mismatch", oid,
                        "order %s marked partially_refunded but refunded %d of captured %d"
                        % (oid, succ_refunds, captured),
                        amount_cents=succ_refunds, currency=o["currency"])
                tied = False
        if o["status"] == "open" and captured > 0 and captured >= o["total_cents"] - tol:
            aud.add("order-status-mismatch", oid,
                    "order %s is open but captured %d of total %d"
                    % (oid, captured, o["total_cents"]),
                    amount_cents=captured, currency=o["currency"])
            tied = False
        if (0 < captured < o["total_cents"] - tol and o["status"] in ("open", "paid", "fulfilled")
                and not pol["allow_partial_captures"]):
            aud.add("partial-capture", oid,
                    "order %s captured %d of %d and allow_partial_captures is false"
                    % (oid, captured, o["total_cents"]),
                    amount_cents=o["total_cents"] - captured, currency=o["currency"])
        if o["status"] in ("paid", "fulfilled", "refunded", "partially_refunded") and tied:
            order_metrics["tied"] += 1

    # Thin export: orders exist but no money ever moved and no order claims
    # to be paid -- nothing about reconciliation is proven.
    aud.check()
    if orders and not captured_payments and not order_metrics["eligible"]:
        first_oid = sorted(orders)[0]
        aud.add("missing-evidence", first_oid,
                "thin export: %d order(s), no captured payments and no paid/fulfilled/refunded orders; reconciliation unproven"
                % len(orders))

    # ---- fees
    fee_by_subject = {}
    subject_kind_map = {"capture": "payments", "refund": "refunds", "chargeback": "chargebacks"}
    for fid, f in fees.items():
        subj = ref(subject_kind_map[f["subject_kind"]], f["subject_id"], "fee", fid)
        fee_by_subject.setdefault((f["subject_kind"], f["subject_id"]), []).append(f)
        aud.check()
        if isinstance(subj, dict):
            currency_check(f["currency"], subj["currency"],
                           "fee %s vs %s %s" % (fid, f["subject_kind"], f["subject_id"]),
                           fid, abs(f["amount_cents"]))
            event = None
            if f["subject_kind"] == "capture":
                event = t("payments", f["subject_id"], "captured_at")
            elif f["subject_kind"] == "refund":
                event = t("refunds", f["subject_id"], "completed_at") or t("refunds", f["subject_id"], "created_at")
            else:
                event = t("chargebacks", f["subject_id"], "opened_at")
            charged = t("fees", fid, "charged_at")
            aud.check()
            if event and charged and charged < event:
                aud.add("timeline-violation", fid,
                        "fee %s charged before its %s event" % (fid, f["subject_kind"]))
    for (kind, sid), group in fee_by_subject.items():
        aud.check()
        if len(group) > 1:
            aud.add("duplicate-fee", sid,
                    "%d fee records for %s %s (summed): %s"
                    % (len(group), kind, sid, ", ".join(sorted(g["id"] for g in group))),
                    amount_cents=sum(g["amount_cents"] for g in group),
                    currency=group[0]["currency"])

    fee_checks = {"eligible": 0, "within_tolerance": 0}
    schedule = pol["fee_schedule"]
    tol_fee = pol["fee_tolerance_cents"]

    def fee_expectation(kind, sid, expected, currency, label):
        """Compare summed fee records for a subject against expected cents."""
        group = fee_by_subject.get((kind, sid), [])
        fee_checks["eligible"] += 1
        aud.check()
        if not group:
            if expected != 0:
                aud.add("missing-fee", sid,
                        "no fee record for %s; expected %d %s" % (label, expected, currency),
                        amount_cents=abs(expected), currency=currency)
            else:
                fee_checks["within_tolerance"] += 1
            return
        actual = sum(g["amount_cents"] for g in group)
        if abs(actual - expected) > tol_fee:
            aud.add("fee-variance", sid,
                    "%s fee actual %d vs expected %d %s (tolerance %d)"
                    % (label, actual, expected, currency, tol_fee),
                    amount_cents=abs(actual - expected), currency=currency,
                    evidence={"actual_cents": actual, "expected_cents": expected})
        else:
            fee_checks["within_tolerance"] += 1

    capture_fee_actual = {}
    for pid, p in payments.items():
        group = fee_by_subject.get(("capture", pid), [])
        capture_fee_actual[pid] = sum(g["amount_cents"] for g in group) if group else None
        aud.check()
        if pid in captured_payments:
            sched = schedule.get(p["currency"])
            if sched is None:
                aud.add("missing-evidence", pid,
                        "no fee schedule for %s; capture fee of payment %s unverifiable"
                        % (p["currency"], pid),
                        amount_cents=p["captured_cents"], currency=p["currency"])
                fee_checks["eligible"] += 1  # unverifiable != accurate
                aud.skip()
            else:
                fee_expectation("capture", pid, expected_capture_fee(p["captured_cents"], sched),
                                p["currency"], "capture payment %s" % pid)
        elif group and capture_fee_actual[pid] != 0:
            aud.add("fee-on-failed-payment", pid,
                    "payment %s is %s (captured %d) but fee %d was charged"
                    % (pid, p["status"], p["captured_cents"], capture_fee_actual[pid]),
                    amount_cents=abs(capture_fee_actual[pid]), currency=p["currency"])
    # All-zero schedule + absent/zero fees proves nothing (embedded-policy
    # gaming): warn once per currency so it can never clean-PASS.
    zero_sched_currencies = {}
    for pid, p in captured_payments.items():
        sched = schedule.get(p["currency"])
        if sched and sched["capture_bps"] == 0 and sched["capture_fixed_cents"] == 0 \
                and sched["chargeback_fee_cents"] == 0 \
                and not capture_fee_actual.get(pid):
            zero_sched_currencies.setdefault(p["currency"], pid)
    for cur in sorted(zero_sched_currencies):
        aud.check()
        aud.add("missing-evidence", zero_sched_currencies[cur],
                "fee schedule for %s is all-zero and no capture fees were charged; fee correctness unproven (supply the real schedule via --policy)" % cur,
                currency=cur)
    # Refund fee expectations are allocated per payment in (created_at, id)
    # order with cumulative rounding, so the aggregate return can never
    # exceed the capture fee actually charged (full: first refund returns
    # the whole fee, later refunds return 0; proportional: cumulative
    # half-up pro-rata capped at the capture fee).
    refund_fee_expected = {}
    for pid, group in refunds_by_payment.items():
        pay = payments.get(pid)
        succ = sorted((r for r in group if r["status"] == "succeeded"),
                      key=lambda r: (t("refunds", r["id"], "created_at") or as_of, r["id"]))
        if not succ or pay is None:
            continue
        sched = schedule.get(pay["currency"])
        if sched is None or pay["captured_cents"] <= 0:
            continue
        base = capture_fee_actual.get(pid)
        if base is None:
            base = expected_capture_fee(pay["captured_cents"], sched)
        base = max(base, 0)
        mode = sched["refund_fee_return"]
        allocated = 0
        cumulative = 0
        for r in succ:
            cumulative += r["amount_cents"]
            if mode == "none":
                target = 0
            elif mode == "full":
                target = base
            else:
                target = min(base, half_up_div(base * cumulative, pay["captured_cents"]))
            refund_fee_expected[r["id"]] = -(target - allocated)
            allocated = target
        # Aggregate backstop: actual returns beyond the capture fee charged.
        actual_return = -sum(min(0, sum(g["amount_cents"] for g in
                                         fee_by_subject.get(("refund", r["id"]), [])))
                             for r in succ)
        aud.check()
        if actual_return > base + tol_fee:
            aud.add("fee-variance", pid,
                    "payment %s aggregate refund fee returns %d exceed capture fee charged %d %s"
                    % (pid, actual_return, base, pay["currency"]),
                    amount_cents=actual_return - base, currency=pay["currency"],
                    evidence={"actual_cents": -actual_return, "expected_cents": -base})
    for rid, r in refunds.items():
        group = fee_by_subject.get(("refund", rid), [])
        aud.check()
        if r["status"] != "succeeded":
            if group and sum(g["amount_cents"] for g in group) != 0:
                aud.add("fee-on-failed-payment", rid,
                        "refund %s is %s but fee %d was charged"
                        % (rid, r["status"], sum(g["amount_cents"] for g in group)),
                        amount_cents=abs(sum(g["amount_cents"] for g in group)), currency=r["currency"])
            continue
        sched = schedule.get(r["currency"])
        pay = payments.get(r["payment_id"])
        if sched is None or pay is None:
            if sched is None:
                aud.add("missing-evidence", rid,
                        "no fee schedule for %s; refund fee of %s unverifiable" % (r["currency"], rid),
                        amount_cents=r["amount_cents"], currency=r["currency"])
                fee_checks["eligible"] += 1  # unverifiable != accurate
            aud.skip()
            continue
        expected = refund_fee_expected.get(rid, 0)
        fee_expectation("refund", rid, expected, r["currency"], "refund %s" % rid)
    for cid, c in chargebacks.items():
        aud.check()
        sched = schedule.get(c["currency"])
        group = fee_by_subject.get(("chargeback", cid), [])
        actual = sum(g["amount_cents"] for g in group) if group else None
        fee_checks["eligible"] += 1
        if sched is None:
            aud.add("missing-evidence", cid,
                    "no fee schedule for %s; chargeback fee of %s unverifiable"
                    % (c["currency"], cid),
                    amount_cents=c["fee_cents"], currency=c["currency"])
            aud.skip()
            # records are still checked against fee_cents below, but the
            # expectation never counts as accurate without a schedule
            schedule_ok = False
        else:
            aud.check()
            schedule_ok = abs(c["fee_cents"] - sched["chargeback_fee_cents"]) <= tol_fee
            if not schedule_ok:
                aud.add("fee-variance", cid,
                        "chargeback %s fee_cents %d vs schedule %d %s"
                        % (cid, c["fee_cents"], sched["chargeback_fee_cents"], c["currency"]),
                        amount_cents=abs(c["fee_cents"] - sched["chargeback_fee_cents"]),
                        currency=c["currency"])
        aud.check()
        if c["status"] in ("open", "lost"):
            if actual is None:
                if c["fee_cents"] != 0:
                    aud.add("missing-fee", cid,
                            "no fee record for chargeback %s; fee_cents=%d" % (cid, c["fee_cents"]),
                            amount_cents=c["fee_cents"], currency=c["currency"])
                elif schedule_ok:
                    fee_checks["within_tolerance"] += 1
            elif abs(actual - c["fee_cents"]) > tol_fee:
                aud.add("fee-variance", cid,
                        "chargeback %s fee records sum %d vs fee_cents %d" % (cid, actual, c["fee_cents"]),
                        amount_cents=abs(actual - c["fee_cents"]), currency=c["currency"])
            elif schedule_ok:
                fee_checks["within_tolerance"] += 1
        else:
            # Won: fee_cents (charged) must match the schedule (above), and
            # the net fee records must follow chargeback_fee_return_on_won
            # (default "returned": net 0, no record counts as 0; "kept":
            # net == fee_cents).
            won_mode = (sched or {}).get("chargeback_fee_return_on_won", "returned")
            expected_net = c["fee_cents"] if won_mode == "kept" else 0
            net = actual if actual is not None else 0
            if abs(net - expected_net) > tol_fee:
                aud.add("fee-variance", cid,
                        "won chargeback %s net fee records %d; expected %d (%s on won)"
                        % (cid, net, expected_net, won_mode),
                        amount_cents=abs(net - expected_net), currency=c["currency"])
            elif schedule_ok:
                fee_checks["within_tolerance"] += 1

    # ---- payouts
    payout_lines = {}   # payout id -> [valid lines]
    line_ref_seen = {}  # (kind, ref_id) -> payout id
    line_ids = set()
    settled_refs = set()
    payout_metrics = {"eligible": 0, "tied": 0, "eligible_ids": [], "net_tied_ids": []}
    for poid, po in payouts.items():
        lines = []
        for line in po["lines"]:
            ok = _validate_entity(aud, "payout line", line, LINE_SPEC, times)
            if not isinstance(line, dict) or not isinstance(line.get("id"), str):
                aud.skip()
                continue
            aud.check()
            if line["id"] in line_ids:
                aud.add("duplicate-id", line["id"], "duplicate payout line id %s" % line["id"])
                continue
            line_ids.add(line["id"])
            if ok:
                lines.append(line)
            else:
                aud.skip()
        payout_lines[poid] = lines
        created = t("payouts", poid, "created_at")
        paid_at = t("payouts", poid, "paid_at")
        aud.check(4)
        if po["status"] == "paid" and po["paid_at"] is None:
            aud.add("payout-status-mismatch", poid, "payout %s paid but paid_at is null" % poid)
        if po["status"] in ("pending", "failed") and po["paid_at"] is not None:
            aud.add("payout-status-mismatch", poid,
                    "payout %s is %s but paid_at is set" % (poid, po["status"]))
        if created and paid_at and paid_at < created:
            aud.add("timeline-violation", poid, "payout %s paid before it was created" % poid)
        if po["net_cents"] < 0 and po["status"] == "paid":
            aud.add("negative-payout-paid", poid,
                    "payout %s net %d %s marked paid; negative balances carry forward"
                    % (poid, po["net_cents"], po["currency"]),
                    amount_cents=abs(po["net_cents"]), currency=po["currency"])
        elif po["net_cents"] < 0 and po["status"] == "pending":
            aud.add("negative-payout-carryforward", poid,
                    "payout %s net %d %s pending; confirm carryforward"
                    % (poid, po["net_cents"], po["currency"]),
                    amount_cents=abs(po["net_cents"]), currency=po["currency"])
        if po["status"] == "paid":
            aud.check()
            if po["bank_deposit_cents"] is None:
                aud.add("missing-evidence", poid,
                        "paid payout %s has no bank_deposit_cents to tie to the bank" % poid,
                        amount_cents=abs(po["net_cents"]), currency=po["currency"])
            elif po["bank_deposit_cents"] != po["net_cents"]:
                aud.add("bank-deposit-mismatch", poid,
                        "payout %s bank deposit %d != net %d %s"
                        % (poid, po["bank_deposit_cents"], po["net_cents"], po["currency"]),
                        amount_cents=abs(po["bank_deposit_cents"] - po["net_cents"]),
                        currency=po["currency"])
        elif po["bank_deposit_cents"] is not None and po["status"] in ("pending", "failed"):
            aud.add("payout-status-mismatch", poid,
                    "%s payout %s already has a bank deposit %d"
                    % (po["status"], poid, po["bank_deposit_cents"]),
                    amount_cents=po["bank_deposit_cents"], currency=po["currency"])
        aud.check()
        if po["status"] == "pending" and created and \
                as_of - created > timedelta(days=pol["settlement_lag_days"]):
            aud.add("stale-pending-payout", poid,
                    "payout %s pending %.1f days (settlement lag %d); not settled money"
                    % (poid, (as_of - created).total_seconds() / 86400.0,
                       pol["settlement_lag_days"]),
                    amount_cents=abs(po["net_cents"]), currency=po["currency"])

        line_sum = 0
        gross_non_adjustment = sum(abs(l["amount_cents"]) for l in lines
                                   if l["kind"] != "adjustment")
        # FAIL escalation is on the AGGREGATE unevidenced magnitude for
        # the payout (adjustment lines + carryforward, absolute values,
        # so splitting or opposing signs cannot evade it), never per line.
        unevidenced_total = sum(
            abs(l["amount_cents"]) for l in lines
            if l["kind"] == "adjustment" and l["amount_cents"] != 0
            and not _substantiated(l.get("reason"), l.get("evidence_ref")))
        carryforward_unsubstantiated = (
            po["carryforward_cents"] != 0
            and not _substantiated(po.get("carryforward_reason"),
                                   po.get("carryforward_evidence_ref")))
        if carryforward_unsubstantiated:
            unevidenced_total += abs(po["carryforward_cents"])
        unevidenced_oversized = unevidenced_total > gross_non_adjustment > 0
        unevidenced_evidence = {
            "unevidenced_total_cents": unevidenced_total,
            "gross_non_adjustment_cents": gross_non_adjustment}
        for line in lines:
            line_sum += line["amount_cents"]
            kind, ref_id, amount = line["kind"], line["ref_id"], line["amount_cents"]
            aud.check()
            if amount == 0:
                aud.add("invalid-value", line["id"], "payout line %s amount is zero" % line["id"])
            if kind == "adjustment":
                if ref_id is not None:
                    aud.add("invalid-value", line["id"],
                            "adjustment line %s must have ref_id null" % line["id"])
                aud.check()
                if amount != 0 and not _substantiated(line.get("reason"),
                                                      line.get("evidence_ref")):
                    aud.add("payout-adjustment-unsubstantiated", line["id"],
                            "adjustment line %s amount %d %s lacks substantive reason+evidence_ref%s"
                            % (line["id"], amount, po["currency"],
                               " and aggregate unevidenced adjustments/carryforward %d exceeds gross non-adjustment lines %d"
                               % (unevidenced_total, gross_non_adjustment)
                               if unevidenced_oversized else ""),
                            severity="fail" if unevidenced_oversized else "warn",
                            amount_cents=abs(amount), currency=po["currency"],
                            evidence=dict(unevidenced_evidence))
                continue
            if ref_id is None:
                aud.add("missing-field", line["id"],
                        "payout line %s kind %s requires ref_id" % (line["id"], kind),
                        evidence={"field": "ref_id"})
                continue
            target_kind = {"capture": "payments", "refund": "refunds",
                           "chargeback": "chargebacks", "fee": "fees"}[kind]
            target = ref(target_kind, ref_id, "payout line", line["id"])
            aud.check()
            key = (kind, ref_id)
            # Only a PAID payout settles money. Failed payouts settle
            # nothing and do not double-count (a retry may re-list the
            # same entity); pending payouts reserve but do not settle.
            if po["status"] != "failed":
                if key in line_ref_seen:
                    aud.add("payout-double-count", ref_id,
                            "%s %s appears in payout lines of %s and %s"
                            % (kind, ref_id, line_ref_seen[key], poid),
                            amount_cents=abs(amount), currency=po["currency"],
                            evidence={"payout_ids": sorted({line_ref_seen[key], poid})})
                else:
                    line_ref_seen[key] = poid
            if po["status"] == "paid":
                settled_refs.add(key)
            if not isinstance(target, dict):
                aud.skip()
                continue
            currency_check(po["currency"], target["currency"],
                           "payout %s vs %s %s" % (poid, kind, ref_id), line["id"], abs(amount))
            expected, event, eligible = None, None, True
            if kind == "capture":
                expected = target["captured_cents"]
                event = t("payments", ref_id, "captured_at")
                eligible = ref_id in captured_payments
            elif kind == "refund":
                expected = -target["amount_cents"]
                event = t("refunds", ref_id, "completed_at")
                eligible = target["status"] == "succeeded"
            elif kind == "chargeback":
                expected = -target["amount_cents"]
                event = t("chargebacks", ref_id, "opened_at")
                eligible = target["status"] in ("open", "lost")
            else:
                expected = -target["amount_cents"]
                event = t("fees", ref_id, "charged_at")
            aud.check(3)
            if not eligible:
                aud.add("payout-line-ineligible", line["id"],
                        "payout line %s references %s %s in a non-payable state"
                        % (line["id"], kind, ref_id),
                        amount_cents=abs(amount), currency=po["currency"])
            if amount != expected:
                aud.add("payout-line-amount-mismatch", line["id"],
                        "payout line %s amount %d != expected %d for %s %s"
                        % (line["id"], amount, expected, kind, ref_id),
                        amount_cents=abs(amount - expected), currency=po["currency"],
                        evidence={"actual_cents": amount, "expected_cents": expected})
            if created and event and created < event:
                aud.add("payout-before-line-event", line["id"],
                        "payout %s created before %s %s event" % (poid, kind, ref_id))
        aud.check()
        if carryforward_unsubstantiated:
            aud.add("payout-adjustment-unsubstantiated", poid,
                    "payout %s carryforward %d %s lacks substantive carryforward_reason+carryforward_evidence_ref%s"
                    % (poid, po["carryforward_cents"], po["currency"],
                       " and aggregate unevidenced adjustments/carryforward %d exceeds gross non-adjustment lines %d"
                       % (unevidenced_total, gross_non_adjustment)
                       if unevidenced_oversized else ""),
                    severity="fail" if unevidenced_oversized else "warn",
                    amount_cents=abs(po["carryforward_cents"]), currency=po["currency"],
                    evidence=dict(unevidenced_evidence))
        payout_metrics["eligible"] += 1
        payout_metrics["eligible_ids"].append(poid)
        aud.check()
        if line_sum + po["carryforward_cents"] != po["net_cents"]:
            aud.add("payout-net-mismatch", poid,
                    "payout %s lines sum %d + carryforward %d != net %d %s"
                    % (poid, line_sum, po["carryforward_cents"], po["net_cents"], po["currency"]),
                    amount_cents=abs(line_sum + po["carryforward_cents"] - po["net_cents"]),
                    currency=po["currency"],
                    evidence={"lines_sum_cents": line_sum,
                              "carryforward_cents": po["carryforward_cents"],
                              "net_cents": po["net_cents"]})
        else:
            payout_metrics["tied"] += 1
            payout_metrics["net_tied_ids"].append(poid)

    # settled-but-not-in-payout, past settlement lag
    lag = timedelta(days=pol["settlement_lag_days"])
    for pid, p in captured_payments.items():
        aud.check()
        cap_at = t("payments", pid, "captured_at")
        if ("capture", pid) not in settled_refs and cap_at and cap_at + lag < as_of:
            aud.add("missing-from-payout", pid,
                    "payment %s captured %s, absent from every paid payout past %d-day lag"
                    % (pid, p["captured_at"], pol["settlement_lag_days"]),
                    amount_cents=p["captured_cents"], currency=p["currency"])
    for rid, r in refunds.items():
        if r["status"] != "succeeded":
            continue
        aud.check()
        done = t("refunds", rid, "completed_at")
        if ("refund", rid) not in settled_refs and done and done + lag < as_of:
            aud.add("payout-line-missing", rid,
                    "succeeded refund %s absent from every paid payout past lag" % rid,
                    amount_cents=r["amount_cents"], currency=r["currency"])
    for cid, c in chargebacks.items():
        if c["status"] not in ("open", "lost"):
            continue
        aud.check()
        opened = t("chargebacks", cid, "opened_at")
        if ("chargeback", cid) not in settled_refs and opened and opened + lag < as_of:
            aud.add("payout-line-missing", cid,
                    "chargeback %s absent from every paid payout past lag" % cid,
                    amount_cents=c["amount_cents"], currency=c["currency"])
    for fid, f in fees.items():
        aud.check()
        charged = t("fees", fid, "charged_at")
        if ("fee", fid) not in settled_refs and charged and charged + lag < as_of:
            aud.add("payout-line-missing", fid,
                    "fee %s absent from every paid payout past lag" % fid,
                    amount_cents=abs(f["amount_cents"]), currency=f["currency"])

    # Honest tied counts: an order/payout with a fail finding on it is not
    # tied, even if the narrow arithmetic happened to match.
    fail_entities = {f["entity_id"] for f in aud.findings if f["severity"] == "fail"}
    order_metrics["tied"] = sum(1 for oid in order_metrics["eligible_ids"]
                                if oid not in fail_entities)
    payout_metrics["tied"] = sum(1 for poid in payout_metrics["net_tied_ids"]
                                 if poid not in fail_entities)
    metrics = _metrics(orders, payments, captured_payments, refunds, chargebacks,
                       order_metrics, fee_checks, payout_metrics)
    return {
        "auditor": aud, "policy": pol, "environment": environment,
        "generated_at": generated_at, "counts": raw_counts,
        "valid_counts": {k: len(v) for k, v in valid.items()},
        "metrics": metrics,
    }


def _duplicate_keys(aud, entities, field, rule, label):
    seen = {}
    for eid, e in entities.items():
        val = e.get(field)
        if not val:
            continue
        aud.check()
        if val in seen:
            aud.add(rule, eid, "%s %s and %s share %s %s" % (label, seen[val], eid, field, val),
                    evidence={"other_id": seen[val]})
        else:
            seen[val] = eid


def _rate(name, numerator, denominator, note):
    return {"name": name, "numerator": numerator, "denominator": denominator,
            "value": (round(numerator / denominator, 6) if denominator else None),
            "note": note if denominator else "n/a (zero denominator)"}


def _metrics(orders, payments, captured_payments, refunds, chargebacks,
             order_metrics, fee_checks, payout_metrics):
    succ_refunds = sum(1 for r in refunds.values() if r["status"] == "succeeded")
    by_currency = {}
    for p in captured_payments.values():
        by_currency.setdefault(p["currency"], {"captured_cents": 0, "refunded_cents": 0,
                                               "chargeback_cents": 0, "open_dispute_cents": 0})
        by_currency[p["currency"]]["captured_cents"] += p["captured_cents"]
    for r in refunds.values():
        if r["status"] == "succeeded":
            by_currency.setdefault(r["currency"], {"captured_cents": 0, "refunded_cents": 0,
                                                   "chargeback_cents": 0, "open_dispute_cents": 0})
            by_currency[r["currency"]]["refunded_cents"] += r["amount_cents"]
    for c in chargebacks.values():
        by_currency.setdefault(c["currency"], {"captured_cents": 0, "refunded_cents": 0,
                                               "chargeback_cents": 0, "open_dispute_cents": 0})
        if c["status"] in ("open", "lost"):
            by_currency[c["currency"]]["chargeback_cents"] += c["amount_cents"]
        if c["status"] == "open":
            by_currency[c["currency"]]["open_dispute_cents"] += c["amount_cents"]
    rates = [
        _rate("reconciliation_rate", order_metrics["tied"], order_metrics["eligible"],
              "eligible orders with no fail finding on the order"),
        _rate("capture_match_rate", len(captured_payments),
              sum(1 for p in payments.values() if p["status"] in ("captured", "partially_captured")),
              "captured payments with captured_cents > 0"),
        _rate("refund_rate", succ_refunds, len(captured_payments),
              "succeeded refunds per captured payment (count; can exceed 1 when a payment is refunded in parts)"),
        _rate("dispute_rate", len(chargebacks), len(captured_payments),
              "chargebacks per captured payment (count; can exceed 1)"),
        _rate("fee_accuracy", fee_checks["within_tolerance"], fee_checks["eligible"],
              "fee expectations within tolerance (missing-schedule expectations count in the denominator, never as accurate)"),
        _rate("payout_tie_out_rate", payout_metrics["tied"], payout_metrics["eligible"],
              "payouts whose net ties to lines + carryforward with no fail finding on the payout"),
    ]
    return {"rates": rates, "by_currency": by_currency}


# ------------------------------------------------------------------ waivers
def _normalize_identity(value):
    text = unicodedata.normalize("NFKC", value)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return text.strip().casefold()


def apply_waivers(aud, waivers, pol, as_of):
    """Waivers live in policy. Malformed waivers are findings, never applied.
    A waived finding can never yield a clean PASS."""
    for w in waivers:
        aud.check()
        if not isinstance(w, dict) or set(w) != {"rule", "entity_id", "requested_by",
                                                 "approved_by", "reason", "expires_at"}:
            aud.add("waiver-invalid", None,
                    "waiver must have exactly rule/entity_id/requested_by/approved_by/reason/expires_at")
            continue
        rule, entity_id = w["rule"], w["entity_id"]
        problems = []
        if not isinstance(rule, str) or rule not in RULES:
            problems.append("unknown rule")
        elif not RULES[rule][1]:
            problems.append("rule %s is unwaivable (integrity)" % rule)
        if entity_id is not None and not isinstance(entity_id, str):
            problems.append("entity_id must be a string or null")
        elif isinstance(rule, str) and rule in GLOBAL_RULES and entity_id is not None:
            problems.append("global rule %s requires entity_id null" % rule)
        elif isinstance(rule, str) and rule in RULES and rule not in GLOBAL_RULES and not entity_id:
            problems.append("rule %s requires a specific entity_id (no blanket waivers)" % rule)
        for person in ("requested_by", "approved_by"):
            if not isinstance(w[person], str) or not w[person].strip() or len(w[person]) > MAX_STRING:
                problems.append("%s must be a non-empty string" % person)
        if (isinstance(w.get("requested_by"), str) and isinstance(w.get("approved_by"), str)
                and _normalize_identity(w["requested_by"]) == _normalize_identity(w["approved_by"])):
            problems.append("approver must differ from requester")
        if not isinstance(w["reason"], str) or len(w["reason"].strip()) < 10 or len(w["reason"]) > 1000:
            problems.append("reason must be at least 10 characters")
        expires = parse_time(w["expires_at"])
        if expires is None:
            problems.append("expires_at must be ISO-8601 with UTC offset")
        elif expires > as_of + timedelta(days=pol["max_waiver_days"]):
            problems.append("expiry beyond max_waiver_days=%d" % pol["max_waiver_days"])
        if problems:
            aud.add("waiver-invalid", entity_id if isinstance(entity_id, str) else None,
                    "invalid waiver%s: %s"
                    % ((" for rule %s" % rule) if isinstance(rule, str) and rule in RULES else "", "; ".join(problems)),
                    evidence={"waiver_rule": rule if isinstance(rule, str) else None,
                              "requested_by": w.get("requested_by") if isinstance(w.get("requested_by"), str) else None,
                              "approved_by": w.get("approved_by") if isinstance(w.get("approved_by"), str) else None,
                              "reason": w.get("reason") if isinstance(w.get("reason"), str) else None})
            continue
        if expires <= as_of:
            aud.add("waiver-expired", entity_id,
                    "waiver for %s on %s expired %s; finding stands" % (rule, entity_id, w["expires_at"]),
                    evidence={"waiver_rule": rule,
                              "requested_by": w["requested_by"], "approved_by": w["approved_by"],
                              "reason": w["reason"]})
            continue
        matched = [f for f in aud.findings
                   if f["rule"] == rule and f["entity_id"] == entity_id and not f["waived"]]
        if not matched:
            aud.add("waiver-unused", entity_id,
                    "waiver for %s on %s matches no finding" % (rule, entity_id),
                    evidence={"waiver_rule": rule,
                              "requested_by": w["requested_by"], "approved_by": w["approved_by"],
                              "reason": w["reason"]})
            continue
        for f in matched:
            f["waived"] = True
            f["waiver"] = {"requested_by": w["requested_by"], "approved_by": w["approved_by"],
                           "reason": w["reason"], "expires_at": w["expires_at"]}


# -------------------------------------------------------------- fingerprint
def _canonical(node):
    if isinstance(node, dict):
        return {k: _canonical(node[k]) for k in sorted(node)}
    if isinstance(node, list):
        items = [_canonical(v) for v in node]
        return sorted(items, key=lambda v: json.dumps(v, sort_keys=True, ensure_ascii=False))
    return node


def fingerprint(export, raw_policy, effective):
    body = copy.deepcopy(export)
    if isinstance(body, dict):
        body.pop("generated_at", None)  # re-export of same data = same fingerprint
    payload = {"export": _canonical(body), "raw_policy": _canonical(raw_policy),
               "effective_policy": _canonical(effective)}
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ masking
SAFE_KEYS = {"verdict", "rule", "severity", "waivable", "waived", "currency",
             "category", "status", "environment", "name", "kind", "subject_kind",
             "referenced_kind", "field", "key", "version", "generated_at", "as_of",
             "policy_source"}
# Keys this tool itself generates: never renamed, even if an entity id or
# customer ref happens to equal one (e.g. customer_ref="findings").
STRUCTURAL_KEYS = SAFE_KEYS | {
    "tool", "counts", "valid_counts", "checks_run", "checks_skipped_missing_data",
    "findings_total", "failures", "warnings", "money_at_risk_by_currency",
    "metrics", "effective_policy", "findings", "remediation_plan", "fingerprint",
    "entity_id", "message", "amount_cents", "evidence", "remediation", "waiver",
    "requested_by", "approved_by", "reason", "expires_at", "action", "rates",
    "by_currency", "numerator", "denominator", "value", "note", "captured_cents",
    "refunded_cents", "chargeback_cents", "open_dispute_cents", "fee_schedule",
    "fee_tolerance_cents", "order_tolerance_cents", "settlement_lag_days",
    "auth_stale_days", "max_export_age_hours", "max_waiver_days",
    "allow_partial_captures", "expected_environment", "capture_bps",
    "capture_fixed_cents", "refund_fee_return", "chargeback_fee_cents",
    "referenced_id", "payment_ids", "refund_ids", "payout_ids", "other_id",
    "waiver_rule", "requested", "hard_floor", "actual_cents", "expected_cents",
    "succeeded_cents", "pending_cents", "total_cents", "lines_sum_cents",
    "carryforward_cents", "net_cents", "succeeded_refunds_cents", "recovery_cents",
    "total_upper_bound_cents", "unreconciled", "over_captured", "refund_excess",
    "fee_variance", "missing_from_payout", "open_dispute_exposure",
    "double_recovery", "duplicate_capture", "policy_source",
    "chargeback_fee_return_on_won", "captured_cents_list",
    "unevidenced_total_cents", "gross_non_adjustment_cents",
} | set(ENTITY_SPECS)


def _sensitive_strings(export, raw_policy):
    sensitive = set()
    if isinstance(export, dict):
        for kind in ENTITY_SPECS:
            for obj in export.get(kind) or []:
                if not isinstance(obj, dict):
                    continue
                for field in ("id", "order_id", "payment_id", "subject_id", "customer_ref",
                              "processor_txn_id", "processor_dispute_id", "idempotency_key"):
                    if isinstance(obj.get(field), str) and obj[field]:
                        sensitive.add(obj[field])
                for field in ("carryforward_reason", "carryforward_evidence_ref"):
                    if isinstance(obj.get(field), str) and obj[field]:
                        sensitive.add(obj[field])
                for line in obj.get("lines") or []:
                    if isinstance(line, dict):
                        for field in ("id", "ref_id", "reason", "evidence_ref"):
                            if isinstance(line.get(field), str) and line[field]:
                                sensitive.add(line[field])
    waivers = (raw_policy or {}).get("waivers") or []
    for w in waivers:
        if isinstance(w, dict):
            for field in ("entity_id", "requested_by", "approved_by", "reason"):
                if isinstance(w.get(field), str) and w[field]:
                    sensitive.add(w[field])
            if isinstance(w.get("rule"), str) and w["rule"] not in RULES:
                sensitive.add(w["rule"])  # unknown waiver-rule names are redacted
    return sensitive


def mask_report(report, export, raw_policy):
    """Structural masking: walk the report, never naive whole-text replace,
    so an id like 'PASS' or 'findings' cannot corrupt verdicts/keys."""
    sensitive = _sensitive_strings(export, raw_policy)
    # unknown-field names appearing in findings are sensitive too
    for f in report.get("findings", []):
        if f["rule"] == "unknown-field" and isinstance(f.get("evidence", {}).get("field"), str):
            sensitive.add(f["evidence"]["field"])
    pseudonyms = {}

    def pseudo(value):
        if value not in pseudonyms:
            pseudonyms[value] = "masked-%03d" % (len(pseudonyms) + 1)
        return pseudonyms[value]

    # Aho-Corasick scrub: O(total token length + text length + matches),
    # replacing the old per-token scan that was quadratic at fleet scale.
    # Each state remembers only the longest pattern ending there, so match
    # count stays <= text length even with nested tokens.
    transitions = [{}]
    fail_link = [0]
    longest_out = [None]
    for token in sensitive:
        state = 0
        for ch in token:
            nxt = transitions[state].get(ch)
            if nxt is None:
                nxt = len(transitions)
                transitions[state][ch] = nxt
                transitions.append({})
                fail_link.append(0)
                longest_out.append(None)
            state = nxt
        if longest_out[state] is None or len(token) > len(longest_out[state]):
            longest_out[state] = token
    from collections import deque
    queue = deque()
    for ch, state in transitions[0].items():
        fail_link[state] = 0
        queue.append(state)
    while queue:
        state = queue.popleft()
        if longest_out[state] is None:
            longest_out[state] = longest_out[fail_link[state]]
        for ch, nxt in transitions[state].items():
            f = fail_link[state]
            while f and ch not in transitions[f]:
                f = fail_link[f]
            fail_link[nxt] = transitions[f].get(ch, 0)
            queue.append(nxt)

    def scrub(text):
        if not sensitive or not text:
            return text
        matches = []  # (start, end, token), at most one per end position
        state = 0
        for i, ch in enumerate(text):
            while state and ch not in transitions[state]:
                state = fail_link[state]
            state = transitions[state].get(ch, 0)
            token = longest_out[state]
            if token is not None:
                matches.append((i - len(token) + 1, i + 1, token))
        # Very short tokens (< 3 chars, e.g. id "a" or "in") are scrubbed
        # from free text only as standalone words: substring-scrubbing
        # them would garble ordinary words ("captured", "missing").
        # Standalone occurrences are still pseudonymized, and exact
        # structured field values are masked in walk() regardless.
        def standalone(start, end):
            before_ok = start == 0 or not (text[start - 1].isalnum()
                                           or text[start - 1] == "_")
            after_ok = end == len(text) or not (text[end].isalnum()
                                                or text[end] == "_")
            return before_ok and after_ok
        matches = [m for m in matches
                   if len(m[2]) >= 3 or standalone(m[0], m[1])]
        if not matches:
            return text
        # leftmost-longest non-overlapping selection
        matches.sort(key=lambda m: (m[0], -(m[1] - m[0])))
        parts = []
        pos = 0
        for start, end, token in matches:
            if start < pos:
                continue
            parts.append(text[pos:start])
            parts.append(pseudo(token))
            pos = end
        parts.append(text[pos:])
        return "".join(parts)

    def walk(node, key=None):
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                new_key = k if (k in STRUCTURAL_KEYS or CURRENCY_RE.match(k)) \
                    else (pseudo(k) if k in sensitive else k)
                if k == "fingerprint":
                    out[new_key] = "masked"
                elif k in ("reason",) and isinstance(v, str):
                    out[new_key] = "masked"
                elif k == "field" and isinstance(v, str) and v in sensitive:
                    out[new_key] = "masked"
                else:
                    out[new_key] = walk(v, k)
            return out
        if isinstance(node, list):
            return [walk(v, key) for v in node]
        if isinstance(node, str):
            if key in SAFE_KEYS:
                return node
            if node in sensitive:
                return pseudo(node)
            return scrub(node)
        return node

    return walk(copy.deepcopy(report))


# ------------------------------------------------------------------- report
def build_report(export, raw_policy, as_of, policy_source="caller-supplied"):
    result = audit(export, raw_policy, as_of)
    aud = result["auditor"]
    apply_waivers(aud, result["policy"].get("waivers") or [], result["policy"], as_of)
    findings = sorted(aud.findings,
                      key=lambda f: (0 if f["severity"] == "fail" else 1, f["waived"],
                                     -(f["amount_cents"] or 0), f["rule"], f["entity_id"] or ""))
    unwaived_fails = [f for f in findings if f["severity"] == "fail" and not f["waived"]]
    unwaived_warns = [f for f in findings if f["severity"] == "warn" and not f["waived"]]
    waived = [f for f in findings if f["waived"]]
    if unwaived_fails:
        verdict = "FAIL"
    elif unwaived_warns:
        verdict = "PASS_WITH_WARNINGS"
    elif waived:
        verdict = "PASS_WITH_WAIVERS"
    else:
        verdict = "PASS"
    at_risk = {}
    for f in findings:
        if f["waived"] or not f["category"] or not f["currency"] or f["amount_cents"] is None:
            continue
        bucket = at_risk.setdefault(f["currency"], {})
        bucket[f["category"]] = bucket.get(f["category"], 0) + abs(f["amount_cents"])
    for cur, bucket in at_risk.items():
        bucket["total_upper_bound_cents"] = sum(bucket.values())
    plan = []
    for f in findings:
        if f["waived"]:
            continue
        plan.append({"rule": f["rule"], "severity": f["severity"], "entity_id": f["entity_id"],
                     "amount_cents": f["amount_cents"], "currency": f["currency"],
                     "action": f["remediation"], "message": f["message"]})
    report = {
        "tool": "payment-reconciliation-guard", "version": VERSION,
        "verdict": verdict, "policy_source": policy_source,
        "as_of": as_of.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "environment": result["environment"],
        "counts": result["counts"], "valid_counts": result["valid_counts"],
        "checks_run": aud.checks_run,
        "checks_skipped_missing_data": aud.checks_skipped,
        "findings_total": len(findings),
        "failures": len(unwaived_fails), "warnings": len(unwaived_warns),
        "waived": len(waived),
        "money_at_risk_by_currency": at_risk,
        "metrics": result["metrics"],
        "effective_policy": {k: v for k, v in result["policy"].items() if k != "waivers"},
        "findings": findings,
        "remediation_plan": plan,
        "fingerprint": fingerprint(export, raw_policy, result["policy"]),
    }
    return report


def exit_code_for(verdict):
    return 0 if verdict == "PASS" else 1


def _md_escape(text):
    return str(text).replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def render_markdown(report, summary_only=False, plan_only=False):
    lines = ["# Payment Reconciliation Guard — %s" % report["verdict"], "",
             "- as-of: %s · environment: %s · policy source: %s · fingerprint: %s"
             % (report["as_of"], report["environment"],
                report.get("policy_source", "caller-supplied"), report["fingerprint"]),
             "- checks run: %d · skipped (missing data): %d"
             % (report["checks_run"], report["checks_skipped_missing_data"]),
             "- failures: %d · warnings: %d · waived: %d"
             % (report["failures"], report["warnings"], report["waived"]), ""]
    if report["money_at_risk_by_currency"]:
        lines += ["## Money at risk (integer cents, per currency, never summed across)", ""]
        for cur in sorted(report["money_at_risk_by_currency"]):
            parts = ", ".join("%s=%d" % (k, v) for k, v in
                              sorted(report["money_at_risk_by_currency"][cur].items()))
            lines.append("- %s: %s" % (cur, parts))
        lines.append("")
    lines += ["## Metrics (honest denominators)", ""]
    for rate in report["metrics"]["rates"]:
        value = "n/a" if rate["value"] is None else "%.4f" % rate["value"]
        lines.append("- %s: %d/%d = %s (%s)"
                     % (rate["name"], rate["numerator"], rate["denominator"], value, rate["note"]))
    lines.append("")
    if not summary_only:
        lines += ["## Findings", "",
                  "| severity | rule | entity | amount_cents | currency | waived | message |",
                  "|---|---|---|---|---|---|---|"]
        for f in report["findings"]:
            lines.append("| %s | %s | %s | %s | %s | %s | %s |" % (
                f["severity"], f["rule"], _md_escape(f["entity_id"] or "-"),
                f["amount_cents"] if f["amount_cents"] is not None else "-",
                f["currency"] or "-", "yes" if f["waived"] else "no",
                _md_escape(f["message"])))
        lines.append("")
    if not summary_only or plan_only:
        lines += ["## Remediation plan (money at risk first)", ""]
        if not report["remediation_plan"]:
            lines.append("- Nothing to remediate.")
        for i, step in enumerate(report["remediation_plan"], 1):
            lines.append("%d. [%s] %s %s — %s" % (
                i, step["severity"], step["rule"], _md_escape(step["entity_id"] or "-"),
                _md_escape(step["action"])))
        lines.append("")
    return "\n".join(lines)


# ----------------------------------------------------------------- template
def template_policy():
    return {
        "fee_schedule": {
            "USD": {"capture_bps": 290, "capture_fixed_cents": 30,
                    "refund_fee_return": "proportional", "chargeback_fee_cents": 1500,
                    "chargeback_fee_return_on_won": "returned"},
            "EUR": {"capture_bps": 150, "capture_fixed_cents": 25,
                    "refund_fee_return": "proportional", "chargeback_fee_cents": 1200,
                    "chargeback_fee_return_on_won": "returned"},
        },
        "fee_tolerance_cents": 1, "order_tolerance_cents": 0,
        "settlement_lag_days": 7, "auth_stale_days": 7,
        "max_export_age_hours": 48, "max_waiver_days": 90,
        "allow_partial_captures": False, "expected_environment": "prod",
        "waivers": [],
    }


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def template_export(as_of):
    d = timedelta(days=1)
    return {
        "schema_version": 1, "generated_at": _iso(as_of), "environment": "prod",
        "policy": template_policy(),
        "orders": [
            {"id": "ord-1001", "total_cents": 10000, "currency": "USD", "status": "paid",
             "created_at": _iso(as_of - 6 * d), "customer_ref": "cust-1"},
            {"id": "ord-1002", "total_cents": 5000, "currency": "USD",
             "status": "partially_refunded", "created_at": _iso(as_of - 6 * d),
             "customer_ref": "cust-2"},
            {"id": "ord-2001", "total_cents": 2000, "currency": "EUR", "status": "fulfilled",
             "created_at": _iso(as_of - 6 * d), "customer_ref": None},
        ],
        "payments": [
            {"id": "pay-1001", "order_id": "ord-1001", "processor_txn_id": "txn-1001",
             "idempotency_key": "idem-1001", "currency": "USD", "authorized_cents": 10000,
             "captured_cents": 10000, "status": "captured",
             "authorized_at": _iso(as_of - 6 * d), "captured_at": _iso(as_of - 6 * d)},
            {"id": "pay-1002", "order_id": "ord-1002", "processor_txn_id": "txn-1002",
             "idempotency_key": "idem-1002", "currency": "USD", "authorized_cents": 5000,
             "captured_cents": 5000, "status": "captured",
             "authorized_at": _iso(as_of - 6 * d), "captured_at": _iso(as_of - 6 * d)},
            {"id": "pay-2001", "order_id": "ord-2001", "processor_txn_id": "txn-2001",
             "idempotency_key": None, "currency": "EUR", "authorized_cents": 2000,
             "captured_cents": 2000, "status": "captured",
             "authorized_at": _iso(as_of - 6 * d), "captured_at": _iso(as_of - 6 * d)},
        ],
        "refunds": [
            {"id": "ref-1002", "payment_id": "pay-1002", "processor_txn_id": "rtxn-1002",
             "idempotency_key": "ridem-1002", "amount_cents": 1000, "currency": "USD",
             "status": "succeeded", "created_at": _iso(as_of - 4 * d),
             "completed_at": _iso(as_of - 4 * d)},
        ],
        "chargebacks": [],
        "fees": [
            {"id": "fee-1001", "subject_kind": "capture", "subject_id": "pay-1001",
             "processor_txn_id": None, "amount_cents": 320, "currency": "USD",
             "charged_at": _iso(as_of - 6 * d)},
            {"id": "fee-1002", "subject_kind": "capture", "subject_id": "pay-1002",
             "processor_txn_id": None, "amount_cents": 175, "currency": "USD",
             "charged_at": _iso(as_of - 6 * d)},
            {"id": "fee-1003", "subject_kind": "refund", "subject_id": "ref-1002",
             "processor_txn_id": None, "amount_cents": -35, "currency": "USD",
             "charged_at": _iso(as_of - 4 * d)},
            {"id": "fee-2001", "subject_kind": "capture", "subject_id": "pay-2001",
             "processor_txn_id": None, "amount_cents": 55, "currency": "EUR",
             "charged_at": _iso(as_of - 6 * d)},
        ],
        "payouts": [
            {"id": "po-usd-1", "currency": "USD", "status": "paid",
             "created_at": _iso(as_of - 1 * d), "paid_at": _iso(as_of - timedelta(hours=12)),
             "net_cents": 13540, "carryforward_cents": 0, "bank_deposit_cents": 13540,
             "carryforward_reason": None, "carryforward_evidence_ref": None,
             "lines": [
                 {"id": "line-1", "kind": "capture", "ref_id": "pay-1001", "amount_cents": 10000},
                 {"id": "line-2", "kind": "capture", "ref_id": "pay-1002", "amount_cents": 5000},
                 {"id": "line-3", "kind": "refund", "ref_id": "ref-1002", "amount_cents": -1000},
                 {"id": "line-4", "kind": "fee", "ref_id": "fee-1001", "amount_cents": -320},
                 {"id": "line-5", "kind": "fee", "ref_id": "fee-1002", "amount_cents": -175},
                 {"id": "line-6", "kind": "fee", "ref_id": "fee-1003", "amount_cents": 35},
             ]},
            {"id": "po-eur-1", "currency": "EUR", "status": "paid",
             "created_at": _iso(as_of - 1 * d), "paid_at": _iso(as_of - timedelta(hours=12)),
             "net_cents": 1945, "carryforward_cents": 0, "bank_deposit_cents": 1945,
             "carryforward_reason": None, "carryforward_evidence_ref": None,
             "lines": [
                 {"id": "line-7", "kind": "capture", "ref_id": "pay-2001", "amount_cents": 2000},
                 {"id": "line-8", "kind": "fee", "ref_id": "fee-2001", "amount_cents": -55},
             ]},
        ],
    }


# ---------------------------------------------------------------------- CLI
class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise InputError("usage error: %s" % message)


def build_parser():
    parser = _Parser(prog="payment_reconciliation_guard",
                     description="Offline payment reconciliation gate (integer cents).")
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command")

    def common(p):
        p.add_argument("export", help="normalized export JSON")
        p.add_argument("--policy", help="policy JSON (overrides embedded policy fields)")
        p.add_argument("--format", choices=("json", "md"), default="json")
        p.add_argument("--masked", action="store_true",
                       help="structurally mask ids/customer refs/processor ids")
        p.add_argument("--as-of", "--now", dest="as_of",
                       help="ISO-8601 'now' override (deterministic CI/tests)")

    common(sub.add_parser("check", help="audit an export; exit 0 PASS, 1 findings, 2 input error"))
    common(sub.add_parser("summary", help="verdict + metrics + money at risk only"))
    common(sub.add_parser("report", help="alias of summary"))
    common(sub.add_parser("plan", help="prioritized remediation plan"))
    fp = sub.add_parser("fingerprint", help="print canonical fingerprint; exit 0, 2 on input error")
    fp.add_argument("export")
    fp.add_argument("--policy")
    fp.add_argument("--as-of", "--now", dest="as_of")
    tpl = sub.add_parser("template", help="print a healthy example export (passes check)")
    tpl.add_argument("--policy", action="store_true", help="print the template policy instead")
    tpl.add_argument("--as-of", "--now", dest="as_of")
    exp = sub.add_parser("explain", help="explain one rule id (or list all with no id)")
    exp.add_argument("rule", nargs="?")
    return parser


def _resolve_as_of(value):
    if value is None:
        return datetime.now(timezone.utc)
    dt = parse_time(value)
    if dt is None or not (2000 <= dt.year <= 2100):
        raise InputError("--as-of must be ISO-8601 with time and UTC offset, year 2000-2100")
    return dt


def _load_export_and_policy(args):
    export = load_json_file(args.export, "export")
    if not isinstance(export, dict):
        raise InputError("export must be a JSON object")
    raw_policy = {}
    sources = []
    if "policy" in export:
        # present-but-null embedded policy is an input error, not "no policy"
        raw_policy.update(validate_policy(export["policy"], "embedded policy"))
        sources.append("embedded")
    if getattr(args, "policy", None):
        raw_policy.update(validate_policy(load_json_file(args.policy, "policy"), "policy"))
        sources.append("file")
    return export, raw_policy, "+".join(sources) if sources else "defaults"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    masked = "--masked" in argv
    try:
        args = build_parser().parse_args(argv)
        if not args.command:
            raise InputError("a subcommand is required: check|summary|report|plan|template|fingerprint|explain")
        if args.command == "explain":
            if args.rule is None:
                for rule in sorted(RULES):
                    sev, waivable, _cat, summary, _fix = RULES[rule]
                    print("%s [%s%s] %s" % (rule, sev, "" if waivable else ", unwaivable", summary))
                return 0
            if args.rule not in RULES:
                raise InputError("unknown rule id: %s" % args.rule)
            sev, waivable, cat, summary, fix = RULES[args.rule]
            print("%s\nseverity: %s\nwaivable: %s\nmoney-at-risk category: %s\n%s\nFix: %s"
                  % (args.rule, sev, waivable, cat, summary, fix))
            return 0
        if args.command == "template":
            as_of = _resolve_as_of(args.as_of)
            data = template_policy() if args.policy else template_export(as_of)
            print(json.dumps(data, indent=2, ensure_ascii=False))
            return 0
        as_of = _resolve_as_of(args.as_of)
        export, raw_policy, policy_source = _load_export_and_policy(args)
        report = build_report(export, raw_policy, as_of, policy_source)
        if args.command == "fingerprint":
            print(report["fingerprint"])
            return 0
        if masked:
            report = mask_report(report, export, raw_policy)
        if args.format == "md":
            print(render_markdown(report,
                                  summary_only=args.command in ("summary", "report"),
                                  plan_only=args.command == "plan"))
        else:
            if args.command in ("summary", "report"):
                report = {k: report[k] for k in
                          ("tool", "version", "verdict", "policy_source", "as_of", "environment", "counts",
                           "valid_counts", "checks_run", "checks_skipped_missing_data",
                           "failures", "warnings", "waived", "money_at_risk_by_currency",
                           "metrics", "effective_policy", "fingerprint")}
            elif args.command == "plan":
                report = {k: report[k] for k in
                          ("tool", "version", "verdict", "policy_source", "failures", "warnings", "waived",
                           "money_at_risk_by_currency", "remediation_plan", "fingerprint")}
            print(json.dumps(report, indent=2, ensure_ascii=False))
        return exit_code_for(report["verdict"])
    except InputError as e:
        if masked:
            print(json.dumps({"error": "input error (detail withheld in masked mode)"}))
        else:
            print(json.dumps({"error": str(e)}))
        return 2
    except BrokenPipeError:
        return 2
    except OverflowError:
        print(json.dumps({"error": "date/amount outside supported range"}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
