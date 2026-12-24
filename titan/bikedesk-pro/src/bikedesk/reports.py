"""Reports for BikeDesk Pro.  Every money figure is grouped by
currency; currencies are never mixed or converted."""
from __future__ import annotations

from datetime import timedelta

from .domain import OPEN_JOB_STATUSES, parse_date
from .errors import ValidationError


class Reports:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def _by_currency(self, rows, currency_field, amount_field):
        grouped = {}
        for row in rows:
            currency = row[currency_field]
            grouped[currency] = grouped.get(currency, 0) + row[amount_field]
        return grouped

    def summary(self):
        service = self.service
        jobs = self.store.all("jobs")
        open_jobs = [j for j in jobs if j["status"] in OPEN_JOB_STATUSES]
        balances = {}
        for job in jobs:
            if job["status"] in ("cancelled", "disposed"):
                continue
            balance = (job["total_cents"]
                       - service._net_paid("job", job["id"])
                       - job["write_off_cents"])
            if balance:
                balances[job["currency"]] = \
                    balances.get(job["currency"], 0) + balance
        return {
            "shop_name": self.store.setting("shop_name"),
            "currency": self.store.setting("currency"),
            "customers": len(service.list_customers()),
            "bikes": len(service.list_bikes()),
            "staff": len(service.list_staff()),
            "parts": len(service.list_parts()),
            "low_stock": len(service.low_stock()),
            "jobs_total": len(jobs),
            "jobs_open": len(open_jobs),
            "jobs_by_status": {
                status: sum(1 for j in jobs if j["status"] == status)
                for status in sorted({j["status"] for j in jobs})},
            "job_balances_by_currency": balances,
            "gift_card_liability_by_currency": self._by_currency(
                [c for c in self.store.all("gift_cards")
                 if c["status"] == "active"],
                "currency", "balance_cents"),
            "due_reminders": len(service.due_reminders()),
        }

    def _date_bounds(self, date_from, date_to):
        start = parse_date(date_from, "date_from").isoformat() \
            if date_from else ""
        end = parse_date(date_to, "date_to").isoformat() \
            if date_to else ""
        if start and end and end < start:
            raise ValidationError("date_to precedes date_from")
        return start, end

    def revenue(self, date_from="", date_to=""):
        date_from, date_to = self._date_bounds(date_from, date_to)
        rows = []
        grouped = {}
        for payment in self.store.all("payments"):
            if payment["kind"] not in ("payment", "deposit", "refund",
                                       "settlement"):
                continue
            if date_from and payment["created_on"] < date_from:
                continue
            if date_to and payment["created_on"] > date_to:
                continue
            sign = -1 if payment["kind"] == "refund" else 1
            # Settlements collect account money already counted when
            # the account payment was recorded; exclude to avoid
            # double-counting revenue.
            if payment["kind"] == "settlement":
                continue
            key = (payment["currency"], payment["method"])
            grouped[key] = grouped.get(key, 0) + \
                sign * payment["amount_cents"]
        for (currency, method), amount in sorted(grouped.items()):
            rows.append({"currency": currency, "method": method,
                         "net_cents": amount})
        totals = {}
        for row in rows:
            totals[row["currency"]] = totals.get(row["currency"], 0) + \
                row["net_cents"]
        return {"by_method": rows, "totals_by_currency": totals}

    def jobs_report(self):
        rows = []
        for job in self.store.all("jobs"):
            view = self.service._job_view(job)
            rows.append({k: view[k] for k in (
                "id", "ticket_number", "customer_id", "bike_id", "kind",
                "status", "currency", "total_cents", "net_paid_cents",
                "balance_cents", "deposit_due_cents", "intake_on",
                "promised_on", "ready_on")})
        return rows

    def wip_report(self, as_of=None):
        day = self.service._check_as_of(as_of)
        rows = []
        for job in self.store.all("jobs"):
            if job["status"] not in OPEN_JOB_STATUSES:
                continue
            view = self.service._job_view(job)
            age = (day - parse_date(job["intake_on"])).days
            rows.append({
                "job_id": job["id"], "ticket_number": job["ticket_number"],
                "kind": job["kind"], "status": job["status"],
                "currency": job["currency"],
                "total_cents": job["total_cents"],
                "balance_cents": view["balance_cents"],
                "age_days": age, "promised_on": job["promised_on"],
                "overdue": bool(job["promised_on"]
                                and parse_date(job["promised_on"]) < day
                                and job["status"] not in
                                ("ready", "unclaimed")),
            })
        return sorted(rows, key=lambda r: -r["age_days"])

    def service_mix(self):
        grouped = {}
        for job in self.store.all("jobs"):
            if job["status"] == "cancelled":
                continue
            key = (job["kind"], job["currency"])
            entry = grouped.setdefault(key, {"kind": job["kind"],
                                             "currency": job["currency"],
                                             "jobs": 0,
                                             "total_cents": 0})
            entry["jobs"] += 1
            entry["total_cents"] += job["total_cents"]
        return sorted(grouped.values(),
                      key=lambda r: (r["kind"], r["currency"]))

    def bike_report(self):
        rows = []
        for bike in self.store.all("bikes"):
            jobs = self.store.find("jobs", bike_id=bike["id"])
            rows.append({
                "id": bike["id"], "tag_code": bike["tag_code"],
                "serial_number": bike["serial_number"],
                "brand": bike["brand"], "model": bike["model"],
                "bike_type": bike["bike_type"], "status": bike["status"],
                "customer_id": bike["customer_id"],
                "declared_value_cents": bike["declared_value_cents"],
                "currency": bike["currency"], "jobs": len(jobs),
                "next_service_due": bike["next_service_due"]})
        return rows

    def inventory_report(self):
        rows = []
        value = {}
        for part in self.store.all("parts"):
            if not part["active"]:
                continue
            stock_value = part["stock"] * part["cost_cents"]
            retail_value = part["stock"] * part["price_cents"]
            rows.append({**part, "stock_value_cents": stock_value,
                         "retail_value_cents": retail_value,
                         "low_stock": part["stock"]
                         <= part["reorder_point"]})
            entry = value.setdefault(part["currency"],
                                     {"cost_cents": 0,
                                      "retail_cents": 0})
            entry["cost_cents"] += stock_value
            entry["retail_cents"] += retail_value
        return {"parts": rows, "value_by_currency": value,
                "low_stock": [r for r in rows if r["low_stock"]]}

    def technician_report(self):
        rows = []
        for staff in self.store.all("staff"):
            assignments = self.store.find("assignments",
                                          staff_id=staff["id"])
            done = [a for a in assignments if a["status"] == "done"]
            rows.append({
                "staff_id": staff["id"], "name": staff["name"],
                "role": staff["role"], "active": staff["active"],
                "assignments_done": len(done),
                "assignments_open": sum(
                    1 for a in assignments
                    if a["status"] in ("assigned", "in_progress")),
                "piece_cents_by_currency": self._by_currency(
                    done, "currency", "piece_rate_cents"),
                "minutes_done": sum(a["minutes"] for a in done)})
        return rows

    def payroll_report(self, date_from="", date_to=""):
        if not date_from or not date_to:
            today = self.service.today()
            date_to = date_to or today.isoformat()
            date_from = date_from or (
                today - timedelta(days=30)).isoformat()
        rows = self.service.payroll(date_from, date_to)
        totals = {}
        for row in rows:
            totals[row["currency"]] = totals.get(row["currency"], 0) + \
                row["total_cents"]
        return {"date_from": date_from, "date_to": date_to,
                "staff": rows, "totals_by_currency": totals}

    def gift_cards_report(self):
        cards = self.store.all("gift_cards")
        return {
            "cards": cards,
            "liability_by_currency": self._by_currency(
                [c for c in cards if c["status"] == "active"],
                "currency", "balance_cents"),
            "by_status": {status: sum(1 for c in cards
                                      if c["status"] == status)
                          for status in sorted({c["status"]
                                                for c in cards})},
        }

    def claims_report(self):
        claims = self.store.all("claims")
        return {
            "claims": claims,
            "approved_by_currency": self._by_currency(
                [c for c in claims if c["status"] in ("approved",
                                                      "paid")],
                "currency", "approved_cents"),
            "paid_by_currency": self._by_currency(
                claims, "currency", "paid_cents"),
        }

    def unclaimed_report(self, as_of=None):
        day = self.service._check_as_of(as_of)
        rows = []
        for job in self.store.all("jobs"):
            if job["status"] not in ("ready", "unclaimed"):
                continue
            status = self.service.storage_status(job["id"], day)
            rows.append({**status, "ticket_number": job["ticket_number"],
                         "currency": job["currency"],
                         "total_cents": job["total_cents"]})
        return rows

    def invoices_report(self):
        invoices = self.store.all("invoices")
        net = {}
        for invoice in invoices:
            if invoice["status"] == "void":
                continue
            sign = 1 if invoice["kind"] == "invoice" else -1
            entry = net.setdefault(invoice["currency"],
                                   {"gross_cents": 0, "vat_cents": 0,
                                    "net_cents": 0})
            entry["gross_cents"] += sign * invoice["gross_cents"]
            entry["vat_cents"] += sign * invoice["vat_cents"]
            entry["net_cents"] += sign * invoice["net_cents"]
        return {"invoices": invoices, "totals_by_currency": net}

    def customer_balances(self):
        rows = []
        for customer in self.store.all("customers"):
            balance = self.service.account_balance(customer["id"])
            job_balance = {}
            for job in self.store.find("jobs",
                                       customer_id=customer["id"]):
                if job["status"] in ("cancelled", "disposed"):
                    continue
                amount = (job["total_cents"]
                          - self.service._net_paid("job", job["id"])
                          - job["write_off_cents"])
                if amount:
                    job_balance[job["currency"]] = \
                        job_balance.get(job["currency"], 0) + amount
            rows.append({
                "customer_id": customer["id"], "name": customer["name"],
                "active": customer["active"],
                "currency": customer["currency"],
                "credit_limit_cents": customer["credit_limit_cents"],
                "account_balance_cents": balance,
                "job_balances_by_currency": job_balance})
        return rows

    def expenses_report(self, date_from="", date_to=""):
        date_from, date_to = self._date_bounds(date_from, date_to)
        rows = [e for e in self.store.all("expenses") if e["active"]]
        if date_from:
            rows = [e for e in rows if e["spent_on"] >= date_from]
        if date_to:
            rows = [e for e in rows if e["spent_on"] <= date_to]
        by_category = {}
        for expense in rows:
            key = (expense["category"], expense["currency"])
            by_category[key] = by_category.get(key, 0) + \
                expense["amount_cents"]
        return {
            "expenses": rows,
            "by_category": [{"category": k[0], "currency": k[1],
                             "total_cents": v}
                            for k, v in sorted(by_category.items())],
            "totals_by_currency": self._by_currency(
                rows, "currency", "amount_cents")}

    def qc_report(self):
        checks = self.store.all("qc_checks")
        return {
            "checks": len(checks),
            "passed": sum(1 for c in checks if c["passed"]),
            "failed": sum(1 for c in checks if not c["passed"]),
            "rework_jobs": sum(1 for j in self.store.all("jobs")
                               if j["rework_count"]),
            "total_reworks": sum(j["rework_count"]
                                 for j in self.store.all("jobs")),
        }

    def retail_report(self):
        sales = self.store.all("sales")
        return {
            "sales": len(sales),
            "totals_by_currency": self._by_currency(
                sales, "currency", "total_cents"),
            "returned_by_currency": self._by_currency(
                sales, "currency", "returned_cents"),
            "discount_by_currency": self._by_currency(
                sales, "currency", "discount_cents"),
        }

    def reminders_report(self, as_of=None):
        return {"due": self.service.due_reminders(as_of),
                "pending": self.service.list_reminders(status="pending")}

    def end_of_day(self, day=None):
        day = self.service._check_as_of(day, "day")
        iso = day.isoformat()
        payments = [p for p in self.store.all("payments")
                    if p["created_on"] == iso]
        taken = {}
        for payment in payments:
            # On-account payments take no money on the day (they
            # create a receivable); the later settlement is when
            # money is taken.  Counting both would double-count.
            if payment["method"] == "account" and \
                    payment["kind"] in ("payment", "deposit",
                                        "refund"):
                continue
            sign = -1 if payment["kind"] == "refund" else 1
            key = (payment["currency"], payment["method"])
            taken[key] = taken.get(key, 0) + sign * \
                payment["amount_cents"]
        return {
            "day": iso,
            "payments": len(payments),
            "taken_by_currency_method": [
                {"currency": k[0], "method": k[1], "net_cents": v}
                for k, v in sorted(taken.items())],
            "jobs_intake": sum(1 for j in self.store.all("jobs")
                               if j["intake_on"] == iso),
            "jobs_ready": sum(1 for j in self.store.all("jobs")
                              if j["ready_on"] == iso),
            "jobs_delivered": sum(1 for j in self.store.all("jobs")
                                  if j["delivered_on"] == iso),
            "sales": sum(1 for s in self.store.all("sales")
                         if s["created_on"] == iso),
            "expenses_by_currency": self._by_currency(
                [e for e in self.store.all("expenses")
                 if e["active"] and e["spent_on"] == iso],
                "currency", "amount_cents"),
        }

    def report(self, name, **kwargs):
        methods = {
            "summary": self.summary, "revenue": self.revenue,
            "jobs": self.jobs_report, "wip": self.wip_report,
            "service-mix": self.service_mix, "bikes": self.bike_report,
            "inventory": self.inventory_report,
            "technicians": self.technician_report,
            "payroll": self.payroll_report,
            "gift-cards": self.gift_cards_report,
            "claims": self.claims_report,
            "unclaimed": self.unclaimed_report,
            "invoices": self.invoices_report,
            "customer-balances": self.customer_balances,
            "expenses": self.expenses_report, "qc": self.qc_report,
            "retail": self.retail_report,
            "reminders": self.reminders_report,
            "end-of-day": self.end_of_day,
        }
        if name not in methods:
            raise ValidationError(
                f"unknown report {name}; choose from "
                + ", ".join(sorted(methods)))
        return methods[name](**kwargs)
