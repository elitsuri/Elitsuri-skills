"""JewelDesk Pro reports. Money is always grouped by currency —
amounts in different currencies are never added together."""
from __future__ import annotations

from datetime import timedelta

from . import domain as d
from .errors import ValidationError


class Reports:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def _group(self, rows, currency_field, amount_field):
        out = {}
        for row in rows:
            currency = row[currency_field]
            out[currency] = out.get(currency, 0) + row[amount_field]
        return out

    def summary(self):
        svc = self.service
        jobs = self.store.all("jobs")
        by_status = {}
        for job in jobs:
            by_status[job["status"]] = by_status.get(
                job["status"], 0) + 1
        receivable = {}
        for job in jobs:
            # Any non-cancelled job with money still owed is
            # a receivable -- including a collected job whose
            # payment was later refunded. A recorded disposal
            # write-off is not owed any more.
            if job["status"] != "cancelled":
                balance = job["total_cents"] \
                    - svc._job_paid(job["id"]) \
                    - job.get("write_off_cents", 0)
                if balance > 0:
                    receivable[job["currency"]] = receivable.get(
                        job["currency"], 0) + balance
        gift_liability = {}
        for card in self.store.all("gift_cards"):
            if card["status"] == "active":
                gift_liability[card["currency"]] = \
                    gift_liability.get(card["currency"], 0) \
                    + card["balance_cents"]
        return {
            "shop_name": self.store.setting("shop_name",
                                            "JewelDesk Pro"),
            "currency": self.store.setting("currency", "USD"),
            "customers": len(svc.list_customers()),
            "staff": len(svc.list_staff()),
            "pieces": len(svc.list_pieces(active_only=False)),
            "pieces_in_studio": len(svc.list_pieces(
                status="in_studio", active_only=False)),
            "jobs_total": len(jobs),
            "jobs_by_status": by_status,
            "jobs_active": sum(1 for j in jobs
                               if j["status"]
                               in d.ACTIVE_JOB_STATUSES),
            "receivable_by_currency": receivable,
            "gift_card_liability_by_currency": gift_liability,
            "low_stock_items": len(svc.low_stock()),
            "unclaimed_jobs": len(svc.unclaimed_jobs()),
            "open_claims": len([c for c in self.store.all("claims")
                                if c["status"] in ("open",
                                                   "investigating",
                                                   "approved")]),
            "account_balances_cents": sum(
                c["account_balance_cents"]
                for c in self.store.all("customers")),
        }

    def revenue(self, date_from="", date_to=""):
        start = d.parse_date(date_from, "date_from") if date_from \
            else None
        end = d.parse_date(date_to, "date_to") if date_to else None
        if start and end and end < start:
            raise ValidationError("date_to is before date_from")
        tz = self.service.shop_tz()

        def in_range(stamp):
            day = d.parse_timestamp(stamp).astimezone(tz).date()
            return (start is None or day >= start) and \
                (end is None or day <= end)

        by_currency = {}

        def bucket(currency):
            return by_currency.setdefault(currency, {
                "payments_cents": 0, "refunds_cents": 0,
                "payouts_cents": 0, "expenses_cents": 0,
                "net_cents": 0, "payments_by_kind": {},
                "payments_by_method": {},
                "non_cash_payments_cents": 0})

        for payment in self.store.all("payments"):
            if in_range(payment["created_at"]):
                entry = bucket(payment["currency"])
                # Cash-basis revenue: a gift-card redemption and
                # an on-account charge move no money (the card
                # sale / account settlement already counted it),
                # so counting them would double-count.
                if payment["method"] in ("gift_card", "account"):
                    entry["non_cash_payments_cents"] += \
                        payment["amount_cents"]
                    continue
                entry["payments_cents"] += payment["amount_cents"]
                for field, key in (("kind", "payments_by_kind"),
                                   ("method",
                                    "payments_by_method")):
                    entry[key][payment[field]] = \
                        entry[key].get(payment[field], 0) \
                        + payment["amount_cents"]
        for refund in self.store.all("refunds"):
            if in_range(refund["created_at"]):
                if refund["method"] in ("gift_card", "account"):
                    continue
                bucket(refund["currency"])["refunds_cents"] += \
                    refund["amount_cents"]
        for payout in self.store.all("payouts"):
            if in_range(payout["created_at"]):
                bucket(payout["currency"])["payouts_cents"] += \
                    payout["amount_cents"]
        for expense in self.service.list_expenses():
            day = d.parse_date(expense["spent_on"])
            if (start is None or day >= start) and \
                    (end is None or day <= end):
                bucket(expense["currency"])["expenses_cents"] += \
                    expense["amount_cents"]
        for entry in by_currency.values():
            entry["net_cents"] = entry["payments_cents"] \
                - entry["refunds_cents"] - entry["payouts_cents"] \
                - entry["expenses_cents"]
        return {"date_from": date_from, "date_to": date_to,
                "by_currency": by_currency}

    def jobs_report(self):
        svc = self.service
        by_kind, by_status = {}, {}
        wip_by_currency, aging = {}, {
            "0_7": 0, "8_30": 0, "31_90": 0, "over_90": 0}
        today = svc.today()
        overdue = []
        for job in self.store.all("jobs"):
            by_kind[job["kind"]] = by_kind.get(job["kind"], 0) + 1
            by_status[job["status"]] = by_status.get(
                job["status"], 0) + 1
            if job["status"] in d.ACTIVE_JOB_STATUSES:
                balance = job["total_cents"] - svc._job_paid(job["id"])
                wip_by_currency[job["currency"]] = \
                    wip_by_currency.get(job["currency"], 0) \
                    + job["total_cents"]
                age = (today - d.parse_date(job["intake_on"])).days
                if age <= 7:
                    aging["0_7"] += 1
                elif age <= 30:
                    aging["8_30"] += 1
                elif age <= 90:
                    aging["31_90"] += 1
                else:
                    aging["over_90"] += 1
                if job["promised_on"] and \
                        d.parse_date(job["promised_on"]) < today \
                        and job["status"] not in ("ready",
                                                  "unclaimed"):
                    overdue.append({
                        "job_id": job["id"],
                        "ticket_number": job["ticket_number"],
                        "promised_on": job["promised_on"],
                        "status": job["status"],
                        "balance_cents": balance,
                        "currency": job["currency"]})
        return {"by_kind": by_kind, "by_status": by_status,
                "wip_value_by_currency": wip_by_currency,
                "aging": aging, "overdue": overdue}

    def wip_report(self):
        return self.jobs_report()

    def service_mix(self):
        mix = {}
        for line in self.store.all("job_lines"):
            entry = mix.setdefault(line["category"], {
                "lines": 0, "quantity": 0, "value_by_currency": {}})
            entry["lines"] += 1
            entry["quantity"] += line["quantity"]
            job = self.store.get("jobs", line["job_id"])
            if job:
                entry["value_by_currency"][job["currency"]] = \
                    entry["value_by_currency"].get(job["currency"],
                                                   0) \
                    + line["line_total_cents"]
        return {"by_category": mix}

    def piece_report(self):
        by_type, by_status, by_metal = {}, {}, {}
        declared_by_currency = {}
        for piece in self.store.all("pieces"):
            if not piece["active"]:
                continue
            by_type[piece["piece_type"]] = by_type.get(
                piece["piece_type"], 0) + 1
            by_status[piece["status"]] = by_status.get(
                piece["status"], 0) + 1
            by_metal[piece["metal_type"]] = by_metal.get(
                piece["metal_type"], 0) + 1
            if piece["status"] == "in_studio":
                declared_by_currency[piece["currency"]] = \
                    declared_by_currency.get(piece["currency"], 0) \
                    + piece["declared_value_cents"]
        return {"by_type": by_type, "by_status": by_status,
                "by_metal": by_metal,
                "in_studio_declared_value_by_currency":
                    declared_by_currency,
                "insurance_warnings":
                    self.service.piece_insurance_warnings(),
                "appraisal_warnings":
                    self.service.appraisal_expiry_warnings()}

    def inventory_report(self):
        items = self.service.list_inventory(active_only=False)
        cost_value = sum(i["quantity"] * i["cost_cents"]
                         for i in items if i["active"])
        retail_value = sum(i["quantity"] * i["retail_price_cents"]
                           for i in items if i["active"])
        by_category = {}
        for item in items:
            if not item["active"]:
                continue
            entry = by_category.setdefault(item["category"], {
                "items": 0, "units": 0, "cost_value_cents": 0})
            entry["items"] += 1
            entry["units"] += item["quantity"]
            entry["cost_value_cents"] += \
                item["quantity"] * item["cost_cents"]
        return {"items": len([i for i in items if i["active"]]),
                "units": sum(i["quantity"] for i in items
                             if i["active"]),
                "cost_value_cents": cost_value,
                "retail_value_cents": retail_value,
                "currency": self.store.setting("currency", "USD"),
                "by_category": by_category,
                "low_stock": self.service.low_stock()}

    def technician_report(self):
        svc = self.service
        rows = []
        for member in svc.list_staff(active_only=False):
            assignments = svc.list_assignments(
                staff_id=member["id"])
            done = [a for a in assignments if a["status"] == "done"]
            rows.append({
                "staff_id": member["id"], "name": member["name"],
                "role": member["role"], "active": bool(
                    member["active"]),
                "assignments_done": len(done),
                "assignments_open": len([
                    a for a in assignments
                    if a["status"] in ("assigned", "in_progress")]),
                "bench_minutes": sum(a["minutes"] for a in done),
                "qc_logs": len([
                    r for r in self.store.all("qc_logs")
                    if r["staff_id"] == member["id"]]),
                "jobs_assigned": len(svc.list_jobs(
                    staff_id=member["id"])),
            })
        return {"technicians": rows,
                "expiry_warnings": svc.staff_expiry_warnings()}

    def staff_report(self):
        return self.technician_report()

    def payroll_report(self, date_from="", date_to=""):
        return {"payroll": [
            self.service.payroll(member["id"], date_from, date_to)
            for member in self.service.list_staff(active_only=False)]}

    def gift_cards_report(self):
        by_status = {}
        liability = {}
        for card in self.store.all("gift_cards"):
            by_status[card["status"]] = by_status.get(
                card["status"], 0) + 1
            if card["status"] == "active":
                liability[card["currency"]] = liability.get(
                    card["currency"], 0) + card["balance_cents"]
        return {"by_status": by_status,
                "liability_by_currency": liability,
                "total_issued": len(self.store.all("gift_cards"))}

    def claims_report(self):
        by_status = {}
        approved_by_currency, paid_by_currency = {}, {}
        for claim in self.store.all("claims"):
            by_status[claim["status"]] = by_status.get(
                claim["status"], 0) + 1
            approved_by_currency[claim["currency"]] = \
                approved_by_currency.get(claim["currency"], 0) \
                + claim["approved_cents"]
            paid_by_currency[claim["currency"]] = \
                paid_by_currency.get(claim["currency"], 0) \
                + claim["paid_cents"]
        return {"by_status": by_status,
                "approved_by_currency": approved_by_currency,
                "paid_by_currency": paid_by_currency,
                "open": self.service.list_claims(status="open")}

    def unclaimed_report(self, as_of=None):
        rows = self.service.unclaimed_jobs(as_of)
        storage_by_currency = {}
        for row in rows:
            storage_by_currency[row["currency"]] = \
                storage_by_currency.get(row["currency"], 0) \
                + row["storage_fee_cents"]
        return {"unclaimed": rows, "count": len(rows),
                "storage_fees_by_currency": storage_by_currency}

    def invoices_report(self):
        by_status, by_kind = {}, {}
        gross_by_currency, vat_by_currency = {}, {}
        for invoice in self.store.all("invoices"):
            by_status[invoice["status"]] = by_status.get(
                invoice["status"], 0) + 1
            by_kind[invoice["kind"]] = by_kind.get(
                invoice["kind"], 0) + 1
            if invoice["status"] != "void":
                gross_by_currency[invoice["currency"]] = \
                    gross_by_currency.get(invoice["currency"], 0) \
                    + invoice["gross_cents"]
                vat_by_currency[invoice["currency"]] = \
                    vat_by_currency.get(invoice["currency"], 0) \
                    + invoice["vat_cents"]
        return {"by_status": by_status, "by_kind": by_kind,
                "gross_by_currency": gross_by_currency,
                "vat_by_currency": vat_by_currency}

    def customer_balances(self):
        rows = []
        for customer in self.service.list_customers(
                active_only=False):
            if customer["account_balance_cents"] or \
                    customer["credit_limit_cents"]:
                rows.append({
                    "customer_id": customer["id"],
                    "name": customer["name"],
                    "account_balance_cents":
                        customer["account_balance_cents"],
                    "credit_limit_cents":
                        customer["credit_limit_cents"],
                    "credit_available_cents": max(
                        0, customer["credit_limit_cents"]
                        - customer["account_balance_cents"])})
        return {"customers": rows}

    def expenses_report(self):
        by_category = {}
        for expense in self.service.list_expenses():
            key = (expense["category"], expense["currency"])
            by_category.setdefault(expense["category"], {})[
                expense["currency"]] = by_category.get(
                    expense["category"], {}).get(
                        expense["currency"], 0) \
                + expense["amount_cents"]
        return {"by_category_by_currency": by_category,
                "count": len(self.service.list_expenses())}

    def qc_report(self):
        rows = []
        for job in self.store.all("jobs"):
            if job["status"] in ("bench_work", "quality_check"):
                status = self.service.qc_status(job["id"])
                rows.append({"job_id": job["id"],
                             "ticket_number": job["ticket_number"],
                             "kind": job["kind"],
                             "status": job["status"], **status})
        return {"in_quality_check": rows}

    def retail_report(self):
        by_status = {}
        total_by_currency = {}
        for sale in self.store.all("retail_sales"):
            by_status[sale["status"]] = by_status.get(
                sale["status"], 0) + 1
            total_by_currency[sale["currency"]] = \
                total_by_currency.get(sale["currency"], 0) \
                + sale["total_cents"]
        return {"by_status": by_status,
                "total_by_currency": total_by_currency}


    def metal_usage_report(self):
        """Metal consumed/wasted/returned, by metal and purity.

        Quantities are in each item's own unit; mg items also
        roll up into total milligrams and pure-metal milligrams.
        Cost is quantity * unit cost, in the shop currency.
        """
        by_key = {}
        for move in self.store.all("stock_moves"):
            if move["reason"] not in ("consume", "waste",
                                      "job_return", "damage"):
                continue
            item = self.store.get("inventory_items",
                                  move["item_id"])
            if not item:
                continue
            key = (item["metal_type"] or "other",
                   item["purity"], item["unit"])
            entry = by_key.setdefault(key, {
                "metal_type": key[0], "purity": key[1],
                "unit": key[2], "consumed": 0, "wasted": 0,
                "returned": 0, "damaged": 0,
                "net_consumed": 0, "cost_cents": 0,
                "pure_mg": 0})
            qty = -move["delta"] if move["delta"] < 0 \
                else move["delta"]
            field = {"consume": "consumed", "waste": "wasted",
                     "job_return": "returned",
                     "damage": "damaged"}[move["reason"]]
            entry[field] += qty
            entry["cost_cents"] += qty * item["cost_cents"] \
                if move["reason"] in ("consume", "waste") else 0
        for entry in by_key.values():
            entry["net_consumed"] = (entry["consumed"]
                                     + entry["wasted"]
                                     - entry["returned"])
            if entry["unit"] == "mg" and entry["metal_type"] \
                    in d.PURITIES:
                entry["pure_mg"] = d.pure_metal_mg(
                    max(0, entry["net_consumed"]),
                    entry["metal_type"], entry["purity"])
        return {"by_metal_purity": sorted(
                    by_key.values(),
                    key=lambda e: (e["metal_type"], e["purity"])),
                "currency": self.store.setting("currency", "USD")}

    def stones_report(self):
        by_type = {}
        for stone in self.store.all("stones"):
            if not stone["active"]:
                continue
            entry = by_type.setdefault(stone["stone_type"], {
                "lots": 0, "count": 0,
                "carat_hundredths_total": 0})
            entry["lots"] += 1
            entry["count"] += stone["count"]
            entry["carat_hundredths_total"] += \
                stone["carat_hundredths"] * stone["count"]
        return {"by_type": by_type}

    def end_of_day(self, day=None):
        target = d.parse_date(day) if day else self.service.today()
        result = self.revenue(target.isoformat(),
                              target.isoformat())
        result["day"] = target.isoformat()
        result["jobs_intake"] = len([
            j for j in self.store.all("jobs")
            if j["intake_on"] == target.isoformat()])
        result["jobs_collected"] = len([
            j for j in self.store.all("jobs")
            if j["collected_on"] == target.isoformat()])
        result["jobs_ready"] = len([
            j for j in self.store.all("jobs")
            if j["ready_on"] == target.isoformat()])
        return result

    def report(self, name, **kwargs):
        handlers = {
            "summary": self.summary, "revenue": self.revenue,
            "jobs": self.jobs_report, "wip": self.wip_report,
            "service_mix": self.service_mix,
            "pieces": self.piece_report,
            "inventory": self.inventory_report,
            "technicians": self.technician_report,
            "staff": self.staff_report,
            "payroll": self.payroll_report,
            "gift_cards": self.gift_cards_report,
            "claims": self.claims_report,
            "unclaimed": self.unclaimed_report,
            "invoices": self.invoices_report,
            "customer_balances": self.customer_balances,
            "expenses": self.expenses_report,
            "qc": self.qc_report,
            "retail": self.retail_report,
            "metal_usage": self.metal_usage_report,
            "stones": self.stones_report,
            "jewellers": self.technician_report,
            "end_of_day": self.end_of_day,
        }
        if name not in handlers:
            raise ValidationError(
                f"unknown report {name}; choose from: "
                + ", ".join(sorted(handlers)))
        import inspect
        allowed = set(inspect.signature(
            handlers[name]).parameters)
        unknown = sorted(set(kwargs) - allowed)
        if unknown:
            raise ValidationError(
                f"report {name} does not accept: "
                + ", ".join(unknown))
        return handlers[name](**kwargs)
