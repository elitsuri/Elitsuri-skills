"""Reports for YogaDesk Pro. Read-only; integer cents throughout.

Revenue is cash actually collected (payments minus refunds);
deposit-applied amounts and deposits held are never revenue.
Instructor payroll is per completed class plus a basis-point share
of the value attributed to that class (pack credit value, the
configured unlimited-visit value, private-session price, and
workshop ticket value), rounded half-up per class so lines add up.
Pay terms are snapshotted onto each item at completion, so raising
an instructor's pay never rewrites a closed period. The revenue
basis is attributed value (the instructor taught the class whether
or not the studio has collected yet); every payroll line also
reports how much of its attributed revenue is actually collected
versus still unpaid, so the exposure is explicit. Backfilled
(historical-record) sessions are excluded from payroll.
"""
from __future__ import annotations

from datetime import timedelta

from . import domain as d
from .errors import ValidationError


class Reports:
    def __init__(self, service):
        self.svc = service
        self.store = service.store

    def _range(self, date_from, date_to):
        start = d.parse_date(date_from, "date_from") if date_from \
            else None
        end = d.parse_date(date_to, "date_to") if date_to else None
        if start and end and end < start:
            raise ValidationError("date_to is before date_from.")
        return start, end

    def summary(self, today=None):
        today_date = self.svc._today(today)
        store = self.store
        open_invoices = [i for i in self.svc.list_invoices()
                         if i["status"] == "open"]
        return {
            "studio_name": store.settings()["studio_name"],
            "as_of": today_date.isoformat(),
            "members_active": store.scalar(
                "SELECT COUNT(*) FROM members WHERE status = 'active'"),
            "members_total": store.scalar(
                "SELECT COUNT(*) FROM members"),
            "instructors_active": store.scalar(
                "SELECT COUNT(*) FROM instructors WHERE active = 1"),
            "rooms_active": store.scalar(
                "SELECT COUNT(*) FROM rooms WHERE active = 1"),
            "memberships_active": store.scalar(
                "SELECT COUNT(*) FROM memberships "
                "WHERE status = 'active'"),
            "memberships_frozen": store.scalar(
                "SELECT COUNT(*) FROM memberships "
                "WHERE status = 'frozen'"),
            "credits_outstanding": sum(
                m["credits_remaining"]
                for m in self.svc.list_memberships()
                if m["status"] in ("active", "frozen")),
            "sessions_scheduled": store.scalar(
                "SELECT COUNT(*) FROM class_sessions "
                "WHERE status = 'scheduled' AND starts_at >= ?",
                (today_date.isoformat(),)),
            "bookings_active": store.scalar(
                "SELECT COUNT(*) FROM bookings WHERE status = 'booked'"),
            "waitlist_waiting": store.scalar(
                "SELECT COUNT(*) FROM waitlist WHERE status = 'waiting'"),
            "outstanding_cents": sum(i["balance_cents"]
                                     for i in open_invoices),
            "open_invoice_count": len(open_invoices),
            "rentals_active": store.scalar(
                "SELECT COUNT(*) FROM rentals WHERE status = 'active'"),
            "deposits_held_cents": store.scalar(
                "SELECT COALESCE(SUM(deposit_cents), 0) FROM rentals "
                "WHERE status = 'active'"),
            "low_stock_products": len(
                self.svc.list_products(low_stock_only=True)),
        }

    def revenue(self, date_from=None, date_to=None):
        """Collected cash by month and invoice kind (refunds netted)."""
        start, end = self._range(date_from, date_to)
        sql = ("SELECT substr(p.paid_on, 1, 7) AS month, i.kind, "
               "SUM(CASE WHEN p.kind = 'payment' THEN p.amount_cents "
               "WHEN p.kind = 'refund' THEN -p.amount_cents ELSE 0 END)"
               " AS net_cents, "
               "SUM(CASE WHEN p.kind = 'deposit_applied' "
               "THEN p.amount_cents ELSE 0 END) AS deposit_applied_cents "
               "FROM payments p JOIN invoices i ON i.id = p.invoice_id "
               "WHERE 1 = 1")
        params = []
        if start:
            sql += " AND p.paid_on >= ?"
            params.append(start.isoformat())
        if end:
            sql += " AND p.paid_on <= ?"
            params.append(end.isoformat())
        rows = self.store.all(
            sql + " GROUP BY month, i.kind ORDER BY month, i.kind",
            params)
        by_month = {}
        by_kind = {}
        for row in rows:
            by_month[row["month"]] = by_month.get(row["month"], 0) + \
                row["net_cents"]
            by_kind[row["kind"]] = by_kind.get(row["kind"], 0) + \
                row["net_cents"]
        return {"rows": rows, "by_month": by_month, "by_kind": by_kind,
                "total_cents": sum(by_kind.values()),
                "deposit_applied_cents": sum(
                    r["deposit_applied_cents"] for r in rows)}

    def arrears(self, today=None):
        today_date = self.svc._today(today)
        buckets = {"current": 0, "1_30": 0, "31_60": 0, "61_90": 0,
                   "over_90": 0}
        rows = []
        for invoice in self.svc.list_invoices(status="open"):
            if invoice["balance_cents"] <= 0:
                continue
            reference = invoice["due_on"] or invoice["issued_on"]
            age = (today_date - d.parse_date(reference)).days
            if age <= 0:
                bucket = "current"
            elif age <= 30:
                bucket = "1_30"
            elif age <= 60:
                bucket = "31_60"
            elif age <= 90:
                bucket = "61_90"
            else:
                bucket = "over_90"
            buckets[bucket] += invoice["balance_cents"]
            rows.append({"invoice_id": invoice["id"],
                         "member_id": invoice["member_id"],
                         "kind": invoice["kind"],
                         "balance_cents": invoice["balance_cents"],
                         "issued_on": invoice["issued_on"],
                         "due_on": invoice["due_on"],
                         "age_days": max(0, age), "bucket": bucket})
        return {"buckets_cents": buckets,
                "total_cents": sum(buckets.values()), "invoices": rows}

    def utilization(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        sessions = self.svc.list_sessions(date_from=date_from,
                                          date_to=date_to)
        sessions = [s for s in sessions if s["status"] != "cancelled"]
        capacity = sum(s["capacity"] for s in sessions)
        booked = sum(s["booked_count"] for s in sessions)
        attended = self.store.scalar(
            "SELECT COUNT(*) FROM bookings b JOIN class_sessions s "
            "ON s.id = b.session_id WHERE b.status = 'booked' "
            "AND b.attendance IN ('present', 'late') "
            "AND s.status != 'cancelled'"
            + (" AND s.starts_at >= ?" if start else "")
            + (" AND s.starts_at < ?" if end else ""),
            tuple(x for x in (
                start.isoformat() if start else None,
                (end + timedelta(days=1)).isoformat() if end else None)
                if x is not None))
        by_type = {}
        by_room = {}
        by_instructor = {}
        for s in sessions:
            for bucket, key in ((by_type, s["class_type"]),
                                (by_room, s["room_id"]),
                                (by_instructor, s["instructor_id"])):
                entry = bucket.setdefault(
                    key, {"sessions": 0, "capacity": 0, "booked": 0})
                entry["sessions"] += 1
                entry["capacity"] += s["capacity"]
                entry["booked"] += s["booked_count"]
        for bucket in (by_type, by_room, by_instructor):
            for entry in bucket.values():
                entry["utilization_percent_x100"] = d.percent_x100(
                    entry["booked"], entry["capacity"])
        return {
            "sessions": len(sessions), "capacity": capacity,
            "booked": booked, "attended": attended,
            "utilization_percent_x100": d.percent_x100(booked, capacity),
            "by_class_type": by_type,
            "by_room_id": {str(k): v for k, v in by_room.items()},
            "by_instructor_id": {str(k): v
                                 for k, v in by_instructor.items()},
        }

    def attendance(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        sql = ("SELECT b.attendance, COUNT(*) AS n FROM bookings b "
               "JOIN class_sessions s ON s.id = b.session_id "
               "WHERE b.status = 'booked' AND s.status = 'completed'")
        params = []
        if start:
            sql += " AND s.starts_at >= ?"
            params.append(start.isoformat())
        if end:
            sql += " AND s.starts_at < ?"
            params.append((end + timedelta(days=1)).isoformat())
        counts = {r["attendance"]: r["n"] for r in self.store.all(
            sql + " GROUP BY b.attendance", params)}
        total = sum(counts.values())
        attended = counts.get("present", 0) + counts.get("late", 0)
        no_show = counts.get("absent", 0) + counts.get("no_show", 0)
        return {"counts": counts, "total_bookings": total,
                "attended": attended, "no_shows": no_show,
                "attendance_percent_x100": d.percent_x100(attended,
                                                          total),
                "no_show_percent_x100": d.percent_x100(no_show, total)}

    def _collected_share(self, invoice_id, attributed_cents):
        """Collected portion of an attributed amount, pro-rata to
        how much of its invoice has actually been settled in cash."""
        if not invoice_id or attributed_cents <= 0:
            return 0
        invoice = self.svc.get_invoice(invoice_id)
        if invoice["total_cents"] <= 0:
            return attributed_cents
        cash = max(0, invoice["cash_paid_cents"] -
                   invoice["refunded_cents"])
        return min(attributed_cents,
                   attributed_cents * cash // invoice["total_cents"])

    def instructor_payroll(self, date_from=None, date_to=None):
        """Per-class fee + revenue share for completed teaching."""
        start, end = self._range(date_from, date_to)
        lines = []
        totals = {}

        def add(instructor, kind, ref_id, starts_at, revenue_cents,
                collected_cents, snapshot):
            # Snapshot terms frozen at completion win over today's
            # instructor row; -1 means a legacy row with no snapshot.
            per_class = snapshot[0] if snapshot[0] >= 0 else \
                instructor["pay_per_class_cents"]
            percent = snapshot[1] if snapshot[1] >= 0 else \
                instructor["pay_percent_bps"]
            share = d.percent_of_cents(revenue_cents, percent)
            line = {"instructor_id": instructor["id"],
                    "instructor_name": instructor["name"], "kind": kind,
                    "reference_id": ref_id, "starts_at": starts_at,
                    "revenue_cents": revenue_cents,
                    "collected_revenue_cents": collected_cents,
                    "unpaid_revenue_cents":
                        revenue_cents - collected_cents,
                    "revenue_basis": "attributed",
                    "per_class_cents": per_class,
                    "pay_percent_bps": percent,
                    "revenue_share_cents": share,
                    "pay_cents": per_class + share}
            lines.append(line)
            entry = totals.setdefault(instructor["id"], {
                "instructor_id": instructor["id"],
                "instructor_name": instructor["name"], "classes": 0,
                "revenue_cents": 0, "collected_revenue_cents": 0,
                "unpaid_revenue_cents": 0, "pay_cents": 0})
            entry["classes"] += 1
            entry["revenue_cents"] += revenue_cents
            entry["collected_revenue_cents"] += collected_cents
            entry["unpaid_revenue_cents"] += \
                revenue_cents - collected_cents
            entry["pay_cents"] += per_class + share

        def in_range(starts_at):
            day = starts_at[:10]
            return (not start or day >= start.isoformat()) and \
                (not end or day <= end.isoformat())

        instructors = {i["id"]: i
                       for i in self.svc.list_instructors()}
        for session in self.svc.list_sessions(status="completed"):
            if session.get("backfill"):
                continue
            if not in_range(session["starts_at"]):
                continue
            bookings = self.store.all(
                "SELECT b.value_cents, m.invoice_id FROM bookings b "
                "LEFT JOIN memberships m ON m.id = b.membership_id "
                "WHERE b.session_id = ? AND b.status = 'booked' "
                "AND b.attendance IN ('present', 'late', 'absent', "
                "'no_show', 'pending')", (session["id"],))
            revenue = sum(b["value_cents"] for b in bookings)
            collected = sum(
                self._collected_share(b["invoice_id"], b["value_cents"])
                for b in bookings)
            add(instructors[session["instructor_id"]], "class",
                session["id"], session["starts_at"], revenue, collected,
                (session["pay_per_class_snapshot_cents"],
                 session["pay_percent_snapshot_bps"]))
        for private in self.svc.list_private_sessions(
                status="completed"):
            if private.get("backfill"):
                continue
            if in_range(private["starts_at"]):
                add(instructors[private["instructor_id"]], "private",
                    private["id"], private["starts_at"],
                    private["price_cents"],
                    self._collected_share(private["invoice_id"],
                                          private["price_cents"]),
                    (private["pay_per_class_snapshot_cents"],
                     private["pay_percent_snapshot_bps"]))
        for workshop in self.svc.list_workshops(status="completed"):
            if workshop.get("backfill"):
                continue
            if in_range(workshop["starts_at"]):
                tickets = self.store.all(
                    "SELECT total_cents, invoice_id FROM "
                    "workshop_tickets WHERE workshop_id = ? "
                    "AND status = 'sold'", (workshop["id"],))
                revenue = sum(t["total_cents"] for t in tickets)
                collected = sum(
                    self._collected_share(t["invoice_id"],
                                          t["total_cents"])
                    for t in tickets)
                add(instructors[workshop["instructor_id"]], "workshop",
                    workshop["id"], workshop["starts_at"], revenue,
                    collected,
                    (workshop["pay_per_class_snapshot_cents"],
                     workshop["pay_percent_snapshot_bps"]))
        lines.sort(key=lambda x: (x["starts_at"], x["instructor_id"]))
        return {"lines": lines,
                "by_instructor": sorted(totals.values(),
                                        key=lambda x: x["instructor_id"]),
                "total_pay_cents": sum(x["pay_cents"] for x in lines),
                "total_unpaid_revenue_cents": sum(
                    x["unpaid_revenue_cents"] for x in lines)}

    def instructor_load(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        rows = []
        for instructor in self.svc.list_instructors():
            sessions = [s for s in self.svc.list_sessions(
                instructor_id=instructor["id"])
                if s["status"] != "cancelled"
                and (not start or s["starts_at"][:10] >=
                     start.isoformat())
                and (not end or s["starts_at"][:10] <= end.isoformat())]
            minutes = 0
            for s in sessions:
                delta = d.parse_datetime(s["ends_at"]) - \
                    d.parse_datetime(s["starts_at"])
                minutes += int(delta.total_seconds() // 60)
            rows.append({
                "instructor_id": instructor["id"],
                "instructor_name": instructor["name"],
                "sessions": len(sessions), "teaching_minutes": minutes,
                "students_booked": sum(s["booked_count"]
                                       for s in sessions),
                "capacity": sum(s["capacity"] for s in sessions),
            })
        return {"instructors": rows}

    def membership_health(self, today=None, expiring_within_days=30):
        today_date = self.svc._today(today)
        d.require_nonnegative_int(expiring_within_days,
                                  "expiring_within_days")
        horizon = today_date + timedelta(days=expiring_within_days)
        expiring, low_credit, frozen = [], [], []
        credit_liability = 0
        for membership in self.svc.list_memberships():
            if membership["status"] not in ("active", "frozen"):
                continue
            plan = self.svc._plan_snapshot(membership)
            if plan["kind"] != "unlimited" and \
                    membership["credits_total"]:
                # Liability from the enrollment-time snapshot: the
                # unspent share of the price actually sold, capped
                # at that price (goodwill credits add no liability
                # beyond what was paid).
                pack_size = plan["credits_included"] or \
                    membership["credits_total"]
                remaining = min(membership["credits_remaining"],
                                pack_size)
                credit_liability += d.round_half_up_div(
                    plan["price_cents"] * remaining, pack_size)
                if membership["credits_remaining"] <= 2:
                    low_credit.append(membership)
            if membership["status"] == "frozen":
                frozen.append(membership)
            # Frozen memberships can also be expiring; both lists
            # must show them (no elif hiding).
            if today_date <= d.parse_date(membership["expires_on"]) \
                    <= horizon:
                expiring.append(membership)
        churned = self.store.scalar(
            "SELECT COUNT(*) FROM memberships WHERE status IN "
            "('cancelled', 'expired')")
        members_left = self.store.scalar(
            "SELECT COUNT(*) FROM members WHERE status = 'left'")
        members_total = self.store.scalar("SELECT COUNT(*) FROM members")
        return {
            "expiring_within_days": expiring_within_days,
            "expiring_memberships": expiring,
            "low_credit_memberships": low_credit,
            "frozen_memberships": frozen,
            "credit_liability_cents": credit_liability,
            "memberships_churned": churned,
            "members_left": members_left,
            "members_total": members_total,
            "member_churn_percent_x100": d.percent_x100(members_left,
                                                        members_total),
        }

    def retail(self, date_from=None, date_to=None):
        start, end = self._range(date_from, date_to)
        sales = [s for s in self.svc.list_sales()
                 if (not start or s["sold_on"] >= start.isoformat())
                 and (not end or s["sold_on"] <= end.isoformat())]
        by_category = {}
        units = 0
        for sale in sales:
            for item in sale["items"]:
                product = self.svc.get_product(item["product_id"])
                entry = by_category.setdefault(
                    product["category"], {"units": 0, "revenue_cents": 0})
                entry["units"] += item["quantity"]
                entry["revenue_cents"] += item["quantity"] * \
                    item["unit_price_cents"]
                units += item["quantity"]
        net = sum(entry["revenue_cents"]
                  for entry in by_category.values())
        gross_incl_tax = sum(s["total_cents"] for s in sales)
        return {"sales_count": len(sales), "units_sold": units,
                # One tax basis per report: gross_cents is net of
                # tax and equals the by_category sum; the tax-inclusive
                # figure is reported separately, never mixed in.
                "gross_cents": net,
                "gross_incl_tax_cents": gross_incl_tax,
                "tax_cents": gross_incl_tax - net,
                "by_category": by_category,
                "low_stock": self.svc.list_products(low_stock_only=True),
                "inventory_value_cents": sum(
                    p["price_cents"] * p["stock_qty"]
                    for p in self.svc.list_products(active_only=True))}

    def expiries(self, today=None, within_days=60):
        today_date = self.svc._today(today)
        d.require_nonnegative_int(within_days, "within_days")
        horizon = (today_date + timedelta(days=within_days)).isoformat()
        waivers = [m for m in self.svc.list_members(status="active")
                   if m["waiver_signed"] and m["waiver_expires"]
                   and m["waiver_expires"] <= horizon]
        certs = self.store.all(
            "SELECT c.*, i.name AS instructor_name FROM "
            "instructor_certs c JOIN instructors i "
            "ON i.id = c.instructor_id WHERE c.expires_on != '' "
            "AND c.expires_on <= ? ORDER BY c.expires_on", (horizon,))
        return {"within_days": within_days,
                "waivers_expiring_or_expired": waivers,
                "certifications_expiring_or_expired": certs,
                "members_without_waiver": [
                    m for m in self.svc.list_members(status="active")
                    if not m["waiver_signed"]]}
