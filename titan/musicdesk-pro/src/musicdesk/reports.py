"""Reports for MusicDesk Pro.

Definitions (also in README, so numbers are never a surprise):
- Payroll counts completed lessons plus, by default, late student
  cancellations (the teacher kept the slot). Timely cancellations
  and teacher/school cancellations never count. Group lessons count
  once for the teacher. Pay is per-lesson minutes x the hourly rate
  snapshotted on the lesson at completion/cancellation time (later
  rate or free-cancel-window changes never rewrite past payroll),
  rounded half-up to cents per lesson, then summed. A completed
  lesson with no student places is flagged as empty and not paid.
- Cash revenue is payments received (refunds negative) in the
  period, excluding rental-deposit liability movements
  (deposit_received / deposit_refund); deposit money applied to
  late/damage charges counts when applied. Invoiced revenue
  excludes the deposit portion of rental invoices. Earned revenue
  by teacher values each completed lesson place at enrollment
  price / credits_total, including make-up lessons valued through
  the make-up credit's enrollment.
- Utilization divides booked (scheduled + completed) minutes by
  working-hours minutes across every day in the range; lessons
  booked outside working hours can push it over 100%, and those
  outside-hours minutes are reported separately.
"""
from __future__ import annotations

from datetime import date, timedelta

from .domain import (cancellation_outcome, minutes_between,
                     parse_date, parse_datetime, parse_time,
                     payroll_cents, per_lesson_value_cents,
                     percent_x100, require_positive_int,
                     round_half_up_div, working_minutes_per_day)
from .errors import ValidationError


