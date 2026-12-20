"""All MusicDesk Pro business rules.

One service object over one SQLite store. Every multi-row write runs
in a single BEGIN IMMEDIATE transaction and re-checks the state it
depends on (overlap, credits, stock, balances) inside that
transaction, so the CLI and the dashboard cannot double-book a
teacher, double-spend a credit, or oversell the last set of strings.

Credit model (documented in README): booking a lesson *reserves* one
credit from the student's enrollment. A teacher/school cancellation
or a timely student cancellation converts that reserved credit into
a make-up credit (never both a refund and a make-up). A late student
cancellation keeps the credit consumed and may add a fee invoice.
Attendance present/late/absent keeps the credit consumed; excused
attendance converts it to a make-up credit.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, time, timedelta

from .domain import (ATTENDANCE_STATUSES, DEFAULT_SETTINGS,
                     ENROLLMENT_STATUSES, INSTRUMENT_STATUSES,
                     INVOICE_KINDS, INVOICE_STATUSES, LESSON_KINDS,
                     LESSON_STATUSES, LEVELS, MAKEUP_STATUSES,
                     PAYMENT_METHODS, PLAN_KINDS, RENTAL_STATUSES,
                     STUDENT_STATUSES, cancellation_outcome, iso_date,
                     iso_dt, minutes_between, normalize_instrument,
                     normalize_instruments, optional_text, overlaps,
                     parse_date, parse_datetime, parse_time,
                     payroll_cents, rental_late_days, require_choice,
                     require_int, require_lesson_datetime,
                     require_nonnegative_int, require_positive_int,
                     require_text, validate_email, weekday_index,
                     within_working_hours)
from .errors import ConflictError, MusicError, NotFoundError, ValidationError

ACTIVE_LESSON_STATUSES = ("scheduled", "completed")


def _bool_int(value, field):
    if isinstance(value, bool):
        return 1 if value else 0
    if value in (0, 1):
        return int(value)
    raise ValidationError(f"{field} must be true or false.")


class MusicService:
    def __init__(self, store):
        self.store = store

    # ------------------------------------------------------------ helpers
    def _get(self, table, row_id, label):
        require_positive_int(row_id, f"{label}_id")
        row = self.store.query_one(
            f"SELECT * FROM {table} WHERE id = ?", (row_id,))
        if row is None:
            raise NotFoundError(f"{label} {row_id} does not exist.")
        return row

    def _get_conn(self, conn, table, row_id, label):
        row = conn.execute(
            f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"{label} {row_id} does not exist.")
        return dict(row)

    @staticmethod
    def _insert(conn, table, values):
        cols = list(values)
        cur = conn.execute(
            f"INSERT INTO {table} ({','.join(cols)}) "
            f"VALUES ({','.join('?' * len(cols))})",
            [values[c] for c in cols])
        return cur.lastrowid

    # ------------------------------------------------------------ settings
    def get_settings(self):
        settings = dict(DEFAULT_SETTINGS)
        for row in self.store.query("SELECT * FROM settings"):
            settings[row["key"]] = row["value"]
        return settings

    def set_setting(self, key, value):
        key = require_text(key, "key", 60).lower()
        if key not in DEFAULT_SETTINGS:
            raise ValidationError(
                f"Unknown setting {key!r}. Known: "
                f"{', '.join(sorted(DEFAULT_SETTINGS))}")
        value = "" if value is None else str(value).strip()
        if key in ("open_time", "close_time"):
            value = parse_time(value, key).strftime("%H:%M")
            merged = self.get_settings()
            merged[key] = value
            if parse_time(merged["close_time"]) <= \
                    parse_time(merged["open_time"]):
                raise ValidationError(
                    "close_time must be after open_time.")
        elif key in ("free_cancel_hours", "late_cancel_fee_cents",
                     "makeup_expiry_days",
                     "rental_late_fee_cents_per_day"):
            try:
                number = int(value)
            except ValueError:
                raise ValidationError(f"{key} must be an integer.")
            if number < 0:
                raise ValidationError(f"{key} must not be negative.")
            value = str(number)
        elif key == "late_cancel_consumes_credit":
            if value.lower() in ("1", "true", "yes"):
                value = "1"
            elif value.lower() in ("0", "false", "no"):
                value = "0"
            else:
                raise ValidationError(
                    "late_cancel_consumes_credit must be 0 or 1.")
        else:
            value = optional_text(value, key, 120)
        self.store.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value))
        return self.get_settings()

    def _setting_int(self, settings, key):
        try:
            return int(settings.get(key, DEFAULT_SETTINGS[key]))
        except (TypeError, ValueError):
            return int(DEFAULT_SETTINGS[key])

    # ------------------------------------------------------------ students
    def add_student(self, name, instrument="piano", level="beginner",
                    status="active", guardian_name="",
                    guardian_phone="", guardian_email="", phone="",
                    email="", birthdate=None, started_on=None,
                    notes=""):
        name = require_text(name, "name", 160)
        instrument = normalize_instrument(instrument)
        level = require_choice(level, LEVELS, "level")
        status = require_choice(status, STUDENT_STATUSES, "status")
        guardian_phone = optional_text(guardian_phone, "guardian_phone", 40)
        birth = iso_date(birthdate) if birthdate else None
        if birth and parse_date(birth) > date.today():
            raise ValidationError("birthdate is in the future.")
        values = {
            "name": name, "instrument": instrument, "level": level,
            "status": status,
            "guardian_name": optional_text(guardian_name, "guardian_name", 160),
            "guardian_phone": guardian_phone,
            "guardian_email": validate_email(guardian_email, "guardian_email"),
            "phone": optional_text(phone, "phone", 40),
            "email": validate_email(email),
            "birthdate": birth,
            "started_on": iso_date(started_on) if started_on else None,
            "notes": optional_text(notes, "notes"),
        }
        with self.store.transaction() as conn:
            if guardian_phone:
                dup = conn.execute(
                    "SELECT id FROM students WHERE lower(name) = lower(?) "
                    "AND guardian_phone = ? AND instrument = ?",
                    (name, guardian_phone, instrument)).fetchone()
                if dup:
                    raise ConflictError(
                        f"A student named {name} with that guardian "
                        f"phone already studies {instrument} "
                        f"(id {dup[0]}).")
            student_id = self._insert(conn, "students", values)
        return self.get_student(student_id)

    def get_student(self, student_id):
        return self._get("students", student_id, "student")

    def list_students(self, status=None, instrument=None, search=""):
        sql = "SELECT * FROM students WHERE 1 = 1"
        params = []
        if status:
            sql += " AND status = ?"
            params.append(require_choice(status, STUDENT_STATUSES, "status"))
        if instrument:
            sql += " AND instrument = ?"
            params.append(normalize_instrument(instrument))
        if search:
            sql += (" AND (lower(name) LIKE ? ESCAPE '\\' OR "
                    "lower(guardian_name) LIKE ? ESCAPE '\\' OR "
                    "guardian_phone LIKE ? ESCAPE '\\')")
            raw = str(search).strip()
            esc = raw.replace("\\", "\\\\").replace(
                "%", "\\%").replace("_", "\\_")
            like = f"%{esc.lower()}%"
            params += [like, like, f"%{esc}%"]
        return self.store.query(sql + " ORDER BY name, id", params)

    def update_student(self, student_id, **fields):
        student = self.get_student(student_id)
        allowed = {"name", "guardian_name", "guardian_phone",
                   "guardian_email", "phone", "email", "instrument",
                   "level", "status", "birthdate", "started_on", "notes"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown student fields: {sorted(unknown)}")
        updates = {}
        for key, value in fields.items():
            if key == "name":
                updates[key] = require_text(value, "name", 160)
            elif key == "instrument":
                updates[key] = normalize_instrument(value)
            elif key == "level":
                updates[key] = require_choice(value, LEVELS, "level")
            elif key == "status":
                updates[key] = require_choice(
                    value, STUDENT_STATUSES, "status")
            elif key in ("guardian_email", "email"):
                updates[key] = validate_email(value, key)
            elif key in ("birthdate", "started_on"):
                updates[key] = iso_date(value) if value else None
            elif key in ("guardian_name",):
                updates[key] = optional_text(value, key, 160)
            elif key in ("guardian_phone", "phone"):
                updates[key] = optional_text(value, key, 40)
            else:
                updates[key] = optional_text(value, key)
        if updates.get("birthdate") and \
                parse_date(updates["birthdate"]) > date.today():
            raise ValidationError("birthdate is in the future.")
        if updates:
            merged = {**student, **updates}
            with self.store.transaction() as conn:
                if merged["guardian_phone"]:
                    dup = conn.execute(
                        "SELECT id FROM students WHERE id <> ? AND "
                        "lower(name) = lower(?) AND "
                        "guardian_phone = ? AND instrument = ?",
                        (student["id"], merged["name"],
                         merged["guardian_phone"],
                         merged["instrument"])).fetchone()
                    if dup:
                        raise ConflictError(
                            "Another student with that name, guardian "
                            f"phone and instrument exists (id {dup[0]}).")
                assignments = ", ".join(f"{k} = ?" for k in updates)
                conn.execute(
                    f"UPDATE students SET {assignments} WHERE id = ?",
                    [*updates.values(), student["id"]])
        return self.get_student(student_id)

    def set_student_status(self, student_id, status):
        return self.update_student(student_id, status=status)

    # ------------------------------------------------------------ teachers
    def add_teacher(self, name, instruments=None, hourly_rate_cents=0,
                    phone="", email="", bio="", notes="", active=True):
        name = require_text(name, "name", 160)
        if not normalize_instruments(instruments):
            raise ValidationError(
                "A teacher must list at least one instrument they "
                "teach; a teacher with no instruments cannot be "
                "booked for anything.")
        rate = require_nonnegative_int(
            hourly_rate_cents, "hourly_rate_cents")
        phone = optional_text(phone, "phone", 40)
        email = validate_email(email)
        values = {
            "name": name,
            "instruments": ",".join(normalize_instruments(instruments)),
            "hourly_rate_cents": rate, "phone": phone, "email": email,
            "bio": optional_text(bio, "bio"),
            "notes": optional_text(notes, "notes"),
            "active": _bool_int(active, "active"),
        }
        with self.store.transaction() as conn:
            if phone or email:
                dup = conn.execute(
                    "SELECT id FROM teachers WHERE lower(name) = lower(?) "
                    "AND ((? <> '' AND phone = ?) OR "
                    "(? <> '' AND lower(email) = lower(?)))",
                    (name, phone, phone, email, email)).fetchone()
                if dup:
                    raise ConflictError(
                        f"A teacher named {name} with that contact "
                        f"already exists (id {dup[0]}).")
            teacher_id = self._insert(conn, "teachers", values)
        return self.get_teacher(teacher_id)

    def get_teacher(self, teacher_id):
        teacher = self._get("teachers", teacher_id, "teacher")
        teacher["instruments_list"] = normalize_instruments(
            teacher["instruments"])
        return teacher

    def list_teachers(self, active_only=False, instrument=None):
        rows = self.store.query(
            "SELECT * FROM teachers"
            + (" WHERE active = 1" if active_only else "")
            + " ORDER BY name, id")
        result = []
        for row in rows:
            row["instruments_list"] = normalize_instruments(
                row["instruments"])
            if instrument and normalize_instrument(instrument) not in \
                    row["instruments_list"]:
                continue
            result.append(row)
        return result

    def update_teacher(self, teacher_id, **fields):
        teacher = self.get_teacher(teacher_id)
        allowed = {"name", "phone", "email", "instruments",
                   "hourly_rate_cents", "bio", "notes", "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown teacher fields: {sorted(unknown)}")
        updates = {}
        for key, value in fields.items():
            if key == "name":
                updates[key] = require_text(value, "name", 160)
            elif key == "instruments":
                cleaned = normalize_instruments(value)
                if not cleaned:
                    raise ValidationError(
                        "A teacher must list at least one instrument "
                        "they teach.")
                updates[key] = ",".join(cleaned)
            elif key == "hourly_rate_cents":
                updates[key] = require_nonnegative_int(value, key)
            elif key == "email":
                updates[key] = validate_email(value)
            elif key == "active":
                updates[key] = _bool_int(value, "active")
            elif key == "phone":
                updates[key] = optional_text(value, key, 40)
            else:
                updates[key] = optional_text(value, key)
        if updates:
            assignments = ", ".join(f"{k} = ?" for k in updates)
            self.store.execute(
                f"UPDATE teachers SET {assignments} WHERE id = ?",
                [*updates.values(), teacher["id"]])
        return self.get_teacher(teacher_id)

    # --------------------------------------------------------------- rooms
    def add_room(self, name, capacity=1, has_piano=False,
                 has_drums=False, features="", notes="", active=True):
        name = require_text(name, "name", 120)
        capacity = require_positive_int(capacity, "capacity")
        values = {
            "name": name, "capacity": capacity,
            "has_piano": _bool_int(has_piano, "has_piano"),
            "has_drums": _bool_int(has_drums, "has_drums"),
            "features": optional_text(features, "features", 500),
            "notes": optional_text(notes, "notes"),
            "active": _bool_int(active, "active"),
        }
        try:
            room_id = self.store.execute(
                "INSERT INTO rooms (name, capacity, has_piano, "
                "has_drums, features, notes, active) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                tuple(values.values()))
        except sqlite3.IntegrityError:
            raise ConflictError(f"A room named {name} already exists.")
        return self.get_room(room_id)

    def get_room(self, room_id):
        return self._get("rooms", room_id, "room")

    def list_rooms(self, active_only=False):
        return self.store.query(
            "SELECT * FROM rooms"
            + (" WHERE active = 1" if active_only else "")
            + " ORDER BY name, id")

    def update_room(self, room_id, **fields):
        room = self.get_room(room_id)
        allowed = {"name", "capacity", "has_piano", "has_drums",
                   "features", "notes", "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(f"Unknown room fields: {sorted(unknown)}")
        updates = {}
        for key, value in fields.items():
            if key == "name":
                updates[key] = require_text(value, "name", 120)
            elif key == "capacity":
                updates[key] = require_positive_int(value, "capacity")
            elif key in ("has_piano", "has_drums", "active"):
                updates[key] = _bool_int(value, key)
            else:
                updates[key] = optional_text(value, key)
        if updates:
            assignments = ", ".join(f"{k} = ?" for k in updates)
            try:
                self.store.execute(
                    f"UPDATE rooms SET {assignments} WHERE id = ?",
                    [*updates.values(), room["id"]])
            except sqlite3.IntegrityError:
                raise ConflictError("A room with that name already exists.")
        return self.get_room(room_id)

    # --------------------------------------------------------------- plans
    def add_plan(self, name, kind="pack", lessons_included=4,
                 price_cents=0, validity_days=90, instrument="",
                 lesson_minutes=45, description="", active=True):
        name = require_text(name, "name", 160)
        kind = require_choice(kind, PLAN_KINDS, "kind")
        lessons_included = require_positive_int(
            lessons_included, "lessons_included")
        price_cents = require_nonnegative_int(price_cents, "price_cents")
        validity_days = require_positive_int(validity_days, "validity_days")
        lesson_minutes = require_positive_int(
            lesson_minutes, "lesson_minutes")
        if lesson_minutes > 480:
            raise ValidationError("lesson_minutes must be at most 480.")
        instrument = (normalize_instrument(instrument)
                      if str(instrument or "").strip() else "")
        values = (name, kind, instrument, lessons_included,
                  lesson_minutes, price_cents, validity_days,
                  optional_text(description, "description"),
                  _bool_int(active, "active"))
        try:
            plan_id = self.store.execute(
                "INSERT INTO plans (name, kind, instrument, "
                "lessons_included, lesson_minutes, price_cents, "
                "validity_days, description, active) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", values)
        except sqlite3.IntegrityError:
            raise ConflictError(f"A plan named {name} already exists.")
        return self.get_plan(plan_id)

    def get_plan(self, plan_id):
        return self._get("plans", plan_id, "plan")

    def list_plans(self, active_only=False):
        return self.store.query(
            "SELECT * FROM plans"
            + (" WHERE active = 1" if active_only else "")
            + " ORDER BY kind, name, id")

    def update_plan(self, plan_id, **fields):
        plan = self.get_plan(plan_id)
        allowed = {"name", "kind", "instrument", "lessons_included",
                   "lesson_minutes", "price_cents", "validity_days",
                   "description", "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(f"Unknown plan fields: {sorted(unknown)}")
        updates = {}
        for key, value in fields.items():
            if key == "name":
                updates[key] = require_text(value, "name", 160)
            elif key == "kind":
                updates[key] = require_choice(value, PLAN_KINDS, "kind")
            elif key == "instrument":
                updates[key] = (normalize_instrument(value)
                                if str(value or "").strip() else "")
            elif key in ("lessons_included", "lesson_minutes",
                         "validity_days"):
                updates[key] = require_positive_int(value, key)
                if key == "lesson_minutes" and updates[key] > 480:
                    raise ValidationError(
                        "lesson_minutes must be at most 480.")
            elif key == "price_cents":
                updates[key] = require_nonnegative_int(value, key)
            elif key == "active":
                updates[key] = _bool_int(value, "active")
            else:
                updates[key] = optional_text(value, key)
        if updates:
            assignments = ", ".join(f"{k} = ?" for k in updates)
            try:
                self.store.execute(
                    f"UPDATE plans SET {assignments} WHERE id = ?",
                    [*updates.values(), plan["id"]])
            except sqlite3.IntegrityError:
                raise ConflictError("A plan with that name already exists.")
        return self.get_plan(plan_id)

    # ---------------------------------------------------------- enrollments
    def enroll(self, student_id, plan_id, starts_on=None, due_on=None,
               price_cents=None, credits=None, notes=""):
        """Create an enrollment and its tuition invoice.

        Credits default to the plan's lessons_included and price to
        the plan price; both can be overridden for a negotiated deal,
        never below zero. Expiry is starts_on + validity_days - 1.
        """
        with self.store.transaction() as conn:
            student = self._get_conn(conn, "students", student_id,
                                     "student")
            plan = self._get_conn(conn, "plans", plan_id, "plan")
            if student["status"] != "active":
                raise ConflictError(
                    f"A {student['status']} student cannot enroll; "
                    "reactivate the student first.")
            if not plan["active"]:
                raise ConflictError("That plan is inactive.")
            if plan["instrument"] and \
                    plan["instrument"] != student["instrument"]:
                raise ValidationError(
                    f"Plan is for {plan['instrument']} but the student "
                    f"studies {student['instrument']}.")
            start = parse_date(starts_on) if starts_on else date.today()
            expires = start + timedelta(days=plan["validity_days"] - 1)
            total_credits = (plan["lessons_included"] if credits is None
                             else require_positive_int(credits, "credits"))
            price = (plan["price_cents"] if price_cents is None
                     else require_nonnegative_int(price_cents,
                                                  "price_cents"))
            due = parse_date(due_on) if due_on else start
            enrollment_id = self._insert(conn, "enrollments", {
                "student_id": student_id, "plan_id": plan_id,
                "starts_on": start.isoformat(),
                "expires_on": expires.isoformat(),
                "credits_total": total_credits,
                "credits_remaining": total_credits,
                "price_cents": price, "due_on": due.isoformat(),
                "status": "active",
                "notes": optional_text(notes, "notes"),
            })
            invoice_id = self._insert(conn, "invoices", {
                "student_id": student_id,
                "enrollment_id": enrollment_id, "kind": "tuition",
                "status": "open" if price > 0 else "paid",
                "issued_on": start.isoformat(),
                "due_on": due.isoformat(), "total_cents": price,
                "paid_cents": 0,
                "description": f"{plan['name']} for {student['name']}",
            })
            conn.execute(
                "UPDATE enrollments SET invoice_id = ? WHERE id = ?",
                (invoice_id, enrollment_id))
            conn.execute(
                "INSERT INTO credit_ledger (enrollment_id, student_id, "
                "delta, balance_after, reason) VALUES (?, ?, ?, ?, ?)",
                (enrollment_id, student_id, total_credits,
                 total_credits, "enrollment created"))
        return self.get_enrollment(enrollment_id)

    def get_enrollment(self, enrollment_id):
        row = self._get("enrollments", enrollment_id, "enrollment")
        invoice = None
        if row["invoice_id"]:
            invoice = self.store.query_one(
                "SELECT * FROM invoices WHERE id = ?",
                (row["invoice_id"],))
        row["paid_cents"] = invoice["paid_cents"] if invoice else 0
        row["balance_cents"] = (invoice["total_cents"] - invoice["paid_cents"]
                                if invoice else 0)
        return row

    def list_enrollments(self, student_id=None, status=None,
                         active_only=False):
        sql = ("SELECT e.*, s.name AS student_name, p.name AS plan_name, "
               "p.kind AS plan_kind, p.instrument AS plan_instrument "
               "FROM enrollments e JOIN students s ON s.id = e.student_id "
               "JOIN plans p ON p.id = e.plan_id WHERE 1 = 1")
        params = []
        if student_id:
            sql += " AND e.student_id = ?"
            params.append(require_positive_int(student_id, "student_id"))
        if status:
            sql += " AND e.status = ?"
            params.append(require_choice(
                status, ENROLLMENT_STATUSES, "status"))
        if active_only:
            sql += " AND e.status = 'active'"
        rows = self.store.query(sql + " ORDER BY e.expires_on, e.id",
                                params)
        for row in rows:
            invoice = self.store.query_one(
                "SELECT paid_cents, total_cents FROM invoices "
                "WHERE id = ?", (row["invoice_id"],)) \
                if row["invoice_id"] else None
            row["paid_cents"] = invoice["paid_cents"] if invoice else 0
            row["balance_cents"] = (
                invoice["total_cents"] - invoice["paid_cents"]
                if invoice else 0)
        return rows

    # Explicit enrollment lifecycle. "cancelled" is only reachable
    # through cancel_enrollment (which forfeits credits, writes off
    # the invoice and voids make-up credits); "expired" only through
    # expire_enrollments or from active/paused past the expiry date;
    # an expired enrollment can only come back by cancelling it or
    # by a new enrollment, never by flipping the status back.
    _ENROLLMENT_TRANSITIONS = {
        "active": ("active", "paused", "completed"),
        "paused": ("paused", "active", "completed"),
        "expired": ("expired",),
        "cancelled": ("cancelled",),
        "completed": ("completed",),
    }

    def set_enrollment_status(self, enrollment_id, status):
        status = require_choice(status, ENROLLMENT_STATUSES, "status")
        enrollment = self.get_enrollment(enrollment_id)
        current = enrollment["status"]
        if status == "cancelled" and current != "cancelled":
            raise ConflictError(
                "Use cancel_enrollment to cancel an enrollment; it "
                "forfeits remaining credits, writes off the unpaid "
                "invoice balance and voids outstanding make-up "
                "credits.")
        if status == "expired" and current != "expired":
            raise ConflictError(
                "Use expire_enrollments to expire enrollments past "
                "their expiry date.")
        if status not in self._ENROLLMENT_TRANSITIONS[current]:
            raise ConflictError(
                f"A {current} enrollment cannot become {status}.")
        if status == "active" and current == "paused" and \
                enrollment["expires_on"] < date.today().isoformat():
            raise ConflictError(
                "Enrollment expiry "
                f"{enrollment['expires_on']} has passed; it cannot "
                "be resumed as active.")
        self.store.execute(
            "UPDATE enrollments SET status = ? WHERE id = ?",
            (status, enrollment_id))
        return self.get_enrollment(enrollment_id)

    def cancel_enrollment(self, enrollment_id, reason=""):
        """Cancel an enrollment with no future scheduled lessons.

        Remaining credits are forfeited (ledger entry), the unpaid
        part of the tuition invoice is written off by reducing the
        invoice total to what was actually paid, and any available
        make-up credits issued from this enrollment are voided so
        they cannot be booked after cancellation.
        """
        with self.store.transaction() as conn:
            enrollment = self._get_conn(
                conn, "enrollments", enrollment_id, "enrollment")
            if enrollment["status"] == "cancelled":
                raise ConflictError("Enrollment is already cancelled.")
            if enrollment["status"] == "completed":
                raise ConflictError(
                    "A completed enrollment cannot be cancelled.")
            # Any non-cancelled place on a scheduled lesson blocks,
            # whatever attendance was pre-marked on it.
            future = conn.execute(
                "SELECT COUNT(*) FROM lesson_students ls "
                "JOIN lessons l ON l.id = ls.lesson_id "
                "WHERE ls.enrollment_id = ? AND l.status = 'scheduled' "
                "AND ls.attendance <> 'cancelled'",
                (enrollment_id,)).fetchone()[0]
            # Places funded by a make-up credit issued from this
            # enrollment also block: cancelling would void the
            # credit under a booked lesson.
            future += conn.execute(
                "SELECT COUNT(*) FROM lesson_students ls "
                "JOIN lessons l ON l.id = ls.lesson_id "
                "JOIN makeup_credits m ON m.id = ls.makeup_credit_id "
                "WHERE m.enrollment_id = ? "
                "AND l.status = 'scheduled' "
                "AND ls.attendance <> 'cancelled'",
                (enrollment_id,)).fetchone()[0]
            if future:
                raise ConflictError(
                    f"Enrollment has {future} scheduled lesson(s); "
                    "cancel those first.")
            remaining = enrollment["credits_remaining"]
            conn.execute(
                "UPDATE enrollments SET status = 'cancelled', "
                "credits_remaining = 0 WHERE id = ?", (enrollment_id,))
            if remaining:
                conn.execute(
                    "INSERT INTO credit_ledger (enrollment_id, "
                    "student_id, delta, balance_after, reason) "
                    "VALUES (?, ?, ?, 0, ?)",
                    (enrollment_id, enrollment["student_id"],
                     -remaining,
                     optional_text(reason, "reason") or
                     "enrollment cancelled"))
            voided = conn.execute(
                "UPDATE makeup_credits SET status = 'void' "
                "WHERE enrollment_id = ? AND status = 'available'",
                (enrollment_id,)).rowcount
            if enrollment["invoice_id"]:
                conn.execute(
                    "UPDATE invoices SET total_cents = paid_cents, "
                    "status = 'paid' WHERE id = ? AND status = 'open'",
                    (enrollment["invoice_id"],))
        result = self.get_enrollment(enrollment_id)
        result["makeup_credits_voided"] = voided
        return result

    def adjust_credits(self, enrollment_id, delta, reason):
        """Manual credit adjustment with a mandatory reason."""
        delta = require_int(delta, "delta")
        if delta == 0:
            raise ValidationError("delta must not be zero.")
        reason = require_text(reason, "reason", 300)
        with self.store.transaction() as conn:
            enrollment = self._get_conn(
                conn, "enrollments", enrollment_id, "enrollment")
            if enrollment["status"] in ("cancelled", "completed",
                                        "expired"):
                raise ConflictError(
                    f"Credits cannot be adjusted on a "
                    f"{enrollment['status']} enrollment.")
            new_balance = enrollment["credits_remaining"] + delta
            if new_balance < 0:
                raise ConflictError(
                    "Credits cannot go negative "
                    f"({enrollment['credits_remaining']} remaining).")
            conn.execute(
                "UPDATE enrollments SET credits_remaining = ? "
                "WHERE id = ?", (new_balance, enrollment_id))
            conn.execute(
                "INSERT INTO credit_ledger (enrollment_id, student_id, "
                "delta, balance_after, reason) VALUES (?, ?, ?, ?, ?)",
                (enrollment_id, enrollment["student_id"], delta,
                 new_balance, reason))
        return self.get_enrollment(enrollment_id)

    def credit_ledger(self, enrollment_id=None, student_id=None):
        sql = "SELECT * FROM credit_ledger WHERE 1 = 1"
        params = []
        if enrollment_id:
            sql += " AND enrollment_id = ?"
            params.append(require_positive_int(
                enrollment_id, "enrollment_id"))
        if student_id:
            sql += " AND student_id = ?"
            params.append(require_positive_int(student_id, "student_id"))
        return self.store.query(sql + " ORDER BY id", params)

    def expire_enrollments(self, as_of=None):
        """Mark active enrollments past expiry as expired. Returns ids."""
        ref = parse_date(as_of) if as_of else date.today()
        with self.store.transaction() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT id FROM enrollments WHERE status IN "
                "('active', 'paused') AND expires_on < ?",
                (ref.isoformat(),))]
            for row in rows:
                conn.execute(
                    "UPDATE enrollments SET status = 'expired' "
                    "WHERE id = ?", (row["id"],))
        return [row["id"] for row in rows]

    def expiring_enrollments(self, within_days=14, as_of=None):
        within_days = require_nonnegative_int(within_days, "within_days")
        ref = parse_date(as_of) if as_of else date.today()
        horizon = ref + timedelta(days=within_days)
        return [e for e in self.list_enrollments(active_only=True)
                if ref.isoformat() <= e["expires_on"]
                <= horizon.isoformat()]


    # -------------------------------------------------------------- lessons
    def _check_teacher_instrument(self, teacher, instrument):
        taught = normalize_instruments(teacher["instruments"])
        if instrument not in taught:
            raise ValidationError(
                f"Teacher {teacher['name']} does not teach "
                f"{instrument} (teaches: {', '.join(taught)}).")

    def _conflicts(self, conn, teacher_id, room_id, student_ids,
                   starts_at, ends_at, exclude_lesson_id=None):
        """Return a list of human-readable conflict strings."""
        problems = []
        exclude = " AND l.id <> ?" if exclude_lesson_id else ""
        extra = [exclude_lesson_id] if exclude_lesson_id else []
        rows = conn.execute(
            "SELECT l.id, l.starts_at, l.ends_at, t.name AS teacher_name "
            "FROM lessons l JOIN teachers t ON t.id = l.teacher_id "
            "WHERE l.teacher_id = ? AND l.status IN "
            "('scheduled', 'completed') AND l.starts_at < ? "
            "AND ? < l.ends_at" + exclude,
            [teacher_id, ends_at, starts_at, *extra]).fetchall()
        for row in rows:
            problems.append(
                f"Teacher {row['teacher_name']} already has lesson "
                f"{row['id']} {row['starts_at']} to {row['ends_at']}.")
        if room_id:
            rows = conn.execute(
                "SELECT l.id, l.starts_at, l.ends_at, r.name AS room_name "
                "FROM lessons l JOIN rooms r ON r.id = l.room_id "
                "WHERE l.room_id = ? AND l.status IN "
                "('scheduled', 'completed') AND l.starts_at < ? "
                "AND ? < l.ends_at"
                + (" AND l.id <> ?" if exclude_lesson_id else ""),
                [room_id, ends_at, starts_at, *extra]).fetchall()
            for row in rows:
                problems.append(
                    f"Room {row['room_name']} already has lesson "
                    f"{row['id']} {row['starts_at']} to {row['ends_at']}.")
        for student_id in student_ids:
            rows = conn.execute(
                "SELECT l.id, l.starts_at, l.ends_at, s.name AS sname "
                "FROM lesson_students ls "
                "JOIN lessons l ON l.id = ls.lesson_id "
                "JOIN students s ON s.id = ls.student_id "
                "WHERE ls.student_id = ? AND ls.attendance <> 'cancelled' "
                "AND l.status IN ('scheduled', 'completed') "
                "AND l.starts_at < ? AND ? < l.ends_at"
                + (" AND l.id <> ?" if exclude_lesson_id else ""),
                [student_id, ends_at, starts_at, *extra]).fetchall()
            for row in rows:
                problems.append(
                    f"Student {row['sname']} already has lesson "
                    f"{row['id']} {row['starts_at']} to {row['ends_at']}.")
        return problems

    @staticmethod
    def _normalize_participants(student_ids, enrollments,
                                makeup_credit_ids):
        """Return list of dicts {student_id, enrollment_id,
        makeup_credit_id}. ``enrollments`` may be a dict
        student_id -> enrollment_id or a parallel list."""
        if isinstance(student_ids, (int,)):
            student_ids = [student_ids]
        ids = [require_positive_int(s, "student_id")
               for s in (student_ids or [])]
        if len(set(ids)) != len(ids):
            raise ValidationError("A student appears twice in the lesson.")
        enrollment_map = {}
        if isinstance(enrollments, dict):
            enrollment_map = {int(k): v for k, v in enrollments.items()}
        elif enrollments:
            enrollment_map = dict(zip(ids, enrollments))
        makeup_map = {}
        if isinstance(makeup_credit_ids, dict):
            makeup_map = {int(k): v for k, v in makeup_credit_ids.items()}
        elif makeup_credit_ids:
            makeup_map = dict(zip(ids, makeup_credit_ids))
        participants = []
        for sid in ids:
            enrollment_id = enrollment_map.get(sid)
            makeup_credit_id = makeup_map.get(sid)
            if enrollment_id and makeup_credit_id:
                raise ValidationError(
                    f"Student {sid} has both an enrollment and a "
                    "make-up credit; a lesson place is funded by "
                    "exactly one source.")
            participants.append({
                "student_id": sid, "enrollment_id": enrollment_id,
                "makeup_credit_id": makeup_credit_id})
        return participants

    def create_lesson(self, teacher_id, starts_at, ends_at=None,
                      duration_minutes=None, student_ids=None,
                      enrollments=None, makeup_credit_ids=None,
                      room_id=None, instrument=None, kind="private",
                      capacity=None, title="", notes="",
                      practice_assignment="", recurring_slot_id=None,
                      allow_outside_hours=False):
        kind = require_choice(kind, LESSON_KINDS, "kind")
        start = require_lesson_datetime(starts_at, "starts_at")
        if ends_at is not None and duration_minutes is not None:
            raise ValidationError(
                "Give either ends_at or duration_minutes, not both.")
        if ends_at is not None:
            end = require_lesson_datetime(ends_at, "ends_at")
        else:
            minutes = 45 if duration_minutes is None else \
                require_positive_int(duration_minutes, "duration_minutes")
            end = start + timedelta(minutes=minutes)
        if end <= start:
            raise ValidationError("Lesson end must be after its start.")
        duration = minutes_between(start, end)
        if duration < 10 or duration > 480:
            raise ValidationError(
                "Lesson duration must be between 10 and 480 minutes.")
        participants = self._normalize_participants(
            student_ids, enrollments, makeup_credit_ids)
        if kind in ("private", "makeup", "trial") and \
                len(participants) > 1:
            raise ValidationError(
                f"A {kind} lesson has exactly one student; "
                "use kind='group' for several.")
        if capacity is None:
            capacity = max(1, len(participants))
        capacity = require_positive_int(capacity, "capacity")
        if kind in ("private", "makeup", "trial") and capacity != 1:
            raise ValidationError(
                f"A {kind} lesson has capacity 1; use kind='group' "
                "for a larger capacity.")
        if len(participants) > capacity:
            raise ValidationError(
                f"{len(participants)} students exceed lesson "
                f"capacity {capacity}.")
        settings = self.get_settings()
        if not allow_outside_hours and not within_working_hours(
                start, end, settings["open_time"],
                settings["close_time"]):
            raise ValidationError(
                f"Lesson {start.isoformat()} to {end.isoformat()} is "
                f"outside working hours "
                f"{settings['open_time']}-{settings['close_time']} "
                "(pass allow_outside_hours to override).")
        starts_iso, ends_iso = iso_dt(start), iso_dt(end)
        with self.store.transaction() as conn:
            teacher = self._get_conn(conn, "teachers", teacher_id,
                                     "teacher")
            if not teacher["active"]:
                raise ConflictError(
                    f"Teacher {teacher['name']} is inactive and "
                    "cannot be scheduled.")
            room = None
            if room_id:
                room = self._get_conn(conn, "rooms", room_id, "room")
                if not room["active"]:
                    raise ConflictError(
                        f"Room {room['name']} is inactive.")
                if capacity > room["capacity"]:
                    raise ValidationError(
                        f"Room {room['name']} holds {room['capacity']} "
                        f"but lesson capacity is {capacity}.")
            lesson_instrument = None
            students = {}
            for part in participants:
                student = self._get_conn(
                    conn, "students", part["student_id"], "student")
                students[part["student_id"]] = student
                if student["status"] != "active":
                    raise ConflictError(
                        f"Student {student['name']} is "
                        f"{student['status']} and cannot be scheduled.")
                if lesson_instrument is None:
                    lesson_instrument = student["instrument"]
            if instrument:
                lesson_instrument = normalize_instrument(instrument)
            if not lesson_instrument:
                taught = normalize_instruments(teacher["instruments"])
                lesson_instrument = taught[0] if taught else "piano"
            self._check_teacher_instrument(teacher, lesson_instrument)
            if room and lesson_instrument == "piano" and \
                    not room["has_piano"] and kind != "trial":
                # A piano lesson in a room without a piano is a real
                # scheduling mistake worth blocking by default.
                raise ConflictError(
                    f"Room {room['name']} has no piano.")
            if room and lesson_instrument == "drums" and \
                    not room["has_drums"]:
                raise ConflictError(
                    f"Room {room['name']} has no drums.")
            problems = self._conflicts(
                conn, teacher_id, room_id,
                [p["student_id"] for p in participants],
                starts_iso, ends_iso)
            if problems:
                raise ConflictError(" ".join(problems))
            # Validate credits before writing anything.
            for part in participants:
                self._validate_credit_source(conn, part, start.date(),
                                             lesson_instrument, kind)
            lesson_id = self._insert(conn, "lessons", {
                "teacher_id": teacher_id, "room_id": room_id,
                "recurring_slot_id": recurring_slot_id,
                "instrument": lesson_instrument, "kind": kind,
                "title": optional_text(title, "title", 200),
                "starts_at": starts_iso, "ends_at": ends_iso,
                "capacity": capacity, "status": "scheduled",
                "notes": optional_text(notes, "notes"),
                "practice_assignment": optional_text(
                    practice_assignment, "practice_assignment"),
            })
            for part in participants:
                self._attach_student(conn, lesson_id, part,
                                     reason="lesson booked")
        return self.get_lesson(lesson_id)

    def _validate_credit_source(self, conn, part, lesson_date,
                                instrument, kind):
        student_id = part["student_id"]
        if part.get("makeup_credit_id") and part.get("enrollment_id"):
            raise ValidationError(
                "A lesson place is funded by exactly one source: "
                "give an enrollment or a make-up credit, not both.")
        if part.get("makeup_credit_id"):
            credit = self._get_conn(
                conn, "makeup_credits", part["makeup_credit_id"],
                "makeup credit")
            if credit["student_id"] != student_id:
                raise ValidationError(
                    "Make-up credit belongs to a different student.")
            if credit["status"] != "available":
                raise ConflictError(
                    f"Make-up credit {credit['id']} is "
                    f"{credit['status']}, not available.")
            if lesson_date.isoformat() > credit["expires_on"]:
                raise ConflictError(
                    f"Make-up credit {credit['id']} expired on "
                    f"{credit['expires_on']}.")
            return
        if part.get("enrollment_id"):
            enrollment = self._get_conn(
                conn, "enrollments", part["enrollment_id"], "enrollment")
            if enrollment["student_id"] != student_id:
                raise ValidationError(
                    "Enrollment belongs to a different student.")
            if enrollment["status"] != "active":
                raise ConflictError(
                    f"Enrollment {enrollment['id']} is "
                    f"{enrollment['status']}, not active.")
            if lesson_date.isoformat() < enrollment["starts_on"]:
                raise ConflictError(
                    "Lesson is before the enrollment start date "
                    f"{enrollment['starts_on']}.")
            if lesson_date.isoformat() > enrollment["expires_on"]:
                raise ConflictError(
                    f"Enrollment expired on {enrollment['expires_on']}; "
                    "the lesson date is after expiry.")
            if enrollment["credits_remaining"] <= 0:
                raise ConflictError(
                    f"Enrollment {enrollment['id']} has no credits "
                    "remaining.")
            plan = self._get_conn(conn, "plans", enrollment["plan_id"],
                                  "plan")
            if plan["instrument"] and plan["instrument"] != instrument:
                raise ValidationError(
                    f"Enrollment plan is for {plan['instrument']}, "
                    f"not {instrument}.")
            return
        if kind == "makeup":
            raise ValidationError(
                "A make-up lesson needs a makeup_credit_id.")

    def _attach_student(self, conn, lesson_id, part, reason):
        """Insert lesson_students row and reserve the credit."""
        credit_consumed = 0
        if part.get("makeup_credit_id"):
            cur = conn.execute(
                "UPDATE makeup_credits SET status = 'used', "
                "used_lesson_id = ? WHERE id = ? AND "
                "status = 'available'",
                (lesson_id, part["makeup_credit_id"]))
            if cur.rowcount != 1:
                raise ConflictError(
                    "Make-up credit is not available.")
            credit_consumed = 1
        elif part.get("enrollment_id"):
            cur = conn.execute(
                "UPDATE enrollments SET credits_remaining = "
                "credits_remaining - 1 WHERE id = ? AND "
                "credits_remaining > 0", (part["enrollment_id"],))
            if cur.rowcount != 1:
                raise ConflictError(
                    "Enrollment has no credits remaining.")
            balance = conn.execute(
                "SELECT credits_remaining FROM enrollments WHERE id = ?",
                (part["enrollment_id"],)).fetchone()[0]
            conn.execute(
                "INSERT INTO credit_ledger (enrollment_id, student_id, "
                "delta, balance_after, reason, lesson_id) "
                "VALUES (?, ?, -1, ?, ?, ?)",
                (part["enrollment_id"], part["student_id"], balance,
                 reason, lesson_id))
            credit_consumed = 1
        conn.execute(
            "INSERT INTO lesson_students (lesson_id, student_id, "
            "enrollment_id, makeup_credit_id, attendance, "
            "credit_consumed) VALUES (?, ?, ?, ?, 'pending', ?)",
            (lesson_id, part["student_id"],
             None if part.get("makeup_credit_id")
             else part.get("enrollment_id"),
             part.get("makeup_credit_id"), credit_consumed))

    def get_lesson(self, lesson_id):
        lesson = self._get("lessons", lesson_id, "lesson")
        lesson["duration_minutes"] = minutes_between(
            lesson["starts_at"], lesson["ends_at"])
        lesson["students"] = self.store.query(
            "SELECT ls.*, s.name AS student_name, s.instrument AS "
            "student_instrument, s.level AS student_level "
            "FROM lesson_students ls JOIN students s "
            "ON s.id = ls.student_id WHERE ls.lesson_id = ? "
            "ORDER BY s.name", (lesson_id,))
        teacher = self.store.query_one(
            "SELECT name FROM teachers WHERE id = ?",
            (lesson["teacher_id"],))
        lesson["teacher_name"] = teacher["name"] if teacher else ""
        room = self.store.query_one(
            "SELECT name FROM rooms WHERE id = ?", (lesson["room_id"],)) \
            if lesson["room_id"] else None
        lesson["room_name"] = room["name"] if room else ""
        return lesson

    def list_lessons(self, start=None, end=None, teacher_id=None,
                     student_id=None, room_id=None, status=None,
                     on_date=None):
        sql = ("SELECT l.*, t.name AS teacher_name, "
               "r.name AS room_name FROM lessons l "
               "JOIN teachers t ON t.id = l.teacher_id "
               "LEFT JOIN rooms r ON r.id = l.room_id WHERE 1 = 1")
        params = []
        if on_date:
            day = iso_date(on_date)
            sql += " AND substr(l.starts_at, 1, 10) = ?"
            params.append(day)
        if start:
            sql += " AND l.ends_at > ?"
            params.append(iso_dt(start))
        if end:
            sql += " AND l.starts_at < ?"
            params.append(iso_dt(end))
        if teacher_id:
            sql += " AND l.teacher_id = ?"
            params.append(require_positive_int(teacher_id, "teacher_id"))
        if room_id:
            sql += " AND l.room_id = ?"
            params.append(require_positive_int(room_id, "room_id"))
        if status:
            sql += " AND l.status = ?"
            params.append(require_choice(status, LESSON_STATUSES,
                                         "status"))
        if student_id:
            sql += (" AND EXISTS (SELECT 1 FROM lesson_students ls "
                    "WHERE ls.lesson_id = l.id AND ls.student_id = ?)")
            params.append(require_positive_int(student_id, "student_id"))
        rows = self.store.query(sql + " ORDER BY l.starts_at, l.id",
                                params)
        for row in rows:
            row["duration_minutes"] = minutes_between(
                row["starts_at"], row["ends_at"])
            row["students"] = self.store.query(
                "SELECT ls.student_id, ls.attendance, "
                "ls.enrollment_id, ls.makeup_credit_id, s.name AS "
                "student_name FROM lesson_students ls JOIN students s "
                "ON s.id = ls.student_id WHERE ls.lesson_id = ? "
                "ORDER BY s.name", (row["id"],))
        return rows

    def add_student_to_lesson(self, lesson_id, student_id,
                              enrollment_id=None, makeup_credit_id=None):
        """Add a student to an existing (group) lesson."""
        with self.store.transaction() as conn:
            lesson = self._get_conn(conn, "lessons", lesson_id, "lesson")
            if lesson["status"] != "scheduled":
                raise ConflictError(
                    f"Lesson is {lesson['status']}; students can only "
                    "join a scheduled lesson.")
            student = self._get_conn(conn, "students", student_id,
                                     "student")
            if student["status"] != "active":
                raise ConflictError(
                    f"Student {student['name']} is {student['status']} "
                    "and cannot be scheduled.")
            if enrollment_id and makeup_credit_id:
                raise ValidationError(
                    "A lesson place is funded by exactly one source: "
                    "give an enrollment or a make-up credit, "
                    "not both.")
            current = conn.execute(
                "SELECT COUNT(*) FROM lesson_students WHERE "
                "lesson_id = ? AND attendance <> 'cancelled'",
                (lesson_id,)).fetchone()[0]
            effective_capacity = (1 if lesson["kind"] in
                                  ("private", "makeup", "trial")
                                  else lesson["capacity"])
            if current >= effective_capacity:
                raise ConflictError(
                    f"Lesson is full ({effective_capacity} places); "
                    f"a {lesson['kind']} lesson takes "
                    f"{effective_capacity} student(s).")
            existing = conn.execute(
                "SELECT id, attendance FROM lesson_students WHERE "
                "lesson_id = ? AND student_id = ?",
                (lesson_id, student_id)).fetchone()
            if existing and existing["attendance"] != "cancelled":
                raise ConflictError(
                    "Student is already in this lesson.")
            problems = self._conflicts(
                conn, lesson["teacher_id"], None, [student_id],
                lesson["starts_at"], lesson["ends_at"],
                exclude_lesson_id=lesson_id)
            # Teacher/room already occupy this lesson; only the
            # student's own conflicts matter here.
            problems = [p for p in problems if p.startswith("Student")]
            if problems:
                raise ConflictError(" ".join(problems))
            part = {"student_id": student_id,
                    "enrollment_id": enrollment_id,
                    "makeup_credit_id": makeup_credit_id}
            self._validate_credit_source(
                conn, part, parse_datetime(lesson["starts_at"]).date(),
                lesson["instrument"], lesson["kind"])
            if existing:
                conn.execute(
                    "DELETE FROM lesson_students WHERE id = ?",
                    (existing["id"],))
            self._attach_student(conn, lesson_id, part,
                                 reason="joined lesson")
        return self.get_lesson(lesson_id)

    def reschedule_lesson(self, lesson_id, new_starts_at,
                          new_ends_at=None, duration_minutes=None,
                          allow_outside_hours=False):
        """Move a scheduled lesson, re-validating the new slot with
        the same rules as booking: duration bounds, working hours,
        conflicts, participant status, and enrollment / make-up
        expiry against the new date."""
        lesson = self.get_lesson(lesson_id)
        if lesson["status"] != "scheduled":
            raise ConflictError(
                f"Only a scheduled lesson can move; this one is "
                f"{lesson['status']}.")
        start = require_lesson_datetime(new_starts_at, "new_starts_at")
        if new_ends_at is not None and duration_minutes is not None:
            raise ValidationError(
                "Give either new_ends_at or duration_minutes, "
                "not both.")
        if new_ends_at is not None:
            end = require_lesson_datetime(new_ends_at, "new_ends_at")
        elif duration_minutes is not None:
            end = start + timedelta(minutes=require_positive_int(
                duration_minutes, "duration_minutes"))
        else:
            end = start + timedelta(
                minutes=lesson["duration_minutes"])
        if end <= start:
            raise ValidationError("Lesson end must be after its start.")
        duration = minutes_between(start, end)
        if duration < 10 or duration > 480:
            raise ValidationError(
                "Lesson duration must be between 10 and 480 minutes.")
        settings = self.get_settings()
        if not allow_outside_hours and not within_working_hours(
                start, end, settings["open_time"],
                settings["close_time"]):
            raise ValidationError(
                "New time is outside working hours "
                f"{settings['open_time']}-{settings['close_time']}.")
        student_ids = [s["student_id"] for s in lesson["students"]
                       if s["attendance"] != "cancelled"]
        with self.store.transaction() as conn:
            current = self._get_conn(conn, "lessons", lesson_id,
                                     "lesson")
            if current["status"] != "scheduled":
                raise ConflictError(
                    f"Only a scheduled lesson can move; this one is "
                    f"{current['status']}.")
            teacher = self._get_conn(conn, "teachers",
                                     current["teacher_id"], "teacher")
            if not teacher["active"]:
                raise ConflictError(
                    f"Teacher {teacher['name']} is inactive.")
            self._check_teacher_instrument(teacher,
                                           current["instrument"])
            if current["room_id"]:
                room = self._get_conn(conn, "rooms",
                                      current["room_id"], "room")
                if not room["active"]:
                    raise ConflictError(f"Room {room['name']} is "
                                        "inactive.")
                if current["instrument"] == "piano" and \
                        not room["has_piano"] and \
                        current["kind"] != "trial":
                    raise ConflictError(
                        f"Room {room['name']} has no piano.")
                if current["instrument"] == "drums" and \
                        not room["has_drums"]:
                    raise ConflictError(
                        f"Room {room['name']} has no drums.")
            for part in lesson["students"]:
                if part["attendance"] == "cancelled":
                    continue
                student = self._get_conn(conn, "students",
                                         part["student_id"],
                                         "student")
                if student["status"] != "active":
                    raise ConflictError(
                        f"Student {student['name']} is "
                        f"{student['status']} and cannot be "
                        "rescheduled.")
                if part.get("makeup_credit_id"):
                    credit = self._get_conn(
                        conn, "makeup_credits",
                        part["makeup_credit_id"], "makeup credit")
                    if start.date().isoformat() > credit["expires_on"]:
                        raise ConflictError(
                            f"Make-up credit {credit['id']} expired "
                            f"on {credit['expires_on']}; the new "
                            "lesson date is after expiry.")
                elif part.get("enrollment_id"):
                    enrollment = self._get_conn(
                        conn, "enrollments", part["enrollment_id"],
                        "enrollment")
                    if enrollment["status"] not in ("active",
                                                    "paused"):
                        raise ConflictError(
                            f"Enrollment {enrollment['id']} is "
                            f"{enrollment['status']}.")
                    if start.date().isoformat() < \
                            enrollment["starts_on"]:
                        raise ConflictError(
                            "New lesson date is before the "
                            "enrollment start date "
                            f"{enrollment['starts_on']}.")
                    if start.date().isoformat() > \
                            enrollment["expires_on"]:
                        raise ConflictError(
                            "Enrollment expired on "
                            f"{enrollment['expires_on']}; the new "
                            "lesson date is after expiry.")
            problems = self._conflicts(
                conn, lesson["teacher_id"], lesson["room_id"],
                student_ids, iso_dt(start), iso_dt(end),
                exclude_lesson_id=lesson_id)
            if problems:
                raise ConflictError(" ".join(problems))
            conn.execute(
                "UPDATE lessons SET starts_at = ?, ends_at = ? "
                "WHERE id = ?", (iso_dt(start), iso_dt(end), lesson_id))
        return self.get_lesson(lesson_id)

    def update_lesson_notes(self, lesson_id, notes=None,
                            practice_assignment=None, title=None):
        lesson = self.get_lesson(lesson_id)
        updates = {}
        if notes is not None:
            updates["notes"] = optional_text(notes, "notes")
        if practice_assignment is not None:
            updates["practice_assignment"] = optional_text(
                practice_assignment, "practice_assignment")
        if title is not None:
            updates["title"] = optional_text(title, "title", 200)
        if updates:
            assignments = ", ".join(f"{k} = ?" for k in updates)
            self.store.execute(
                f"UPDATE lessons SET {assignments} WHERE id = ?",
                [*updates.values(), lesson["id"]])
        return self.get_lesson(lesson_id)

    def _grant_makeup(self, conn, student_id, enrollment_id,
                      source_lesson_id, reason, granted_on):
        settings = self.get_settings()
        expiry_days = self._setting_int(settings, "makeup_expiry_days")
        granted = parse_date(granted_on)
        expires = granted + timedelta(days=expiry_days)
        return self._insert(conn, "makeup_credits", {
            "student_id": student_id, "enrollment_id": enrollment_id,
            "source_lesson_id": source_lesson_id, "reason": reason,
            "granted_on": granted.isoformat(),
            "expires_on": expires.isoformat(), "status": "available",
        })

    def _release_makeup_credit(self, conn, credit_id, lesson):
        """Release a funding make-up credit back to available,
        extending its expiry to at least the usual make-up window
        from the lesson date so an excused/cancelled make-up lesson
        never loses the credit to the calendar."""
        credit = self._get_conn(conn, "makeup_credits", credit_id,
                                "makeup credit")
        settings = self.get_settings()
        floor = (parse_datetime(lesson["starts_at"]).date()
                 + timedelta(days=self._setting_int(
                     settings, "makeup_expiry_days"))).isoformat()
        expires = max(credit["expires_on"], floor)
        conn.execute(
            "UPDATE makeup_credits SET status = 'available', "
            "used_lesson_id = NULL, expires_on = ? WHERE id = ?",
            (expires, credit_id))
        return credit_id

    def _settle_excused(self, conn, lesson, part):
        """Convert one place's reserved credit for an excused
        absence, exactly once. Returns the make-up credit id that
        now carries the value, or None for an unfunded place."""
        if part.get("settlement"):
            return part.get("settlement_makeup_credit_id")
        if part.get("makeup_credit_id"):
            released = self._release_makeup_credit(
                conn, part["makeup_credit_id"], lesson)
            conn.execute(
                "UPDATE lesson_students SET settlement = "
                "'excused_released', settlement_makeup_credit_id = ? "
                "WHERE id = ?", (released, part["id"]))
            return released
        if part.get("credit_consumed") and part.get("enrollment_id"):
            granted = self._grant_makeup(
                conn, part["student_id"], part["enrollment_id"],
                lesson["id"],
                f"excused absence from lesson {lesson['id']}",
                parse_datetime(lesson["starts_at"]).date())
            conn.execute(
                "UPDATE lesson_students SET settlement = "
                "'excused_makeup', settlement_makeup_credit_id = ? "
                "WHERE id = ?", (granted, part["id"]))
            return granted
        conn.execute(
            "UPDATE lesson_students SET settlement = "
            "'excused_no_credit' WHERE id = ?", (part["id"],))
        return None

    def _reverse_excused(self, conn, lesson, part):
        """Undo an excused settlement when attendance moves away
        from excused. The granted/released make-up credit must
        still be available to claw back; if it was already spent,
        the attendance change is blocked instead of minting a
        second credit."""
        settlement = part.get("settlement") or ""
        credit_id = part.get("settlement_makeup_credit_id")
        if settlement == "excused_makeup" or (
                not settlement and not part.get("makeup_credit_id")):
            if credit_id is None and not settlement:
                # Legacy row (pre-settlement schema): find the
                # credit this excused absence granted, if any.
                rows = [dict(r) for r in conn.execute(
                    "SELECT * FROM makeup_credits WHERE "
                    "source_lesson_id = ? AND student_id = ? AND "
                    "status <> 'void'", (lesson["id"],
                                         part["student_id"]))]
                if not rows:
                    return
                if len(rows) > 1:
                    raise ConflictError(
                        "Multiple make-up credits were granted for "
                        "this place; attendance cannot be changed "
                        "automatically.")
                credit_id = rows[0]["id"]
            if credit_id is not None:
                credit = self._get_conn(conn, "makeup_credits",
                                        credit_id, "makeup credit")
                if credit["status"] != "available":
                    raise ConflictError(
                        f"Make-up credit {credit_id} granted for "
                        f"this excused absence is already "
                        f"{credit['status']}; attendance cannot be "
                        "changed away from excused.")
                conn.execute(
                    "UPDATE makeup_credits SET status = 'void' "
                    "WHERE id = ?", (credit_id,))
        elif settlement == "excused_released" or (
                not settlement and part.get("makeup_credit_id")):
            funding_id = part["makeup_credit_id"]
            credit = self._get_conn(conn, "makeup_credits",
                                    funding_id, "makeup credit")
            if credit["status"] == "used" and \
                    credit["used_lesson_id"] == lesson["id"]:
                pass  # legacy row that was never actually released
            elif credit["status"] == "available":
                conn.execute(
                    "UPDATE makeup_credits SET status = 'used', "
                    "used_lesson_id = ? WHERE id = ?",
                    (lesson["id"], funding_id))
            else:
                raise ConflictError(
                    f"Make-up credit {funding_id} released by this "
                    f"excused absence is already "
                    f"{credit['status']}; attendance cannot be "
                    "changed away from excused.")
        conn.execute(
            "UPDATE lesson_students SET settlement = '', "
            "settlement_makeup_credit_id = NULL WHERE id = ?",
            (part["id"],))

    def _settle_participant_cancellation(self, conn, lesson, part,
                                         outcome, cancelled_at):
        """Apply credit/fee policy for one participant, exactly
        once per place. A place already settled (e.g. excused
        absence already converted to a make-up credit) is never
        settled again. Returns a summary dict for that student."""
        summary = {"student_id": part["student_id"],
                   "makeup_credit_id": None, "fee_invoice_id": None,
                   "fee_cents": 0, "credit_refunded": False}
        if part.get("settlement"):
            summary["makeup_credit_id"] = \
                part.get("settlement_makeup_credit_id")
            summary["already_settled"] = part["settlement"]
            conn.execute(
                "UPDATE lesson_students SET attendance = 'cancelled' "
                "WHERE id = ?", (part["id"],))
            return summary
        settings = self.get_settings()
        consumes = outcome["consumes_credit"] and bool(
            self._setting_int(settings, "late_cancel_consumes_credit"))
        settlement = "cancelled_no_credit"
        if outcome["grants_makeup"]:
            # The reserved credit converts into a make-up credit. If
            # the lesson itself was paid with a make-up credit, that
            # credit is simply released back to available.
            if part["makeup_credit_id"]:
                summary["makeup_credit_id"] = \
                    self._release_makeup_credit(
                        conn, part["makeup_credit_id"], lesson)
                summary["credit_refunded"] = True
                settlement = "cancelled_released"
            elif part["credit_consumed"] and part["enrollment_id"]:
                summary["makeup_credit_id"] = self._grant_makeup(
                    conn, part["student_id"], part["enrollment_id"],
                    lesson["id"],
                    f"make-up for lesson {lesson['id']} cancelled by "
                    f"{outcome['cancelled_by']}",
                    parse_datetime(cancelled_at).date())
                settlement = "cancelled_makeup"
        elif not consumes and part["credit_consumed"]:
            # Late cancel but policy says the credit is not consumed:
            # refund it to the enrollment, or release the funding
            # make-up credit back to available.
            if part["makeup_credit_id"]:
                summary["makeup_credit_id"] = \
                    self._release_makeup_credit(
                        conn, part["makeup_credit_id"], lesson)
                summary["credit_refunded"] = True
                settlement = "cancelled_released"
            elif part["enrollment_id"]:
                conn.execute(
                    "UPDATE enrollments SET credits_remaining = "
                    "credits_remaining + 1 WHERE id = ?",
                    (part["enrollment_id"],))
                balance = conn.execute(
                    "SELECT credits_remaining FROM enrollments "
                    "WHERE id = ?", (part["enrollment_id"],)
                ).fetchone()[0]
                conn.execute(
                    "INSERT INTO credit_ledger (enrollment_id, "
                    "student_id, delta, balance_after, reason, "
                    "lesson_id) VALUES (?, ?, 1, ?, 'late "
                    "cancellation credit refunded by policy', ?)",
                    (part["enrollment_id"], part["student_id"],
                     balance, lesson["id"]))
                summary["credit_refunded"] = True
                settlement = "cancelled_refunded"
        elif part["credit_consumed"]:
            settlement = "cancelled_consumed"
        if outcome["charges_fee"]:
            fee = self._setting_int(settings, "late_cancel_fee_cents")
            if fee > 0:
                invoice_id = self._insert(conn, "invoices", {
                    "student_id": part["student_id"],
                    "enrollment_id": part["enrollment_id"],
                    "kind": "fee", "status": "open",
                    "issued_on": parse_datetime(
                        cancelled_at).date().isoformat(),
                    "due_on": parse_datetime(
                        cancelled_at).date().isoformat(),
                    "total_cents": fee, "paid_cents": 0,
                    "description": (
                        f"Late cancellation fee for lesson "
                        f"{lesson['id']} on "
                        f"{lesson['starts_at'][:10]}"),
                })
                summary["fee_invoice_id"] = invoice_id
                summary["fee_cents"] = fee
        conn.execute(
            "UPDATE lesson_students SET attendance = 'cancelled', "
            "settlement = ?, settlement_makeup_credit_id = ? "
            "WHERE id = ?",
            (settlement, summary["makeup_credit_id"], part["id"]))
        return summary

    def _snapshot_cancellation(self, conn, lesson, outcome, settings):
        """Freeze payroll inputs on the lesson at cancellation time:
        the teacher's current hourly rate, whether the cancellation
        was timely, and the free-cancel window in force. Later rate
        or policy changes never rewrite past payroll."""
        teacher = self._get_conn(conn, "teachers",
                                 lesson["teacher_id"], "teacher")
        conn.execute(
            "UPDATE lessons SET payroll_rate_cents = ?, "
            "cancellation_timely = ?, "
            "free_cancel_hours_snapshot = ? WHERE id = ?",
            (teacher["hourly_rate_cents"],
             1 if outcome["timely"] else 0,
             self._setting_int(settings, "free_cancel_hours"),
             lesson["id"]))

    def cancel_lesson(self, lesson_id, cancelled_by="student",
                      cancelled_at=None, reason=""):
        """Cancel a whole lesson under the cancellation policy."""
        when = (require_lesson_datetime(cancelled_at, "cancelled_at")
                if cancelled_at else datetime.now().replace(
                    microsecond=0))
        with self.store.transaction() as conn:
            lesson = self._get_conn(conn, "lessons", lesson_id,
                                    "lesson")
            if lesson["status"] != "scheduled":
                raise ConflictError(
                    f"Lesson is {lesson['status']}; only a scheduled "
                    "lesson can be cancelled.")
            settings = self.get_settings()
            outcome = cancellation_outcome(
                lesson["starts_at"], when, cancelled_by,
                self._setting_int(settings, "free_cancel_hours"))
            parts = [dict(r) for r in conn.execute(
                "SELECT * FROM lesson_students WHERE lesson_id = ? "
                "AND attendance <> 'cancelled'", (lesson_id,))]
            attended = [p for p in parts
                        if p["attendance"] in ("present", "late")]
            if attended:
                raise ConflictError(
                    "A student in this lesson is already marked "
                    "present/late; complete the lesson instead of "
                    "cancelling it.")
            summaries = [
                self._settle_participant_cancellation(
                    conn, lesson, part, outcome, when)
                for part in parts]
            fee_total = sum(s.get("fee_cents", 0) for s in summaries)
            status = {"student": "cancelled_student",
                      "teacher": "cancelled_teacher",
                      "school": "cancelled_school"}[
                          outcome["cancelled_by"]]
            conn.execute(
                "UPDATE lessons SET status = ?, cancelled_at = ?, "
                "cancelled_by = ?, cancel_reason = ?, "
                "cancellation_fee_cents = cancellation_fee_cents + ? "
                "WHERE id = ?",
                (status, iso_dt(when), outcome["cancelled_by"],
                 optional_text(reason, "reason"), fee_total,
                 lesson_id))
            self._snapshot_cancellation(conn, lesson, outcome,
                                        settings)
        result = self.get_lesson(lesson_id)
        result["cancellation"] = {"outcome": outcome,
                                  "students": summaries}
        return result

    def cancel_student_from_lesson(self, lesson_id, student_id,
                                   cancelled_by="student",
                                   cancelled_at=None, reason=""):
        """One student leaves a (group) lesson; the lesson itself is
        cancelled when its last student leaves. Every leaver's fee
        accumulates on the lesson row."""
        when = (require_lesson_datetime(cancelled_at, "cancelled_at")
                if cancelled_at else datetime.now().replace(
                    microsecond=0))
        with self.store.transaction() as conn:
            lesson = self._get_conn(conn, "lessons", lesson_id,
                                    "lesson")
            if lesson["status"] != "scheduled":
                raise ConflictError(
                    f"Lesson is {lesson['status']}; only a scheduled "
                    "lesson can change.")
            row = conn.execute(
                "SELECT * FROM lesson_students WHERE lesson_id = ? "
                "AND student_id = ? AND attendance <> 'cancelled'",
                (lesson_id, student_id)).fetchone()
            if row is None:
                raise NotFoundError(
                    f"Student {student_id} is not in lesson "
                    f"{lesson_id}.")
            part = dict(row)
            if part["attendance"] in ("present", "late"):
                raise ConflictError(
                    "That student is already marked present/late; "
                    "their place cannot be cancelled.")
            settings = self.get_settings()
            outcome = cancellation_outcome(
                lesson["starts_at"], when, cancelled_by,
                self._setting_int(settings, "free_cancel_hours"))
            summary = self._settle_participant_cancellation(
                conn, lesson, part, outcome, when)
            conn.execute(
                "UPDATE lessons SET cancellation_fee_cents = "
                "cancellation_fee_cents + ? WHERE id = ?",
                (summary.get("fee_cents", 0), lesson_id))
            remaining = conn.execute(
                "SELECT COUNT(*) FROM lesson_students WHERE "
                "lesson_id = ? AND attendance <> 'cancelled'",
                (lesson_id,)).fetchone()[0]
            if remaining == 0:
                status = {"student": "cancelled_student",
                          "teacher": "cancelled_teacher",
                          "school": "cancelled_school"}[
                              outcome["cancelled_by"]]
                conn.execute(
                    "UPDATE lessons SET status = ?, "
                    "cancelled_at = ?, cancelled_by = ?, "
                    "cancel_reason = ? WHERE id = ?",
                    (status, iso_dt(when), outcome["cancelled_by"],
                     optional_text(reason, "reason"), lesson_id))
                self._snapshot_cancellation(conn, lesson, outcome,
                                            settings)
        result = self.get_lesson(lesson_id)
        result["cancellation"] = {"outcome": outcome,
                                  "students": [summary]}
        return result

    def mark_attendance(self, lesson_id, student_id, attendance,
                        notes=None, practice_assignment=None):
        """Mark attendance. Moving into ``excused`` settles the
        place's credit exactly once (make-up granted or funding
        credit released); moving away from ``excused`` reverses
        that settlement, and is blocked if the make-up credit was
        already spent."""
        attendance = require_choice(
            attendance, [a for a in ATTENDANCE_STATUSES
                         if a not in ("pending", "cancelled")],
            "attendance")
        with self.store.transaction() as conn:
            lesson = self._get_conn(conn, "lessons", lesson_id,
                                    "lesson")
            if lesson["status"] not in ("scheduled", "completed"):
                raise ConflictError(
                    f"Attendance cannot be marked on a "
                    f"{lesson['status']} lesson.")
            row = conn.execute(
                "SELECT * FROM lesson_students WHERE lesson_id = ? "
                "AND student_id = ?", (lesson_id, student_id)
            ).fetchone()
            if row is None:
                raise NotFoundError(
                    f"Student {student_id} is not in lesson "
                    f"{lesson_id}.")
            part = dict(row)
            if part["attendance"] == "cancelled":
                raise ConflictError(
                    "That student's place was cancelled.")
            if attendance == "excused" and \
                    part["attendance"] != "excused":
                if part.get("settlement"):
                    raise ConflictError(
                        "That place was already settled "
                        f"({part['settlement']}).")
                self._settle_excused(conn, lesson, part)
            elif attendance != "excused" and \
                    part["attendance"] == "excused":
                self._reverse_excused(conn, lesson, part)
            updates = {"attendance": attendance}
            if notes is not None:
                updates["notes"] = optional_text(notes, "notes")
            assignments = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE lesson_students SET {assignments} "
                "WHERE id = ?", [*updates.values(), part["id"]])
            if practice_assignment is not None:
                conn.execute(
                    "UPDATE lessons SET practice_assignment = ? "
                    "WHERE id = ?",
                    (optional_text(practice_assignment,
                                   "practice_assignment"), lesson_id))
        return self.get_lesson(lesson_id)

    def complete_lesson(self, lesson_id, notes=None,
                        practice_assignment=None,
                        default_attendance="present"):
        """Mark a lesson completed. Students still pending get the
        default attendance (present unless told otherwise). The
        teacher's hourly rate is snapshotted for payroll. A lesson
        that has not started yet cannot be completed."""
        default_attendance = require_choice(
            default_attendance, ("present", "absent", "late",
                                 "excused"),
            "default_attendance")
        with self.store.transaction() as conn:
            lesson = self._get_conn(conn, "lessons", lesson_id,
                                    "lesson")
            if lesson["status"] != "scheduled":
                raise ConflictError(
                    f"Lesson is {lesson['status']}; only a scheduled "
                    "lesson can be completed.")
            if parse_datetime(lesson["starts_at"]) > \
                    datetime.now().replace(microsecond=0):
                raise ConflictError(
                    "Lesson has not started yet "
                    f"({lesson['starts_at']}); it cannot be "
                    "completed in advance.")
            pending = [dict(r) for r in conn.execute(
                "SELECT * FROM lesson_students WHERE lesson_id = ? "
                "AND attendance = 'pending'", (lesson_id,))]
            for part in pending:
                if default_attendance == "excused":
                    self._settle_excused(conn, lesson, part)
                conn.execute(
                    "UPDATE lesson_students SET attendance = ? "
                    "WHERE id = ?", (default_attendance, part["id"]))
            teacher = self._get_conn(conn, "teachers",
                                     lesson["teacher_id"], "teacher")
            updates = {"status": "completed",
                       "payroll_rate_cents":
                           teacher["hourly_rate_cents"]}
            if notes is not None:
                updates["notes"] = optional_text(notes, "notes")
            if practice_assignment is not None:
                updates["practice_assignment"] = optional_text(
                    practice_assignment, "practice_assignment")
            assignments = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE lessons SET {assignments} WHERE id = ?",
                [*updates.values(), lesson_id])
        return self.get_lesson(lesson_id)

    # -------------------------------------------------------- make-up credits
    def list_makeup_credits(self, student_id=None, status=None,
                            as_of=None):
        sql = ("SELECT m.*, s.name AS student_name FROM makeup_credits m "
               "JOIN students s ON s.id = m.student_id WHERE 1 = 1")
        params = []
        if student_id:
            sql += " AND m.student_id = ?"
            params.append(require_positive_int(student_id, "student_id"))
        if status:
            sql += " AND m.status = ?"
            params.append(require_choice(status, MAKEUP_STATUSES,
                                         "status"))
        rows = self.store.query(sql + " ORDER BY m.expires_on, m.id",
                                params)
        ref = (parse_date(as_of) if as_of else date.today()).isoformat()
        for row in rows:
            row["expired"] = (row["status"] == "available"
                              and row["expires_on"] < ref)
        return rows

    def grant_makeup_credit(self, student_id, reason, expires_on=None,
                            enrollment_id=None, granted_on=None):
        reason = require_text(reason, "reason", 300)
        student = self.get_student(student_id)
        granted = parse_date(granted_on) if granted_on else date.today()
        expires = None
        if expires_on:
            expires = parse_date(expires_on, "expires_on")
            if expires < granted:
                raise ValidationError(
                    "expires_on is before the grant date; a make-up "
                    "credit cannot be born expired.")
            if expires < date.today():
                raise ValidationError(
                    "expires_on is in the past; a make-up credit "
                    "cannot be born expired.")
        with self.store.transaction() as conn:
            if enrollment_id is not None:
                enrollment = self._get_conn(
                    conn, "enrollments", enrollment_id, "enrollment")
                if enrollment["student_id"] != student["id"]:
                    raise ValidationError(
                        "Enrollment belongs to a different student.")
                if enrollment["status"] in ("cancelled", "completed"):
                    raise ConflictError(
                        f"Cannot grant a make-up credit from a "
                        f"{enrollment['status']} enrollment.")
            if expires is not None:
                credit_id = self._insert(conn, "makeup_credits", {
                    "student_id": student["id"],
                    "enrollment_id": enrollment_id,
                    "reason": reason,
                    "granted_on": granted.isoformat(),
                    "expires_on": expires.isoformat(),
                    "status": "available"})
            else:
                credit_id = self._grant_makeup(
                    conn, student["id"], enrollment_id, None, reason,
                    granted)
        return self.store.query_one(
            "SELECT * FROM makeup_credits WHERE id = ?", (credit_id,))

    def expire_makeup_credits(self, as_of=None):
        ref = (parse_date(as_of) if as_of else date.today()).isoformat()
        with self.store.transaction() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT id FROM makeup_credits WHERE "
                "status = 'available' AND expires_on < ?", (ref,))]
            for row in rows:
                conn.execute(
                    "UPDATE makeup_credits SET status = 'expired' "
                    "WHERE id = ?", (row["id"],))
        return [row["id"] for row in rows]

    # ------------------------------------------------------- recurring slots
    def add_recurring_slot(self, teacher_id, weekday, start_time,
                           end_time, student_ids=None, enrollments=None,
                           room_id=None, instrument=None,
                           kind="private", capacity=None, title=""):
        weekday = weekday_index(weekday)
        start_t = parse_time(start_time, "start_time")
        end_t = parse_time(end_time, "end_time")
        if end_t <= start_t:
            raise ValidationError("Slot end_time must be after start_time.")
        slot_minutes = (end_t.hour * 60 + end_t.minute) - \
            (start_t.hour * 60 + start_t.minute)
        if slot_minutes < 10 or slot_minutes > 480:
            raise ValidationError(
                "Slot duration must be between 10 and 480 minutes; "
                "a longer slot could never generate a lesson.")
        kind = require_choice(kind, LESSON_KINDS, "kind")
        if kind == "makeup":
            raise ValidationError(
                "A recurring slot cannot be kind 'makeup': "
                "generation cannot supply a make-up credit. Book "
                "make-up lessons one at a time.")
        participants = self._normalize_participants(
            student_ids, enrollments, None)
        if kind in ("private", "makeup", "trial") and \
                len(participants) > 1:
            raise ValidationError(
                f"A {kind} slot has exactly one student.")
        if capacity is None:
            capacity = max(1, len(participants))
        capacity = require_positive_int(capacity, "capacity")
        if kind in ("private", "trial") and capacity != 1:
            raise ValidationError(
                f"A {kind} slot has capacity 1.")
        if len(participants) > capacity:
            raise ValidationError("Students exceed slot capacity.")
        settings = self.get_settings()
        if start_t < parse_time(settings["open_time"]) or \
                end_t > parse_time(settings["close_time"]):
            raise ValidationError(
                "Slot is outside working hours "
                f"{settings['open_time']}-{settings['close_time']}.")
        with self.store.transaction() as conn:
            teacher = self._get_conn(conn, "teachers", teacher_id,
                                     "teacher")
            if not teacher["active"]:
                raise ConflictError("Teacher is inactive.")
            room = None
            if room_id:
                room = self._get_conn(conn, "rooms", room_id, "room")
                if not room["active"]:
                    raise ConflictError("Room is inactive.")
                if capacity > room["capacity"]:
                    raise ValidationError(
                        "Slot capacity exceeds room capacity.")
            slot_instrument = None
            for part in participants:
                student = self._get_conn(
                    conn, "students", part["student_id"], "student")
                if student["status"] != "active":
                    raise ConflictError(
                        f"Student {student['name']} is "
                        f"{student['status']}.")
                if slot_instrument is None:
                    slot_instrument = student["instrument"]
                if part["enrollment_id"]:
                    enrollment = self._get_conn(
                        conn, "enrollments", part["enrollment_id"],
                        "enrollment")
                    if enrollment["student_id"] != part["student_id"]:
                        raise ValidationError(
                            "Enrollment belongs to a different student.")
                    if enrollment["status"] != "active":
                        raise ConflictError(
                            f"Enrollment {enrollment['id']} is "
                            f"{enrollment['status']}, not active.")
                    if enrollment["expires_on"] < \
                            date.today().isoformat():
                        raise ConflictError(
                            "Enrollment expired on "
                            f"{enrollment['expires_on']}.")
                    part["_enrollment"] = enrollment
            if instrument:
                slot_instrument = normalize_instrument(instrument)
            if not slot_instrument:
                taught = normalize_instruments(teacher["instruments"])
                slot_instrument = taught[0] if taught else "piano"
            self._check_teacher_instrument(teacher, slot_instrument)
            if room and slot_instrument == "piano" and \
                    not room["has_piano"] and kind != "trial":
                raise ConflictError(
                    f"Room {room['name']} has no piano.")
            if room and slot_instrument == "drums" and \
                    not room["has_drums"]:
                raise ConflictError(
                    f"Room {room['name']} has no drums.")
            for part in participants:
                enrollment = part.pop("_enrollment", None)
                if enrollment:
                    plan = self._get_conn(conn, "plans",
                                          enrollment["plan_id"],
                                          "plan")
                    if plan["instrument"] and \
                            plan["instrument"] != slot_instrument:
                        raise ValidationError(
                            f"Enrollment plan is for "
                            f"{plan['instrument']}, not "
                            f"{slot_instrument}.")
            # Same teacher/room/student on the same weekday at an
            # overlapping time is a standing conflict.
            existing = conn.execute(
                "SELECT * FROM recurring_slots WHERE active = 1 AND "
                "weekday = ?", (weekday,)).fetchall()
            for slot in existing:
                slot = dict(slot)
                if not (start_t.strftime("%H:%M") < slot["end_time"]
                        and slot["start_time"] < end_t.strftime("%H:%M")):
                    continue
                if slot["teacher_id"] == teacher_id:
                    raise ConflictError(
                        f"Teacher already has recurring slot "
                        f"{slot['id']} then.")
                if room_id and slot["room_id"] == room_id:
                    raise ConflictError(
                        f"Room already has recurring slot {slot['id']} "
                        "then.")
                slot_students = {r[0] for r in conn.execute(
                    "SELECT student_id FROM recurring_slot_students "
                    "WHERE slot_id = ?", (slot["id"],))}
                clash = slot_students & {p["student_id"]
                                         for p in participants}
                if clash:
                    raise ConflictError(
                        f"Student(s) {sorted(clash)} already have a "
                        f"recurring slot then (slot {slot['id']}).")
            slot_id = self._insert(conn, "recurring_slots", {
                "teacher_id": teacher_id, "room_id": room_id,
                "instrument": slot_instrument, "weekday": weekday,
                "start_time": start_t.strftime("%H:%M"),
                "end_time": end_t.strftime("%H:%M"), "kind": kind,
                "capacity": capacity,
                "title": optional_text(title, "title", 200),
                "active": 1})
            for part in participants:
                conn.execute(
                    "INSERT INTO recurring_slot_students (slot_id, "
                    "student_id, enrollment_id) VALUES (?, ?, ?)",
                    (slot_id, part["student_id"], part["enrollment_id"]))
        return self.get_recurring_slot(slot_id)

    def get_recurring_slot(self, slot_id):
        slot = self._get("recurring_slots", slot_id, "recurring slot")
        slot["students"] = self.store.query(
            "SELECT rss.*, s.name AS student_name FROM "
            "recurring_slot_students rss JOIN students s "
            "ON s.id = rss.student_id WHERE rss.slot_id = ? "
            "ORDER BY s.name", (slot_id,))
        return slot

    def list_recurring_slots(self, teacher_id=None, active_only=True):
        sql = "SELECT * FROM recurring_slots WHERE 1 = 1"
        params = []
        if active_only:
            sql += " AND active = 1"
        if teacher_id:
            sql += " AND teacher_id = ?"
            params.append(require_positive_int(teacher_id, "teacher_id"))
        rows = self.store.query(
            sql + " ORDER BY weekday, start_time, id", params)
        for row in rows:
            row["students"] = self.store.query(
                "SELECT rss.student_id, rss.enrollment_id, s.name AS "
                "student_name FROM recurring_slot_students rss "
                "JOIN students s ON s.id = rss.student_id "
                "WHERE rss.slot_id = ?", (row["id"],))
        return rows

    def deactivate_recurring_slot(self, slot_id):
        slot = self.get_recurring_slot(slot_id)
        self.store.execute(
            "UPDATE recurring_slots SET active = 0 WHERE id = ?",
            (slot["id"],))
        return self.get_recurring_slot(slot_id)

    def generate_lessons(self, slot_id, start_date, end_date,
                         skip_conflicts=True):
        """Materialize a recurring slot into dated lessons.

        Each occurrence is its own transaction: with skip_conflicts
        (default) a clashing or credit-less week is reported in
        ``skipped`` and the rest still generate; otherwise the first
        failure aborts with that error. Already-generated occurrences
        for this slot are skipped, so re-running is safe.
        """
        slot = self.get_recurring_slot(slot_id)
        if not slot["active"]:
            raise ConflictError("Recurring slot is inactive.")
        start = parse_date(start_date, "start_date")
        end = parse_date(end_date, "end_date")
        if end < start:
            raise ValidationError("end_date is before start_date.")
        if (end - start).days > 370:
            raise ValidationError(
                "Generate at most about a year at a time.")
        created, skipped = [], []
        day = start
        while day <= end:
            if day.weekday() == slot["weekday"]:
                starts = datetime.combine(
                    day, parse_time(slot["start_time"]))
                ends = datetime.combine(day, parse_time(slot["end_time"]))
                # Any prior occurrence for this slot/date counts as
                # generated, including a cancelled one: regenerating
                # it would consume a second credit while the
                # cancellation's make-up credit also remains.
                already = self.store.query_one(
                    "SELECT id, status FROM lessons WHERE "
                    "recurring_slot_id = ? AND starts_at = ? "
                    "ORDER BY id LIMIT 1",
                    (slot_id, iso_dt(starts)))
                if already:
                    skipped.append({
                        "date": day.isoformat(),
                        "reason": "already generated",
                        "lesson_id": already["id"],
                        "status": already["status"]})
                else:
                    try:
                        lesson = self.create_lesson(
                            slot["teacher_id"], starts, ends_at=ends,
                            student_ids=[s["student_id"]
                                         for s in slot["students"]],
                            enrollments={
                                s["student_id"]: s["enrollment_id"]
                                for s in slot["students"]
                                if s["enrollment_id"]},
                            room_id=slot["room_id"],
                            instrument=slot["instrument"],
                            kind=slot["kind"],
                            capacity=slot["capacity"],
                            title=slot["title"],
                            recurring_slot_id=slot_id)
                        created.append(lesson["id"])
                    except MusicError as exc:
                        if not skip_conflicts:
                            raise
                        skipped.append({"date": day.isoformat(),
                                        "reason": str(exc)})
            day += timedelta(days=1)
        return {"slot_id": slot_id, "created_lesson_ids": created,
                "skipped": skipped}

    # --------------------------------------------------- invoices & payments
    def create_invoice(self, student_id, total_cents, kind="other",
                       issued_on=None, due_on=None, description="",
                       enrollment_id=None, notes=""):
        total_cents = require_nonnegative_int(total_cents, "total_cents")
        kind = require_choice(kind, INVOICE_KINDS, "kind")
        issued = parse_date(issued_on) if issued_on else date.today()
        due = parse_date(due_on) if due_on else issued
        with self.store.transaction() as conn:
            student = self._get_conn(conn, "students", student_id,
                                     "student")
            if enrollment_id:
                enrollment = self._get_conn(
                    conn, "enrollments", enrollment_id, "enrollment")
                if enrollment["student_id"] != student_id:
                    raise ValidationError(
                        "Enrollment belongs to a different student.")
            invoice_id = self._insert(conn, "invoices", {
                "student_id": student["id"],
                "enrollment_id": enrollment_id, "kind": kind,
                "status": "open" if total_cents > 0 else "paid",
                "issued_on": issued.isoformat(),
                "due_on": due.isoformat(), "total_cents": total_cents,
                "paid_cents": 0,
                "description": optional_text(description, "description",
                                             500),
                "notes": optional_text(notes, "notes")})
        return self.get_invoice(invoice_id)

    def get_invoice(self, invoice_id, as_of=None):
        invoice = self._get("invoices", invoice_id, "invoice")
        invoice["balance_cents"] = (invoice["total_cents"]
                                    - invoice["paid_cents"])
        ref = (parse_date(as_of) if as_of else date.today()).isoformat()
        invoice["overdue"] = (invoice["status"] == "open"
                              and invoice["balance_cents"] > 0
                              and invoice["due_on"] < ref)
        if invoice["student_id"]:
            student = self.store.query_one(
                "SELECT name FROM students WHERE id = ?",
                (invoice["student_id"],))
            invoice["student_name"] = student["name"] if student else ""
        return invoice

    def list_invoices(self, student_id=None, status=None, kind=None,
                      overdue_only=False, as_of=None):
        sql = ("SELECT i.*, s.name AS student_name FROM invoices i "
               "LEFT JOIN students s ON s.id = i.student_id WHERE 1 = 1")
        params = []
        if student_id:
            sql += " AND i.student_id = ?"
            params.append(require_positive_int(student_id, "student_id"))
        if status:
            sql += " AND i.status = ?"
            params.append(require_choice(status, INVOICE_STATUSES,
                                         "status"))
        if kind:
            sql += " AND i.kind = ?"
            params.append(require_choice(kind, INVOICE_KINDS, "kind"))
        rows = self.store.query(sql + " ORDER BY i.due_on, i.id", params)
        ref = (parse_date(as_of) if as_of else date.today()).isoformat()
        result = []
        for row in rows:
            row["balance_cents"] = row["total_cents"] - row["paid_cents"]
            row["overdue"] = (row["status"] == "open"
                              and row["balance_cents"] > 0
                              and row["due_on"] < ref)
            if overdue_only and not row["overdue"]:
                continue
            result.append(row)
        return result

    def void_invoice(self, invoice_id, reason=""):
        with self.store.transaction() as conn:
            invoice = self._get_conn(conn, "invoices", invoice_id,
                                     "invoice")
            if invoice["status"] == "void":
                raise ConflictError("Invoice is already void.")
            if invoice["paid_cents"] > 0:
                raise ConflictError(
                    "An invoice with payments cannot be voided; "
                    "record a refund first.")
            active_rental = conn.execute(
                "SELECT id FROM rentals WHERE invoice_id = ? AND "
                "status = 'active'", (invoice_id,)).fetchone()
            if active_rental:
                raise ConflictError(
                    "This invoice belongs to an active rental; "
                    "return or cancel the rental first.")
            # Voiding an unpaid retail sale puts the stock back.
            sale = conn.execute(
                "SELECT * FROM sales WHERE invoice_id = ?",
                (invoice_id,)).fetchone()
            if sale and not sale["restocked"]:
                for line in conn.execute(
                        "SELECT * FROM sale_lines WHERE sale_id = ?",
                        (sale["id"],)):
                    conn.execute(
                        "UPDATE products SET stock_qty = "
                        "stock_qty + ? WHERE id = ?",
                        (line["qty"], line["product_id"]))
                conn.execute(
                    "UPDATE sales SET restocked = 1 WHERE id = ?",
                    (sale["id"],))
            conn.execute(
                "UPDATE invoices SET status = 'void', notes = ? "
                "WHERE id = ?",
                (optional_text(reason, "reason") or invoice["notes"],
                 invoice_id))
        return self.get_invoice(invoice_id)

    @staticmethod
    def _deposit_held(conn, invoice_id):
        """Net deposit liability currently held on an invoice:
        deposit_received minus deposit_refund movements."""
        row = conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM payments "
            "WHERE invoice_id = ? AND kind IN "
            "('deposit_received', 'deposit_refund')",
            (invoice_id,)).fetchone()
        return row[0]

    def record_payment(self, amount_cents, invoice_id=None,
                       enrollment_id=None, method="cash", paid_on=None,
                       notes=""):
        """Record a payment against an invoice or an enrollment
        (which resolves to the enrollment's tuition invoice).
        Overpayment is rejected; partial payments are welcome.

        On a rental invoice the deposit portion is a liability, not
        revenue: payments fill the deposit first (recorded as
        ``deposit_received``) and only the remainder is revenue
        (``payment``)."""
        amount_cents = require_positive_int(amount_cents,
                                            "amount_cents")
        method = require_choice(method, PAYMENT_METHODS, "method")
        paid = parse_date(paid_on) if paid_on else date.today()
        if paid > date.today():
            raise ValidationError(
                "paid_on is in the future; a payment cannot be "
                "recorded before it happens.")
        if invoice_id is None and enrollment_id is None:
            raise ValidationError(
                "Give invoice_id or enrollment_id for the payment.")
        with self.store.transaction() as conn:
            if enrollment_id is not None:
                enrollment = self._get_conn(
                    conn, "enrollments", enrollment_id, "enrollment")
                if invoice_id is None:
                    invoice_id = enrollment["invoice_id"]
                    if invoice_id is None:
                        raise ConflictError(
                            "Enrollment has no invoice to pay.")
                elif enrollment["invoice_id"] != invoice_id:
                    invoice = self._get_conn(conn, "invoices",
                                             invoice_id, "invoice")
                    if invoice["student_id"] != \
                            enrollment["student_id"]:
                        raise ValidationError(
                            "Invoice and enrollment belong to "
                            "different students.")
            invoice = self._get_conn(conn, "invoices", invoice_id,
                                     "invoice")
            if invoice["status"] == "void":
                raise ConflictError("Cannot pay a void invoice.")
            balance = invoice["total_cents"] - invoice["paid_cents"]
            if amount_cents > balance:
                raise ConflictError(
                    f"Payment {amount_cents} exceeds the outstanding "
                    f"balance {balance} on invoice {invoice_id}.")
            deposit_part = 0
            if invoice.get("deposit_cents"):
                held = self._deposit_held(conn, invoice_id)
                deposit_part = min(
                    amount_cents,
                    max(0, invoice["deposit_cents"] - held))
            payment_ids = []
            for kind, part in (("deposit_received", deposit_part),
                               ("payment",
                                amount_cents - deposit_part)):
                if part <= 0:
                    continue
                payment_ids.append(self._insert(conn, "payments", {
                    "invoice_id": invoice_id,
                    "enrollment_id": enrollment_id
                    or invoice["enrollment_id"],
                    "student_id": invoice["student_id"],
                    "kind": kind, "method": method,
                    "amount_cents": part,
                    "paid_on": paid.isoformat(),
                    "notes": optional_text(notes, "notes")}))
            new_paid = invoice["paid_cents"] + amount_cents
            conn.execute(
                "UPDATE invoices SET paid_cents = ?, status = ? "
                "WHERE id = ?",
                (new_paid,
                 "paid" if new_paid >= invoice["total_cents"]
                 else "open", invoice_id))
        rows = [self.get_payment(pid) for pid in payment_ids]
        if len(rows) == 1:
            return rows[0]
        result = dict(rows[0])
        result["amount_cents"] = amount_cents
        result["kind"] = "payment"
        result["payments"] = rows
        return result

    def record_refund(self, invoice_id, amount_cents, method="cash",
                      paid_on=None, notes=""):
        """Refund money paid on an invoice. On a rental invoice
        refunds come out of the rent portion first so the deposit
        stays held as security; only the excess is a
        ``deposit_refund`` liability movement. A full refund of a
        retail sale restocks its lines (once)."""
        amount_cents = require_positive_int(amount_cents,
                                            "amount_cents")
        method = require_choice(method, PAYMENT_METHODS, "method")
        paid = parse_date(paid_on) if paid_on else date.today()
        if paid > date.today():
            raise ValidationError(
                "paid_on is in the future; a refund cannot be "
                "recorded before it happens.")
        restocked = False
        with self.store.transaction() as conn:
            invoice = self._get_conn(conn, "invoices", invoice_id,
                                     "invoice")
            if invoice["status"] == "void":
                raise ConflictError("Cannot refund a void invoice.")
            if amount_cents > invoice["paid_cents"]:
                raise ConflictError(
                    f"Refund {amount_cents} exceeds the "
                    f"{invoice['paid_cents']} paid on invoice "
                    f"{invoice_id}.")
            deposit_part = 0
            if invoice.get("deposit_cents"):
                held = max(0, self._deposit_held(conn, invoice_id))
                rent_paid = max(0, invoice["paid_cents"] - held)
                deposit_part = max(0, amount_cents - rent_paid)
            payment_ids = []
            for kind, part in (("refund",
                                amount_cents - deposit_part),
                               ("deposit_refund", deposit_part)):
                if part <= 0:
                    continue
                payment_ids.append(self._insert(conn, "payments", {
                    "invoice_id": invoice_id,
                    "enrollment_id": invoice["enrollment_id"],
                    "student_id": invoice["student_id"],
                    "kind": kind, "method": method,
                    "amount_cents": -part,
                    "paid_on": paid.isoformat(),
                    "notes": optional_text(notes, "notes")}))
            new_paid = invoice["paid_cents"] - amount_cents
            conn.execute(
                "UPDATE invoices SET paid_cents = ?, status = ? "
                "WHERE id = ?",
                (new_paid,
                 "paid" if new_paid >= invoice["total_cents"]
                 and invoice["total_cents"] > 0 else "open",
                 invoice_id))
            if new_paid == 0 and invoice["kind"] == "retail":
                sale = conn.execute(
                    "SELECT * FROM sales WHERE invoice_id = ?",
                    (invoice_id,)).fetchone()
                if sale and not sale["restocked"]:
                    for line in conn.execute(
                            "SELECT * FROM sale_lines "
                            "WHERE sale_id = ?", (sale["id"],)):
                        conn.execute(
                            "UPDATE products SET stock_qty = "
                            "stock_qty + ? WHERE id = ?",
                            (line["qty"], line["product_id"]))
                    conn.execute(
                        "UPDATE sales SET restocked = 1 "
                        "WHERE id = ?", (sale["id"],))
                    restocked = True
        rows = [self.get_payment(pid) for pid in payment_ids]
        if len(rows) == 1:
            result = rows[0]
        else:
            result = dict(rows[0])
            result["amount_cents"] = -amount_cents
            result["kind"] = "refund"
            result["payments"] = rows
        if restocked:
            result["restocked"] = True
        return result

    def get_payment(self, payment_id):
        return self._get("payments", payment_id, "payment")

    def list_payments(self, student_id=None, enrollment_id=None,
                      invoice_id=None, start=None, end=None):
        sql = ("SELECT p.*, s.name AS student_name FROM payments p "
               "LEFT JOIN students s ON s.id = p.student_id WHERE 1 = 1")
        params = []
        if student_id:
            sql += " AND p.student_id = ?"
            params.append(require_positive_int(student_id, "student_id"))
        if enrollment_id:
            sql += " AND p.enrollment_id = ?"
            params.append(require_positive_int(
                enrollment_id, "enrollment_id"))
        if invoice_id:
            sql += " AND p.invoice_id = ?"
            params.append(require_positive_int(invoice_id, "invoice_id"))
        if start:
            sql += " AND p.paid_on >= ?"
            params.append(iso_date(start))
        if end:
            sql += " AND p.paid_on <= ?"
            params.append(iso_date(end))
        return self.store.query(sql + " ORDER BY p.paid_on, p.id",
                                params)

    def student_balance(self, student_id):
        student = self.get_student(student_id)
        rows = self.list_invoices(student_id=student_id, status="open")
        return {
            "student_id": student["id"], "student_name": student["name"],
            "open_invoices": len(rows),
            "balance_cents": sum(r["balance_cents"] for r in rows),
            "overdue_cents": sum(r["balance_cents"] for r in rows
                                 if r["overdue"]),
            "invoices": rows,
        }

    def outstanding_balances(self, as_of=None):
        """Every student with money outstanding, largest first."""
        rows = self.list_invoices(status="open", as_of=as_of)
        by_student = {}
        for row in rows:
            if row["balance_cents"] <= 0 or not row["student_id"]:
                continue
            entry = by_student.setdefault(row["student_id"], {
                "student_id": row["student_id"],
                "student_name": row.get("student_name", ""),
                "open_invoices": 0, "balance_cents": 0,
                "overdue_cents": 0, "oldest_due_on": row["due_on"]})
            entry["open_invoices"] += 1
            entry["balance_cents"] += row["balance_cents"]
            if row["overdue"]:
                entry["overdue_cents"] += row["balance_cents"]
            entry["oldest_due_on"] = min(entry["oldest_due_on"],
                                         row["due_on"])
        return sorted(by_student.values(),
                      key=lambda e: -e["balance_cents"])

    def overdue_invoices(self, as_of=None):
        return self.list_invoices(overdue_only=True, as_of=as_of)

    # -------------------------------------------------------------- practice
    def log_practice(self, student_id, minutes, practiced_on=None,
                     instrument=None, notes=""):
        minutes = require_positive_int(minutes, "minutes")
        if minutes > 1440:
            raise ValidationError(
                "Practice minutes in a day cannot exceed 1440.")
        student = self.get_student(student_id)
        if student["status"] == "left":
            raise ConflictError(
                "Practice cannot be logged for a student who has "
                "left.")
        day = parse_date(practiced_on) if practiced_on else date.today()
        if day > date.today():
            raise ValidationError("Practice cannot be logged in the "
                                  "future.")
        instrument = (normalize_instrument(instrument) if instrument
                      else student["instrument"])
        same_day = self.store.query_one(
            "SELECT COALESCE(SUM(minutes), 0) AS total FROM "
            "practice_logs WHERE student_id = ? AND practiced_on = ?",
            (student_id, day.isoformat()))["total"]
        if same_day + minutes > 1440:
            raise ValidationError(
                "Practice minutes in a day cannot exceed 1440 "
                f"across all instruments ({same_day} already "
                "logged that day).")
        try:
            log_id = self.store.execute(
                "INSERT INTO practice_logs (student_id, practiced_on, "
                "instrument, minutes, notes) VALUES (?, ?, ?, ?, ?)",
                (student_id, day.isoformat(), instrument, minutes,
                 optional_text(notes, "notes")))
        except sqlite3.IntegrityError:
            raise ConflictError(
                f"Practice for {instrument} on {day.isoformat()} is "
                "already logged; update that entry instead.")
        return self.store.query_one(
            "SELECT * FROM practice_logs WHERE id = ?", (log_id,))

    def update_practice(self, log_id, minutes=None, notes=None):
        row = self._get("practice_logs", log_id, "practice log")
        updates = {}
        if minutes is not None:
            minutes = require_positive_int(minutes, "minutes")
            if minutes > 1440:
                raise ValidationError(
                    "Practice minutes in a day cannot exceed 1440.")
            others = self.store.query_one(
                "SELECT COALESCE(SUM(minutes), 0) AS total FROM "
                "practice_logs WHERE student_id = ? AND "
                "practiced_on = ? AND id <> ?",
                (row["student_id"], row["practiced_on"],
                 row["id"]))["total"]
            if others + minutes > 1440:
                raise ValidationError(
                    "Practice minutes in a day cannot exceed 1440 "
                    "across all instruments.")
            updates["minutes"] = minutes
        if notes is not None:
            updates["notes"] = optional_text(notes, "notes")
        if updates:
            assignments = ", ".join(f"{k} = ?" for k in updates)
            self.store.execute(
                f"UPDATE practice_logs SET {assignments} WHERE id = ?",
                [*updates.values(), row["id"]])
        return self.store.query_one(
            "SELECT * FROM practice_logs WHERE id = ?", (log_id,))

    def delete_practice(self, log_id):
        row = self._get("practice_logs", log_id, "practice log")
        self.store.execute(
            "DELETE FROM practice_logs WHERE id = ?", (row["id"],))
        return {"deleted_practice_log_id": row["id"]}

    def list_practice(self, student_id=None, start=None, end=None):
        sql = ("SELECT p.*, s.name AS student_name FROM practice_logs p "
               "JOIN students s ON s.id = p.student_id WHERE 1 = 1")
        params = []
        if student_id:
            sql += " AND p.student_id = ?"
            params.append(require_positive_int(student_id, "student_id"))
        if start:
            sql += " AND p.practiced_on >= ?"
            params.append(iso_date(start))
        if end:
            sql += " AND p.practiced_on <= ?"
            params.append(iso_date(end))
        return self.store.query(
            sql + " ORDER BY p.practiced_on DESC, p.id DESC", params)

    # --------------------------------------------------------------- rentals
    def add_rental_instrument(self, name, instrument="violin", serial="",
                              condition="good", deposit_cents=0,
                              rent_cents=0, status="available",
                              notes=""):
        name = require_text(name, "name", 160)
        instrument = normalize_instrument(instrument)
        status = require_choice(status, INSTRUMENT_STATUSES, "status")
        if status == "rented":
            raise ValidationError(
                "A new instrument cannot start as rented; rent it "
                "to a student instead.")
        values = (name, instrument,
                  optional_text(serial, "serial", 80),
                  optional_text(condition, "condition", 80) or "good",
                  require_nonnegative_int(deposit_cents, "deposit_cents"),
                  require_nonnegative_int(rent_cents, "rent_cents"),
                  status, optional_text(notes, "notes"))
        try:
            instrument_id = self.store.execute(
                "INSERT INTO rental_instruments (name, instrument, "
                "serial, condition, deposit_cents, rent_cents, status, "
                "notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", values)
        except sqlite3.IntegrityError:
            raise ConflictError(
                f"An instrument with serial {serial} already exists.")
        return self.get_rental_instrument(instrument_id)

    def get_rental_instrument(self, instrument_id):
        return self._get("rental_instruments", instrument_id,
                         "rental instrument")

    def list_rental_instruments(self, status=None, instrument=None):
        sql = "SELECT * FROM rental_instruments WHERE 1 = 1"
        params = []
        if status:
            sql += " AND status = ?"
            params.append(require_choice(
                status, INSTRUMENT_STATUSES, "status"))
        if instrument:
            sql += " AND instrument = ?"
            params.append(normalize_instrument(instrument))
        return self.store.query(sql + " ORDER BY instrument, name, id",
                                params)

    def set_rental_instrument_status(self, instrument_id, status):
        status = require_choice(status, INSTRUMENT_STATUSES, "status")
        item = self.get_rental_instrument(instrument_id)
        if item["status"] == "rented" and status != "rented":
            raise ConflictError(
                "Instrument is out on rental; return it first.")
        if status == "rented":
            raise ValidationError(
                "Use rent_instrument to mark an instrument rented.")
        self.store.execute(
            "UPDATE rental_instruments SET status = ? WHERE id = ?",
            (status, instrument_id))
        return self.get_rental_instrument(instrument_id)

    def rent_instrument(self, instrument_id, student_id, rented_on=None,
                        due_on=None, rent_cents=None, deposit_cents=None,
                        paid_cents=0, method="cash", notes=""):
        """Rent an instrument out.

        One invoice carries rent + deposit, with the deposit portion
        tracked separately (``invoices.deposit_cents``) as a
        liability, never as revenue. Money taken at the desk fills
        the deposit first (``deposit_received`` movement) and only
        the remainder is rent revenue, so the deposit actually held
        is always known and a refund can never exceed it.
        """
        paid_cents = require_nonnegative_int(paid_cents, "paid_cents")
        method = require_choice(method, PAYMENT_METHODS, "method")
        rented = parse_date(rented_on) if rented_on else date.today()
        due = parse_date(due_on) if due_on else rented + timedelta(days=30)
        if due < rented:
            raise ValidationError("due_on is before rented_on.")
        with self.store.transaction() as conn:
            item = self._get_conn(conn, "rental_instruments",
                                  instrument_id, "rental instrument")
            student = self._get_conn(conn, "students", student_id,
                                     "student")
            if student["status"] != "active":
                raise ConflictError(
                    f"A {student['status']} student cannot rent an "
                    "instrument.")
            if item["status"] != "available":
                raise ConflictError(
                    f"Instrument {item['name']} is {item['status']} "
                    "and cannot be rented.")
            rent = (item["rent_cents"] if rent_cents is None
                    else require_nonnegative_int(rent_cents,
                                                 "rent_cents"))
            deposit = (item["deposit_cents"] if deposit_cents is None
                       else require_nonnegative_int(deposit_cents,
                                                    "deposit_cents"))
            total = rent + deposit
            if paid_cents > total:
                raise ConflictError(
                    "Paid amount exceeds rent + deposit.")
            deposit_paid = min(paid_cents, deposit)
            rent_paid = paid_cents - deposit_paid
            invoice_id = self._insert(conn, "invoices", {
                "student_id": student_id, "kind": "rental",
                "status": "open" if total > paid_cents else "paid",
                "issued_on": rented.isoformat(),
                "due_on": rented.isoformat(), "total_cents": total,
                "paid_cents": paid_cents, "deposit_cents": deposit,
                "description": (f"Rental of {item['name']} "
                                f"(rent {rent} + deposit {deposit})")})
            rental_id = self._insert(conn, "rentals", {
                "instrument_id": instrument_id, "student_id": student_id,
                "rented_on": rented.isoformat(),
                "due_on": due.isoformat(), "deposit_cents": deposit,
                "rent_cents": rent, "status": "active",
                "deposit_paid_cents": deposit_paid,
                "condition_out": item["condition"],
                "invoice_id": invoice_id,
                "notes": optional_text(notes, "notes")})
            conn.execute(
                "UPDATE rental_instruments SET status = 'rented' "
                "WHERE id = ?", (instrument_id,))
            for kind, part, note in (
                    ("deposit_received", deposit_paid,
                     "rental deposit received (liability)"),
                    ("payment", rent_paid, "rental desk payment")):
                if part:
                    conn.execute(
                        "INSERT INTO payments (invoice_id, "
                        "student_id, kind, method, amount_cents, "
                        "paid_on, notes) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (invoice_id, student_id, kind, method, part,
                         rented.isoformat(), note))
        return self.get_rental(rental_id)

    def get_rental(self, rental_id, as_of=None):
        rental = self._get("rentals", rental_id, "rental")
        ref = parse_date(as_of) if as_of else date.today()
        rental["overdue"] = (rental["status"] == "active"
                             and rental["due_on"] < ref.isoformat())
        rental["late_days"] = (
            rental_late_days(rental["due_on"], ref)
            if rental["status"] == "active" else
            rental_late_days(rental["due_on"], rental["returned_on"])
            if rental["returned_on"] else 0)
        item = self.store.query_one(
            "SELECT name, instrument, serial FROM rental_instruments "
            "WHERE id = ?", (rental["instrument_id"],))
        rental["instrument_name"] = item["name"] if item else ""
        student = self.store.query_one(
            "SELECT name FROM students WHERE id = ?",
            (rental["student_id"],))
        rental["student_name"] = student["name"] if student else ""
        if rental["invoice_id"]:
            invoice = self.store.query_one(
                "SELECT total_cents, paid_cents, deposit_cents, "
                "status FROM invoices WHERE id = ?",
                (rental["invoice_id"],))
            if invoice:
                rental["invoice_total_cents"] = invoice["total_cents"]
                rental["invoice_paid_cents"] = invoice["paid_cents"]
                rental["invoice_balance_cents"] = (
                    invoice["total_cents"] - invoice["paid_cents"])
                rental["deposit_held_cents"] = (
                    self._deposit_held(self.store.conn,
                                       rental["invoice_id"])
                    if rental["status"] == "active" else 0)
        return rental

    def list_rentals(self, student_id=None, status=None,
                     overdue_only=False, as_of=None):
        sql = ("SELECT r.*, i.name AS instrument_name, "
               "s.name AS student_name FROM rentals r "
               "JOIN rental_instruments i ON i.id = r.instrument_id "
               "JOIN students s ON s.id = r.student_id WHERE 1 = 1")
        params = []
        if student_id:
            sql += " AND r.student_id = ?"
            params.append(require_positive_int(student_id, "student_id"))
        if status:
            sql += " AND r.status = ?"
            params.append(require_choice(status, RENTAL_STATUSES,
                                         "status"))
        rows = self.store.query(sql + " ORDER BY r.due_on, r.id", params)
        ref = (parse_date(as_of) if as_of else date.today()).isoformat()
        result = []
        for row in rows:
            row["overdue"] = (row["status"] == "active"
                              and row["due_on"] < ref)
            if overdue_only and not row["overdue"]:
                continue
            result.append(row)
        return result

    def return_instrument(self, rental_id, returned_on=None,
                          condition_in="", damage_fee_cents=0,
                          late_fee_cents=None, notes="",
                          method="cash"):
        """Return a rental and settle the deposit as a liability.

        Late/damage deductions are charged against the deposit
        actually held: the applied part becomes revenue
        (``deposit_applied`` movement), any remainder of the held
        deposit is refunded (``deposit_refund`` movement, never
        more than was paid in), and deductions beyond the held
        deposit are invoiced as a fee. The rental invoice is
        restated to rent + applied deductions, so invoiced and
        cash revenue reconcile with the money actually kept.
        """
        damage_fee_cents = require_nonnegative_int(
            damage_fee_cents, "damage_fee_cents")
        method = require_choice(method, PAYMENT_METHODS, "method")
        returned = (parse_date(returned_on) if returned_on
                    else date.today())
        if returned > date.today():
            raise ValidationError("returned_on is in the future.")
        condition_in = optional_text(condition_in, "condition_in", 80)
        with self.store.transaction() as conn:
            rental = self._get_conn(conn, "rentals", rental_id,
                                    "rental")
            if rental["status"] != "active":
                raise ConflictError(
                    f"Rental is {rental['status']}; it cannot be "
                    "returned again.")
            if returned.isoformat() < rental["rented_on"]:
                raise ValidationError(
                    "returned_on is before rented_on.")
            item = self._get_conn(conn, "rental_instruments",
                                  rental["instrument_id"],
                                  "rental instrument")
            invoice = self._get_conn(conn, "invoices",
                                     rental["invoice_id"], "invoice") \
                if rental["invoice_id"] else None
            late_days = rental_late_days(rental["due_on"], returned)
            if late_fee_cents is None:
                per_day = self._setting_int(
                    self.get_settings(),
                    "rental_late_fee_cents_per_day")
                late_fee = late_days * per_day
            else:
                late_fee = require_nonnegative_int(
                    late_fee_cents, "late_fee_cents")
            deductions = late_fee + damage_fee_cents
            held = (max(0, self._deposit_held(conn, invoice["id"]))
                    if invoice else 0)
            applied = min(deductions, held)
            refund = held - applied
            excess = deductions - applied
            fee_invoice_id = None
            if excess > 0:
                fee_invoice_id = self._insert(conn, "invoices", {
                    "student_id": rental["student_id"], "kind": "fee",
                    "status": "open",
                    "issued_on": returned.isoformat(),
                    "due_on": returned.isoformat(),
                    "total_cents": excess, "paid_cents": 0,
                    "description": (
                        f"Rental late/damage charges beyond the "
                        f"deposit held for rental {rental_id}")})
            if invoice:
                rent_paid = max(0, invoice["paid_cents"] - held)
                if applied:
                    conn.execute(
                        "INSERT INTO payments (invoice_id, "
                        "student_id, kind, method, amount_cents, "
                        "paid_on, notes) VALUES (?, ?, "
                        "'deposit_applied', ?, ?, ?, ?)",
                        (invoice["id"], rental["student_id"], method,
                         applied, returned.isoformat(),
                         "deposit applied to late/damage charges"))
                if refund:
                    conn.execute(
                        "INSERT INTO payments (invoice_id, "
                        "student_id, kind, method, amount_cents, "
                        "paid_on, notes) VALUES (?, ?, "
                        "'deposit_refund', ?, ?, ?, ?)",
                        (invoice["id"], rental["student_id"], method,
                         -refund, returned.isoformat(),
                         "deposit refunded on return"))
                new_total = rental["rent_cents"] + applied
                new_paid = rent_paid + applied
                conn.execute(
                    "UPDATE invoices SET total_cents = ?, "
                    "paid_cents = ?, deposit_cents = 0, status = ? "
                    "WHERE id = ?",
                    (new_total, new_paid,
                     "paid" if new_paid >= new_total else "open",
                     invoice["id"]))
            conn.execute(
                "UPDATE rentals SET status = 'returned', "
                "returned_on = ?, late_fee_cents = ?, "
                "damage_fee_cents = ?, deposit_refund_cents = ?, "
                "deposit_paid_cents = ?, "
                "deposit_applied_cents = ?, condition_in = ?, "
                "notes = ? WHERE id = ?",
                (returned.isoformat(), late_fee, damage_fee_cents,
                 refund, held, applied, condition_in,
                 optional_text(notes, "notes") or rental["notes"],
                 rental_id))
            conn.execute(
                "UPDATE rental_instruments SET status = 'available', "
                "condition = ? WHERE id = ?",
                (condition_in or item["condition"],
                 rental["instrument_id"]))
        result = self.get_rental(rental_id)
        result["fee_invoice_id"] = fee_invoice_id
        return result

    def cancel_rental(self, rental_id, cancelled_on=None,
                      method="cash", notes=""):
        """Cancel an active rental (desk mistake / never taken):
        the held deposit and any rent paid are refunded in full as
        recorded movements, the invoice is voided at zero, and the
        instrument becomes available again."""
        method = require_choice(method, PAYMENT_METHODS, "method")
        cancelled = (parse_date(cancelled_on) if cancelled_on
                     else date.today())
        if cancelled > date.today():
            raise ValidationError("cancelled_on is in the future.")
        with self.store.transaction() as conn:
            rental = self._get_conn(conn, "rentals", rental_id,
                                    "rental")
            if rental["status"] != "active":
                raise ConflictError(
                    f"Rental is {rental['status']}; only an active "
                    "rental can be cancelled.")
            invoice = self._get_conn(conn, "invoices",
                                     rental["invoice_id"], "invoice") \
                if rental["invoice_id"] else None
            held = (max(0, self._deposit_held(conn, invoice["id"]))
                    if invoice else 0)
            rent_paid = (max(0, invoice["paid_cents"] - held)
                         if invoice else 0)
            if invoice:
                for kind, part, note in (
                        ("deposit_refund", held,
                         "deposit refunded on rental cancellation"),
                        ("refund", rent_paid,
                         "rent refunded on rental cancellation")):
                    if part:
                        conn.execute(
                            "INSERT INTO payments (invoice_id, "
                            "student_id, kind, method, "
                            "amount_cents, paid_on, notes) VALUES "
                            "(?, ?, ?, ?, ?, ?, ?)",
                            (invoice["id"], rental["student_id"],
                             kind, method, -part,
                             cancelled.isoformat(), note))
                conn.execute(
                    "UPDATE invoices SET total_cents = 0, "
                    "paid_cents = 0, deposit_cents = 0, "
                    "status = 'void' WHERE id = ?", (invoice["id"],))
            conn.execute(
                "UPDATE rentals SET status = 'cancelled', "
                "returned_on = ?, deposit_refund_cents = ?, "
                "deposit_paid_cents = ?, notes = ? WHERE id = ?",
                (cancelled.isoformat(), held, held,
                 optional_text(notes, "notes") or rental["notes"],
                 rental_id))
            conn.execute(
                "UPDATE rental_instruments SET status = 'available' "
                "WHERE id = ?", (rental["instrument_id"],))
        return self.get_rental(rental_id)

    def overdue_rentals(self, as_of=None):
        return self.list_rentals(overdue_only=True, as_of=as_of)

    # ----------------------------------------------------------------- sales
    def add_product(self, name, price_cents=0, sku="", category="accessory",
                    cost_cents=0, stock_qty=0, low_stock_qty=0,
                    notes="", active=True):
        name = require_text(name, "name", 160)
        values = (name, optional_text(sku, "sku", 80),
                  optional_text(category, "category", 60) or "accessory",
                  require_nonnegative_int(price_cents, "price_cents"),
                  require_nonnegative_int(cost_cents, "cost_cents"),
                  require_nonnegative_int(stock_qty, "stock_qty"),
                  require_nonnegative_int(low_stock_qty, "low_stock_qty"),
                  optional_text(notes, "notes"),
                  _bool_int(active, "active"))
        try:
            product_id = self.store.execute(
                "INSERT INTO products (name, sku, category, "
                "price_cents, cost_cents, stock_qty, low_stock_qty, "
                "notes, active) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values)
        except sqlite3.IntegrityError:
            raise ConflictError(f"A product with SKU {sku} already exists.")
        return self.get_product(product_id)

    def get_product(self, product_id):
        return self._get("products", product_id, "product")

    def list_products(self, active_only=False, low_stock_only=False):
        rows = self.store.query(
            "SELECT * FROM products"
            + (" WHERE active = 1" if active_only else "")
            + " ORDER BY category, name, id")
        if low_stock_only:
            rows = [r for r in rows
                    if r["stock_qty"] <= r["low_stock_qty"]]
        return rows

    def update_product(self, product_id, **fields):
        product = self.get_product(product_id)
        allowed = {"name", "sku", "category", "price_cents",
                   "cost_cents", "low_stock_qty", "notes", "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown product fields: {sorted(unknown)} "
                "(use adjust_stock for stock_qty).")
        updates = {}
        for key, value in fields.items():
            if key == "name":
                updates[key] = require_text(value, "name", 160)
            elif key in ("price_cents", "cost_cents", "low_stock_qty"):
                updates[key] = require_nonnegative_int(value, key)
            elif key == "active":
                updates[key] = _bool_int(value, "active")
            else:
                updates[key] = optional_text(value, key)
        if updates:
            assignments = ", ".join(f"{k} = ?" for k in updates)
            try:
                self.store.execute(
                    f"UPDATE products SET {assignments} WHERE id = ?",
                    [*updates.values(), product["id"]])
            except sqlite3.IntegrityError:
                raise ConflictError(
                    "A product with that SKU already exists.")
        return self.get_product(product_id)

    def adjust_stock(self, product_id, delta, reason=""):
        delta = require_int(delta, "delta")
        if delta == 0:
            raise ValidationError("delta must not be zero.")
        with self.store.transaction() as conn:
            product = self._get_conn(conn, "products", product_id,
                                     "product")
            new_qty = product["stock_qty"] + delta
            if new_qty < 0:
                raise ConflictError(
                    f"Stock cannot go negative ({product['stock_qty']} "
                    f"in stock, delta {delta}).")
            conn.execute(
                "UPDATE products SET stock_qty = ? WHERE id = ?",
                (new_qty, product_id))
        result = self.get_product(product_id)
        result["adjustment_reason"] = optional_text(reason, "reason")
        return result

    def sell_accessories(self, items, student_id=None, sold_on=None,
                         paid_cents=None, method="cash", notes=""):
        """Sell accessories. ``items`` is a list of dicts
        {product_id, qty} or (product_id, qty) pairs. Stock is
        decremented atomically and can never go negative. By default
        the sale is paid in full at the desk; pass a smaller
        paid_cents to leave a balance on the invoice."""
        if not items:
            raise ValidationError("A sale needs at least one item.")
        method = require_choice(method, PAYMENT_METHODS, "method")
        sold = parse_date(sold_on) if sold_on else date.today()
        if sold > date.today():
            raise ValidationError("sold_on is in the future.")
        normalized = []
        seen = set()
        for item in items:
            if isinstance(item, dict):
                product_id, qty = item.get("product_id"), item.get("qty", 1)
            else:
                product_id, qty = item[0], item[1]
            product_id = require_positive_int(product_id, "product_id")
            qty = require_positive_int(qty, "qty")
            if product_id in seen:
                raise ValidationError(
                    "The same product appears twice; combine quantities.")
            seen.add(product_id)
            normalized.append((product_id, qty))
        with self.store.transaction() as conn:
            student = None
            if student_id is not None:
                student = self._get_conn(conn, "students", student_id,
                                         "student")
            lines = []
            total = 0
            for product_id, qty in normalized:
                product = self._get_conn(conn, "products", product_id,
                                         "product")
                if not product["active"]:
                    raise ConflictError(
                        f"Product {product['name']} is inactive.")
                if qty > product["stock_qty"]:
                    raise ConflictError(
                        f"Only {product['stock_qty']} of "
                        f"{product['name']} in stock; cannot sell {qty}.")
                line_total = qty * product["price_cents"]
                total += line_total
                lines.append((product, qty, line_total))
            paid = total if paid_cents is None else \
                require_nonnegative_int(paid_cents, "paid_cents")
            if paid > total:
                raise ConflictError("Paid amount exceeds the sale total.")
            if paid < total and student_id is None:
                raise ValidationError(
                    "An unpaid balance needs a student to bill.")
            if paid < total and student is not None and \
                    student["status"] == "left":
                raise ConflictError(
                    "A student who has left cannot buy on credit; "
                    "take payment in full.")
            invoice_id = self._insert(conn, "invoices", {
                "student_id": student_id, "kind": "retail",
                "status": "paid" if paid >= total else "open",
                "issued_on": sold.isoformat(),
                "due_on": sold.isoformat(), "total_cents": total,
                "paid_cents": paid,
                "description": "Accessory sale: " + ", ".join(
                    f"{qty} x {p['name']}" for p, qty, _ in lines)})
            sale_id = self._insert(conn, "sales", {
                "student_id": student_id, "sold_on": sold.isoformat(),
                "total_cents": total, "invoice_id": invoice_id,
                "notes": optional_text(notes, "notes")})
            for product, qty, line_total in lines:
                conn.execute(
                    "INSERT INTO sale_lines (sale_id, product_id, qty, "
                    "unit_price_cents, line_total_cents) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (sale_id, product["id"], qty,
                     product["price_cents"], line_total))
                cur = conn.execute(
                    "UPDATE products SET stock_qty = stock_qty - ? "
                    "WHERE id = ? AND stock_qty >= ?",
                    (qty, product["id"], qty))
                if cur.rowcount != 1:
                    raise ConflictError(
                        f"Insufficient stock for {product['name']}.")
            if paid:
                conn.execute(
                    "INSERT INTO payments (invoice_id, student_id, "
                    "kind, method, amount_cents, paid_on, notes) "
                    "VALUES (?, ?, 'payment', ?, ?, ?, 'accessory sale')",
                    (invoice_id, student_id, method, paid,
                     sold.isoformat()))
        return self.get_sale(sale_id)

    def get_sale(self, sale_id):
        sale = self._get("sales", sale_id, "sale")
        sale["lines"] = self.store.query(
            "SELECT sl.*, p.name AS product_name, p.sku FROM "
            "sale_lines sl JOIN products p ON p.id = sl.product_id "
            "WHERE sl.sale_id = ? ORDER BY sl.id", (sale_id,))
        return sale

    def list_sales(self, student_id=None, start=None, end=None):
        sql = "SELECT * FROM sales WHERE 1 = 1"
        params = []
        if student_id:
            sql += " AND student_id = ?"
            params.append(require_positive_int(student_id, "student_id"))
        if start:
            sql += " AND sold_on >= ?"
            params.append(iso_date(start))
        if end:
            sql += " AND sold_on <= ?"
            params.append(iso_date(end))
        rows = self.store.query(sql + " ORDER BY sold_on DESC, id DESC",
                                params)
        for row in rows:
            row["lines"] = self.store.query(
                "SELECT sl.*, p.name AS product_name FROM sale_lines sl "
                "JOIN products p ON p.id = sl.product_id "
                "WHERE sl.sale_id = ?", (row["id"],))
        return rows

    # ------------------------------------------------------- backup & demo
    SNAPSHOT_VERSION = 2
    _SUPPORTED_SNAPSHOT_VERSIONS = (1, 2)

    def backup(self):
        """Whole-database JSON snapshot (dict, ready to serialize),
        dumped inside one read transaction."""
        return {"app": "musicdesk-pro",
                "version": self.SNAPSHOT_VERSION,
                "exported_at": datetime.now().isoformat(
                    timespec="seconds"),
                "tables": self.store.dump_all()}

    def restore(self, snapshot):
        """Restore a complete snapshot. Version, completeness and
        every value are validated before anything is replaced; a
        corrupt or partial snapshot leaves existing data intact."""
        if isinstance(snapshot, (str, bytes)):
            try:
                snapshot = json.loads(snapshot)
            except (ValueError, TypeError):
                raise ValidationError("Snapshot is not valid JSON.")
        if not isinstance(snapshot, dict) or "tables" not in snapshot:
            raise ValidationError(
                "Snapshot must be an object with a 'tables' key.")
        if snapshot.get("app") not in (None, "musicdesk-pro"):
            raise ValidationError(
                "Snapshot was not produced by MusicDesk Pro.")
        version = snapshot.get("version")
        if version not in self._SUPPORTED_SNAPSHOT_VERSIONS:
            raise ValidationError(
                f"Unsupported snapshot version {version!r}; this "
                f"version of MusicDesk Pro restores versions "
                f"{self._SUPPORTED_SNAPSHOT_VERSIONS}.")
        self.store.replace_all(snapshot["tables"])
        return {"restored_tables": sorted(snapshot["tables"].keys()),
                "version": version}

    def seed_demo(self, data=None, base_date=None):
        """Load fictional demo data. Refuses to run twice."""
        if self.store.query_one("SELECT id FROM students LIMIT 1"):
            raise ConflictError(
                "Demo data was already loaded (students exist).")
        base = parse_date(base_date) if base_date else date.today()
        data = data or {}
        created = {"teachers": {}, "rooms": {}, "plans": {},
                   "students": {}, "products": {},
                   "rental_instruments": {}}
        teachers = data.get("teachers") or [
            {"key": "maya", "name": "Maya Levi",
             "instruments": ["piano", "theory"],
             "hourly_rate_cents": 12000, "email": "maya@example.com"},
            {"key": "tom", "name": "Tom Azulay",
             "instruments": ["guitar", "bass"],
             "hourly_rate_cents": 10000, "email": "tom@example.com"},
            {"key": "noa", "name": "Noa Bar",
             "instruments": ["violin", "viola"],
             "hourly_rate_cents": 11000, "email": "noa@example.com"},
        ]
        for spec in teachers:
            spec = dict(spec)
            key = spec.pop("key", spec["name"])
            created["teachers"][key] = self.add_teacher(**spec)["id"]
        rooms = data.get("rooms") or [
            {"key": "studio1", "name": "Studio 1", "capacity": 4,
             "has_piano": True, "features": "upright piano, whiteboard"},
            {"key": "studio2", "name": "Studio 2", "capacity": 2,
             "has_piano": False, "features": "amplifier, music stands"},
            {"key": "hall", "name": "Recital Hall", "capacity": 20,
             "has_piano": True, "has_drums": True,
             "features": "grand piano, drum kit"},
        ]
        for spec in rooms:
            spec = dict(spec)
            key = spec.pop("key", spec["name"])
            created["rooms"][key] = self.add_room(**spec)["id"]
        plans = data.get("plans") or [
            {"key": "pack10", "name": "10-lesson pack", "kind": "pack",
             "lessons_included": 10, "price_cents": 150000,
             "validity_days": 120, "lesson_minutes": 45},
            {"key": "monthly4", "name": "Monthly plan (4 lessons)",
             "kind": "monthly", "lessons_included": 4,
             "price_cents": 64000, "validity_days": 31,
             "lesson_minutes": 45},
            {"key": "trial", "name": "Trial lesson", "kind": "trial",
             "lessons_included": 1, "price_cents": 5000,
             "validity_days": 30, "lesson_minutes": 30},
        ]
        for spec in plans:
            spec = dict(spec)
            key = spec.pop("key", spec["name"])
            created["plans"][key] = self.add_plan(**spec)["id"]
        students = data.get("students") or [
            {"key": "dana", "name": "Dana Levi", "instrument": "piano",
             "level": "intermediate", "guardian_name": "Ruth Levi",
             "guardian_phone": "050-1111111",
             "guardian_email": "ruth@example.com"},
            {"key": "omar", "name": "Omar Haddad", "instrument": "guitar",
             "level": "beginner", "guardian_name": "Lina Haddad",
             "guardian_phone": "050-2222222"},
            {"key": "yael", "name": "Yael Cohen", "instrument": "violin",
             "level": "advanced", "guardian_name": "Adam Cohen",
             "guardian_phone": "050-3333333"},
            {"key": "mike", "name": "Mike Rosen", "instrument": "piano",
             "level": "beginner", "guardian_phone": "050-4444444"},
        ]
        for spec in students:
            spec = dict(spec)
            key = spec.pop("key", spec["name"])
            created["students"][key] = self.add_student(**spec)["id"]
        products = data.get("products") or [
            {"key": "strings", "name": "Guitar strings set",
             "sku": "ACC-STR", "price_cents": 4500, "stock_qty": 20,
             "low_stock_qty": 5},
            {"key": "rosin", "name": "Violin rosin", "sku": "ACC-ROS",
             "price_cents": 2500, "stock_qty": 15, "low_stock_qty": 4},
            {"key": "metronome", "name": "Metronome", "sku": "ACC-MET",
             "price_cents": 7900, "stock_qty": 8, "low_stock_qty": 2},
            {"key": "notebook", "name": "Practice notebook",
             "sku": "ACC-NB", "price_cents": 1500, "stock_qty": 40,
             "low_stock_qty": 10},
        ]
        for spec in products:
            spec = dict(spec)
            key = spec.pop("key", spec["name"])
            created["products"][key] = self.add_product(**spec)["id"]
        rentals = data.get("rental_instruments") or [
            {"key": "violin1", "name": "Violin 3/4 #1",
             "instrument": "violin", "serial": "VN-1001",
             "deposit_cents": 30000, "rent_cents": 8000},
            {"key": "guitar1", "name": "Classical guitar #1",
             "instrument": "guitar", "serial": "GT-2001",
             "deposit_cents": 25000, "rent_cents": 7000},
        ]
        for spec in rentals:
            spec = dict(spec)
            key = spec.pop("key", spec["name"])
            created["rental_instruments"][key] = \
                self.add_rental_instrument(**spec)["id"]
        # Enrollments, a recurring slot with generated lessons, a
        # payment and practice entries so every screen has content.
        enrollments = {}
        for student_key, plan_key in (("dana", "pack10"),
                                      ("omar", "monthly4"),
                                      ("yael", "pack10"),
                                      ("mike", "trial")):
            if student_key in created["students"] and \
                    plan_key in created["plans"]:
                enrollment = self.enroll(
                    created["students"][student_key],
                    created["plans"][plan_key], starts_on=base)
                enrollments[student_key] = enrollment["id"]
        created["enrollments"] = enrollments
        if "dana" in enrollments:
            self.record_payment(
                75000, enrollment_id=enrollments["dana"],
                method="card", paid_on=base,
                notes="demo partial payment")
            slot = self.add_recurring_slot(
                created["teachers"]["maya"], base.weekday(),
                "16:00", "16:45",
                student_ids=[created["students"]["dana"]],
                enrollments={created["students"]["dana"]:
                             enrollments["dana"]},
                room_id=created["rooms"]["studio1"],
                instrument="piano", title="Dana weekly piano")
            created["recurring_slot_id"] = slot["id"]
            generated = self.generate_lessons(
                slot["id"], base, base + timedelta(days=27))
            created["generated_lesson_ids"] = \
                generated["created_lesson_ids"]
            self.log_practice(created["students"]["dana"], 35,
                              practiced_on=base, instrument="piano",
                              notes="scales and Chopin prelude")
        return created
