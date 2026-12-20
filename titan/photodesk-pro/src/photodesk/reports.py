"""Reports for PhotoDesk Pro.

Money is grouped by currency and never summed across currencies.
Rates carry honest denominators and report ``None`` (JSON null) when
there is nothing to divide by.

Collected money is counted once: a paid gift-card redemption (kind
``gift-card`` linked to a booking) settles a booking with money that
was already counted at the gift-card sale (which has no booking), so
redemptions are excluded from every collected/revenue/profit
aggregation. Invoice payments count as collected money; the service
layer prevents double-counting against the schedule by offsetting
unpaid schedule rows when an invoice is marked paid and rejecting a
recorded invoice payment on an already fully paid booking. Refunds
subtract. Tips are real collected money and count.

Due rows: schedule rows (deposit/installment/final) on cancelled or
no-show bookings never count as outstanding or overdue, but fee rows
on such bookings (no-show fee, gear damage fee) are legitimately due
and count in both.
"""
from __future__ import annotations

from datetime import timedelta

from . import domain as d
from .errors import ValidationError


# SQL fragment (payment alias ``p``): exclude payments that settle a
# booking with money already counted at first collection.
_NOT_DOUBLE_COUNTED = (
    "NOT (p.booking_id IS NOT NULL AND p.kind = 'gift-card')")

# SQL fragment (payment alias ``p``, booking alias ``b``): a due row
# counts unless it is a schedule row on a cancelled/no-show booking.
# Fee rows on such bookings are legitimately due.
_DUE_COUNTS = (
    "(b.id IS NULL OR b.status NOT IN ('cancelled', 'no-show') "
    "OR p.kind NOT IN ('deposit', 'installment', 'final'))")


def _rate(numerator, denominator):
    if not denominator:
        return None
    return round(numerator / denominator, 4)


