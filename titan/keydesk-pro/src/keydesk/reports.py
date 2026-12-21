"""Read-only reports for KeyDesk Pro.

Money is always grouped by currency — amounts in different
currencies are never added together or converted. Every report
carries its denominator so a rate is never shown without the count
behind it.
"""
from __future__ import annotations

from collections import Counter
from datetime import timedelta

from . import domain as d
from .errors import ValidationError


def _cash_in(payments):
    """Money that actually arrived. Account charges and gift-card
    tenders are not collections (the settlement / card sale is),
    so counting them would double-count."""
    return [p for p in payments
            if p["method"] not in ("account", "gift_card")]


def _by_currency(rows, amount_field):
    grouped = {}
    for row in rows:
        grouped[row["currency"]] = grouped.get(row["currency"], 0) \
            + row[amount_field]
    return grouped


class Reports:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def summary(self):
        jobs = self.store.all("jobs")
        payments = self.store.all("payments")
        refunds = self.store.all("refunds")
        today = self.service.today().isoformat()
        return {
            "shop_name": self.store.setting("shop_name"),
            "currency": self.store.setting("currency", "USD"),
            "customers": len(self.service.list_customers()),
            "staff": len(self.service.list_staff()),
            "jobs_total": len(jobs),
            "jobs_by_status": dict(Counter(j["status"]
                                           for j in jobs)),
            "jobs_by_kind": dict(Counter(j["kind"] for j in jobs)),
            "open_jobs": sum(1 for j in jobs
                             if j["status"]
                             in d.ACTIVE_JOB_STATUSES),
            "overdue_jobs": len(self.service.list_jobs(
                overdue_only=True)),
            "ready_uncollected": sum(
                1 for j in jobs
                if j["status"] in ("ready", "unclaimed")),
            "collected_by_currency": _by_currency(
                _cash_in(payments), "amount_cents"),
            "refunded_by_currency": _by_currency(
                refunds, "amount_cents"),
            "outstanding_by_currency": _by_currency(
                [self.service.job_detail(j["id"]) for j in jobs
                 if j["status"] in d.ACTIVE_JOB_STATUSES],
                "balance_cents"),
            "low_stock_items": len(self.service.low_stock()),
            "gift_card_liability_by_currency": _by_currency(
                [c for c in self.store.all("gift_cards")
                 if c["status"] == "active"], "balance_cents"),
            "account_receivable_cents": sum(
                c["account_balance_cents"]
                for c in self.store.all("customers")),
            "account_receivable_by_currency":
                self._receivable_by_currency(),
            "outstanding_keys": len(
                self.service.outstanding_keys()),
            "staff_expiry_warnings": len(
                self.service.staff_expiry_warnings()),
            "as_of": today,
        }

    def _receivable_by_currency(self):
        grouped = {}
        for customer in self.store.all("customers"):
            for cur, owed in self.service._account_buckets(
                    customer["id"]).items():
                grouped[cur] = grouped.get(cur, 0) + owed
        return grouped

    def revenue(self, date_from="", date_to=""):
        start = d.parse_date(date_from) if date_from else None
        end = d.parse_date(date_to) if date_to else None

        def in_range(stamp):
            day = d.parse_timestamp(stamp).date()
            return (start is None or day >= start) and \
                (end is None or day <= end)

        payments = [p for p in self.store.all("payments")
                    if in_range(p["created_at"])]
        refunds = [r for r in self.store.all("refunds")
                   if in_range(r["created_at"])]
        payouts = [p for p in self.store.all("payouts")
                   if in_range(p["created_at"])]
        expenses = [e for e in self.store.all("expenses")
                    if not e["deleted_at"] and (start is None
                        or d.parse_date(e["spent_on"]) >= start)
                    and (end is None
                         or d.parse_date(e["spent_on"]) <= end)]
        by_method = {}
        for payment in _cash_in(payments):
            key = (payment["currency"], payment["method"])
            by_method[key] = by_method.get(key, 0) \
                + payment["amount_cents"]
        collected = _by_currency(_cash_in(payments),
                                 "amount_cents")
        refunded = _by_currency(refunds, "amount_cents")
        paid_out = _by_currency(payouts, "amount_cents")
        spent = _by_currency(expenses, "amount_cents")
        currencies = set(collected) | set(refunded) | set(paid_out) \
            | set(spent)
        return {
            "payments": len(payments), "refunds": len(refunds),
            "collected_by_currency": collected,
            "refunded_by_currency": refunded,
            "payouts_by_currency": paid_out,
            "expenses_by_currency": spent,
            "net_by_currency": {
                cur: collected.get(cur, 0) - refunded.get(cur, 0)
                - paid_out.get(cur, 0) - spent.get(cur, 0)
                for cur in currencies},
            "by_method": {f"{cur}/{method}": amount
                          for (cur, method), amount
                          in sorted(by_method.items())},
        }

    def jobs_report(self):
        jobs = self.store.all("jobs")
        details = [self.service.job_detail(j["id"]) for j in jobs]
        return {
            "total": len(jobs),
            "by_status": dict(Counter(j["status"] for j in jobs)),
            "by_kind": dict(Counter(j["kind"] for j in jobs)),
            "by_rush": dict(Counter(j["rush_level"] for j in jobs)),
            "rework_total": sum(j["rework_count"] for j in jobs),
            "value_by_currency": _by_currency(details,
                                              "total_cents"),
            "outstanding_by_currency": _by_currency(
                [x for x in details
                 if x["status"] in d.ACTIVE_JOB_STATUSES],
                "balance_cents"),
            "overdue": [j["ticket_number"] for j in
                        self.service.list_jobs(overdue_only=True)],
        }

    def callouts(self):
        jobs = [j for j in self.store.all("jobs")
                if j["kind"] == "callout"]
        return {
            "total": len(jobs),
            "by_reason": dict(Counter(j["callout_reason"]
                                      for j in jobs)),
            "by_status": dict(Counter(j["status"] for j in jobs)),
            "id_verified": sum(1 for j in jobs if j["id_verified"]),
            "id_unverified_open": sum(
                1 for j in jobs if not j["id_verified"]
                and j["status"] in d.ACTIVE_JOB_STATUSES),
            "after_hours": sum(1 for j in jobs if j["after_hours"]),
            "travel_fees_by_currency": _by_currency(
                jobs, "travel_fee_cents"),
            "value_by_currency": _by_currency(jobs, "total_cents"),
        }

    def service_mix(self):
        lines = self.store.all("job_lines")
        jobs = {j["id"]: j for j in self.store.all("jobs")}
        mix = {}
        for line in lines:
            key = line["service_code"] or "(custom)"
            entry = mix.setdefault(key, {
                "lines": 0, "quantity": 0,
                "revenue_by_currency": {}})
            entry["lines"] += 1
            entry["quantity"] += line["quantity"]
            currency = jobs[line["job_id"]]["currency"]
            entry["revenue_by_currency"][currency] = \
                entry["revenue_by_currency"].get(currency, 0) \
                + line["line_total_cents"]
        return {"lines": len(lines), "by_service": mix}

    def inventory_report(self):
        items = self.service.list_inventory()
        return {
            "items": len(items),
            "units_on_hand": sum(i["quantity"] for i in items),
            "stock_value_at_cost_cents": sum(
                i["quantity"] * i["cost_cents"] for i in items),
            "low_stock": [{"sku": i["sku"], "name": i["name"],
                           "quantity": i["quantity"],
                           "reorder_level": i["reorder_level"]}
                          for i in items
                          if i["quantity"] <= i["reorder_level"]],
            "restricted_blanks": sum(
                1 for i in items if i["restricted"]),
            "by_category": dict(Counter(i["category"]
                                        for i in items)),
            "moves": len(self.store.all("stock_moves")),
        }

    def master_key_report(self):
        systems = self.service.list_master_systems(
            active_only=False)
        registry = self.store.all("key_registry")
        return {
            "systems": len(systems),
            "active_systems": sum(1 for s in systems
                                  if s["active"]),
            "keys_issued": sum(1 for r in registry
                               if r["status"] == "issued"),
            "keys_returned": sum(1 for r in registry
                                 if r["status"] == "returned"),
            "keys_lost": sum(1 for r in registry
                             if r["status"] == "lost"),
            "keys_destroyed": sum(1 for r in registry
                                  if r["status"] == "destroyed"),
            "issued_by_level": dict(Counter(
                r["level"] for r in registry
                if r["status"] == "issued")),
            "lost_keys": [{"tag_code": r["tag_code"],
                           "system_id": r["system_id"],
                           "holder_name": r["holder_name"]}
                          for r in registry
                          if r["status"] == "lost"],
        }

    def staff_report(self):
        staff = self.service.list_staff(active_only=False)
        return {
            "staff": len(staff),
            "active": sum(1 for s in staff if s["active"]),
            "by_role": dict(Counter(s["role"] for s in staff
                                    if s["active"])),
            "expiry_warnings": self.service
            .staff_expiry_warnings(),
            "shifts": len([x for x in self.store.all("shifts")
                           if not x["deleted_at"]]),
            "assignments_done": len(self.service.list_assignments(
                status="done")),
        }

    def payroll_report(self, date_from="", date_to=""):
        return {"payroll": [
            self.service.payroll(s["id"], date_from, date_to)
            for s in self.service.list_staff()]}

    def gift_cards_report(self):
        cards = self.store.all("gift_cards")
        return {
            "cards": len(cards),
            "by_status": dict(Counter(c["status"] for c in cards)),
            "liability_by_currency": _by_currency(
                [c for c in cards if c["status"] == "active"],
                "balance_cents"),
            "issued_by_currency": _by_currency(cards,
                                               "initial_cents"),
            "ledger_entries": len(
                self.store.all("gift_card_ledger")),
        }

    def claims_report(self):
        claims = self.store.all("claims")
        return {
            "claims": len(claims),
            "by_status": dict(Counter(c["status"] for c in claims)),
            "by_kind": dict(Counter(c["kind"] for c in claims)),
            "claimed_by_currency": _by_currency(claims,
                                                "claimed_cents"),
            "approved_by_currency": _by_currency(claims,
                                                 "approved_cents"),
            "paid_by_currency": _by_currency(claims, "paid_cents"),
        }

    def unclaimed_report(self, as_of=None):
        day = d.parse_date(as_of) if as_of else self.service.today()
        free_days = self.service._setting_int("free_storage_days")
        disposal_days = self.service._setting_int(
            "disposal_after_days")
        rows = []
        for job in self.store.all("jobs"):
            if job["status"] not in ("ready", "unclaimed") \
                    or not job["ready_on"]:
                continue
            ready_on = d.parse_date(job["ready_on"])
            age = (day - ready_on).days
            rows.append({
                "job_id": job["id"],
                "ticket_number": job["ticket_number"],
                "kind": job["kind"], "ready_on": job["ready_on"],
                "days_waiting": age,
                "past_free_storage": age > free_days,
                "storage_fee_cents": job["storage_fee_cents"],
                "warnings": len(self.store.find(
                    "warnings", job_id=job["id"])),
                "disposal_eligible_on": (
                    ready_on + timedelta(days=disposal_days)
                ).isoformat(),
            })
        return {"waiting": len(rows), "jobs": rows}

    def invoices_report(self):
        invoices = self.store.all("invoices")
        live = [i for i in invoices if i["status"] != "void"]
        return {
            "invoices": len(invoices),
            "by_status": dict(Counter(i["status"]
                                      for i in invoices)),
            "by_kind": dict(Counter(i["kind"] for i in invoices)),
            "gross_by_currency": _by_currency(live, "gross_cents"),
            "vat_by_currency": _by_currency(live, "vat_cents"),
            "open_by_currency": _by_currency(
                [i for i in live if i["status"] == "open"],
                "gross_cents"),
        }

    def customer_balances(self):
        customers = self.store.all("customers")
        owing = [c for c in customers
                 if c["account_balance_cents"] > 0]
        return {
            "customers": len(customers),
            "owing_on_account": len(owing),
            "receivable_cents": sum(
                c["account_balance_cents"] for c in owing),
            "receivable_by_currency":
                self._receivable_by_currency(),
            "at_credit_limit": sum(
                1 for c in owing
                if c["account_balance_cents"]
                >= c["credit_limit_cents"] > 0),
            "balances": [{"customer_id": c["id"], "name": c["name"],
                          "balance_cents":
                              c["account_balance_cents"],
                          "credit_limit_cents":
                              c["credit_limit_cents"]}
                         for c in owing],
        }

    def expenses_report(self):
        expenses = [e for e in self.store.all("expenses")
                    if not e["deleted_at"]]
        by_category = {}
        for expense in expenses:
            key = f"{expense['currency']}/{expense['category']}"
            by_category[key] = by_category.get(key, 0) \
                + expense["amount_cents"]
        return {"expenses": len(expenses),
                "total_by_currency": _by_currency(expenses,
                                                  "amount_cents"),
                "by_category": by_category}

    def end_of_day(self, day=None):
        """Reconcile one day's money: in, out, and by method."""
        target = d.parse_date(day) if day else self.service.today()

        def on_day(stamp):
            return d.parse_timestamp(stamp).date() == target

        payments = [p for p in self.store.all("payments")
                    if on_day(p["created_at"])]
        refunds = [r for r in self.store.all("refunds")
                   if on_day(r["created_at"])]
        payouts = [p for p in self.store.all("payouts")
                   if on_day(p["created_at"])]
        expenses = [e for e in self.store.all("expenses")
                    if not e["deleted_at"]
                    and d.parse_date(e["spent_on"]) == target]
        cash_in = {}
        for payment in payments:
            if payment["method"] in ("gift_card", "account"):
                continue  # not drawer money
            cash_in[payment["currency"]] = cash_in.get(
                payment["currency"], 0) + payment["amount_cents"]
        cash_out = {}
        for row in refunds + payouts:
            if row["method"] in ("gift_card", "account"):
                continue
            cash_out[row["currency"]] = cash_out.get(
                row["currency"], 0) + row["amount_cents"]
        for expense in expenses:
            cash_out[expense["currency"]] = cash_out.get(
                expense["currency"], 0) + expense["amount_cents"]
        currencies = set(cash_in) | set(cash_out)
        return {
            "date": target.isoformat(),
            "payments": len(payments), "refunds": len(refunds),
            "payouts": len(payouts), "expenses": len(expenses),
            "collected_by_currency": _by_currency(
                _cash_in(payments), "amount_cents"),
            "refunded_by_currency": _by_currency(
                refunds, "amount_cents"),
            "drawer_in_by_currency": cash_in,
            "drawer_out_by_currency": cash_out,
            "expected_drawer_by_currency": {
                cur: cash_in.get(cur, 0) - cash_out.get(cur, 0)
                for cur in currencies},
            "jobs_intake": sum(
                1 for j in self.store.all("jobs")
                if j["intake_on"] == target.isoformat()),
            "jobs_completed": sum(
                1 for j in self.store.all("jobs")
                if j["completed_on"] == target.isoformat()),
            "invoices_issued": sum(
                1 for i in self.store.all("invoices")
                if i["issued_on"] == target.isoformat()),
        }

    def report(self, name, **kwargs):
        handlers = {
            "summary": self.summary, "revenue": self.revenue,
            "jobs": self.jobs_report, "callouts": self.callouts,
            "service-mix": self.service_mix,
            "inventory": self.inventory_report,
            "master-keys": self.master_key_report,
            "staff": self.staff_report,
            "payroll": self.payroll_report,
            "gift-cards": self.gift_cards_report,
            "claims": self.claims_report,
            "unclaimed": self.unclaimed_report,
            "invoices": self.invoices_report,
            "customer-balances": self.customer_balances,
            "expenses": self.expenses_report,
            "end-of-day": self.end_of_day,
        }
        if name not in handlers:
            raise ValidationError(
                f"unknown report {name}; choose from: "
                + ", ".join(sorted(handlers)))
        return handlers[name](**kwargs)

    REPORT_NAMES = ("summary", "revenue", "jobs", "callouts",
                    "service-mix", "inventory", "master-keys",
                    "staff", "payroll", "gift-cards", "claims",
                    "unclaimed", "invoices", "customer-balances",
                    "expenses", "end-of-day")
