"""Reports for FrameDesk Pro. Money is always grouped by currency;
currencies are never mixed or converted."""
from __future__ import annotations

from datetime import timedelta

from . import domain as d
from .errors import ValidationError


class Reports:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def _group(self, rows, currency_field, amount_field):
        grouped = {}
        for row in rows:
            currency = row[currency_field]
            grouped[currency] = grouped.get(currency, 0) \
                + row[amount_field]
        return grouped

    def summary(self):
        service = self.service
        jobs = self.store.all("jobs")
        active = [j for j in jobs
                  if j["status"] in d.ACTIVE_JOB_STATUSES]
        receivable = {}
        for job in jobs:
            if job["status"] in ("cancelled", "disposed"):
                continue
            # Delivered jobs with a balance (e.g. a refund after
            # delivery) are still money owed; only positive
            # balances count, so one job can never offset
            # another's receivable.
            balance = job["total_cents"] \
                - service._job_paid(job["id"])
            if balance > 0:
                receivable[job["currency"]] = \
                    receivable.get(job["currency"], 0) + balance
        settings = service.settings()
        return {
            "shop_name": settings["shop_name"],
            "currency": settings["currency"],
            "customers": len(service.list_customers()),
            "staff": len(service.list_staff()),
            "artworks_in_studio": len(service.list_artworks(
                status="in_studio")),
            "artworks_for_sale": len(service.list_artworks(
                status="for_sale")),
            "jobs_active": len(active),
            "jobs_by_status": {
                status: sum(1 for j in jobs
                            if j["status"] == status)
                for status in d.JOB_STATUSES},
            "unclaimed_jobs": len([j for j in jobs
                                   if j["status"] == "unclaimed"]),
            "open_claims": len([c for c in
                                self.store.all("claims")
                                if c["status"] in (
                                    "open", "investigating",
                                    "approved")]),
            "low_stock_items": len(service.low_stock()),
            "receivable_by_currency": receivable,
            "gift_card_liability_by_currency": self._group(
                [c for c in self.store.all("gift_cards")
                 if c["status"] == "active"],
                "currency", "balance_cents"),
        }

    def revenue(self, date_from="", date_to=""):
        start = d.parse_date(date_from) if date_from else None
        end = d.parse_date(date_to) if date_to else None

        def in_range(stamp):
            day = d.parse_timestamp(stamp).astimezone(
                self.service.shop_tz()).date()
            return (start is None or day >= start) and \
                (end is None or day <= end)

        by_currency = {}

        def bucket(currency):
            return by_currency.setdefault(currency, {
                "payments_cents": 0, "refunds_cents": 0,
                "gift_card_sales_cents": 0, "payouts_cents": 0,
                "net_cents": 0})

        for payment in self.store.all("payments"):
            if not in_range(payment["created_at"]):
                continue
            entry = bucket(payment["currency"])
            if payment["kind"] == "gift_card_sale":
                entry["gift_card_sales_cents"] += \
                    payment["amount_cents"]
            elif payment["method"] not in ("gift_card", "account"):
                entry["payments_cents"] += payment["amount_cents"]
        for refund in self.store.all("refunds"):
            if in_range(refund["created_at"]) and \
                    refund["method"] not in ("gift_card", "account"):
                bucket(refund["currency"])["refunds_cents"] += \
                    refund["amount_cents"]
        for payout in self.store.all("payouts"):
            if in_range(payout["created_at"]):
                bucket(payout["currency"])["payouts_cents"] += \
                    payout["amount_cents"]
        for entry in by_currency.values():
            entry["net_cents"] = entry["payments_cents"] \
                + entry["gift_card_sales_cents"] \
                - entry["refunds_cents"] - entry["payouts_cents"]
        return {"by_currency": by_currency}

    def jobs_report(self):
        jobs = self.store.all("jobs")
        by_kind = {}
        for job in jobs:
            entry = by_kind.setdefault(job["kind"], {
                "jobs": 0, "total_by_currency": {}})
            entry["jobs"] += 1
            entry["total_by_currency"][job["currency"]] = \
                entry["total_by_currency"].get(job["currency"], 0) \
                + job["total_cents"]
        return {"by_kind": by_kind,
                "by_status": self.summary()["jobs_by_status"],
                "rework_total": sum(j["rework_count"] for j in jobs)}

    def wip_report(self):
        today = self.service.today()
        rows = []
        for job in self.store.all("jobs"):
            if job["status"] not in d.ACTIVE_JOB_STATUSES and not (
                    job["status"] == "delivered"
                    and job["total_cents"]
                    - self.service._job_paid(job["id"]) > 0):
                continue
            promised = job["promised_on"]
            rows.append({
                "ticket_number": job["ticket_number"],
                "kind": job["kind"], "status": job["status"],
                "currency": job["currency"],
                "total_cents": job["total_cents"],
                "balance_cents": job["total_cents"]
                - self.service._job_paid(job["id"]),
                "intake_on": job["intake_on"],
                "promised_on": promised,
                "age_days": (today - d.parse_date(
                    job["intake_on"])).days,
                "overdue": bool(promised and d.parse_date(promised)
                                < today
                                and job["status"] != "ready"),
            })
        return {"jobs": rows,
                "overdue": sum(1 for r in rows if r["overdue"])}

    def service_mix(self):
        mix = {}
        for line in self.store.all("job_lines"):
            entry = mix.setdefault(line["category"], {
                "lines": 0, "quantity": 0})
            entry["lines"] += 1
            entry["quantity"] += line["quantity"]
        return {"by_category": mix}

    def artwork_report(self):
        artworks = self.store.all("artworks")
        by_medium = {}
        declared = {}
        for art in artworks:
            if not art["active"]:
                continue
            by_medium[art["medium"]] = \
                by_medium.get(art["medium"], 0) + 1
            if art["status"] == "in_studio":
                declared[art["currency"]] = \
                    declared.get(art["currency"], 0) \
                    + art["declared_value_cents"]
        return {
            "by_medium": by_medium,
            "by_status": {status: sum(
                1 for a in artworks if a["status"] == status)
                for status in d.ARTWORK_STATUSES},
            "declared_value_in_studio_by_currency": declared,
            "insurance_warnings":
                self.service.artwork_insurance_warnings(),
        }

    def inventory_report(self):
        items = self.service.list_inventory(active_only=False)
        by_category = {}
        for item in items:
            entry = by_category.setdefault(item["category"], {
                "items": 0, "low_stock": 0})
            entry["items"] += 1
            if item["active"] and \
                    item["quantity"] <= item["reorder_level"]:
                entry["low_stock"] += 1
        # Stock value at cost, in the shop currency: moulding by
        # the metre, sheet goods by the sheet area they represent.
        value_cents = 0
        for item in items:
            if not item["active"] or not item["quantity"]:
                continue
            if item["price_basis"] == "per_meter":
                value_cents += d.price_material(
                    item["quantity"], item["cost_cents"],
                    "per_meter")
            elif item["price_basis"] == "per_sqm":
                area = item["quantity"] * item["sheet_width_mm"] \
                    * item["sheet_height_mm"]
                value_cents += d.price_material(
                    area, item["cost_cents"], "per_sqm")
            else:
                value_cents += item["quantity"] * item["cost_cents"]
        return {"by_category": by_category,
                "low_stock": self.service.low_stock(),
                "stock_value_at_cost_cents": value_cents,
                "currency": self.service._shop_currency()}

    def materials_report(self):
        """Cutting yield: what was cut, wasted and utilised."""
        by_kind = {}
        for record in self.store.all("cut_records"):
            entry = by_kind.setdefault(record["material_kind"], {
                "cuts": 0, "required_mm": 0, "waste_mm": 0,
                "sheets": 0, "required_area_mm2": 0,
                "waste_area_mm2": 0})
            entry["cuts"] += 1
            entry["required_mm"] += record["required_mm"]
            entry["waste_mm"] += record["waste_mm"]
            entry["sheets"] += record["sheets"]
            entry["required_area_mm2"] += \
                record["required_area_mm2"]
            entry["waste_area_mm2"] += record["waste_area_mm2"]
        for entry in by_kind.values():
            total_area = entry["required_area_mm2"] \
                + entry["waste_area_mm2"]
            entry["utilization_bps"] = \
                entry["required_area_mm2"] * 10000 // total_area \
                if total_area else 0
        return {"by_material": by_kind}

    def technician_report(self):
        rows = []
        for staff in self.service.list_staff(active_only=False):
            assignments = self.service.list_assignments(
                staff_id=staff["id"])
            done = [a for a in assignments if a["status"] == "done"]
            rows.append({
                "staff_id": staff["id"], "name": staff["name"],
                "role": staff["role"],
                "assignments_done": len(done),
                "bench_minutes": sum(a["minutes"] for a in done),
                "open_assignments": sum(
                    1 for a in assignments
                    if a["status"] in ("assigned", "in_progress")),
            })
        return {"technicians": rows}

    def staff_report(self):
        return self.technician_report()

    def payroll_report(self, date_from="", date_to=""):
        return {"payroll": [
            self.service.payroll(staff["id"], date_from, date_to)
            for staff in self.service.list_staff(active_only=False)]}

    def gift_cards_report(self):
        cards = self.store.all("gift_cards")
        return {
            "by_status": {status: sum(
                1 for c in cards if c["status"] == status)
                for status in d.GIFT_CARD_STATUSES},
            "liability_by_currency": self._group(
                [c for c in cards if c["status"] == "active"],
                "currency", "balance_cents"),
        }

    def claims_report(self):
        claims = self.store.all("claims")
        return {
            "by_status": {status: sum(
                1 for c in claims if c["status"] == status)
                for status in d.CLAIM_STATUSES},
            "approved_by_currency": self._group(
                [c for c in claims
                 if c["status"] in ("approved", "paid")],
                "currency", "approved_cents"),
            "paid_by_currency": self._group(
                claims, "currency", "paid_cents"),
        }

    def unclaimed_report(self, as_of=None):
        return {"jobs": self.service.unclaimed_jobs(as_of)}

    def invoices_report(self):
        invoices = [i for i in self.store.all("invoices")
                    if i["status"] != "void"]
        return {
            "open": sum(1 for i in invoices
                        if i["status"] == "open"),
            "paid": sum(1 for i in invoices
                        if i["status"] == "paid"),
            "gross_by_currency": self._group(
                invoices, "currency", "gross_cents"),
            "vat_by_currency": self._group(
                invoices, "currency", "vat_cents"),
        }

    def customer_balances(self):
        rows = []
        for customer in self.service.list_customers(
                active_only=False):
            statement = self.service.customer_statement(
                customer["id"])
            rows.append({
                "customer_id": customer["id"],
                "name": customer["name"],
                "account_balance_cents":
                    customer["account_balance_cents"],
                "account_currency":
                    self.service._account_currency(customer),
                "credit_limit_cents":
                    customer["credit_limit_cents"],
                "by_currency": statement["by_currency"],
            })
        return {"customers": rows,
                "account_currency": self.service._shop_currency()}

    def expenses_report(self):
        expenses = self.service.list_expenses()
        by_category = {}
        for expense in expenses:
            entry = by_category.setdefault(expense["category"], {})
            entry[expense["currency"]] = \
                entry.get(expense["currency"], 0) \
                + expense["amount_cents"]
        return {"by_category": by_category,
                "total_by_currency": self._group(
                    expenses, "currency", "amount_cents")}

    def qc_report(self):
        logs = self.store.all("qc_logs")
        return {
            "checks": len(logs),
            "passed": sum(1 for l in logs if l["passed"]),
            "failed": sum(1 for l in logs if not l["passed"]),
            "pass_rate_bps": (
                sum(1 for l in logs if l["passed"]) * 10000
                // len(logs)) if logs else 0,
            "rework_total": sum(
                j["rework_count"] for j in self.store.all("jobs")),
        }

    def retail_report(self):
        sales = self.store.all("retail_sales")
        return {
            "sales": len(sales),
            "by_status": {status: sum(
                1 for s in sales if s["status"] == status)
                for status in d.RETAIL_SALE_STATUSES},
            "total_by_currency": self._group(
                sales, "currency", "total_cents"),
            "refunded_by_currency": self._group(
                [r for r in self.store.all("refunds")
                 if r["retail_sale_id"]],
                "currency", "amount_cents"),
        }

    def end_of_day(self, day=None):
        target = d.parse_date(day) if day else self.service.today()
        return {"date": target.isoformat(),
                **self.revenue(target.isoformat(),
                               target.isoformat()),
                "jobs_ready": sum(
                    1 for j in self.store.all("jobs")
                    if j["ready_on"] == target.isoformat()),
                "jobs_delivered": sum(
                    1 for j in self.store.all("jobs")
                    if j["delivered_on"] == target.isoformat())}

    def report(self, name, **kwargs):
        dispatch = {
            "summary": lambda: self.summary(),
            "revenue": lambda: self.revenue(
                kwargs.get("date_from", ""), kwargs.get("date_to", "")),
            "jobs": self.jobs_report,
            "wip": self.wip_report,
            "service_mix": self.service_mix,
            "artworks": self.artwork_report,
            "inventory": self.inventory_report,
            "materials": self.materials_report,
            "staff": self.staff_report,
            "technicians": self.technician_report,
            "payroll": lambda: self.payroll_report(
                kwargs.get("date_from", ""), kwargs.get("date_to", "")),
            "gift_cards": self.gift_cards_report,
            "claims": self.claims_report,
            "unclaimed": lambda: self.unclaimed_report(
                kwargs.get("as_of") or None),
            "invoices": self.invoices_report,
            "balances": self.customer_balances,
            "expenses": self.expenses_report,
            "qc": self.qc_report,
            "retail": self.retail_report,
            "end_of_day": lambda: self.end_of_day(
                kwargs.get("day") or None),
        }
        if name not in dispatch:
            raise ValidationError(
                f"unknown report {name!r}; choose from: "
                + ", ".join(sorted(dispatch)))
        return dispatch[name]()
