"""Reports for NailDesk Pro. Rates always carry honest n/N.

Collected money counts cash actually received: external payments
(cash/card/transfer/other), deposits paid, gift-card sales and
membership purchases, net of refunds. Gift-card redemptions,
membership-credit applications and deposit applications are NOT
counted again (the cash was counted when it arrived). Commission
payroll is computed only on the collected share of each invoice:
the membership-credit portion of a visit generates no commission,
and a half-paid invoice generates half commission.
"""
from __future__ import annotations

import json
from datetime import timedelta

from .domain import (availability_minutes, bps_of, parse_date,
                     parse_datetime)
from .errors import ValidationError

# Payment methods that represent new cash arriving.
_CASH_METHODS = ("cash", "card", "transfer", "other")


def _rate(n, d):
    return {"n": n, "N": d,
            "percent": round(100.0 * n / d, 1) if d else None}


class Reports:
    def __init__(self, service):
        self.svc = service
        self.store = service.store

    def _range(self, date_from, date_to):
        start = parse_date(date_from, "from") if date_from else None
        end = parse_date(date_to, "to") if date_to else None
        if start and end and start > end:
            raise ValidationError("from must not be after to")
        if start and end and (end - start).days > 366 * 5:
            raise ValidationError(
                "report range is capped at five years")
        return start, end

    def _in_range(self, day, start, end):
        return (start is None or day >= start) and (end is None or day <= end)

    def _cash_collected(self, start=None, end=None):
        total = 0
        for payment in self.store.all("payments"):
            if payment["method"] not in _CASH_METHODS:
                continue
            paid_on = parse_date(payment["paid_on"], "paid_on")
            if paid_on and self._in_range(paid_on, start, end):
                total += payment["amount_cents"]
        return total

    def _forfeited_cents(self, start=None, end=None):
        total = 0
        for row in self.store.all("deposit_ledger", "kind='forfeited'"):
            if self._in_range(parse_date(row["created_at"][:10]),
                              start, end):
                total += -row["amount_cents"]
        return total

    def summary(self):
        svc = self.svc
        appointments = self.store.all("appointments")
        invoices = [i for i in self.store.all("invoices")
                    if i["status"] != "void"]
        return {
            "business_name": self.store.get_setting("business_name"),
            "currency": self.store.get_setting("currency", "USD"),
            "clients": len(self.store.all("clients", "active=1")),
            "technicians": len(self.store.all("technicians", "active=1")),
            "stations": len(self.store.all("stations", "active=1")),
            "services": len(self.store.all("services", "active=1")),
            "products": len(self.store.all("products", "active=1")),
            "appointments_total": len(appointments),
            "appointments_scheduled": sum(
                1 for a in appointments if a["status"] == "scheduled"),
            "appointments_completed": sum(
                1 for a in appointments if a["status"] == "completed"),
            "appointments_no_show": sum(
                1 for a in appointments if a["status"] == "no-show"),
            "waitlist_waiting": len(self.store.all(
                "waitlist", "status='waiting'")),
            "invoices_total_cents": sum(i["total_cents"] for i in invoices),
            "collected_cents": self._cash_collected(),
            "forfeited_deposits_cents": self._forfeited_cents(),
            "outstanding_cents": sum(
                i["total_cents"] - svc.invoice_paid_cents(i["id"])
                for i in invoices),
            "deposits_held_cents": sum(
                r["amount_cents"]
                for r in self.store.all("deposit_ledger")),
            "membership_liability_cents":
                self.membership_liability()["liability_cents"],
            "gift_card_liability_cents": sum(
                c["balance_cents"] for c in self.store.all(
                    "gift_cards", "status='active'")),
            "low_stock_items": len(svc.low_stock()),
            "expired_products": len(svc.expired_products()),
            "incidents_open": len(self.store.all("incidents",
                                                 "resolved=0")),
        }

    def revenue(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        by_method = {}
        by_kind = {}
        for payment in self.store.all("payments"):
            if payment["method"] not in _CASH_METHODS:
                continue
            paid_on = parse_date(payment["paid_on"], "paid_on")
            if not paid_on or not self._in_range(paid_on, start, end):
                continue
            by_method[payment["method"]] = (
                by_method.get(payment["method"], 0)
                + payment["amount_cents"])
            by_kind[payment["kind"]] = (
                by_kind.get(payment["kind"], 0) + payment["amount_cents"])
        invoices = [i for i in self.store.all("invoices")
                    if i["status"] != "void"
                    and self._in_range(parse_date(i["issued_on"]),
                                       start, end)]
        return {
            "from": start.isoformat() if start else "",
            "to": end.isoformat() if end else "",
            "collected_cents": sum(by_method.values()),
            "by_method": by_method, "by_kind": by_kind,
            "invoiced_cents": sum(i["total_cents"] for i in invoices),
            "vat_cents": sum(i["vat_cents"] for i in invoices),
            "forfeited_deposits_cents": self._forfeited_cents(start, end),
            "membership_credit_applied_cents": sum(
                p["amount_cents"] for p in self.store.all("payments")
                if p["method"] == "membership-credit"
                and self._in_range(parse_date(p["paid_on"]), start, end)),
        }

    def technician_utilization(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        if start is None:
            start = self.svc.today()
        if end is None:
            end = start
        rows = []
        for tech in self.store.all("technicians", "active=1"):
            availability = json.loads(tech["availability"] or "{}")
            days_off = set(filter(None, tech["days_off"].split(",")))
            available = 0
            day = start
            while day <= end:
                if day.isoformat() not in days_off:
                    available += availability_minutes(availability, day)
                day += timedelta(days=1)
            booked = completed = 0
            visits = 0
            for appt in self.store.all(
                    "appointments", "technician_id=?", (tech["id"],)):
                appt_day = parse_datetime(appt["starts_at"]).date()
                if not self._in_range(appt_day, start, end):
                    continue
                if appt["status"] in ("scheduled", "completed"):
                    booked += appt["duration_minutes"]
                if appt["status"] == "completed":
                    completed += appt["duration_minutes"]
                    visits += 1
            rows.append({
                "technician_id": tech["id"], "name": tech["name"],
                "available_minutes": available,
                "booked_minutes": booked,
                "completed_minutes": completed,
                "completed_visits": visits,
                "utilization": _rate(booked, available),
            })
        return {"from": start.isoformat(), "to": end.isoformat(),
                "technicians": rows}

    def no_show_rate(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        counts = {"scheduled": 0, "completed": 0, "cancelled": 0,
                  "no-show": 0}
        for appt in self.store.all("appointments"):
            day = parse_datetime(appt["starts_at"]).date()
            if self._in_range(day, start, end):
                counts[appt["status"]] = counts.get(appt["status"], 0) + 1
        decided = counts["completed"] + counts["no-show"]
        return {"counts": counts, "no_show": _rate(counts["no-show"],
                                                   decided),
                "cancellation": _rate(
                    counts["cancelled"],
                    counts["completed"] + counts["cancelled"]
                    + counts["no-show"])}

    def membership_liability(self):
        rows = []
        total = 0
        for membership in self.store.all(
                "memberships", "status IN ('active','frozen')"):
            # Remaining credits at floor value plus the division
            # remainder, which the final credit carries: liability
            # is what the salon still owes in visit value.
            value = (membership["remaining_credits"]
                     * membership["credit_value_cents"])
            if membership["remaining_credits"] > 0:
                value += max(
                    0, membership["price_cents"]
                    - membership["credit_value_cents"]
                    * membership["total_credits"])
            total += value
            rows.append({
                "membership_id": membership["id"],
                "client_id": membership["client_id"],
                "name": membership["name"], "status": membership["status"],
                "remaining_credits": membership["remaining_credits"],
                "credit_value_cents": membership["credit_value_cents"],
                "liability_cents": value,
                "expires_on": membership["expires_on"]})
        return {"liability_cents": total, "memberships": rows}

    def retail_sales(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        by_product = {}
        total = 0
        units = 0
        for invoice in self.store.all("invoices"):
            if invoice["status"] == "void":
                continue
            if not self._in_range(parse_date(invoice["issued_on"]),
                                  start, end):
                continue
            for line in self.store.all("invoice_lines", "invoice_id=?",
                                       (invoice["id"],)):
                if not line["product_id"]:
                    continue
                total += line["line_total_cents"]
                units += line["qty"]
                entry = by_product.setdefault(line["product_id"], {
                    "product_id": line["product_id"],
                    "description": line["description"], "units": 0,
                    "revenue_cents": 0})
                entry["units"] += line["qty"]
                entry["revenue_cents"] += line["line_total_cents"]
        return {"retail_revenue_cents": total, "units": units,
                "by_product": sorted(by_product.values(),
                                     key=lambda r: -r["revenue_cents"])}

    def rebooking_rate(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        appointments = self.store.all("appointments",
                                      order="starts_at, id")
        completed = [a for a in appointments if a["status"] == "completed"
                     and self._in_range(
                         parse_datetime(a["starts_at"]).date(), start, end)]
        rebooked = 0
        for appt in completed:
            later = [other for other in appointments
                     if other["client_id"] == appt["client_id"]
                     and other["id"] != appt["id"]
                     and other["status"] in ("scheduled", "completed")
                     and other["starts_at"] > appt["starts_at"]]
            if later:
                rebooked += 1
        return {"rebooked": _rate(rebooked, len(completed))}

    def service_mix(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        services = {s["id"]: s for s in self.store.all("services")}
        by_kind = {}
        for appt in self.store.all("appointments",
                                   "status='completed'"):
            day = parse_datetime(appt["starts_at"]).date()
            if not self._in_range(day, start, end):
                continue
            service = services.get(appt["service_id"], {})
            kind = service.get("kind", "unknown")
            entry = by_kind.setdefault(kind, {"kind": kind, "visits": 0,
                                              "list_value_cents": 0})
            entry["visits"] += 1
            entry["list_value_cents"] += service.get("price_cents", 0)
        return {"by_kind": sorted(by_kind.values(),
                                  key=lambda r: -r["visits"])}

    def commission_payroll(self, date_from=None, date_to=None):
        """Hourly pay + commission on collected money only.

        For each non-void invoice issued in range, the collected share
        excludes membership-credit payments (prepaid pack money was
        collected at purchase and must not generate full-price
        commission again) and is capped at the invoice total. The
        collected amount is allocated to lines pro-rata; each line's
        technician earns their commission_bps on their allocated
        collected share. Refunds reduce the collected share.
        """
        start, end = self._range(date_from, date_to)
        technicians = {t["id"]: t for t in self.store.all("technicians")}
        rows = {tid: {"technician_id": tid, "name": t["name"],
                      "completed_minutes": 0, "hourly_pay_cents": 0,
                      "collected_base_cents": 0, "commission_cents": 0}
                for tid, t in technicians.items()}
        for appt in self.store.all("appointments", "status='completed'"):
            day = parse_datetime(appt["starts_at"]).date()
            if not self._in_range(day, start, end):
                continue
            row = rows.get(appt["technician_id"])
            if row:
                row["completed_minutes"] += appt["duration_minutes"]
        for invoice in self.store.all("invoices"):
            if invoice["status"] == "void":
                continue
            if not self._in_range(parse_date(invoice["issued_on"]),
                                  start, end):
                continue
            collected = 0
            for payment in self.store.all("payments", "invoice_id=?",
                                          (invoice["id"],)):
                if payment["method"] == "membership-credit":
                    continue  # prepaid: no commission on this portion
                collected += payment["amount_cents"]
            collected = max(0, min(collected, invoice["total_cents"]))
            if not collected or not invoice["total_cents"]:
                continue
            for line in self.store.all("invoice_lines", "invoice_id=?",
                                       (invoice["id"],)):
                tech_id = line["technician_id"]
                if not tech_id or tech_id not in rows:
                    continue
                allocated = (collected * line["line_total_cents"]
                             // invoice["total_cents"])
                rows[tech_id]["collected_base_cents"] += allocated
                rows[tech_id]["commission_cents"] += bps_of(
                    allocated, technicians[tech_id]["commission_bps"])
        result = []
        for tech_id, row in rows.items():
            tech = technicians[tech_id]
            row["hourly_pay_cents"] = (
                tech["hourly_rate_cents"] * row["completed_minutes"]
                + 30) // 60 if row["completed_minutes"] else 0
            row["total_pay_cents"] = (row["hourly_pay_cents"]
                                      + row["commission_cents"])
            result.append(row)
        return {"from": start.isoformat() if start else "",
                "to": end.isoformat() if end else "",
                "technicians": sorted(result,
                                      key=lambda r: r["technician_id"]),
                "total_pay_cents": sum(r["total_pay_cents"]
                                       for r in result)}

    def compliance(self, within_days=30):
        if isinstance(within_days, bool) \
                or not isinstance(within_days, int) \
                or not 0 <= within_days <= 3650:
            raise ValidationError(
                "within_days must be an integer in 0..3650")
        svc = self.svc
        today = svc.today()
        horizon = today + timedelta(days=within_days)
        expiring_consents = [
            {"client_id": c["id"], "name": c["name"],
             "consent_expires_on": c["consent_expires_on"]}
            for c in self.store.all("clients", "active=1")
            if c["consent_expires_on"]
            and parse_date(c["consent_expires_on"]) <= horizon]
        expiring_certs = []
        for tech in self.store.all("technicians", "active=1"):
            for field in ("license_expires_on", "hygiene_cert_expires_on"):
                if tech[field] and parse_date(tech[field]) <= horizon:
                    expiring_certs.append({
                        "technician_id": tech["id"], "name": tech["name"],
                        "field": field, "expires_on": tech[field]})
        blocked_stations = []
        for station in self.store.all("stations", "active=1"):
            status = svc.station_compliance(station, today)
            if not status["usable"]:
                blocked_stations.append({
                    "station_id": station["id"], "name": station["name"],
                    "problems": status["problems"]})
        return {
            "within_days": within_days,
            "expiring_consents": expiring_consents,
            "expiring_certifications": expiring_certs,
            "blocked_stations": blocked_stations,
            "expired_products": [
                {"product_id": p["id"], "sku": p["sku"], "name": p["name"],
                 "expires_on": p["expires_on"], "lot": p["lot"]}
                for p in svc.expired_products()],
            "expiring_products": [
                {"product_id": p["id"], "sku": p["sku"], "name": p["name"],
                 "expires_on": p["expires_on"], "lot": p["lot"]}
                for p in svc.expiring_products(within_days)],
            "low_stock": [
                {"product_id": p["id"], "sku": p["sku"], "name": p["name"],
                 "stock_qty": p["stock_qty"],
                 "low_stock_threshold": p["low_stock_threshold"]}
                for p in svc.low_stock()],
            "open_incidents": len(self.store.all("incidents",
                                                 "resolved=0")),
            "memberships_expiring": [
                {"membership_id": m["id"], "client_id": m["client_id"],
                 "expires_on": m["expires_on"],
                 "remaining_credits": m["remaining_credits"]}
                for m in self.store.all(
                    "memberships", "status IN ('active','frozen')")
                if m["expires_on"]
                and parse_date(m["expires_on"]) <= horizon],
        }

    def inventory(self):
        products = self.store.all("products", "active=1")
        return {
            "products": len(products),
            "stock_value_cost_cents": sum(
                p["stock_qty"] * p["cost_cents"] for p in products),
            "stock_value_retail_cents": sum(
                p["stock_qty"] * p["price_cents"] for p in products),
            "low_stock": len(self.svc.low_stock()),
            "expired": len(self.svc.expired_products()),
            "by_category": {
                category: sum(1 for p in products
                              if p["category"] == category)
                for category in sorted({p["category"] for p in products})},
        }

    def client_balances(self):
        rows = []
        for client in self.store.all("clients", "active=1"):
            outstanding = 0
            for invoice in self.store.all(
                    "invoices", "client_id=? AND status!='void'",
                    (client["id"],)):
                outstanding += (invoice["total_cents"]
                                - self.svc.invoice_paid_cents(invoice["id"]))
            if outstanding:
                rows.append({"client_id": client["id"],
                             "name": client["name"],
                             "outstanding_cents": outstanding})
        return {"balances": sorted(rows,
                                   key=lambda r: -r["outstanding_cents"]),
                "total_outstanding_cents": sum(
                    r["outstanding_cents"] for r in rows)}
