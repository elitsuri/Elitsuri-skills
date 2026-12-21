"""Currency-grouped reports for WatchDesk Pro.

Money from different currencies is never mixed or converted: every
money report groups by currency. Counts and rates carry honest
denominators.
"""
from __future__ import annotations

from . import domain as d


def _group(pairs):
    totals = {}
    for currency, amount in pairs:
        totals[currency] = totals.get(currency, 0) + amount
    return [{"currency": key, "amount_cents": totals[key]}
            for key in sorted(totals)]


class Reports:
    def __init__(self, service):
        self.svc = service
        self.store = service.store

    def _currency(self):
        return self.svc.settings()["currency"]

    def summary(self, today=None):
        day = d.parse_date(today, "today", allow_empty=True) \
            or self.svc.today()
        jobs = self.store.rows("jobs")
        by_status = {}
        for job in jobs:
            by_status[job["status"]] = \
                by_status.get(job["status"], 0) + 1
        open_jobs = [j for j in jobs
                     if j["status"] in d.ACTIVE_JOB_STATUSES]
        return {
            "date": day.isoformat(),
            "business_name": self.svc.settings()["business_name"],
            "currency": self._currency(),
            "customers": len(self.svc.list_customers()),
            "watches_registered": len(self.store.rows("watches")),
            "jobs_total": len(jobs),
            "jobs_by_status": by_status,
            "open_jobs": len(open_jobs),
            "overdue_jobs": len([j for j in jobs
                                 if self.svc._job_overdue(j, day)]),
            "unclaimed_jobs": len(self.svc.unclaimed_jobs(day)),
            "open_balance_by_currency": _group(
                (j["currency"], self.svc.job_balance_cents(j))
                for j in open_jobs),
            # On-account balances are shop-currency only (account
            # tender is refused in any other currency), so this
            # scalar is never a mix of currencies.
            "account_receivable_cents": sum(
                c["account_balance_cents"]
                for c in self.store.rows("customers")),
            "account_receivable_currency": self._currency(),
            "low_stock_items": len(self.svc.low_stock_items()),
            "gift_card_liability_by_currency": _group(
                (c["currency"], c["balance_cents"])
                for c in self.store.rows("gift_cards")
                if c["status"] in ("active", "exhausted",
                                   "expired")),
            "open_claims": len([c for c in self.store.rows("claims")
                                if c["status"] in (
                                    "open", "investigating",
                                    "approved")]),
        }

    def pipeline(self):
        jobs = self.store.rows("jobs")
        stages = []
        for status in d.JOB_STATUSES:
            in_stage = [j for j in jobs if j["status"] == status]
            stages.append({
                "status": status, "count": len(in_stage),
                "balance_by_currency": _group(
                    (j["currency"],
                     self.svc.job_balance_cents(j))
                    for j in in_stage)})
        return {"stages": stages}

    def overdue(self, today=None):
        day = d.parse_date(today, "today", allow_empty=True) \
            or self.svc.today()
        overdue = [self.svc.job_detail(j["id"])
                   for j in self.store.rows("jobs")
                   if self.svc._job_overdue(j, day)]
        return {"date": day.isoformat(), "overdue": overdue,
                "unclaimed": self.svc.unclaimed_jobs(day)}

    def revenue_by_service(self, since=None, until=None):
        totals = {}
        for line in self.store.rows("job_lines"):
            job = self.store.row("jobs", line["job_id"])
            if job["status"] == "cancelled":
                continue
            if since and job["intake_on"] < str(since):
                continue
            if until and job["intake_on"] > str(until):
                continue
            key = (line["category"], job["currency"])
            entry = totals.setdefault(key, {
                "category": line["category"],
                "currency": job["currency"], "lines": 0,
                "amount_cents": 0})
            entry["lines"] += 1
            entry["amount_cents"] += line["line_total_cents"]
        return {"by_category": [totals[key]
                                for key in sorted(totals)]}

    def revenue_by_month(self):
        totals = {}
        for payment in self.store.rows("payments"):
            # Cash actually collected, counted once: account
            # charges are not collected until settled (settlements
            # count), and a gift card counts at sale, not again at
            # redemption.
            if payment["method"] in ("account", "gift_card"):
                continue
            key = (payment["paid_on"][:7], payment["currency"])
            entry = totals.setdefault(key, {
                "month": key[0], "currency": key[1],
                "collected_cents": 0, "refunded_cents": 0,
                "net_cents": 0})
            entry["collected_cents"] += payment["amount_cents"]
        for refund in self.store.rows("refunds"):
            if refund["method"] in ("account", "gift_card"):
                continue
            key = (refund["refunded_on"][:7], refund["currency"])
            entry = totals.setdefault(key, {
                "month": key[0], "currency": key[1],
                "collected_cents": 0, "refunded_cents": 0,
                "net_cents": 0})
            entry["refunded_cents"] += refund["amount_cents"]
        for entry in totals.values():
            entry["net_cents"] = entry["collected_cents"] \
                - entry["refunded_cents"]
        return {"by_month": [totals[key] for key in sorted(totals)]}

    def customer_balances(self):
        rows = []
        for customer in self.store.rows("customers"):
            jobs = [j for j in self.store.rows(
                "jobs", "customer_id=?", (customer["id"],))
                if j["status"] != "cancelled"]
            balances = _group(
                (j["currency"], self.svc.job_balance_cents(j))
                for j in jobs)
            if customer["account_balance_cents"] or any(
                    b["amount_cents"] for b in balances):
                rows.append({
                    "customer_id": customer["id"],
                    "name": customer["name"],
                    "account_balance_cents":
                        customer["account_balance_cents"],
                    "credit_limit_cents":
                        customer["credit_limit_cents"],
                    "job_balance_by_currency": balances})
        return {"customers": rows}

    def staff_workload(self):
        rows = []
        for person in self.svc.list_staff(include_inactive=True):
            assignments = self.store.rows(
                "assignments", "staff_id=?", (person["id"],))
            rows.append({
                "staff_id": person["id"], "name": person["name"],
                "role": person["role"],
                "assigned": len([a for a in assignments
                                 if a["status"] == "assigned"]),
                "in_progress": len([a for a in assignments
                                    if a["status"]
                                    == "in_progress"]),
                "done": len([a for a in assignments
                             if a["status"] == "done"]),
                "bench_minutes_done": sum(
                    a["minutes"] for a in assignments
                    if a["status"] == "done")})
        return {"staff": rows}

    def expenses_by_category(self, month=None):
        totals = {}
        for expense in self.svc.list_expenses():
            if month and expense["spent_on"][:7] != str(month):
                continue
            key = (expense["category"], expense["currency"])
            entry = totals.setdefault(key, {
                "category": key[0], "currency": key[1],
                "count": 0, "amount_cents": 0})
            entry["count"] += 1
            entry["amount_cents"] += expense["amount_cents"]
        return {"by_category": [totals[key]
                                for key in sorted(totals)]}

    def profit_summary(self, month=None):
        def in_month(day):
            return not month or day[:7] == str(month)

        by_currency = {}

        def entry(currency):
            return by_currency.setdefault(currency, {
                "currency": currency, "collected_cents": 0,
                "refunded_cents": 0, "payouts_cents": 0,
                "expenses_cents": 0, "net_cents": 0})

        for payment in self.store.rows("payments"):
            # Gift-card money counts once, at sale (cash in;
            # liability tracked separately); redemption is not new
            # money. Account money counts at settlement.
            if payment["method"] in ("account", "gift_card"):
                continue
            if in_month(payment["paid_on"]):
                entry(payment["currency"])["collected_cents"] \
                    += payment["amount_cents"]
        for refund in self.store.rows("refunds"):
            if refund["method"] in ("account", "gift_card"):
                continue
            if in_month(refund["refunded_on"]):
                entry(refund["currency"])["refunded_cents"] \
                    += refund["amount_cents"]
        for payout in self.store.rows("payouts"):
            if in_month(payout["paid_on"]):
                entry(payout["currency"])["payouts_cents"] \
                    += payout["amount_cents"]
        for expense in self.svc.list_expenses():
            if in_month(expense["spent_on"]):
                entry(expense["currency"])["expenses_cents"] \
                    += expense["amount_cents"]
        for bucket in by_currency.values():
            bucket["net_cents"] = (
                bucket["collected_cents"]
                - bucket["refunded_cents"]
                - bucket["payouts_cents"]
                - bucket["expenses_cents"])
        return {"month": month or "all",
                "by_currency": [by_currency[key]
                                for key in sorted(by_currency)]}

    def turnaround(self):
        days = []
        for job in self.store.rows("jobs"):
            if job["ready_on"] and job["intake_on"]:
                days.append((d.parse_date(job["ready_on"])
                             - d.parse_date(job["intake_on"])).days)
        if not days:
            return {"jobs_measured": 0, "average_days": None,
                    "median_days": None, "max_days": None}
        ordered = sorted(days)
        median = ordered[len(ordered) // 2] \
            if len(ordered) % 2 else (
                ordered[len(ordered) // 2 - 1]
                + ordered[len(ordered) // 2]) / 2
        return {"jobs_measured": len(days),
                "average_days": round(sum(days) / len(days), 2),
                "median_days": median, "max_days": max(days)}

    def on_time_rate(self, today=None):
        measured = on_time = 0
        for job in self.store.rows("jobs"):
            if job["ready_on"] and job["promised_on"]:
                measured += 1
                if job["ready_on"] <= job["promised_on"]:
                    on_time += 1
        return {"jobs_measured": measured, "on_time": on_time,
                "rate_bps": (on_time * 10000 // measured)
                if measured else None}

    def end_of_day(self, on=None):
        day = d.parse_date(on, "on", allow_empty=True) \
            or self.svc.today()
        text = day.isoformat()
        buckets = {}

        def bucket(method, currency):
            return buckets.setdefault((method, currency), {
                "method": method, "currency": currency,
                "payments_cents": 0, "refunds_cents": 0,
                "payouts_cents": 0, "expected_cents": 0})

        for payment in self.store.rows(
                "payments", "paid_on=?", (text,)):
            # Till expectation: gift-card redemption and account
            # charges put nothing in the till; gift-card sales and
            # account settlements do (by their cash/card method).
            if payment["method"] in ("account", "gift_card"):
                continue
            bucket(payment["method"],
                   payment["currency"])["payments_cents"] \
                += payment["amount_cents"]
        for refund in self.store.rows(
                "refunds", "refunded_on=?", (text,)):
            if refund["method"] in ("account", "gift_card"):
                continue
            bucket(refund["method"],
                   refund["currency"])["refunds_cents"] \
                += refund["amount_cents"]
        for payout in self.store.rows(
                "payouts", "paid_on=?", (text,)):
            bucket(payout["method"],
                   payout["currency"])["payouts_cents"] \
                += payout["amount_cents"]
        for entry in buckets.values():
            entry["expected_cents"] = (
                entry["payments_cents"] - entry["refunds_cents"]
                - entry["payouts_cents"])
        return {"date": text,
                "by_method": [buckets[key]
                              for key in sorted(buckets)]}

    def low_stock(self):
        return {"items": self.svc.low_stock_items()}

    def retail_summary(self, month=None):
        by_currency = {}
        for sale in self.store.rows("retail_sales"):
            if month and sale["sold_on"][:7] != str(month):
                continue
            entry = by_currency.setdefault(sale["currency"], {
                "currency": sale["currency"], "sales": 0,
                "gross_cents": 0, "discount_cents": 0,
                "refunded_cents": 0, "net_cents": 0})
            entry["sales"] += 1
            entry["gross_cents"] += sale["subtotal_cents"]
            entry["discount_cents"] += sale["discount_cents"]
            entry["refunded_cents"] += sum(
                line["refunded_cents"] for line in self.store.rows(
                    "retail_sale_lines", "sale_id=?",
                    (sale["id"],)))
        for entry in by_currency.values():
            entry["net_cents"] = entry["gross_cents"] \
                - entry["discount_cents"] \
                - entry["refunded_cents"]
        return {"month": month or "all",
                "by_currency": [by_currency[key]
                                for key in sorted(by_currency)]}

    def gift_card_liability(self):
        cards = [c for c in self.store.rows("gift_cards")
                 if c["status"] in ("active", "exhausted",
                                    "expired")]
        return {
            "cards": len(cards),
            "liability_by_currency": _group(
                (c["currency"], c["balance_cents"]) for c in cards),
            "expired_balance_by_currency": _group(
                (c["currency"], c["balance_cents"]) for c in cards
                if c["status"] == "expired")}

    def warranty_expiring(self, within_days=30, today=None):
        day = d.parse_date(today, "today", allow_empty=True) \
            or self.svc.today()
        within = d.require_int(within_days, "within_days", 0, 3650)
        rows = []
        for job in self.store.rows(
                "jobs", "status='picked_up'"):
            if not job["warranty_until"]:
                continue
            remaining = (d.parse_date(job["warranty_until"])
                         - day).days
            if 0 <= remaining <= within:
                rows.append({
                    "job_id": job["id"],
                    "claim_number": job["claim_number"],
                    "customer_id": job["customer_id"],
                    "warranty_until": job["warranty_until"],
                    "days_remaining": remaining})
        return {"within_days": within, "jobs": rows}

    def claims_summary(self):
        by_status = {}
        for claim in self.store.rows("claims"):
            entry = by_status.setdefault(claim["status"], {
                "status": claim["status"], "count": 0,
                "claimed_by_currency": {}, "paid_by_currency": {}})
            entry["count"] += 1
            for field, key in (("claimed_by_currency",
                                "claimed_cents"),
                               ("paid_by_currency", "paid_cents")):
                entry[field][claim["currency"]] = \
                    entry[field].get(claim["currency"], 0) \
                    + claim[key]
        return {"by_status": [by_status[key]
                              for key in sorted(by_status)]}

    def inventory_value(self):
        by_category = {}
        for item in self.svc.list_inventory(
                include_inactive=True):
            entry = by_category.setdefault(item["category"], {
                "category": item["category"], "skus": 0,
                "units": 0, "cost_value_cents": 0,
                "retail_value_cents": 0})
            entry["skus"] += 1
            entry["units"] += item["quantity"]
            entry["cost_value_cents"] += item["quantity"] \
                * item["cost_cents"]
            entry["retail_value_cents"] += item["quantity"] \
                * item["retail_price_cents"]
        return {"currency": self._currency(),
                "by_category": [by_category[key]
                                for key in sorted(by_category)],
                "total_cost_value_cents": sum(
                    e["cost_value_cents"]
                    for e in by_category.values())}
