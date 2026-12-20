"""Reports for BarberDesk Pro.

Rates always carry their denominator; a rate with no denominator is
reported as None, never as a flattering 0% or 100%. Revenue is money
collected in the period: payments received in the period minus
refunds issued in the period (a refund is attributed to the refund
date, never retroactively to the payment date, matching payroll).
"""
from __future__ import annotations

from datetime import date, timedelta

from .domain import parse_date, parse_datetime
from .errors import ValidationError


def _rate(numerator, denominator):
    if not denominator:
        return None
    return round(numerator / denominator, 4)


class Reports:
    def __init__(self, service):
        self.svc = service
        self.store = service.store

    def _period(self, start_on, end_on):
        start = parse_date(start_on, "start_on") or self.svc.today()
        end = parse_date(end_on, "end_on") or start
        if end < start:
            raise ValidationError("end_on is before start_on")
        return start, end

    def _payments_in(self, start, end):
        rows = []
        for payment in self.store.all("payments"):
            received = parse_datetime(
                payment["received_at"] or payment["created_at"]).date()
            if start <= received <= end:
                rows.append(payment)
        return rows

    def _refunds_in(self, start, end):
        """(refund, payment) pairs issued in the period."""
        payments = {p["id"]: p for p in self.store.all("payments")}
        rows = []
        for refund in self.store.all("refunds"):
            issued = parse_datetime(refund["created_at"]).date()
            if start <= issued <= end and \
                    refund["payment_id"] in payments:
                rows.append((refund, payments[refund["payment_id"]]))
        return rows

    def daily_revenue(self, on=None):
        day = parse_date(on, "on") or self.svc.today()
        payments = self._payments_in(day, day)
        by_method = {}
        tips = 0
        for payment in payments:
            by_method[payment["method"]] = \
                by_method.get(payment["method"], 0) \
                + payment["amount_cents"]
            tips += payment["tip_cents"]
        for refund, payment in self._refunds_in(day, day):
            by_method[payment["method"]] = \
                by_method.get(payment["method"], 0) \
                - refund["amount_cents"]
            tips -= refund["tip_cents"]
        completed = [a for a in self.store.all("appointments")
                     if a["status"] == "completed"
                     and parse_datetime(a["starts_at"]).date() == day]
        return {"date": day.isoformat(),
                "collected_cents": sum(by_method.values()),
                "by_method": by_method, "tips_cents": tips,
                "payments": len(payments),
                "completed_appointments": len(completed)}

    def revenue_summary(self, start_on=None, end_on=None):
        start, end = self._period(start_on, end_on)
        payments = self._payments_in(start, end)
        refunds = self._refunds_in(start, end)
        collected = (sum(p["amount_cents"] for p in payments)
                     - sum(r["amount_cents"] for r, _p in refunds))
        tips = (sum(p["tip_cents"] for p in payments)
                - sum(r["tip_cents"] for r, _p in refunds))
        invoices = [i for i in self.store.all("invoices")
                    if i["status"] != "void"
                    and start <= parse_date(i["issued_on"], "issued") <= end]
        return {
            "start_on": start.isoformat(), "end_on": end.isoformat(),
            "collected_cents": collected, "tips_cents": tips,
            "invoiced_cents": sum(i["total_cents"] for i in invoices),
            "vat_cents": sum(i["vat_cents"] for i in invoices),
            "discount_cents": sum(i["discount_cents"] for i in invoices),
            "invoice_count": len(invoices),
            # Open balance is a current, all-time figure (what is
            # owed right now), not a period figure.
            "open_balance_cents": sum(
                self.svc.invoice_with_balance(i["id"])["balance_cents"]
                for i in self.store.all("invoices")
                if i["status"] == "open"),
            "open_balance_scope": "all_time_current",
        }

    def _line_revenue(self, start, end, key_of):
        """Money collected in the period (payments minus refunds
        issued in the period) allocated to invoice lines by share
        of the invoice total, including the negative
        membership-credit line so allocations sum to collected."""
        totals = {}
        for invoice in self.store.all("invoices"):
            if not invoice["total_cents"]:
                continue
            paid = 0
            for payment in self._payments_in(start, end):
                if payment["invoice_id"] == invoice["id"]:
                    paid += payment["amount_cents"]
            for refund, payment in self._refunds_in(start, end):
                if payment["invoice_id"] == invoice["id"]:
                    paid -= refund["amount_cents"]
            if not paid:
                continue
            for line in self.store.all("invoice_lines", "invoice_id=?",
                                       (invoice["id"],)):
                key = key_of(line, invoice)
                if key is None:
                    continue
                # Round half away from zero (floor division would
                # over-clawback by a cent in refund periods).
                numerator = line["line_cents"] * paid
                total = invoice["total_cents"]
                share = (1 if numerator >= 0 else -1) * (
                    (abs(numerator) * 2 + total) // (2 * total))
                bucket = totals.setdefault(
                    key, {"collected_cents": 0, "lines": 0,
                          "invoiced_cents": 0})
                bucket["collected_cents"] += share
                bucket["invoiced_cents"] += line["line_cents"]
                bucket["lines"] += 1
        return totals

    def revenue_by_barber(self, start_on=None, end_on=None):
        start, end = self._period(start_on, end_on)
        names = {b["id"]: b["name"] for b in self.store.all("barbers")}
        totals = self._line_revenue(
            start, end, lambda line, inv: line["barber_id"])
        return [{"barber_id": barber_id,
                 "barber_name": names.get(barber_id, "?"), **values}
                for barber_id, values in sorted(totals.items())]

    def revenue_by_service(self, start_on=None, end_on=None):
        start, end = self._period(start_on, end_on)
        totals = self._line_revenue(
            start, end,
            lambda line, inv: line["description"]
            if line["kind"] in ("service", "addon",
                                "membership_credit") else None)
        return [{"service": name, **values}
                for name, values in sorted(totals.items())]

    def revenue_by_category(self, start_on=None, end_on=None):
        start, end = self._period(start_on, end_on)
        services = {s["id"]: s for s in self.store.all("services")}
        products = {p["id"]: p for p in self.store.all("products")}

        def category_of(line, _invoice):
            if line["kind"] in ("service", "addon"):
                service = services.get(line["ref_id"])
                return service["category"] if service else "other"
            if line["kind"] == "product":
                product = products.get(line["ref_id"])
                return "retail:" + (product["category"] if product
                                    else "other")
            return line["kind"]  # fee / membership / membership_credit

        totals = self._line_revenue(start, end, category_of)
        return [{"category": name, **values}
                for name, values in sorted(totals.items())]

    def chair_utilization(self, start_on=None, end_on=None,
                          open_minutes_per_day=600):
        start, end = self._period(start_on, end_on)
        days = (end - start).days + 1
        if open_minutes_per_day <= 0:
            raise ValidationError("open_minutes_per_day must be positive")
        booked = {}
        for appt in self.store.all("appointments"):
            if appt["status"] in ("cancelled", "no_show") \
                    or not appt["chair_id"]:
                continue
            day = parse_datetime(appt["starts_at"]).date()
            if not (start <= day <= end):
                continue
            minutes = int((parse_datetime(appt["buffer_ends_at"])
                           - parse_datetime(appt["starts_at"])
                           ).total_seconds() // 60)
            booked[appt["chair_id"]] = booked.get(appt["chair_id"], 0) \
                + minutes
        result = []
        for chair in self.store.all("chairs"):
            capacity = days * open_minutes_per_day
            used = booked.get(chair["id"], 0)
            result.append({
                "chair_id": chair["id"], "chair_name": chair["name"],
                "booked_minutes": used, "capacity_minutes": capacity,
                "utilization": _rate(used, capacity)})
        return result

    def no_show_rate(self, start_on=None, end_on=None):
        start, end = self._period(start_on, end_on)
        finished = [a for a in self.store.all("appointments")
                    if a["status"] in ("completed", "no_show", "cancelled")
                    and start <= parse_datetime(a["starts_at"]).date() <= end]
        no_shows = [a for a in finished if a["status"] == "no_show"]
        completed = [a for a in finished if a["status"] == "completed"]
        denominator = len(no_shows) + len(completed)
        return {"no_shows": len(no_shows), "completed": len(completed),
                "cancelled": len(finished) - denominator,
                "denominator": denominator,
                "rate": _rate(len(no_shows), denominator)}

    def retention(self, start_on=None, end_on=None):
        """Rebooking: of clients with a completed visit in the period,
        how many have a later completed or booked appointment."""
        start, end = self._period(start_on, end_on)
        visits = {}
        for appt in self.store.all("appointments", order="starts_at"):
            visits.setdefault(appt["client_id"], []).append(appt)
        cohort = set()
        rebooked = set()
        for client_id, appts in visits.items():
            in_period = [a for a in appts if a["status"] == "completed"
                         and start <= parse_datetime(a["starts_at"]).date()
                         <= end]
            if not in_period:
                continue
            cohort.add(client_id)
            first = parse_datetime(in_period[0]["starts_at"])
            if any(a["status"] in ("completed", "booked", "checked_in",
                                   "in_service")
                   and parse_datetime(a["starts_at"]) > first
                   for a in appts):
                rebooked.add(client_id)
        return {"clients": len(cohort), "rebooked": len(rebooked),
                "denominator": len(cohort),
                "rate": _rate(len(rebooked), len(cohort))}

    def top_clients(self, start_on=None, end_on=None, limit=10):
        start, end = self._period(start_on, end_on)
        names = {c["id"]: c["name"] for c in self.store.all("clients")}
        totals = {}
        for payment in self._payments_in(start, end):
            invoice = self.store.get("invoices", payment["invoice_id"])
            if not invoice or not invoice["client_id"]:
                continue
            bucket = totals.setdefault(
                invoice["client_id"],
                {"collected_cents": 0, "tips_cents": 0, "payments": 0})
            bucket["collected_cents"] += payment["amount_cents"]
            bucket["tips_cents"] += payment["tip_cents"]
            bucket["payments"] += 1
        for refund, payment in self._refunds_in(start, end):
            invoice = self.store.get("invoices", payment["invoice_id"])
            if not invoice or not invoice["client_id"]:
                continue
            bucket = totals.setdefault(
                invoice["client_id"],
                {"collected_cents": 0, "tips_cents": 0, "payments": 0})
            bucket["collected_cents"] -= refund["amount_cents"]
            bucket["tips_cents"] -= refund["tip_cents"]
        ranked = sorted(totals.items(),
                        key=lambda item: -item[1]["collected_cents"])
        return [{"client_id": client_id,
                 "client_name": names.get(client_id, "?"), **values}
                for client_id, values in ranked[:limit]]

    def low_stock(self):
        return self.svc.low_stock()

    def expiring(self, within_days=30):
        if within_days < 0:
            raise ValidationError("within_days cannot be negative")
        today = self.svc.today()
        horizon = today + timedelta(days=within_days)
        memberships = []
        for membership in self.store.all("memberships"):
            state = self.svc.get_membership(membership["id"])
            expires = parse_date(state["expires_on"], "expires")
            if state["status"] in ("active", "frozen") \
                    and expires and expires <= horizon:
                memberships.append(state)
        consents = []
        for client in self.store.all("clients"):
            expires = parse_date(client["consent_expires_on"], "consent")
            if client["active"] and expires and expires <= horizon:
                consents.append({
                    "client_id": client["id"], "client_name": client["name"],
                    "consent_expires_on": client["consent_expires_on"],
                    "expired": expires < today})
        licenses = []
        for barber in self.store.all("barbers"):
            expires = parse_date(barber["license_expires_on"], "license")
            if barber["active"] and (expires is None or expires <= horizon):
                licenses.append({
                    "barber_id": barber["id"], "barber_name": barber["name"],
                    "license_expires_on": barber["license_expires_on"],
                    "expired": bool(expires and expires < today),
                    "missing": expires is None})
        gift_cards = []
        for card in self.store.all("gift_cards"):
            expires = parse_date(card["expires_on"], "expires")
            if card["active"] and card["balance_cents"] > 0 \
                    and expires and expires <= horizon:
                gift_cards.append(card)
        return {"within_days": within_days, "memberships": memberships,
                "consents": consents, "licenses": licenses,
                "gift_cards": gift_cards}

    def walkin_stats(self, start_on=None, end_on=None):
        start, end = self._period(start_on, end_on)
        rows = [w for w in self.store.all("walkins")
                if start <= parse_datetime(w["arrived_at"]).date() <= end]
        waits = []
        for walkin in rows:
            if walkin["appointment_id"]:
                appt = self.store.get("appointments",
                                      walkin["appointment_id"])
                if appt and appt["checked_in_at"]:
                    waited = (parse_datetime(appt["checked_in_at"])
                              - parse_datetime(walkin["arrived_at"])
                              ).total_seconds() / 60
                    waits.append(max(0, int(waited)))
        by_status = {}
        for walkin in rows:
            by_status[walkin["status"]] = by_status.get(
                walkin["status"], 0) + 1
        return {
            "walkins": len(rows), "by_status": by_status,
            "seated": len(waits),
            "average_wait_minutes": (round(sum(waits) / len(waits), 1)
                                     if waits else None),
            "max_wait_minutes": max(waits) if waits else None,
            "left_rate": _rate(by_status.get("left", 0), len(rows)),
            "denominator": len(rows)}

    def tips_by_barber(self, start_on=None, end_on=None):
        start, end = self._period(start_on, end_on)
        names = {b["id"]: b["name"] for b in self.store.all("barbers")}
        totals = {}
        for payment in self._payments_in(start, end):
            if payment["barber_id"] and payment["tip_cents"]:
                totals[payment["barber_id"]] = \
                    totals.get(payment["barber_id"], 0) \
                    + payment["tip_cents"]
        for refund, payment in self._refunds_in(start, end):
            if payment["barber_id"] and refund["tip_cents"]:
                totals[payment["barber_id"]] = \
                    totals.get(payment["barber_id"], 0) \
                    - refund["tip_cents"]
        return [{"barber_id": barber_id,
                 "barber_name": names.get(barber_id, "?"),
                 "tips_cents": cents}
                for barber_id, cents in sorted(totals.items())]

    def summary(self):
        today = self.svc.today()
        return {
            "date": today.isoformat(),
            "clients": len(self.store.all("clients")),
            "barbers": len([b for b in self.store.all("barbers")
                            if b["active"]]),
            "chairs": len(self.store.all("chairs")),
            "appointments_today": len([
                a for a in self.store.all("appointments")
                if parse_datetime(a["starts_at"]).date() == today
                and a["status"] not in ("cancelled",)]),
            "walkins_waiting": len(self.store.all(
                "walkins", "status='waiting'")),
            "revenue_today": self.daily_revenue(today),
            "low_stock": len(self.svc.low_stock()),
            "sanitation_overdue_chairs": [
                chair["name"] for chair in self.svc.list_chairs()
                if chair["active"] and not chair["sanitation"]["fresh"]],
        }
