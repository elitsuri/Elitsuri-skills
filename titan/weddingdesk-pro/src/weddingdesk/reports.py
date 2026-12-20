"""Read-only reports for WeddingDesk Pro. Honest denominators:
rates are None when there is nothing to divide by, and money is
never summed across currencies (M4): totals are grouped per
currency, with the headline figures showing the studio currency.
Cancelled work never counts as due/overdue (M5)."""
from __future__ import annotations

from datetime import timedelta

from . import domain as d


class Reports:
    def __init__(self, service):
        self.svc = service

    def _currency_of(self, wedding_id, cache):
        if wedding_id not in cache:
            wedding = self.svc.store.get("weddings", wedding_id)
            cache[wedding_id] = wedding
        wedding = cache[wedding_id]
        return wedding["currency"] if wedding else \
            self.svc.settings()["currency"]

    def summary(self, today=None):
        svc = self.svc
        today = today or svc.today()
        weddings = svc.list_weddings()
        by_status = {s: 0 for s in d.WEDDING_STATUSES}
        for wedding in weddings:
            # .get: a legacy/foreign status must not crash reports.
            by_status[wedding["status"]] = \
                by_status.get(wedding["status"], 0) + 1
        wedding_by_id = {w["id"]: w for w in
                         svc.store.all("weddings")}
        bookings = {b["id"]: b for b in
                    svc.store.all("vendor_bookings")}
        studio_currency = svc.settings()["currency"]

        def bucket(currency):
            return by_currency.setdefault(currency, {
                "currency": currency, "client_collected_cents": 0,
                "client_outstanding_cents": 0, "vendor_due_cents": 0,
                "refunded_cents": 0, "net_collected_cents": 0})

        by_currency = {}
        bucket(studio_currency)
        for payment in svc.list_payments():
            if payment["label"] == "refund":
                continue
            wedding = wedding_by_id.get(payment["wedding_id"])
            if wedding is None:
                continue
            entry = bucket(wedding["currency"])
            cancelled = wedding["status"] == "cancelled"
            if payment["kind"] == "client":
                if payment["paid_on"]:
                    entry["client_collected_cents"] += \
                        payment["amount_cents"]
                elif not cancelled:
                    entry["client_outstanding_cents"] += \
                        payment["amount_cents"]
            elif not payment["paid_on"] and not cancelled:
                booking = bookings.get(payment["vendor_booking_id"])
                if booking and booking["contract_status"] \
                        == "cancelled":
                    continue
                entry["vendor_due_cents"] += payment["amount_cents"]
        for refund in svc.store.all("refunds"):
            wedding = wedding_by_id.get(refund["wedding_id"])
            if wedding is not None:
                bucket(wedding["currency"])["refunded_cents"] += \
                    refund["amount_cents"]
        for entry in by_currency.values():
            entry["net_collected_cents"] = \
                entry["client_collected_cents"] \
                - entry["refunded_cents"]
        headline = by_currency[studio_currency]
        capacity_warnings = []
        for wedding in weddings:
            if wedding["venue_capacity"] is None:
                continue
            heads = svc._confirmed_heads(wedding["id"])
            if heads > wedding["venue_capacity"]:
                capacity_warnings.append({
                    "wedding_id": wedding["id"],
                    "couple": _couple(wedding),
                    "confirmed_heads": heads,
                    "venue_capacity": wedding["venue_capacity"]})
        return {
            "business_name": svc.settings()["business_name"],
            "currency": studio_currency,
            "currencies_present": sorted(by_currency),
            "mixed_currencies": len(by_currency) > 1,
            "by_currency": by_currency,
            "today": today.isoformat(),
            "weddings_total": len(weddings),
            "weddings_by_status": by_status,
            "upcoming_90d": len(svc.upcoming_weddings(90, today)),
            "vendors": len(svc.list_vendors()),
            "vendor_warnings": svc.vendor_warnings(today),
            "capacity_warnings": capacity_warnings,
            "overdue_tasks": len(svc.overdue_tasks(today)),
            "overdue_client_payments": len(
                svc.overdue_payments(today, "client")),
            "overdue_vendor_payments": len(
                svc.overdue_payments(today, "vendor")),
            "client_collected_cents":
                headline["client_collected_cents"],
            "client_outstanding_cents":
                headline["client_outstanding_cents"],
            "vendor_due_cents": headline["vendor_due_cents"],
            "refunded_cents": headline["refunded_cents"],
            "net_collected_cents": headline["net_collected_cents"],
            "open_invoices": len(svc.list_invoices(status="open")),
        }

    def upcoming(self, days=90):
        return self.svc.upcoming_weddings(days)

    def budget_vs_actual(self, wedding_id=None):
        weddings = ([self.svc.get_wedding(wedding_id)] if wedding_id
                    else self.svc.list_weddings())
        rows = []
        for wedding in weddings:
            summary = self.svc.budget_summary(wedding["id"])
            rows.append({
                "wedding_id": wedding["id"],
                "couple": _couple(wedding),
                "wedding_date": wedding["wedding_date"],
                "currency": wedding["currency"],
                **{k: summary[k] for k in (
                    "planned_cents", "actual_cents", "remaining_cents",
                    "contingency_cents", "per_guest_actual_cents",
                    "over_budget", "over_budget_categories")}})
        return rows

    def vendor_payments_due(self, days=30, today=None):
        today = today or self.svc.today()
        horizon = today + timedelta(days=days)
        rows = []
        for payment in self.svc.list_payments(kind="vendor",
                                              unpaid_only=True):
            if not payment["due_on"]:
                continue
            wedding = self.svc.store.get("weddings",
                                         payment["wedding_id"])
            if wedding and wedding["status"] == "cancelled":
                continue
            booking = self.svc.store.get(
                "vendor_bookings", payment["vendor_booking_id"])
            if booking and booking["contract_status"] == "cancelled":
                continue
            due = d.parse_date(payment["due_on"])
            if due <= horizon:
                vendor = self.svc.store.get(
                    "vendors", booking["vendor_id"]) if booking else None
                rows.append({**payment,
                             "vendor_name": vendor["name"] if vendor
                             else "",
                             "currency": wedding["currency"]
                             if wedding else
                             self.svc.settings()["currency"],
                             "overdue": due < today,
                             "days_until_due": (due - today).days})
        return sorted(rows, key=lambda r: r["due_on"])

    def rsvp(self, wedding_id):
        return self.svc.rsvp_summary(wedding_id)

    def seating(self, wedding_id):
        return self.svc.seating_chart(wedding_id)

    def run_sheet(self, wedding_id):
        return self.svc.run_sheet(wedding_id)

    def revenue_by_month(self):
        """Client money collected (paid_on month) minus refunds,
        grouped by currency so EUR and USD never mix (M4)."""
        months = {}
        cache = {}

        def bucket(month, currency):
            return months.setdefault((month, currency), {
                "month": month, "currency": currency,
                "collected_cents": 0, "refunded_cents": 0,
                "net_cents": 0})

        for payment in self.svc.list_payments(kind="client"):
            if payment["paid_on"] and payment["label"] != "refund":
                entry = bucket(
                    payment["paid_on"][:7],
                    self._currency_of(payment["wedding_id"], cache))
                entry["collected_cents"] += payment["amount_cents"]
        for refund in self.svc.store.all("refunds"):
            if refund["paid_on"]:
                entry = bucket(
                    refund["paid_on"][:7],
                    self._currency_of(refund["wedding_id"], cache))
                entry["refunded_cents"] += refund["amount_cents"]
        for entry in months.values():
            entry["net_cents"] = (entry["collected_cents"]
                                  - entry["refunded_cents"])
        return [months[k] for k in sorted(months)]

    def revenue_by_package(self):
        tiers = {}
        for wedding in self.svc.list_weddings():
            key = (wedding["package_tier"], wedding["currency"])
            bucket = tiers.setdefault(key, {
                "package_tier": wedding["package_tier"],
                "currency": wedding["currency"], "weddings": 0,
                "booked_value_cents": 0, "collected_cents": 0})
            bucket["weddings"] += 1
            if wedding["status"] not in ("lead", "consultation",
                                         "cancelled"):
                bucket["booked_value_cents"] += \
                    wedding["package_price_cents"]
            totals = self.svc.payment_totals(wedding["id"])
            bucket["collected_cents"] += totals["client_net_cents"]
        return [tiers[k] for k in sorted(tiers)]

    def lead_conversion(self):
        weddings = self.svc.list_weddings()
        leads = len(weddings)
        booked = sum(1 for w in weddings if w["status"] in (
            "booked", "planning", "final-week", "completed"))
        by_source = {}
        for wedding in weddings:
            bucket = by_source.setdefault(wedding["source"], {
                "source": wedding["source"], "leads": 0, "booked": 0,
                "conversion_percent": None})
            bucket["leads"] += 1
            if wedding["status"] in ("booked", "planning",
                                     "final-week", "completed"):
                bucket["booked"] += 1
        for bucket in by_source.values():
            if bucket["leads"]:
                bucket["conversion_percent"] = d.div_round_half_up(
                    bucket["booked"] * 100, bucket["leads"])
        return {
            "leads": leads, "booked": booked,
            "conversion_percent": (
                d.div_round_half_up(booked * 100, leads)
                if leads else None),
            "by_source": [by_source[k] for k in sorted(by_source)],
        }

    def overdue(self, today=None):
        return {"tasks": self.svc.overdue_tasks(today),
                "client_payments": self.svc.overdue_payments(
                    today, "client"),
                "vendor_payments": self.svc.overdue_payments(
                    today, "vendor")}


def _couple(wedding):
    if wedding["partner2_name"]:
        return f"{wedding['partner1_name']} & {wedding['partner2_name']}"
    return wedding["partner1_name"]