class Reports:
    def __init__(self, service):
        self.svc = service
        self.store = service.store

    def _money_by_currency(self, where="p.status = 'paid'", params=()):
        rows = self.store.query(
            "SELECT p.currency, p.kind, SUM(p.amount_cents) AS total "
            "FROM payments p WHERE (" + where + ") AND "
            + _NOT_DOUBLE_COUNTED
            + " GROUP BY p.currency, p.kind", params)
        by_currency = {}
        for row in rows:
            entry = by_currency.setdefault(row["currency"], {
                "collected_cents": 0, "refunded_cents": 0,
                "net_cents": 0})
            if row["kind"] == "refund":
                entry["refunded_cents"] += row["total"] or 0
            else:
                entry["collected_cents"] += row["total"] or 0
        for entry in by_currency.values():
            entry["net_cents"] = (entry["collected_cents"]
                                  - entry["refunded_cents"])
        return by_currency

    def summary(self):
        svc = self.svc
        today = svc.today()
        settings = svc.settings()
        currency = settings["currency"]
        by_currency = self._money_by_currency()
        headline = by_currency.get(currency, {
            "collected_cents": 0, "refunded_cents": 0, "net_cents": 0})
        outstanding = {}
        for row in self.store.query(
                "SELECT p.currency, SUM(p.amount_cents) AS total FROM "
                "payments p LEFT JOIN bookings b ON "
                "b.id = p.booking_id WHERE p.status = 'due' AND "
                + _DUE_COUNTS + " GROUP BY p.currency"):
            outstanding[row["currency"]] = row["total"] or 0
        overdue_payments = self.store.scalar(
            "SELECT COUNT(*) FROM payments p LEFT JOIN bookings b ON "
            "b.id = p.booking_id WHERE p.status = 'due' AND "
            "p.due_date != '' AND p.due_date < ? AND " + _DUE_COUNTS,
            (today.isoformat(),)) or 0
        pipeline_overdue = len(self.pipeline_overdue())
        upcoming = self.upcoming(90)
        counts = {}
        for status in d.BOOKING_STATUSES:
            counts[status] = self.store.scalar(
                "SELECT COUNT(*) FROM bookings WHERE status = ?",
                (status,)) or 0
        return {
            "business_name": settings["business_name"],
            "currency": currency, "today": today.isoformat(),
            "clients_total": self.store.scalar(
                "SELECT COUNT(*) FROM clients WHERE active = 1") or 0,
            "photographers_total": self.store.scalar(
                "SELECT COUNT(*) FROM photographers WHERE active = 1")
            or 0,
            "bookings_by_status": counts,
            "upcoming_90d": len(upcoming),
            "pipeline_overdue": pipeline_overdue,
            "overdue_payments": overdue_payments,
            "net_collected_cents": headline["net_cents"],
            "outstanding_cents": outstanding.get(currency, 0),
            "by_currency": by_currency,
            "outstanding_by_currency": outstanding,
            "mixed_currencies": len(by_currency) > 1
            or len(outstanding) > 1,
            "photographer_warnings": svc.photographer_warnings(),
            "waitlist_waiting": self.store.scalar(
                "SELECT COUNT(*) FROM waitlist WHERE status = 'waiting'")
            or 0,
            "gift_card_liability_by_currency": {
                row["currency"]: row["total"] or 0 for row in
                self.store.query(
                    "SELECT currency, SUM(balance_cents) AS total FROM "
                    "gift_cards WHERE status IN ('active', 'redeemed') "
                    "AND balance_cents > 0 GROUP BY currency")},
        }

    def upcoming(self, days=90):
        d.require_int(days, "days", 0, 3650)
        today = self.svc.today()
        rows = self.store.query(
            "SELECT b.*, c.name AS client_name, ph.name AS "
            "photographer_name, pk.name AS package_name, s.name AS "
            "space_name FROM bookings b JOIN clients c ON "
            "c.id = b.client_id LEFT JOIN photographers ph ON "
            "ph.id = b.photographer_id LEFT JOIN packages pk ON "
            "pk.id = b.package_id LEFT JOIN spaces s ON "
            "s.id = b.space_id WHERE b.status IN ('inquiry', 'booked') "
            "AND b.shoot_date >= ? AND b.shoot_date <= ? ORDER BY "
            "b.shoot_date, b.start_min",
            (today.isoformat(),
             (today + timedelta(days=days)).isoformat()))
        for row in rows:
            row["days_until"] = (d.parse_date(row["shoot_date"])
                                 - today).days
            row["start_time"] = d.format_time_of_day(row["start_min"])
        return rows

    def pipeline(self):
        """Post-production pipeline with stage due dates / SLA flags."""
        today = self.svc.today()
        rows = self.store.query(
            "SELECT b.*, c.name AS client_name, ph.name AS "
            "photographer_name FROM bookings b JOIN clients c ON "
            "c.id = b.client_id LEFT JOIN photographers ph ON "
            "ph.id = b.photographer_id WHERE b.status IN "
            "('shot', 'culling', 'editing', 'proofing') ORDER BY "
            "b.stage_due_date, b.id")
        for row in rows:
            due = d.parse_date(row["stage_due_date"], required=False)
            row["overdue"] = bool(due and due < today)
            row["days_overdue"] = (today - due).days if row["overdue"] \
                else 0
        return rows

    def pipeline_overdue(self):
        return [row for row in self.pipeline() if row["overdue"]]

    def overdue(self):
        today = self.svc.today()
        payments = self.store.query(
            "SELECT p.*, c.name AS client_name FROM payments p LEFT "
            "JOIN clients c ON c.id = p.client_id LEFT JOIN bookings b "
            "ON b.id = p.booking_id WHERE p.status = 'due' AND "
            "p.due_date != '' AND p.due_date < ? AND " + _DUE_COUNTS
            + " ORDER BY p.due_date", (today.isoformat(),))
        for row in payments:
            row["days_overdue"] = (today
                                   - d.parse_date(row["due_date"])).days
        return {"payments": payments,
                "pipeline": self.pipeline_overdue()}

    def outstanding_balances(self):
        rows = []
        for booking in self.store.all(
                "bookings",
                "status NOT IN ('cancelled', 'no-show', 'inquiry')",
                order="shoot_date, id"):
            balance = self.svc.booking_balance(booking["id"])
            if balance["balance_cents"] > 0:
                client = self.store.get("clients", booking["client_id"])
                rows.append({**balance,
                             "client_name": client["name"] if client
                             else "",
                             "shoot_date": booking["shoot_date"],
                             "status": booking["status"]})
        by_currency = {}
        for row in rows:
            by_currency[row["currency"]] = \
                by_currency.get(row["currency"], 0) \
                + row["balance_cents"]
        return {"bookings": rows, "by_currency": by_currency}

    def revenue_by_month(self):
        rows = self.store.query(
            "SELECT substr(p.paid_date, 1, 7) AS month, p.currency, "
            "p.kind, SUM(p.amount_cents) AS total FROM payments p "
            "WHERE p.status = 'paid' AND p.paid_date != '' AND "
            + _NOT_DOUBLE_COUNTED
            + " GROUP BY month, p.currency, p.kind "
            "ORDER BY month, p.currency")
        result = {}
        for row in rows:
            key = (row["month"], row["currency"])
            entry = result.setdefault(key, {
                "month": row["month"], "currency": row["currency"],
                "collected_cents": 0, "refunded_cents": 0,
                "net_cents": 0})
            if row["kind"] == "refund":
                entry["refunded_cents"] += row["total"] or 0
            else:
                entry["collected_cents"] += row["total"] or 0
        for entry in result.values():
            entry["net_cents"] = (entry["collected_cents"]
                                  - entry["refunded_cents"])
        return [result[key] for key in sorted(result)]


    def revenue_by_package(self):
        # Live bookings form the rows; collected money is joined from
        # every booking (including cancelled/no-show/inquiry), and a
        # group whose only bookings are cancelled/no-show/inquiry
        # still gets a row when money was actually collected on it,
        # so collected money never vanishes from the report.
        rows = self.store.query(
            "SELECT COALESCE(pk.name, '(no package)') AS package, "
            "b.currency, COUNT(DISTINCT b.id) AS bookings, "
            "SUM(b.price_cents) AS booked_value_cents FROM bookings b "
            "LEFT JOIN packages pk ON pk.id = b.package_id WHERE "
            "b.status NOT IN ('cancelled', 'inquiry', 'no-show') "
            "GROUP BY package, b.currency ORDER BY package, b.currency")
        collected = {}
        for row in self.store.query(
                "SELECT COALESCE(pk.name, '(no package)') AS package, "
                "p.currency, p.kind, SUM(p.amount_cents) AS total FROM "
                "payments p JOIN bookings b ON b.id = p.booking_id "
                "LEFT JOIN packages pk ON pk.id = b.package_id WHERE "
                "p.status = 'paid' AND " + _NOT_DOUBLE_COUNTED
                + " GROUP BY package, p.currency, p.kind"):
            key = (row["package"], row["currency"])
            sign = -1 if row["kind"] == "refund" else 1
            collected[key] = collected.get(key, 0) \
                + sign * (row["total"] or 0)
        seen = set()
        for row in rows:
            key = (row["package"], row["currency"])
            seen.add(key)
            row["collected_cents"] = collected.get(key, 0)
        for row in self.store.query(
                "SELECT COALESCE(pk.name, '(no package)') AS package, "
                "b.currency, COUNT(DISTINCT b.id) AS bookings, "
                "SUM(b.price_cents) AS booked_value_cents FROM "
                "bookings b LEFT JOIN packages pk "
                "ON pk.id = b.package_id WHERE b.status IN "
                "('cancelled', 'inquiry', 'no-show') "
                "GROUP BY package, b.currency"):
            key = (row["package"], row["currency"])
            if key not in seen and collected.get(key, 0) != 0:
                row["collected_cents"] = collected[key]
                rows.append(row)
        rows.sort(key=lambda r: (r["package"], r["currency"]))
        return rows


    def revenue_by_photographer(self):
        # Same rule as revenue_by_package: collected money on
        # cancelled/no-show/inquiry bookings is reported, with a row
        # created for a photographer who has no live bookings in the
        # group but did collect money.
        rows = self.store.query(
            "SELECT ph.id AS photographer_id, ph.name AS photographer, "
            "b.currency, COUNT(DISTINCT b.id) AS bookings, "
            "SUM(b.price_cents) AS booked_value_cents FROM bookings b "
            "JOIN photographers ph ON ph.id = b.photographer_id WHERE "
            "b.status NOT IN ('cancelled', 'inquiry', 'no-show') "
            "GROUP BY ph.id, b.currency ORDER BY ph.name, b.currency")
        collected = {}
        for row in self.store.query(
                "SELECT b.photographer_id, p.currency, p.kind, "
                "SUM(p.amount_cents) AS total FROM payments p JOIN "
                "bookings b ON b.id = p.booking_id WHERE "
                "p.status = 'paid' AND b.photographer_id IS NOT NULL "
                "AND " + _NOT_DOUBLE_COUNTED
                + " GROUP BY b.photographer_id, p.currency, p.kind"):
            key = (row["photographer_id"], row["currency"])
            sign = -1 if row["kind"] == "refund" else 1
            collected[key] = collected.get(key, 0) \
                + sign * (row["total"] or 0)
        seen = set()
        for row in rows:
            key = (row["photographer_id"], row["currency"])
            seen.add(key)
            row["collected_cents"] = collected.get(key, 0)
        for row in self.store.query(
                "SELECT ph.id AS photographer_id, "
                "ph.name AS photographer, b.currency, "
                "COUNT(DISTINCT b.id) AS bookings, "
                "SUM(b.price_cents) AS booked_value_cents FROM "
                "bookings b JOIN photographers ph "
                "ON ph.id = b.photographer_id WHERE b.status IN "
                "('cancelled', 'inquiry', 'no-show') "
                "GROUP BY ph.id, b.currency"):
            key = (row["photographer_id"], row["currency"])
            if key not in seen and collected.get(key, 0) != 0:
                row["collected_cents"] = collected[key]
                rows.append(row)
        rows.sort(key=lambda r: (r["photographer"], r["currency"]))
        return rows

    def conversion(self):
        """Inquiry conversion + cancel/no-show rates, honest denominators."""
        total = self.store.scalar("SELECT COUNT(*) FROM bookings") or 0
        converted = self.store.scalar(
            "SELECT COUNT(*) FROM bookings WHERE status NOT IN "
            "('inquiry', 'cancelled')") or 0
        cancelled = self.store.scalar(
            "SELECT COUNT(*) FROM bookings WHERE status = 'cancelled'") \
            or 0
        no_show = self.store.scalar(
            "SELECT COUNT(*) FROM bookings WHERE status = 'no-show'") or 0
        # A no-show booking converted and then no-showed, so it
        # is already inside ``converted``; decided counts each
        # booking once.
        decided = converted + cancelled
        by_source = []
        for row in self.store.query(
                "SELECT c.source, COUNT(*) AS bookings, "
                "SUM(CASE WHEN b.status NOT IN ('inquiry', 'cancelled') "
                "THEN 1 ELSE 0 END) AS converted FROM bookings b JOIN "
                "clients c ON c.id = b.client_id GROUP BY c.source "
                "ORDER BY c.source"):
            row["conversion_rate"] = _rate(row["converted"],
                                           row["bookings"])
            by_source.append(row)
        return {
            "bookings_total": total, "converted": converted,
            "cancelled": cancelled, "no_shows": no_show,
            "conversion_rate": _rate(converted, total),
            "cancel_rate": _rate(cancelled, decided),
            "no_show_rate": _rate(no_show, decided),
            "denominators": {"conversion": total, "decided": decided},
            "by_source": by_source,
        }

    def turnaround_sla(self):
        """Delivered-on-time rate vs package turnaround, honest counts."""
        rows = self.store.all(
            "bookings",
            "status IN ('delivered', 'archived') AND shot_date != '' "
            "AND delivered_date != ''")
        on_time = 0
        details = []
        for row in rows:
            due = d.parse_date(row["shot_date"]) + timedelta(
                days=row["turnaround_days"])
            delivered = d.parse_date(row["delivered_date"])
            met = delivered <= due
            on_time += 1 if met else 0
            details.append({
                "booking_id": row["id"], "shot_date": row["shot_date"],
                "delivered_date": row["delivered_date"],
                "due_date": due.isoformat(), "on_time": met,
                "days": (delivered
                         - d.parse_date(row["shot_date"])).days})
        return {"delivered": len(rows), "on_time": on_time,
                "late": len(rows) - on_time,
                "compliance_rate": _rate(on_time, len(rows)),
                "details": details}

    def utilization(self, date_from="", date_to=""):
        """Booked minutes vs working minutes per photographer."""
        today = self.svc.today()
        start = d.parse_date(date_from, required=False) \
            or today - timedelta(days=30)
        end = d.parse_date(date_to, required=False) or today
        if end < start:
            raise ValidationError("date_to is before date_from", "RANGE")
        result = []
        for person in self.svc.list_photographers(include_inactive=True):
            work_days = {int(x) for x in person["work_days"].split(",")}
            off_days = set()
            for off in self.store.query(
                    "SELECT start_date, end_date FROM time_off WHERE "
                    "photographer_id = ? AND start_date <= ? AND "
                    "end_date >= ?",
                    (person["id"], end.isoformat(), start.isoformat())):
                cursor = max(start, d.parse_date(off["start_date"]))
                last = min(end, d.parse_date(off["end_date"]))
                while cursor <= last:
                    off_days.add(cursor)
                    cursor += timedelta(days=1)
            working_minutes = 0
            cursor = start
            while cursor <= end:
                if cursor.weekday() in work_days \
                        and cursor not in off_days:
                    working_minutes += (person["work_end_min"]
                                        - person["work_start_min"])
                cursor += timedelta(days=1)
            booked = self.store.scalar(
                "SELECT COALESCE(SUM(duration_min), 0) FROM bookings "
                "WHERE photographer_id = ? AND status NOT IN "
                "('cancelled', 'inquiry', 'no-show') AND shoot_date "
                "BETWEEN ? AND ?",
                (person["id"], start.isoformat(), end.isoformat())) or 0
            shoots = self.store.scalar(
                "SELECT COUNT(*) FROM bookings WHERE photographer_id = ? "
                "AND status NOT IN ('cancelled', 'inquiry', 'no-show') "
                "AND shoot_date BETWEEN ? AND ?",
                (person["id"], start.isoformat(), end.isoformat())) or 0
            result.append({
                "photographer_id": person["id"],
                "photographer": person["name"], "shoots": shoots,
                "booked_minutes": booked,
                "working_minutes": working_minutes,
                "utilization_rate": _rate(booked, working_minutes)})
        return {"from": start.isoformat(), "to": end.isoformat(),
                "photographers": result}

    def orders_summary(self):
        rows = self.store.query(
            "SELECT status, currency, COUNT(*) AS orders, "
            "SUM(quantity * unit_price_cents) AS total_cents, "
            "SUM(quantity * lab_cost_cents) AS lab_cents FROM orders "
            "GROUP BY status, currency ORDER BY status, currency")
        for row in rows:
            row["margin_cents"] = (row["total_cents"] or 0) \
                - (row["lab_cents"] or 0)
        return rows

    def lead_pipeline(self):
        """Lead counts by stage, follow-ups due, honest conversion."""
        counts = {status: 0 for status in d.LEAD_STATUSES}
        for row in self.store.query(
                "SELECT lead_status, COUNT(*) AS n FROM clients "
                "WHERE active = 1 GROUP BY lead_status"):
            if row["lead_status"] in counts:
                counts[row["lead_status"]] = row["n"]
        total = sum(counts.values())
        won = counts["booked"] + counts["client"]
        decided = won + counts["lost"]
        return {
            "by_status": counts, "total": total,
            "followups_due": self.svc.leads_due_followup(),
            "win_rate": _rate(won, decided),
            "denominators": {"decided": decided, "total": total},
        }

    def gear_alerts(self, warn_days=14):
        """Gear in maintenance, damaged/lost, or due back soon."""
        d.require_int(warn_days, "warn_days", 0, 3650)
        today = self.svc.today()
        alerts = []
        for gear in self.svc.list_gear():
            if gear["status"] == "available":
                continue
            until = d.parse_date(gear["maintenance_until"],
                                 required=False)
            alerts.append({
                "gear_id": gear["id"], "gear": gear["name"],
                "category": gear["category"], "status": gear["status"],
                "maintenance_until": gear["maintenance_until"],
                "overdue": bool(until and until < today),
                "due_within_warn_days": bool(
                    until and today <= until
                    <= today + timedelta(days=warn_days)),
            })
        checked_out = self.store.query(
            "SELECT bg.id AS link_id, bg.booking_id, g.name AS gear, "
            "b.shoot_date FROM booking_gear bg JOIN gear g "
            "ON g.id = bg.gear_id JOIN bookings b "
            "ON b.id = bg.booking_id WHERE bg.status = 'checked-out' "
            "ORDER BY b.shoot_date")
        return {"alerts": alerts, "checked_out": checked_out}

    def expenses_summary(self, date_from="", date_to=""):
        rows = self.svc.list_expenses(date_from=date_from,
                                      date_to=date_to)
        by_category, by_currency, by_month = {}, {}, {}
        for row in rows:
            key = (row["category"], row["currency"])
            entry = by_category.setdefault(key, {
                "category": row["category"], "currency": row["currency"],
                "expenses": 0, "total_cents": 0, "vat_cents": 0})
            entry["expenses"] += 1
            entry["total_cents"] += row["amount_cents"]
            entry["vat_cents"] += row["vat_cents"]
            by_currency[row["currency"]] = \
                by_currency.get(row["currency"], 0) + row["amount_cents"]
            month = (row["expense_date"] or "")[:7]
            mkey = (month, row["currency"])
            by_month[mkey] = by_month.get(mkey, 0) + row["amount_cents"]
        return {
            "by_category": [by_category[key]
                            for key in sorted(by_category)],
            "by_currency": by_currency,
            "by_month": [{"month": month, "currency": currency,
                          "total_cents": total}
                         for (month, currency), total
                         in sorted(by_month.items())],
            "expenses": len(rows),
        }

    def profit(self, date_from="", date_to=""):
        """Net collected minus expenses, per currency, never mixed."""
        where = ["p.status = 'paid'", _NOT_DOUBLE_COUNTED]
        params = []
        if date_from:
            where.append("p.paid_date >= ?")
            params.append(d.date_str(date_from, "date_from"))
        if date_to:
            where.append("p.paid_date <= ?")
            params.append(d.date_str(date_to, "date_to"))
        collected = {}
        for row in self.store.query(
                "SELECT p.currency, p.kind, SUM(p.amount_cents) AS total "
                "FROM payments p WHERE " + " AND ".join(where)
                + " GROUP BY p.currency, p.kind", params):
            entry = collected.setdefault(row["currency"], {
                "currency": row["currency"], "collected_cents": 0,
                "refunded_cents": 0, "expenses_cents": 0})
            if row["kind"] == "refund":
                entry["refunded_cents"] += row["total"] or 0
            else:
                entry["collected_cents"] += row["total"] or 0
        expenses = self.expenses_summary(date_from, date_to)["by_currency"]
        for currency, total in expenses.items():
            entry = collected.setdefault(currency, {
                "currency": currency, "collected_cents": 0,
                "refunded_cents": 0, "expenses_cents": 0})
            entry["expenses_cents"] = total
        for entry in collected.values():
            entry["net_collected_cents"] = (entry["collected_cents"]
                                            - entry["refunded_cents"])
            entry["profit_cents"] = (entry["net_collected_cents"]
                                     - entry["expenses_cents"])
        return [collected[key] for key in sorted(collected)]
