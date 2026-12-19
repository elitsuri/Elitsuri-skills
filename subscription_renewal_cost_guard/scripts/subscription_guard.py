#!/usr/bin/env python3
"""Subscription renewal & cost guard. Offline, read-only, stdlib only.

Reads an inventory of paid subscriptions and fails closed on renewals
nobody decided on, cancel deadlines already missed, price hikes, paid
seats nobody uses, duplicate tools, and monthly spend over budget —
before the card is charged, not after.
"""
import argparse
import datetime
import hashlib
import json
import re
import sys
from fractions import Fraction

PERIODS_PER_YEAR = {"weekly": 52, "monthly": 12, "quarterly": 4, "annual": 1}
STATUSES = ("active", "trial", "paused", "cancelled")
CRITICALITIES = ("low", "medium", "high", "critical")
DEFAULT_POLICY = {
    "warn_days": 30,
    "critical_days": 7,
    "price_increase_warn_percent": 10,
    "unused_seat_warn_percent": 25,
    "require_owner": True,
    "monthly_budget_cents": {},  # currency -> cents
}
ISO_CURRENCIES = set("AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP COU CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HRK HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD USN UYI UYU UYW UZS VED VES VND VUV WST XAF XCD XOF XPF YER ZAR ZMW ZWL".split())
SUB_KEYS = {
    "id", "vendor", "category", "owner", "criticality", "status",
    "amount_cents", "previous_amount_cents", "currency", "period",
    "renewal_date", "trial_end_date", "notice_days", "auto_renew",
    "seats_total", "seats_used", "last_used_date", "started_date",
}


class GateError(Exception):
    """The gate itself cannot run; fail closed (exit 1)."""


