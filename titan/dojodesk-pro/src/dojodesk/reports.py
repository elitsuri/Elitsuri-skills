"""Reports for DojoDesk Pro. All money in integer cents; rates are
returned with their denominators so small samples stay honest."""
from __future__ import annotations

from datetime import timedelta

from .domain import parse_date, parse_datetime, require_int
from .errors import ValidationError


class Reports:
    def __init__(self, service):
        self.svc = service

    def revenue(self, start_date, end_date):
        start = parse_date(start_date, "start_date")
        end = parse_date(end_date, "end_date")
        if end < start:
            raise ValidationError("end_date is before start_date")
        with self.svc.store.read() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM payments ORDER BY paid_on")]
            invoices = [dict(r) for r in conn.execute(
                "SELECT * FROM invoices")]
        in_window = [p for p in rows
                     if start <= parse_date(p["paid_on"]) <= end]
        by_method = {}
        for p in in_window:
            by_method[p["method"]] = by_method.get(p["method"], 0) \
                + p["amount_cents"]
        outstanding = sum(
            self.svc.get_invoice(i["id"])["balance_cents"]
            for i in invoices if i["status"] in ("open", "partial"))
        return {"start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "collected_cents": sum(p["amount_cents"]
                                       for p in in_window),
                "payments": len(in_window),
                "by_method_cents": by_method,
                # Outstanding is all-time (money still owed), unlike
                # the windowed collected_cents above.
                "outstanding_cents": outstanding,
                "outstanding_all_time_cents": outstanding,
                "outstanding_scope": "all_time"}

    def utilization(self, start_date, end_date):
        start = parse_date(start_date, "start_date")
        end = parse_date(end_date, "end_date")
        if end < start:
            raise ValidationError("end_date is before start_date")
        sessions = [s for s in self.svc.list_sessions(
            status="scheduled")
            if start <= parse_datetime(s["starts_at"]).date() <= end]
        capacity = sum(s["capacity"] for s in sessions)
        booked = sum(s["booked"] for s in sessions)
        by_area = {}
        for s in sessions:
            entry = by_area.setdefault(
                s["area_id"], {"sessions": 0, "capacity": 0,
                               "booked": 0})
            entry["sessions"] += 1
            entry["capacity"] += s["capacity"]
            entry["booked"] += s["booked"]
        for entry in by_area.values():
            entry["fill_rate"] = (entry["booked"] / entry["capacity"]
                                  if entry["capacity"] else None)
        return {"start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "sessions": len(sessions), "capacity": capacity,
                "booked": booked,
                "fill_rate": booked / capacity if capacity else None,
                "by_area_id": by_area}

    def attendance(self, start_date, end_date):
        start = parse_date(start_date, "start_date")
        end = parse_date(end_date, "end_date")
        if end < start:
            raise ValidationError("end_date is before start_date")
        sessions = {s["id"]: s for s in self.svc.list_sessions()}
        counts = {"checked_in": 0, "no_show": 0, "cancelled": 0,
                  "confirmed": 0}
        per_student = {}
        for b in self.svc.list_bookings():
            s = sessions.get(b["session_id"])
            if not s:
                continue
            day = parse_datetime(s["starts_at"]).date()
            if not (start <= day <= end):
                continue
            if b["status"] in counts:
                counts[b["status"]] += 1
            if b["status"] == "checked_in":
                per_student[b["student_id"]] = \
                    per_student.get(b["student_id"], 0) + 1
        decided = counts["checked_in"] + counts["no_show"]
        return {"start_date": start.isoformat(),
                "end_date": end.isoformat(), **counts,
                "show_rate": counts["checked_in"] / decided
                if decided else None,
                "show_rate_denominator": decided,
                "per_student_checked_in": per_student}

    def retention(self, on_date=""):
        on = parse_date(on_date, "on_date") if on_date \
            else self.svc.today()
        students = self.svc.list_students()
        memberships = self.svc.list_memberships()
        active_ids = {m["student_id"] for m in memberships
                      if m["status"] == "active"
                      and parse_date(m["starts_on"]) <= on
                      <= parse_date(m["expires_on"])}
        expired_ids = {m["student_id"] for m in memberships
                       if parse_date(m["expires_on"]) < on}
        lapsed = expired_ids - active_ids
        return {"on_date": on.isoformat(),
                "students_total": len(students),
                "students_active_status": sum(
                    1 for s in students if s["status"] == "active"),
                "with_current_membership": len(active_ids),
                "lapsed_without_renewal": len(lapsed),
                "retention_rate": (
                    len(active_ids) / (len(active_ids) + len(lapsed))
                    if (active_ids or lapsed) else None),
                "retention_denominator": len(active_ids) + len(lapsed)}

    def rank_distribution(self):
        dist = {}
        for s in self.svc.list_students(status="active"):
            key = f"{s['discipline']}:{s['rank']}"
            dist[key] = dist.get(key, 0) + 1
        return {"by_discipline_rank": dist,
                "active_students": sum(dist.values())}

    def expiring(self, within_days=30, on_date=""):
        require_int(within_days, "within_days", minimum=0, maximum=3650)
        on = parse_date(on_date, "on_date") if on_date \
            else self.svc.today()
        horizon = on + timedelta(days=within_days)
        waivers, medicals, memberships = [], [], []
        for s in self.svc.list_students(status="active"):
            for field, bucket in (("waiver_expires_on", waivers),
                                  ("medical_expires_on", medicals)):
                if s[field] and parse_date(s[field]) <= horizon:
                    bucket.append({"student_id": s["id"],
                                   "name": s["name"],
                                   "expires_on": s[field],
                                   "expired": parse_date(s[field]) < on})
        for m in self.svc.list_memberships(status="active"):
            if parse_date(m["expires_on"]) <= horizon:
                memberships.append(
                    {"membership_id": m["id"],
                     "student_id": m["student_id"],
                     "expires_on": m["expires_on"],
                     "expired": parse_date(m["expires_on"]) < on})
        return {"on_date": on.isoformat(), "within_days": within_days,
                "waivers": waivers, "medicals": medicals,
                "memberships": memberships}

    def grading(self):
        entries = self.svc.list_grading_entries()
        passed = sum(1 for e in entries if e["status"] == "passed")
        failed = sum(1 for e in entries if e["status"] == "failed")
        decided = passed + failed
        return {"registered": sum(1 for e in entries
                                  if e["status"] == "registered"),
                "passed": passed, "failed": failed,
                "pass_rate": passed / decided if decided else None,
                "pass_rate_denominator": decided,
                "certificates_issued": sum(
                    1 for e in entries if e["certificate_no"])}

    def summary(self, on_date=""):
        on = parse_date(on_date, "on_date") if on_date \
            else self.svc.today()
        month_start = on.replace(day=1)
        return {
            "on_date": on.isoformat(),
            "students_active": len(
                self.svc.list_students(status="active")),
            "instructors_active": len(
                self.svc.list_instructors(status="active")),
            "sessions_scheduled": len(
                self.svc.list_sessions(status="scheduled")),
            "revenue_month": self.revenue(month_start, on),
            "retention": self.retention(on),
            "expiring_30d": self.expiring(30, on),
            "low_stock": self.svc.list_products(low_stock=2),
            "open_loans": len(self.svc.list_loans(status="on_loan")),
            "incidents_total": len(self.svc.list_incidents()),
        }
