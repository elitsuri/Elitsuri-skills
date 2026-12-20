"""Business services for DanceDesk Pro.

Every mutating operation runs in one ``BEGIN IMMEDIATE`` transaction
-- including its validation reads, via the ``_mutating`` decorator --
so two terminals on the same database cannot interleave the checks
and the write of a booking, payment or costume loan, and a rejected
operation never leaves half-applied state behind. Money is integer
cents everywhere; deposits are tracked separately from revenue and
are never counted as income.

Time rules use an injectable clock (wall clock by default; tests pin
it): classes that have already started cannot be booked or
waitlisted, present/late/absent attendance cannot be marked before
the class starts (excused may be reported in advance), and a class
cannot be completed before it ends.
"""
from __future__ import annotations

import functools
from datetime import date, datetime, timedelta

from .domain import (
    ATTENDANCE_STATUSES, ENROLLMENT_STATUSES, FLOOR_TYPES,
    INVOICE_KINDS, LEVELS, PAYMENT_METHODS, PLAN_KINDS, SESSION_KINDS,
    STUDENT_STATUSES, age_on, cancellation_outcome, floor_is_safe_for,
    fmt_datetime, normalize_styles, optional_email, optional_text,
    overlaps, parse_date, parse_datetime, parse_time, require_bool,
    require_choice, require_int, require_nonnegative_int,
    require_positive_int, require_style, require_text, validate_setting,
)
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


def _now_text(now=None):
    if now is None:
        return datetime.now().replace(microsecond=0).isoformat(
            timespec="seconds")
    return fmt_datetime(now)


def _today_text(today=None):
    return parse_date(today or date.today()).isoformat()