class Reports:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def _range(self, start, end, default_days=30):
        end_d = parse_date(end) if end else date.today()
        start_d = (parse_date(start) if start
                   else end_d - timedelta(days=default_days - 1))
        if end_d < start_d:
            raise ValidationError("end is before start.")
        return start_d, end_d

    # -------------------------------------------------------------- summary
    def summary(self, as_of=None):
        ref = parse_date(as_of) if as_of else date.today()
        svc = self.service
        today_lessons = svc.list_lessons(on_date=ref)
        outstanding = svc.outstanding_balances(as_of=ref)
        overdue = svc.overdue_invoices(as_of=ref)
        return {
            "date": ref.isoformat(),
            "school_name": svc.get_settings()["school_name"],
            "active_students": len(svc.list_students(status="active")),
            "paused_students": len(svc.list_students(status="paused")),
            "active_teachers": len(svc.list_teachers(active_only=True)),
            "active_enrollments": len(
                svc.list_enrollments(active_only=True)),
            "lessons_today": len([
                l for l in today_lessons
                if l["status"] in ("scheduled", "completed")]),
            "lessons_today_detail": today_lessons,
            "outstanding_cents": sum(b["balance_cents"]
                                     for b in outstanding),
            "overdue_cents": sum(i["balance_cents"] for i in overdue),
            "overdue_invoices": len(overdue),
            "students_with_balance": len(outstanding),
            "makeup_credits_available": len([
                m for m in svc.list_makeup_credits(
                    status="available", as_of=ref) if not m["expired"]]),
            "overdue_rentals": len(svc.overdue_rentals(as_of=ref)),
            "active_rentals": len(svc.list_rentals(status="active")),
            "low_stock_products": len(
                svc.list_products(active_only=True, low_stock_only=True)),
            "expiring_enrollments_14d": len(
                svc.expiring_enrollments(14, as_of=ref)),
        }

    # --------------------------------------------------------------- payroll
    def teacher_payroll(self, start=None, end=None, teacher_id=None,
                        include_late_cancellations=True):
        start_d, end_d = self._range(start, end)
        sql = ("SELECT l.*, t.name AS teacher_name, "
               "t.hourly_rate_cents, "
               "(SELECT COUNT(*) FROM lesson_students ls "
               "WHERE ls.lesson_id = l.id AND "
               "ls.attendance <> 'cancelled') AS place_count "
               "FROM lessons l "
               "JOIN teachers t ON t.id = l.teacher_id "
               "WHERE substr(l.starts_at, 1, 10) BETWEEN ? AND ?")
        params = [start_d.isoformat(), end_d.isoformat()]
        if teacher_id:
            sql += " AND l.teacher_id = ?"
            params.append(require_positive_int(teacher_id, "teacher_id"))
        lessons = self.store.query(sql + " ORDER BY l.starts_at", params)
        by_teacher = {}
        for lesson in lessons:
            entry = by_teacher.setdefault(lesson["teacher_id"], {
                "teacher_id": lesson["teacher_id"],
                "teacher_name": lesson["teacher_name"],
                "hourly_rate_cents": lesson["hourly_rate_cents"],
                "lessons_taught": 0, "minutes_taught": 0,
                "empty_lessons": 0,
                "late_cancellations": 0, "timely_cancellations": 0,
                "teacher_cancellations": 0, "amount_cents": 0,
                "_rates": set()})
            minutes = minutes_between(lesson["starts_at"],
                                      lesson["ends_at"])
            # Rate frozen on the lesson at completion/cancellation;
            # only legacy lessons without a snapshot fall back to
            # the teacher's current rate.
            rate = lesson.get("payroll_rate_cents")
            if rate is None:
                rate = lesson["hourly_rate_cents"]
            if lesson["status"] == "completed":
                if not lesson.get("place_count"):
                    entry["empty_lessons"] += 1
                    continue
                entry["lessons_taught"] += 1
                entry["minutes_taught"] += minutes
                entry["_rates"].add(rate)
                entry["amount_cents"] += payroll_cents(minutes, rate)
            elif lesson["status"] == "cancelled_student":
                if self._was_late_cancellation(lesson):
                    entry["late_cancellations"] += 1
                    if include_late_cancellations:
                        entry["minutes_taught"] += minutes
                        entry["_rates"].add(rate)
                        entry["amount_cents"] += payroll_cents(
                            minutes, rate)
                else:
                    entry["timely_cancellations"] += 1
            elif lesson["status"] in ("cancelled_teacher",
                                      "cancelled_school"):
                entry["teacher_cancellations"] += 1
        rows = sorted(by_teacher.values(),
                      key=lambda r: r["teacher_name"])
        for row in rows:
            row["hours_x100"] = percent_x100(row["minutes_taught"], 60)
            rates = sorted(row.pop("_rates"))
            row["payroll_rates_cents"] = rates
            if len(rates) == 1:
                row["hourly_rate_cents"] = rates[0]
        return {
            "start": start_d.isoformat(), "end": end_d.isoformat(),
            "include_late_cancellations": bool(
                include_late_cancellations),
            "teachers": rows,
            "total_amount_cents": sum(r["amount_cents"] for r in rows),
            "total_lessons_taught": sum(r["lessons_taught"]
                                        for r in rows),
            "total_minutes": sum(r["minutes_taught"] for r in rows),
            "total_empty_lessons": sum(r["empty_lessons"]
                                       for r in rows),
        }


    def _was_late_cancellation(self, lesson):
        """A student cancellation was late when no make-up credit was
        granted for it (timely ones always grant one, unless the
        lesson had no credit attached at all — then the fee/credit
        outcome is judged by the cancellation timestamp)."""
        if lesson.get("cancellation_timely") is not None:
            return not lesson["cancellation_timely"]
        if not lesson.get("cancelled_at"):
            return False
        settings = self.service.get_settings()
        free_hours = lesson.get("free_cancel_hours_snapshot")
        if free_hours is None:
            free_hours = int(settings.get("free_cancel_hours", "24"))
        outcome = cancellation_outcome(
            lesson["starts_at"], lesson["cancelled_at"], "student",
            free_hours)
        return not outcome["timely"]

    # --------------------------------------------------------------- revenue
    def revenue_by_month(self, start=None, end=None):
        start_d, end_d = self._range(start, end, default_days=365)
        rows = self.store.query(
            "SELECT substr(paid_on, 1, 7) AS month, "
            "SUM(amount_cents) AS cash_cents, COUNT(*) AS payments "
            "FROM payments WHERE paid_on BETWEEN ? AND ? AND kind "
            "NOT IN ('deposit_received', 'deposit_refund') "
            "GROUP BY month ORDER BY month",
            (start_d.isoformat(), end_d.isoformat()))
        invoiced = {r["month"]: r["invoiced_cents"] for r in
                    self.store.query(
                        "SELECT substr(issued_on, 1, 7) AS month, "
                        "SUM(total_cents - deposit_cents) AS "
                        "invoiced_cents FROM invoices WHERE "
                        "status <> 'void' AND issued_on BETWEEN ? "
                        "AND ? GROUP BY month",
                        (start_d.isoformat(), end_d.isoformat()))}
        for row in rows:
            row["invoiced_cents"] = invoiced.pop(row["month"], 0)
        for month, cents in sorted(invoiced.items()):
            rows.append({"month": month, "cash_cents": 0,
                         "payments": 0, "invoiced_cents": cents})
        rows.sort(key=lambda r: r["month"])
        return {"start": start_d.isoformat(), "end": end_d.isoformat(),
                "months": rows,
                "total_cash_cents": sum(r["cash_cents"] for r in rows),
                "total_invoiced_cents": sum(r["invoiced_cents"]
                                            for r in rows)}

    def revenue_by_instrument(self, start=None, end=None):
        """Cash received, attributed through the invoice: tuition via
        the enrollment's plan instrument (falling back to the
        student's instrument), rentals via the rented instrument,
        retail/fees as their own buckets."""
        start_d, end_d = self._range(start, end, default_days=365)
        payments = self.store.query(
            "SELECT p.amount_cents, i.kind AS invoice_kind, "
            "pl.instrument AS plan_instrument, "
            "s.instrument AS student_instrument "
            "FROM payments p LEFT JOIN invoices i ON i.id = p.invoice_id "
            "LEFT JOIN enrollments e ON e.id = i.enrollment_id "
            "LEFT JOIN plans pl ON pl.id = e.plan_id "
            "LEFT JOIN students s ON s.id = p.student_id "
            "WHERE p.paid_on BETWEEN ? AND ? AND p.kind NOT IN "
            "('deposit_received', 'deposit_refund')",
            (start_d.isoformat(), end_d.isoformat()))
        buckets = {}
        for payment in payments:
            if payment["invoice_kind"] == "tuition":
                key = (payment["plan_instrument"]
                       or payment["student_instrument"] or "tuition")
            elif payment["invoice_kind"] in ("retail", "rental", "fee"):
                key = payment["invoice_kind"]
            else:
                key = payment["student_instrument"] or "other"
            entry = buckets.setdefault(key, {
                "instrument": key, "cash_cents": 0, "payments": 0})
            entry["cash_cents"] += payment["amount_cents"]
            entry["payments"] += 1
        rows = sorted(buckets.values(),
                      key=lambda r: -r["cash_cents"])
        return {"start": start_d.isoformat(), "end": end_d.isoformat(),
                "instruments": rows,
                "total_cash_cents": sum(r["cash_cents"] for r in rows)}

    def revenue_by_teacher(self, start=None, end=None):
        """Earned value of completed lessons per teacher."""
        start_d, end_d = self._range(start, end, default_days=365)
        rows = self.store.query(
            "SELECT l.teacher_id, t.name AS teacher_name, "
            "COALESCE(mc.enrollment_id, ls.enrollment_id) AS "
            "enrollment_id, e.price_cents, e.credits_total "
            "FROM lessons l JOIN teachers t ON t.id = l.teacher_id "
            "JOIN lesson_students ls ON ls.lesson_id = l.id "
            "LEFT JOIN makeup_credits mc "
            "ON mc.id = ls.makeup_credit_id "
            "LEFT JOIN enrollments e ON e.id = "
            "COALESCE(mc.enrollment_id, ls.enrollment_id) "
            "WHERE l.status = 'completed' AND "
            "ls.attendance IN ('present', 'late', 'absent') AND "
            "substr(l.starts_at, 1, 10) BETWEEN ? AND ?",
            (start_d.isoformat(), end_d.isoformat()))
        by_teacher = {}
        for row in rows:
            entry = by_teacher.setdefault(row["teacher_id"], {
                "teacher_id": row["teacher_id"],
                "teacher_name": row["teacher_name"],
                "lesson_places": 0, "earned_cents": 0,
                "unpriced_places": 0})
            entry["lesson_places"] += 1
            if row["enrollment_id"] and row["credits_total"]:
                entry["earned_cents"] += per_lesson_value_cents(
                    row["price_cents"], row["credits_total"])
            else:
                entry["unpriced_places"] += 1
        result = sorted(by_teacher.values(),
                        key=lambda r: -r["earned_cents"])
        return {"start": start_d.isoformat(), "end": end_d.isoformat(),
                "teachers": result,
                "total_earned_cents": sum(r["earned_cents"]
                                          for r in result)}

    # ------------------------------------------------------------ utilization
    def utilization(self, start=None, end=None):
        start_d, end_d = self._range(start, end, default_days=7)
        settings = self.service.get_settings()
        per_day = working_minutes_per_day(settings["open_time"],
                                          settings["close_time"])
        days = (end_d - start_d).days + 1
        available = per_day * days
        lessons = self.store.query(
            "SELECT * FROM lessons WHERE status IN "
            "('scheduled', 'completed') AND "
            "substr(starts_at, 1, 10) BETWEEN ? AND ?",
            (start_d.isoformat(), end_d.isoformat()))

        open_t = parse_time(settings["open_time"])
        close_t = parse_time(settings["close_time"])

        def outside_minutes(lesson):
            start = parse_datetime(lesson["starts_at"])
            end = parse_datetime(lesson["ends_at"])
            window_start = start.replace(
                hour=open_t.hour, minute=open_t.minute, second=0)
            window_end = start.replace(
                hour=close_t.hour, minute=close_t.minute, second=0)
            inside = max(0, int((min(end, window_end)
                                 - max(start, window_start)
                                 ).total_seconds() // 60)) \
                if end > window_start and start < window_end else 0
            return minutes_between(start, end) - inside

        def bucket(rows, key, name_key, names):
            grouped = {}
            for lesson in lessons:
                owner = lesson[key]
                if owner is None:
                    continue
                entry = grouped.setdefault(owner, {
                    name_key: owner, "name": names.get(owner, ""),
                    "lessons": 0, "booked_minutes": 0,
                    "outside_hours_minutes": 0})
                entry["lessons"] += 1
                entry["booked_minutes"] += minutes_between(
                    lesson["starts_at"], lesson["ends_at"])
                entry["outside_hours_minutes"] += \
                    outside_minutes(lesson)
            result = []
            for owner in rows:
                entry = grouped.get(owner["id"], {
                    name_key: owner["id"], "name": owner["name"],
                    "lessons": 0, "booked_minutes": 0,
                    "outside_hours_minutes": 0})
                entry["available_minutes"] = available
                entry["utilization_percent_x100"] = percent_x100(
                    entry["booked_minutes"], available)
                result.append(entry)
            return sorted(result,
                          key=lambda r: -r["booked_minutes"])

        teachers = self.service.list_teachers(active_only=True)
        rooms = self.service.list_rooms(active_only=True)
        return {
            "start": start_d.isoformat(), "end": end_d.isoformat(),
            "days": days, "working_minutes_per_day": per_day,
            "available_minutes_each": available,
            "note": ("Utilization can exceed 100% when lessons are "
                     "booked outside working hours; those minutes "
                     "are in outside_hours_minutes."),
            "teachers": bucket(
                teachers, "teacher_id", "teacher_id",
                {t["id"]: t["name"] for t in teachers}),
            "rooms": bucket(
                rooms, "room_id", "room_id",
                {r["id"]: r["name"] for r in rooms}),
        }

    # ------------------------------------------------------- student progress
    def student_progress(self, student_id, start=None, end=None):
        student = self.service.get_student(student_id)
        start_d, end_d = self._range(start, end, default_days=90)
        practice = self.service.list_practice(
            student_id=student_id, start=start_d, end=end_d)
        total_minutes = sum(p["minutes"] for p in practice)
        practice_days = len({p["practiced_on"] for p in practice})
        lessons = self.store.query(
            "SELECT l.status, ls.attendance, l.starts_at, "
            "l.practice_assignment FROM lesson_students ls "
            "JOIN lessons l ON l.id = ls.lesson_id "
            "WHERE ls.student_id = ? AND "
            "substr(l.starts_at, 1, 10) BETWEEN ? AND ? "
            "ORDER BY l.starts_at",
            (student_id, start_d.isoformat(), end_d.isoformat()))
        attendance = {}
        for lesson in lessons:
            attendance[lesson["attendance"]] = \
                attendance.get(lesson["attendance"], 0) + 1
        attended = attendance.get("present", 0) + \
            attendance.get("late", 0)
        marked = attended + attendance.get("absent", 0)
        enrollments = self.service.list_enrollments(
            student_id=student_id)
        balance = self.service.student_balance(student_id)
        last_assignment = ""
        for lesson in reversed(lessons):
            if lesson["practice_assignment"]:
                last_assignment = lesson["practice_assignment"]
                break
        span_days = (end_d - start_d).days + 1
        return {
            "student_id": student["id"],
            "student_name": student["name"],
            "instrument": student["instrument"],
            "level": student["level"], "status": student["status"],
            "start": start_d.isoformat(), "end": end_d.isoformat(),
            "practice_minutes": total_minutes,
            "practice_sessions": len(practice),
            "practice_days": practice_days,
            "avg_practice_minutes_per_day_x100":
                round_half_up_div(total_minutes * 100, span_days)
                if span_days else 0,
            "lessons_in_period": len(lessons),
            "attendance": attendance,
            "attendance_rate_percent_x100": percent_x100(
                attended, marked),
            "credits_remaining": sum(
                e["credits_remaining"] for e in enrollments
                if e["status"] == "active"),
            "makeup_credits_available": len([
                m for m in self.service.list_makeup_credits(
                    student_id=student_id, status="available")
                if not m["expired"]]),
            "balance_cents": balance["balance_cents"],
            "last_practice_assignment": last_assignment,
            "enrollments": enrollments,
        }

    def practice_leaderboard(self, start=None, end=None, limit=20):
        start_d, end_d = self._range(start, end, default_days=30)
        limit = require_positive_int(limit, "limit")
        rows = self.store.query(
            "SELECT p.student_id, s.name AS student_name, "
            "s.instrument, SUM(p.minutes) AS total_minutes, "
            "COUNT(*) AS sessions, "
            "COUNT(DISTINCT p.practiced_on) AS practice_days "
            "FROM practice_logs p JOIN students s "
            "ON s.id = p.student_id WHERE p.practiced_on BETWEEN ? "
            "AND ? GROUP BY p.student_id ORDER BY total_minutes DESC "
            "LIMIT ?", (start_d.isoformat(), end_d.isoformat(), limit))
        return {"start": start_d.isoformat(), "end": end_d.isoformat(),
                "students": rows}

    # ------------------------------------------------------------ operations
    def attendance_report(self, start=None, end=None, teacher_id=None):
        start_d, end_d = self._range(start, end, default_days=30)
        sql = ("SELECT ls.attendance, COUNT(*) AS places FROM "
               "lesson_students ls JOIN lessons l "
               "ON l.id = ls.lesson_id WHERE "
               "substr(l.starts_at, 1, 10) BETWEEN ? AND ?")
        params = [start_d.isoformat(), end_d.isoformat()]
        if teacher_id:
            sql += " AND l.teacher_id = ?"
            params.append(require_positive_int(teacher_id, "teacher_id"))
        rows = self.store.query(sql + " GROUP BY ls.attendance", params)
        counts = {r["attendance"]: r["places"] for r in rows}
        attended = counts.get("present", 0) + counts.get("late", 0)
        marked = attended + counts.get("absent", 0)
        lesson_rows = self.store.query(
            "SELECT status, COUNT(*) AS n FROM lessons WHERE "
            "substr(starts_at, 1, 10) BETWEEN ? AND ?"
            + (" AND teacher_id = ?" if teacher_id else "")
            + " GROUP BY status", params)
        return {
            "start": start_d.isoformat(), "end": end_d.isoformat(),
            "attendance": counts,
            "attendance_rate_percent_x100": percent_x100(
                attended, marked),
            "no_show_rate_percent_x100": percent_x100(
                counts.get("absent", 0), marked),
            "lessons_by_status": {r["status"]: r["n"]
                                  for r in lesson_rows},
        }

    def arrears_aging(self, as_of=None):
        ref = parse_date(as_of) if as_of else date.today()
        buckets = {"current": 0, "1_30": 0, "31_60": 0, "61_90": 0,
                   "over_90": 0}
        counts = {key: 0 for key in buckets}
        for invoice in self.service.list_invoices(status="open",
                                                  as_of=ref):
            if invoice["balance_cents"] <= 0:
                continue
            age = (ref - parse_date(invoice["due_on"])).days
            if age <= 0:
                key = "current"
            elif age <= 30:
                key = "1_30"
            elif age <= 60:
                key = "31_60"
            elif age <= 90:
                key = "61_90"
            else:
                key = "over_90"
            buckets[key] += invoice["balance_cents"]
            counts[key] += 1
        return {"as_of": ref.isoformat(), "buckets_cents": buckets,
                "bucket_counts": counts,
                "total_cents": sum(buckets.values())}

    def inventory_report(self):
        products = self.service.list_products()
        rentals = self.service.list_rental_instruments()
        return {
            "products": products,
            "low_stock": [p for p in products
                          if p["active"]
                          and p["stock_qty"] <= p["low_stock_qty"]],
            "stock_value_cents": sum(
                p["stock_qty"] * p["cost_cents"] for p in products),
            "rental_instruments": rentals,
            "rental_by_status": {
                status: len([r for r in rentals
                             if r["status"] == status])
                for status in ("available", "rented", "maintenance",
                               "retired")},
        }