def strict_load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise GateError(f"cannot read {path}: {exc.strerror or exc}")

    def no_dupes(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise GateError(f"{path}: duplicate JSON key (value not echoed)")
            obj[key] = value
        return obj

    def no_const(name):
        raise GateError(f"{path}: non-JSON constant {name}")

    try:
        doc = json.loads(text, object_pairs_hook=no_dupes, parse_constant=no_const)
    except json.JSONDecodeError as exc:
        raise GateError(f"{path}: invalid JSON: {exc}")
    if not isinstance(doc, dict):
        raise GateError(f"{path}: top level must be a JSON object")
    return doc


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def parse_date(value, where):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        raise GateError(f"{where}: expected an ISO date YYYY-MM-DD (value not echoed)")
    try:
        return datetime.date.fromisoformat(value.strip())
    except ValueError:
        raise GateError(f"{where}: invalid calendar date (value not echoed)")


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def load_inventory(path):
    doc = strict_load(path)
    if set(doc) - {"policy", "subscriptions"}:
        raise GateError(f"{path}: unknown top-level keys (names not echoed)")
    policy = dict(DEFAULT_POLICY)
    policy["monthly_budget_cents"] = {}
    raw_policy = doc.get("policy", {})
    if not isinstance(raw_policy, dict):
        raise GateError(f"{path}: policy must be an object")
    if set(raw_policy) - set(DEFAULT_POLICY):
        raise GateError(f"{path}: unknown policy keys (names not echoed)")
    for key, value in raw_policy.items():
        if key == "monthly_budget_cents":
            if not isinstance(value, dict) or any(
                    cur not in ISO_CURRENCIES or not is_int(cents) or cents < 0
                    for cur, cents in value.items()):
                raise GateError(f"{path}: policy.monthly_budget_cents must map ISO currency to non-negative integer cents")
            policy[key] = dict(value)
        elif key == "require_owner":
            if not isinstance(value, bool):
                raise GateError(f"{path}: policy.require_owner must be true or false")
            policy[key] = value
        else:
            if not is_int(value) or not 0 <= value <= 36500:
                raise GateError(f"{path}: policy.{key} must be an integer between 0 and 36500")
            policy[key] = value
    if policy["critical_days"] > policy["warn_days"]:
        raise GateError(f"{path}: policy.critical_days must not exceed policy.warn_days")

    subs = doc.get("subscriptions")
    if not isinstance(subs, list) or not subs:
        raise GateError(f"{path}: subscriptions must be a non-empty array")
    seen = set()
    for index, sub in enumerate(subs):
        where = f"{path}: subscriptions[{index}]"
        if not isinstance(sub, dict):
            raise GateError(f"{where}: must be an object")
        if set(sub) - SUB_KEYS:
            raise GateError(f"{where}: unknown keys (names not echoed; typos must not weaken the check)")
        for field in ("id", "vendor", "category", "amount_cents", "currency",
                      "period", "renewal_date"):
            if sub.get(field) is None or (isinstance(sub.get(field), str) and not sub[field].strip()):
                raise GateError(f"{where}: {field} is required")
        for field in ("id", "vendor", "category", "owner"):
            if sub.get(field) is not None and not isinstance(sub[field], str):
                raise GateError(f"{where}: {field} must be a string")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", sub["id"]):
            raise GateError(f"{where}: id must be a short slug")
        if sub["id"] in seen:
            raise GateError(f"{where}: duplicate subscription id (value not echoed)")
        seen.add(sub["id"])
        for field in ("vendor", "category", "owner"):
            if sub.get(field) and any(ord(ch) < 32 for ch in sub[field]):
                raise GateError(f"{where}: {field} must not contain control characters")
        if not is_int(sub["amount_cents"]) or not 0 <= sub["amount_cents"] <= 10**15:
            raise GateError(f"{where}: amount_cents must be a non-negative integer (no float money)")
        if sub.get("previous_amount_cents") is not None and (
                not is_int(sub["previous_amount_cents"]) or not 0 <= sub["previous_amount_cents"] <= 10**15):
            raise GateError(f"{where}: previous_amount_cents must be a non-negative integer")
        if sub["currency"] not in ISO_CURRENCIES:
            raise GateError(f"{where}: currency must be an ISO 4217 code (typos must not escape budgets)")
        if sub["period"] not in PERIODS_PER_YEAR:
            raise GateError(f"{where}: period must be one of {tuple(PERIODS_PER_YEAR)}")
        sub.setdefault("status", "active")
        if sub["status"] not in STATUSES:
            raise GateError(f"{where}: status must be one of {STATUSES}")
        sub.setdefault("criticality", "medium")
        if sub["criticality"] not in CRITICALITIES:
            raise GateError(f"{where}: criticality must be one of {CRITICALITIES}")
        sub.setdefault("auto_renew", True)
        if not isinstance(sub["auto_renew"], bool):
            raise GateError(f"{where}: auto_renew must be true or false")
        sub.setdefault("notice_days", 0)
        if not is_int(sub["notice_days"]) or not 0 <= sub["notice_days"] <= 3650:
            raise GateError(f"{where}: notice_days must be an integer between 0 and 3650")
        for field in ("seats_total", "seats_used"):
            if sub.get(field) is not None and (not is_int(sub[field]) or sub[field] < 0):
                raise GateError(f"{where}: {field} must be a non-negative integer")
        if (sub.get("seats_total") is not None and sub.get("seats_used") is not None
                and sub["seats_used"] > sub["seats_total"]):
            raise GateError(f"{where}: seats_used exceeds seats_total")
        if sub.get("seats_total") == 0 and sub["amount_cents"] > 0:
            raise GateError(f"{where}: paid subscription with seats_total 0")
        for field in ("renewal_date", "trial_end_date", "last_used_date", "started_date"):
            if sub.get(field) is not None:
                sub[field + "_d"] = parse_date(sub[field], f"{where}.{field}")
        if sub["status"] == "trial" and not sub.get("trial_end_date"):
            raise GateError(f"{where}: trial subscription needs trial_end_date")
    return policy, subs


def monthly_cents(sub):
    return Fraction(sub["amount_cents"] * PERIODS_PER_YEAR[sub["period"]], 12)


def money(fraction_cents, currency):
    cents = int(fraction_cents + Fraction(1, 2))  # round half up
    return f"{currency} {cents // 100}.{cents % 100:02d}"


def evaluate(path, as_of=None):
    as_of = as_of or datetime.date.today()
    policy, subs = load_inventory(path)
    findings = []

    def add(severity, fid, sub_id, message):
        findings.append({"id": fid, "severity": severity,
                         "subscription": sub_id, "message": message})

    live = [s for s in subs if s["status"] in ("active", "trial")]
    for sub in subs:
        sid = sub["id"]
        if sub.get("started_date_d") and sub["started_date_d"] > as_of:
            raise GateError(f"subscription {sid!r}: started_date is in the future")
        if sub.get("last_used_date_d") and sub["last_used_date_d"] > as_of:
            raise GateError(f"subscription {sid!r}: last_used_date is in the future")
        if sub["status"] == "cancelled" and sub["auto_renew"]:
            add("warning", f"cancelled-but-auto-renew:{sid}", sid,
                "marked cancelled but auto_renew is true; verify the vendor really cancelled it")
        if sub["status"] == "paused":
            days_to_renewal = (sub["renewal_date_d"] - as_of).days
            if days_to_renewal < 0 and sub["amount_cents"] > 0:
                add("warning", f"paused-renewal-passed:{sid}", sid,
                    f"paused subscription's renewal date passed {-days_to_renewal} days ago; "
                    "either it billed despite pausing or the inventory is stale")
            elif 0 <= days_to_renewal <= policy["warn_days"] and sub["amount_cents"] > 0:
                add("warning", f"paused-renewing-soon:{sid}", sid,
                    f"paused subscription renews in {days_to_renewal} days for "
                    f"{money(Fraction(sub['amount_cents']), sub['currency'])}; "
                    "confirm pausing actually stops billing")
            continue
        if sub["status"] not in ("active", "trial"):
            continue
        renewal = sub["renewal_date_d"]
        days_to_renewal = (renewal - as_of).days
        cancel_by = renewal - datetime.timedelta(days=sub["notice_days"])
        if days_to_renewal < 0:
            add("breaking", f"renewal-date-passed:{sid}", sid,
                f"renewal_date was {-days_to_renewal} days ago; the inventory is stale "
                "or the charge already happened undecided")
        elif sub["status"] != "trial" and sub["auto_renew"] and sub["notice_days"] > 0 and as_of > cancel_by:
            add("breaking", f"cancel-deadline-missed:{sid}", sid,
                f"cancel-by date {cancel_by} has passed and auto-renew is on; "
                f"the {money(Fraction(sub['amount_cents']), sub['currency'])} "
                f"{sub['period']} charge on {renewal} is now locked in")
        elif sub["status"] != "trial" and sub["auto_renew"] and sub["notice_days"] > 0 and (cancel_by - as_of).days <= policy["critical_days"]:
            add("breaking", f"cancel-deadline-critical:{sid}", sid,
                f"cancel-by date {cancel_by} is in {(cancel_by - as_of).days} days; after it the "
                f"{money(Fraction(sub['amount_cents']), sub['currency'])} {sub['period']} renewal "
                f"on {renewal} is locked in")
        elif sub["status"] != "trial" and sub["auto_renew"] and sub["notice_days"] > 0 and (cancel_by - as_of).days <= policy["warn_days"]:
            add("warning", f"cancel-deadline-soon:{sid}", sid,
                f"cancel-by date {cancel_by} is in {(cancel_by - as_of).days} days "
                f"(renewal {renewal}); decide before it")
        elif days_to_renewal <= policy["critical_days"] and sub["status"] != "trial":
            sev = "breaking" if sub["auto_renew"] else "warning"
            add(sev, f"renewal-critical:{sid}", sid,
                f"renews in {days_to_renewal} days for "
                f"{money(Fraction(sub['amount_cents']), sub['currency'])}"
                + (" (auto-renew)" if sub["auto_renew"] else " (manual renewal: service may lapse)"))
        elif days_to_renewal <= policy["warn_days"] and sub["status"] != "trial":
            add("warning", f"renewal-soon:{sid}", sid,
                f"renews in {days_to_renewal} days; decide before the cancel-by date {cancel_by}")
        if sub["status"] == "trial":
            trial_days = (sub["trial_end_date_d"] - as_of).days
            if sub["renewal_date_d"] < sub["trial_end_date_d"]:
                add("warning", f"trial-date-inconsistent:{sid}", sid,
                    "renewal_date is before trial_end_date; fix the inventory dates")
            if trial_days < 0:
                sev = "breaking" if sub["auto_renew"] else "warning"
                add(sev, f"trial-ended:{sid}", sid,
                    f"trial ended {-trial_days} days ago but status is still trial; "
                    + ("it may already be billing" if sub["auto_renew"]
                       else "update the status"))
            elif trial_days <= policy["critical_days"]:
                if sub["auto_renew"]:
                    add("breaking", f"trial-ending:{sid}", sid,
                        f"trial ends in {trial_days} days and converts to "
                        f"{money(monthly_cents(sub), sub['currency'])}/month")
                else:
                    add("warning", f"trial-ending:{sid}", sid,
                        f"trial ends in {trial_days} days without auto-renew; "
                        "service will lapse unless renewed manually")
            elif trial_days <= policy["warn_days"]:
                add("warning", f"trial-ending-soon:{sid}", sid,
                    f"trial ends in {trial_days} days")
        previous = sub.get("previous_amount_cents")
        if previous == 0 and sub["amount_cents"] > 0:
            add("warning", f"price-increase:{sid}", sid,
                f"went from free to {money(Fraction(sub['amount_cents']), sub['currency'])} "
                f"per {sub['period']}")
        elif previous:
            increase = Fraction(sub["amount_cents"] - previous, previous) * 100
            if increase > policy["price_increase_warn_percent"]:
                add("warning", f"price-increase:{sid}", sid,
                    f"price rose {float(increase):.1f}% "
                    f"({money(Fraction(previous), sub['currency'])} -> "
                    f"{money(Fraction(sub['amount_cents']), sub['currency'])} per {sub['period']})")
        if policy["require_owner"] and not (sub.get("owner") or "").strip():
            sev = "breaking" if sub["criticality"] in ("high", "critical") else "warning"
            add(sev, f"no-owner:{sid}", sid, "no owner; nobody decides on renewal or cancellation")
        total, used = sub.get("seats_total"), sub.get("seats_used")
        if (total is None) != (used is None):
            add("warning", f"seat-data-incomplete:{sid}", sid,
                "only one of seats_total/seats_used recorded; seat waste cannot be verified")
        if total and used is not None and total > 0:
            unused = total - used
            unused_percent = Fraction(unused, total) * 100
            if unused and unused_percent >= policy["unused_seat_warn_percent"]:
                waste = monthly_cents(sub) * Fraction(unused, total)
                add("warning", f"unused-seats:{sid}", sid,
                    f"{unused}/{total} seats unused ({float(unused_percent):.0f}%); "
                    f"wasting about {money(waste, sub['currency'])}/month")
        if sub.get("last_used_date_d") and (as_of - sub["last_used_date_d"]).days >= 90:
            add("warning", f"unused-subscription:{sid}", sid,
                f"not used since {sub['last_used_date']} "
                f"({(as_of - sub['last_used_date_d']).days} days) but still billing "
                f"{money(monthly_cents(sub), sub['currency'])}/month")
        if sub["amount_cents"] == 0 and sub["status"] == "active":
            add("warning", f"zero-amount-active:{sid}", sid,
                "active subscription recorded at zero cost; record the real price or mark it trial")

    # Duplicate tools in one category.
    by_category = {}
    for sub in live:
        by_category.setdefault(sub["category"].strip().lower(), []).append(sub)
    for category, members in sorted(by_category.items()):
        if len(members) > 1:
            add("warning", f"duplicate-category:{category}", members[0]["id"],
                f"{len(members)} live subscriptions in category {category!r}: "
                f"{[m['id'] for m in members]}; consolidate or justify each")

    # Monthly totals and budgets, per currency (never mixed).
    totals = {}
    for sub in live:
        if sub["status"] == "trial":
            continue  # not billing yet; forecast only, never budget-breaking
        totals[sub["currency"]] = totals.get(sub["currency"], Fraction(0)) + monthly_cents(sub)
    trial_forecast = {}
    for sub in live:
        if sub["status"] == "trial" and (sub["trial_end_date_d"] - as_of).days <= policy["warn_days"]:
            trial_forecast[sub["currency"]] = trial_forecast.get(sub["currency"], Fraction(0)) + monthly_cents(sub)
    for currency, forecast in sorted(trial_forecast.items()):
        if forecast > 0:
            add("warning", f"trial-forecast:{currency}", "-",
                f"trials would add {money(forecast, currency)}/month if they all convert")
    if policy["monthly_budget_cents"]:
        for currency in sorted(set(totals) - set(policy["monthly_budget_cents"])):
            add("warning", f"currency-without-budget:{currency}", "-",
                f"spend in {currency} has no monthly budget; it escapes budget checks")
    for currency, budget in sorted(policy["monthly_budget_cents"].items()):
        spent = totals.get(currency, Fraction(0))
        if spent > budget:
            add("breaking", f"budget-exceeded:{currency}", "-",
                f"monthly spend {money(spent, currency)} exceeds budget "
                f"{money(Fraction(budget), currency)}")
        elif budget and spent >= Fraction(budget * 9, 10):
            add("warning", f"budget-nearly-exceeded:{currency}", "-",
                f"monthly spend {money(spent, currency)} is at least 90% of budget "
                f"{money(Fraction(budget), currency)}")

    weakened = []
    if not policy["require_owner"]:
        weakened.append("require_owner=false")
    if policy["warn_days"] < DEFAULT_POLICY["warn_days"]:
        weakened.append(f"warn_days={policy['warn_days']}")
    if policy["critical_days"] < DEFAULT_POLICY["critical_days"]:
        weakened.append(f"critical_days={policy['critical_days']}")
    if policy["price_increase_warn_percent"] > DEFAULT_POLICY["price_increase_warn_percent"]:
        weakened.append(f"price_increase_warn_percent={policy['price_increase_warn_percent']}")
    if policy["unused_seat_warn_percent"] > DEFAULT_POLICY["unused_seat_warn_percent"]:
        weakened.append(f"unused_seat_warn_percent={policy['unused_seat_warn_percent']}")
    if weakened:
        add("warning", "policy-weakened", "-",
            "policy is weaker than defaults: " + ", ".join(weakened))

    counts = {sev: sum(1 for f in findings if f["severity"] == sev)
              for sev in ("breaking", "warning")}
    verdict = "FAIL" if counts["breaking"] else (
        "PASS_WITH_WARNINGS" if counts["warning"] else "PASS")
    return {"verdict": verdict, "counts": counts, "findings": findings,
            "as_of": as_of.isoformat(),
            "subscriptions_total": len(subs), "subscriptions_live": len(live),
            "monthly_totals": {cur: money(total, cur) for cur, total in sorted(totals.items())},
            "fingerprint": hashlib.sha256(canonical({
                "policy": policy,
                "subscriptions": sorted(
                    ({k: v for k, v in s.items() if not k.endswith("_d")} for s in subs),
                    key=lambda s: s["id"])}).encode("utf-8")).hexdigest()}


def renewal_plan(path, as_of=None):
    as_of = as_of or datetime.date.today()
    policy, subs = load_inventory(path)
    items = []
    for sub in subs:
        if sub["status"] not in ("active", "trial"):
            continue
        if sub.get("started_date_d") and sub["started_date_d"] > as_of:
            raise GateError(f"subscription {sub['id']!r}: started_date is in the future")
        renewal = sub["renewal_date_d"]
        items.append({
            "id": sub["id"], "vendor": sub["vendor"], "owner": sub.get("owner"),
            "renewal_date": renewal.isoformat(),
            "cancel_by": (renewal - datetime.timedelta(days=sub["notice_days"])).isoformat(),
            "days_to_renewal": (renewal - as_of).days,
            "amount": money(Fraction(sub["amount_cents"]), sub["currency"]),
            "period": sub["period"],
            "monthly_equivalent": money(monthly_cents(sub), sub["currency"]),
            "auto_renew": sub["auto_renew"], "status": sub["status"],
        })
    items.sort(key=lambda item: (item["cancel_by"], item["id"]))
    return items


def render_text(report):
    lines = [f"Subscription renewal & cost guard: {report['verdict']} (as of {report['as_of']})",
             f"subscriptions: {report['subscriptions_live']} live / "
             f"{report['subscriptions_total']} total; breaking={report['counts']['breaking']}, "
             f"warning={report['counts']['warning']}",
             "monthly totals: " + (", ".join(f"{cur} {amt.split()[-1]}"
                                              for cur, amt in report["monthly_totals"].items())
                                   or "none")]
    for finding in report["findings"]:
        lines.append(f"[{finding['severity'].upper()}] {finding['subscription']}: "
                     f"{finding['message']} (id: {finding['id']})")
    if not report["findings"]:
        lines.append("All subscriptions are inside policy.")
    return "\n".join(lines)


def render_plan(items):
    lines = ["# Subscription renewal plan (by cancel-by date)", ""]
    if not items:
        lines.append("No live subscriptions.")
    for item in items:
        lines.append(f"- [ ] decide by {item['cancel_by']}: {item['id']} ({item['vendor']}, "
                     f"owner: {item['owner'] or 'UNASSIGNED'}) renews {item['renewal_date']} "
                     f"for {item['amount']}/{item['period']} "
                     f"(~{item['monthly_equivalent']}/month, "
                     f"{'auto-renew' if item['auto_renew'] else 'manual'}, {item['status']})")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="check an inventory against policy")
    check.add_argument("inventory")
    check.add_argument("--as-of", help="ISO date to evaluate at (default: today)")
    check.add_argument("--json", action="store_true")
    check.add_argument("--fail-on-warning", action="store_true")
    plan = sub.add_parser("plan", help="renewal decisions ordered by cancel-by date")
    plan.add_argument("inventory")
    plan.add_argument("--as-of")
    plan.add_argument("--json", action="store_true")
    finger = sub.add_parser("fingerprint", help="canonical SHA-256 of the inventory")
    finger.add_argument("inventory")
    args = parser.parse_args(argv)
    try:
        as_of = parse_date(args.as_of, "--as-of") if getattr(args, "as_of", None) else None
        if args.command == "fingerprint":
            print(evaluate(args.inventory, as_of)["fingerprint"])
            return 0
        if args.command == "plan":
            items = renewal_plan(args.inventory, as_of)
            print(json.dumps(items, indent=2) if args.json else render_plan(items),
                  end="\n" if args.json else "")
            return 0
        report = evaluate(args.inventory, as_of)
        print(json.dumps(report, indent=2) if args.json else render_text(report))
        if report["counts"]["breaking"]:
            return 3
        if report["verdict"] == "PASS_WITH_WARNINGS":
            return 3 if args.fail_on_warning else 2
        return 0
    except (GateError, ValueError, TypeError, AttributeError, KeyError,
            OverflowError, RecursionError) as exc:
        print(f"gate error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
