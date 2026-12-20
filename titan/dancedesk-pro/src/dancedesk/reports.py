"""Reports for DanceDesk Pro.

All money is integer cents. Revenue means money actually collected
(payments minus refunds, deposits excluded) unless a report says
otherwise; earned class value is reported separately so the two are
never silently mixed.
"""
from __future__ import annotations

from datetime import date, timedelta

from .domain import (parse_date, payroll_cents, percent_x100,
                     per_class_value_cents, require_positive_int)
from .errors import ValidationError
from .services import DanceService


class Reports:
    def __init__(self, service_or_store):
        if isinstance(service_or_store, DanceService):
            self.service = service_or_store
        else:
            self.service = DanceService(service_or_store)
        self.store = self.service.store

    # ---------------------------------------------------------------- basics
    def summary(self, today=None):
        day = parse_date(today or date.today()).isoformat()
        store = self.store
        outstanding = sum(
            i["balance_cents"] for i in self.service.list_invoices(
                status="open"))
        return {
            "studio_name": store.setting("studio_name"),
            "as_of": day,
            "active_students": store.scalar(
                "SELECT COUNT(*) FROM students WHERE status='active'"),
            "active_instructors": store.scalar(
                "SELECT COUNT(*) FROM instructors WHERE active=1"),
            "studios": store.scalar(
                "SELECT COUNT(*) FROM studios WHERE active=1"),
            "active_enrollments": store.scalar(
                "SELECT COUNT(*) FROM enrollments WHERE status='active'"),
            "upcoming_sessions": store.scalar(
                "SELECT COUNT(*) FROM class_sessions WHERE "
                "status='scheduled' AND starts_at >= ?", (day,)),
            "bookings_upcoming": store.scalar(
                "SELECT COUNT(*) FROM bookings b JOIN class_sessions s "
                "ON s.id=b.session_id WHERE b.status='booked' AND "
                "s.starts_at >= ?", (day,)),
            "waitlist_waiting": store.scalar(
                "SELECT COUNT(*) FROM waitlist WHERE status='waiting'"),
            "makeups_available": store.scalar(
                "SELECT COUNT(*) FROM makeup_credits WHERE "
                "status='available' AND expires_on >= ?", (day,)),
            "outstanding_cents": outstanding,
            "open_invoices": store.scalar(
                "SELECT COUNT(*) FROM invoices WHERE status='open'"),
            "costumes_on_loan": store.scalar(
                "SELECT COALESCE(SUM(quantity),0) FROM costume_loans "
                "WHERE status='active'"),
            "deposits_held_cents": store.scalar(
                "SELECT COALESCE(SUM(deposit_cents),0) FROM "
                "costume_loans WHERE status='active'"),
            "low_stock_products": len(
                self.service.list_products(low_stock_only=True)),
            "performances_upcoming": store.scalar(
                "SELECT COUNT(*) FROM performances WHERE "
                "status='scheduled' AND starts_at >= ?", (day,)),
        }

    def outstanding(self, today=None):
        day = parse_date(today or date.today())
        rows = []
        for invoice in self.service.list_invoices(status="open"):
            due = parse_date(invoice["due_on"] or invoice["issued_on"])
            rows.append({
                "invoice_id": invoice["id"],
                "student_id": invoice["student_id"],
                "student_name": (self.service.get_student(
                    invoice["student_id"])["name"]
                    if invoice["student_id"] else ""),
                "kind": invoice["kind"],
                "description": invoice["description"],
                "amount_cents": invoice["amount_cents"],
                "paid_cents": invoice["paid_cents"],
                "balance_cents": invoice["balance_cents"],
                "issued_on": invoice["issued_on"],
                "due_on": invoice["due_on"],
                "days_overdue": max(0, (day - due).days),
            })
        rows.sort(key=lambda r: (-r["days_overdue"], r["invoice_id"]))
        return {"as_of": day.isoformat(),
                "total_outstanding_cents": sum(
                    r["balance_cents"] for r in rows),
                "invoices": rows}

    def arrears_aging(self, today=None):
        day = parse_date(today or date.today())
        buckets = {"current": 0, "1_30": 0, "31_60": 0, "61_90": 0,
                   "over_90": 0}
        counts = {key: 0 for key in buckets}
        for row in self.outstanding(day)["invoices"]:
            overdue = row["days_overdue"]
            if overdue == 0:
                key = "current"
            elif overdue <= 30:
                key = "1_30"
            elif overdue <= 60:
                key = "31_60"
            elif overdue <= 90:
                key = "61_90"
            else:
                key = "over_90"
            buckets[key] += row["balance_cents"]
            counts[key] += 1
        return {"as_of": day.isoformat(), "buckets_cents": buckets,
                "invoice_counts": counts,
                "total_cents": sum(buckets.values())}

    # ---------------------------------------------------------------- payroll
    def instructor_payroll(self, date_from, date_to):
        """Pay per taught (completed) class, minutes x hourly rate
        rounded half-up per class so lines always add up."""
        start = parse_date(date_from, "date_from").isoformat()
        end = (parse_date(date_to, "date_to")
               + timedelta(days=1)).isoformat()
        rows = self.store.all(
            "SELECT s.*, i.name AS instructor_name, "
            "i.hourly_rate_cents FROM class_sessions s JOIN "
            "instructors i ON i.id=s.instructor_id WHERE "
            "s.status='completed' AND s.starts_at >= ? AND "
            "s.starts_at < ? ORDER BY s.instructor_id, s.starts_at",
            (start, end))
        per_instructor = {}
        for row in rows:
            from .domain import parse_datetime
            minutes = int((parse_datetime(row["ends_at"])
                           - parse_datetime(row["starts_at"])
                           ).total_seconds() // 60)
            pay = payroll_cents(minutes, row["hourly_rate_cents"])
            entry = per_instructor.setdefault(row["instructor_id"], {
                "instructor_id": row["instructor_id"],
                "instructor_name": row["instructor_name"],
                "hourly_rate_cents": row["hourly_rate_cents"],
                "classes": 0, "minutes": 0, "pay_cents": 0,
                "lines": []})
            entry["classes"] += 1
            entry["minutes"] += minutes
            entry["pay_cents"] += pay
            entry["lines"].append({
                "session_id": row["id"], "starts_at": row["starts_at"],
                "style": row["style"], "minutes": minutes,
                "pay_cents": pay})
        instructors = sorted(per_instructor.values(),
                             key=lambda e: e["instructor_name"])
        return {"date_from": start, "date_to": date_to if isinstance(
                    date_to, str) else parse_date(date_to).isoformat(),
                "instructors": instructors,
                "total_pay_cents": sum(e["pay_cents"]
                                       for e in instructors),
                "total_classes": sum(e["classes"] for e in instructors)}

    # ---------------------------------------------------------------- revenue
    def revenue_by_month(self, date_from=None, date_to=None):
        sql = ("SELECT substr(p.paid_on,1,7) AS month, "
               "SUM(CASE WHEN p.kind='payment' THEN p.amount_cents "
               "WHEN p.kind='refund' THEN -p.amount_cents ELSE 0 END) "
               "AS cents, COUNT(*) AS entries FROM payments p "
               "WHERE p.kind IN ('payment','refund')")
        params = []
        if date_from:
            sql += " AND p.paid_on >= ?"
            params.append(parse_date(date_from, "date_from").isoformat())
        if date_to:
            sql += " AND p.paid_on <= ?"
            params.append(parse_date(date_to, "date_to").isoformat())
        sql += " GROUP BY month ORDER BY month"
        rows = self.store.all(sql, params)
        return {"months": rows,
                "total_cents": sum(r["cents"] for r in rows)}

    def revenue_by_kind(self):
        rows = self.store.all(
            "SELECT i.kind, SUM(CASE WHEN p.kind='payment' "
            "THEN p.amount_cents WHEN p.kind='refund' "
            "THEN -p.amount_cents ELSE 0 END) AS cents FROM payments p "
            "JOIN invoices i ON i.id=p.invoice_id WHERE p.kind IN "
            "('payment','refund') GROUP BY i.kind ORDER BY i.kind")
        return {"kinds": rows,
                "total_cents": sum(r["cents"] for r in rows)}

    def _earned_booking_value(self, booking):
        """Earned value of one settled booking: plan price spread over
        its credits. Unlimited and make-up bookings earn 0 here (the
        cash was counted when the plan was paid)."""
        if booking["credit_source"] != "enrollment" or \
                not booking["enrollment_id"]:
            return 0
        enrollment = self.store.one(
            "SELECT plan_id, credits_total FROM enrollments WHERE id=?",
            (booking["enrollment_id"],))
        if not enrollment or enrollment["credits_total"] == 0:
            return 0
        plan = self.store.one("SELECT price_cents FROM plans WHERE id=?",
                              (enrollment["plan_id"],))
        return per_class_value_cents(plan["price_cents"],
                                     enrollment["credits_total"])

    def earned_by_style(self, date_from=None, date_to=None):
        return self._earned_grouped("style", date_from, date_to)

    def earned_by_instructor(self, date_from=None, date_to=None):
        return self._earned_grouped("instructor", date_from, date_to)

    def _earned_grouped(self, group, date_from, date_to):
        sql = ("SELECT b.*, s.style, s.instructor_id, s.starts_at "
               "FROM bookings b JOIN class_sessions s "
               "ON s.id=b.session_id WHERE b.status='booked' AND "
               "b.attendance IN ('present','late','absent')")
        params = []
        if date_from:
            sql += " AND s.starts_at >= ?"
            params.append(parse_date(date_from, "date_from").isoformat())
        if date_to:
            end = parse_date(date_to, "date_to") + timedelta(days=1)
            sql += " AND s.starts_at < ?"
            params.append(end.isoformat())
        grouped = {}
        for booking in self.store.all(sql, params):
            if group == "style":
                key = booking["style"]
                label = {"style": key}
            else:
                key = booking["instructor_id"]
                label = {"instructor_id": key,
                         "instructor_name": self.service.get_instructor(
                             key)["name"]}
            entry = grouped.setdefault(key, {**label, "bookings": 0,
                                             "earned_cents": 0})
            entry["bookings"] += 1
            entry["earned_cents"] += self._earned_booking_value(booking)
        rows = sorted(grouped.values(),
                      key=lambda r: -r["earned_cents"])
        return {"rows": rows,
                "total_earned_cents": sum(r["earned_cents"]
                                          for r in rows)}

    # ------------------------------------------------------------- utilization
    def utilization(self, date_from, date_to):
        start = parse_date(date_from, "date_from")
        end = parse_date(date_to, "date_to")
        if end < start:
            raise ValidationError("date_to cannot be before date_from.")
        settings = self.store.settings()
        from .domain import parse_time
        open_minutes = ((parse_time(settings["close_time"]).hour * 60
                         + parse_time(settings["close_time"]).minute)
                        - (parse_time(settings["open_time"]).hour * 60
                           + parse_time(settings["open_time"]).minute))
        days = (end - start).days + 1
        available_per_studio = open_minutes * days
        sessions = self.store.all(
            "SELECT * FROM class_sessions WHERE status IN "
            "('scheduled','completed') AND starts_at >= ? AND "
            "starts_at < ?", (start.isoformat(),
                              (end + timedelta(days=1)).isoformat()))
        from .domain import parse_datetime
        studio_minutes = {}
        instructor_minutes = {}
        instructor_classes = {}
        for session in sessions:
            minutes = int((parse_datetime(session["ends_at"])
                           - parse_datetime(session["starts_at"])
                           ).total_seconds() // 60)
            studio_minutes[session["studio_id"]] = \
                studio_minutes.get(session["studio_id"], 0) + minutes
            instructor_minutes[session["instructor_id"]] = \
                instructor_minutes.get(session["instructor_id"], 0) \
                + minutes
            instructor_classes[session["instructor_id"]] = \
                instructor_classes.get(session["instructor_id"], 0) + 1
        studios = []
        for studio in self.service.list_studios():
            used = studio_minutes.get(studio["id"], 0)
            studios.append({
                "studio_id": studio["id"], "studio_name": studio["name"],
                "booked_minutes": used,
                "available_minutes": available_per_studio,
                "utilization_percent_x100": percent_x100(
                    used, available_per_studio)})
        instructors = []
        for instructor in self.service.list_instructors():
            used = instructor_minutes.get(instructor["id"], 0)
            instructors.append({
                "instructor_id": instructor["id"],
                "instructor_name": instructor["name"],
                "classes": instructor_classes.get(instructor["id"], 0),
                "taught_minutes": used})
        return {"date_from": start.isoformat(),
                "date_to": end.isoformat(), "days": days,
                "studios": studios, "instructors": instructors}

    def attendance_report(self, date_from=None, date_to=None):
        sql = ("SELECT b.attendance, COUNT(*) AS n FROM bookings b "
               "JOIN class_sessions s ON s.id=b.session_id WHERE 1=1")
        params = []
        if date_from:
            sql += " AND s.starts_at >= ?"
            params.append(parse_date(date_from, "date_from").isoformat())
        if date_to:
            end = parse_date(date_to, "date_to") + timedelta(days=1)
            sql += " AND s.starts_at < ?"
            params.append(end.isoformat())
        sql += " GROUP BY b.attendance"
        counts = {row["attendance"]: row["n"]
                  for row in self.store.all(sql, params)}
        settled = sum(counts.get(k, 0) for k in
                      ("present", "late", "absent", "excused"))
        attended = counts.get("present", 0) + counts.get("late", 0)
        return {
            "counts": counts,
            "settled": settled,
            "attended": attended,
            "attendance_percent_x100": percent_x100(attended, settled),
            "no_show_percent_x100": percent_x100(
                counts.get("absent", 0), settled),
            "late_percent_x100": percent_x100(counts.get("late", 0),
                                              settled),
        }

    def student_progress(self, student_id):
        student = self.service.get_student(student_id)
        bookings = self.service.list_bookings(student_id=student["id"])
        by_style = {}
        counts = {}
        for booking in bookings:
            counts[booking["attendance"]] = \
                counts.get(booking["attendance"], 0) + 1
            session = self.service.get_session(booking["session_id"])
            entry = by_style.setdefault(session["style"], {
                "style": session["style"], "bookings": 0,
                "attended": 0})
            entry["bookings"] += 1
            if booking["attendance"] in ("present", "late"):
                entry["attended"] += 1
        enrollments = self.service.list_enrollments(
            student_id=student["id"])
        balance = self.service.student_balance(student["id"])
        return {
            "student_id": student["id"], "student_name": student["name"],
            "level": student["level"], "status": student["status"],
            "styles": student["styles"],
            "attendance_counts": counts,
            "by_style": sorted(by_style.values(),
                               key=lambda r: r["style"]),
            "enrollments": enrollments,
            "makeups_available": len(self.service.list_makeups(
                student_id=student["id"], status="available")),
            "outstanding_cents": balance["outstanding_cents"],
            "cast_assignments": self.store.all(
                "SELECT ca.*, p.title AS performance_title FROM "
                "cast_assignments ca JOIN performances p "
                "ON p.id=ca.performance_id WHERE ca.student_id=?",
                (student["id"],)),
        }

    def inventory_report(self):
        products = self.service.list_products()
        costumes = self.service.list_costumes()
        return {
            "products": products,
            "low_stock": [p for p in products if p["low_stock"]],
            "retail_stock_value_cents": sum(
                p["price_cents"] * p["stock_qty"] for p in products),
            "costumes": costumes,
            "costumes_on_loan": sum(c["on_loan"] for c in costumes),
            "deposits_held_cents": self.store.scalar(
                "SELECT COALESCE(SUM(deposit_cents),0) FROM "
                "costume_loans WHERE status='active'"),
        }

    def performance_report(self, performance_id):
        """ticket_revenue_cents is cash actually collected (payments
        minus refunds on ticket invoices), consistent with every
        other revenue figure. Gross sold value and the still-
        outstanding part are reported separately."""
        performance = self.service.get_performance(
            require_positive_int(performance_id, "performance_id"))
        sales = [s for s in self.service.list_ticket_sales(
            performance_id=performance["id"]) if s["status"] == "sold"]
        gross = sum(s["total_cents"] for s in sales)
        collected = sum(
            self.service._invoice_refundable(s["invoice_id"])
            for s in sales if s["invoice_id"])
        return {
            "performance": performance,
            "cast": self.service.list_cast(performance["id"]),
            "tickets_sold": performance["tickets_sold"],
            "tickets_remaining": performance["tickets_remaining"],
            "ticket_revenue_cents": collected,
            "ticket_sales_gross_cents": gross,
            "ticket_outstanding_cents": gross - collected,
            "sales": sales,
        }
