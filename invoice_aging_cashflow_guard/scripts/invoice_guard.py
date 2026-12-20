#!/usr/bin/env python3
"""Invoice Aging & Cashflow Guard — offline, read-only receivables audit.

Stdlib only, Python 3.10+. Integer cents only; currencies never mixed.
Exit codes: 0 PASS / successful report, 2 PASS_WITH_WARNINGS (check only),
3 FAIL (check only), 1 input/gate error (fail closed, never a clean PASS).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from datetime import date, timedelta

VERSION = "1.1.0"
MAX_FILE_BYTES = 5_000_000
MAX_INVOICES = 10_000
MAX_PAYMENTS = 20_000
MAX_CREDITS = 20_000
MAX_PROMISES_PER_INVOICE = 20
MAX_WAIVERS = 500
MAX_PERIOD_SALES = 50
MAX_CENTS = 10**15  # per-field ceiling; rejects absurd/huge integers
MAX_TERMS_DAYS = 3650

STATUSES = {"open", "partially_paid", "paid", "void", "written_off", "disputed"}
REASON_CODES = {"customer_agreement", "known_dispute_resolution",
                "seasonal_terms", "data_migration", "executive_approval"}
BUCKETS = ["current", "d1_30", "d31_60", "d61_90", "d91_180", "d181_plus"]
OVERDUE_BUCKETS = BUCKETS[1:]
# Lag (1-based forecast week) at which probability-weighted overdue cash lands.
BUCKET_LAG_WEEK = {"d1_30": 1, "d31_60": 2, "d61_90": 3, "d91_180": 4, "d181_plus": 6}

NON_WAIVABLE = {
    "status-mismatch", "overpayment", "void-with-payments",
    "written-off-with-payments", "future-dated-payment",
    "future-dated-credit-note", "policy-weakening", "invalid-waiver",
    "credit-exceeds-invoice", "due-before-issue", "terms-due-mismatch",
    "payment-before-issue", "credit-before-issue",
}
KNOWN_CODES = NON_WAIVABLE | {
    "stale-export", "future-export", "future-dated-invoice",
    "concentration-top1", "concentration-top3", "hhi-high",
    "overdue-share-high", "broken-promise", "promise-exceeds-outstanding",
    "unallocated-credit", "unallocated-credit-excess",
    "near-duplicate-customer", "zero-amount-invoice",
    "collection-rates-nonmonotonic", "disputed-outstanding", "dso-high",
    "expired-waiver", "unmatched-waiver", "empty-export",
    "void-written-off-share-high", "extreme-terms",
}

# Policy defaults and hard floors/ceilings policy may not weaken past.
POLICY_DEFAULTS = {
    "max_export_age_days": 7,
    "forecast_weeks": 8,
    "concentration_top1_max_bps": 5000,
    "concentration_top3_max_bps": 8000,
    "hhi_max": 3500,                      # 0..10000 scale
    "overdue_share_max_bps": 5000,
    "small_balance_threshold_cents": 500,
    "max_dso_days": None,
    "collection_rates_bps": None,
    "void_written_off_share_max_bps": 2000,
    "terms_warn_days": 180,
}
# key -> (hard limit, direction) ; exceeding in weakening direction is a
# policy-weakening finding and the effective value is clamped to the limit.
POLICY_HARD_LIMITS = {
    "max_export_age_days": 30,
    "forecast_weeks": 26,
    "concentration_top1_max_bps": 8000,
    "concentration_top3_max_bps": 9500,
    "hhi_max": 7000,
    "overdue_share_max_bps": 9000,
    "small_balance_threshold_cents": 1_000_000,
    "max_dso_days": 365,
    "void_written_off_share_max_bps": 4000,
    "terms_warn_days": 365,
}
MAX_WAIVER_LIFETIME_DAYS = 366

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SECRET_SUBSTRINGS = ("password", "passwd", "token", "secret", "api_key",
                     "apikey", "private_key", "credential", "auth_key")


class InputError(Exception):
    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


# ---------------------------------------------------------------- validation
def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _check_secret_keys(obj, path, errors):
    if isinstance(obj, dict):
        for k, v in obj.items():
            lk = str(k).lower()
            if any(s in lk for s in SECRET_SUBSTRINGS):
                errors.append(f"{path}.{k}: secret-like key is not allowed")
            _check_secret_keys(v, f"{path}.{k}", errors)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _check_secret_keys(v, f"{path}[{i}]", errors)


def _unknown(obj, allowed, path, errors):
    for k in obj:
        if k not in allowed:
            errors.append(f"{path}: unknown key {k!r}")


def _req_id(v, path, errors):
    if not isinstance(v, str) or "@" in v or not ID_RE.match(v):
        errors.append(f"{path}: must be an opaque id matching {ID_RE.pattern} "
                      "(emails/spaces rejected; format only — exporter must "
                      "not use names as ids)")
        return None
    return v


def _req_currency(v, path, errors):
    if not isinstance(v, str) or not CURRENCY_RE.match(v):
        errors.append(f"{path}: currency must be a 3-letter uppercase code")
        return None
    return v


def _req_cents(v, path, errors, *, minimum=0):
    if not _is_int(v):
        errors.append(f"{path}: must be integer cents (floats/strings/bools rejected)")
        return None
    if v < minimum or v > MAX_CENTS:
        errors.append(f"{path}: cents out of range [{minimum}, {MAX_CENTS}]")
        return None
    return v


def _req_date(v, path, errors):
    if not isinstance(v, str) or not DATE_RE.match(v):
        errors.append(f"{path}: must be an ISO date YYYY-MM-DD (datetimes rejected)")
        return None
    try:
        d = date.fromisoformat(v)
    except ValueError:
        errors.append(f"{path}: not a real calendar date")
        return None
    if not (2000 <= d.year <= 2100):
        errors.append(f"{path}: year out of supported range 2000-2100")
        return None
    return d


def _opt_int(obj, key, path, errors, lo, hi):
    if key not in obj or obj[key] is None:
        return None
    v = obj[key]
    if not _is_int(v) or not (lo <= v <= hi):
        errors.append(f"{path}.{key}: must be an integer in [{lo}, {hi}]")
        return None
    return v


def validate_data(data):
    """Strict schema validation. Returns normalized dict or raises InputError."""
    errors = []
    if not isinstance(data, dict):
        raise InputError(["top level must be a JSON object"])
    try:
        _check_secret_keys(data, "$", errors)
    except RecursionError:
        raise InputError(["input is nested too deeply"]) from None
    _unknown(data, {"schema_version", "as_of", "exported_at", "invoices",
                    "payments", "credit_notes", "period_sales", "policy",
                    "waivers"}, "$", errors)
    if type(data.get("schema_version")) is not int or data.get("schema_version") != 1:
        errors.append("$.schema_version: must be integer 1 (floats/bools rejected)")
    as_of = _req_date(data.get("as_of"), "$.as_of", errors)
    exported_at = _req_date(data.get("exported_at"), "$.exported_at", errors)

    raw_invoices = data.get("invoices")
    if not isinstance(raw_invoices, list) or len(raw_invoices) > MAX_INVOICES:
        errors.append(f"$.invoices: must be a list of at most {MAX_INVOICES}")
        raw_invoices = []
    invoices, seen_inv = [], set()
    for i, inv in enumerate(raw_invoices):
        p = f"$.invoices[{i}]"
        if not isinstance(inv, dict):
            errors.append(f"{p}: must be an object"); continue
        _unknown(inv, {"id", "customer_id", "currency", "amount_cents",
                       "issue_date", "due_date", "terms_days", "status",
                       "promises"}, p, errors)
        iid = _req_id(inv.get("id"), f"{p}.id", errors)
        if iid and iid in seen_inv:
            errors.append(f"{p}.id: duplicate invoice id {iid!r}")
        if iid:
            seen_inv.add(iid)
        cust = _req_id(inv.get("customer_id"), f"{p}.customer_id", errors)
        cur = _req_currency(inv.get("currency"), f"{p}.currency", errors)
        amt = _req_cents(inv.get("amount_cents"), f"{p}.amount_cents", errors)
        issue = _req_date(inv.get("issue_date"), f"{p}.issue_date", errors)
        due = _req_date(inv["due_date"], f"{p}.due_date", errors) if "due_date" in inv else None
        terms = _opt_int(inv, "terms_days", p, errors, 0, MAX_TERMS_DAYS)
        if "due_date" not in inv and "terms_days" not in inv:
            errors.append(f"{p}: one of due_date / terms_days is required")
        status = inv.get("status")
        if status not in STATUSES:
            errors.append(f"{p}.status: must be one of {sorted(STATUSES)}")
        promises = []
        raw_prom = inv.get("promises", [])
        if not isinstance(raw_prom, list) or len(raw_prom) > MAX_PROMISES_PER_INVOICE:
            errors.append(f"{p}.promises: list of at most {MAX_PROMISES_PER_INVOICE}")
            raw_prom = []
        seen_prom = set()
        for j, pr in enumerate(raw_prom):
            pp = f"{p}.promises[{j}]"
            if not isinstance(pr, dict):
                errors.append(f"{pp}: must be an object"); continue
            _unknown(pr, {"id", "date", "amount_cents"}, pp, errors)
            pid = _req_id(pr.get("id"), f"{pp}.id", errors) if "id" in pr else f"p{j+1}"
            if pid in seen_prom:
                errors.append(f"{pp}.id: duplicate promise id on invoice")
            seen_prom.add(pid)
            pdate = _req_date(pr.get("date"), f"{pp}.date", errors)
            pamt = _req_cents(pr.get("amount_cents"), f"{pp}.amount_cents", errors, minimum=1)
            if pdate and pamt is not None and pid:
                promises.append({"id": pid, "date": pdate, "amount_cents": pamt})
        if None not in (iid, cust, cur, amt, issue) and status in STATUSES:
            eff_due = due if due else (issue + timedelta(days=terms) if terms is not None else None)
            if eff_due is None:
                continue
            if not (2000 <= eff_due.year <= 2100):
                errors.append(f"{p}: derived due date {eff_due.isoformat()} is "
                              "outside supported range 2000-2100")
                continue
            invoices.append({
                "id": iid, "customer_id": cust, "currency": cur,
                "amount_cents": amt, "issue_date": issue, "due_date": eff_due,
                "declared_due_date": due, "terms_days": terms,
                "status": status, "promises": promises})

    def _money_items(key, max_n, label):
        raw = data.get(key, [])
        if not isinstance(raw, list) or len(raw) > max_n:
            errors.append(f"$.{key}: must be a list of at most {max_n}")
            return []
        out, seen = [], set()
        for i, it in enumerate(raw):
            p = f"$.{key}[{i}]"
            if not isinstance(it, dict):
                errors.append(f"{p}: must be an object"); continue
            _unknown(it, {"id", "customer_id", "currency", "amount_cents",
                          "date", "invoice_id"}, p, errors)
            iid = _req_id(it.get("id"), f"{p}.id", errors)
            if iid and iid in seen:
                errors.append(f"{p}.id: duplicate {label} id {iid!r}")
            if iid:
                seen.add(iid)
            cust = _req_id(it.get("customer_id"), f"{p}.customer_id", errors)
            cur = _req_currency(it.get("currency"), f"{p}.currency", errors)
            amt = _req_cents(it.get("amount_cents"), f"{p}.amount_cents", errors, minimum=1)
            d = _req_date(it.get("date"), f"{p}.date", errors)
            inv_ref = it.get("invoice_id")
            if inv_ref is not None:
                inv_ref = _req_id(inv_ref, f"{p}.invoice_id", errors)
            if None not in (iid, cust, cur, amt, d):
                out.append({"id": iid, "customer_id": cust, "currency": cur,
                            "amount_cents": amt, "date": d, "invoice_id": inv_ref})
        return out

    payments = _money_items("payments", MAX_PAYMENTS, "payment")
    credits = _money_items("credit_notes", MAX_CREDITS, "credit note")

    # Referential integrity: unknown / mismatched refs fail closed.
    by_id = {inv["id"]: inv for inv in invoices}
    for label, items in (("payment", payments), ("credit note", credits)):
        for it in items:
            ref = it["invoice_id"]
            if ref is not None:
                target = by_id.get(ref)
                if target is None:
                    errors.append(f"{label} {it['id']}: references unknown invoice {ref!r}")
                elif target["customer_id"] != it["customer_id"]:
                    errors.append(f"{label} {it['id']}: customer does not match invoice {ref}")
                elif target["currency"] != it["currency"]:
                    errors.append(f"{label} {it['id']}: currency does not match invoice {ref} "
                                  "(currencies are never converted or mixed)")

    period_sales = []
    raw_ps = data.get("period_sales", [])
    if not isinstance(raw_ps, list) or len(raw_ps) > MAX_PERIOD_SALES:
        errors.append(f"$.period_sales: list of at most {MAX_PERIOD_SALES}")
        raw_ps = []
    seen_cur = set()
    for i, ps in enumerate(raw_ps):
        p = f"$.period_sales[{i}]"
        if not isinstance(ps, dict):
            errors.append(f"{p}: must be an object"); continue
        _unknown(ps, {"currency", "period_credit_sales_cents", "period_days"}, p, errors)
        cur = _req_currency(ps.get("currency"), f"{p}.currency", errors)
        if cur and cur in seen_cur:
            errors.append(f"{p}.currency: duplicate period_sales currency")
        if cur:
            seen_cur.add(cur)
        sales = _req_cents(ps.get("period_credit_sales_cents"),
                           f"{p}.period_credit_sales_cents", errors)
        days = _opt_int(ps, "period_days", p, errors, 1, 3660)
        if "period_days" not in ps:
            errors.append(f"{p}.period_days: required")
        if cur and sales is not None and days is not None:
            period_sales.append({"currency": cur,
                                 "period_credit_sales_cents": sales,
                                 "period_days": days})

    policy = dict(POLICY_DEFAULTS)
    raw_pol = data.get("policy", {})
    if not isinstance(raw_pol, dict):
        errors.append("$.policy: must be an object"); raw_pol = {}
    _unknown(raw_pol, set(POLICY_DEFAULTS), "$.policy", errors)
    ranges = {"max_export_age_days": (0, 3650), "forecast_weeks": (1, 520),
              "concentration_top1_max_bps": (1, 10000),
              "concentration_top3_max_bps": (1, 10000), "hhi_max": (1, 10000),
              "overdue_share_max_bps": (1, 10000),
              "small_balance_threshold_cents": (0, MAX_CENTS),
              "max_dso_days": (1, 3650),
              "void_written_off_share_max_bps": (1, 10000),
              "terms_warn_days": (1, 3650)}
    for key, (lo, hi) in ranges.items():
        if key in raw_pol and raw_pol[key] is not None:
            v = _opt_int(raw_pol, key, "$.policy", errors, lo, hi)
            if v is not None:
                policy[key] = v
        elif key in raw_pol and raw_pol[key] is None and key != "max_dso_days":
            errors.append(f"$.policy.{key}: must not be null")
    rates = raw_pol.get("collection_rates_bps")
    if rates is not None:
        if not isinstance(rates, dict):
            errors.append("$.policy.collection_rates_bps: must be an object")
        else:
            _unknown(rates, set(OVERDUE_BUCKETS), "$.policy.collection_rates_bps", errors)
            if set(rates) != set(OVERDUE_BUCKETS):
                errors.append("$.policy.collection_rates_bps: must give every overdue "
                              f"bucket {OVERDUE_BUCKETS} (no partial assumptions)")
            clean = {}
            for b in OVERDUE_BUCKETS:
                if b in rates:
                    v = rates[b]
                    if not _is_int(v) or not (0 <= v <= 10000):
                        errors.append(f"$.policy.collection_rates_bps.{b}: integer bps in [0, 10000]")
                    else:
                        clean[b] = v
            if len(clean) == len(OVERDUE_BUCKETS):
                policy["collection_rates_bps"] = clean

    waivers = []
    raw_w = data.get("waivers", [])
    if not isinstance(raw_w, list) or len(raw_w) > MAX_WAIVERS:
        errors.append(f"$.waivers: list of at most {MAX_WAIVERS}"); raw_w = []
    seen_w = set()
    for i, w in enumerate(raw_w):
        p = f"$.waivers[{i}]"
        if not isinstance(w, dict):
            errors.append(f"{p}: must be an object"); continue
        _unknown(w, {"id", "finding_code", "scope_type", "scope_id",
                     "requester", "approver", "reason_code", "expires_on"}, p, errors)
        wid = _req_id(w.get("id"), f"{p}.id", errors)
        if wid and wid in seen_w:
            errors.append(f"{p}.id: duplicate waiver id")
        if wid:
            seen_w.add(wid)
        code = w.get("finding_code")
        if not isinstance(code, str) or not re.match(r"^[a-z0-9-]{1,64}$", code or ""):
            errors.append(f"{p}.finding_code: invalid code")
        scope_type = w.get("scope_type")
        if scope_type not in {"invoice", "customer", "currency", "global"}:
            errors.append(f"{p}.scope_type: invoice|customer|currency|global")
        scope_id = w.get("scope_id")
        if scope_type == "global":
            if scope_id is not None:
                errors.append(f"{p}.scope_id: must be absent/null for global scope")
        elif scope_type == "currency":
            scope_id = _req_currency(scope_id, f"{p}.scope_id", errors)
        elif scope_type in {"invoice", "customer"}:
            scope_id = _req_id(scope_id, f"{p}.scope_id", errors)
        req = _req_id(w.get("requester"), f"{p}.requester", errors)
        appr = _req_id(w.get("approver"), f"{p}.approver", errors)
        if w.get("reason_code") not in REASON_CODES:
            errors.append(f"{p}.reason_code: must be one of {sorted(REASON_CODES)} (no free text)")
        exp = _req_date(w.get("expires_on"), f"{p}.expires_on", errors)
        if None not in (wid, req, appr, exp) and isinstance(code, str):
            waivers.append({"id": wid, "finding_code": code,
                            "scope_type": scope_type, "scope_id": scope_id,
                            "requester": req, "approver": appr,
                            "reason_code": w.get("reason_code"), "expires_on": exp})

    if errors:
        raise InputError(sorted(set(errors)))
    return {"as_of": as_of, "exported_at": exported_at, "invoices": invoices,
            "payments": payments, "credit_notes": credits,
            "period_sales": period_sales, "policy": policy, "waivers": waivers}


def load_text(text):
    if len(text.encode("utf-8")) > MAX_FILE_BYTES:
        raise InputError([f"input exceeds {MAX_FILE_BYTES} bytes"])
    def no_dupes(pairs):
        obj, seen = {}, set()
        for k, v in pairs:
            if k in seen:
                raise InputError([f"duplicate JSON key {k!r}"])
            seen.add(k); obj[k] = v
        return obj
    try:
        data = json.loads(text, object_pairs_hook=no_dupes)
    except InputError:
        raise
    except (json.JSONDecodeError, RecursionError) as exc:
        raise InputError([f"invalid JSON: {exc}"]) from exc
    return data


def load_file(path):
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise InputError([f"cannot read input: {exc.strerror or exc}"]) from exc
    if len(raw) > MAX_FILE_BYTES:
        raise InputError([f"input exceeds {MAX_FILE_BYTES} bytes"])
    try:
        return load_text(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise InputError(["input is not valid UTF-8"]) from exc


def bucket_for(days_overdue):
    if days_overdue <= 0:
        return "current"
    if days_overdue <= 30:
        return "d1_30"
    if days_overdue <= 60:
        return "d31_60"
    if days_overdue <= 90:
        return "d61_90"
    if days_overdue <= 180:
        return "d91_180"
    return "d181_plus"


# ------------------------------------------------------------------ analysis
def _finding(findings, code, severity, message, invoice_id=None,
             customer_id=None, currency=None, amount_cents=None):
    findings.append({"code": code, "severity": severity, "message": message,
                     "invoice_id": invoice_id, "customer_id": customer_id,
                     "currency": currency, "amount_cents": amount_cents,
                     "waived_by": None})


def analyze(norm):
    as_of, policy = norm["as_of"], dict(norm["policy"])
    findings = []

    # Policy hard floors: weakening is a finding; effective value clamped.
    for key, hard in POLICY_HARD_LIMITS.items():
        val = policy.get(key)
        if val is not None and val > hard:
            _finding(findings, "policy-weakening", "fail",
                     f"policy {key}={val} exceeds hard limit {hard}; clamped to {hard}")
            policy[key] = hard
    rates = policy.get("collection_rates_bps")
    if rates:
        seq = [rates[b] for b in OVERDUE_BUCKETS]
        if any(seq[i] < seq[i + 1] for i in range(len(seq) - 1)):
            _finding(findings, "collection-rates-nonmonotonic", "warn",
                     "collection rates increase with age; older buckets should not "
                     "be assumed more collectible than younger ones")

    # Stale / future export. Warn when age > max; FAIL when age exceeds
    # max(2*max, max+1) — so max=0 means same-day only: age 1 warns,
    # age >= 2 fails. (max=7: warn >7, fail >14, as before.)
    age = (as_of - norm["exported_at"]).days
    if age < 0:
        _finding(findings, "future-export", "warn",
                 f"exported_at is {-age} day(s) after as_of")
    elif age > policy["max_export_age_days"]:
        fail_after = max(2 * policy["max_export_age_days"],
                         policy["max_export_age_days"] + 1)
        sev = "fail" if age > fail_after else "warn"
        _finding(findings, "stale-export", sev,
                 f"export is {age} days old at as_of; policy max is "
                 f"{policy['max_export_age_days']} (fail beyond {fail_after})")

    if not norm["invoices"]:
        _finding(findings, "empty-export", "warn",
                 "export contains no invoices; an empty book cannot be "
                 "distinguished from a broken export, so never a clean PASS")

    invoices = {inv["id"]: dict(inv) for inv in norm["invoices"]}
    for inv in invoices.values():
        inv.update(allocated_payments=[], allocated_credits=[],
                   paid_cents=0, credited_cents=0, outstanding_cents=0,
                   excess_cents=0, days_overdue=(as_of - inv["due_date"]).days)
        inv["bucket"] = bucket_for(inv["days_overdue"])
        if inv["due_date"] < inv["issue_date"]:
            _finding(findings, "due-before-issue", "fail",
                     "due date is before issue date", inv["id"],
                     inv["customer_id"], inv["currency"])
        if (inv["declared_due_date"] is not None and inv["terms_days"] is not None
                and inv["issue_date"] + timedelta(days=inv["terms_days"]) != inv["declared_due_date"]):
            _finding(findings, "terms-due-mismatch", "fail",
                     "due_date and issue_date+terms_days disagree", inv["id"],
                     inv["customer_id"], inv["currency"])
        if inv["amount_cents"] == 0:
            _finding(findings, "zero-amount-invoice", "warn",
                     "zero-amount invoice inflates counts without value",
                     inv["id"], inv["customer_id"], inv["currency"], 0)
        if inv["issue_date"] > as_of:
            _finding(findings, "future-dated-invoice", "warn",
                     "invoice issued after as_of; excluded from outstanding",
                     inv["id"], inv["customer_id"], inv["currency"],
                     inv["amount_cents"])
        eff_terms = (inv["due_date"] - inv["issue_date"]).days
        if eff_terms > policy["terms_warn_days"]:
            _finding(findings, "extreme-terms", "warn",
                     f"effective terms {eff_terms} days exceed policy "
                     f"terms_warn_days {policy['terms_warn_days']}; very long "
                     "terms hide overdue debt in the current bucket",
                     inv["id"], inv["customer_id"], inv["currency"],
                     inv["amount_cents"])

    # Near-duplicate customers (case/separator variants) — split-identity hint.
    norm_cust = {}
    for inv in invoices.values():
        key = re.sub(r"[^a-z0-9]", "", inv["customer_id"].lower())
        norm_cust.setdefault(key, set()).add(inv["customer_id"])
    for key, ids in sorted(norm_cust.items()):
        if len(ids) > 1:
            _finding(findings, "near-duplicate-customer", "warn",
                     f"customer ids {sorted(ids)} differ only by case/separators; "
                     "concentration may be understated if they are one customer")

    def alloc(inv, item, kind):
        inv[f"allocated_{kind}"].append(
            {"id": item["id"], "date": item["date"],
             "amount_cents": item["amount_cents"]})
        inv["paid_cents" if kind == "payments" else "credited_cents"] += item["amount_cents"]

    unallocated_pool = []  # (item, kind)
    for kind, items, future_code, before_code in (
            ("payments", norm["payments"], "future-dated-payment", "payment-before-issue"),
            ("credits", norm["credit_notes"], "future-dated-credit-note", "credit-before-issue")):
        label = "payment" if kind == "payments" else "credit note"
        for it in sorted(items, key=lambda x: (x["date"], x["id"])):
            if it["date"] > as_of:
                _finding(findings, future_code, "warn",
                         f"{label} {it['id']} is dated after as_of; excluded from outstanding",
                         it["invoice_id"], it["customer_id"], it["currency"],
                         it["amount_cents"])
                continue
            if it["invoice_id"] is None:
                unallocated_pool.append((it, kind))
                continue
            inv = invoices[it["invoice_id"]]
            if it["date"] < inv["issue_date"]:
                _finding(findings, before_code, "warn",
                         f"{label} {it['id']} predates invoice issue date",
                         inv["id"], inv["customer_id"], inv["currency"],
                         it["amount_cents"])
            alloc(inv, it, kind)

    # FIFO allocation of unallocated money: same customer+currency only,
    # invoices ordered by due date, then issue date, then id. Void,
    # written-off, disputed, and future-issued invoices are skipped —
    # unallocated money never silently settles a disputed (frozen) invoice;
    # the remainder stays unallocated and is reported. Targets are grouped
    # and sorted once per customer+currency with a monotonic pointer
    # (remaining balances only decrease), so allocation is near-linear
    # even at the documented 10k/20k limits.
    def remaining(inv):
        return max(0, inv["amount_cents"] - inv["paid_cents"] - inv["credited_cents"])

    fifo_groups = {}
    for inv in invoices.values():
        if (inv["status"] in ("void", "written_off", "disputed")
                or inv["issue_date"] > as_of):
            continue
        fifo_groups.setdefault((inv["customer_id"], inv["currency"]), []).append(inv)
    for group in fifo_groups.values():
        group.sort(key=lambda inv: (inv["due_date"], inv["issue_date"], inv["id"]))
    fifo_ptr = {key: 0 for key in fifo_groups}

    unallocated_remainder = []
    for it, kind in sorted(unallocated_pool, key=lambda t: (t[0]["date"], t[0]["id"], t[1])):
        left = it["amount_cents"]
        key = (it["customer_id"], it["currency"])
        group = fifo_groups.get(key, [])
        ptr = fifo_ptr.get(key, 0)
        while left > 0 and ptr < len(group):
            inv = group[ptr]
            rem = remaining(inv)
            if rem == 0:
                ptr += 1
                continue
            take = min(left, rem)
            if it["date"] < inv["issue_date"]:
                _finding(findings,
                         "payment-before-issue" if kind == "payments"
                         else "credit-before-issue", "warn",
                         f"unallocated {'payment' if kind=='payments' else 'credit note'} "
                         f"{it['id']} predates invoice issue date (FIFO allocation)",
                         inv["id"], inv["customer_id"], inv["currency"], take)
            alloc(inv, {**it, "amount_cents": take}, kind)
            left -= take
            if remaining(inv) == 0:
                ptr += 1
        fifo_ptr[key] = ptr
        if left > 0:
            unallocated_remainder.append(
                {"id": it["id"], "kind": kind, "customer_id": it["customer_id"],
                 "currency": it["currency"], "amount_cents": left})
            _finding(findings, "unallocated-credit", "warn",
                     f"unallocated {'payment' if kind=='payments' else 'credit note'} "
                     f"{it['id']} has {left} cents with no open invoice to absorb it",
                     None, it["customer_id"], it["currency"], left)

    # Outstanding, lifecycle cross-checks.
    for inv in invoices.values():
        settled = inv["paid_cents"] + inv["credited_cents"]
        if inv["credited_cents"] > inv["amount_cents"]:
            _finding(findings, "credit-exceeds-invoice", "fail",
                     "credit notes exceed invoice amount", inv["id"],
                     inv["customer_id"], inv["currency"],
                     inv["credited_cents"] - inv["amount_cents"])
        if settled > inv["amount_cents"]:
            inv["excess_cents"] = settled - inv["amount_cents"]
            _finding(findings, "overpayment", "fail",
                     "payments+credits exceed invoice amount; outstanding floored at 0, "
                     "excess is a customer credit, not negative receivables",
                     inv["id"], inv["customer_id"], inv["currency"], inv["excess_cents"])
        excluded = (inv["status"] in ("void", "written_off")
                    or inv["issue_date"] > as_of)
        inv["outstanding_cents"] = 0 if excluded else max(0, inv["amount_cents"] - settled)
        if inv["status"] in ("void", "written_off") and settled > 0:
            _finding(findings, f"{'void' if inv['status']=='void' else 'written-off'}-with-payments",
                     "fail", f"{inv['status']} invoice has payments/credits allocated",
                     inv["id"], inv["customer_id"], inv["currency"], settled)
        if inv["issue_date"] <= as_of and inv["status"] not in ("void", "written_off"):
            if inv["amount_cents"] == 0:
                expected = {"paid"}
            elif inv["outstanding_cents"] == 0:
                expected = {"paid"}
            elif settled > 0:
                expected = {"partially_paid", "disputed"}
            else:
                expected = {"open", "disputed"}
            if inv["status"] not in expected:
                _finding(findings, "status-mismatch", "fail",
                         f"declared status {inv['status']!r} contradicts computed "
                         f"outstanding {inv['outstanding_cents']} of {inv['amount_cents']} cents "
                         f"(expected one of {sorted(expected)})",
                         inv["id"], inv["customer_id"], inv["currency"],
                         inv["outstanding_cents"])
        if inv["status"] == "disputed" and inv["outstanding_cents"] > 0:
            _finding(findings, "disputed-outstanding", "warn",
                     "disputed invoice frozen out of chase list",
                     inv["id"], inv["customer_id"], inv["currency"],
                     inv["outstanding_cents"])

    open_invs = [inv for inv in invoices.values() if inv["outstanding_cents"] > 0]
    currencies = sorted({inv["currency"] for inv in invoices.values()}
                        | {ps["currency"] for ps in norm["period_sales"]})

    # Unallocated excess escalation: a remainder is always a warning (a
    # customer credit balance can be legitimate prepayment), but when the
    # total remainder for a customer+currency exceeds both the small-balance
    # threshold and everything that customer still owes in that currency,
    # it is money with nowhere legitimate to go — symmetric to the direct
    # overpayment FAIL. Waivable (documented prepayment), unlike overpayment.
    remainder_by = defaultdict(int)
    for r in unallocated_remainder:
        remainder_by[(r["customer_id"], r["currency"])] += r["amount_cents"]
    owed_by = defaultdict(int)
    for inv in open_invs:
        owed_by[(inv["customer_id"], inv["currency"])] += inv["outstanding_cents"]
    for (cust, cur), rem in sorted(remainder_by.items()):
        if (rem > policy["small_balance_threshold_cents"]
                and rem > owed_by.get((cust, cur), 0)):
            _finding(findings, "unallocated-credit-excess", "fail",
                     f"unallocated remainder {rem} cents exceeds everything "
                     f"this customer owes in {cur} "
                     f"({owed_by.get((cust, cur), 0)} cents) and the "
                     "small-balance threshold; likely misapplied or duplicated money",
                     None, cust, cur, rem)

    # Aging + concentration + DSO, strictly per currency.
    aging, concentration, dso = {}, {}, {}
    ps_by_cur = {ps["currency"]: ps for ps in norm["period_sales"]}
    for cur in currencies:
        cur_open = [i for i in open_invs if i["currency"] == cur]
        total = sum(i["outstanding_cents"] for i in cur_open)
        buckets = {}
        for b in BUCKETS:
            members = [i for i in cur_open if i["bucket"] == b]
            amt = sum(i["outstanding_cents"] for i in members)
            buckets[b] = {"amount_cents": amt, "invoice_count": len(members),
                          "share_bps": (amt * 10000 // total) if total else None}
        overdue = total - buckets["current"]["amount_cents"]
        aging[cur] = {"total_outstanding_cents": total,
                      "invoice_count": len(cur_open), "buckets": buckets,
                      "overdue_cents": overdue,
                      "overdue_share_bps": (overdue * 10000 // total) if total else None,
                      "disputed_cents": sum(i["outstanding_cents"] for i in cur_open
                                            if i["status"] == "disputed"),
                      "share_denominator_cents": total}
        # Lifecycle totals (face amounts, issued <= as_of): paid/void/
        # written-off invoices are invisible in outstanding, so report them
        # explicitly. Gross issued = face amount of every invoice issued
        # <= as_of in this currency, all statuses; void+written-off share
        # is measured against that gross book.
        issued = [i for i in invoices.values()
                  if i["currency"] == cur and i["issue_date"] <= as_of]
        gross = sum(i["amount_cents"] for i in issued)
        lifecycle = {}
        for st in ("paid", "void", "written_off"):
            members = [i for i in issued if i["status"] == st]
            lifecycle[st] = {"invoice_count": len(members),
                             "amount_cents": sum(i["amount_cents"] for i in members)}
        vw_cents = lifecycle["void"]["amount_cents"] + lifecycle["written_off"]["amount_cents"]
        vw_count = lifecycle["void"]["invoice_count"] + lifecycle["written_off"]["invoice_count"]
        lifecycle["gross_issued_cents"] = gross
        lifecycle["void_written_off_cents"] = vw_cents
        lifecycle["void_written_off_count"] = vw_count
        lifecycle["void_written_off_share_bps"] = (
            vw_cents * 10000 // gross) if gross else None
        lifecycle["share_denominator_cents"] = gross
        aging[cur]["lifecycle"] = lifecycle
        vw_max = policy["void_written_off_share_max_bps"]
        if gross and vw_cents * 10000 > vw_max * gross:
            sev = "fail" if vw_cents * 10000 > 2 * vw_max * gross else "warn"
            _finding(findings, "void-written-off-share-high", sev,
                     f"void+written-off {vw_cents} cents is over {vw_max} bps "
                     f"of gross issued {gross} cents in {cur} "
                     f"({'over twice' if sev == 'fail' else 'over'} the policy share)",
                     None, None, cur, vw_cents)
        if total and overdue * 10000 > policy["overdue_share_max_bps"] * total:
            _finding(findings, "overdue-share-high", "warn",
                     f"overdue share exceeds policy {policy['overdue_share_max_bps']} bps "
                     f"of outstanding in {cur}", None, None, cur, overdue)
        by_cust = defaultdict(int)
        for i in cur_open:
            by_cust[i["customer_id"]] += i["outstanding_cents"]
        ranked = sorted(by_cust.items(), key=lambda kv: (-kv[1], kv[0]))
        if total:
            top1 = ranked[0][1]; top3 = sum(v for _, v in ranked[:3])
            hhi = sum(v * v for v in by_cust.values()) * 10000 // (total * total)
            concentration[cur] = {
                "customer_count": len(by_cust), "total_outstanding_cents": total,
                "top1_customer_id": ranked[0][0], "top1_cents": top1,
                "top1_share_bps": top1 * 10000 // total,
                "top3_cents": top3, "top3_share_bps": top3 * 10000 // total,
                "hhi": hhi}
            if top1 * 10000 > policy["concentration_top1_max_bps"] * total:
                _finding(findings, "concentration-top1", "fail",
                         f"top customer holds over {policy['concentration_top1_max_bps']} bps "
                         f"of {cur} outstanding (aggregated across all their invoices)",
                         None, ranked[0][0], cur, top1)
            if len(ranked) > 3 and top3 * 10000 > policy["concentration_top3_max_bps"] * total:
                _finding(findings, "concentration-top3", "fail",
                         f"top 3 customers hold over {policy['concentration_top3_max_bps']} bps "
                         f"of {cur} outstanding", None, None, cur, top3)
            # Exact comparison (displayed HHI is floored): a true HHI of
            # 3500.22 must trip a 3500 policy.
            if sum(v * v for v in by_cust.values()) * 10000 > policy["hhi_max"] * total * total:
                _finding(findings, "hhi-high", "warn",
                         f"customer HHI exceeds policy {policy['hhi_max']} in {cur} "
                         f"(displayed floored HHI {hhi})",
                         None, None, cur, total)
        else:
            concentration[cur] = {"customer_count": 0, "total_outstanding_cents": 0,
                                  "top1_customer_id": None, "top1_cents": 0,
                                  "top1_share_bps": None, "top3_cents": 0,
                                  "top3_share_bps": None, "hhi": None}
        ps = ps_by_cur.get(cur)
        if ps is None:
            dso[cur] = {"computable": False,
                        "reason": "no period credit sales supplied for this currency; "
                                  "DSO is never estimated from the invoice sum"}
        elif ps["period_credit_sales_cents"] == 0:
            dso[cur] = {"computable": False,
                        "reason": "period credit sales are zero; denominator guard"}
        else:
            x100 = total * ps["period_days"] * 100 // ps["period_credit_sales_cents"]
            dso[cur] = {"computable": True, "dso_days": f"{x100 // 100}.{x100 % 100:02d}",
                        "dso_days_x100": x100,
                        "formula": "outstanding_cents * period_days / period_credit_sales_cents (floor to 0.01 day)",
                        "period_days": ps["period_days"],
                        "period_credit_sales_cents": ps["period_credit_sales_cents"],
                        "outstanding_cents": total}
            # Exact comparison (displayed DSO floored to 0.01 day): a true
            # DSO of 30.001 days must trip a 30-day policy.
            if (policy["max_dso_days"] is not None
                    and total * ps["period_days"]
                    > policy["max_dso_days"] * ps["period_credit_sales_cents"]):
                _finding(findings, "dso-high", "warn",
                         f"DSO exceeds policy {policy['max_dso_days']} days in {cur} "
                         f"(displayed floored DSO {dso[cur]['dso_days']} days)",
                         None, None, cur, total)

    # Promises: broken detection + forecast inputs.
    broken = {}  # invoice id -> count
    for inv in invoices.values():
        promises = sorted(inv["promises"], key=lambda p: (p["date"], p["id"]))
        inv["promises_sorted"] = promises
        for pr in promises:
            if pr["amount_cents"] > inv["amount_cents"]:
                _finding(findings, "promise-exceeds-outstanding", "warn",
                         f"promise {pr['id']} exceeds the whole invoice amount",
                         inv["id"], inv["customer_id"], inv["currency"],
                         pr["amount_cents"])
        future_total = sum(p["amount_cents"] for p in promises if p["date"] >= as_of)
        if future_total > inv["outstanding_cents"] and inv["outstanding_cents"] >= 0 \
                and inv["status"] not in ("void", "written_off") and inv["issue_date"] <= as_of:
            if not any(p["amount_cents"] > inv["amount_cents"] for p in promises if p["date"] >= as_of):
                _finding(findings, "promise-exceeds-outstanding", "warn",
                         "promises due today or later in total exceed outstanding; forecast caps at outstanding",
                         inv["id"], inv["customer_id"], inv["currency"], future_total)
        # Broken-promise semantics: a promise is broken only if money is
        # still owed at as_of and payments dated on/after the promise date
        # do not cover it. Settled by any means (paid in full before the
        # promise date, or settled by credit note after it) => outstanding
        # is 0 => never broken. Coverage is sequential across promises:
        # each past promise consumes eligible payments first, so one
        # payment cannot cover two promises. Payments before the promise
        # date do not cover it (they were already owed/expected then).
        pays = sorted(inv["allocated_payments"], key=lambda x: (x["date"], x["id"]))
        used = [0] * len(pays)
        n_broken = 0
        settled_in_full = inv["outstanding_cents"] == 0
        for pr in promises:
            if pr["date"] >= as_of:
                continue
            if (settled_in_full or inv["status"] in ("void", "written_off")
                    or inv["issue_date"] > as_of):
                continue
            need = pr["amount_cents"]
            for idx, pay in enumerate(pays):
                if need == 0:
                    break
                if pay["date"] >= pr["date"] and used[idx] < pay["amount_cents"]:
                    take = min(need, pay["amount_cents"] - used[idx])
                    used[idx] += take; need -= take
            if need > 0:
                n_broken += 1
                _finding(findings, "broken-promise", "warn",
                         f"promise {pr['id']} due {pr['date'].isoformat()} short by {need} cents "
                         "of payments received on/after the promise date, "
                         "with money still outstanding",
                         inv["id"], inv["customer_id"], inv["currency"], need)
        broken[inv["id"]] = n_broken

    forecast = _forecast(norm, policy, open_invs, rates, currencies)
    chase = _chase(policy, open_invs, broken, currencies)

    # Waivers.
    _apply_waivers(norm, findings)

    findings.sort(key=lambda f: (f["code"], f["currency"] or "",
                                 f["customer_id"] or "", f["invoice_id"] or "",
                                 f["message"]))
    unwaived = [f for f in findings if not f["waived_by"]]
    if any(f["severity"] == "fail" for f in unwaived):
        verdict, exit_code = "FAIL", 3
    elif unwaived or any(f["waived_by"] for f in findings):
        verdict, exit_code = "PASS_WITH_WARNINGS", 2
    else:
        verdict, exit_code = "PASS", 0

    return {"version": VERSION, "as_of": as_of.isoformat(),
            "exported_at": norm["exported_at"].isoformat(),
            "verdict": verdict, "exit_code": exit_code,
            "policy_effective": policy, "findings": findings,
            "aging": aging, "concentration": concentration, "dso": dso,
            "forecast": forecast, "chase": chase,
            "unallocated_remainder": sorted(
                unallocated_remainder,
                key=lambda r: (r["currency"], r["customer_id"], r["id"])),
            "invoice_count": len(invoices),
            "open_invoice_count": len(open_invs)}


def _forecast(norm, policy, open_invs, rates, currencies):
    as_of, weeks_n = norm["as_of"], policy["forecast_weeks"]
    per_cur = {}
    # Same currency set as aging/concentration/DSO/chase: currencies with
    # zero outstanding (or only period sales) appear with zero weeks.
    for cur in currencies:
        weeks = [{"week": w + 1,
                  "from": (as_of + timedelta(days=7 * w + 1)).isoformat(),
                  "to": (as_of + timedelta(days=7 * (w + 1))).isoformat(),
                  "scheduled_cents": 0, "expected_overdue_cents": 0}
                 for w in range(weeks_n)]
        unscheduled = beyond = 0
        for inv in sorted((i for i in open_invs if i["currency"] == cur),
                          key=lambda i: i["id"]):
            if inv["status"] == "disputed":
                unscheduled += inv["outstanding_cents"]  # frozen, never forecast
                continue
            remaining = inv["outstanding_cents"]
            for pr in inv["promises_sorted"]:
                if remaining == 0:
                    break
                if pr["date"] < as_of:
                    continue
                # Promise due today is scheduled cash in week 1 (it is
                # neither broken nor invisible); future promises land in
                # their date's week.
                take = min(remaining, pr["amount_cents"])
                delta = (pr["date"] - as_of).days
                wk = 0 if delta == 0 else (delta - 1) // 7
                if wk < weeks_n:
                    weeks[wk]["scheduled_cents"] += take
                else:
                    beyond += take
                remaining -= take
            if remaining == 0:
                continue
            if inv["days_overdue"] <= 0:
                delta = max(1, (inv["due_date"] - as_of).days)
                wk = (delta - 1) // 7
                if wk < weeks_n:
                    weeks[wk]["scheduled_cents"] += remaining
                else:
                    beyond += remaining
            elif rates:
                expected = remaining * rates[inv["bucket"]] // 10000  # floor
                wk = BUCKET_LAG_WEEK[inv["bucket"]] - 1
                if wk < weeks_n:
                    weeks[wk]["expected_overdue_cents"] += expected
                else:
                    beyond += expected
                unscheduled += remaining - expected
            else:
                unscheduled += remaining
        for w in weeks:
            w["total_cents"] = w["scheduled_cents"] + w["expected_overdue_cents"]
        per_cur[cur] = {"weeks": weeks, "unscheduled_cents": unscheduled,
                        "beyond_horizon_cents": beyond,
                        "assumptions": ("collection_rates_bps supplied by user"
                                        if rates else
                                        "none supplied: overdue shown unscheduled, "
                                        "no rates invented"),
                        "rounding": "expected overdue floored per invoice; "
                                    "forecast never exceeds outstanding per invoice"}
    return {"forecast_weeks": weeks_n, "by_currency": per_cur}


def _chase(policy, open_invs, broken, currencies):
    threshold = policy["small_balance_threshold_cents"]
    out = {}
    for cur in currencies:
        entries, small, disputed = [], [], []
        total = sum(i["outstanding_cents"] for i in open_invs if i["currency"] == cur)
        for inv in open_invs:
            if inv["currency"] != cur:
                continue
            entry = {"invoice_id": inv["id"], "customer_id": inv["customer_id"],
                     "currency": cur, "outstanding_cents": inv["outstanding_cents"],
                     "due_date": inv["due_date"].isoformat(),
                     "days_overdue": inv["days_overdue"], "bucket": inv["bucket"],
                     "broken_promises": broken.get(inv["id"], 0)}
            if inv["status"] == "disputed":
                disputed.append(entry); continue
            if inv["days_overdue"] < 1 and not entry["broken_promises"]:
                continue
            if inv["outstanding_cents"] <= threshold:
                small.append(entry); continue
            # Overdue weight floored at 0: a not-yet-due invoice with a
            # broken promise stays in the chase list (the promise was
            # broken) but its score can never go negative or rank it
            # above genuinely overdue debt by sign accident.
            weight_bps = (10000 + max(0, min(inv["days_overdue"], 365)) * 50
                          + entry["broken_promises"] * 5000)
            entry["score"] = inv["outstanding_cents"] * weight_bps // 10000
            reasons = []
            if inv["days_overdue"] > 90:
                reasons.append("OVERDUE_90_PLUS")
            elif inv["days_overdue"] > 30:
                reasons.append("OVERDUE_31_90")
            elif inv["days_overdue"] >= 1:
                reasons.append("OVERDUE_1_30")
            if entry["broken_promises"]:
                reasons.append("BROKEN_PROMISE")
            if total and inv["outstanding_cents"] * 10000 >= 1000 * total:
                reasons.append("LARGE_BALANCE_10PCT_PLUS")
            entry["reason_codes"] = reasons
            entries.append(entry)
        entries.sort(key=lambda e: (-e["score"], -e["outstanding_cents"],
                                    e["due_date"], e["invoice_id"]))
        for rank, e in enumerate(entries, 1):
            e["rank"] = rank
        out[cur] = {"ranked": entries,
                    "small_balance_excluded_count": len(small),
                    "small_balance_excluded_cents": sum(e["outstanding_cents"] for e in small),
                    "disputed_frozen": sorted(disputed, key=lambda e: e["invoice_id"]),
                    "score_formula": "outstanding * (10000 + max(0,min(days_overdue,365))*50 "
                                     "+ broken_promises*5000) // 10000"}
    return out


def _norm_identity(value):
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _apply_waivers(norm, findings):
    as_of = norm["as_of"]
    # Canonical application order: waiver order in the export must not
    # change the outcome (the fingerprint is order-insensitive, so the
    # result must be too). Sort by code, scope, then waiver id.
    ordered = sorted(norm["waivers"],
                     key=lambda w: (w["finding_code"], w["scope_type"],
                                    w["scope_id"] or "", w["id"]))
    for w in ordered:
        def reject(code, sev, msg):
            _finding(findings, code, sev, f"waiver {w['id']}: {msg}")
        if w["finding_code"] not in KNOWN_CODES:
            reject("invalid-waiver", "fail", f"unknown finding code {w['finding_code']!r}")
            continue
        if w["finding_code"] in NON_WAIVABLE:
            reject("invalid-waiver", "fail",
                   f"{w['finding_code']} is a data-integrity/policy finding and can never be waived")
            continue
        if _norm_identity(w["requester"]) == _norm_identity(w["approver"]):
            reject("invalid-waiver", "fail",
                   "approver must differ from requester (compared after "
                   "case/separator normalization, so alice vs Alice or "
                   "alice-1 vs alice_1 is still self-approval)")
            continue
        if (w["expires_on"] - as_of).days > MAX_WAIVER_LIFETIME_DAYS:
            reject("invalid-waiver", "fail",
                   f"waiver lifetime exceeds {MAX_WAIVER_LIFETIME_DAYS} days "
                   f"from as_of (expires {w['expires_on'].isoformat()}); "
                   "waivers are short-lived exceptions, not permanent policy")
            continue
        if w["expires_on"] <= as_of:
            reject("expired-waiver", "warn",
                   f"expired on/before as_of ({w['expires_on'].isoformat()}); not applied")
            continue
        matched = []
        for f in findings:
            if f["code"] != w["finding_code"] or f["waived_by"]:
                continue
            if w["scope_type"] == "global":
                matched.append(f)
            elif w["scope_type"] == "invoice" and f["invoice_id"] == w["scope_id"]:
                matched.append(f)
            elif w["scope_type"] == "customer" and f["customer_id"] == w["scope_id"]:
                matched.append(f)
            elif w["scope_type"] == "currency" and f["currency"] == w["scope_id"]:
                matched.append(f)
        if not matched:
            reject("unmatched-waiver", "warn", "matches no unwaived finding; not applied")
        for f in matched:
            f["waived_by"] = w["id"]


def fingerprint(raw):
    """Canonical SHA-256: stable under key and list reordering."""
    norm = validate_data(raw)
    def canon(obj):
        if isinstance(obj, dict):
            return {k: canon(obj[k]) for k in sorted(obj)}
        if isinstance(obj, list):
            items = [canon(x) for x in obj]
            return sorted(items, key=lambda x: json.dumps(x, sort_keys=True))
        return obj
    blob = json.dumps(canon(raw), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------- masking
def mask_report(report, salt, bucket_amounts=False):
    """Replace every id-shaped value with a salted hash prefix (salt never
    stored): customer/invoice ids, payment/credit-note ids in the
    unallocated remainder, waiver ids in waived_by, and any other *_id
    field. Finding messages are replaced by their code (messages may
    embed ids).

    With bucket_amounts, amounts are floored to the nearest 100.00 units
    (10000 cents) and derived values are made consistent with the
    bucketed components: week totals = bucketed scheduled + bucketed
    expected, aging total = sum of bucketed buckets, overdue = sum of
    bucketed overdue buckets, shares recomputed from bucketed amounts,
    chase scores floored to the same 10000 granularity (so score +
    days_overdue + broken_promises cannot recover the exact balance),
    DSO floored to whole days, HHI floored to the nearest 500. Policy
    thresholds in policy_effective are NOT bucketed — they are policy,
    not balances, and bucketing them would misrepresent the gate.
    Bucketed subtotals that are subsets (disputed, top-1/top-3, small
    balances) are capped at the bucketed total. Sums of independently
    floored components can differ from a floored total by less than
    10000 cents per component; that coarseness is the point."""
    def h(prefix, value):
        return prefix + hashlib.sha256(f"{salt}:{value}".encode()).hexdigest()[:10]

    def walk(obj, key=None, in_policy=False):
        if isinstance(obj, dict):
            return {k: walk(v, k, in_policy or k == "policy_effective")
                    for k, v in obj.items()}
        if isinstance(obj, list):
            return [walk(v, key, in_policy) for v in obj]
        if isinstance(obj, str):
            if key in ("customer_id", "top1_customer_id"):
                return h("cust-", obj)
            if key == "invoice_id":
                return h("inv-", obj)
            if key == "waived_by":
                return h("waiver-", obj)
            if key == "id" or (key and key.endswith("_id")):
                return h("id-", obj)
            return obj
        if bucket_amounts and not in_policy and _is_int(obj) and key:
            if key.endswith("_cents"):
                return (obj // 10000) * 10000
            if key == "score":
                return (obj // 10000) * 10000
            if key == "hhi":
                return (obj // 500) * 500
            if key == "dso_days_x100":
                return (obj // 100) * 100
        return obj

    masked = walk(json.loads(json.dumps(report)))
    for f in masked["findings"]:
        f["message"] = f["code"]
    if bucket_amounts:
        _bucket_consistency(masked)
    masked["masked"] = True
    masked["amounts_bucketed"] = bool(bucket_amounts)
    return masked


def _bucket_consistency(masked):
    """Re-derive totals/shares from bucketed components (see mask_report)."""
    for cur, a in masked["aging"].items():
        total = sum(b["amount_cents"] for b in a["buckets"].values())
        a["total_outstanding_cents"] = total
        a["share_denominator_cents"] = total
        a["overdue_cents"] = sum(a["buckets"][b]["amount_cents"]
                                 for b in OVERDUE_BUCKETS)
        a["overdue_share_bps"] = (a["overdue_cents"] * 10000 // total) if total else None
        for b in a["buckets"].values():
            b["share_bps"] = (b["amount_cents"] * 10000 // total) if total else None
        a["disputed_cents"] = min(a["disputed_cents"], total)
        lc = a["lifecycle"]
        lc["void_written_off_cents"] = (lc["void"]["amount_cents"]
                                        + lc["written_off"]["amount_cents"])
        gross = lc["gross_issued_cents"]
        lc["void_written_off_share_bps"] = (
            lc["void_written_off_cents"] * 10000 // gross) if gross else None
        c = masked["concentration"][cur]
        c["total_outstanding_cents"] = total
        c["top1_cents"] = min(c["top1_cents"], total)
        c["top3_cents"] = min(c["top3_cents"], total)
        c["top1_share_bps"] = (c["top1_cents"] * 10000 // total) if total else None
        c["top3_share_bps"] = (c["top3_cents"] * 10000 // total) if total else None
        d = masked["dso"][cur]
        if d["computable"]:
            d["outstanding_cents"] = total
            x100 = d["dso_days_x100"]
            d["dso_days"] = f"{x100 // 100}.{x100 % 100:02d}"
        ch = masked["chase"][cur]
        ch["small_balance_excluded_cents"] = min(
            ch["small_balance_excluded_cents"], total)
    for fc in masked["forecast"]["by_currency"].values():
        for w in fc["weeks"]:
            w["total_cents"] = w["scheduled_cents"] + w["expected_overdue_cents"]


# ----------------------------------------------------------------------- CLI
def _fmt_cents(c):
    sign = "-" if c < 0 else ""
    c = abs(c)
    return f"{sign}{c // 100:,}.{c % 100:02d}"


def findings_summary(report):
    findings = report["findings"]
    return {
        "fail": sum(1 for f in findings if f["severity"] == "fail" and not f["waived_by"]),
        "warn": sum(1 for f in findings if f["severity"] == "warn" and not f["waived_by"]),
        "waived": sum(1 for f in findings if f["waived_by"]),
        "codes": sorted({f["code"] for f in findings}),
    }


def _policy_line(policy):
    dso = policy["max_dso_days"] if policy["max_dso_days"] is not None else "none"
    return (f"policy: top1<={policy['concentration_top1_max_bps']}bps "
            f"top3<={policy['concentration_top3_max_bps']}bps "
            f"hhi<={policy['hhi_max']} "
            f"overdue<={policy['overdue_share_max_bps']}bps "
            f"void/written-off<={policy['void_written_off_share_max_bps']}bps of gross "
            f"small<={policy['small_balance_threshold_cents']}c "
            f"export-age<={policy['max_export_age_days']}d "
            f"terms-warn>{policy['terms_warn_days']}d "
            f"dso-max={dso} forecast={policy['forecast_weeks']}w")


def render_text(report, section):
    summary = findings_summary(report)
    codes = ",".join(summary["codes"]) if summary["codes"] else "none"
    lines = [f"Invoice Aging & Cashflow Guard v{VERSION}  as_of={report['as_of']}",
             f"Verdict: {report['verdict']}  findings: {summary['fail']} fail, "
             f"{summary['warn']} warn, {summary['waived']} waived; codes: {codes}",
             _policy_line(report["policy_effective"])]
    if section in ("check", "aging"):
        for cur in sorted(report["aging"]):
            a = report["aging"][cur]
            lines.append(f"\n[{cur}] outstanding {_fmt_cents(a['total_outstanding_cents'])} "
                         f"across {a['invoice_count']} invoice(s); overdue "
                         f"{_fmt_cents(a['overdue_cents'])}")
            for b in BUCKETS:
                bk = a["buckets"][b]
                share = "n/a" if bk["share_bps"] is None else f"{bk['share_bps'] / 100:.2f}%"
                lines.append(f"  {b:<10} {_fmt_cents(bk['amount_cents']):>14}  "
                             f"n={bk['invoice_count']:<4} share={share} "
                             f"(denominator {_fmt_cents(a['share_denominator_cents'])})")
            c = report["concentration"][cur]
            if c["hhi"] is not None:
                lines.append(f"  concentration: customers={c['customer_count']} "
                             f"top1={c['top1_share_bps'] / 100:.2f}% "
                             f"top3={c['top3_share_bps'] / 100:.2f}% HHI={c['hhi']}")
            d = report["dso"][cur]
            lines.append(f"  DSO: {d['dso_days'] + ' days' if d['computable'] else 'not computable — ' + d['reason']}")
            lc = a["lifecycle"]
            vw_share = ("n/a" if lc["void_written_off_share_bps"] is None
                        else f"{lc['void_written_off_share_bps'] / 100:.2f}%")
            lines.append(
                f"  lifecycle (face amounts): paid {_fmt_cents(lc['paid']['amount_cents'])} "
                f"(n={lc['paid']['invoice_count']}), void {_fmt_cents(lc['void']['amount_cents'])} "
                f"(n={lc['void']['invoice_count']}), written-off "
                f"{_fmt_cents(lc['written_off']['amount_cents'])} "
                f"(n={lc['written_off']['invoice_count']}); gross issued "
                f"{_fmt_cents(lc['gross_issued_cents'])}, void+written-off share {vw_share} of gross")
    if section in ("check", "forecast"):
        for cur in sorted(report["forecast"]["by_currency"]):
            fc = report["forecast"]["by_currency"][cur]
            lines.append(f"\n[{cur}] forecast ({fc['assumptions']})")
            for w in fc["weeks"]:
                lines.append(f"  week {w['week']} {w['from']}..{w['to']}: "
                             f"scheduled {_fmt_cents(w['scheduled_cents'])}, "
                             f"expected overdue {_fmt_cents(w['expected_overdue_cents'])}, "
                             f"total {_fmt_cents(w['total_cents'])}")
            lines.append(f"  unscheduled {_fmt_cents(fc['unscheduled_cents'])}; "
                         f"beyond horizon {_fmt_cents(fc['beyond_horizon_cents'])}")
    if section in ("check", "chase"):
        for cur in sorted(report["chase"]):
            ch = report["chase"][cur]
            if not ch["ranked"] and not ch["disputed_frozen"]:
                continue
            lines.append(f"\n[{cur}] chase priority")
            for e in ch["ranked"]:
                lines.append(f"  #{e['rank']} {e['invoice_id']} customer={e['customer_id']} "
                             f"{_fmt_cents(e['outstanding_cents'])} due {e['due_date']} "
                             f"({e['days_overdue']}d overdue) score={e['score']} "
                             f"{','.join(e['reason_codes'])}")
            for e in ch["disputed_frozen"]:
                lines.append(f"  FROZEN(disputed) {e['invoice_id']} "
                             f"{_fmt_cents(e['outstanding_cents'])}")
            if ch["small_balance_excluded_count"]:
                lines.append(f"  small balances excluded: {ch['small_balance_excluded_count']} "
                             f"({_fmt_cents(ch['small_balance_excluded_cents'])})")
    if section == "check":
        lines.append(f"\nVerdict: {report['verdict']}")
        for f in report["findings"]:
            tag = f" [waived by {f['waived_by']}]" if f["waived_by"] else ""
            lines.append(f"  {f['severity'].upper():<4} {f['code']}: {f['message']}{tag}")
        if not report["findings"]:
            lines.append("  no findings")
    return "\n".join(lines)


class _Parser(argparse.ArgumentParser):
    """Usage errors exit 1 (input/gate error), never 2 — 2 means
    PASS_WITH_WARNINGS and must not collide with a malformed invocation."""
    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        raise SystemExit(1)


def main(argv=None):
    parser = _Parser(prog="invoice_guard.py",
                     description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True,
                                parser_class=_Parser)
    for name in ("check", "aging", "forecast", "chase", "fingerprint", "validate"):
        sp = sub.add_parser(name)
        sp.add_argument("input", help="receivables JSON export path")
        sp.add_argument("--json", action="store_true", help="JSON output")
        sp.add_argument("--masked", action="store_true",
                        help="hash all ids in the report (check/aging/forecast/chase)")
        sp.add_argument("--salt", default=None,
                        help="masking salt (or env INVOICE_GUARD_SALT); never stored")
        sp.add_argument("--bucket-amounts", action="store_true",
                        help="with --masked: floor amounts to nearest 100.00 units")
    args = parser.parse_args(argv)
    masked = bool(args.masked or args.bucket_amounts)
    try:
        if masked and args.command in ("fingerprint", "validate"):
            # Fail closed instead of silently ignoring --masked.
            raise InputError([f"--masked/--bucket-amounts are not supported for "
                              f"{args.command} (nothing to mask); refusing to "
                              "silently ignore the flag"])
        salt = None
        if masked:
            salt = args.salt or os.environ.get("INVOICE_GUARD_SALT")
            if not salt:
                raise InputError(["--masked requires --salt or INVOICE_GUARD_SALT "
                                  "(refusing unsalted, reversible hashes)"])
        raw = load_file(args.input)
        if args.command == "fingerprint":
            print(fingerprint(raw))
            return 0
        norm = validate_data(raw)
        if args.command == "validate":
            msg = {"valid": True, "invoices": len(norm["invoices"]),
                   "payments": len(norm["payments"]),
                   "credit_notes": len(norm["credit_notes"])}
            print(json.dumps(msg, sort_keys=True) if args.json
                  else f"valid: {msg['invoices']} invoices, {msg['payments']} payments, "
                       f"{msg['credit_notes']} credit notes")
            return 0
        report = analyze(norm)
        if masked:
            report = mask_report(report, salt, bucket_amounts=args.bucket_amounts)
        if args.json:
            if args.command == "check":
                section = report
            else:
                # Section JSON always carries the verdict + findings
                # summary: a section is never caveat-free.
                payload = {"aging": {"aging": report["aging"],
                                     "concentration": report["concentration"],
                                     "dso": report["dso"]},
                           "forecast": report["forecast"],
                           "chase": report["chase"]}[args.command]
                section = {"verdict": report["verdict"],
                           "exit_code": report["exit_code"],
                           "findings_summary": findings_summary(report),
                           "section": payload}
            print(json.dumps(section, sort_keys=True, indent=2))
        else:
            print(render_text(report, args.command))
        # Section commands are display commands and exit 0 on success, but
        # their output always carries the verdict header/summary above;
        # only check's exit code encodes the verdict.
        return report["exit_code"] if args.command == "check" else 0
    except RecursionError:
        print("input error: input is nested too deeply", file=sys.stderr)
        return 1
    except InputError as exc:
        if masked and args.command not in ("fingerprint", "validate") \
                and not any("requires --salt" in e for e in exc.errors):
            # Under --masked, error details may echo raw ids/keys from the
            # input; emit only a generic code + count.
            if args.json:
                print(json.dumps({"valid": False,
                                  "errors": ["input-error (details suppressed "
                                             "under --masked)"],
                                  "error_count": len(exc.errors)},
                                 sort_keys=True), file=sys.stderr)
            else:
                print(f"input error: {len(exc.errors)} error(s) "
                      "(details suppressed under --masked)", file=sys.stderr)
        elif args.json:
            print(json.dumps({"valid": False, "errors": exc.errors}, sort_keys=True),
                  file=sys.stderr)
        else:
            for e in exc.errors:
                print(f"input error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
