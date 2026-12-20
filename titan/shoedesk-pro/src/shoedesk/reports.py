"""Reports for ShoeDesk Pro. Read-only; money grouped by currency.

Currencies are never mixed or converted: every money report either
filters to the shop currency or returns a per-currency breakdown.
"""
from __future__ import annotations

from . import domain as d
from .errors import ValidationError


class Reports:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def _currency(self):
        return self.store.settings()["currency"]

    def _jobs(self):
        return self.store.all("jobs")

    def summary(self, today=None):
        svc = self.service
        today_day = d.parse_date(today, "today", allow_empty=True) \
            or svc.today()
        currency = self._currency()
        jobs = self._jobs()
        open_jobs = [j for j in jobs
                     if j["status"] in d.ACTIVE_JOB_STATUSES]
        overdue = [j for j in jobs
                   if svc._job_overdue(j, today_day)]
        ready = [j for j in jobs
                 if j["status"] in ("ready", "unclaimed")]
        by_currency = {}
        for job in jobs:
            if job["status"] == "cancelled":
                continue
            entry = by_currency.setdefault(job["currency"], {
                "currency": job["currency"], "jobs": 0,
                "total_cents": 0, "balance_cents": 0})
            entry["jobs"] += 1
            entry["total_cents"] += job["total_cents"]
            entry["balance_cents"] += svc.job_balance_cents(job)
        payments = self.store.all("payments")
        refunds = self.store.all("refunds")
        payouts = self.store.all("payouts")
        collected = sum(p["amount_cents"] for p in payments
                        if p["currency"] == currency
                        and p["method"] not in ("account",
                                                "gift_card"))
        refunded = sum(r["amount_cents"] for r in refunds
                       if r["currency"] == currency
                       and r["method"] not in ("account",
                                               "gift_card"))
        paid_out = sum(p["amount_cents"] for p in payouts
                       if p["currency"] == currency)
        return {
            "date": today_day.isoformat(),
            "currency": currency,
            "customers": len(svc.list_customers()),
            "staff": len(svc.list_staff()),
            "jobs_total": len(jobs),
            "jobs_open": len(open_jobs),
            "overdue_jobs": len(overdue),
            "ready_jobs": len(ready),
            "unclaimed_jobs": len([j for j in jobs
                                   if j["status"] == "unclaimed"]),
            "picked_up_jobs": len([j for j in jobs
                                   if j["status"] == "picked_up"]),
            "low_stock_items": len(svc.low_stock_items()),
            "open_claims": len([c for c in self.store.all("claims")
                                if c["status"] in
                                ("open", "investigating",
                                 "approved")]),
            # Expired cards holding a balance are still a
            # liability (payable via cancel/refund), so they
            # stay in the figure until paid out.
            "gift_card_liability_cents": sum(
                c["balance_cents"] for c in
                self.store.all("gift_cards")
                if c["status"] in ("active", "expired")
                and c["currency"] == currency),
            "collected_cents": collected,
            "refunded_cents": refunded,
            "payouts_cents": paid_out,
            "net_collected_cents": collected - refunded - paid_out,
            "outstanding_cents": by_currency.get(
                currency, {}).get("balance_cents", 0),
            "by_currency": by_currency,
            "mixed_currencies": len(by_currency) > 1,
        }

    def pipeline(self):
        counts = {status: 0 for status in d.JOB_STATUSES}
        value = {status: 0 for status in d.JOB_STATUSES}
        for job in self._jobs():
            counts[job["status"]] += 1
            if job["currency"] == self._currency():
                value[job["status"]] += job["total_cents"]
        return {"currency": self._currency(),
                "counts": counts, "value_cents": value}

    def overdue(self, today=None):
        svc = self.service
        today_day = d.parse_date(today, "today", allow_empty=True) \
            or svc.today()
        jobs = []
        for job in self._jobs():
            if svc._job_overdue(job, today_day):
                promised = d.parse_date(job["promised_on"])
                jobs.append(dict(
                    job, days_overdue=(today_day - promised).days,
                    balance_cents=svc.job_balance_cents(job)))
        ready = []
        for job in svc.unclaimed_jobs(as_of=today_day):
            ready.append(job)
        jobs.sort(key=lambda j: -j["days_overdue"])
        ready.sort(key=lambda j: -j["days_ready"])
        return {"date": today_day.isoformat(), "jobs": jobs,
                "ready": ready}

    def revenue_by_service(self, since=None, until=None):
        """Billed line revenue by service category, per currency."""
        since_day = d.parse_date(since, "since", allow_empty=True)
        until_day = d.parse_date(until, "until", allow_empty=True)
        if since_day and until_day and until_day < since_day:
            raise ValidationError("until precedes since", "RANGE")
        jobs = {j["id"]: j for j in self._jobs()
                if j["status"] != "cancelled"}
        grouped = {}
        for line in self.store.all("job_lines"):
            job = jobs.get(line["job_id"])
            if job is None:
                continue
            if since_day and job["intake_on"] \
                    < since_day.isoformat():
                continue
            if until_day and job["intake_on"] \
                    > until_day.isoformat():
                continue
            key = (job["currency"], line["category"])
            entry = grouped.setdefault(key, {
                "currency": job["currency"],
                "category": line["category"], "lines": 0,
                "quantity": 0, "revenue_cents": 0})
            entry["lines"] += 1
            entry["quantity"] += line["quantity"]
            entry["revenue_cents"] += line["line_total_cents"]
        rows = sorted(grouped.values(),
                      key=lambda r: (r["currency"],
                                     -r["revenue_cents"]))
        return {"rows": rows}

    def revenue_by_month(self):
        """Collected money (net of refunds/payouts) by month."""
        grouped = {}
        for payment in self.store.all("payments"):
            if payment["method"] in ("account", "gift_card"):
                continue
            month = (payment["paid_on"] or "")[:7]
            if not month:
                continue
            key = (payment["currency"], month)
            entry = grouped.setdefault(key, {
                "currency": payment["currency"], "month": month,
                "collected_cents": 0, "refunded_cents": 0,
                "payouts_cents": 0, "net_cents": 0})
            entry["collected_cents"] += payment["amount_cents"]
        for refund in self.store.all("refunds"):
            if refund["method"] in ("account", "gift_card"):
                continue
            month = (refund["refunded_on"] or "")[:7]
            if not month:
                continue
            key = (refund["currency"], month)
            entry = grouped.setdefault(key, {
                "currency": refund["currency"], "month": month,
                "collected_cents": 0, "refunded_cents": 0,
                "payouts_cents": 0, "net_cents": 0})
            entry["refunded_cents"] += refund["amount_cents"]
        for payout in self.store.all("payouts"):
            month = (payout["paid_on"] or "")[:7]
            if not month:
                continue
            key = (payout["currency"], month)
            entry = grouped.setdefault(key, {
                "currency": payout["currency"], "month": month,
                "collected_cents": 0, "refunded_cents": 0,
                "payouts_cents": 0, "net_cents": 0})
            entry["payouts_cents"] += payout["amount_cents"]
        for entry in grouped.values():
            entry["net_cents"] = entry["collected_cents"] \
                - entry["refunded_cents"] - entry["payouts_cents"]
        return {"rows": [grouped[key] for key in sorted(grouped)]}

    def customer_balances(self):
        """Open balances grouped by customer AND currency."""
        svc = self.service
        grouped = {}
        for job in self._jobs():
            if job["status"] == "cancelled":
                continue
            balance = svc.job_balance_cents(job)
            if balance == 0:
                continue
            key = (job["customer_id"], job["currency"])
            entry = grouped.setdefault(key, {
                "customer_id": job["customer_id"],
                "currency": job["currency"], "jobs": 0,
                "balance_cents": 0})
            entry["jobs"] += 1
            entry["balance_cents"] += balance
        names = {c["id"]: c["name"] for c in
                 svc.list_customers(include_inactive=True)}
        rows = [dict(entry, customer_name=names.get(
            entry["customer_id"], ""))
            for entry in grouped.values()]
        rows.sort(key=lambda r: (r["currency"],
                                 -r["balance_cents"]))
        totals = {}
        for row in rows:
            totals[row["currency"]] = totals.get(
                row["currency"], 0) + row["balance_cents"]
        return {"rows": rows, "totals_by_currency": totals}

    def staff_workload(self):
        svc = self.service
        rows = []
        for member in svc.list_staff(include_inactive=True):
            assignments = self.store.all(
                "assignments", "staff_id = ?", (member["id"],))
            rows.append({
                "staff_id": member["id"], "name": member["name"],
                "role": member["role"], "active": member["active"],
                "assigned": len([a for a in assignments
                                 if a["status"] == "assigned"]),
                "in_progress": len([a for a in assignments
                                    if a["status"]
                                    == "in_progress"]),
                "done": len([a for a in assignments
                             if a["status"] == "done"]),
                "bench_minutes": sum(
                    a["minutes"] for a in assignments
                    if a["status"] == "done"),
            })
        return {"rows": rows}

    def expenses_by_category(self, month=None):
        grouped = {}
        for expense in self.store.all("expenses"):
            if expense.get("deleted_at"):
                continue
            if month and not expense["spent_on"].startswith(month):
                continue
            key = (expense["currency"], expense["category"])
            entry = grouped.setdefault(key, {
                "currency": expense["currency"],
                "category": expense["category"], "count": 0,
                "amount_cents": 0})
            entry["count"] += 1
            entry["amount_cents"] += expense["amount_cents"]
        return {"month": month or "",
                "rows": [grouped[key] for key in sorted(grouped)]}

    def profit_summary(self, month=None):
        """Net collected minus expenses, per currency.

        Cash-basis: money actually collected (excluding account
        charges and gift-card tenders, which are not new cash)
        minus refunds, payouts and expenses in the period.
        """
        def in_month(day):
            return not month or (day or "").startswith(month)

        grouped = {}

        def entry(currency):
            return grouped.setdefault(currency, {
                "currency": currency, "collected_cents": 0,
                "refunded_cents": 0, "payouts_cents": 0,
                "expenses_cents": 0, "profit_cents": 0})

        for payment in self.store.all("payments"):
            if payment["method"] in ("account", "gift_card"):
                continue
            if in_month(payment["paid_on"]):
                entry(payment["currency"])["collected_cents"] \
                    += payment["amount_cents"]
        for refund in self.store.all("refunds"):
            if refund["method"] in ("account", "gift_card"):
                continue
            if in_month(refund["refunded_on"]):
                entry(refund["currency"])["refunded_cents"] \
                    += refund["amount_cents"]
        for payout in self.store.all("payouts"):
            if in_month(payout["paid_on"]):
                entry(payout["currency"])["payouts_cents"] \
                    += payout["amount_cents"]
        for expense in self.store.all("expenses"):
            if expense.get("deleted_at"):
                continue
            if in_month(expense["spent_on"]):
                entry(expense["currency"])["expenses_cents"] \
                    += expense["amount_cents"]
        for row in grouped.values():
            row["profit_cents"] = row["collected_cents"] \
                - row["refunded_cents"] - row["payouts_cents"] \
                - row["expenses_cents"]
        return {"month": month or "",
                "rows": [grouped[key] for key in sorted(grouped)]}

    def turnaround(self):
        """Intake-to-ready days for finished/ready jobs."""
        days = []
        for job in self._jobs():
            if job["ready_on"] and job["intake_on"]:
                intake = d.parse_date(job["intake_on"])
                ready = d.parse_date(job["ready_on"])
                days.append((ready - intake).days)
        if not days:
            return {"jobs": 0, "average_days": None,
                    "median_days": None, "max_days": None}
        ordered = sorted(days)
        middle = len(ordered) // 2
        if len(ordered) % 2:
            median = ordered[middle]
        else:
            median = (ordered[middle - 1] + ordered[middle]) / 2
        return {"jobs": len(days),
                "average_days": round(sum(days) / len(days), 2),
                "median_days": median,
                "max_days": max(days)}

    def on_time_rate(self, today=None):
        svc = self.service
        today_day = d.parse_date(today, "today", allow_empty=True) \
            or svc.today()
        finished = [j for j in self._jobs()
                    if j["ready_on"] and j["promised_on"]]
        on_time = [j for j in finished
                   if j["ready_on"] <= j["promised_on"]]
        open_overdue = [j for j in self._jobs()
                        if svc._job_overdue(j, today_day)]
        return {
            "finished_jobs": len(finished),
            "on_time_jobs": len(on_time),
            "on_time_rate": (round(len(on_time) / len(finished), 4)
                             if finished else None),
            "open_overdue_jobs": len(open_overdue),
        }

    def end_of_day(self, on=None):
        """Expected cash/card totals for one day, by method."""
        svc = self.service
        day = d.parse_date(on, "on", allow_empty=True) or svc.today()
        day_text = day.isoformat()
        by_method = {}

        def bucket(method, currency):
            return by_method.setdefault((currency, method), {
                "currency": currency, "method": method,
                "collected_cents": 0, "refunded_cents": 0,
                "payouts_cents": 0, "net_cents": 0})

        for payment in self.store.all("payments"):
            if payment["paid_on"] == day_text:
                bucket(payment["method"],
                       payment["currency"])["collected_cents"] \
                    += payment["amount_cents"]
        for refund in self.store.all("refunds"):
            if refund["refunded_on"] == day_text:
                bucket(refund["method"],
                       refund["currency"])["refunded_cents"] \
                    += refund["amount_cents"]
        for payout in self.store.all("payouts"):
            if payout["paid_on"] == day_text:
                bucket(payout["method"],
                       payout["currency"])["payouts_cents"] \
                    += payout["amount_cents"]
        for row in by_method.values():
            row["net_cents"] = row["collected_cents"] \
                - row["refunded_cents"] - row["payouts_cents"]
        return {"date": day_text,
                "rows": [by_method[key]
                         for key in sorted(by_method)]}

    def low_stock(self):
        return {"rows": self.service.low_stock_items()}

    def retail_summary(self, month=None):
        grouped = {}
        for sale in self.store.all("retail_sales"):
            if month and not sale["sold_on"].startswith(month):
                continue
            entry = grouped.setdefault(sale["currency"], {
                "currency": sale["currency"], "sales": 0,
                "subtotal_cents": 0, "discount_cents": 0,
                "total_cents": 0, "refunded_cents": 0,
                "net_cents": 0})
            entry["sales"] += 1
            entry["subtotal_cents"] += sale["subtotal_cents"]
            entry["discount_cents"] += sale["discount_cents"]
            entry["total_cents"] += sale["total_cents"]
            entry["refunded_cents"] += sale["refunded_cents"]
            entry["net_cents"] = entry["total_cents"] \
                - entry["refunded_cents"]
        return {"month": month or "",
                "rows": [grouped[key] for key in sorted(grouped)]}
