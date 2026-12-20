#!/usr/bin/env python3
"""Discount & Margin Pricing Guard.

Audit a price-book / quote JSON export offline, before quotes go out or a
price book publishes. Read-only, stdlib only, no network, no API keys.
Money is integer cents, percentages are integer basis points (bps), and
currencies are never mixed or converted: every total is per currency.

Deterministic effective-price rule (per quote line, per unit):
  1. start from the quantity-tier unit price (highest tier whose min_qty
     is <= quantity; the list price when no tier applies),
  2. apply percent promotions in the order declared on the line, each
     step subtracting floor(price * value_bps / 10000),
  3. apply fixed-amount promotions (per unit) in declared order,
  4. floor at 0 after every step.
All rounding is floor, per step, so the effective price is reproducible
to the cent from the export alone.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import date

VERSION = "1.1.0"
MAX_FILE_BYTES = 5_000_000
MAX_PRODUCTS = 5_000
MAX_PROMOTIONS = 5_000
MAX_QUOTES = 10_000
MAX_PRICES_PER_PRODUCT = 50
MAX_TIERS_PER_PRICE = 50
MAX_LINES_PER_QUOTE = 200
MAX_PROMOS_PER_LINE = 20
MAX_WAIVERS = 5_000
MAX_CENTS = 10 ** 15
MAX_QUANTITY = 1_000_000
WAIVER_MAX_DAYS = 180

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# Finding subjects are slash-joined id/currency components (plus synthetic
# labels and tier-<min_qty>). No whitespace or control characters anywhere.
SUBJECT_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SECRET_KEY_RE = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|private[_-]?key|credential|auth)",
    re.IGNORECASE,
)

# Built-in policy limits. Export policy may tighten, never weaken past these.
POLICY_DEFAULTS = {
    "min_margin_bps": 1000,               # 10% minimum margin on effective price
    "max_total_discount_bps": 4000,       # 40% max discount vs list
    "approval_required_above_bps": 1500,  # approval above 15% quote discount
    "senior_approval_above_bps": 3000,    # senior approval above 30%
    "channel_parity_tolerance_bps": 500,  # 5% cross-channel list-price spread
    "max_price_book_age_days": 30,
    "max_quote_age_days": 30,             # quote older than this vs as_of warns
}
# (hard_floor_or_cap, direction) direction "min": value must be >= limit
# (lower weakens); "max": value must be <= limit (higher weakens).
POLICY_HARD_LIMITS = {
    "min_margin_bps": (500, "min"),
    "max_total_discount_bps": (7000, "max"),
    "approval_required_above_bps": (4000, "max"),
    "senior_approval_above_bps": (6000, "max"),
    "channel_parity_tolerance_bps": (2000, "max"),
    "max_price_book_age_days": (90, "max"),
    "max_quote_age_days": (90, "max"),
}
POLICY_RANGES = {
    "min_margin_bps": (0, 9000),
    "max_total_discount_bps": (0, 10000),
    "approval_required_above_bps": (0, 10000),
    "senior_approval_above_bps": (0, 10000),
    "channel_parity_tolerance_bps": (0, 10000),
    "max_price_book_age_days": (0, 3650),
    "max_quote_age_days": (0, 3650),
}

NON_WAIVABLE = {
    "below-cost",
    "policy-weakening",
    "policy-incoherent",
    "self-approval",
    "effective-price-mismatch",
    "line-total-mismatch",
    "waiver-invalid",
    "waiver-expired",
    "waiver-unused",
}
WAIVER_REASONS = {
    "strategic-account", "clearance", "contract-commitment",
    "competitive-match", "launch-promotion", "documented-exception",
}
FINDING_CODES = {
    "below-cost", "below-min-margin", "margin-not-computable",
    "discount-over-cap", "policy-weakening", "policy-incoherent",
    "missing-approval",
    "senior-approval-required", "self-approval", "approval-expired",
    "approval-after-quote", "promo-expired", "promo-not-started",
    "promo-ineligible-product", "promo-ineligible-channel",
    "promo-ineligible-currency", "promo-not-stackable",
    "promo-redemptions-exceeded", "promo-min-subtotal-not-met",
    "promo-eligible-unknown-product", "promo-eligible-unknown-channel",
    "promo-eligible-unknown-currency", "promo-unused-expired",
    "tier-price-increase", "tier-total-cliff", "tier-gap",
    "tier-above-list", "channel-parity", "tax-inconsistent",
    "tax-incomplete", "stale-price-book", "future-price-book",
    "future-quote", "stale-quote",
    "effective-price-mismatch", "line-total-mismatch",
    "zero-price", "waiver-invalid", "waiver-expired", "waiver-unused",
    "empty-export",
}


class InputError(Exception):
    """Malformed export: fail closed, exit 1, no verdict."""


# --------------------------------------------------------------------------
# Strict validation helpers
# --------------------------------------------------------------------------

def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _check_keys(obj, allowed, required, where):
    if not isinstance(obj, dict):
        raise InputError(f"{where}: must be an object")
    for k in obj:
        if SECRET_KEY_RE.search(k):
            raise InputError(f"{where}: secret-like key {k!r} is not allowed in an export")
        if k not in allowed:
            raise InputError(f"{where}: unknown key {k!r}")
    for k in required:
        if k not in obj:
            raise InputError(f"{where}: missing required key {k!r}")


def _int(obj, key, where, lo, hi, required=True, default=None):
    if key not in obj:
        if required:
            raise InputError(f"{where}: missing required key {key!r}")
        return default
    v = obj[key]
    if not _is_int(v):
        raise InputError(f"{where}.{key}: must be an integer, got {type(v).__name__}")
    if not (lo <= v <= hi):
        raise InputError(f"{where}.{key}: {v} outside allowed range {lo}..{hi}")
    return v


def _id(obj, key, where, required=True, default=None):
    if key not in obj:
        if required:
            raise InputError(f"{where}: missing required key {key!r}")
        return default
    v = obj[key]
    if not isinstance(v, str) or not ID_RE.fullmatch(v) or "@" in v:
        raise InputError(
            f"{where}.{key}: must be an opaque id matching {ID_RE.pattern} "
            "(no emails, spaces, or names)")
    return v


def _currency(obj, key, where, required=True, default=None):
    if key not in obj:
        if required:
            raise InputError(f"{where}: missing required key {key!r}")
        return default
    v = obj[key]
    if not isinstance(v, str) or not CURRENCY_RE.fullmatch(v):
        raise InputError(f"{where}.{key}: must be an uppercase 3-letter currency code")
    return v


def _date(obj, key, where, required=True, default=None):
    if key not in obj:
        if required:
            raise InputError(f"{where}: missing required key {key!r}")
        return default
    v = obj[key]
    if not isinstance(v, str) or not DATE_RE.fullmatch(v):
        raise InputError(f"{where}.{key}: must be an ISO date YYYY-MM-DD (no datetimes)")
    try:
        d = date.fromisoformat(v)
    except ValueError:
        raise InputError(f"{where}.{key}: not a real calendar date: {v!r}")
    if not (2000 <= d.year <= 2100):
        raise InputError(f"{where}.{key}: year outside 2000..2100")
    return d


def _bool(obj, key, where, required=True, default=None):
    if key not in obj:
        if required:
            raise InputError(f"{where}: missing required key {key!r}")
        return default
    v = obj[key]
    if not isinstance(v, bool):
        raise InputError(f"{where}.{key}: must be true or false")
    return v


def _list(obj, key, where, max_len, required=True, default=None):
    if key not in obj:
        if required:
            raise InputError(f"{where}: missing required key {key!r}")
        return default
    v = obj[key]
    if not isinstance(v, list):
        raise InputError(f"{where}.{key}: must be an array")
    if len(v) > max_len:
        raise InputError(f"{where}.{key}: {len(v)} items exceeds cap {max_len}")
    return v


def _id_list(obj, key, where, max_len=1000):
    """Optional list of opaque ids; absent means 'all' (None).

    Null is never accepted for an optional field anywhere in the schema:
    omit the key instead. Explicit types only, consistently.
    """
    if key not in obj:
        return None
    v = obj[key]
    if not isinstance(v, list) or len(v) > max_len:
        raise InputError(f"{where}.{key}: must be an array of ids "
                         "(omit the key instead of using null)")
    out = []
    for i, item in enumerate(v):
        if not isinstance(item, str) or not ID_RE.fullmatch(item) or "@" in item:
            raise InputError(f"{where}.{key}[{i}]: must be an opaque id")
        out.append(item)
    if len(set(out)) != len(out):
        raise InputError(f"{where}.{key}: duplicate ids")
    return out


def _currency_list(obj, key, where):
    if key not in obj:
        return None
    v = obj[key]
    if not isinstance(v, list) or len(v) > 100:
        raise InputError(f"{where}.{key}: must be an array of currency codes "
                         "(omit the key instead of using null)")
    for i, item in enumerate(v):
        if not isinstance(item, str) or not CURRENCY_RE.fullmatch(item):
            raise InputError(f"{where}.{key}[{i}]: must be an uppercase 3-letter code")
    if len(set(v)) != len(v):
        raise InputError(f"{where}.{key}: duplicate currencies")
    return list(v)


def _no_dup_object(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise InputError(f"duplicate JSON key {k!r}")
        obj[k] = v
    return obj


def load_export(path: str) -> dict:
    try:
        size = os.path.getsize(path)
    except OSError as e:
        raise InputError(f"cannot read input file: {e.strerror or e}")
    if size > MAX_FILE_BYTES:
        raise InputError(f"input file {size} bytes exceeds cap {MAX_FILE_BYTES}")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        raise InputError(f"cannot read input file: {e}")
    try:
        data = json.loads(text, object_pairs_hook=_no_dup_object)
    except InputError:
        raise
    except json.JSONDecodeError as e:
        raise InputError(f"invalid JSON: {e.msg} at line {e.lineno}")
    except RecursionError:
        # Hostile nesting (e.g. 10,000-deep arrays): clean input error,
        # never a traceback (which would also bypass --masked scrubbing).
        raise InputError("invalid JSON: nesting too deep")
    except ValueError:
        # e.g. an integer literal beyond Python's digit limit. Never echo
        # the literal back.
        raise InputError("invalid JSON: numeric literal too large or "
                         "invalid value")
    try:
        return validate(data)
    except RecursionError:
        raise InputError("invalid export: nesting too deep")
    except ValueError:
        raise InputError("invalid export: value out of representable range")


def validate(data) -> dict:
    """Validate the whole export; return a normalized internal model.

    Structural integrity problems (duplicate ids, unknown references,
    channel/currency mismatches, unsorted/duplicate tier thresholds) are
    input errors: the export cannot be audited honestly, so no verdict.
    """
    _check_keys(data,
                {"schema_version", "as_of", "price_book_updated_at",
                 "products", "promotions", "quotes", "policy", "waivers"},
                {"schema_version", "as_of", "price_book_updated_at",
                 "products", "promotions", "quotes"},
                "export")
    if data["schema_version"] != 1 or not _is_int(data["schema_version"]):
        raise InputError("export.schema_version: must be the integer 1")
    model = {
        "as_of": _date(data, "as_of", "export"),
        "price_book_updated_at": _date(data, "price_book_updated_at", "export"),
        "products": {}, "promotions": {}, "quotes": [],
        "policy_raw": {}, "senior_approver_ids": [], "waivers": [],
    }

    # ---- products -------------------------------------------------------
    for i, p in enumerate(_list(data, "products", "export", MAX_PRODUCTS)):
        where = f"products[{i}]"
        _check_keys(p, {"id", "cost_cents", "cost_currency", "prices"},
                    {"id", "cost_cents", "cost_currency", "prices"}, where)
        pid = _id(p, "id", where)
        if pid in model["products"]:
            raise InputError(f"{where}: duplicate product id {pid!r}")
        prices = []
        seen_channel_currency = set()
        for j, pr in enumerate(_list(p, "prices", where, MAX_PRICES_PER_PRODUCT)):
            w = f"{where}.prices[{j}]"
            _check_keys(pr, {"channel", "currency", "list_price_cents", "tiers",
                             "tax_inclusive", "tax_bps", "declared_net_cents",
                             "declared_gross_cents"},
                        {"channel", "currency", "list_price_cents"}, w)
            channel = _id(pr, "channel", w)
            currency = _currency(pr, "currency", w)
            if (channel, currency) in seen_channel_currency:
                raise InputError(f"{w}: duplicate price for channel/currency")
            seen_channel_currency.add((channel, currency))
            tiers = []
            prev_min = 0
            for k, t in enumerate(_list(pr, "tiers", w, MAX_TIERS_PER_PRICE,
                                        required=False, default=[])):
                tw = f"{w}.tiers[{k}]"
                _check_keys(t, {"min_qty", "unit_price_cents"},
                            {"min_qty", "unit_price_cents"}, tw)
                min_qty = _int(t, "min_qty", tw, 1, MAX_QUANTITY)
                if min_qty <= prev_min:
                    raise InputError(
                        f"{tw}: tier min_qty values must be strictly increasing "
                        "(duplicate or unsorted thresholds are rejected)")
                prev_min = min_qty
                tiers.append({
                    "min_qty": min_qty,
                    "unit_price_cents": _int(t, "unit_price_cents", tw, 0, MAX_CENTS),
                })
            prices.append({
                "channel": channel, "currency": currency,
                "list_price_cents": _int(pr, "list_price_cents", w, 0, MAX_CENTS),
                "tiers": tiers,
                "tax_inclusive": _bool(pr, "tax_inclusive", w, required=False),
                "tax_bps": _int(pr, "tax_bps", w, 0, 10000, required=False),
                "declared_net_cents": _int(pr, "declared_net_cents", w, 0,
                                           MAX_CENTS, required=False),
                "declared_gross_cents": _int(pr, "declared_gross_cents", w, 0,
                                             MAX_CENTS, required=False),
            })
        if not prices:
            raise InputError(f"{where}: product must have at least one price")
        model["products"][pid] = {
            "id": pid,
            "cost_cents": _int(p, "cost_cents", where, 0, MAX_CENTS),
            "cost_currency": _currency(p, "cost_currency", where),
            "prices": prices,
        }

    # ---- promotions -----------------------------------------------------
    for i, pr in enumerate(_list(data, "promotions", "export", MAX_PROMOTIONS)):
        where = f"promotions[{i}]"
        _check_keys(pr, {"id", "kind", "value_bps", "amount_cents", "currency",
                         "starts_on", "ends_on", "stackable",
                         "eligible_product_ids", "eligible_channels",
                         "eligible_currencies", "max_redemptions",
                         "prior_redemptions", "min_subtotal_cents",
                         "min_subtotal_currency"},
                    {"id", "kind", "starts_on", "ends_on", "stackable"}, where)
        pid = _id(pr, "id", where)
        if pid in model["promotions"]:
            raise InputError(f"{where}: duplicate promotion id {pid!r}")
        kind = pr["kind"]
        if kind not in ("percent", "fixed"):
            raise InputError(f"{where}.kind: must be 'percent' or 'fixed'")
        promo = {
            "id": pid, "kind": kind,
            "starts_on": _date(pr, "starts_on", where),
            "ends_on": _date(pr, "ends_on", where),
            "stackable": _bool(pr, "stackable", where),
            "eligible_product_ids": _id_list(pr, "eligible_product_ids", where),
            "eligible_channels": _id_list(pr, "eligible_channels", where),
            "eligible_currencies": _currency_list(pr, "eligible_currencies", where),
            "max_redemptions": _int(pr, "max_redemptions", where, 0,
                                    10 ** 9, required=False),
            "prior_redemptions": _int(pr, "prior_redemptions", where, 0,
                                      10 ** 9, required=False, default=0),
            "min_subtotal_cents": _int(pr, "min_subtotal_cents", where, 0,
                                       MAX_CENTS, required=False),
            "min_subtotal_currency": _currency(pr, "min_subtotal_currency",
                                              where, required=False),
            "value_bps": None, "amount_cents": None, "currency": None,
        }
        if promo["ends_on"] < promo["starts_on"]:
            raise InputError(f"{where}: ends_on is before starts_on")
        if kind == "percent":
            promo["value_bps"] = _int(pr, "value_bps", where, 0, 10000)
            if "amount_cents" in pr or "currency" in pr:
                raise InputError(f"{where}: percent promotion must not carry "
                                 "amount_cents/currency")
        else:
            promo["amount_cents"] = _int(pr, "amount_cents", where, 0, MAX_CENTS)
            promo["currency"] = _currency(pr, "currency", where)
            if "value_bps" in pr:
                raise InputError(f"{where}: fixed promotion must not carry value_bps")
        if (promo["min_subtotal_cents"] is None) != (promo["min_subtotal_currency"] is None):
            raise InputError(f"{where}: min_subtotal_cents and "
                             "min_subtotal_currency must appear together")
        model["promotions"][pid] = promo

    # ---- quotes ---------------------------------------------------------
    seen_quotes = set()
    for i, q in enumerate(_list(data, "quotes", "export", MAX_QUOTES)):
        where = f"quotes[{i}]"
        _check_keys(q, {"id", "customer_id", "date", "channel", "currency",
                        "requester_id", "lines", "approval"},
                    {"id", "customer_id", "date", "channel", "currency",
                     "requester_id", "lines"}, where)
        qid = _id(q, "id", where)
        if qid in seen_quotes:
            raise InputError(f"{where}: duplicate quote id {qid!r}")
        seen_quotes.add(qid)
        quote = {
            "id": qid,
            "customer_id": _id(q, "customer_id", where),
            "date": _date(q, "date", where),
            "channel": _id(q, "channel", where),
            "currency": _currency(q, "currency", where),
            "requester_id": _id(q, "requester_id", where),
            "lines": [], "approval": None,
        }
        if "approval" in q:
            a = q["approval"]
            aw = f"{where}.approval"
            _check_keys(a, {"approver_id", "approved_on", "expires_on"},
                        {"approver_id", "approved_on", "expires_on"}, aw)
            quote["approval"] = {
                "approver_id": _id(a, "approver_id", aw),
                "approved_on": _date(a, "approved_on", aw),
                "expires_on": _date(a, "expires_on", aw),
            }
        raw_lines = _list(q, "lines", where, MAX_LINES_PER_QUOTE)
        if not raw_lines:
            raise InputError(f"{where}: quote must have at least one line")
        for j, ln in enumerate(raw_lines):
            w = f"{where}.lines[{j}]"
            _check_keys(ln, {"product_id", "quantity", "promotion_ids",
                             "declared_effective_unit_price_cents",
                             "declared_line_total_cents"},
                        {"product_id", "quantity"}, w)
            product_id = _id(ln, "product_id", w)
            if product_id not in model["products"]:
                raise InputError(f"{w}: unknown product_id {product_id!r}")
            promo_ids = _id_list(ln, "promotion_ids", w,
                                 max_len=MAX_PROMOS_PER_LINE) or []
            for promo_id in promo_ids:
                if promo_id not in model["promotions"]:
                    raise InputError(f"{w}: unknown promotion_id {promo_id!r}")
            product = model["products"][product_id]
            price = next((x for x in product["prices"]
                          if x["channel"] == quote["channel"]
                          and x["currency"] == quote["currency"]), None)
            if price is None:
                raise InputError(
                    f"{w}: product {product_id!r} has no price for channel "
                    f"{quote['channel']!r} in {quote['currency']} "
                    "(unknown channel or currency mismatch)")
            quote["lines"].append({
                "product_id": product_id,
                "quantity": _int(ln, "quantity", w, 1, MAX_QUANTITY),
                "promotion_ids": promo_ids,
                "declared_effective_unit_price_cents": _int(
                    ln, "declared_effective_unit_price_cents", w, 0, MAX_CENTS,
                    required=False),
                "declared_line_total_cents": _int(
                    ln, "declared_line_total_cents", w, 0, MAX_CENTS * MAX_QUANTITY,
                    required=False),
            })
        model["quotes"].append(quote)

    # ---- policy ---------------------------------------------------------
    # Present-but-not-an-object (false / 0 / null / "x" / []) is an input
    # error, never a silent default. Omit the key for defaults.
    policy = data["policy"] if "policy" in data else {}
    _check_keys(policy, set(POLICY_DEFAULTS) | {"senior_approver_ids"},
                set(), "policy")
    for key, (lo, hi) in POLICY_RANGES.items():
        if key in policy:
            model["policy_raw"][key] = _int(policy, key, "policy", lo, hi)
    model["senior_approver_ids"] = _id_list(policy, "senior_approver_ids",
                                            "policy") or []

    # ---- waivers --------------------------------------------------------
    for i, wv in enumerate(_list(data, "waivers", "export", MAX_WAIVERS,
                                 required=False, default=[])):
        where = f"waivers[{i}]"
        _check_keys(wv, {"id", "code", "subject_id", "requester_id",
                         "approver_id", "reason_code", "expires_on"},
                    {"id", "code", "subject_id", "requester_id",
                     "approver_id", "reason_code", "expires_on"}, where)
        code = wv["code"]
        if not isinstance(code, str) or code not in FINDING_CODES:
            raise InputError(f"{where}.code: unknown finding code {code!r}")
        reason = wv["reason_code"]
        if reason not in WAIVER_REASONS:
            raise InputError(f"{where}.reason_code: must be one of "
                             f"{sorted(WAIVER_REASONS)} (no free text)")
        subject = wv["subject_id"]
        if not isinstance(subject, str) or len(subject) > 200 \
                or not SUBJECT_RE.fullmatch(subject):
            raise InputError(f"{where}.subject_id: must be an exact finding "
                             "subject id (slash-joined id components; no "
                             "whitespace, control characters, or emails)")
        model["waivers"].append({
            "id": _id(wv, "id", where), "code": code, "subject_id": subject,
            "requester_id": _id(wv, "requester_id", where),
            "approver_id": _id(wv, "approver_id", where),
            "reason_code": reason,
            "expires_on": _date(wv, "expires_on", where),
        })
    waiver_ids = [w["id"] for w in model["waivers"]]
    if len(set(waiver_ids)) != len(waiver_ids):
        raise InputError("waivers: duplicate waiver ids")
    return model


# --------------------------------------------------------------------------
# Pricing math (integer cents / bps only)
# --------------------------------------------------------------------------

def tier_unit_price(price: dict, quantity: int) -> int:
    """Unit price from the highest tier with min_qty <= quantity, else list."""
    unit = price["list_price_cents"]
    for tier in price["tiers"]:
        if quantity >= tier["min_qty"]:
            unit = tier["unit_price_cents"]
        else:
            break
    return unit


def effective_unit_price(price: dict, quantity: int, promos: list,
                         currency: str) -> int:
    """Recompute the effective unit price with the documented stacking order.

    Percent promotions in declared order (floor per step), then fixed
    promotions in declared order (per unit, floored at 0). A fixed
    promotion in another currency cannot be applied (never converted);
    the caller flags it as ineligible. Invalid-but-applied promotions
    (expired, ineligible) still count here: the recomputation mirrors
    what the customer would actually be charged, and validity is flagged
    separately.
    """
    unit = tier_unit_price(price, quantity)
    for promo in promos:
        if promo["kind"] == "percent":
            unit -= (unit * promo["value_bps"]) // 10000
            unit = max(unit, 0)
    for promo in promos:
        if promo["kind"] == "fixed" and promo["currency"] == currency:
            unit = max(unit - promo["amount_cents"], 0)
    return unit


def margin_bps(effective_cents: int, cost_cents: int):
    """Margin on selling price in bps, or None when not computable.

    Not computable when cost is 0 (margin would be a meaningless 100%)
    or the effective price is 0 with zero cost. Negative margins floor
    toward negative infinity via integer floor division, documented.
    """
    if cost_cents == 0 or effective_cents == 0:
        return None
    return ((effective_cents - cost_cents) * 10000) // effective_cents


def min_price_for_margin(cost_cents: int, min_margin_bps: int) -> int:
    """Smallest unit price whose margin is >= min_margin_bps (ceil)."""
    if cost_cents == 0:
        return 0
    denom = 10000 - min_margin_bps
    return -(-(cost_cents * 10000) // denom)


def discount_bps(list_total: int, effective_total: int):
    """Reported discount bps, floored. Threshold decisions do NOT use this
    floored value (that would grant <1bp of slack over every cap); they use
    the exact cross-multiplied comparisons below."""
    if list_total == 0:
        return None
    return ((list_total - effective_total) * 10000) // list_total


def discount_exceeds(list_total: int, effective_total: int,
                     threshold_bps: int) -> bool:
    """Exact: (list - effective) / list > threshold_bps / 10000, with no
    floored-bps slack. Exactly at the threshold does not exceed it."""
    return list_total > 0 and \
        (list_total - effective_total) * 10000 > threshold_bps * list_total


def margin_below(price_cents: int, cost_cents: int,
                 min_margin_bps: int) -> bool:
    """Exact: (price - cost) / price < min_margin_bps / 10000."""
    return price_cents > 0 and \
        (price_cents - cost_cents) * 10000 < min_margin_bps * price_cents


def spread_exceeds(lo: int, hi: int, tolerance_bps: int) -> bool:
    """Exact channel-parity spread comparison, no floored-bps slack."""
    if lo == 0:
        return hi > 0 and tolerance_bps < 10000
    return (hi - lo) * 10000 > tolerance_bps * lo


def _normalize_person(pid: str) -> str:
    return re.sub(r"[^a-z0-9]", "", pid.lower())


class Finding:
    __slots__ = ("code", "severity", "subject_id", "currency", "message",
                 "money_at_risk_cents", "waived", "waived_by",
                 "synthetic_subject")

    def __init__(self, code, severity, subject_id, message,
                 currency=None, money_at_risk_cents=0,
                 synthetic_subject=False):
        self.code = code
        self.severity = severity  # "FAIL" or "WARN"
        self.subject_id = subject_id
        self.currency = currency
        self.message = message
        self.money_at_risk_cents = money_at_risk_cents
        self.waived = False
        self.waived_by = None
        # True only for tool-generated labels (policy / price_book /
        # export), distinguished structurally — never by string match — so
        # a user id that happens to equal one of those words is still
        # masked like every other id.
        self.synthetic_subject = synthetic_subject

    def to_dict(self, mask=None):
        if mask:
            return {
                "code": self.code, "severity": self.severity,
                "subject_id": mask(self.subject_id, self.synthetic_subject),
                "currency": self.currency,
                "message": self.code,
                "money_at_risk_cents": self.money_at_risk_cents,
                "waived": self.waived,
                "waived_by": mask(self.waived_by) if self.waived_by else None,
            }
        return {
            "code": self.code, "severity": self.severity,
            "subject_id": self.subject_id, "currency": self.currency,
            "message": self.message,
            "money_at_risk_cents": self.money_at_risk_cents,
            "waived": self.waived, "waived_by": self.waived_by,
        }


def effective_policy(model, findings):
    policy = dict(POLICY_DEFAULTS)
    for key, value in model["policy_raw"].items():
        limit, direction = POLICY_HARD_LIMITS[key]
        weakens = value < limit if direction == "min" else value > limit
        if weakens:
            findings.append(Finding(
                "policy-weakening", "FAIL", "policy",
                f"policy {key}={value} weakens past the built-in "
                f"{'floor' if direction == 'min' else 'cap'} {limit}; "
                f"clamped to {limit}", synthetic_subject=True))
            policy[key] = limit
        else:
            policy[key] = value
    if policy["senior_approval_above_bps"] < \
            policy["approval_required_above_bps"]:
        # Incoherent tiers: the senior threshold sits below the ordinary
        # approval threshold. Flagged (non-waivable) regardless of whether
        # senior approvers are configured, and the senior check itself is
        # applied independently of the approval threshold either way.
        findings.append(Finding(
            "policy-incoherent", "FAIL", "policy",
            f"senior_approval_above_bps="
            f"{policy['senior_approval_above_bps']} is below "
            f"approval_required_above_bps="
            f"{policy['approval_required_above_bps']}; approval tiers must "
            "be ordered (senior >= approval). Non-waivable.",
            synthetic_subject=True))
    return policy


def audit(model) -> dict:
    findings = []
    policy = effective_policy(model, findings)
    as_of = model["as_of"]

    # ---- price-book freshness ------------------------------------------
    age = (as_of - model["price_book_updated_at"]).days
    if age < 0:
        findings.append(Finding(
            "future-price-book", "FAIL", "price_book",
            f"price_book_updated_at is {-age} day(s) after as_of",
            synthetic_subject=True))
    elif age > max(2 * policy["max_price_book_age_days"],
                   policy["max_price_book_age_days"] + 1):
        findings.append(Finding(
            "stale-price-book", "FAIL", "price_book",
            f"price book is {age} days old, beyond twice the policy max "
            f"{policy['max_price_book_age_days']} days",
            synthetic_subject=True))
    elif age > policy["max_price_book_age_days"]:
        findings.append(Finding(
            "stale-price-book", "WARN", "price_book",
            f"price book is {age} days old, beyond policy max "
            f"{policy['max_price_book_age_days']} days",
            synthetic_subject=True))

    if not model["products"] and not model["quotes"]:
        findings.append(Finding(
            "empty-export", "WARN", "export",
            "export has no products and no quotes; nothing was audited",
            synthetic_subject=True))

    # ---- product-level checks: margin, tiers, parity, tax, zero price --
    parity_pairs = 0
    parity_bad = 0
    tax_checked = 0
    price_points_checked = 0
    price_points_below_cost = 0
    price_points_below_min_margin = 0
    price_points_not_computable = 0
    for product in model["products"].values():
        pid = product["id"]
        by_currency = {}
        for price in product["prices"]:
            subj = f"{pid}/{price['channel']}/{price['currency']}"
            if price["list_price_cents"] == 0:
                findings.append(Finding(
                    "zero-price", "WARN", subj,
                    "list price is 0 cents", currency=price["currency"]))
            # Product-level margin: every list price and every tier price
            # is checked against cost, quoted or not — a price book that
            # publishes below cost must not pass just because no quote
            # touches the product yet. Subjects: list price uses the price
            # subject; a tier uses <price subject>/tier-<min_qty>, so
            # waivers scope to exactly one price point. Money at risk here
            # is the per-unit shortfall (no quantity is known).
            points = [(subj, "list price", price["list_price_cents"])] + [
                (f"{subj}/tier-{t['min_qty']}",
                 f"tier min_qty={t['min_qty']} unit price",
                 t["unit_price_cents"]) for t in price["tiers"]]
            price_points_checked += len(points)
            if product["cost_currency"] != price["currency"] \
                    or product["cost_cents"] == 0:
                price_points_not_computable += len(points)
                reason = (f"cost currency {product['cost_currency']} != "
                          f"price currency {price['currency']}"
                          if product["cost_currency"] != price["currency"]
                          else "cost is 0")
                findings.append(Finding(
                    "margin-not-computable", "WARN", subj,
                    f"{reason}; margin not computable for the list price "
                    f"and {len(points) - 1} tier price(s) "
                    "(currencies are never converted; zero cost is not "
                    "treated as infinite margin)",
                    currency=price["currency"]))
            else:
                cost = product["cost_cents"]
                for psubj, label, cents in points:
                    if cents < cost:
                        price_points_below_cost += 1
                        findings.append(Finding(
                            "below-cost", "FAIL", psubj,
                            f"{label} {cents} is below cost {cost} "
                            f"{price['currency']} (per-unit shortfall "
                            f"{cost - cents} cents); non-waivable",
                            currency=price["currency"],
                            money_at_risk_cents=cost - cents))
                    elif margin_below(cents, cost,
                                      policy["min_margin_bps"]):
                        price_points_below_min_margin += 1
                        floor_price = min_price_for_margin(
                            cost, policy["min_margin_bps"])
                        findings.append(Finding(
                            "below-min-margin", "FAIL", psubj,
                            f"{label} {cents} {price['currency']} has "
                            f"margin {margin_bps(cents, cost)} bps, below "
                            f"policy minimum {policy['min_margin_bps']} "
                            f"bps (cost {cost}, per-unit shortfall "
                            f"{max(floor_price - cents, 0)} cents)",
                            currency=price["currency"],
                            money_at_risk_cents=max(floor_price - cents, 0)))
            tiers = price["tiers"]
            if tiers and tiers[0]["min_qty"] > 1:
                findings.append(Finding(
                    "tier-gap", "WARN", subj,
                    f"first tier starts at qty {tiers[0]['min_qty']}; "
                    "smaller quantities fall back to list price",
                    currency=price["currency"]))
            prev = None
            for tier in tiers:
                if tier["unit_price_cents"] > price["list_price_cents"]:
                    findings.append(Finding(
                        "tier-above-list", "FAIL", subj,
                        f"tier min_qty={tier['min_qty']} unit price "
                        f"{tier['unit_price_cents']} exceeds list price "
                        f"{price['list_price_cents']}",
                        currency=price["currency"]))
                if prev is None and tier["min_qty"] > 1:
                    # List -> first-tier boundary: quantities below the
                    # first tier pay list, so the cliff check applies
                    # against the list price too.
                    total_at = tier["min_qty"] * tier["unit_price_cents"]
                    total_before = (tier["min_qty"] - 1) \
                        * price["list_price_cents"]
                    if total_at < total_before:
                        findings.append(Finding(
                            "tier-total-cliff", "WARN", subj,
                            f"buying {tier['min_qty']} at the first tier "
                            f"costs {total_at} total, less than "
                            f"{tier['min_qty'] - 1} at list price "
                            f"{total_before}; customers can game the cliff",
                            currency=price["currency"],
                            money_at_risk_cents=total_before - total_at))
                if prev is not None:
                    if tier["unit_price_cents"] > prev["unit_price_cents"]:
                        findings.append(Finding(
                            "tier-price-increase", "FAIL", subj,
                            f"unit price rises from {prev['unit_price_cents']} "
                            f"(min_qty={prev['min_qty']}) to "
                            f"{tier['unit_price_cents']} "
                            f"(min_qty={tier['min_qty']}); tiers must be "
                            "non-increasing", currency=price["currency"]))
                    total_at = tier["min_qty"] * tier["unit_price_cents"]
                    total_before = (tier["min_qty"] - 1) * prev["unit_price_cents"]
                    if total_at < total_before:
                        findings.append(Finding(
                            "tier-total-cliff", "WARN", subj,
                            f"buying {tier['min_qty']} costs {total_at} total, "
                            f"less than {tier['min_qty'] - 1} at "
                            f"{total_before}; customers can game the cliff",
                            currency=price["currency"],
                            money_at_risk_cents=total_before - total_at))
                prev = tier
            # tax consistency (only when fields supplied; never assumed)
            tax_fields = [price["tax_inclusive"], price["tax_bps"],
                          price["declared_net_cents"],
                          price["declared_gross_cents"]]
            if any(v is not None for v in tax_fields):
                if price["tax_inclusive"] is None or price["tax_bps"] is None \
                        or (price["declared_net_cents"] is None
                            and price["declared_gross_cents"] is None):
                    findings.append(Finding(
                        "tax-incomplete", "WARN", subj,
                        "partial tax fields supplied; tax consistency "
                        "cannot be checked", currency=price["currency"]))
                else:
                    tax_checked += 1
                    lst, tb = price["list_price_cents"], price["tax_bps"]
                    if price["tax_inclusive"]:
                        gross = lst
                        net = (gross * 10000) // (10000 + tb)
                    else:
                        net = lst
                        gross = net + (net * tb) // 10000
                    bad = []
                    if price["declared_net_cents"] is not None \
                            and price["declared_net_cents"] != net:
                        bad.append(f"declared net {price['declared_net_cents']} "
                                   f"!= recomputed {net}")
                    if price["declared_gross_cents"] is not None \
                            and price["declared_gross_cents"] != gross:
                        bad.append(f"declared gross "
                                   f"{price['declared_gross_cents']} != "
                                   f"recomputed {gross}")
                    if bad:
                        findings.append(Finding(
                            "tax-inconsistent", "FAIL", subj,
                            f"tax_bps={tb} inclusive={price['tax_inclusive']}: "
                            + "; ".join(bad), currency=price["currency"]))
            by_currency.setdefault(price["currency"], []).append(price)
        for currency, prices in by_currency.items():
            for i in range(len(prices)):
                for j in range(i + 1, len(prices)):
                    a, b = prices[i], prices[j]
                    parity_pairs += 1
                    lo = min(a["list_price_cents"], b["list_price_cents"])
                    hi = max(a["list_price_cents"], b["list_price_cents"])
                    if lo == 0:
                        spread = None if hi == 0 else 10000
                    else:
                        spread = ((hi - lo) * 10000) // lo
                    if spread_exceeds(
                            lo, hi,
                            policy["channel_parity_tolerance_bps"]):
                        parity_bad += 1
                        findings.append(Finding(
                            "channel-parity", "WARN",
                            f"{pid}/{currency}",
                            f"list price {a['channel']}={a['list_price_cents']} "
                            f"vs {b['channel']}={b['list_price_cents']} "
                            f"{currency}: spread {spread} bps beyond tolerance "
                            f"{policy['channel_parity_tolerance_bps']} bps",
                            currency=currency))

    # ---- quote / line checks --------------------------------------------
    per_currency = {}
    total_lines = 0
    promo_line_uses = {}
    for quote in model["quotes"]:
        qid, currency = quote["id"], quote["currency"]
        bucket = per_currency.setdefault(currency, {
            "currency": currency, "quotes": 0, "lines": 0,
            "list_total_cents": 0, "effective_total_cents": 0,
            "below_cost_lines": 0, "below_min_margin_lines": 0,
            "money_at_risk_cents": 0,
        })
        bucket["quotes"] += 1
        if quote["date"] > as_of:
            findings.append(Finding(
                "future-quote", "WARN", qid,
                f"quote date {quote['date']} is after as_of {as_of}",
                currency=currency))
        elif (as_of - quote["date"]).days > policy["max_quote_age_days"]:
            # Promotion/approval validity is judged on the quote date, so
            # a long-pending quote can look valid on stale terms; surface
            # its age against as_of explicitly.
            findings.append(Finding(
                "stale-quote", "WARN", qid,
                f"quote dated {quote['date']} is "
                f"{(as_of - quote['date']).days} day(s) before as_of "
                f"{as_of}, beyond policy max_quote_age_days "
                f"{policy['max_quote_age_days']}; re-confirm pricing, "
                "promotions, and approval before sending",
                currency=currency))
        # pre-promotion subtotal (tier prices) for min-subtotal checks
        line_rows = []
        pre_subtotal = 0
        for line in quote["lines"]:
            product = model["products"][line["product_id"]]
            price = next(x for x in product["prices"]
                         if x["channel"] == quote["channel"]
                         and x["currency"] == currency)
            promos = [model["promotions"][p] for p in line["promotion_ids"]]
            pre_subtotal += tier_unit_price(price, line["quantity"]) \
                * line["quantity"]
            line_rows.append((line, product, price, promos))
        quote_list_total = 0
        quote_effective_total = 0
        for line, product, price, promos in line_rows:
            total_lines += 1
            bucket["lines"] += 1
            subj = f"{qid}/{line['product_id']}"
            qty = line["quantity"]
            eff = effective_unit_price(price, qty, promos, currency)
            list_total = price["list_price_cents"] * qty
            eff_total = eff * qty
            quote_list_total += list_total
            quote_effective_total += eff_total
            bucket["list_total_cents"] += list_total
            bucket["effective_total_cents"] += eff_total

            if line["declared_effective_unit_price_cents"] is not None \
                    and line["declared_effective_unit_price_cents"] != eff:
                findings.append(Finding(
                    "effective-price-mismatch", "FAIL", subj,
                    f"declared effective unit price "
                    f"{line['declared_effective_unit_price_cents']} != "
                    f"recomputed {eff} {currency} (tier -> percent in "
                    "declared order -> fixed, floor per step)",
                    currency=currency))
            if line["declared_line_total_cents"] is not None \
                    and line["declared_line_total_cents"] != eff_total:
                findings.append(Finding(
                    "line-total-mismatch", "FAIL", subj,
                    f"declared line total {line['declared_line_total_cents']} "
                    f"!= recomputed {eff_total} {currency}",
                    currency=currency))

            # margin / cost floor
            if product["cost_currency"] != currency:
                findings.append(Finding(
                    "margin-not-computable", "WARN", subj,
                    f"cost currency {product['cost_currency']} != quote "
                    f"currency {currency}; margin not computable "
                    "(currencies are never converted)", currency=currency))
            elif eff < product["cost_cents"]:
                bucket["below_cost_lines"] += 1
                risk = (product["cost_cents"] - eff) * qty
                bucket["money_at_risk_cents"] += risk
                findings.append(Finding(
                    "below-cost", "FAIL", subj,
                    f"effective unit price {eff} is below cost "
                    f"{product['cost_cents']} {currency} "
                    f"(qty {qty}, loss {risk} cents); non-waivable",
                    currency=currency, money_at_risk_cents=risk))
            else:
                m = margin_bps(eff, product["cost_cents"])
                if m is None:
                    findings.append(Finding(
                        "margin-not-computable", "WARN", subj,
                        "cost is 0; margin is not computable "
                        "(not treated as infinite)", currency=currency))
                elif margin_below(eff, product["cost_cents"],
                                  policy["min_margin_bps"]):
                    bucket["below_min_margin_lines"] += 1
                    floor_price = min_price_for_margin(
                        product["cost_cents"], policy["min_margin_bps"])
                    risk = max(floor_price - eff, 0) * qty
                    bucket["money_at_risk_cents"] += risk
                    findings.append(Finding(
                        "below-min-margin", "FAIL", subj,
                        f"margin {m} bps is below policy minimum "
                        f"{policy['min_margin_bps']} bps (effective {eff}, "
                        f"cost {product['cost_cents']} {currency}, qty {qty})",
                        currency=currency, money_at_risk_cents=risk))

            # line discount cap (exact comparison; reported bps floored)
            d = discount_bps(list_total, eff_total)
            if discount_exceeds(list_total, eff_total,
                                policy["max_total_discount_bps"]):
                findings.append(Finding(
                    "discount-over-cap", "FAIL", subj,
                    f"total line discount {list_total - eff_total} of "
                    f"{list_total} cents ({d} bps floored) exceeds policy "
                    f"cap {policy['max_total_discount_bps']} bps "
                    f"(list {list_total}, effective {eff_total} {currency}; "
                    "exact comparison, no floored-bps slack)",
                    currency=currency))

            # promotion validity
            for promo in promos:
                promo_line_uses[promo["id"]] = \
                    promo_line_uses.get(promo["id"], 0) + 1
                psubj = f"{subj}/{promo['id']}"
                if quote["date"] > promo["ends_on"]:
                    findings.append(Finding(
                        "promo-expired", "FAIL", psubj,
                        f"promotion ended {promo['ends_on']}, quote dated "
                        f"{quote['date']}", currency=currency))
                if quote["date"] < promo["starts_on"]:
                    findings.append(Finding(
                        "promo-not-started", "FAIL", psubj,
                        f"promotion starts {promo['starts_on']}, quote dated "
                        f"{quote['date']}", currency=currency))
                if promo["eligible_product_ids"] is not None \
                        and line["product_id"] not in promo["eligible_product_ids"]:
                    findings.append(Finding(
                        "promo-ineligible-product", "FAIL", psubj,
                        "product is not in the promotion's eligible list",
                        currency=currency))
                if promo["eligible_channels"] is not None \
                        and quote["channel"] not in promo["eligible_channels"]:
                    findings.append(Finding(
                        "promo-ineligible-channel", "FAIL", psubj,
                        f"channel {quote['channel']} is not eligible",
                        currency=currency))
                if promo["eligible_currencies"] is not None \
                        and currency not in promo["eligible_currencies"]:
                    findings.append(Finding(
                        "promo-ineligible-currency", "FAIL", psubj,
                        f"currency {currency} is not eligible",
                        currency=currency))
                if promo["kind"] == "fixed" and promo["currency"] != currency:
                    findings.append(Finding(
                        "promo-ineligible-currency", "FAIL", psubj,
                        f"fixed promotion currency {promo['currency']} != "
                        f"quote currency {currency}; not applied "
                        "(never converted)", currency=currency))
                if promo["min_subtotal_cents"] is not None:
                    if promo["min_subtotal_currency"] != currency:
                        findings.append(Finding(
                            "promo-min-subtotal-not-met", "FAIL", psubj,
                            f"min subtotal currency "
                            f"{promo['min_subtotal_currency']} != quote "
                            f"currency {currency}; cannot be verified",
                            currency=currency))
                    elif pre_subtotal < promo["min_subtotal_cents"]:
                        findings.append(Finding(
                            "promo-min-subtotal-not-met", "FAIL", psubj,
                            f"pre-promotion quote subtotal {pre_subtotal} "
                            f"{currency} is below promotion minimum "
                            f"{promo['min_subtotal_cents']}",
                            currency=currency))
            if len(promos) > 1:
                for promo in promos:
                    if not promo["stackable"]:
                        findings.append(Finding(
                            "promo-not-stackable", "FAIL",
                            f"{subj}/{promo['id']}",
                            f"non-stackable promotion combined with "
                            f"{len(promos) - 1} other promotion(s) on the line",
                            currency=currency))

        # ---- approval tiers (quote-level discount) ----------------------
        qd = discount_bps(quote_list_total, quote_effective_total)
        approval = quote["approval"]
        if approval is not None:
            if _normalize_person(approval["approver_id"]) == \
                    _normalize_person(quote["requester_id"]):
                findings.append(Finding(
                    "self-approval", "FAIL", qid,
                    "approver is the requester (compared after "
                    "case/separator normalization); non-waivable",
                    currency=currency))
            if approval["expires_on"] < quote["date"]:
                findings.append(Finding(
                    "approval-expired", "FAIL", qid,
                    f"approval expired {approval['expires_on']}, quote dated "
                    f"{quote['date']}", currency=currency))
            if approval["approved_on"] > quote["date"]:
                findings.append(Finding(
                    "approval-after-quote", "FAIL", qid,
                    f"approval dated {approval['approved_on']} is after "
                    f"quote date {quote['date']}", currency=currency))
        # Approval and senior tiers are checked INDEPENDENTLY (exact
        # comparisons, no floored-bps slack): a senior threshold below
        # the approval threshold must not disable either tier.
        over_approval = discount_exceeds(
            quote_list_total, quote_effective_total,
            policy["approval_required_above_bps"])
        over_senior = bool(model["senior_approver_ids"]) and \
            discount_exceeds(quote_list_total, quote_effective_total,
                             policy["senior_approval_above_bps"])
        discount_cents = quote_list_total - quote_effective_total
        if approval is None:
            if over_approval:
                findings.append(Finding(
                    "missing-approval", "FAIL", qid,
                    f"quote discount {discount_cents} of "
                    f"{quote_list_total} cents ({qd} bps floored) exceeds "
                    f"approval threshold "
                    f"{policy['approval_required_above_bps']} bps and no "
                    "approval is recorded", currency=currency))
            if over_senior:
                findings.append(Finding(
                    "senior-approval-required", "FAIL", qid,
                    f"quote discount {discount_cents} of "
                    f"{quote_list_total} cents ({qd} bps floored) exceeds "
                    f"senior threshold "
                    f"{policy['senior_approval_above_bps']} bps and no "
                    "senior approval is recorded", currency=currency))
        elif over_senior and _normalize_person(approval["approver_id"]) \
                not in {_normalize_person(s)
                        for s in model["senior_approver_ids"]}:
            findings.append(Finding(
                "senior-approval-required", "FAIL", qid,
                f"quote discount {discount_cents} of {quote_list_total} "
                f"cents ({qd} bps floored) exceeds senior threshold "
                f"{policy['senior_approval_above_bps']} bps and approver "
                "is not a listed senior approver", currency=currency))

    # ---- promotion redemption caps ---------------------------------------
    for promo in model["promotions"].values():
        if promo["max_redemptions"] is not None:
            used = promo["prior_redemptions"] + promo_line_uses.get(promo["id"], 0)
            if used > promo["max_redemptions"]:
                findings.append(Finding(
                    "promo-redemptions-exceeded", "FAIL", promo["id"],
                    f"promotion used {used} time(s) "
                    f"({promo['prior_redemptions']} prior + "
                    f"{promo_line_uses.get(promo['id'], 0)} in quotes) beyond "
                    f"max_redemptions {promo['max_redemptions']}"))

    # ---- promotion catalog hygiene: ghost references, dead promos -------
    known_channels = {pr["channel"] for p in model["products"].values()
                      for pr in p["prices"]}
    known_currencies = {pr["currency"] for p in model["products"].values()
                        for pr in p["prices"]}
    for promo in model["promotions"].values():
        for ref in promo["eligible_product_ids"] or []:
            if ref not in model["products"]:
                findings.append(Finding(
                    "promo-eligible-unknown-product", "WARN", promo["id"],
                    f"eligible_product_ids references unknown product "
                    f"{ref!r}; the promotion can never apply to it"))
        for ref in promo["eligible_channels"] or []:
            if ref not in known_channels:
                findings.append(Finding(
                    "promo-eligible-unknown-channel", "WARN", promo["id"],
                    f"eligible_channels references channel {ref!r} with no "
                    "price in the export; the promotion can never apply "
                    "there"))
        for ref in promo["eligible_currencies"] or []:
            if ref not in known_currencies:
                findings.append(Finding(
                    "promo-eligible-unknown-currency", "WARN", promo["id"],
                    f"eligible_currencies references currency {ref} with "
                    "no price in the export; the promotion can never "
                    "apply there", currency=ref))
        if promo["id"] not in promo_line_uses and promo["ends_on"] < as_of:
            findings.append(Finding(
                "promo-unused-expired", "WARN", promo["id"],
                f"promotion ended {promo['ends_on']} (before as_of "
                f"{as_of}) and is not used by any quote; remove it from "
                "the catalog or extend it deliberately"))

    # ---- waivers ----------------------------------------------------------
    apply_waivers(model, findings)

    for bucket in per_currency.values():
        bucket["discount_cents"] = bucket["list_total_cents"] \
            - bucket["effective_total_cents"]
        bucket["discount_bps"] = discount_bps(bucket["list_total_cents"],
                                              bucket["effective_total_cents"])

    unwaived_fail = [f for f in findings if f.severity == "FAIL" and not f.waived]
    warnings = [f for f in findings if f.severity == "WARN" and not f.waived]
    waived = [f for f in findings if f.waived]
    if unwaived_fail:
        verdict = "FAIL"
    elif warnings or waived:
        verdict = "PASS_WITH_WARNINGS"
    else:
        verdict = "PASS"

    findings.sort(key=lambda f: (0 if f.severity == "FAIL" else 1,
                                 -f.money_at_risk_cents, f.code, f.subject_id))
    remediation = []
    for f in findings:
        if f.waived:
            continue
        remediation.append({
            "code": f.code, "severity": f.severity,
            "subject_id": f.subject_id, "currency": f.currency,
            "synthetic_subject": f.synthetic_subject,
            "money_at_risk_cents": f.money_at_risk_cents,
            "action": REMEDIATION.get(f.code, "Review and fix before publishing."),
        })

    return {
        "verdict": verdict,
        "as_of": as_of.isoformat(),
        "price_book_age_days": age,
        "policy": policy,
        "senior_approver_count": len(model["senior_approver_ids"]),
        "counts": {
            "products": len(model["products"]),
            "promotions": len(model["promotions"]),
            "quotes": len(model["quotes"]),
            "quote_lines": total_lines,
            "channel_parity_pairs_checked": parity_pairs,
            "channel_parity_pairs_flagged": parity_bad,
            "tax_entries_checked": tax_checked,
            "price_points_checked": price_points_checked,
            "price_points_below_cost": price_points_below_cost,
            "price_points_below_min_margin":
                price_points_below_min_margin,
            "price_points_margin_not_computable":
                price_points_not_computable,
            "findings": len(findings),
            "unwaived_fail": len(unwaived_fail),
            "warnings": len(warnings),
            "waived": len(waived),
        },
        "per_currency": [per_currency[c] for c in sorted(per_currency)],
        "findings": findings,
        "remediation": remediation,
    }


REMEDIATION = {
    "below-cost": "Raise the effective price to at least cost or remove the discount; this cannot be waived.",
    "below-min-margin": "Raise price / cut discount until margin meets policy, or obtain an audited waiver.",
    "discount-over-cap": "Reduce the stacked discount to the policy cap or split the offer.",
    "missing-approval": "Obtain approval from someone other than the requester before sending the quote.",
    "senior-approval-required": "Route the quote to a listed senior approver.",
    "self-approval": "Have a different person approve; self-approval can never be waived.",
    "approval-expired": "Renew the approval so it covers the quote date.",
    "approval-after-quote": "Re-date or re-issue the quote after approval.",
    "promo-expired": "Remove the expired promotion or extend it in the price book.",
    "promo-not-started": "Remove the promotion until its start date or move the quote date.",
    "promo-ineligible-product": "Remove the promotion from this product or widen eligibility deliberately.",
    "promo-ineligible-channel": "Remove the promotion on this channel or widen eligibility deliberately.",
    "promo-ineligible-currency": "Remove the promotion for this currency; amounts are never converted.",
    "promo-not-stackable": "Keep only one promotion on the line or mark the promotion stackable deliberately.",
    "promo-redemptions-exceeded": "Stop redeeming this promotion or raise its cap deliberately.",
    "promo-min-subtotal-not-met": "Remove the promotion or raise the quote subtotal to the minimum.",
    "tier-price-increase": "Make tier unit prices non-increasing with quantity.",
    "tier-total-cliff": "Adjust tier prices so buying more never costs less in total.",
    "tier-gap": "Add a tier starting at quantity 1 or accept list price below the first tier.",
    "tier-above-list": "Lower the tier unit price to at most the list price.",
    "channel-parity": "Align channel list prices within tolerance or waive with a reason.",
    "tax-inconsistent": "Fix declared net/gross amounts to match tax_bps and the inclusive flag.",
    "tax-incomplete": "Supply tax_inclusive, tax_bps, and a declared net or gross amount.",
    "stale-price-book": "Refresh and re-export the price book.",
    "future-price-book": "Correct price_book_updated_at; it cannot be after as_of.",
    "future-quote": "Confirm the quote date; future-dated quotes are flagged.",
    "effective-price-mismatch": "Fix the declared effective price to the recomputed value.",
    "line-total-mismatch": "Fix the declared line total to effective unit price x quantity.",
    "margin-not-computable": "Supply a non-zero cost in the quote currency so margin can be audited.",
    "policy-weakening": "Tighten export policy back inside the built-in limits.",
    "policy-incoherent": "Order the approval tiers: senior_approval_above_bps must be at least approval_required_above_bps.",
    "stale-quote": "Re-confirm pricing, promotions, and approval, or re-issue the quote with a current date.",
    "promo-eligible-unknown-product": "Fix or remove the unknown product reference in eligible_product_ids.",
    "promo-eligible-unknown-channel": "Fix or remove the unknown channel reference in eligible_channels.",
    "promo-eligible-unknown-currency": "Fix or remove the unknown currency reference in eligible_currencies.",
    "promo-unused-expired": "Remove the expired unused promotion from the catalog or extend it deliberately.",
    "zero-price": "Set a non-zero list price or remove the price entry.",
    "waiver-invalid": "Fix the waiver (independent approver, expiry within 180 days).",
    "waiver-expired": "Renew the waiver with a future expiry within 180 days.",
    "waiver-unused": "Remove the waiver or correct its code/subject to match a real finding.",
    "empty-export": "Export products and quotes before gating.",
}


def apply_waivers(model, findings):
    as_of = model["as_of"]
    by_key = {}
    for f in findings:
        by_key.setdefault((f.code, f.subject_id), []).append(f)
    extra = []
    for wv in sorted(model["waivers"], key=lambda w: w["id"]):
        if _normalize_person(wv["approver_id"]) == \
                _normalize_person(wv["requester_id"]):
            extra.append(Finding(
                "waiver-invalid", "WARN", wv["id"],
                "waiver approver is the requester; waiver not applied"))
            continue
        if wv["expires_on"] <= as_of:
            extra.append(Finding(
                "waiver-expired", "WARN", wv["id"],
                f"waiver expired {wv['expires_on']} (as_of {as_of}); "
                "not applied"))
            continue
        if (wv["expires_on"] - as_of).days > WAIVER_MAX_DAYS:
            extra.append(Finding(
                "waiver-invalid", "WARN", wv["id"],
                f"waiver expiry is more than {WAIVER_MAX_DAYS} days after "
                "as_of; not applied"))
            continue
        if wv["code"] in NON_WAIVABLE:
            extra.append(Finding(
                "waiver-invalid", "WARN", wv["id"],
                f"finding code {wv['code']} is non-waivable; waiver not applied"))
            continue
        targets = [f for f in by_key.get((wv["code"], wv["subject_id"]), [])
                   if not f.waived]
        if not targets:
            extra.append(Finding(
                "waiver-unused", "WARN", wv["id"],
                f"no unwaived finding matches code {wv['code']} and the "
                "exact subject; waiver not applied"))
            continue
        for f in targets:
            f.waived = True
            f.waived_by = wv["id"]
    findings.extend(extra)


# --------------------------------------------------------------------------
# Masking, fingerprint, rendering, CLI
# --------------------------------------------------------------------------

def make_mask(salt: str):
    def mask(subject: str, synthetic: bool = False) -> str:
        # Hash EVERY component of a user-derived subject separately so
        # subject structure (quote/product/promo) stays readable without
        # leaking raw ids — including ids that collide with the synthetic
        # labels. Only structurally synthetic subjects (tool-generated
        # policy / price_book / export, flagged on the Finding, never
        # matched by string) pass through. Currency components inside a
        # subject are pseudonymized like any other component, consistently
        # across the report; the separate currency field is not an id and
        # stays readable.
        if synthetic:
            return str(subject)
        parts = []
        for part in str(subject).split("/"):
            digest = hashlib.sha256(
                f"{salt}\x00{part}".encode("utf-8")).hexdigest()[:12]
            parts.append(f"id-{digest}")
        return "/".join(parts)
    return mask


def canonical_fingerprint(model) -> str:
    """SHA-256 of the normalized input + effective policy inputs.

    Order-insensitive collections are canonicalized by sorting: products,
    promotions, quotes, and waivers by id; each product's prices by
    (channel, currency) and tiers by min_qty; eligibility lists and
    senior_approver_ids alphabetically; quote lines by their canonical
    JSON. Order-SENSITIVE data is preserved exactly: a line's
    promotion_ids order (percent promotions stack in declared order with
    floor-per-step rounding, so reordering can change the effective
    price) is never sorted.
    """
    def d(v):
        return v.isoformat() if isinstance(v, date) else v

    def canon_product(p):
        prices = []
        for pr in sorted(p["prices"],
                         key=lambda x: (x["channel"], x["currency"])):
            prices.append({**pr, "tiers": sorted(
                pr["tiers"], key=lambda t: t["min_qty"])})
        return {**p, "prices": prices}

    def canon_promo(p):
        out = {kk: d(vv) for kk, vv in p.items()}
        for key in ("eligible_product_ids", "eligible_channels",
                    "eligible_currencies"):
            if out[key] is not None:
                out[key] = sorted(out[key])
        return out

    def canon_quote(q):
        lines = sorted(q["lines"], key=lambda ln: json.dumps(
            ln, sort_keys=True, separators=(",", ":")))
        return {**q, "date": d(q["date"]), "lines": lines,
                "approval": ({**q["approval"],
                              "approved_on": d(q["approval"]["approved_on"]),
                              "expires_on": d(q["approval"]["expires_on"])}
                             if q["approval"] else None)}

    canon = {
        "as_of": d(model["as_of"]),
        "price_book_updated_at": d(model["price_book_updated_at"]),
        "products": [canon_product(model["products"][k])
                     for k in sorted(model["products"])],
        "promotions": [canon_promo(model["promotions"][k])
                       for k in sorted(model["promotions"])],
        "quotes": [canon_quote(q)
                   for q in sorted(model["quotes"], key=lambda x: x["id"])],
        "policy_raw": model["policy_raw"],
        "senior_approver_ids": sorted(model["senior_approver_ids"]),
        "waivers": [
            {**w, "expires_on": d(w["expires_on"])}
            for w in sorted(model["waivers"], key=lambda x: x["id"])],
    }
    blob = json.dumps(canon, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def result_to_dict(result, mask=None):
    remediation = []
    for r in result["remediation"]:
        row = dict(r)
        if mask:
            row["subject_id"] = mask(row["subject_id"],
                                     row.get("synthetic_subject", False))
        remediation.append(row)
    return {
        "tool": "discount-margin-pricing-guard",
        "version": VERSION,
        "verdict": result["verdict"],
        "as_of": result["as_of"],
        "price_book_age_days": result["price_book_age_days"],
        "policy": result["policy"],
        "senior_approver_count": result["senior_approver_count"],
        "counts": result["counts"],
        "per_currency": result["per_currency"],
        "findings": [f.to_dict(mask) for f in result["findings"]],
        "remediation": remediation,
        "masked": bool(mask),
    }


def render_text(result, mask=None) -> str:
    c = result["counts"]
    lines = [
        f"Discount & Margin Pricing Guard {VERSION}",
        f"Verdict: {result['verdict']}  (as_of {result['as_of']}, "
        f"price book age {result['price_book_age_days']} day(s))",
        f"Policy: min_margin_bps={result['policy']['min_margin_bps']} "
        f"max_total_discount_bps={result['policy']['max_total_discount_bps']} "
        f"approval_required_above_bps="
        f"{result['policy']['approval_required_above_bps']} "
        f"senior_approval_above_bps="
        f"{result['policy']['senior_approval_above_bps']} "
        f"channel_parity_tolerance_bps="
        f"{result['policy']['channel_parity_tolerance_bps']} "
        f"max_price_book_age_days={result['policy']['max_price_book_age_days']} "
        f"max_quote_age_days={result['policy']['max_quote_age_days']}",
        f"Audited: {c['products']} product(s), {c['promotions']} promotion(s), "
        f"{c['quotes']} quote(s), {c['quote_lines']} quote line(s); "
        f"channel parity pairs flagged {c['channel_parity_pairs_flagged']}/"
        f"{c['channel_parity_pairs_checked']}; tax entries checked "
        f"{c['tax_entries_checked']}; price points (list+tier) below-cost "
        f"{c['price_points_below_cost']}/{c['price_points_checked']}, "
        f"below-min-margin {c['price_points_below_min_margin']}/"
        f"{c['price_points_checked']}, margin-not-computable "
        f"{c['price_points_margin_not_computable']}/"
        f"{c['price_points_checked']}",
        f"Findings: {c['findings']} ({c['unwaived_fail']} unwaived FAIL, "
        f"{c['warnings']} warning(s), {c['waived']} waived)",
        "",
        "Per currency (never summed across currencies):",
    ]
    if not result["per_currency"]:
        lines.append("  (no quotes)")
    for b in result["per_currency"]:
        lines.append(
            f"  {b['currency']}: {b['quotes']} quote(s), {b['lines']} line(s), "
            f"list {b['list_total_cents']} cents, effective "
            f"{b['effective_total_cents']} cents, discount "
            f"{b['discount_cents']} cents ({b['discount_bps']} bps), "
            f"below-cost lines {b['below_cost_lines']}/{b['lines']}, "
            f"below-min-margin lines {b['below_min_margin_lines']}/{b['lines']}, "
            f"money at risk {b['money_at_risk_cents']} cents")
    lines.append("")
    lines.append("Findings (FAIL first, then money at risk):")
    if not result["findings"]:
        lines.append("  (none)")
    for f in result["findings"]:
        subject = mask(f.subject_id, f.synthetic_subject) if mask \
            else f.subject_id
        message = f.code if mask else f.message
        waived = ""
        if f.waived:
            waived = f" [WAIVED by {mask(f.waived_by) if mask else f.waived_by}]"
        lines.append(f"  [{f.severity}] {f.code} {subject}: {message}{waived}")
    lines.append("")
    lines.append("Remediation plan (prioritized; money at risk is per currency):")
    if not result["remediation"]:
        lines.append("  (nothing to fix)")
    for i, r in enumerate(result["remediation"], 1):
        subject = mask(r["subject_id"], r.get("synthetic_subject", False)) \
            if mask else r["subject_id"]
        money = (f" [{r['money_at_risk_cents']} cents at risk {r['currency']}]"
                 if r["money_at_risk_cents"] else "")
        lines.append(f"  {i}. [{r['severity']}] {r['code']} {subject}: "
                     f"{r['action']}{money}")
    return "\n".join(lines) + "\n"


class _Parser(argparse.ArgumentParser):
    # Set by main() when --masked appears anywhere in argv: usage errors
    # must not echo the offending argument back under masking.
    scrub_usage_errors = False

    def error(self, message):
        # CLI usage errors are input errors (1), never 2 (warnings).
        if _Parser.scrub_usage_errors:
            self.exit(1, "error: usage-error (details scrubbed under "
                         "--masked)\n")
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def main(argv=None) -> int:
    _Parser.scrub_usage_errors = "--masked" in (
        argv if argv is not None else sys.argv[1:])
    parser = _Parser(prog="discount_guard.py",
                     description="Discount & Margin Pricing Guard")
    parser.add_argument("--version", action="version",
                        version=f"discount-margin-pricing-guard {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "report", "validate", "validate-template",
                 "fingerprint"):
        p = sub.add_parser(name)
        p.add_argument("path", help="price-book/quote JSON export")
        if name in ("check", "report"):
            p.add_argument("--json", action="store_true",
                           help="deterministic JSON output")
            p.add_argument("--masked", action="store_true",
                           help="mask every id (requires --salt or "
                                "DISCOUNT_GUARD_SALT)")
            p.add_argument("--salt", default=None,
                           help="masking salt (never stored)")
        else:
            p.add_argument("--masked", action="store_true",
                           help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    masked = getattr(args, "masked", False)
    if masked and args.command not in ("check", "report"):
        print("error: --masked is only supported on check/report",
              file=sys.stderr)
        return 1
    salt = getattr(args, "salt", None) or os.environ.get("DISCOUNT_GUARD_SALT")
    mask = None
    if masked:
        if not salt:
            print("error: --masked requires --salt or DISCOUNT_GUARD_SALT; "
                  "unsalted masking is refused", file=sys.stderr)
            return 1
        mask = make_mask(salt)

    try:
        model = load_export(args.path)
    except InputError as e:
        if mask:
            print("error: input-error (details scrubbed under --masked)",
                  file=sys.stderr)
        else:
            print(f"error: {e}", file=sys.stderr)
        return 1

    if args.command in ("validate", "validate-template"):
        print(f"valid: {len(model['products'])} product(s), "
              f"{len(model['promotions'])} promotion(s), "
              f"{len(model['quotes'])} quote(s)")
        return 0
    if args.command == "fingerprint":
        print(canonical_fingerprint(model))
        return 0

    result = audit(model)
    if args.json:
        print(json.dumps(result_to_dict(result, mask), indent=2,
                         sort_keys=True))
    else:
        sys.stdout.write(render_text(result, mask))
    if args.command == "report":
        return 0
    return {"PASS": 0, "PASS_WITH_WARNINGS": 2, "FAIL": 3}[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
