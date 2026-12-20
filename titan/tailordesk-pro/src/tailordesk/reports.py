"""Reports for TailorDesk Pro.

Money is grouped by currency and never summed across currencies;
headline figures are the studio currency. Rates report ``null``
when there is no denominator instead of a flattering fake number.
Cancelled jobs never count as revenue, due, or overdue.
"""
from __future__ import annotations

from . import domain as d


class Reports:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def _jobs(self):
        return [self.service.job_detail(j["id"])
                for j in self.store.all("jobs")]

    def summary(self, today=None):
        today = today or self.service.today()
        settings = self.service.settings()
        currency = settings["currency"]
        jobs = self._jobs()

        def bucket(code):
            return {"jobs": 0, "booked_cents": 0, "paid_cents": 0,
                    "refunded_cents": 0, "balance_cents": 0,
                    "held_on_cancelled_cents": 0}

        by_currency = {}
        for job in jobs:
            entry = by_currency.setdefault(job["currency"],
                                           bucket(job["currency"]))
            entry["jobs"] += 1
            if job["status"] != "cancelled":
                entry["booked_cents"] += job["total_cents"]
            else:
                # Money still held on cancelled work is a
                # liability owed back, never invisible.
                entry["held_on_cancelled_cents"] += max(
                    0, job["paid_cents"] - job["refunded_cents"])
            entry["paid_cents"] += job["paid_cents"]
            entry["refunded_cents"] += job["refunded_cents"]
            entry["balance_cents"] += job["balance_cents"]
        head = by_currency.get(currency, bucket(currency))
        pipeline = {status: 0 for status in d.JOB_STATUSES}
        for job in jobs:
            pipeline[job["status"]] += 1
        claims = self.store.all("damage_claims")
        return {
            "business_name": settings["business_name"],
            "currency": currency,
            "today": today.isoformat(),
            "clients": len(self.service.list_clients()),
            "garments": len(self.store.all("garments")),
            "jobs_total": len(jobs),
            "jobs_open": sum(1 for j in jobs
                             if j["status"] in d.OPEN_JOB_STATUSES),
            "pipeline": pipeline,
            "overdue_jobs": len(self.service.overdue_jobs(today)),
            "ready_jobs": sum(1 for j in jobs
                              if j["status"] in ("ready",
                                                 "unclaimed")),
            "upcoming_fittings": len(
                self.service.list_fittings(upcoming_only=True)),
            "low_stock_items": len(self.service.low_stock_items()),
            "open_claims": sum(1 for c in claims
                               if c["status"] in ("open",
                                                  "under-review",
                                                  "approved")),
            "booked_cents": head["booked_cents"],
            "collected_cents": head["paid_cents"],
            "refunded_cents": head["refunded_cents"],
            "net_collected_cents": head["paid_cents"]
            - head["refunded_cents"],
            "outstanding_cents": head["balance_cents"],
            "held_on_cancelled_cents":
                head["held_on_cancelled_cents"],
            "overdue_payments": len(
                self.service.overdue_payments(today)),
            "by_currency": by_currency,
            "mixed_currencies": len(by_currency) > 1,
        }

    def pipeline(self):
        rows = {}
        for job in self._jobs():
            key = (job["status"], job["currency"])
            entry = rows.setdefault(key, {
                "status": job["status"], "currency": job["currency"],
                "jobs": 0, "value_cents": 0, "balance_cents": 0})
            entry["jobs"] += 1
            if job["status"] != "cancelled":
                entry["value_cents"] += job["total_cents"]
            entry["balance_cents"] += job["balance_cents"]
        return [rows[k] for k in sorted(
            rows, key=lambda k: (d.JOB_STATUSES.index(k[0]), k[1]))]

    def overdue(self, today=None):
        today = today or self.service.today()
        return {
            "jobs": self.service.overdue_jobs(today),
            "payments": self.service.overdue_payments(today),
            "ready": self.service.ready_jobs(today),
        }

    def revenue_by_month(self):
        buckets = {}
        job_currency = {j["id"]: j["currency"]
                        for j in self.store.all("jobs")}
        studio = self.service.settings()["currency"]
        for payment in self.store.all("payments"):
            if not payment["paid_on"]:
                continue
            if payment["label"] == "damage-settlement":
                continue
            month = payment["paid_on"][:7]
            currency = job_currency.get(payment["job_id"], studio)
            entry = buckets.setdefault((month, currency), {
                "month": month, "currency": currency,
                "collected_cents": 0, "refunded_cents": 0,
                "net_cents": 0})
            if payment["label"] == "refund":
                entry["refunded_cents"] += payment["amount_cents"]
            else:
                entry["collected_cents"] += payment["amount_cents"]
            entry["net_cents"] = entry["collected_cents"] \
                - entry["refunded_cents"]
        return [buckets[k] for k in sorted(buckets)]

    def revenue_by_alteration(self):
        buckets = {}
        jobs = {j["id"]: j for j in self.store.all("jobs")}
        for line in self.store.all("job_lines"):
            job = jobs.get(line["job_id"])
            if job is None or job["status"] == "cancelled":
                continue
            key = (line["alteration_type"], job["currency"])
            entry = buckets.setdefault(key, {
                "alteration_type": line["alteration_type"],
                "currency": job["currency"],
                "lines": 0, "quantity": 0, "value_cents": 0})
            entry["lines"] += 1
            entry["quantity"] += line["quantity"]
            entry["value_cents"] += line["line_total_cents"]
        return sorted(buckets.values(),
                      key=lambda r: (-r["value_cents"],
                                     r["alteration_type"],
                                     r["currency"]))

    def tailor_workload(self):
        rows = {}
        for tailor in self.service.list_tailors(
                include_inactive=True):
            rows[tailor["id"]] = {
                "tailor_id": tailor["id"], "tailor": tailor["name"],
                "role": tailor["role"], "active_assignments": 0,
                "done_assignments": 0, "upcoming_fittings": 0}
        for assignment in self.store.all("job_assignments"):
            entry = rows.get(assignment["tailor_id"])
            if entry is None:
                continue
            if assignment["status"] in ("assigned", "in-progress"):
                entry["active_assignments"] += 1
            elif assignment["status"] == "done":
                entry["done_assignments"] += 1
        for fitting in self.service.list_fittings(
                upcoming_only=True):
            entry = rows.get(fitting["tailor_id"])
            if entry is not None:
                entry["upcoming_fittings"] += 1
        return sorted(rows.values(), key=lambda r: r["tailor"])

    def client_balances(self):
        rows = []
        for client in self.service.list_clients(
                include_inactive=True):
            balance = self.service.client_balance(client["id"])
            if balance["jobs"]:
                balance["client"] = client["name"]
                rows.append(balance)
        return sorted(rows, key=lambda r: -r["balance_cents"])

    def expenses_by_category(self, month=None):
        buckets = {}
        for expense in self.service.list_expenses(month=month):
            entry = buckets.setdefault(expense["category"], {
                "category": expense["category"], "count": 0,
                "total_cents": 0})
            entry["count"] += 1
            entry["total_cents"] += expense["amount_cents"]
        return sorted(buckets.values(),
                      key=lambda r: -r["total_cents"])

    def profit_summary(self, month=None):
        revenue = self.revenue_by_month()
        if month:
            revenue = [r for r in revenue if r["month"] == month]
        studio = self.service.settings()["currency"]
        collected = sum(r["net_cents"] for r in revenue
                        if r["currency"] == studio)
        expenses = sum(e["amount_cents"] for e in
                       self.service.list_expenses(month=month))
        if month:
            payroll_unpaid = 0
            cancelled = {j["id"] for j in self.store.all("jobs")
                         if j["status"] == "cancelled"}
            for assignment in self.store.all("job_assignments"):
                if assignment["status"] != "done" or \
                        assignment["paid_on"] or \
                        assignment["job_id"] in cancelled or \
                        not assignment["completed_on"].startswith(
                            str(month)):
                    continue
                payroll_unpaid += assignment["piece_cents"] + \
                    d.div_round_half_up(
                        assignment["hours_x100"]
                        * (assignment.get("hourly_rate_cents") or 0),
                        100)
        else:
            payroll_unpaid = sum(p["unpaid_cents"] for p in
                                 self.service.payroll())
        return {
            "month": month or "all", "currency": studio,
            "net_collected_cents": collected,
            "expenses_cents": expenses,
            "payroll_unpaid_cents": payroll_unpaid,
            "net_cents": collected - expenses,
        }

    def turnaround(self):
        """Average days intake->ready for jobs that reached ready."""
        spans = []
        for job in self.store.all("jobs"):
            if job["ready_on"] and job["intake_on"]:
                spans.append(
                    (d.parse_date(job["ready_on"])
                     - d.parse_date(job["intake_on"])).days)
        if not spans:
            return {"jobs": 0, "average_days": None,
                    "min_days": None, "max_days": None}
        return {
            "jobs": len(spans),
            "average_days": d.div_round_half_up(
                sum(spans) * 10, len(spans)) / 10,
            "min_days": min(spans), "max_days": max(spans),
        }

    def on_time_rate(self, today=None):
        """Share of promised jobs that were ready by the promise."""
        today = today or self.service.today()
        eligible = on_time = 0
        for job in self.store.all("jobs"):
            if not job["promised_on"] or \
                    job["status"] == "cancelled":
                continue
            if job["ready_on"]:
                eligible += 1
                if job["ready_on"] <= job["promised_on"]:
                    on_time += 1
            elif job["promised_on"] < today.isoformat() and \
                    job["status"] in d.OPEN_JOB_STATUSES:
                eligible += 1  # already late, still not ready
        return {
            "eligible": eligible, "on_time": on_time,
            "on_time_percent": (
                d.div_round_half_up(on_time * 100, eligible)
                if eligible else None),
        }