def _mutating(method):
    """Run a mutating method inside one BEGIN IMMEDIATE transaction,
    validation reads included, so concurrent terminals serialize on
    the whole check-and-write sequence (not just the insert)."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.store.write():
            return method(self, *args, **kwargs)
    return wrapper


class DanceService:
    def __init__(self, store_or_path="dancedesk.db", clock=None):
        """``clock`` is an optional callable returning the current
        naive local datetime (defaults to the wall clock)."""
        self.store = (store_or_path if isinstance(store_or_path, Store)
                      else Store(store_or_path))
        self._clock = clock

    def _now_dt(self, now=None):
        if now is not None:
            return parse_datetime(now)
        if self._clock is not None:
            return parse_datetime(self._clock())
        return datetime.now().replace(microsecond=0)

    def _today(self, today=None):
        if today is not None:
            return parse_date(today)
        return self._now_dt().date()

    def _setting_int(self, key):
        raw = self.store.settings()[key]
        try:
            return int(raw)
        except (TypeError, ValueError):
            raise ValidationError(
                f"Setting {key} has an invalid value {raw!r}; "
                "fix it with set-setting.") from None

    def close(self):
        self.store.close()

    # ------------------------------------------------------------- lookup
    def _get(self, table, row_id, label):
        row_id = require_positive_int(row_id, f"{label}_id")
        row = self.store.one(f"SELECT * FROM {table} WHERE id = ?",
                             (row_id,))
        if row is None:
            raise NotFoundError(f"{label} {row_id} not found.")
        return row

    def get_student(self, student_id):
        row = self._get("students", student_id, "student")
        row["styles"] = [r["style"] for r in self.store.all(
            "SELECT style FROM student_styles WHERE student_id = ? "
            "ORDER BY style", (row["id"],))]
        row["waiver_signed"] = bool(row["waiver_signed"])
        return row

    def get_instructor(self, instructor_id):
        row = self._get("instructors", instructor_id, "instructor")
        row["styles"] = [r["style"] for r in self.store.all(
            "SELECT style FROM instructor_styles "
            "WHERE instructor_id = ? ORDER BY style", (row["id"],))]
        row["active"] = bool(row["active"])
        return row

    def get_studio(self, studio_id):
        row = self._get("studios", studio_id, "studio")
        for key in ("has_mirrors", "has_barre", "active"):
            row[key] = bool(row[key])
        return row

    def get_plan(self, plan_id):
        row = self._get("plans", plan_id, "plan")
        row["active"] = bool(row["active"])
        return row

    def get_enrollment(self, enrollment_id):
        row = self._get("enrollments", enrollment_id, "enrollment")
        row["credits_remaining"] = self._credits_remaining(row)
        row["unlimited"] = row["credits_total"] == 0
        return row

    def get_session(self, session_id):
        row = self._get("class_sessions", session_id, "class session")
        row["is_pointe"] = bool(row["is_pointe"])
        row["booked_count"] = self.store.scalar(
            "SELECT COUNT(*) FROM bookings WHERE session_id = ? "
            "AND status = 'booked'", (row["id"],))
        row["waitlist_count"] = self.store.scalar(
            "SELECT COUNT(*) FROM waitlist WHERE session_id = ? "
            "AND status = 'waiting'", (row["id"],))
        return row

    def get_booking(self, booking_id):
        return self._get("bookings", booking_id, "booking")

    def get_invoice(self, invoice_id):
        row = self._get("invoices", invoice_id, "invoice")
        row["paid_cents"] = self._invoice_paid(row["id"])
        row["refundable_cents"] = self._invoice_refundable(row["id"])
        row["balance_cents"] = (0 if row["status"] in
                                ("void", "written_off")
                                else row["amount_cents"]
                                - row["paid_cents"])
        return row

    def get_makeup(self, makeup_id):
        return self._get("makeup_credits", makeup_id, "make-up credit")

    def get_costume(self, costume_id):
        row = self._get("costume_items", costume_id, "costume")
        row["active"] = bool(row["active"])
        row["on_loan"] = self.store.scalar(
            "SELECT COALESCE(SUM(quantity),0) FROM costume_loans "
            "WHERE costume_id = ? AND status = 'active'", (row["id"],))
        row["available_qty"] = row["quantity"] - row["on_loan"]
        return row

    def get_product(self, product_id):
        row = self._get("products", product_id, "product")
        row["active"] = bool(row["active"])
        row["low_stock"] = row["stock_qty"] <= row["low_stock_qty"]
        return row

    def get_performance(self, performance_id):
        row = self._get("performances", performance_id, "performance")
        row["tickets_sold"] = self.store.scalar(
            "SELECT COALESCE(SUM(quantity),0) FROM ticket_sales "
            "WHERE performance_id = ? AND status = 'sold'", (row["id"],))
        row["tickets_remaining"] = (row["ticket_capacity"]
                                    - row["tickets_sold"])
        return row

    @staticmethod
    def _credits_remaining(enrollment):
        if enrollment["credits_total"] == 0:
            return None  # unlimited
        return enrollment["credits_total"] - enrollment["credits_used"]

    def _invoice_paid(self, invoice_id):
        """Amount settled against the invoice: cash payments minus
        refunds, plus any costume deposit applied to fees. The
        deposit part settles the balance but is not cash the studio
        can hand back (see _invoice_refundable)."""
        return self.store.scalar(
            "SELECT COALESCE(SUM(CASE WHEN kind IN "
            "('payment','deposit_applied') THEN amount_cents "
            "WHEN kind='refund' THEN -amount_cents ELSE 0 END),0) "
            "FROM payments WHERE invoice_id = ?", (invoice_id,))

    def _invoice_refundable(self, invoice_id):
        """Cash actually received and not yet refunded. A deposit
        applied to a fee is excluded: refunding it in cash as well
        would spend the same deposit twice."""
        return self.store.scalar(
            "SELECT COALESCE(SUM(CASE WHEN kind='payment' "
            "THEN amount_cents WHEN kind='refund' "
            "THEN -amount_cents ELSE 0 END),0) FROM payments "
            "WHERE invoice_id = ?", (invoice_id,))

    # ------------------------------------------------------------ settings
    def get_settings(self):
        return self.store.settings()

    @_mutating
    def update_settings(self, values):
        if not isinstance(values, dict) or not values:
            raise ValidationError("Provide at least one setting.")
        cleaned = [validate_setting(k, v) for k, v in values.items()]
        merged = dict(self.store.settings())
        merged.update(cleaned)
        if parse_time(merged["open_time"]) >= parse_time(
                merged["close_time"]):
            raise ValidationError("open_time must be before close_time.")
        with self.store.write() as conn:
            for key, value in cleaned:
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, value))
        return self.get_settings()

    # -------------------------------------------------------------- people
    def _check_duplicate_student(self, name, email, phone, exclude_id=0):
        """Same name plus same email or phone is a duplicate dancer."""
        rows = self.store.all(
            "SELECT * FROM students WHERE lower(name) = lower(?) "
            "AND id != ?", (name, exclude_id))
        for row in rows:
            if email and row["email"].lower() == email.lower():
                raise ConflictError(
                    f"A student named {name!r} with that email "
                    "already exists.")
            if phone and row["phone"] and row["phone"] == phone:
                raise ConflictError(
                    f"A student named {name!r} with that phone "
                    "already exists.")
            if not email and not phone:
                raise ConflictError(
                    f"A student named {name!r} already exists; "
                    "add an email or phone to distinguish them.")

    def _validate_student(self, fields):
        """One validator for create and update, so an update can
        never bypass the minor/guardian, birthdate or waiver rules
        that creation enforces. Returns the cleaned record."""
        clean = {}
        clean["name"] = require_text(fields.get("name"), "name", 200)
        clean["email"] = optional_email(fields.get("email", ""))
        clean["phone"] = optional_text(fields.get("phone", ""),
                                       "phone", 50)
        birthdate = fields.get("birthdate", "")
        clean["birthdate"] = (
            parse_date(birthdate, "birthdate").isoformat()
            if str(birthdate or "").strip() else "")
        if clean["birthdate"] and \
                parse_date(clean["birthdate"]) > self._today():
            raise ValidationError("birthdate cannot be in the future.")
        clean["level"] = require_choice(fields.get("level", "beginner"),
                                        LEVELS, "level")
        clean["status"] = require_choice(
            fields.get("status", "active"), STUDENT_STATUSES, "status")
        clean["styles"] = normalize_styles(fields.get("styles", ()))
        clean["guardian_name"] = optional_text(
            fields.get("guardian_name", ""), "guardian_name", 200)
        clean["guardian_email"] = optional_email(
            fields.get("guardian_email", ""), "guardian_email")
        clean["guardian_phone"] = optional_text(
            fields.get("guardian_phone", ""), "guardian_phone", 50)
        clean["medical_notes"] = optional_text(
            fields.get("medical_notes", ""), "medical_notes", 2000)
        clean["waiver_signed"] = require_bool(
            fields.get("waiver_signed", False), "waiver_signed")
        waiver_expires = fields.get("waiver_expires", "")
        clean["waiver_expires"] = (
            parse_date(waiver_expires, "waiver_expires").isoformat()
            if str(waiver_expires or "").strip() else "")
        if clean["waiver_expires"] and not clean["waiver_signed"]:
            raise ValidationError(
                "waiver_expires requires waiver_signed.")
        clean["notes"] = optional_text(fields.get("notes", ""),
                                       "notes", 2000)
        if clean["birthdate"] and age_on(clean["birthdate"],
                                         self._today()) < 18:
            if not clean["guardian_name"] or not (
                    clean["guardian_phone"] or clean["guardian_email"]):
                raise ValidationError(
                    "A minor student needs a guardian name and a "
                    "guardian phone or email.")
        return clean

    @_mutating
    def add_student(self, name, email="", phone="", birthdate="",
                    level="beginner", styles=(), status="active",
                    guardian_name="", guardian_email="",
                    guardian_phone="", medical_notes="",
                    waiver_signed=False, waiver_expires="", notes="",
                    allow_duplicate=False, now=None):
        clean = self._validate_student({
            "name": name, "email": email, "phone": phone,
            "birthdate": birthdate, "level": level, "styles": styles,
            "status": status, "guardian_name": guardian_name,
            "guardian_email": guardian_email,
            "guardian_phone": guardian_phone,
            "medical_notes": medical_notes,
            "waiver_signed": waiver_signed,
            "waiver_expires": waiver_expires, "notes": notes})
        if not allow_duplicate:
            self._check_duplicate_student(clean["name"], clean["email"],
                                          clean["phone"])
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO students(name, email, phone, birthdate, "
                "level, status, guardian_name, guardian_email, "
                "guardian_phone, medical_notes, waiver_signed, "
                "waiver_expires, notes, created_at) VALUES "
                "(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (clean["name"], clean["email"], clean["phone"],
                 clean["birthdate"], clean["level"], clean["status"],
                 clean["guardian_name"], clean["guardian_email"],
                 clean["guardian_phone"], clean["medical_notes"],
                 int(clean["waiver_signed"]), clean["waiver_expires"],
                 clean["notes"], _now_text(now)))
            student_id = cur.lastrowid
            for style in clean["styles"]:
                conn.execute(
                    "INSERT INTO student_styles(student_id, style) "
                    "VALUES (?, ?)", (student_id, style))
        return self.get_student(student_id)

    @_mutating
    def update_student(self, student_id, **fields):
        student = self.get_student(student_id)
        allowed = {"name", "email", "phone", "birthdate", "level",
                   "status", "guardian_name", "guardian_email",
                   "guardian_phone", "medical_notes", "waiver_signed",
                   "waiver_expires", "notes", "styles"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown student fields: {', '.join(sorted(unknown))}.")
        merged = {k: student[k] for k in allowed}
        merged.update(fields)
        clean = self._validate_student(merged)
        self._check_duplicate_student(clean["name"], clean["email"],
                                      clean["phone"],
                                      exclude_id=student["id"])
        with self.store.write() as conn:
            conn.execute(
                "UPDATE students SET name=?, email=?, phone=?, "
                "birthdate=?, level=?, status=?, guardian_name=?, "
                "guardian_email=?, guardian_phone=?, medical_notes=?, "
                "waiver_signed=?, waiver_expires=?, notes=? WHERE id=?",
                (clean["name"], clean["email"], clean["phone"],
                 clean["birthdate"], clean["level"], clean["status"],
                 clean["guardian_name"], clean["guardian_email"],
                 clean["guardian_phone"], clean["medical_notes"],
                 int(clean["waiver_signed"]), clean["waiver_expires"],
                 clean["notes"], student["id"]))
            conn.execute("DELETE FROM student_styles WHERE student_id=?",
                         (student["id"],))
            for style in clean["styles"]:
                conn.execute(
                    "INSERT INTO student_styles(student_id, style) "
                    "VALUES (?, ?)", (student["id"], style))
        return self.get_student(student["id"])

    def list_students(self, status=None, style=None, level=None,
                      search=""):
        sql = "SELECT * FROM students WHERE 1=1"
        params = []
        if status:
            sql += " AND status = ?"
            params.append(require_choice(status, STUDENT_STATUSES,
                                         "status"))
        if level:
            sql += " AND level = ?"
            params.append(require_choice(level, LEVELS, "level"))
        if search:
            sql += (" AND (lower(name) LIKE ? ESCAPE '\\' "
                    "OR lower(email) LIKE ? ESCAPE '\\')")
            escaped = (str(search).strip().lower()
                       .replace("\\", "\\\\").replace("%", "\\%")
                       .replace("_", "\\_"))
            needle = f"%{escaped}%"
            params += [needle, needle]
        sql += " ORDER BY name, id"
        rows = [self.get_student(r["id"])
                for r in self.store.all(sql, params)]
        if style:
            style = require_style(style)
            rows = [r for r in rows if style in r["styles"]]
        return rows

    @_mutating
    def add_instructor(self, name, styles, email="", phone="",
                       hourly_rate_cents=0, active=True, notes="",
                       now=None):
        name = require_text(name, "name", 200)
        styles = normalize_styles(styles)
        if not styles:
            raise ValidationError(
                "An instructor must teach at least one style.")
        rate = require_nonnegative_int(hourly_rate_cents,
                                       "hourly_rate_cents")
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO instructors(name, email, phone, "
                "hourly_rate_cents, active, notes, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (name, optional_email(email),
                 optional_text(phone, "phone", 50), rate,
                 int(require_bool(active, "active")),
                 optional_text(notes, "notes", 2000), _now_text(now)))
            instructor_id = cur.lastrowid
            for style in styles:
                conn.execute(
                    "INSERT INTO instructor_styles(instructor_id, style) "
                    "VALUES (?, ?)", (instructor_id, style))
        return self.get_instructor(instructor_id)

    @_mutating
    def update_instructor(self, instructor_id, **fields):
        instructor = self.get_instructor(instructor_id)
        allowed = {"name", "email", "phone", "hourly_rate_cents",
                   "active", "notes", "styles"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                "Unknown instructor fields: "
                f"{', '.join(sorted(unknown))}.")
        merged = {k: instructor[k] for k in allowed}
        merged.update(fields)
        styles = normalize_styles(merged["styles"])
        if not styles:
            raise ValidationError(
                "An instructor must teach at least one style.")
        with self.store.write() as conn:
            conn.execute(
                "UPDATE instructors SET name=?, email=?, phone=?, "
                "hourly_rate_cents=?, active=?, notes=? WHERE id=?",
                (require_text(merged["name"], "name", 200),
                 optional_email(merged["email"]),
                 optional_text(merged["phone"], "phone", 50),
                 require_nonnegative_int(merged["hourly_rate_cents"],
                                         "hourly_rate_cents"),
                 int(require_bool(merged["active"], "active")),
                 optional_text(merged["notes"], "notes", 2000),
                 instructor["id"]))
            conn.execute(
                "DELETE FROM instructor_styles WHERE instructor_id=?",
                (instructor["id"],))
            for style in styles:
                conn.execute(
                    "INSERT INTO instructor_styles(instructor_id, style) "
                    "VALUES (?, ?)", (instructor["id"], style))
        return self.get_instructor(instructor["id"])

    def list_instructors(self, active_only=False, style=None):
        sql = "SELECT id FROM instructors"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY name, id"
        rows = [self.get_instructor(r["id"])
                for r in self.store.all(sql)]
        if style:
            style = require_style(style)
            rows = [r for r in rows if style in r["styles"]]
        return rows

    # -------------------------------------------------------------- studios
    @_mutating
    def add_studio(self, name, capacity, floor_type="marley",
                   has_mirrors=False, has_barre=False, features="",
                   active=True):
        name = require_text(name, "name", 200)
        capacity = require_positive_int(capacity, "capacity")
        floor_type = require_choice(floor_type, FLOOR_TYPES, "floor_type")
        if self.store.one("SELECT id FROM studios WHERE lower(name) = "
                          "lower(?)", (name,)):
            raise ConflictError(f"A studio named {name!r} already exists.")
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO studios(name, capacity, floor_type, "
                "has_mirrors, has_barre, features, active) "
                "VALUES (?,?,?,?,?,?,?)",
                (name, capacity, floor_type,
                 int(require_bool(has_mirrors, "has_mirrors")),
                 int(require_bool(has_barre, "has_barre")),
                 optional_text(features, "features", 1000),
                 int(require_bool(active, "active"))))
            studio_id = cur.lastrowid
        return self.get_studio(studio_id)

    @_mutating
    def update_studio(self, studio_id, **fields):
        studio = self.get_studio(studio_id)
        allowed = {"name", "capacity", "floor_type", "has_mirrors",
                   "has_barre", "features", "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown studio fields: {', '.join(sorted(unknown))}.")
        merged = {k: studio[k] for k in allowed}
        merged.update(fields)
        name = require_text(merged["name"], "name", 200)
        clash = self.store.one(
            "SELECT id FROM studios WHERE lower(name) = lower(?) "
            "AND id != ?", (name, studio["id"]))
        if clash:
            raise ConflictError(f"A studio named {name!r} already exists.")
        with self.store.write() as conn:
            conn.execute(
                "UPDATE studios SET name=?, capacity=?, floor_type=?, "
                "has_mirrors=?, has_barre=?, features=?, active=? "
                "WHERE id=?",
                (name, require_positive_int(merged["capacity"],
                                            "capacity"),
                 require_choice(merged["floor_type"], FLOOR_TYPES,
                                "floor_type"),
                 int(require_bool(merged["has_mirrors"], "has_mirrors")),
                 int(require_bool(merged["has_barre"], "has_barre")),
                 optional_text(merged["features"], "features", 1000),
                 int(require_bool(merged["active"], "active")),
                 studio["id"]))
        return self.get_studio(studio["id"])

    def list_studios(self, active_only=False):
        sql = "SELECT id FROM studios"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY name, id"
        return [self.get_studio(r["id"]) for r in self.store.all(sql)]

    # ---------------------------------------------------------------- plans
    @_mutating
    def add_plan(self, name, kind, price_cents, credits_included=0,
                 validity_days=30, style_restriction="",
                 level_restriction="", active=True, description=""):
        name = require_text(name, "name", 200)
        kind = require_choice(kind, PLAN_KINDS, "kind")
        price = require_nonnegative_int(price_cents, "price_cents")
        credits = require_nonnegative_int(credits_included,
                                          "credits_included")
        validity = require_positive_int(validity_days, "validity_days")
        if kind == "monthly_unlimited" and credits != 0:
            raise ValidationError(
                "A monthly_unlimited plan has no credit count "
                "(credits_included must be 0).")
        if kind in ("pack", "trial", "term") and credits <= 0:
            raise ValidationError(
                f"A {kind} plan must include at least one credit.")
        if kind == "trial" and credits != 1:
            raise ValidationError("A trial plan includes exactly "
                                  "one credit.")
        style_restriction = (require_style(style_restriction,
                                           "style_restriction")
                             if str(style_restriction or "").strip()
                             else "")
        level_restriction = (require_choice(level_restriction, LEVELS,
                                            "level_restriction")
                             if str(level_restriction or "").strip()
                             else "")
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO plans(name, kind, price_cents, "
                "credits_included, validity_days, style_restriction, "
                "level_restriction, active, description) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (name, kind, price, credits, validity, style_restriction,
                 level_restriction,
                 int(require_bool(active, "active")),
                 optional_text(description, "description", 1000)))
            plan_id = cur.lastrowid
        return self.get_plan(plan_id)

    @_mutating
    def update_plan(self, plan_id, **fields):
        """Update a plan with the same shape rules as creation.
        Existing enrollments keep their credit snapshot; only new
        enrollments see the new price/credits."""
        plan = self.get_plan(plan_id)
        allowed = {"name", "kind", "price_cents", "credits_included",
                   "validity_days", "style_restriction",
                   "level_restriction", "active", "description"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown plan fields: {', '.join(sorted(unknown))}.")
        merged = {k: plan[k] for k in allowed}
        merged.update(fields)
        kind = require_choice(merged["kind"], PLAN_KINDS, "kind")
        credits = require_nonnegative_int(merged["credits_included"],
                                          "credits_included")
        if kind == "monthly_unlimited" and credits != 0:
            raise ValidationError(
                "A monthly_unlimited plan has no credit count "
                "(credits_included must be 0).")
        if kind in ("pack", "trial", "term") and credits <= 0:
            raise ValidationError(
                f"A {kind} plan must include at least one credit.")
        if kind == "trial" and credits != 1:
            raise ValidationError("A trial plan includes exactly "
                                  "one credit.")
        style_restriction = (
            require_style(merged["style_restriction"],
                          "style_restriction")
            if str(merged["style_restriction"] or "").strip() else "")
        level_restriction = (
            require_choice(merged["level_restriction"], LEVELS,
                           "level_restriction")
            if str(merged["level_restriction"] or "").strip() else "")
        with self.store.write() as conn:
            conn.execute(
                "UPDATE plans SET name=?, kind=?, price_cents=?, "
                "credits_included=?, validity_days=?, "
                "style_restriction=?, level_restriction=?, active=?, "
                "description=? WHERE id=?",
                (require_text(merged["name"], "name", 200), kind,
                 require_nonnegative_int(merged["price_cents"],
                                         "price_cents"),
                 credits,
                 require_positive_int(merged["validity_days"],
                                      "validity_days"),
                 style_restriction, level_restriction,
                 int(require_bool(merged["active"], "active")),
                 optional_text(merged["description"], "description",
                               1000),
                 plan["id"]))
        return self.get_plan(plan["id"])

    def list_plans(self, active_only=False):
        sql = "SELECT id FROM plans"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY name, id"
        return [self.get_plan(r["id"]) for r in self.store.all(sql)]

    # ------------------------------------------------------------- invoices
    def _insert_invoice(self, conn, student_id, kind, description,
                        amount_cents, issued_on, due_on="",
                        enrollment_id=None, now=None):
        cur = conn.execute(
            "INSERT INTO invoices(student_id, kind, description, "
            "amount_cents, status, issued_on, due_on, enrollment_id, "
            "created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (student_id, kind, description, amount_cents,
             "paid" if amount_cents == 0 else "open",
             issued_on, due_on or issued_on, enrollment_id,
             _now_text(now)))
        return cur.lastrowid

    @_mutating
    def create_invoice(self, student_id, amount_cents, kind="other",
                       description="", issued_on=None, due_on="",
                       now=None):
        student = self.get_student(student_id)
        amount = require_positive_int(amount_cents, "amount_cents")
        kind = require_choice(kind, INVOICE_KINDS, "kind")
        issued = self._today(issued_on).isoformat()
        due = (parse_date(due_on, "due_on").isoformat()
               if str(due_on or "").strip() else issued)
        if due < issued:
            raise ValidationError("due_on cannot be before issued_on.")
        with self.store.write() as conn:
            invoice_id = self._insert_invoice(
                conn, student["id"], kind,
                optional_text(description, "description", 500), amount,
                issued, due, now=now)
        return self.get_invoice(invoice_id)

    def list_invoices(self, student_id=None, status=None, kind=None):
        sql = "SELECT id FROM invoices WHERE 1=1"
        params = []
        if student_id is not None:
            sql += " AND student_id = ?"
            params.append(require_positive_int(student_id, "student_id"))
        if status:
            if status not in ("open", "paid", "void", "written_off"):
                raise ValidationError("Unknown invoice status.")
            sql += " AND status = ?"
            params.append(status)
        if kind:
            sql += " AND kind = ?"
            params.append(require_choice(kind, INVOICE_KINDS, "kind"))
        sql += " ORDER BY issued_on, id"
        return [self.get_invoice(r["id"])
                for r in self.store.all(sql, params)]

    @_mutating
    def record_payment(self, invoice_id, amount_cents, method="cash",
                       paid_on=None, note="", now=None):
        invoice = self.get_invoice(invoice_id)
        amount = require_positive_int(amount_cents, "amount_cents")
        method = require_choice(method, PAYMENT_METHODS, "method")
        if invoice["status"] in ("void", "written_off"):
            raise ConflictError(
                f"Cannot pay a {invoice['status']} invoice.")
        if invoice["status"] == "paid":
            raise ConflictError("Invoice is already fully paid.")
        if amount > invoice["balance_cents"]:
            raise ConflictError(
                "Payment exceeds the invoice balance "
                f"({invoice['balance_cents']} cents); overpayment "
                "is rejected.")
        paid = self._today(paid_on).isoformat()
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO payments(invoice_id, kind, method, "
                "amount_cents, paid_on, note, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (invoice["id"], "payment", method, amount, paid,
                 optional_text(note, "note", 500), _now_text(now)))
            payment_id = cur.lastrowid
            if amount == invoice["balance_cents"]:
                conn.execute("UPDATE invoices SET status='paid' "
                             "WHERE id=?", (invoice["id"],))
        payment = self._get("payments", payment_id, "payment")
        payment["invoice"] = self.get_invoice(invoice["id"])
        return payment

    @_mutating
    def refund_payment(self, invoice_id, amount_cents, method="cash",
                       paid_on=None, note="", now=None):
        invoice = self.get_invoice(invoice_id)
        amount = require_positive_int(amount_cents, "amount_cents")
        method = require_choice(method, PAYMENT_METHODS, "method")
        if invoice["status"] == "void":
            raise ConflictError("Cannot refund a void invoice.")
        if amount > invoice["refundable_cents"]:
            raise ConflictError(
                "Refund exceeds the cash actually paid "
                f"({invoice['refundable_cents']} cents); a costume "
                "deposit applied to fees is not refundable in cash.")
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO payments(invoice_id, kind, method, "
                "amount_cents, paid_on, note, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (invoice["id"], "refund", method, amount,
                 self._today(paid_on).isoformat(),
                 optional_text(note, "note", 500), _now_text(now)))
            payment_id = cur.lastrowid
            if invoice["status"] != "written_off":
                # A written-off invoice stays written off: refunding
                # the paid part must not resurrect the forgiven
                # remainder as a balance.
                conn.execute(
                    "UPDATE invoices SET status='open' WHERE id=?",
                    (invoice["id"],))
        payment = self._get("payments", payment_id, "payment")
        payment["invoice"] = self.get_invoice(invoice["id"])
        return payment

    @_mutating
    def void_invoice(self, invoice_id):
        invoice = self.get_invoice(invoice_id)
        if invoice["status"] == "void":
            return invoice
        if invoice["paid_cents"] != 0:
            raise ConflictError(
                "Only an unpaid invoice can be voided; refund the "
                "payment first.")
        if invoice["status"] == "written_off":
            raise ConflictError("A written-off invoice cannot be voided.")
        with self.store.write() as conn:
            conn.execute("UPDATE invoices SET status='void' WHERE id=?",
                         (invoice["id"],))
        return self.get_invoice(invoice["id"])

    def student_balance(self, student_id):
        student = self.get_student(student_id)
        invoices = self.list_invoices(student_id=student["id"])
        outstanding = sum(i["balance_cents"] for i in invoices
                          if i["status"] == "open")
        return {
            "student_id": student["id"],
            "student_name": student["name"],
            "outstanding_cents": outstanding,
            "open_invoice_count": sum(1 for i in invoices
                                      if i["status"] == "open"),
            "paid_cents": sum(i["paid_cents"] for i in invoices),
            "invoices": invoices,
        }

    # ---------------------------------------------------------- enrollments
    @_mutating
    def enroll(self, student_id, plan_id, starts_on=None, notes="",
               now=None):
        """Enrollment, credit balance and tuition invoice are created
        together in one transaction."""
        student = self.get_student(student_id)
        plan = self.get_plan(plan_id)
        if student["status"] == "left":
            raise ConflictError("A student who left cannot enroll.")
        if not plan["active"]:
            raise ConflictError("That plan is not active.")
        if (plan["level_restriction"]
                and plan["level_restriction"] != student["level"]):
            raise ConflictError(
                f"Plan is restricted to {plan['level_restriction']} "
                "students.")
        starts = parse_date(starts_on or self._today(), "starts_on")
        expires = starts + timedelta(days=plan["validity_days"] - 1)
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO enrollments(student_id, plan_id, status, "
                "starts_on, expires_on, credits_total, credits_used, "
                "notes, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (student["id"], plan["id"], "active",
                 starts.isoformat(), expires.isoformat(),
                 plan["credits_included"], 0,
                 optional_text(notes, "notes", 1000), _now_text(now)))
            enrollment_id = cur.lastrowid
            invoice_id = self._insert_invoice(
                conn, student["id"], "tuition",
                f"{plan['name']} for {student['name']}",
                plan["price_cents"], starts.isoformat(),
                starts.isoformat(), enrollment_id=enrollment_id, now=now)
            conn.execute("UPDATE enrollments SET invoice_id=? WHERE id=?",
                         (invoice_id, enrollment_id))
        result = self.get_enrollment(enrollment_id)
        result["invoice"] = self.get_invoice(invoice_id)
        return result

    def list_enrollments(self, student_id=None, status=None):
        sql = "SELECT id FROM enrollments WHERE 1=1"
        params = []
        if student_id is not None:
            sql += " AND student_id = ?"
            params.append(require_positive_int(student_id, "student_id"))
        if status:
            sql += " AND status = ?"
            params.append(require_choice(status, ENROLLMENT_STATUSES,
                                         "status"))
        sql += " ORDER BY starts_on, id"
        return [self.get_enrollment(r["id"])
                for r in self.store.all(sql, params)]

    @_mutating
    def set_enrollment_status(self, enrollment_id, status, now=None):
        enrollment = self.get_enrollment(enrollment_id)
        status = require_choice(status, ENROLLMENT_STATUSES, "status")
        current = enrollment["status"]
        if status == current:
            return enrollment
        allowed = {
            "active": ("paused", "expired", "cancelled", "completed"),
            "paused": ("active", "expired", "cancelled", "completed"),
            "expired": (), "cancelled": (), "completed": (),
        }
        if status not in allowed[current]:
            raise ConflictError(
                f"Enrollment cannot move from {current} to {status}.")
        if status == "cancelled":
            return self.cancel_enrollment(enrollment_id, now=now)
        with self.store.write() as conn:
            conn.execute("UPDATE enrollments SET status=? WHERE id=?",
                         (status, enrollment["id"]))
            if status in ("expired", "completed"):
                # Unused make-ups tied to a finished enrollment die
                # with it; future bookings are cancelled without a
                # make-up because the enrollment itself ended.
                conn.execute(
                    "UPDATE makeup_credits SET status='void' "
                    "WHERE enrollment_id=? AND status='available'",
                    (enrollment["id"],))
                cancelled = self._cancel_future_bookings(
                    conn, enrollment["id"], now, "enrollment_ended")
        result = self.get_enrollment(enrollment["id"])
        if status in ("expired", "completed"):
            result.update(cancelled)
        return result

    @_mutating
    def cancel_enrollment(self, enrollment_id, now=None):
        """Cancel: credits forfeited, make-ups voided, future
        bookings cancelled with no make-up issued. A fully paid
        tuition invoice stays 'paid' so the money remains
        refundable; a partially paid one is written off (remainder
        forgiven) but its paid part stays refundable; an unpaid one
        is voided."""
        enrollment = self.get_enrollment(enrollment_id)
        if enrollment["status"] == "cancelled":
            return enrollment
        if enrollment["status"] in ("expired", "completed"):
            raise ConflictError(
                f"A {enrollment['status']} enrollment cannot be "
                "cancelled.")
        with self.store.write() as conn:
            conn.execute(
                "UPDATE enrollments SET status='cancelled', "
                "credits_used = credits_total WHERE id=?",
                (enrollment["id"],))
            conn.execute(
                "UPDATE makeup_credits SET status='void' "
                "WHERE enrollment_id=? AND status='available'",
                (enrollment["id"],))
            if enrollment["invoice_id"]:
                invoice = self.get_invoice(enrollment["invoice_id"])
                if invoice["status"] in ("open", "paid"):
                    if invoice["paid_cents"] == 0:
                        new_status = "void"
                    elif invoice["balance_cents"] == 0:
                        new_status = "paid"
                    else:
                        new_status = "written_off"
                    conn.execute(
                        "UPDATE invoices SET status=? WHERE id=?",
                        (new_status, enrollment["invoice_id"]))
            cancelled = self._cancel_future_bookings(
                conn, enrollment["id"], now, "enrollment_cancelled")
        result = self.get_enrollment(enrollment["id"])
        result.update(cancelled)
        if enrollment["invoice_id"]:
            result["invoice"] = self.get_invoice(
                enrollment["invoice_id"])
        return result

    def _cancel_future_bookings(self, conn, enrollment_id, now, reason):
        """Cancel future bookings of an ending enrollment. A
        booking paid with a make-up credit has that make-up voided
        explicitly (forfeited with the enrollment) instead of being
        left stranded in 'used' state, and the counts are reported
        to the caller."""
        rows = [dict(r) for r in conn.execute(
            "SELECT b.id, b.credit_source, b.makeup_id FROM bookings b "
            "JOIN class_sessions s ON s.id = b.session_id "
            "WHERE b.enrollment_id=? AND b.status='booked' "
            "AND s.status='scheduled'", (enrollment_id,))]
        makeups_voided = 0
        for row in rows:
            if row["credit_source"] == "makeup" and row["makeup_id"]:
                cur = conn.execute(
                    "UPDATE makeup_credits SET status='void', "
                    "used_booking_id=NULL WHERE id=? "
                    "AND status='used'", (row["makeup_id"],))
                makeups_voided += cur.rowcount
            conn.execute(
                "UPDATE bookings SET status='cancelled', "
                "attendance='cancelled', "
                "settlement='cancelled_no_credit', cancelled_at=?, "
                "cancel_reason=? WHERE id=?",
                (_now_text(now), reason, row["id"]))
        return {"future_bookings_cancelled": len(rows),
                "makeups_voided": makeups_voided}

    @_mutating
    def adjust_credits(self, enrollment_id, delta, reason="", now=None):
        enrollment = self.get_enrollment(enrollment_id)
        delta = require_int(delta, "delta")
        if delta == 0:
            raise ValidationError("delta must not be zero.")
        if enrollment["status"] in ("cancelled", "completed",
                                    "expired"):
            raise ConflictError(
                "Credits cannot be adjusted on a "
                f"{enrollment['status']} enrollment.")
        if enrollment["credits_total"] == 0:
            raise ConflictError(
                "An unlimited enrollment has no credit balance "
                "to adjust.")
        new_total = enrollment["credits_total"] + delta
        if new_total < enrollment["credits_used"]:
            raise ConflictError(
                "Adjustment would drop the balance below credits "
                "already used.")
        if new_total <= 0:
            raise ConflictError(
                "Adjustment would leave no credits; cancel the "
                "enrollment instead.")
        with self.store.write() as conn:
            conn.execute(
                "UPDATE enrollments SET credits_total=? WHERE id=?",
                (new_total, enrollment["id"]))
            conn.execute(
                "INSERT INTO credit_adjustments(enrollment_id, delta, "
                "reason, created_at) VALUES (?,?,?,?)",
                (enrollment["id"], delta,
                 optional_text(reason, "reason", 500), _now_text(now)))
        return self.get_enrollment(enrollment["id"])

    def list_makeups(self, student_id=None, status=None):
        sql = "SELECT * FROM makeup_credits WHERE 1=1"
        params = []
        if student_id is not None:
            sql += " AND student_id = ?"
            params.append(require_positive_int(student_id, "student_id"))
        if status:
            if status not in ("available", "used", "expired", "void"):
                raise ValidationError("Unknown make-up status.")
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY expires_on, id"
        return self.store.all(sql, params)

    @_mutating
    def expire_makeups(self, today=None):
        """Mark available make-ups past expiry as expired. Idempotent."""
        day = self._today(today).isoformat()
        with self.store.write() as conn:
            cur = conn.execute(
                "UPDATE makeup_credits SET status='expired' "
                "WHERE status='available' AND expires_on < ?", (day,))
            count = cur.rowcount
        return {"expired": count, "as_of": day}

    # ------------------------------------------------------------ scheduling
    def _check_session_rules(self, instructor, studio, style, is_pointe,
                             starts, ends, capacity, age_min, age_max):
        if not instructor["active"]:
            raise ConflictError("Instructor is not active.")
        if style not in instructor["styles"]:
            raise ConflictError(
                f"{instructor['name']} does not teach {style}.")
        if not studio["active"]:
            raise ConflictError("Studio room is not active.")
        if not floor_is_safe_for(style, is_pointe, studio["floor_type"]):
            raise ConflictError(
                "Ballet/pointe classes require a sprung or marley "
                f"floor; {studio['name']} has {studio['floor_type']}.")
        if capacity > studio["capacity"]:
            raise ConflictError(
                f"Capacity {capacity} exceeds {studio['name']} "
                f"capacity {studio['capacity']}.")
        if ends <= starts:
            raise ValidationError("Class must end after it starts.")
        if starts.date() != ends.date():
            raise ValidationError("A class cannot span midnight.")
        settings = self.store.settings()
        if starts.time() < parse_time(settings["open_time"]):
            raise ConflictError(
                f"Class starts before opening time "
                f"{settings['open_time']}.")
        if ends.time() > parse_time(settings["close_time"]):
            raise ConflictError(
                f"Class ends after closing time "
                f"{settings['close_time']}.")
        if age_min is not None and age_max is not None \
                and age_min > age_max:
            raise ValidationError("age_min cannot exceed age_max.")

    def _check_resource_conflicts(self, instructor_id, studio_id,
                                  starts, ends, exclude_session_id=0):
        rows = self.store.all(
            "SELECT * FROM class_sessions WHERE status IN "
            "('scheduled','completed') AND id != ? AND "
            "(instructor_id = ? OR studio_id = ?)",
            (exclude_session_id, instructor_id, studio_id))
        for row in rows:
            if overlaps(starts, ends, parse_datetime(row["starts_at"]),
                        parse_datetime(row["ends_at"])):
                who = ("Instructor" if row["instructor_id"]
                       == instructor_id else "Studio room")
                raise ConflictError(
                    f"{who} is already booked for class "
                    f"{row['id']} at {row['starts_at']}.")

    @staticmethod
    def _optional_age(value, field):
        if value is None or str(value).strip() == "":
            return None
        age = require_nonnegative_int(value, field)
        if age > 120:
            raise ValidationError(f"{field} is unrealistic.")
        return age

    @_mutating
    def create_session(self, instructor_id, studio_id, style, starts_at,
                       duration_minutes=60, title="", kind="regular",
                       level="", capacity=None, is_pointe=False,
                       age_min=None, age_max=None, notes="",
                       choreography_notes="", now=None):
        instructor = self.get_instructor(instructor_id)
        studio = self.get_studio(studio_id)
        style = require_style(style)
        if style == "pointe":
            is_pointe = True
        is_pointe = require_bool(is_pointe, "is_pointe")
        starts = parse_datetime(starts_at, "starts_at")
        duration = require_positive_int(duration_minutes,
                                        "duration_minutes")
        if duration > 12 * 60:
            raise ValidationError("A class cannot exceed 12 hours.")
        ends = starts + timedelta(minutes=duration)
        capacity = (studio["capacity"] if capacity is None
                    else require_positive_int(capacity, "capacity"))
        kind = require_choice(kind, SESSION_KINDS, "kind")
        level = (require_choice(level, LEVELS, "level")
                 if str(level or "").strip() else "")
        age_min = self._optional_age(age_min, "age_min")
        age_max = self._optional_age(age_max, "age_max")
        self._check_session_rules(instructor, studio, style, is_pointe,
                                  starts, ends, capacity, age_min,
                                  age_max)
        self._check_resource_conflicts(instructor["id"], studio["id"],
                                       starts, ends)
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO class_sessions(instructor_id, studio_id, "
                "style, title, kind, level, starts_at, ends_at, "
                "capacity, is_pointe, age_min, age_max, status, notes, "
                "choreography_notes, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (instructor["id"], studio["id"], style,
                 optional_text(title, "title", 300), kind, level,
                 fmt_datetime(starts), fmt_datetime(ends), capacity,
                 int(is_pointe), age_min, age_max, "scheduled",
                 optional_text(notes, "notes", 2000),
                 optional_text(choreography_notes,
                               "choreography_notes", 2000),
                 _now_text(now)))
            session_id = cur.lastrowid
        return self.get_session(session_id)

    def list_sessions(self, date_from=None, date_to=None, style=None,
                      instructor_id=None, studio_id=None, status=None):
        sql = "SELECT id FROM class_sessions WHERE 1=1"
        params = []
        if date_from:
            sql += " AND starts_at >= ?"
            params.append(parse_date(date_from, "date_from").isoformat())
        if date_to:
            end = parse_date(date_to, "date_to") + timedelta(days=1)
            sql += " AND starts_at < ?"
            params.append(end.isoformat())
        if style:
            sql += " AND style = ?"
            params.append(require_style(style))
        if instructor_id is not None:
            sql += " AND instructor_id = ?"
            params.append(require_positive_int(instructor_id,
                                               "instructor_id"))
        if studio_id is not None:
            sql += " AND studio_id = ?"
            params.append(require_positive_int(studio_id, "studio_id"))
        if status:
            if status not in ("scheduled", "completed",
                              "cancelled_studio", "cancelled_instructor"):
                raise ValidationError("Unknown session status.")
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY starts_at, id"
        return [self.get_session(r["id"])
                for r in self.store.all(sql, params)]

    @_mutating
    def complete_session(self, session_id, now=None):
        session = self.get_session(session_id)
        if session["status"] == "completed":
            return session
        if session["status"] != "scheduled":
            raise ConflictError(
                f"A {session['status']} class cannot be completed.")
        if self._now_dt(now) < parse_datetime(session["ends_at"]):
            raise ConflictError(
                "A class cannot be completed before it ends "
                f"({session['ends_at']}); payroll only counts "
                "classes actually taught.")
        with self.store.write() as conn:
            conn.execute(
                "UPDATE class_sessions SET status='completed' "
                "WHERE id=?", (session["id"],))
        return self.get_session(session["id"])

    @_mutating
    def add_timetable_slot(self, weekday, start_time, instructor_id,
                           studio_id, style, duration_minutes=60,
                           title="", level="", capacity=None,
                           is_pointe=False, age_min=None, age_max=None,
                           effective_from="", effective_to=""):
        weekday = require_int(weekday, "weekday")
        if not 0 <= weekday <= 6:
            raise ValidationError(
                "weekday must be 0 (Monday) to 6 (Sunday).")
        start = parse_time(start_time, "start_time")
        instructor = self.get_instructor(instructor_id)
        studio = self.get_studio(studio_id)
        style = require_style(style)
        if style == "pointe":
            is_pointe = True
        is_pointe = require_bool(is_pointe, "is_pointe")
        duration = require_positive_int(duration_minutes,
                                        "duration_minutes")
        if duration > 12 * 60:
            raise ValidationError("A class cannot exceed 12 hours.")
        capacity = (studio["capacity"] if capacity is None
                    else require_positive_int(capacity, "capacity"))
        level = (require_choice(level, LEVELS, "level")
                 if str(level or "").strip() else "")
        age_min = self._optional_age(age_min, "age_min")
        age_max = self._optional_age(age_max, "age_max")
        eff_from = (parse_date(effective_from,
                               "effective_from").isoformat()
                    if str(effective_from or "").strip() else "")
        eff_to = (parse_date(effective_to, "effective_to").isoformat()
                  if str(effective_to or "").strip() else "")
        if eff_from and eff_to and eff_to < eff_from:
            raise ValidationError(
                "effective_to cannot be before effective_from.")
        probe_start = datetime(2026, 1, 5, start.hour, start.minute)
        self._check_session_rules(
            instructor, studio, style, is_pointe, probe_start,
            probe_start + timedelta(minutes=duration), capacity,
            age_min, age_max)
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO timetable_slots(weekday, start_time, "
                "duration_minutes, instructor_id, studio_id, style, "
                "title, level, capacity, is_pointe, age_min, age_max, "
                "effective_from, effective_to, active) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
                (weekday, start.strftime("%H:%M"), duration,
                 instructor["id"], studio["id"], style,
                 optional_text(title, "title", 300), level, capacity,
                 int(is_pointe), age_min, age_max, eff_from, eff_to))
            slot_id = cur.lastrowid
        return self._get("timetable_slots", slot_id, "timetable slot")

    def list_timetable_slots(self, active_only=False):
        sql = "SELECT * FROM timetable_slots"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY weekday, start_time, id"
        rows = self.store.all(sql)
        for row in rows:
            row["is_pointe"] = bool(row["is_pointe"])
            row["active"] = bool(row["active"])
        return rows

    @_mutating
    def set_slot_active(self, slot_id, active):
        slot = self._get("timetable_slots", slot_id, "timetable slot")
        with self.store.write() as conn:
            conn.execute("UPDATE timetable_slots SET active=? WHERE id=?",
                         (int(require_bool(active, "active")),
                          slot["id"]))
        return self._get("timetable_slots", slot["id"],
                         "timetable slot")

    @_mutating
    def generate_sessions(self, date_from, date_to, now=None):
        """Materialize dated sessions from weekly slots. Idempotent:
        a (slot, start) pair is created at most once, so re-running
        never duplicates a class and a cancelled occurrence is never
        silently rebooked. Conflicting occurrences are skipped and
        reported, not forced in."""
        start_day = parse_date(date_from, "date_from")
        end_day = parse_date(date_to, "date_to")
        if end_day < start_day:
            raise ValidationError("date_to cannot be before date_from.")
        if (end_day - start_day).days > 366:
            raise ValidationError(
                "Generate at most one year of sessions at a time.")
        slots = [s for s in self.list_timetable_slots(active_only=True)]
        created, skipped_existing, skipped_conflict = [], 0, []
        day = start_day
        while day <= end_day:
            for slot in slots:
                if slot["weekday"] != day.weekday():
                    continue
                if slot["effective_from"] and \
                        day.isoformat() < slot["effective_from"]:
                    continue
                if slot["effective_to"] and \
                        day.isoformat() > slot["effective_to"]:
                    continue
                start_t = parse_time(slot["start_time"])
                starts = datetime(day.year, day.month, day.day,
                                  start_t.hour, start_t.minute)
                ends = starts + timedelta(
                    minutes=slot["duration_minutes"])
                existing = self.store.one(
                    "SELECT id, status FROM class_sessions "
                    "WHERE slot_id=? AND starts_at=?",
                    (slot["id"], fmt_datetime(starts)))
                if existing:
                    skipped_existing += 1
                    continue
                try:
                    instructor = self.get_instructor(
                        slot["instructor_id"])
                    studio = self.get_studio(slot["studio_id"])
                    self._check_session_rules(
                        instructor, studio, slot["style"],
                        slot["is_pointe"], starts, ends,
                        slot["capacity"], slot["age_min"],
                        slot["age_max"])
                    self._check_resource_conflicts(
                        slot["instructor_id"], slot["studio_id"],
                        starts, ends)
                except (ConflictError, ValidationError) as exc:
                    skipped_conflict.append({
                        "slot_id": slot["id"],
                        "starts_at": fmt_datetime(starts),
                        "reason": str(exc)})
                    continue
                with self.store.write() as conn:
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO class_sessions(slot_id, "
                        "instructor_id, studio_id, style, title, kind, "
                        "level, starts_at, ends_at, capacity, is_pointe, "
                        "age_min, age_max, status, created_at) VALUES "
                        "(?,?,?,?,?,?,?,?,?,?,?,?,?,'scheduled',?)",
                        (slot["id"], slot["instructor_id"],
                         slot["studio_id"], slot["style"], slot["title"],
                         "regular", slot["level"], fmt_datetime(starts),
                         fmt_datetime(ends), slot["capacity"],
                         int(slot["is_pointe"]), slot["age_min"],
                         slot["age_max"], _now_text(now)))
                    if cur.lastrowid and cur.rowcount:
                        created.append(cur.lastrowid)
                    else:
                        skipped_existing += 1
            day += timedelta(days=1)
        return {"created": len(created), "created_ids": created,
                "skipped_existing": skipped_existing,
                "skipped_conflict": skipped_conflict}

    # --------------------------------------------------------------- booking
    def _effective_capacity(self, session):
        """Session capacity, capped by the room's current capacity
        (the room may have been shrunk after scheduling)."""
        studio = self.get_studio(session["studio_id"])
        return min(session["capacity"], studio["capacity"])

    def _check_session_still_valid(self, session):
        """Re-validate floor safety / instructor / room against
        their current state at booking time: editing a studio floor
        to concrete or deactivating an instructor after scheduling
        must not let new bookings into an unsafe class."""
        instructor = self.get_instructor(session["instructor_id"])
        studio = self.get_studio(session["studio_id"])
        if not instructor["active"]:
            raise ConflictError(
                "The instructor for this class is no longer active.")
        if session["style"] not in instructor["styles"]:
            raise ConflictError(
                f"{instructor['name']} no longer teaches "
                f"{session['style']}.")
        if not studio["active"]:
            raise ConflictError(
                "The studio room for this class is no longer active.")
        if not floor_is_safe_for(session["style"],
                                 session["is_pointe"],
                                 studio["floor_type"]):
            raise ConflictError(
                "Ballet/pointe classes require a sprung or marley "
                f"floor; {studio['name']} now has "
                f"{studio['floor_type']}.")

    def _check_student_can_book(self, student, session):
        self._check_session_still_valid(session)
        if student["status"] != "active":
            raise ConflictError(
                f"Student is {student['status']} and cannot book.")
        settings = self.store.settings()
        if settings.get("waiver_required") != "0":
            if not student["waiver_signed"]:
                raise ConflictError(
                    "Student has no signed waiver on file; booking "
                    "is blocked until one is signed.")
            if student["waiver_expires"] and student["waiver_expires"] \
                    < session["starts_at"][:10]:
                raise ConflictError(
                    "Student waiver expires "
                    f"{student['waiver_expires']}, before this class; "
                    "booking is blocked until it is renewed.")
        if session["age_min"] is not None or \
                session["age_max"] is not None:
            if not student["birthdate"]:
                raise ConflictError(
                    "This class has an age band and the student has "
                    "no birthdate on file.")
            age = age_on(student["birthdate"],
                         session["starts_at"][:10])
            if session["age_min"] is not None and age < session["age_min"]:
                raise ConflictError(
                    f"Student is {age}, below the class minimum "
                    f"age {session['age_min']}.")
            if session["age_max"] is not None and age > session["age_max"]:
                raise ConflictError(
                    f"Student is {age}, above the class maximum "
                    f"age {session['age_max']}.")
        starts = parse_datetime(session["starts_at"])
        ends = parse_datetime(session["ends_at"])
        rows = self.store.all(
            "SELECT b.id, s.starts_at, s.ends_at FROM bookings b "
            "JOIN class_sessions s ON s.id=b.session_id "
            "WHERE b.student_id=? AND b.status='booked'",
            (student["id"],))
        for row in rows:
            if overlaps(starts, ends, parse_datetime(row["starts_at"]),
                        parse_datetime(row["ends_at"])):
                raise ConflictError(
                    "Student already has a booking overlapping "
                    f"this class (booking {row['id']}).")

    def _resolve_credit(self, student, session, enrollment_id,
                        makeup_id):
        """Pick and validate the credit source for a booking.
        Returns (source, enrollment_row_or_None, makeup_row_or_None).
        Explicit ids are honoured; otherwise the earliest-expiring
        usable make-up wins, then the earliest-expiring enrollment."""
        session_day = session["starts_at"][:10]
        if makeup_id is not None and enrollment_id is not None:
            raise ValidationError(
                "Pass either an enrollment or a make-up credit, "
                "not both.")
        if makeup_id is not None:
            makeup = self.get_makeup(makeup_id)
            self._validate_makeup(makeup, student, session)
            return "makeup", None, makeup
        if enrollment_id is not None:
            enrollment = self.get_enrollment(enrollment_id)
            self._validate_enrollment(enrollment, student, session)
            source = ("unlimited" if enrollment["credits_total"] == 0
                      else "enrollment")
            return source, enrollment, None
        makeups = self.store.all(
            "SELECT * FROM makeup_credits WHERE student_id=? AND "
            "status='available' AND expires_on >= ? "
            "ORDER BY expires_on, id", (student["id"], session_day))
        for makeup in makeups:
            try:
                self._validate_makeup(makeup, student, session)
            except ConflictError:
                continue
            return "makeup", None, makeup
        enrollments = self.list_enrollments(student_id=student["id"],
                                            status="active")
        enrollments.sort(key=lambda e: (e["expires_on"], e["id"]))
        for enrollment in enrollments:
            try:
                self._validate_enrollment(enrollment, student, session)
            except ConflictError:
                continue
            source = ("unlimited" if enrollment["credits_total"] == 0
                      else "enrollment")
            return source, enrollment, None
        raise ConflictError(
            "Student has no usable credit (active enrollment or "
            "make-up) for this class.")

    def _validate_makeup(self, makeup, student, session):
        if makeup["student_id"] != student["id"]:
            raise ConflictError(
                "That make-up credit belongs to another student.")
        if makeup["status"] != "available":
            raise ConflictError(
                f"Make-up credit is {makeup['status']}, not available.")
        if makeup["expires_on"] < session["starts_at"][:10]:
            raise ConflictError(
                f"Make-up credit expired {makeup['expires_on']}.")
        if makeup["style_restriction"] and \
                makeup["style_restriction"] != session["style"]:
            raise ConflictError(
                "Make-up credit is restricted to "
                f"{makeup['style_restriction']} classes.")
        if makeup["enrollment_id"]:
            enrollment = self.store.one(
                "SELECT status FROM enrollments WHERE id=?",
                (makeup["enrollment_id"],))
            if enrollment and enrollment["status"] in (
                    "cancelled", "expired", "completed"):
                raise ConflictError(
                    "That make-up credit's enrollment has ended.")

    def _validate_enrollment(self, enrollment, student, session):
        if enrollment["student_id"] != student["id"]:
            raise ConflictError(
                "That enrollment belongs to another student.")
        if enrollment["status"] != "active":
            raise ConflictError(
                f"Enrollment is {enrollment['status']}, not active.")
        session_day = session["starts_at"][:10]
        if session_day < enrollment["starts_on"] or \
                session_day > enrollment["expires_on"]:
            raise ConflictError(
                "Class date is outside the enrollment validity "
                f"window ({enrollment['starts_on']} to "
                f"{enrollment['expires_on']}).")
        plan = self.get_plan(enrollment["plan_id"])
        if plan["style_restriction"] and \
                plan["style_restriction"] != session["style"]:
            raise ConflictError(
                f"Plan is restricted to {plan['style_restriction']} "
                "classes.")
        if enrollment["credits_total"] > 0 and \
                enrollment["credits_used"] >= enrollment["credits_total"]:
            raise ConflictError("Enrollment has no credits remaining.")

    def _insert_booking(self, conn, session, student, source, enrollment,
                        makeup, now):
        cur = conn.execute(
            "INSERT INTO bookings(session_id, student_id, "
            "enrollment_id, makeup_id, credit_source, status, "
            "attendance, booked_at) VALUES (?,?,?,?,?,'booked',"
            "'pending',?)",
            (session["id"], student["id"],
             enrollment["id"] if enrollment else
             (makeup["enrollment_id"] if makeup else None),
             makeup["id"] if makeup else None, source, _now_text(now)))
        booking_id = cur.lastrowid
        if source == "enrollment":
            conn.execute(
                "UPDATE enrollments SET credits_used = credits_used + 1 "
                "WHERE id=?", (enrollment["id"],))
        elif source == "makeup":
            conn.execute(
                "UPDATE makeup_credits SET status='used', "
                "used_booking_id=? WHERE id=?",
                (booking_id, makeup["id"]))
        return booking_id

    @_mutating
    def book(self, session_id, student_id, enrollment_id=None,
             makeup_id=None, now=None):
        session = self.get_session(session_id)
        student = self.get_student(student_id)
        if session["status"] != "scheduled":
            raise ConflictError(
                f"Cannot book a {session['status']} class.")
        if parse_datetime(session["starts_at"]) <= self._now_dt(now):
            raise ConflictError(
                "That class has already started; past classes "
                "cannot be booked.")
        if session["booked_count"] >= self._effective_capacity(session):
            raise ConflictError(
                "Class is full; add the student to the waitlist.")
        already = self.store.one(
            "SELECT id FROM bookings WHERE session_id=? AND "
            "student_id=? AND status='booked'",
            (session["id"], student["id"]))
        if already:
            raise ConflictError("Student is already booked into "
                                "this class.")
        self._check_student_can_book(student, session)
        source, enrollment, makeup = self._resolve_credit(
            student, session, enrollment_id, makeup_id)
        with self.store.write() as conn:
            booking_id = self._insert_booking(
                conn, session, student, source, enrollment, makeup, now)
        return self.get_booking(booking_id)

    def list_bookings(self, session_id=None, student_id=None,
                      status=None):
        sql = "SELECT * FROM bookings WHERE 1=1"
        params = []
        if session_id is not None:
            sql += " AND session_id = ?"
            params.append(require_positive_int(session_id, "session_id"))
        if student_id is not None:
            sql += " AND student_id = ?"
            params.append(require_positive_int(student_id, "student_id"))
        if status:
            if status not in ("booked", "cancelled"):
                raise ValidationError("Unknown booking status.")
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY id"
        return self.store.all(sql, params)

    def _issue_makeup(self, conn, booking, session, reason, now):
        settings = self.store.settings()
        issued = self._now_dt(now).date()
        expires = issued + timedelta(
            days=self._setting_int("makeup_expiry_days"))
        plan_style = ""
        if booking["enrollment_id"]:
            enrollment = self.store.one(
                "SELECT plan_id FROM enrollments WHERE id=?",
                (booking["enrollment_id"],))
            if enrollment:
                plan = self.store.one(
                    "SELECT style_restriction FROM plans WHERE id=?",
                    (enrollment["plan_id"],))
                plan_style = plan["style_restriction"] if plan else ""
        cur = conn.execute(
            "INSERT INTO makeup_credits(student_id, enrollment_id, "
            "source_booking_id, style_restriction, status, issued_on, "
            "expires_on, reason) VALUES (?,?,?,?, 'available', ?,?,?)",
            (booking["student_id"], booking["enrollment_id"],
             booking["id"], plan_style or session["style"],
             issued.isoformat(), expires.isoformat(), reason))
        return cur.lastrowid

    def _settle_cancelled_booking(self, conn, booking, session, outcome,
                                  now, reason, charge_fee):
        """Apply the cancellation policy to one booking inside an
        open transaction. Exactly one of: make-up issued, make-up
        restored, credit released (unlimited), credit consumed
        (late) — never both a refund and a make-up."""
        fee_invoice_id = None
        makeup_id = None
        source = booking["credit_source"]
        if booking["attendance"] != "pending":
            # Already settled (e.g. excused absence issued its
            # make-up): exactly one settlement per credit, so the
            # cancellation itself issues nothing more.
            settlement = booking["settlement"] or "cancelled_no_credit"
            conn.execute(
                "UPDATE bookings SET status='cancelled', "
                "cancelled_at=?, cancel_reason=? WHERE id=?",
                (_now_text(now), reason, booking["id"]))
            return {"settlement": settlement, "makeup_id": None,
                    "fee_invoice_id": None}
        if outcome == "timely":
            if source == "enrollment":
                makeup_id = self._issue_makeup(
                    conn, booking, session, reason, now)
                settlement = "cancelled_makeup"
            elif source == "makeup":
                conn.execute(
                    "UPDATE makeup_credits SET status='available', "
                    "used_booking_id=NULL WHERE id=? AND status='used'",
                    (booking["makeup_id"],))
                settlement = "cancelled_released"
            else:  # unlimited
                settlement = "cancelled_released"
        else:  # late: credit is consumed, optional fee
            settlement = "cancelled_consumed"
            fee = self._setting_int("late_cancel_fee_cents")
            if charge_fee and fee > 0:
                fee_invoice_id = self._insert_invoice(
                    conn, booking["student_id"], "fee",
                    f"Late cancellation fee for class "
                    f"{session['id']} ({session['style']})",
                    fee, _today_text(
                        parse_datetime(now).date() if now else None),
                    now=now)
        conn.execute(
            "UPDATE bookings SET status='cancelled', "
            "attendance='cancelled', settlement=?, fee_invoice_id=?, "
            "cancelled_at=?, cancel_reason=? WHERE id=?",
            (settlement, fee_invoice_id, _now_text(now), reason,
             booking["id"]))
        return {"settlement": settlement, "makeup_id": makeup_id,
                "fee_invoice_id": fee_invoice_id}

    @_mutating
    def cancel_booking(self, booking_id, now=None, reason="student"):
        booking = self.get_booking(booking_id)
        if booking["status"] == "cancelled":
            return {**booking, "already_cancelled": True}
        if booking["attendance"] != "pending":
            raise ConflictError(
                "Attendance for this booking is already settled as "
                f"'{booking['attendance']}'; reverse the attendance "
                "first. Cancelling now would settle the same credit "
                "twice.")
        session = self.get_session(booking["session_id"])
        if session["status"] != "scheduled":
            raise ConflictError(
                "Bookings of a completed or cancelled class cannot "
                "be cancelled individually.")
        now_dt = self._now_dt(now)
        outcome = cancellation_outcome(
            now_dt, session["starts_at"],
            int(self.store.settings()["free_cancel_hours"]))
        with self.store.write() as conn:
            result = self._settle_cancelled_booking(
                conn, booking, session, outcome, now_dt,
                optional_text(reason, "reason", 200) or "student",
                charge_fee=True)
        cancelled = self.get_booking(booking["id"])
        cancelled.update(result)
        cancelled["outcome"] = outcome
        cancelled["promoted"] = self._promote_waitlist(session["id"],
                                                      now=now_dt)
        return cancelled

    @_mutating
    def cancel_session(self, session_id, by="studio", now=None,
                       reason=""):
        """Studio/instructor cancellation: every booked student gets
        a make-up (or their make-up back); nobody is charged a fee
        and no credit is consumed."""
        session = self.get_session(session_id)
        if by not in ("studio", "instructor"):
            raise ValidationError("by must be 'studio' or 'instructor'.")
        if session["status"] in ("cancelled_studio",
                                 "cancelled_instructor"):
            return {**session, "already_cancelled": True,
                    "bookings_settled": 0}
        if session["status"] == "completed":
            raise ConflictError("A completed class cannot be cancelled.")
        now_dt = self._now_dt(now)
        bookings = self.list_bookings(session_id=session["id"],
                                      status="booked")
        with self.store.write() as conn:
            conn.execute(
                "UPDATE class_sessions SET status=? WHERE id=?",
                (f"cancelled_{by}", session["id"]))
            for booking in bookings:
                self._settle_cancelled_booking(
                    conn, booking, session, "timely", now_dt,
                    reason or f"cancelled_by_{by}", charge_fee=False)
            conn.execute(
                "UPDATE waitlist SET status='expired' WHERE "
                "session_id=? AND status='waiting'", (session["id"],))
        result = self.get_session(session["id"])
        result["bookings_settled"] = len(bookings)
        return result

    # ------------------------------------------------------------ attendance
    @_mutating
    def mark_attendance(self, booking_id, attendance, now=None):
        """Settle attendance. Idempotent for the same status; changing
        away from 'excused' voids the make-up it issued (and fails if
        that make-up was already spent), changing to 'excused'
        issues exactly one make-up for credit-backed bookings."""
        booking = self.get_booking(booking_id)
        attendance = require_choice(attendance, ATTENDANCE_STATUSES,
                                    "attendance")
        if attendance in ("pending", "cancelled"):
            raise ValidationError(
                "Attendance must be present, absent, late or excused.")
        if booking["status"] != "booked":
            raise ConflictError(
                "Attendance cannot be marked on a cancelled booking.")
        if booking["attendance"] == attendance:
            return {**booking, "idempotent": True}
        session = self.get_session(booking["session_id"])
        now_dt = self._now_dt(now)
        if attendance in ("present", "late", "absent") and \
                now_dt < parse_datetime(session["starts_at"]):
            raise ConflictError(
                f"Attendance '{attendance}' cannot be marked before "
                f"the class starts ({session['starts_at']}); "
                "'excused' may be reported in advance.")
        if attendance == "excused" and booking["enrollment_id"]:
            enrollment = self.get_enrollment(booking["enrollment_id"])
            if enrollment["status"] in ("cancelled", "expired",
                                        "completed"):
                raise ConflictError(
                    "That enrollment has ended; an excused absence "
                    "cannot issue a new make-up credit for it.")
        with self.store.write() as conn:
            if booking["attendance"] == "excused":
                self._reverse_excused(conn, booking)
            settlement = ""
            makeup_id = None
            if attendance == "excused":
                if booking["credit_source"] == "enrollment":
                    makeup_id = self._issue_makeup(
                        conn, booking, session, "excused_absence", now_dt)
                    settlement = "excused_makeup"
                elif booking["credit_source"] == "makeup":
                    conn.execute(
                        "UPDATE makeup_credits SET status='available', "
                        "used_booking_id=NULL WHERE id=? "
                        "AND status='used'", (booking["makeup_id"],))
                    settlement = "excused_released"
                else:
                    settlement = "excused_released"
            conn.execute(
                "UPDATE bookings SET attendance=?, settlement=? "
                "WHERE id=?", (attendance, settlement, booking["id"]))
        result = self.get_booking(booking["id"])
        result["makeup_id"] = makeup_id
        return result

    def _reverse_excused(self, conn, booking):
        if booking["settlement"] == "excused_makeup":
            makeup = self.store.one(
                "SELECT * FROM makeup_credits WHERE source_booking_id=? "
                "AND reason='excused_absence' ORDER BY id DESC",
                (booking["id"],))
            if makeup and makeup["status"] == "used":
                raise ConflictError(
                    "The make-up issued for this excused absence was "
                    "already spent; attendance cannot be reversed.")
            if makeup and makeup["status"] == "available":
                conn.execute(
                    "UPDATE makeup_credits SET status='void' WHERE id=?",
                    (makeup["id"],))
        elif booking["settlement"] == "excused_released" and \
                booking["credit_source"] == "makeup":
            makeup = self.store.one(
                "SELECT * FROM makeup_credits WHERE id=?",
                (booking["makeup_id"],))
            if makeup and makeup["status"] != "available":
                raise ConflictError(
                    "The restored make-up credit is no longer "
                    "available; attendance cannot be reversed.")
            conn.execute(
                "UPDATE makeup_credits SET status='used', "
                "used_booking_id=? WHERE id=?",
                (booking["id"], booking["makeup_id"]))

    def class_roster(self, session_id):
        session = self.get_session(session_id)
        bookings = self.list_bookings(session_id=session["id"])
        for booking in bookings:
            student = self.get_student(booking["student_id"])
            booking["student_name"] = student["name"]
            booking["student_level"] = student["level"]
        waitlist = self.list_waitlist(session_id=session["id"])
        return {"session": session, "bookings": bookings,
                "waitlist": waitlist}

    @_mutating
    def add_class_note(self, session_id, text, student_id=None,
                       note_type="class", now=None):
        session = self.get_session(session_id)
        note_type = require_choice(
            note_type, ("class", "choreography", "rehearsal", "student"),
            "note_type")
        if student_id is not None:
            self.get_student(student_id)
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO class_notes(session_id, student_id, "
                "note_type, text, created_at) VALUES (?,?,?,?,?)",
                (session["id"], student_id, note_type,
                 require_text(text, "text", 4000), _now_text(now)))
            note_id = cur.lastrowid
            if note_type == "choreography":
                conn.execute(
                    "UPDATE class_sessions SET choreography_notes = "
                    "TRIM(choreography_notes || char(10) || ?) "
                    "WHERE id=?",
                    (require_text(text, "text", 4000), session["id"]))
        return self._get("class_notes", note_id, "class note")

    def list_class_notes(self, session_id):
        self.get_session(session_id)
        return self.store.all(
            "SELECT * FROM class_notes WHERE session_id=? ORDER BY id",
            (session_id,))

    # -------------------------------------------------------------- waitlist
    @_mutating
    def join_waitlist(self, session_id, student_id, enrollment_id=None,
                      makeup_id=None, expires_at="", now=None):
        session = self.get_session(session_id)
        student = self.get_student(student_id)
        if session["status"] != "scheduled":
            raise ConflictError(
                f"Cannot waitlist for a {session['status']} class.")
        if parse_datetime(session["starts_at"]) <= self._now_dt(now):
            raise ConflictError(
                "That class has already started; past classes "
                "cannot be waitlisted.")
        if self.store.one(
                "SELECT id FROM bookings WHERE session_id=? AND "
                "student_id=? AND status='booked'",
                (session["id"], student["id"])):
            raise ConflictError("Student is already booked.")
        if self.store.one(
                "SELECT id FROM waitlist WHERE session_id=? AND "
                "student_id=? AND status='waiting'",
                (session["id"], student["id"])):
            raise ConflictError("Student is already on the waitlist.")
        # Validate eligibility up front so the queue is meaningful,
        # but credit is only consumed on promotion.
        self._check_student_can_book(student, session)
        self._resolve_credit(student, session, enrollment_id, makeup_id)
        expires = (fmt_datetime(expires_at)
                   if str(expires_at or "").strip() else "")
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO waitlist(session_id, student_id, "
                "enrollment_id, makeup_id, status, created_at, "
                "expires_at) VALUES (?,?,?,?, 'waiting', ?,?)",
                (session["id"], student["id"], enrollment_id, makeup_id,
                 _now_text(now), expires))
            waitlist_id = cur.lastrowid
        # If a place is actually free, promote immediately in order.
        promoted = self._promote_waitlist(session["id"], now=now)
        entry = self._get("waitlist", waitlist_id, "waitlist entry")
        entry["promoted"] = promoted
        return entry

    def list_waitlist(self, session_id=None, status=None):
        sql = "SELECT * FROM waitlist WHERE 1=1"
        params = []
        if session_id is not None:
            sql += " AND session_id = ?"
            params.append(require_positive_int(session_id, "session_id"))
        if status:
            if status not in ("waiting", "promoted", "cancelled",
                              "expired"):
                raise ValidationError("Unknown waitlist status.")
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY id"
        rows = self.store.all(sql, params)
        for row in rows:
            row["student_name"] = self.get_student(
                row["student_id"])["name"]
        return rows

    @_mutating
    def cancel_waitlist(self, waitlist_id):
        entry = self._get("waitlist", waitlist_id, "waitlist entry")
        if entry["status"] != "waiting":
            raise ConflictError(
                f"Waitlist entry is {entry['status']}.")
        with self.store.write() as conn:
            conn.execute(
                "UPDATE waitlist SET status='cancelled' WHERE id=?",
                (entry["id"],))
        return self._get("waitlist", entry["id"], "waitlist entry")

    @_mutating
    def _promote_waitlist(self, session_id, now=None):
        """Fill free places from the waitlist in order. Entries that
        are no longer eligible (credits spent, waiver expired,
        overlapping booking) stay waiting and the next in line is
        tried; expired entries are marked expired."""
        promoted = []
        now_dt = self._now_dt(now)
        while True:
            session = self.get_session(session_id)
            if session["status"] != "scheduled":
                break
            if parse_datetime(session["starts_at"]) <= now_dt:
                with self.store.write() as conn:
                    conn.execute(
                        "UPDATE waitlist SET status='expired' WHERE "
                        "session_id=? AND status='waiting'",
                        (session_id,))
                break
            if session["booked_count"] >= \
                    self._effective_capacity(session):
                break
            entries = self.store.all(
                "SELECT * FROM waitlist WHERE session_id=? AND "
                "status='waiting' ORDER BY id", (session_id,))
            if not entries:
                break
            progressed = False
            for entry in entries:
                if entry["expires_at"] and \
                        parse_datetime(entry["expires_at"]) < now_dt:
                    with self.store.write() as conn:
                        conn.execute(
                            "UPDATE waitlist SET status='expired' "
                            "WHERE id=?", (entry["id"],))
                    progressed = True
                    continue
                student = self.get_student(entry["student_id"])
                try:
                    self._check_student_can_book(student, session)
                    source, enrollment, makeup = self._resolve_credit(
                        student, session, entry["enrollment_id"],
                        entry["makeup_id"])
                except ConflictError:
                    continue
                with self.store.write() as conn:
                    booking_id = self._insert_booking(
                        conn, session, student, source, enrollment,
                        makeup, now_dt)
                    conn.execute(
                        "UPDATE waitlist SET status='promoted', "
                        "promoted_booking_id=? WHERE id=?",
                        (booking_id, entry["id"]))
                promoted.append({"waitlist_id": entry["id"],
                                 "booking_id": booking_id,
                                 "student_id": student["id"]})
                progressed = True
                break
            if not progressed:
                break
        return promoted

    @_mutating
    def promote_waitlist(self, session_id, now=None):
        self.get_session(session_id)
        return {"promoted": self._promote_waitlist(session_id, now=now)}

    # ----------------------------------------------------------- performances
    @_mutating
    def add_performance(self, title, starts_at, venue="",
                        ticket_price_cents=0, ticket_capacity=0,
                        notes=""):
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO performances(title, venue, starts_at, "
                "ticket_price_cents, ticket_capacity, status, notes) "
                "VALUES (?,?,?,?,?,'scheduled',?)",
                (require_text(title, "title", 300),
                 optional_text(venue, "venue", 300),
                 fmt_datetime(starts_at),
                 require_nonnegative_int(ticket_price_cents,
                                         "ticket_price_cents"),
                 require_nonnegative_int(ticket_capacity,
                                         "ticket_capacity"),
                 optional_text(notes, "notes", 2000)))
            performance_id = cur.lastrowid
        return self.get_performance(performance_id)

    def list_performances(self):
        return [self.get_performance(r["id"]) for r in self.store.all(
            "SELECT id FROM performances ORDER BY starts_at, id")]

    @_mutating
    def set_performance_status(self, performance_id, status):
        """scheduled -> completed|cancelled; both are terminal.
        Cancelling surfaces outstanding ticket sales so refunds are
        not silently forgotten (refund each sale explicitly with
        cancel_ticket_sale(refund=True))."""
        performance = self.get_performance(performance_id)
        status = require_choice(
            status, ("scheduled", "completed", "cancelled"), "status")
        current = performance["status"]
        if status == current:
            result = performance
        elif current != "scheduled":
            raise ConflictError(
                f"A {current} performance cannot become {status}; "
                "completed and cancelled are terminal.")
        else:
            with self.store.write() as conn:
                conn.execute(
                    "UPDATE performances SET status=? WHERE id=?",
                    (status, performance["id"]))
            result = self.get_performance(performance["id"])
        if result["status"] == "cancelled":
            sales = [row for row in self.list_ticket_sales(
                performance_id=performance["id"])
                if row["status"] == "sold"]
            collected = 0
            for sale in sales:
                if sale["invoice_id"]:
                    collected += self._invoice_refundable(
                        sale["invoice_id"])
            result["outstanding_ticket_sales"] = {
                "sales": len(sales),
                "quantity": sum(row["quantity"] for row in sales),
                "gross_cents": sum(row["total_cents"] for row in sales),
                "refund_due_cents": collected,
            }
        return result

    @_mutating
    def assign_cast(self, performance_id, student_id, role="",
                    piece="", notes=""):
        performance = self.get_performance(performance_id)
        student = self.get_student(student_id)
        if performance["status"] != "scheduled":
            raise ConflictError(
                f"Performance is {performance['status']}; cast "
                "changes are closed.")
        if student["status"] == "left":
            raise ConflictError("A student who left cannot be cast.")
        piece = optional_text(piece, "piece", 300)
        if self.store.one(
                "SELECT id FROM cast_assignments WHERE "
                "performance_id=? AND student_id=? AND piece=?",
                (performance["id"], student["id"], piece)):
            raise ConflictError(
                "Student is already cast in that piece.")
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO cast_assignments(performance_id, "
                "student_id, role, piece, notes) VALUES (?,?,?,?,?)",
                (performance["id"], student["id"],
                 optional_text(role, "role", 300), piece,
                 optional_text(notes, "notes", 1000)))
            cast_id = cur.lastrowid
        return self._get("cast_assignments", cast_id, "cast assignment")

    def list_cast(self, performance_id):
        self.get_performance(performance_id)
        rows = self.store.all(
            "SELECT * FROM cast_assignments WHERE performance_id=? "
            "ORDER BY piece, role, id", (performance_id,))
        for row in rows:
            row["student_name"] = self.get_student(
                row["student_id"])["name"]
            row["costumes"] = self.store.all(
                "SELECT ca.*, ci.name AS costume_name FROM "
                "costume_assignments ca JOIN costume_items ci "
                "ON ci.id=ca.costume_id WHERE ca.cast_assignment_id=?",
                (row["id"],))
        return rows

    @_mutating
    def remove_cast(self, cast_assignment_id):
        cast = self._get("cast_assignments", cast_assignment_id,
                         "cast assignment")
        performance = self.get_performance(cast["performance_id"])
        if performance["status"] != "scheduled":
            raise ConflictError(
                f"Performance is {performance['status']}; cast "
                "changes are closed.")
        with self.store.write() as conn:
            conn.execute("DELETE FROM cast_assignments WHERE id=?",
                         (cast["id"],))
        return {"removed": cast["id"]}

    @_mutating
    def sell_tickets(self, performance_id, quantity, buyer_name="",
                     student_id=None, sold_on=None, now=None):
        performance = self.get_performance(performance_id)
        quantity = require_positive_int(quantity, "quantity")
        if performance["status"] != "scheduled":
            raise ConflictError(
                f"Performance is {performance['status']}; ticket "
                "sales are closed.")
        if quantity > performance["tickets_remaining"]:
            raise ConflictError(
                f"Only {performance['tickets_remaining']} tickets "
                "remain.")
        if student_id is not None:
            self.get_student(student_id)
        total = quantity * performance["ticket_price_cents"]
        sold = self._today(sold_on).isoformat()
        with self.store.write() as conn:
            invoice_id = None
            if total > 0:
                invoice_id = self._insert_invoice(
                    conn, student_id, "ticket",
                    f"{quantity} ticket(s) for "
                    f"{performance['title']}", total, sold, sold,
                    now=now)
            cur = conn.execute(
                "INSERT INTO ticket_sales(performance_id, buyer_name, "
                "student_id, quantity, unit_price_cents, total_cents, "
                "status, sold_on, invoice_id) VALUES "
                "(?,?,?,?,?,?,'sold',?,?)",
                (performance["id"],
                 optional_text(buyer_name, "buyer_name", 200),
                 student_id, quantity,
                 performance["ticket_price_cents"], total, sold,
                 invoice_id))
            sale_id = cur.lastrowid
        return self._get("ticket_sales", sale_id, "ticket sale")

    @_mutating
    def cancel_ticket_sale(self, ticket_sale_id, refund=False):
        sale = self._get("ticket_sales", ticket_sale_id, "ticket sale")
        if sale["status"] != "sold":
            raise ConflictError(f"Ticket sale is {sale['status']}.")
        invoice = (self.get_invoice(sale["invoice_id"])
                   if sale["invoice_id"] else None)
        if invoice and invoice["paid_cents"] > 0 and not refund:
            raise ConflictError(
                "Tickets were paid for; pass refund=True to refund "
                "and release them.")
        with self.store.write() as conn:
            conn.execute(
                "UPDATE ticket_sales SET status=? WHERE id=?",
                ("refunded" if refund else "cancelled", sale["id"]))
            if invoice:
                if invoice["paid_cents"] > 0:
                    conn.execute(
                        "INSERT INTO payments(invoice_id, kind, method, "
                        "amount_cents, paid_on, note) VALUES "
                        "(?,'refund','cash',?,date('now'),"
                        "'ticket refund')",
                        (invoice["id"], invoice["paid_cents"]))
                conn.execute(
                    "UPDATE invoices SET status='void' WHERE id=?",
                    (invoice["id"],))
        return self._get("ticket_sales", sale["id"], "ticket sale")

    def list_ticket_sales(self, performance_id=None):
        sql = "SELECT * FROM ticket_sales WHERE 1=1"
        params = []
        if performance_id is not None:
            sql += " AND performance_id=?"
            params.append(require_positive_int(performance_id,
                                               "performance_id"))
        sql += " ORDER BY id"
        return self.store.all(sql, params)

    # --------------------------------------------------------------- costumes
    @_mutating
    def add_costume(self, name, size="", color="", quantity=1,
                    deposit_cents=0, rental_cents=0, condition="good",
                    notes=""):
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO costume_items(name, size, color, quantity, "
                "deposit_cents, rental_cents, condition, active, notes) "
                "VALUES (?,?,?,?,?,?,?,1,?)",
                (require_text(name, "name", 300),
                 optional_text(size, "size", 50),
                 optional_text(color, "color", 100),
                 require_positive_int(quantity, "quantity"),
                 require_nonnegative_int(deposit_cents, "deposit_cents"),
                 require_nonnegative_int(rental_cents, "rental_cents"),
                 require_choice(condition,
                                ("new", "good", "worn", "damaged",
                                 "retired"), "condition"),
                 optional_text(notes, "notes", 1000)))
            costume_id = cur.lastrowid
        return self.get_costume(costume_id)

    def list_costumes(self, available_only=False):
        rows = [self.get_costume(r["id"]) for r in self.store.all(
            "SELECT id FROM costume_items ORDER BY name, size, id")]
        if available_only:
            rows = [r for r in rows if r["available_qty"] > 0
                    and r["active"]]
        return rows

    @_mutating
    def assign_costume(self, cast_assignment_id, costume_id, size="",
                       notes=""):
        cast = self._get("cast_assignments", cast_assignment_id,
                         "cast assignment")
        costume = self.get_costume(costume_id)
        performance = self.get_performance(cast["performance_id"])
        if performance["status"] != "scheduled":
            raise ConflictError(
                f"Performance is {performance['status']}; costume "
                "assignments are closed.")
        if not costume["active"] or costume["condition"] == "retired":
            raise ConflictError("That costume is not available.")
        if self.store.one(
                "SELECT id FROM costume_assignments WHERE "
                "cast_assignment_id=? AND costume_id=?",
                (cast["id"], costume["id"])):
            raise ConflictError("That costume is already assigned.")
        assigned = self.store.scalar(
            "SELECT COUNT(*) FROM costume_assignments ca "
            "JOIN cast_assignments c ON c.id = ca.cast_assignment_id "
            "JOIN performances p ON p.id = c.performance_id "
            "WHERE ca.costume_id=? AND p.status='scheduled'",
            (costume["id"],))
        if assigned >= costume["quantity"]:
            raise ConflictError(
                f"All {costume['quantity']} of that costume are "
                "already assigned to cast members.")
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO costume_assignments(cast_assignment_id, "
                "costume_id, size, notes) VALUES (?,?,?,?)",
                (cast["id"], costume["id"],
                 optional_text(size, "size", 50) or costume["size"],
                 optional_text(notes, "notes", 1000)))
            assignment_id = cur.lastrowid
        return self._get("costume_assignments", assignment_id,
                         "costume assignment")

    @_mutating
    def loan_costume(self, costume_id, student_id, due_on, quantity=1,
                     loaned_on=None, now=None):
        """Loan a costume. Rental fee is invoiced; the deposit is
        recorded on the loan and held separately — it is not revenue
        and never appears on the rental invoice."""
        costume = self.get_costume(costume_id)
        student = self.get_student(student_id)
        quantity = require_positive_int(quantity, "quantity")
        if not costume["active"] or costume["condition"] == "retired":
            raise ConflictError("That costume is not available to loan.")
        if quantity > costume["available_qty"]:
            raise ConflictError(
                f"Only {costume['available_qty']} of that costume "
                "are available.")
        loaned = parse_date(loaned_on or self._today(), "loaned_on")
        due = parse_date(due_on, "due_on")
        if due < loaned:
            raise ValidationError("due_on cannot be before loaned_on.")
        deposit = costume["deposit_cents"] * quantity
        rental = costume["rental_cents"] * quantity
        with self.store.write() as conn:
            invoice_id = None
            if rental > 0:
                invoice_id = self._insert_invoice(
                    conn, student["id"], "costume_rental",
                    f"Costume rental: {costume['name']} x{quantity}",
                    rental, loaned.isoformat(), loaned.isoformat(),
                    now=now)
            cur = conn.execute(
                "INSERT INTO costume_loans(costume_id, student_id, "
                "quantity, loaned_on, due_on, status, deposit_cents, "
                "rental_invoice_id) VALUES (?,?,?,?,?,'active',?,?)",
                (costume["id"], student["id"], quantity,
                 loaned.isoformat(), due.isoformat(), deposit,
                 invoice_id))
            loan_id = cur.lastrowid
        return self._get("costume_loans", loan_id, "costume loan")

    @_mutating
    def return_costume(self, loan_id, returned_on=None,
                       damage_fee_cents=0, damage_notes="", now=None):
        """Return a loan: late days and damage become a fee invoice;
        the deposit is refunded minus fees applied from it, and any
        fee beyond the deposit stays as an open invoice balance."""
        loan = self._get("costume_loans", loan_id, "costume loan")
        if loan["status"] != "active":
            raise ConflictError(f"Loan is {loan['status']}.")
        returned = parse_date(returned_on or self._today(),
                              "returned_on")
        if returned.isoformat() < loan["loaned_on"]:
            raise ValidationError(
                "returned_on cannot be before loaned_on.")
        damage_fee = require_nonnegative_int(damage_fee_cents,
                                             "damage_fee_cents")
        late_days = max(0, (returned
                            - parse_date(loan["due_on"])).days)
        late_fee = late_days * int(
            self.store.settings()["costume_late_fee_cents_per_day"]) \
            * loan["quantity"]
        total_fee = late_fee + damage_fee
        deposit_applied = min(loan["deposit_cents"], total_fee)
        deposit_refunded = loan["deposit_cents"] - deposit_applied
        with self.store.write() as conn:
            fee_invoice_id = None
            if total_fee > 0:
                fee_invoice_id = self._insert_invoice(
                    conn, loan["student_id"], "fee",
                    f"Costume fees (late {late_days}d, damage) "
                    f"loan {loan['id']}", total_fee,
                    returned.isoformat(), returned.isoformat(), now=now)
                if deposit_applied > 0:
                    conn.execute(
                        "INSERT INTO payments(invoice_id, kind, method, "
                        "amount_cents, paid_on, note, created_at) "
                        "VALUES (?,'deposit_applied','other',?,?,"
                        "'applied from costume deposit',?)",
                        (fee_invoice_id, deposit_applied,
                         returned.isoformat(), _now_text(now)))
                    if deposit_applied == total_fee:
                        conn.execute(
                            "UPDATE invoices SET status='paid' "
                            "WHERE id=?", (fee_invoice_id,))
            conn.execute(
                "UPDATE costume_loans SET status='returned', "
                "returned_on=?, deposit_refunded_cents=?, "
                "fee_invoice_id=?, damage_notes=? WHERE id=?",
                (returned.isoformat(), deposit_refunded, fee_invoice_id,
                 optional_text(damage_notes, "damage_notes", 1000),
                 loan["id"]))
        result = self._get("costume_loans", loan["id"], "costume loan")
        result["late_days"] = late_days
        result["late_fee_cents"] = late_fee
        result["damage_fee_cents"] = damage_fee
        result["deposit_applied_cents"] = deposit_applied
        return result

    def list_costume_loans(self, student_id=None, status=None,
                           overdue_only=False, today=None):
        sql = "SELECT * FROM costume_loans WHERE 1=1"
        params = []
        if student_id is not None:
            sql += " AND student_id=?"
            params.append(require_positive_int(student_id, "student_id"))
        if status:
            if status not in ("active", "returned", "cancelled",
                              "lost"):
                raise ValidationError("Unknown loan status.")
            sql += " AND status=?"
            params.append(status)
        if overdue_only:
            sql += " AND status='active' AND due_on < ?"
            params.append(self._today(today).isoformat())
        sql += " ORDER BY due_on, id"
        rows = self.store.all(sql, params)
        for row in rows:
            row["costume_name"] = self.get_costume(
                row["costume_id"])["name"]
            row["student_name"] = self.get_student(
                row["student_id"])["name"]
        return rows

    # ----------------------------------------------------------------- retail
    @_mutating
    def add_product(self, sku, name, price_cents, stock_qty=0,
                    low_stock_qty=0, category="dancewear"):
        sku = require_text(sku, "sku", 100)
        if self.store.one("SELECT id FROM products WHERE lower(sku) = "
                          "lower(?)", (sku,)):
            raise ConflictError(f"A product with SKU {sku!r} exists.")
        with self.store.write() as conn:
            cur = conn.execute(
                "INSERT INTO products(sku, name, category, price_cents, "
                "stock_qty, low_stock_qty, active) "
                "VALUES (?,?,?,?,?,?,1)",
                (sku, require_text(name, "name", 300),
                 require_choice(category,
                                ("dancewear", "shoes", "accessories",
                                 "other"), "category"),
                 require_nonnegative_int(price_cents, "price_cents"),
                 require_nonnegative_int(stock_qty, "stock_qty"),
                 require_nonnegative_int(low_stock_qty,
                                         "low_stock_qty")))
            product_id = cur.lastrowid
        return self.get_product(product_id)

    def list_products(self, low_stock_only=False):
        rows = [self.get_product(r["id"]) for r in self.store.all(
            "SELECT id FROM products ORDER BY name, id")]
        if low_stock_only:
            rows = [r for r in rows if r["low_stock"]]
        return rows

    @_mutating
    def adjust_stock(self, product_id, delta):
        product = self.get_product(product_id)
        delta = require_int(delta, "delta")
        if delta == 0:
            raise ValidationError("delta must not be zero.")
        if product["stock_qty"] + delta < 0:
            raise ConflictError("Stock cannot go below zero.")
        with self.store.write() as conn:
            conn.execute(
                "UPDATE products SET stock_qty = stock_qty + ? "
                "WHERE id=?", (delta, product["id"]))
        return self.get_product(product["id"])

    @_mutating
    def sell(self, items, student_id=None, buyer_name="", sold_on=None,
             now=None):
        """Retail sale: stock decrements and an invoice is created in
        one transaction; any short line rejects the whole sale."""
        if not isinstance(items, (list, tuple)) or not items:
            raise ValidationError("A sale needs at least one item.")
        if student_id is not None:
            self.get_student(student_id)
        lines = []
        seen = {}
        for item in items:
            if not isinstance(item, dict):
                raise ValidationError(
                    "Each sale item must be an object with "
                    "product_id and quantity.")
            product = self.get_product(item.get("product_id"))
            quantity = require_positive_int(item.get("quantity"),
                                            "quantity")
            seen[product["id"]] = seen.get(product["id"], 0) + quantity
            if seen[product["id"]] > product["stock_qty"]:
                raise ConflictError(
                    f"Not enough stock for {product['name']} "
                    f"({product['stock_qty']} available).")
            if not product["active"]:
                raise ConflictError(f"{product['name']} is not active.")
            lines.append((product, quantity))
        total = sum(p["price_cents"] * q for p, q in lines)
        sold = self._today(sold_on).isoformat()
        with self.store.write() as conn:
            invoice_id = None
            if total > 0:
                invoice_id = self._insert_invoice(
                    conn, student_id, "retail",
                    "Retail sale: " + ", ".join(
                        f"{p['name']} x{q}" for p, q in lines),
                    total, sold, sold, now=now)
            cur = conn.execute(
                "INSERT INTO sales(student_id, buyer_name, sold_on, "
                "total_cents, invoice_id) VALUES (?,?,?,?,?)",
                (student_id, optional_text(buyer_name, "buyer_name",
                                           200),
                 sold, total, invoice_id))
            sale_id = cur.lastrowid
            for product, quantity in lines:
                conn.execute(
                    "INSERT INTO sale_items(sale_id, product_id, "
                    "quantity, unit_price_cents) VALUES (?,?,?,?)",
                    (sale_id, product["id"], quantity,
                     product["price_cents"]))
                conn.execute(
                    "UPDATE products SET stock_qty = stock_qty - ? "
                    "WHERE id=?", (quantity, product["id"]))
        result = self._get("sales", sale_id, "sale")
        result["items"] = self.store.all(
            "SELECT * FROM sale_items WHERE sale_id=? ORDER BY id",
            (sale_id,))
        return result

    def list_sales(self):
        rows = self.store.all("SELECT * FROM sales ORDER BY sold_on, id")
        for row in rows:
            row["items"] = self.store.all(
                "SELECT * FROM sale_items WHERE sale_id=? ORDER BY id",
                (row["id"],))
        return rows

    # ------------------------------------------------------------------- seed
    @_mutating
    def seed_demo(self, data, now=None):
        """Seed fictional demo data (see examples/demo-data.json).
        Keys in the file are local references resolved to new ids.
        Atomic (one transaction) and idempotent: if the demo
        studios and students are already present, nothing is
        inserted again and ``already_seeded`` is true."""
        if not isinstance(data, dict):
            raise ValidationError("Demo data must be a JSON object.")
        studio_names = [e.get("name") for e in data.get("studios", [])]
        student_emails = [e.get("email") for e in
                          data.get("students", []) if e.get("email")]
        if studio_names and student_emails and all(
                self.store.one(
                    "SELECT id FROM studios WHERE lower(name)=lower(?)",
                    (name,)) for name in studio_names) and all(
                self.store.one(
                    "SELECT id FROM students WHERE lower(email)=lower(?)",
                    (email,)) for email in student_emails):
            return {"studios": 0, "instructors": 0, "students": 0,
                    "plans": 0, "enrollments": 0, "products": 0,
                    "costumes": 0, "timetable_slots": 0,
                    "performances": 0, "already_seeded": True}
        counts = {"already_seeded": False}
        studios = {}
        for entry in data.get("studios", []):
            row = self.add_studio(
                entry["name"], entry["capacity"],
                floor_type=entry.get("floor_type", "marley"),
                has_mirrors=entry.get("has_mirrors", False),
                has_barre=entry.get("has_barre", False),
                features=entry.get("features", ""))
            studios[entry["key"]] = row["id"]
        counts["studios"] = len(studios)
        instructors = {}
        for entry in data.get("instructors", []):
            row = self.add_instructor(
                entry["name"], entry["styles"],
                email=entry.get("email", ""),
                hourly_rate_cents=entry.get("hourly_rate_cents", 0))
            instructors[entry["key"]] = row["id"]
        counts["instructors"] = len(instructors)
        students = {}
        for entry in data.get("students", []):
            row = self.add_student(
                entry["name"], email=entry.get("email", ""),
                phone=entry.get("phone", ""),
                birthdate=entry.get("birthdate", ""),
                level=entry.get("level", "beginner"),
                styles=entry.get("styles", []),
                guardian_name=entry.get("guardian_name", ""),
                guardian_email=entry.get("guardian_email", ""),
                guardian_phone=entry.get("guardian_phone", ""),
                waiver_signed=entry.get("waiver_signed", True),
                waiver_expires=entry.get("waiver_expires", ""))
            students[entry["key"]] = row["id"]
        counts["students"] = len(students)
        plans = {}
        for entry in data.get("plans", []):
            row = self.add_plan(
                entry["name"], entry["kind"], entry["price_cents"],
                credits_included=entry.get("credits_included", 0),
                validity_days=entry.get("validity_days", 30),
                style_restriction=entry.get("style_restriction", ""))
            plans[entry["key"]] = row["id"]
        counts["plans"] = len(plans)
        counts["enrollments"] = 0
        for entry in data.get("enrollments", []):
            self.enroll(students[entry["student"]],
                        plans[entry["plan"]],
                        starts_on=entry.get("starts_on"), now=now)
            counts["enrollments"] += 1
        counts["products"] = 0
        for entry in data.get("products", []):
            self.add_product(entry["sku"], entry["name"],
                             entry["price_cents"],
                             stock_qty=entry.get("stock_qty", 0),
                             low_stock_qty=entry.get("low_stock_qty", 0),
                             category=entry.get("category",
                                                "dancewear"))
            counts["products"] += 1
        counts["costumes"] = 0
        for entry in data.get("costumes", []):
            self.add_costume(entry["name"], size=entry.get("size", ""),
                             color=entry.get("color", ""),
                             quantity=entry.get("quantity", 1),
                             deposit_cents=entry.get("deposit_cents", 0),
                             rental_cents=entry.get("rental_cents", 0))
            counts["costumes"] += 1
        counts["timetable_slots"] = 0
        for entry in data.get("timetable_slots", []):
            self.add_timetable_slot(
                entry["weekday"], entry["start_time"],
                instructors[entry["instructor"]],
                studios[entry["studio"]], entry["style"],
                duration_minutes=entry.get("duration_minutes", 60),
                title=entry.get("title", ""),
                level=entry.get("level", ""),
                capacity=entry.get("capacity"),
                is_pointe=entry.get("is_pointe", False),
                age_min=entry.get("age_min"),
                age_max=entry.get("age_max"))
            counts["timetable_slots"] += 1
        counts["performances"] = 0
        for entry in data.get("performances", []):
            self.add_performance(
                entry["title"], entry["starts_at"],
                venue=entry.get("venue", ""),
                ticket_price_cents=entry.get("ticket_price_cents", 0),
                ticket_capacity=entry.get("ticket_capacity", 0))
            counts["performances"] += 1
        return counts
