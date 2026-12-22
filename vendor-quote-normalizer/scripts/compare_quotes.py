#!/usr/bin/env python3
"""Calculate totals for already-normalized quotes. No network or writes."""
import argparse
import json
import re
from pathlib import Path


AMOUNT = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,2})?")
CURRENCY = re.compile(r"[A-Z]{3}")


def exact_keys(value, keys, label):
    if not isinstance(value, dict) or value.keys() != set(keys.split()):
        raise ValueError(f"{label}: expected exactly these fields: {keys}")


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def cents(value):
    if not isinstance(value, str) or not AMOUNT.fullmatch(value):
        raise ValueError("Amount must be a nonnegative decimal string with up to two decimal places")
    units, _, fraction = value.partition(".")
    return int(units) * 100 + int(fraction.ljust(2, "0"))


def amount(value):
    units, fraction = divmod(abs(value), 100)
    sign = "-" if value < 0 else ""
    return f"{sign}{units}.{fraction:02d}"


def compare_quotes(data):
    exact_keys(data, "basis quotes", "Input")
    basis = data["basis"]
    exact_keys(basis, "currency months scope", "Basis")
    if (not isinstance(basis["currency"], str) or not CURRENCY.fullmatch(basis["currency"])
            or type(basis["months"]) is not int or basis["months"] < 1
            or not nonempty(basis["scope"])):
        raise ValueError("Basis requires a three-letter uppercase currency, positive months, and scope")
    if not isinstance(data["quotes"], list) or not data["quotes"]:
        raise ValueError("Quotes must be a nonempty list")
    rows = []
    seen = set()
    for quote in data["quotes"]:
        exact_keys(quote, "vendor scope_matches currency_matches terms_verified line_items gaps", "Quote")
        vendor = quote["vendor"]
        if not nonempty(vendor) or vendor.strip().casefold() in seen:
            raise ValueError("Each vendor label must be nonempty and unique")
        vendor = vendor.strip()
        seen.add(vendor.casefold())
        gaps = quote["gaps"]
        if not isinstance(gaps, list) or not all(nonempty(gap) for gap in gaps):
            raise ValueError("Gaps must be a list of nonempty descriptions")
        blockers = list(gaps)
        for field, reason in (
            ("scope_matches", "Scope does not match or is unverified"),
            ("currency_matches", "Currency does not match or is unverified"),
            ("terms_verified", "Terms are not verified"),
        ):
            if type(quote[field]) is not bool:
                raise ValueError(f"{field} must be true or false")
            if not quote[field]:
                blockers.append(reason)
        items = quote["line_items"]
        if not isinstance(items, list) or not items:
            raise ValueError("Line items must be a nonempty list")
        net = 0
        known = 0
        labels = set()
        for item in items:
            exact_keys(item, "label kind amount", "Line item")
            label = item["label"]
            if not nonempty(label) or label.strip().casefold() in labels:
                raise ValueError("Line-item labels must be nonempty and unique within each quote")
            label = label.strip()
            labels.add(label.casefold())
            if item["kind"] not in ("charge", "credit"):
                raise ValueError("Item kind must be charge or credit")
            if item["amount"] is None:
                blockers.append(f"Unknown amount: {label}")
            else:
                known += 1
                net += cents(item["amount"]) * (1 if item["kind"] == "charge" else -1)
        if net < 0 and not blockers:
            blockers.append("Net credit needs separate verification")
        # Do not attach a basis currency to figures in an unverified currency.
        show_subtotal = known > 0 and quote["currency_matches"]
        rows.append((net, {"vendor": vendor,
                           "known_subtotal": amount(net) if show_subtotal else None,
                           "comparable_total": amount(net) if not blockers else None,
                           "blockers": blockers}))
    comparable = [(net, row) for net, row in rows if not row["blockers"]]
    comparable.sort(key=lambda pair: (pair[0], pair[1]["vendor"].casefold()))
    lowest = [row["vendor"] for net, row in comparable if net == comparable[0][0]]
    return {"basis": basis, "comparable": [row for _, row in comparable],
            "not_comparable": [row for _, row in rows if row["blockers"]],
            "lowest_comparable_vendors": lowest}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    try:
        report = compare_quotes(json.loads(args.input.read_text(encoding="utf-8"), object_pairs_hook=unique_object))
    except (OSError, ValueError) as exc:
        parser.exit(2, f"Invalid input: {exc}\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
