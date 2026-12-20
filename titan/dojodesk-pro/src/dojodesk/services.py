"""Business logic for DojoDesk Pro.

Every mutating method runs inside one BEGIN IMMEDIATE transaction
with its validation reads, so safety checks (waiver, rank, capacity,
credits, stock) are serialized with the write they guard.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from .domain import (
    CERT_TYPES, DISCIPLINES, MAX_CREDITS, MAX_MONEY_CENTS, MAX_QTY,
    MAX_STOCK, RANKS, SURFACES, age_on,
    cancellation_outcome, grading_eligible, is_available, next_rank,
    overlaps, parse_date, parse_datetime, parse_time, rank_at_least,
    rank_index, require_bool, require_int, require_money, require_str,
    surface_ok, tax_cents, validate_availability, validate_email,
)
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store

PAYMENT_METHODS = ("card", "cash", "transfer", "direct_debit", "other")
SEVERITIES = ("minor", "moderate", "serious", "emergency")
PRODUCT_CATEGORIES = ("gi", "uniform", "gloves", "gear", "weapon",
                      "book", "other")
STUDENT_STATUSES = ("active", "inactive", "suspended")
INSTRUCTOR_STATUSES = ("active", "inactive")
EQUIPMENT_STATUSES = ("available", "on_loan", "maintenance", "retired")
# Minimum instructor rank to teach a session / examine a grading.
TEACH_MIN_RANK = "brown"
EXAMINE_MIN_RANK = "black-1dan"
# Recognized health_flags that restrict training (free-text flags are
# stored but only these are enforced; see README).
HEALTH_FLAG_RULES = {
    "medical-hold": "all",
    "no-contact": "sparring",
    "no-sparring": "sparring",
    "no-weapons": "weapons",
    "no-throws": "throws",
    "no-grappling": "grappling",
}


def _canon_date(value, field):
    """Canonical YYYY-MM-DD for a non-empty date input, else ''."""
    return parse_date(value, field).isoformat() if value else ""


def _row(conn, table, row_id):
    require_int(row_id, f"{table[:-1]}_id", minimum=1)
    row = conn.execute(f"SELECT * FROM {table} WHERE id = ?",
                       (row_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"{table[:-1]} {row_id} not found")
    return dict(row)


def _decode_student(row):
    row = dict(row)
    row["health_flags"] = json.loads(row.get("health_flags") or "[]")
    row["protective_gear"] = bool(row["protective_gear"])
    return row


def _decode_instructor(conn, row):
    row = dict(row)
    row["availability"] = json.loads(row.get("availability") or "{}")
    row["disciplines"] = [r[0] for r in conn.execute(
        "SELECT discipline FROM instructor_disciplines "
        "WHERE instructor_id = ? ORDER BY discipline", (row["id"],))]
    return row


class DojoService:
    def __init__(self, path="dojodesk.db", clock=None):
        self.store = Store(path)
        self._clock = clock or datetime.now

    def close(self):
        self.store.close()

    def now(self):
        return parse_datetime(self._clock())

    def today(self):
        return self.now().date()

    # -- settings ---------------------------------------------------
    def get_settings(self):
        with self.store.read() as conn:
            return {r["key"]: r["value"] for r in conn.execute(
                "SELECT key, value FROM settings ORDER BY key")}

    def _setting(self, conn, key):
        row = conn.execute("SELECT value FROM settings WHERE key = ?",
                           (key,)).fetchone()
        return row[0] if row else ""

    def _setting_int(self, conn, key, default=0):
        try:
            return int(self._setting(conn, key))
        except (TypeError, ValueError):
            return default

    def set_setting(self, key, value):
        key = require_str(key, "key", max_len=64)
        int_keys = {"vat_bps": (0, 10000), "cancellation_hours": (0, 720),
                    "no_show_fee_cents": (0, MAX_MONEY_CENTS),
                    "grading_min_classes": (0, 100000),
                    "grading_min_days_in_grade": (0, 36500),
                    "minor_age": (1, 99),
                    "late_cancel_credit_forfeit": (0, 1)}
        if key in int_keys:
            lo, hi = int_keys[key]
            if isinstance(value, str) and value.strip().isdigit():
                value = int(value.strip())
            require_int(value, key, minimum=lo, maximum=hi)
            value = str(value)
        elif key in ("business_name", "currency"):
            value = require_str(value, key, max_len=120)
        else:
            raise ValidationError(f"unknown setting: {key!r}")
        with self.store.transaction() as conn:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value))
        return self.get_settings()

    # -- students ---------------------------------------------------
    def add_student(self, name, email="", phone="",
                    date_of_birth="", discipline="karate",
                    rank="white", guardian_name="",
                    guardian_phone="", guardian_email="",
                    medical_expires_on="", waiver_signed_on="",
                    waiver_expires_on="", health_flags=None,
                    protective_gear=False, joined_on="",
                    last_grading_on="", notes=""):
        name = require_str(name, "name")
        email = validate_email(email)
        phone = require_str(phone, "phone", allow_empty=True)
        if discipline not in DISCIPLINES:
            raise ValidationError(f"unknown discipline: {discipline!r}")
        rank_index(rank)
        require_bool(protective_gear, "protective_gear")
        dob = parse_date(date_of_birth, "date_of_birth") \
            if date_of_birth else None
        if dob and dob > self.today():
            raise ValidationError("date_of_birth is in the future")
        flags = health_flags or []
        if not isinstance(flags, (list, tuple)) or not all(
                isinstance(f, str) and f.strip() for f in flags):
            raise ValidationError("health_flags must be a list of strings")
        guardian_name = require_str(guardian_name, "guardian_name",
                                    allow_empty=True)
        guardian_phone = require_str(guardian_phone, "guardian_phone",
                                     allow_empty=True)
        guardian_email = validate_email(guardian_email, "guardian_email")
        medical_expires_on = _canon_date(medical_expires_on,
                                         "medical_expires_on")
        waiver_signed_on = _canon_date(waiver_signed_on,
                                       "waiver_signed_on")
        waiver_expires_on = _canon_date(waiver_expires_on,
                                        "waiver_expires_on")
        joined_on = _canon_date(joined_on, "joined_on")
        last_grading_on = _canon_date(last_grading_on, "last_grading_on")
        if waiver_signed_on and waiver_expires_on and \
                waiver_expires_on < waiver_signed_on:
            raise ValidationError(
                "waiver_expires_on is before waiver_signed_on")
        if joined_on and parse_date(joined_on) > self.today():
            raise ValidationError("joined_on is in the future")
        if last_grading_on and \
                parse_date(last_grading_on) > self.today():
            raise ValidationError("last_grading_on is in the future")
        flags = [f.strip().lower() for f in flags]
        with self.store.transaction() as conn:
            minor_age = self._setting_int(conn, "minor_age", 18)
            if dob and age_on(dob, self.today()) < minor_age:
                if not guardian_name or not (guardian_phone
                                             or guardian_email):
                    raise ValidationError(
                        "minors require a guardian name and a guardian "
                        "phone or email")
            cur = conn.execute(
                "INSERT INTO students(name, email, phone, "
                "date_of_birth, discipline, rank, guardian_name, "
                "guardian_phone, guardian_email, medical_expires_on, "
                "waiver_signed_on, waiver_expires_on, health_flags, "
                "protective_gear, joined_on, last_grading_on, notes, "
                "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (name, email, phone,
                 dob.isoformat() if dob else "", discipline, rank,
                 guardian_name, guardian_phone, guardian_email,
                 medical_expires_on, waiver_signed_on,
                 waiver_expires_on, json.dumps(list(flags)),
                 1 if protective_gear else 0,
                 joined_on or self.today().isoformat(),
                 last_grading_on or joined_on
                 or self.today().isoformat(),
                 require_str(notes, "notes", allow_empty=True),
                 self.now().isoformat()))
            return _decode_student(_row(conn, "students", cur.lastrowid))

    def get_student(self, student_id):
        with self.store.read() as conn:
            return _decode_student(_row(conn, "students", student_id))

    def list_students(self, status=None, discipline=None):
        with self.store.read() as conn:
            rows = conn.execute(
                "SELECT * FROM students ORDER BY name").fetchall()
            out = [_decode_student(r) for r in rows]
        if status:
            out = [s for s in out if s["status"] == status]
        if discipline:
            out = [s for s in out if s["discipline"] == discipline]
        return out

    def update_student(self, student_id, **fields):
        """Update a student with the same validation as add_student.

        Changing ``rank`` here is a deliberate admin override (e.g.
        recording a grade earned elsewhere); it bypasses grading
        eligibility and is documented as such in the README. Normal
        promotion goes through record_grading_result.
        """
        allowed = {"name", "email", "phone", "date_of_birth",
                   "guardian_name", "guardian_phone", "guardian_email",
                   "medical_expires_on", "waiver_signed_on",
                   "waiver_expires_on", "protective_gear", "status",
                   "notes", "rank", "discipline", "health_flags",
                   "joined_on", "last_grading_on"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(f"cannot update fields: {sorted(unknown)}")
        if not fields:
            raise ValidationError("no fields to update")
        if "name" in fields:
            fields["name"] = require_str(fields["name"], "name")
        if "rank" in fields:
            rank_index(fields["rank"])
        if "discipline" in fields and \
                fields["discipline"] not in DISCIPLINES:
            raise ValidationError("unknown discipline")
        if "status" in fields and fields["status"] not in \
                STUDENT_STATUSES:
            raise ValidationError("unknown student status")
        if "email" in fields:
            fields["email"] = validate_email(fields["email"])
        if "guardian_email" in fields:
            fields["guardian_email"] = validate_email(
                fields["guardian_email"], "guardian_email")
        for key in ("phone", "guardian_name", "guardian_phone",
                    "notes"):
            if key in fields:
                fields[key] = require_str(fields[key], key,
                                          allow_empty=True)
        if "protective_gear" in fields:
            require_bool(fields["protective_gear"], "protective_gear")
            fields["protective_gear"] = \
                1 if fields["protective_gear"] else 0
        for key in ("date_of_birth", "medical_expires_on",
                    "waiver_signed_on", "waiver_expires_on",
                    "joined_on", "last_grading_on"):
            if key in fields:
                fields[key] = _canon_date(fields[key], key)
        if fields.get("date_of_birth") and \
                parse_date(fields["date_of_birth"]) > self.today():
            raise ValidationError("date_of_birth is in the future")
        for key in ("joined_on", "last_grading_on"):
            if fields.get(key) and \
                    parse_date(fields[key]) > self.today():
                raise ValidationError(f"{key} is in the future")
        if "health_flags" in fields:
            flags = fields["health_flags"] or []
            if not isinstance(flags, (list, tuple)) or not all(
                    isinstance(f, str) and f.strip() for f in flags):
                raise ValidationError(
                    "health_flags must be a list of strings")
            fields["health_flags"] = json.dumps(
                [f.strip().lower() for f in flags])
        with self.store.transaction() as conn:
            current = _row(conn, "students", student_id)
            merged = {**current, **fields}
            if merged["waiver_signed_on"] and \
                    merged["waiver_expires_on"] and \
                    merged["waiver_expires_on"] < \
                    merged["waiver_signed_on"]:
                raise ValidationError(
                    "waiver_expires_on is before waiver_signed_on")
            minor_age = self._setting_int(conn, "minor_age", 18)
            if merged["date_of_birth"] and age_on(
                    merged["date_of_birth"], self.today()) < minor_age:
                if not merged["guardian_name"] or not (
                        merged["guardian_phone"]
                        or merged["guardian_email"]):
                    raise ValidationError(
                        "minors require a guardian name and a guardian "
                        "phone or email")
            assignments = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(f"UPDATE students SET {assignments} "
                         "WHERE id = ?",
                         (*fields.values(), student_id))
            return _decode_student(_row(conn, "students", student_id))

    def deactivate_student(self, student_id):
        return self.update_student(student_id, status="inactive")

    # -- instructors ------------------------------------------------
    def add_instructor(self, name, disciplines, email="", phone="",
                       rank="black-1dan", availability=None,
                       per_class_fee_cents=0, revenue_share_bps=0,
                       notes=""):
        name = require_str(name, "name")
        email = validate_email(email)
        rank_index(rank)
        if not isinstance(disciplines, (list, tuple)) or not disciplines:
            raise ValidationError("disciplines must be a non-empty list")
        for d in disciplines:
            if d not in DISCIPLINES:
                raise ValidationError(f"unknown discipline: {d!r}")
        avail = validate_availability(availability)
        require_money(per_class_fee_cents, "per_class_fee_cents")
        require_int(revenue_share_bps, "revenue_share_bps",
                    minimum=0, maximum=10000)
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO instructors(name, email, phone, rank, "
                "availability, per_class_fee_cents, revenue_share_bps, "
                "notes, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (name, email,
                 require_str(phone, "phone", allow_empty=True), rank,
                 json.dumps(avail), per_class_fee_cents,
                 revenue_share_bps,
                 require_str(notes, "notes", allow_empty=True),
                 self.now().isoformat()))
            iid = cur.lastrowid
            for d in sorted(set(disciplines)):
                conn.execute(
                    "INSERT INTO instructor_disciplines"
                    "(instructor_id, discipline) VALUES (?, ?)", (iid, d))
            return _decode_instructor(conn, _row(conn, "instructors", iid))

    def get_instructor(self, instructor_id):
        with self.store.read() as conn:
            return _decode_instructor(
                conn, _row(conn, "instructors", instructor_id))

    def list_instructors(self, status=None):
        with self.store.read() as conn:
            out = [_decode_instructor(conn, r) for r in conn.execute(
                "SELECT * FROM instructors ORDER BY name")]
        if status:
            out = [i for i in out if i["status"] == status]
        return out

    def update_instructor(self, instructor_id, **fields):
        allowed = {"name", "email", "phone", "rank", "status",
                   "disciplines", "availability",
                   "per_class_fee_cents", "revenue_share_bps", "notes"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update fields: {sorted(unknown)}")
        if not fields:
            raise ValidationError("no fields to update")
        if "name" in fields:
            fields["name"] = require_str(fields["name"], "name")
        if "email" in fields:
            fields["email"] = validate_email(fields["email"])
        if "phone" in fields:
            fields["phone"] = require_str(fields["phone"], "phone",
                                          allow_empty=True)
        if "notes" in fields:
            fields["notes"] = require_str(fields["notes"], "notes",
                                          allow_empty=True)
        if "rank" in fields:
            rank_index(fields["rank"])
        if "status" in fields and fields["status"] not in \
                INSTRUCTOR_STATUSES:
            raise ValidationError("unknown instructor status")
        if "per_class_fee_cents" in fields:
            require_money(fields["per_class_fee_cents"],
                          "per_class_fee_cents")
        if "revenue_share_bps" in fields:
            require_int(fields["revenue_share_bps"],
                        "revenue_share_bps", minimum=0, maximum=10000)
        disciplines = fields.pop("disciplines", None)
        if disciplines is not None:
            if not isinstance(disciplines, (list, tuple)) or \
                    not disciplines:
                raise ValidationError(
                    "disciplines must be a non-empty list")
            for d in disciplines:
                if d not in DISCIPLINES:
                    raise ValidationError(f"unknown discipline: {d!r}")
        if "availability" in fields:
            fields["availability"] = json.dumps(
                validate_availability(fields["availability"]))
        with self.store.transaction() as conn:
            _row(conn, "instructors", instructor_id)
            if fields:
                assignments = ", ".join(f"{k} = ?" for k in fields)
                conn.execute(
                    f"UPDATE instructors SET {assignments} WHERE id = ?",
                    (*fields.values(), instructor_id))
            if disciplines is not None:
                conn.execute(
                    "DELETE FROM instructor_disciplines "
                    "WHERE instructor_id = ?", (instructor_id,))
                for d in sorted(set(disciplines)):
                    conn.execute(
                        "INSERT INTO instructor_disciplines"
                        "(instructor_id, discipline) VALUES (?, ?)",
                        (instructor_id, d))
            return _decode_instructor(
                conn, _row(conn, "instructors", instructor_id))

    def deactivate_instructor(self, instructor_id):
        return self.update_instructor(instructor_id, status="inactive")

    def add_certification(self, instructor_id, name,
                          cert_type="other", issued_on="",
                          expires_on=""):
        name = require_str(name, "name")
        if cert_type not in CERT_TYPES:
            raise ValidationError(f"unknown cert_type: {cert_type!r}")
        issued_on = _canon_date(issued_on, "issued_on")
        expires_on = _canon_date(expires_on, "expires_on")
        if issued_on and expires_on and expires_on < issued_on:
            raise ValidationError("expires_on is before issued_on")
        with self.store.transaction() as conn:
            _row(conn, "instructors", instructor_id)
            cur = conn.execute(
                "INSERT INTO instructor_certs(instructor_id, name, "
                "cert_type, issued_on, expires_on) VALUES (?,?,?,?,?)",
                (instructor_id, name, cert_type, issued_on, expires_on))
            return _row(conn, "instructor_certs", cur.lastrowid)

    def list_certifications(self, instructor_id):
        with self.store.read() as conn:
            _row(conn, "instructors", instructor_id)
            return [dict(r) for r in conn.execute(
                "SELECT * FROM instructor_certs WHERE instructor_id = ? "
                "ORDER BY expires_on, name", (instructor_id,))]

    def _has_valid_cert(self, conn, instructor_id, cert_type, on_date):
        for r in conn.execute(
                "SELECT * FROM instructor_certs WHERE instructor_id = ? "
                "AND cert_type = ?", (instructor_id, cert_type)):
            if r["expires_on"] and parse_date(r["expires_on"]) < on_date:
                continue
            if r["issued_on"] and parse_date(r["issued_on"]) > on_date:
                continue
            return True
        return False

    # -- areas / class types / plans --------------------------------
    def add_area(self, name, surface, capacity=20):
        name = require_str(name, "name")
        if surface not in SURFACES:
            raise ValidationError(f"unknown surface: {surface!r}")
        require_int(capacity, "capacity", minimum=1, maximum=10000)
        with self.store.transaction() as conn:
            if conn.execute("SELECT 1 FROM areas WHERE name = ?",
                            (name,)).fetchone():
                raise ConflictError(f"area {name!r} already exists")
            cur = conn.execute(
                "INSERT INTO areas(name, surface, capacity, created_at) "
                "VALUES (?,?,?,?)",
                (name, surface, capacity, self.now().isoformat()))
            return _row(conn, "areas", cur.lastrowid)

    def list_areas(self):
        with self.store.read() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM areas ORDER BY name")]

    def get_area(self, area_id):
        with self.store.read() as conn:
            return _row(conn, "areas", area_id)

    def update_area(self, area_id, **fields):
        allowed = {"name", "surface", "capacity", "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update fields: {sorted(unknown)}")
        if not fields:
            raise ValidationError("no fields to update")
        if "name" in fields:
            fields["name"] = require_str(fields["name"], "name")
        if "surface" in fields and fields["surface"] not in SURFACES:
            raise ValidationError(
                f"unknown surface: {fields['surface']!r}")
        if "capacity" in fields:
            require_int(fields["capacity"], "capacity",
                        minimum=1, maximum=10000)
        if "active" in fields:
            require_bool(fields["active"], "active")
            fields["active"] = 1 if fields["active"] else 0
        with self.store.transaction() as conn:
            _row(conn, "areas", area_id)
            if "name" in fields and conn.execute(
                    "SELECT 1 FROM areas WHERE name = ? AND id != ?",
                    (fields["name"], area_id)).fetchone():
                raise ConflictError(
                    f"area {fields['name']!r} already exists")
            assignments = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(f"UPDATE areas SET {assignments} WHERE id = ?",
                         (*fields.values(), area_id))
            return _row(conn, "areas", area_id)

    def deactivate_area(self, area_id):
        return self.update_area(area_id, active=False)

    def add_class_type(self, name, discipline, duration_minutes,
                       price_cents=0, buffer_minutes=0, credit_cost=1,
                       min_rank="", min_age=0, max_age=0,
                       required_certification="", is_sparring=False,
                       is_weapons=False, is_throws=False,
                       is_grappling=False):
        name = require_str(name, "name")
        if discipline not in DISCIPLINES:
            raise ValidationError(f"unknown discipline: {discipline!r}")
        require_int(duration_minutes, "duration_minutes",
                    minimum=5, maximum=720)
        require_int(buffer_minutes, "buffer_minutes",
                    minimum=0, maximum=240)
        require_money(price_cents, "price_cents")
        require_int(credit_cost, "credit_cost", minimum=0, maximum=100)
        if min_rank:
            rank_index(min_rank)
        require_int(min_age, "min_age", minimum=0, maximum=120)
        require_int(max_age, "max_age", minimum=0, maximum=120)
        if max_age and max_age < min_age:
            raise ValidationError("max_age is below min_age")
        if required_certification and \
                required_certification not in CERT_TYPES:
            raise ValidationError("unknown required_certification")
        for label, val in (("is_sparring", is_sparring),
                           ("is_weapons", is_weapons),
                           ("is_throws", is_throws),
                           ("is_grappling", is_grappling)):
            require_bool(val, label)
        # Safety defaults: sparring/weapons need a rank floor unless
        # the caller set one explicitly (white belt = no floor).
        if (is_sparring or is_weapons) and not min_rank:
            min_rank = "yellow"
        if is_weapons and not required_certification:
            required_certification = "weapons"
        with self.store.transaction() as conn:
            if conn.execute("SELECT 1 FROM class_types WHERE name = ?",
                            (name,)).fetchone():
                raise ConflictError(f"class type {name!r} already exists")
            cur = conn.execute(
                "INSERT INTO class_types(name, discipline, "
                "duration_minutes, buffer_minutes, price_cents, "
                "credit_cost, min_rank, min_age, max_age, "
                "required_certification, is_sparring, is_weapons, "
                "is_throws, is_grappling, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (name, discipline, duration_minutes, buffer_minutes,
                 price_cents, credit_cost, min_rank, min_age, max_age,
                 required_certification, int(is_sparring),
                 int(is_weapons), int(is_throws), int(is_grappling),
                 self.now().isoformat()))
            return _row(conn, "class_types", cur.lastrowid)

    def list_class_types(self):
        with self.store.read() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM class_types ORDER BY name")]

    def get_class_type(self, class_type_id):
        with self.store.read() as conn:
            return _row(conn, "class_types", class_type_id)

    def update_class_type(self, class_type_id, **fields):
        """Update a class type. Safety flags/requirements apply to
        future bookings and check-ins of already-scheduled sessions;
        price/credit/duration apply to sessions created afterwards
        (existing sessions keep their snapshot)."""
        allowed = {"name", "discipline", "duration_minutes",
                   "buffer_minutes", "price_cents", "credit_cost",
                   "min_rank", "min_age", "max_age",
                   "required_certification", "is_sparring",
                   "is_weapons", "is_throws", "is_grappling", "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update fields: {sorted(unknown)}")
        if not fields:
            raise ValidationError("no fields to update")
        if "name" in fields:
            fields["name"] = require_str(fields["name"], "name")
        if "discipline" in fields and \
                fields["discipline"] not in DISCIPLINES:
            raise ValidationError("unknown discipline")
        if "duration_minutes" in fields:
            require_int(fields["duration_minutes"],
                        "duration_minutes", minimum=5, maximum=720)
        if "buffer_minutes" in fields:
            require_int(fields["buffer_minutes"], "buffer_minutes",
                        minimum=0, maximum=240)
        if "price_cents" in fields:
            require_money(fields["price_cents"], "price_cents")
        if "credit_cost" in fields:
            require_int(fields["credit_cost"], "credit_cost",
                        minimum=0, maximum=100)
        if fields.get("min_rank"):
            rank_index(fields["min_rank"])
        for key in ("min_age", "max_age"):
            if key in fields:
                require_int(fields[key], key, minimum=0, maximum=120)
        if fields.get("required_certification") and \
                fields["required_certification"] not in CERT_TYPES:
            raise ValidationError("unknown required_certification")
        for key in ("is_sparring", "is_weapons", "is_throws",
                    "is_grappling", "active"):
            if key in fields:
                require_bool(fields[key], key)
                fields[key] = 1 if fields[key] else 0
        with self.store.transaction() as conn:
            current = _row(conn, "class_types", class_type_id)
            merged = {**current, **fields}
            if merged["max_age"] and \
                    merged["max_age"] < merged["min_age"]:
                raise ValidationError("max_age is below min_age")
            if (merged["is_sparring"] or merged["is_weapons"]) and \
                    not merged["min_rank"]:
                fields["min_rank"] = "yellow"
            if merged["is_weapons"] and \
                    not merged["required_certification"]:
                fields["required_certification"] = "weapons"
            if "name" in fields and conn.execute(
                    "SELECT 1 FROM class_types WHERE name = ? "
                    "AND id != ?",
                    (fields["name"], class_type_id)).fetchone():
                raise ConflictError(
                    f"class type {fields['name']!r} already exists")
            assignments = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(
                f"UPDATE class_types SET {assignments} WHERE id = ?",
                (*fields.values(), class_type_id))
            return _row(conn, "class_types", class_type_id)

    def deactivate_class_type(self, class_type_id):
        return self.update_class_type(class_type_id, active=False)

    def add_plan(self, name, kind="pack", credits=0, price_cents=0,
                 valid_days=365, freeze_allowance_days=0):
        name = require_str(name, "name")
        if kind not in ("pack", "membership"):
            raise ValidationError("kind must be 'pack' or 'membership'")
        require_int(credits, "credits", minimum=0, maximum=MAX_CREDITS)
        if kind == "pack" and credits < 1:
            raise ValidationError("a class pack needs at least 1 credit")
        if kind == "membership" and credits != 0:
            raise ValidationError(
                "a membership plan is unlimited and must have "
                "credits=0; use kind='pack' for a credit pack")
        require_money(price_cents, "price_cents")
        require_int(valid_days, "valid_days", minimum=1, maximum=3650)
        require_int(freeze_allowance_days, "freeze_allowance_days",
                    minimum=0, maximum=3650)
        with self.store.transaction() as conn:
            if conn.execute("SELECT 1 FROM plans WHERE name = ?",
                            (name,)).fetchone():
                raise ConflictError(f"plan {name!r} already exists")
            cur = conn.execute(
                "INSERT INTO plans(name, kind, credits, price_cents, "
                "valid_days, freeze_allowance_days, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (name, kind, credits, price_cents, valid_days,
                 freeze_allowance_days, self.now().isoformat()))
            return _row(conn, "plans", cur.lastrowid)

    def list_plans(self):
        with self.store.read() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM plans ORDER BY name")]

    def get_plan(self, plan_id):
        with self.store.read() as conn:
            return _row(conn, "plans", plan_id)

    def update_plan(self, plan_id, **fields):
        """Update a plan. Kind/credits cannot change once the plan
        has been sold (sold memberships keep their terms)."""
        allowed = {"name", "kind", "credits", "price_cents",
                   "valid_days", "freeze_allowance_days", "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update fields: {sorted(unknown)}")
        if not fields:
            raise ValidationError("no fields to update")
        if "name" in fields:
            fields["name"] = require_str(fields["name"], "name")
        if "kind" in fields and fields["kind"] not in \
                ("pack", "membership"):
            raise ValidationError("kind must be 'pack' or 'membership'")
        if "credits" in fields:
            require_int(fields["credits"], "credits",
                        minimum=0, maximum=MAX_CREDITS)
        if "price_cents" in fields:
            require_money(fields["price_cents"], "price_cents")
        if "valid_days" in fields:
            require_int(fields["valid_days"], "valid_days",
                        minimum=1, maximum=3650)
        if "freeze_allowance_days" in fields:
            require_int(fields["freeze_allowance_days"],
                        "freeze_allowance_days",
                        minimum=0, maximum=3650)
        if "active" in fields:
            require_bool(fields["active"], "active")
            fields["active"] = 1 if fields["active"] else 0
        with self.store.transaction() as conn:
            current = _row(conn, "plans", plan_id)
            merged = {**current, **fields}
            if merged["kind"] == "pack" and merged["credits"] < 1:
                raise ValidationError(
                    "a class pack needs at least 1 credit")
            if merged["kind"] == "membership" and \
                    merged["credits"] != 0:
                raise ValidationError(
                    "a membership plan is unlimited and must have "
                    "credits=0; use kind='pack' for a credit pack")
            if ("kind" in fields or "credits" in fields) and \
                    conn.execute(
                        "SELECT 1 FROM memberships WHERE plan_id = ?",
                        (plan_id,)).fetchone():
                raise ConflictError(
                    "plan kind/credits cannot change after it has "
                    "been sold; deactivate it and create a new plan")
            if "name" in fields and conn.execute(
                    "SELECT 1 FROM plans WHERE name = ? AND id != ?",
                    (fields["name"], plan_id)).fetchone():
                raise ConflictError(
                    f"plan {fields['name']!r} already exists")
            assignments = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(f"UPDATE plans SET {assignments} WHERE id = ?",
                         (*fields.values(), plan_id))
            return _row(conn, "plans", plan_id)

    def deactivate_plan(self, plan_id):
        return self.update_plan(plan_id, active=False)

    # -- invoices / payments ----------------------------------------
    def _create_invoice(self, conn, student_id, lines, notes="",
                        issued_on=None, due_days=14):
        """lines: [(description, qty, unit_price_cents)]."""
        if student_id is not None:
            _row(conn, "students", student_id)
        subtotal = 0
        norm = []
        for description, qty, unit in lines:
            description = require_str(description, "description")
            require_int(qty, "qty", minimum=1, maximum=MAX_QTY)
            require_money(unit, "unit_price_cents")
            if qty * unit > MAX_MONEY_CENTS:
                raise ValidationError("invoice line total is too large")
            norm.append((description, qty, unit, qty * unit))
            subtotal += qty * unit
            if subtotal > MAX_MONEY_CENTS:
                raise ValidationError("invoice subtotal is too large")
        vat_bps = self._setting_int(conn, "vat_bps", 0)
        tax = tax_cents(subtotal, vat_bps)
        issued = issued_on or self.today()
        cur = conn.execute(
            "INSERT INTO invoices(student_id, issued_on, due_on, "
            "status, subtotal_cents, tax_cents, total_cents, notes, "
            "created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (student_id, issued.isoformat(),
             (issued + timedelta(days=due_days)).isoformat(),
             "open" if subtotal + tax > 0 else "paid",
             subtotal, tax, subtotal + tax, notes,
             self.now().isoformat()))
        invoice_id = cur.lastrowid
        for description, qty, unit, total in norm:
            conn.execute(
                "INSERT INTO invoice_lines(invoice_id, description, "
                "qty, unit_price_cents, line_total_cents) "
                "VALUES (?,?,?,?,?)",
                (invoice_id, description, qty, unit, total))
        return invoice_id

    def create_invoice(self, student_id, lines, notes=""):
        if not isinstance(lines, (list, tuple)) or not lines:
            raise ValidationError("lines must be a non-empty list")
        parsed = []
        for line in lines:
            if isinstance(line, dict):
                parsed.append((line.get("description"),
                               line.get("qty", 1),
                               line.get("unit_price_cents")))
            elif isinstance(line, (list, tuple)) and len(line) == 3:
                parsed.append(tuple(line))
            else:
                raise ValidationError(
                    "each line is (description, qty, unit_price_cents)")
        with self.store.transaction() as conn:
            iid = self._create_invoice(conn, student_id, parsed,
                                       notes=notes)
            return self._invoice_dict(conn, iid)

    def _invoice_dict(self, conn, invoice_id):
        inv = _row(conn, "invoices", invoice_id)
        inv["lines"] = [dict(r) for r in conn.execute(
            "SELECT * FROM invoice_lines WHERE invoice_id = ? "
            "ORDER BY id", (invoice_id,))]
        paid = conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM payments "
            "WHERE invoice_id = ?", (invoice_id,)).fetchone()[0]
        inv["paid_cents"] = paid
        inv["balance_cents"] = inv["total_cents"] - paid \
            if inv["status"] not in ("void", "refunded") else 0
        return inv

    def get_invoice(self, invoice_id):
        with self.store.read() as conn:
            return self._invoice_dict(conn, invoice_id)

    def list_invoices(self, student_id=None, status=None):
        with self.store.read() as conn:
            ids = [r[0] for r in conn.execute(
                "SELECT id FROM invoices ORDER BY id")]
            out = [self._invoice_dict(conn, i) for i in ids]
        if student_id is not None:
            out = [i for i in out if i["student_id"] == student_id]
        if status:
            out = [i for i in out if i["status"] == status]
        return out

    def record_payment(self, invoice_id, amount_cents, method="card",
                       paid_on="", reference=""):
        require_money(amount_cents, "amount_cents", allow_zero=False)
        if method not in PAYMENT_METHODS:
            raise ValidationError(f"unknown payment method: {method!r}")
        paid = parse_date(paid_on, "paid_on") if paid_on else self.today()
        if paid > self.today():
            raise ValidationError("paid_on is in the future")
        with self.store.transaction() as conn:
            inv = self._invoice_dict(conn, invoice_id)
            if inv["status"] in ("void", "refunded"):
                raise ConflictError(
                    f"cannot pay a {inv['status']} invoice")
            if amount_cents > inv["balance_cents"]:
                raise ConflictError(
                    f"overpayment: balance is {inv['balance_cents']} cents")
            cur = conn.execute(
                "INSERT INTO payments(invoice_id, amount_cents, method, "
                "paid_on, reference, created_at) VALUES (?,?,?,?,?,?)",
                (invoice_id, amount_cents, method, paid.isoformat(),
                 require_str(reference, "reference", allow_empty=True),
                 self.now().isoformat()))
            remaining = inv["balance_cents"] - amount_cents
            conn.execute(
                "UPDATE invoices SET status = ? WHERE id = ?",
                ("paid" if remaining == 0 else "partial", invoice_id))
            return _row(conn, "payments", cur.lastrowid)

    def _revoke_invoice_entitlements(self, conn, invoice_id):
        """Cancel/return whatever an invoice bought.

        Semantics (documented in README): voiding or refunding an
        invoice revokes its live entitlement in the same transaction
        -- a live membership is cancelled and its unused credits are
        reversed, a confirmed booking is cancelled (spot freed,
        waitlist promoted), a registered grading entry is cancelled,
        and a retail sale returns its stock. Revocation is blocked
        (ConflictError, nothing changes) when the entitlement has
        already been consumed: credits spent, a checked-in booking,
        or a decided grading result. Expired/cancelled entitlements
        need no revocation; the invoice is simply written off.
        """
        revoked = []
        today = self.today().isoformat()
        for m in conn.execute(
                "SELECT * FROM memberships WHERE invoice_id = ?",
                (invoice_id,)).fetchall():
            if m["status"] not in ("active", "frozen") or \
                    m["expires_on"] < today:
                continue
            live = conn.execute(
                "SELECT COUNT(*) FROM bookings WHERE membership_id = ? "
                "AND status IN ('confirmed', 'checked_in')",
                (m["id"],)).fetchone()[0]
            if live:
                raise ConflictError(
                    "membership has live bookings; cancel them before "
                    "voiding/refunding its invoice")
            balance = conn.execute(
                "SELECT COALESCE(SUM(delta), 0) FROM credit_ledger "
                "WHERE membership_id = ?", (m["id"],)).fetchone()[0]
            plan = _row(conn, "plans", m["plan_id"])
            if plan["kind"] == "pack" and balance < m["credits_total"]:
                raise ConflictError(
                    "membership credits have already been spent; "
                    "its invoice cannot be voided/refunded")
            if balance > 0:
                conn.execute(
                    "INSERT INTO credit_ledger(membership_id, "
                    "student_id, delta, kind, note, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (m["id"], m["student_id"], -balance, "void",
                     "invoice voided/refunded", self.now().isoformat()))
            conn.execute(
                "UPDATE memberships SET status = 'cancelled', "
                "frozen_since = '' WHERE id = ?", (m["id"],))
            revoked.append(f"membership {m['id']} cancelled")
        promote_sessions = []
        for b in conn.execute(
                "SELECT * FROM bookings WHERE invoice_id = ?",
                (invoice_id,)).fetchall():
            if b["status"] == "checked_in":
                raise ConflictError(
                    "booking already checked in; its invoice cannot "
                    "be voided/refunded")
            if b["status"] == "confirmed":
                self._refund_booking_credits(
                    conn, dict(b), "invoice voided/refunded")
                conn.execute(
                    "UPDATE bookings SET status = 'cancelled' "
                    "WHERE id = ?", (b["id"],))
                promote_sessions.append(b["session_id"])
                revoked.append(f"booking {b['id']} cancelled")
        for e in conn.execute(
                "SELECT * FROM grading_entries WHERE invoice_id = ?",
                (invoice_id,)).fetchall():
            if e["status"] in ("passed", "failed"):
                raise ConflictError(
                    "grading result already decided; its fee invoice "
                    "cannot be voided/refunded")
            if e["status"] == "registered":
                conn.execute(
                    "UPDATE grading_entries SET status = 'cancelled' "
                    "WHERE id = ?", (e["id"],))
                revoked.append(f"grading entry {e['id']} cancelled")
        for sale in conn.execute(
                "SELECT * FROM sales WHERE invoice_id = ? "
                "AND status = 'sold'", (invoice_id,)).fetchall():
            conn.execute(
                "UPDATE products SET stock = stock + ? WHERE id = ?",
                (sale["qty"], sale["product_id"]))
            conn.execute(
                "UPDATE sales SET status = 'returned' WHERE id = ?",
                (sale["id"],))
            revoked.append(
                f"sale {sale['id']} returned to stock")
        for session_id in promote_sessions:
            self._promote_waitlist(conn, session_id)
        return revoked

    def _close_invoice(self, conn, invoice_id, mode):
        inv = self._invoice_dict(conn, invoice_id)
        if inv["status"] in ("void", "refunded"):
            raise ConflictError(f"invoice is already {inv['status']}")
        if mode == "void" and inv["paid_cents"] > 0:
            raise ConflictError(
                "cannot void an invoice with payments; "
                "refund it instead")
        if mode == "refund" and inv["paid_cents"] <= 0:
            raise ConflictError(
                "nothing to refund; void the invoice instead")
        revoked = self._revoke_invoice_entitlements(conn, invoice_id)
        if mode == "refund":
            conn.execute(
                "INSERT INTO payments(invoice_id, amount_cents, "
                "method, paid_on, reference, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (invoice_id, -inv["paid_cents"], "refund",
                 self.today().isoformat(), "invoice refund",
                 self.now().isoformat()))
            conn.execute(
                "UPDATE invoices SET status = 'refunded' WHERE id = ?",
                (invoice_id,))
        else:
            conn.execute(
                "UPDATE invoices SET status = 'void' WHERE id = ?",
                (invoice_id,))
        result = self._invoice_dict(conn, invoice_id)
        result["revoked"] = revoked
        return result

    def void_invoice(self, invoice_id):
        """Void an unpaid invoice, revoking what it bought (see
        _revoke_invoice_entitlements for the exact semantics)."""
        with self.store.transaction() as conn:
            return self._close_invoice(conn, invoice_id, "void")

    def refund_invoice(self, invoice_id):
        """Refund a paid invoice in full (negative payment record),
        revoking what it bought, same semantics as void_invoice."""
        with self.store.transaction() as conn:
            return self._close_invoice(conn, invoice_id, "refund")

    def _settle_booking_invoice(self, conn, booking, reason):
        """Refund/void a booking invoice the student should not pay
        for (on-time cancellation, dojo-cancelled session). Paid
        money gets a negative refund payment so revenue and balance
        reflect money owed back; unpaid invoices are voided."""
        if not booking["invoice_id"]:
            return
        inv = self._invoice_dict(conn, booking["invoice_id"])
        if inv["status"] in ("void", "refunded"):
            return
        if inv["paid_cents"] > 0:
            conn.execute(
                "INSERT INTO payments(invoice_id, amount_cents, "
                "method, paid_on, reference, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (booking["invoice_id"], -inv["paid_cents"], "refund",
                 self.today().isoformat(), reason,
                 self.now().isoformat()))
            conn.execute(
                "UPDATE invoices SET status = 'refunded' WHERE id = ?",
                (booking["invoice_id"],))
        else:
            conn.execute(
                "UPDATE invoices SET status = 'void' WHERE id = ?",
                (booking["invoice_id"],))

    def student_balance(self, student_id):
        with self.store.read() as conn:
            _row(conn, "students", student_id)
            total = 0
            for inv in self.list_invoices(student_id=student_id):
                total += inv["balance_cents"]
            return total

    # -- memberships / credits --------------------------------------
    def sell_membership(self, student_id, plan_id, starts_on=""):
        starts = parse_date(starts_on, "starts_on") if starts_on \
            else self.today()
        with self.store.transaction() as conn:
            student = _row(conn, "students", student_id)
            if student["status"] != "active":
                raise ConflictError("student is not active")
            plan = _row(conn, "plans", plan_id)
            if not plan["active"]:
                raise ConflictError("plan is not active")
            expires = starts + timedelta(days=plan["valid_days"] - 1)
            invoice_id = self._create_invoice(
                conn, student_id,
                [(f"{plan['name']}", 1, plan["price_cents"])],
                issued_on=starts)
            cur = conn.execute(
                "INSERT INTO memberships(student_id, plan_id, "
                "credits_total, price_cents, starts_on, expires_on, "
                "status, freeze_allowance_days, invoice_id, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (student_id, plan_id, plan["credits"],
                 plan["price_cents"], starts.isoformat(),
                 expires.isoformat(), "active",
                 plan["freeze_allowance_days"], invoice_id,
                 self.now().isoformat()))
            mid = cur.lastrowid
            if plan["kind"] == "pack":
                conn.execute(
                    "INSERT INTO credit_ledger(membership_id, "
                    "student_id, delta, kind, note, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (mid, student_id, plan["credits"], "grant",
                     plan["name"], self.now().isoformat()))
            return self._membership_dict(conn, mid)

    def _membership_dict(self, conn, membership_id):
        m = _row(conn, "memberships", membership_id)
        plan = _row(conn, "plans", m["plan_id"])
        m["plan_name"] = plan["name"]
        m["plan_kind"] = plan["kind"]
        m["unlimited"] = plan["kind"] == "membership" \
            and plan["credits"] == 0
        balance = conn.execute(
            "SELECT COALESCE(SUM(delta), 0) FROM credit_ledger "
            "WHERE membership_id = ?", (membership_id,)).fetchone()[0]
        m["credits_balance"] = None if m["unlimited"] else balance
        return m

    def get_membership(self, membership_id):
        with self.store.read() as conn:
            return self._membership_dict(conn, membership_id)

    def list_memberships(self, student_id=None, status=None):
        with self.store.read() as conn:
            ids = [r[0] for r in conn.execute(
                "SELECT id FROM memberships ORDER BY id")]
            out = [self._membership_dict(conn, i) for i in ids]
        if student_id is not None:
            out = [m for m in out if m["student_id"] == student_id]
        if status:
            out = [m for m in out if m["status"] == status]
        return out

    def credit_balance(self, student_id, on_date=None):
        """Total pack credits usable on *on_date* (None = unlimited)."""
        on = parse_date(on_date, "on_date") if on_date else self.today()
        with self.store.read() as conn:
            _row(conn, "students", student_id)
            total = 0
            for m in self.list_memberships(student_id=student_id):
                if m["status"] != "active":
                    continue
                if not (parse_date(m["starts_on"]) <= on
                        <= parse_date(m["expires_on"])):
                    continue
                if m["unlimited"]:
                    return None
                total += m["credits_balance"] or 0
            return total

    def _allocate_credits(self, conn, student_id, needed, on):
        """Allocate *needed* credits oldest-expiring first, across
        packs if necessary. Returns (allocations, unlimited_id):
        allocations is [(membership_id, amount), ...]; when an
        unlimited membership covers the booking, unlimited_id is its
        id and allocations is empty. Raises ConflictError when the
        total usable balance is short."""
        packs = []
        total = 0
        for r in conn.execute(
                "SELECT m.*, p.kind AS plan_kind, p.credits AS "
                "plan_credits FROM memberships m JOIN plans p "
                "ON p.id = m.plan_id WHERE m.student_id = ? "
                "AND m.status = 'active' ORDER BY m.expires_on, m.id",
                (student_id,)):
            if not (parse_date(r["starts_on"]) <= on
                    <= parse_date(r["expires_on"])):
                continue
            if r["plan_kind"] == "membership" and \
                    r["plan_credits"] == 0:
                return [], r["id"]
            balance = conn.execute(
                "SELECT COALESCE(SUM(delta), 0) FROM credit_ledger "
                "WHERE membership_id = ?", (r["id"],)).fetchone()[0]
            if balance > 0:
                packs.append((r["id"], balance))
                total += balance
        if total < needed:
            raise ConflictError(
                "no usable membership/credits for this booking")
        allocations = []
        remaining = needed
        for membership_id, balance in packs:
            if remaining == 0:
                break
            take = min(balance, remaining)
            allocations.append((membership_id, take))
            remaining -= take
        return allocations, None

    def adjust_credits(self, membership_id, delta, note=""):
        require_int(delta, "delta", minimum=-MAX_CREDITS,
                    maximum=MAX_CREDITS)
        if delta == 0:
            raise ValidationError("delta must not be zero")
        with self.store.transaction() as conn:
            m = self._membership_dict(conn, membership_id)
            if m["status"] not in ("active", "frozen"):
                raise ConflictError(
                    f"cannot adjust credits on a {m['status']} "
                    "membership")
            if m["unlimited"]:
                raise ConflictError(
                    "unlimited membership has no credit balance")
            if (m["credits_balance"] or 0) + delta < 0:
                raise ConflictError("credit balance cannot go negative")
            conn.execute(
                "INSERT INTO credit_ledger(membership_id, student_id, "
                "delta, kind, note, created_at) VALUES (?,?,?,?,?,?)",
                (membership_id, m["student_id"], delta, "adjust",
                 require_str(note, "note", allow_empty=True),
                 self.now().isoformat()))
            return self._membership_dict(conn, membership_id)

    def freeze_membership(self, membership_id, on_date=""):
        on = parse_date(on_date, "on_date") if on_date else self.today()
        with self.store.transaction() as conn:
            m = _row(conn, "memberships", membership_id)
            if m["status"] != "active":
                raise ConflictError("only an active membership can freeze")
            if not (parse_date(m["starts_on"]) <= on
                    <= parse_date(m["expires_on"])):
                raise ConflictError(
                    "membership is not in its validity window")
            remaining = m["freeze_allowance_days"] - m["frozen_days_used"]
            if remaining <= 0:
                raise ConflictError("freeze allowance exhausted")
            conn.execute(
                "UPDATE memberships SET status = 'frozen', "
                "frozen_since = ? WHERE id = ?",
                (on.isoformat(), membership_id))
            return self._membership_dict(conn, membership_id)

    def unfreeze_membership(self, membership_id, on_date=""):
        """Unfreeze, extending expiry by the frozen days up to the
        remaining allowance. Freezing longer than the allowance no
        longer bricks the membership: the extension is capped at the
        allowance, and if the capped expiry has already passed the
        membership becomes expired instead of staying frozen."""
        on = parse_date(on_date, "on_date") if on_date else self.today()
        with self.store.transaction() as conn:
            m = _row(conn, "memberships", membership_id)
            if m["status"] != "frozen":
                raise ConflictError("membership is not frozen")
            frozen_since = parse_date(m["frozen_since"])
            days = (on - frozen_since).days
            if days < 0:
                raise ValidationError("on_date is before freeze start")
            remaining = max(
                0, m["freeze_allowance_days"] - m["frozen_days_used"])
            extension = min(days, remaining)
            new_expiry = parse_date(m["expires_on"]) + \
                timedelta(days=extension)
            status = "active" if new_expiry >= on else "expired"
            conn.execute(
                "UPDATE memberships SET status = ?, "
                "frozen_since = '', frozen_days_used = "
                "frozen_days_used + ?, expires_on = ? WHERE id = ?",
                (status, extension, new_expiry.isoformat(),
                 membership_id))
            return self._membership_dict(conn, membership_id)

    def expire_memberships(self, on_date=""):
        """Mark memberships past expiry as expired. Returns ids.

        Frozen memberships expire once today passes their expiry
        plus the freeze extension they could still claim (the lesser
        of days frozen so far and remaining allowance)."""
        on = parse_date(on_date, "on_date") if on_date else self.today()
        with self.store.transaction() as conn:
            ids = []
            for m in conn.execute(
                    "SELECT * FROM memberships WHERE status IN "
                    "('active', 'frozen')").fetchall():
                expiry = parse_date(m["expires_on"])
                if m["status"] == "frozen" and m["frozen_since"]:
                    frozen_days = max(
                        0, (on - parse_date(m["frozen_since"])).days)
                    remaining = max(
                        0, m["freeze_allowance_days"]
                        - m["frozen_days_used"])
                    expiry += timedelta(
                        days=min(frozen_days, remaining))
                if expiry < on:
                    ids.append(m["id"])
            for mid in ids:
                conn.execute(
                    "UPDATE memberships SET status = 'expired', "
                    "frozen_since = '' WHERE id = ?", (mid,))
            return ids

    # -- sessions ---------------------------------------------------
    def _check_session_conflicts(self, conn, instructor_id, area_id,
                                 starts, ends, exclude_id=None,
                                 exclude_exam_id=None):
        for r in conn.execute(
                "SELECT * FROM sessions WHERE status = 'scheduled' "
                "AND (instructor_id = ? OR area_id = ?)",
                (instructor_id, area_id)):
            if exclude_id and r["id"] == exclude_id:
                continue
            if overlaps(starts, ends, parse_datetime(r["starts_at"]),
                        parse_datetime(r["ends_at"])):
                who = "instructor" if r["instructor_id"] == instructor_id \
                    else "area"
                raise ConflictError(
                    f"{who} already has session {r['id']} overlapping "
                    f"{r['starts_at']}..{r['ends_at']}")
        for r in conn.execute(
                "SELECT * FROM grading_exams WHERE status = "
                "'scheduled' AND (instructor_id = ? OR area_id = ?)",
                (instructor_id, area_id)):
            if exclude_exam_id and r["id"] == exclude_exam_id:
                continue
            exam_end = parse_datetime(r["ends_at"]) if r["ends_at"] \
                else parse_datetime(r["starts_at"]) + timedelta(
                    minutes=r["duration_minutes"] or 120)
            if overlaps(starts, ends, parse_datetime(r["starts_at"]),
                        exam_end):
                who = "instructor" if r["instructor_id"] == instructor_id \
                    else "area"
                raise ConflictError(
                    f"{who} already has grading exam {r['id']} "
                    f"overlapping {r['starts_at']}.."
                    f"{exam_end.isoformat()}")

    def _create_session(self, conn, *, class_type_id, title, kind,
                        discipline, instructor_id, area_id, starts,
                        ends, capacity, price_cents, credit_cost,
                        min_rank, min_age, class_type=None, max_age=0,
                        is_sparring=False, is_weapons=False,
                        is_throws=False, is_grappling=False,
                        required_certification=""):
        if ends <= self.now():
            raise ConflictError("session is already over")
        instructor = _decode_instructor(
            conn, _row(conn, "instructors", instructor_id))
        if instructor["status"] != "active":
            raise ConflictError("instructor is not active")
        if not rank_at_least(instructor["rank"], TEACH_MIN_RANK):
            raise ConflictError(
                f"instructor rank {instructor['rank']} is below the "
                f"{TEACH_MIN_RANK} minimum to teach")
        if min_rank and rank_index(instructor["rank"]) <= \
                rank_index(min_rank):
            raise ConflictError(
                "instructor rank must be above the class minimum "
                f"rank {min_rank}")
        area = _row(conn, "areas", area_id)
        if not area["active"]:
            raise ConflictError("area is not active")
        if discipline and discipline not in instructor["disciplines"]:
            raise ConflictError(
                f"instructor does not teach {discipline}")
        if capacity > area["capacity"]:
            raise ConflictError(
                f"capacity {capacity} exceeds area capacity "
                f"{area['capacity']}")
        flags = {
            "is_sparring": bool(class_type["is_sparring"])
            if class_type else is_sparring,
            "is_weapons": bool(class_type["is_weapons"])
            if class_type else is_weapons,
            "is_throws": bool(class_type["is_throws"])
            if class_type else is_throws,
            "is_grappling": bool(class_type["is_grappling"])
            if class_type else is_grappling,
        }
        cert = (class_type["required_certification"]
                if class_type else required_certification)
        if flags["is_weapons"] and not cert:
            cert = "weapons"
        if not surface_ok(area["surface"], **flags):
            raise ConflictError(
                f"surface {area['surface']!r} is not safe for "
                f"{title!r}")
        if cert and not self._has_valid_cert(
                conn, instructor_id, cert, starts.date()):
            raise ConflictError(
                f"instructor lacks a valid {cert} certification")
        avail = instructor["availability"]
        if avail and not is_available(avail, starts, ends):
            raise ConflictError(
                "session is outside instructor availability")
        self._check_session_conflicts(conn, instructor_id, area_id,
                                      starts, ends)
        cur = conn.execute(
            "INSERT INTO sessions(class_type_id, title, kind, "
            "discipline, instructor_id, area_id, starts_at, ends_at, "
            "capacity, price_cents, credit_cost, min_rank, min_age, "
            "max_age, is_sparring, is_weapons, is_throws, "
            "is_grappling, required_certification, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (class_type_id, title, kind, discipline, instructor_id,
             area_id, starts.isoformat(), ends.isoformat(), capacity,
             price_cents, credit_cost, min_rank, min_age, max_age,
             int(flags["is_sparring"]), int(flags["is_weapons"]),
             int(flags["is_throws"]), int(flags["is_grappling"]), cert,
             self.now().isoformat()))
        return _row(conn, "sessions", cur.lastrowid)

    def create_session(self, class_type_id, instructor_id, area_id,
                       starts_at, capacity=None):
        starts = parse_datetime(starts_at, "starts_at")
        if capacity is not None:
            require_int(capacity, "capacity", minimum=1, maximum=10000)
        with self.store.transaction() as conn:
            ct = _row(conn, "class_types", class_type_id)
            if not ct["active"]:
                raise ConflictError("class type is not active")
            area = _row(conn, "areas", area_id)
            ends = starts + timedelta(
                minutes=ct["duration_minutes"] + ct["buffer_minutes"])
            return self._create_session(
                conn, class_type_id=class_type_id, title=ct["name"],
                kind="class", discipline=ct["discipline"],
                instructor_id=instructor_id, area_id=area_id,
                starts=starts, ends=ends,
                capacity=capacity or area["capacity"],
                price_cents=ct["price_cents"],
                credit_cost=ct["credit_cost"],
                min_rank=ct["min_rank"], min_age=ct["min_age"],
                max_age=ct["max_age"], class_type=ct)

    def generate_timetable(self, class_type_id, instructor_id, area_id,
                           weekdays, start_time, start_date, end_date,
                           capacity=None):
        """Recurring weekly sessions; conflicts are skipped, reported."""
        if not isinstance(weekdays, (list, tuple)) or not weekdays:
            raise ValidationError("weekdays must be a non-empty list")
        from .domain import WEEKDAYS
        for d in weekdays:
            if d not in WEEKDAYS:
                raise ValidationError(f"unknown weekday: {d!r}")
        at = parse_time(start_time, "start_time")
        first = parse_date(start_date, "start_date")
        last = parse_date(end_date, "end_date")
        if last < first:
            raise ValidationError("end_date is before start_date")
        if (last - first).days > 366:
            raise ValidationError("timetable range exceeds one year")
        created, skipped = [], []
        day = first
        while day <= last:
            if WEEKDAYS[day.weekday()] in weekdays:
                starts = datetime.combine(day, at)
                try:
                    created.append(self.create_session(
                        class_type_id, instructor_id, area_id, starts,
                        capacity=capacity))
                except ConflictError as exc:
                    skipped.append({"starts_at": starts.isoformat(),
                                    "reason": str(exc)})
            day += timedelta(days=1)
        return {"created": created, "skipped": skipped}

    def get_session(self, session_id):
        with self.store.read() as conn:
            s = _row(conn, "sessions", session_id)
            s["booked"] = conn.execute(
                "SELECT COUNT(*) FROM bookings WHERE session_id = ? "
                "AND status IN ('confirmed', 'checked_in')",
                (session_id,)).fetchone()[0]
            s["spots_left"] = max(0, s["capacity"] - s["booked"])
            return s

    def list_sessions(self, kind=None, status=None, from_date="",
                      to_date=""):
        with self.store.read() as conn:
            ids = [r[0] for r in conn.execute(
                "SELECT id FROM sessions ORDER BY starts_at, id")]
        out = [self.get_session(i) for i in ids]
        if kind:
            out = [s for s in out if s["kind"] == kind]
        if status:
            out = [s for s in out if s["status"] == status]
        if from_date:
            fd = parse_date(from_date, "from_date").isoformat()
            out = [s for s in out if s["starts_at"][:10] >= fd]
        if to_date:
            td = parse_date(to_date, "to_date").isoformat()
            out = [s for s in out if s["starts_at"][:10] <= td]
        return out

    def cancel_session(self, session_id, reason=""):
        """Cancel a session; refund credits, void unpaid invoices."""
        with self.store.transaction() as conn:
            s = _row(conn, "sessions", session_id)
            if s["status"] == "cancelled":
                raise ConflictError("session is already cancelled")
            bookings = [dict(r) for r in conn.execute(
                "SELECT * FROM bookings WHERE session_id = ? "
                "AND status IN ('confirmed', 'checked_in')",
                (session_id,))]
            for b in bookings:
                self._refund_booking_credits(conn, b, "session cancelled")
                self._settle_booking_invoice(
                    conn, b, "session cancelled by dojo")
                conn.execute(
                    "UPDATE bookings SET status = 'cancelled' "
                    "WHERE id = ?", (b["id"],))
            conn.execute(
                "UPDATE waitlist SET status = 'cancelled' "
                "WHERE session_id = ? AND status = 'waiting'",
                (session_id,))
            conn.execute(
                "UPDATE sessions SET status = 'cancelled' WHERE id = ?",
                (session_id,))
            return self.get_session(session_id)

    def update_session(self, session_id, **fields):
        """Update/reschedule a scheduled session. Instructor, area
        and start-time changes re-run availability, surface, cert,
        rank and overlap checks; capacity cannot drop below the
        current booked count or above the area capacity."""
        allowed = {"title", "capacity", "price_cents", "credit_cost",
                   "min_rank", "min_age", "max_age", "starts_at",
                   "instructor_id", "area_id"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update fields: {sorted(unknown)}")
        if not fields:
            raise ValidationError("no fields to update")
        if "title" in fields:
            fields["title"] = require_str(fields["title"], "title")
        if "capacity" in fields:
            require_int(fields["capacity"], "capacity",
                        minimum=1, maximum=10000)
        if "price_cents" in fields:
            require_money(fields["price_cents"], "price_cents")
        if "credit_cost" in fields:
            require_int(fields["credit_cost"], "credit_cost",
                        minimum=0, maximum=100)
        if fields.get("min_rank"):
            rank_index(fields["min_rank"])
        for key in ("min_age", "max_age"):
            if key in fields:
                require_int(fields[key], key, minimum=0, maximum=120)
        with self.store.transaction() as conn:
            session = _row(conn, "sessions", session_id)
            if session["status"] != "scheduled":
                raise ConflictError("only a scheduled session can "
                                    "be updated")
            merged = {**session, **fields}
            if merged["max_age"] and \
                    merged["max_age"] < merged["min_age"]:
                raise ValidationError("max_age is below min_age")
            starts = parse_datetime(merged["starts_at"], "starts_at")
            duration = parse_datetime(session["ends_at"]) - \
                parse_datetime(session["starts_at"])
            ends = starts + duration
            if ends <= self.now():
                raise ConflictError("session is already over")
            booked = conn.execute(
                "SELECT COUNT(*) FROM bookings WHERE session_id = ? "
                "AND status IN ('confirmed', 'checked_in')",
                (session_id,)).fetchone()[0]
            if merged["capacity"] < booked:
                raise ConflictError(
                    f"capacity {merged['capacity']} is below the "
                    f"{booked} existing bookings")
            instructor = _decode_instructor(conn, _row(
                conn, "instructors", merged["instructor_id"]))
            if instructor["status"] != "active":
                raise ConflictError("instructor is not active")
            if not rank_at_least(instructor["rank"], TEACH_MIN_RANK):
                raise ConflictError(
                    "instructor rank is below the minimum to teach")
            if merged["discipline"] and merged["discipline"] not in \
                    instructor["disciplines"]:
                raise ConflictError(
                    f"instructor does not teach "
                    f"{merged['discipline']}")
            area = _row(conn, "areas", merged["area_id"])
            if not area["active"]:
                raise ConflictError("area is not active")
            if merged["capacity"] > area["capacity"]:
                raise ConflictError(
                    "capacity exceeds area capacity")
            class_type = _row(conn, "class_types",
                              session["class_type_id"]) \
                if session["class_type_id"] else None
            flags = self._safety_flags(session, class_type)
            if not surface_ok(area["surface"], **flags):
                raise ConflictError(
                    f"surface {area['surface']!r} is not safe for "
                    "this session")
            cert = (class_type["required_certification"]
                    if class_type
                    else session["required_certification"])
            if cert and not self._has_valid_cert(
                    conn, merged["instructor_id"], cert, starts.date()):
                raise ConflictError(
                    f"instructor lacks a valid {cert} certification")
            if instructor["availability"] and not is_available(
                    instructor["availability"], starts, ends):
                raise ConflictError(
                    "session is outside instructor availability")
            self._check_session_conflicts(
                conn, merged["instructor_id"], merged["area_id"],
                starts, ends, exclude_id=session_id)
            fields["starts_at"] = starts.isoformat()
            fields["ends_at"] = ends.isoformat()
            assignments = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(
                f"UPDATE sessions SET {assignments} WHERE id = ?",
                (*fields.values(), session_id))
            return self.get_session(session_id)

    # -- booking safety ---------------------------------------------
    def _safety_flags(self, session, class_type):
        if class_type is not None:
            return {k: bool(class_type[k]) for k in (
                "is_sparring", "is_weapons", "is_throws",
                "is_grappling")}
        return {k: bool(session[k]) for k in (
            "is_sparring", "is_weapons", "is_throws", "is_grappling")}

    def _check_student_safety(self, conn, student, session,
                              class_type, on_date):
        """Full safety gate, run at booking and again at check-in."""
        if student["status"] != "active":
            raise ConflictError("student is not active")
        if session["discipline"] and \
                student["discipline"] != session["discipline"]:
            raise ConflictError(
                f"student discipline {student['discipline']} does "
                f"not match session discipline "
                f"{session['discipline']}")
        if not student["waiver_expires_on"] or \
                parse_date(student["waiver_expires_on"]) < on_date:
            raise ConflictError(
                "waiver is missing or expired; booking blocked")
        min_rank = session["min_rank"] or \
            (class_type["min_rank"] if class_type else "")
        if min_rank and not rank_at_least(student["rank"], min_rank):
            raise ConflictError(
                f"requires rank {min_rank} or above "
                f"(student is {student['rank']})")
        min_age = session["min_age"] or \
            (class_type["min_age"] if class_type else 0)
        max_age = session["max_age"] or \
            (class_type["max_age"] if class_type else 0)
        if min_age or max_age:
            if not student["date_of_birth"]:
                raise ConflictError(
                    "date of birth required for age-restricted class")
            age = age_on(student["date_of_birth"], on_date)
            if min_age and age < min_age:
                raise ConflictError(
                    f"requires age {min_age}+ (student is {age})")
            if max_age and age > max_age:
                raise ConflictError(
                    f"requires age {max_age} or under "
                    f"(student is {age})")
        flags = self._safety_flags(session, class_type)
        health = {str(f).strip().lower() for f in json.loads(
            student["health_flags"] or "[]")}
        for flag in sorted(health):
            rule = HEALTH_FLAG_RULES.get(flag)
            if rule == "all":
                raise ConflictError(
                    f"health flag {flag!r} blocks training")
            if rule and flags.get(f"is_{rule}"):
                raise ConflictError(
                    f"health flag {flag!r} blocks this class")
        if flags["is_sparring"]:
            if not student["protective_gear"]:
                raise ConflictError(
                    "sparring requires protective gear on file")
            if not student["medical_expires_on"] or \
                    parse_date(student["medical_expires_on"]) < on_date:
                raise ConflictError(
                    "sparring requires a valid medical clearance")
        if flags["is_weapons"]:
            if not student["medical_expires_on"] or \
                    parse_date(student["medical_expires_on"]) < on_date:
                raise ConflictError(
                    "weapons class requires a valid medical "
                    "clearance")
        minor_age = self._setting_int(conn, "minor_age", 18)
        if student["date_of_birth"] and \
                age_on(student["date_of_birth"], on_date) < minor_age:
            if not student["guardian_name"]:
                raise ConflictError("minors require a guardian on file")

    def _refund_booking_credits(self, conn, booking, note):
        """Refund every credit spend recorded for this booking
        (possibly split across packs), once per spend."""
        spends = conn.execute(
            "SELECT membership_id, SUM(-delta) AS spent FROM "
            "credit_ledger WHERE booking_id = ? AND kind = 'spend' "
            "GROUP BY membership_id", (booking["id"],)).fetchall()
        for row in spends:
            already = conn.execute(
                "SELECT COALESCE(SUM(delta), 0) FROM credit_ledger "
                "WHERE booking_id = ? AND kind = 'refund' AND "
                "membership_id = ?",
                (booking["id"], row["membership_id"])).fetchone()[0]
            owed = row["spent"] - already
            if owed > 0:
                conn.execute(
                    "INSERT INTO credit_ledger(membership_id, "
                    "student_id, delta, kind, booking_id, note, "
                    "created_at) VALUES (?,?,?,?,?,?,?)",
                    (row["membership_id"], booking["student_id"], owed,
                     "refund", booking["id"], note,
                     self.now().isoformat()))

    def _book_in_txn(self, conn, session_id, student_id,
                     use_credits=True):
        session = _row(conn, "sessions", session_id)
        if session["status"] != "scheduled":
            raise ConflictError("session is not scheduled")
        if parse_datetime(session["ends_at"]) <= self.now():
            raise ConflictError("session is already over")
        student = _row(conn, "students", student_id)
        class_type = _row(conn, "class_types", session["class_type_id"]) \
            if session["class_type_id"] else None
        starts = parse_datetime(session["starts_at"])
        self._check_student_safety(conn, student, session, class_type,
                                   starts.date())
        existing = conn.execute(
            "SELECT 1 FROM bookings WHERE session_id = ? "
            "AND student_id = ? AND status IN "
            "('confirmed', 'checked_in')",
            (session_id, student_id)).fetchone()
        if existing:
            raise ConflictError("student already booked into session")
        booked = conn.execute(
            "SELECT COUNT(*) FROM bookings WHERE session_id = ? "
            "AND status IN ('confirmed', 'checked_in')",
            (session_id,)).fetchone()[0]
        if booked >= session["capacity"]:
            raise ConflictError("session is full")
        # Student double-booking across overlapping sessions.
        for r in conn.execute(
                "SELECT s.* FROM bookings b JOIN sessions s "
                "ON s.id = b.session_id WHERE b.student_id = ? "
                "AND b.status IN ('confirmed', 'checked_in') "
                "AND s.status = 'scheduled'", (student_id,)):
            if overlaps(starts, parse_datetime(session["ends_at"]),
                        parse_datetime(r["starts_at"]),
                        parse_datetime(r["ends_at"])):
                raise ConflictError(
                    "student has an overlapping booking "
                    f"(session {r['id']})")
        credits_used, membership_id, invoice_id = 0, None, None
        allocations = []
        cost = session["credit_cost"]
        if use_credits and cost > 0:
            allocations, unlimited_id = self._allocate_credits(
                conn, student_id, cost, starts.date())
            if unlimited_id is not None:
                membership_id = unlimited_id
            else:
                membership_id = allocations[0][0]
                credits_used = cost
        elif not use_credits and session["price_cents"] == 0 \
                and cost > 0:
            raise ConflictError(
                "this class is credit-only (no pay-per-class price); "
                "book with credits")
        elif session["price_cents"] > 0:
            invoice_id = self._create_invoice(
                conn, student_id,
                [(session["title"] or "Class", 1,
                  session["price_cents"])])
        cur = conn.execute(
            "INSERT INTO bookings(session_id, student_id, status, "
            "credits_used, membership_id, invoice_id, created_at) "
            "VALUES (?,?, 'confirmed', ?,?,?,?)",
            (session_id, student_id, credits_used, membership_id,
             invoice_id, self.now().isoformat()))
        booking_id = cur.lastrowid
        for alloc_membership_id, amount in allocations:
            conn.execute(
                "INSERT INTO credit_ledger(membership_id, student_id, "
                "delta, kind, booking_id, note, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (alloc_membership_id, student_id, -amount, "spend",
                 booking_id, session["title"],
                 self.now().isoformat()))
        return _row(conn, "bookings", booking_id)

    def book(self, session_id, student_id, use_credits=True):
        require_bool(use_credits, "use_credits")
        with self.store.transaction() as conn:
            return self._book_in_txn(conn, session_id, student_id,
                                     use_credits=use_credits)

    def get_booking(self, booking_id):
        with self.store.read() as conn:
            return _row(conn, "bookings", booking_id)

    def list_bookings(self, session_id=None, student_id=None,
                      status=None):
        with self.store.read() as conn:
            out = [dict(r) for r in conn.execute(
                "SELECT * FROM bookings ORDER BY id")]
        if session_id is not None:
            out = [b for b in out if b["session_id"] == session_id]
        if student_id is not None:
            out = [b for b in out if b["student_id"] == student_id]
        if status:
            out = [b for b in out if b["status"] == status]
        return out

    def cancel_booking(self, booking_id, now=None):
        at = parse_datetime(now, "now") if now else self.now()
        with self.store.transaction() as conn:
            booking = _row(conn, "bookings", booking_id)
            if booking["status"] not in ("confirmed",):
                raise ConflictError(
                    f"cannot cancel a {booking['status']} booking")
            session = _row(conn, "sessions", booking["session_id"])
            starts = parse_datetime(session["starts_at"])
            hours = (starts - at).total_seconds() / 3600
            outcome = cancellation_outcome(
                hours, self._setting_int(conn, "cancellation_hours", 24),
                forfeit_late=bool(self._setting_int(
                    conn, "late_cancel_credit_forfeit", 1)))
            if outcome["refund_credits"]:
                self._refund_booking_credits(conn, booking,
                                             "cancelled on time")
            if outcome["timing"] == "on_time":
                self._settle_booking_invoice(
                    conn, booking, "booking cancelled on time")
            conn.execute(
                "UPDATE bookings SET status = 'cancelled' WHERE id = ?",
                (booking_id,))
            promoted = self._promote_waitlist(conn, session["id"])
            result = _row(conn, "bookings", booking_id)
            result["cancellation"] = outcome
            result["promoted_booking_ids"] = [b["id"] for b in promoted]
            result["promoted_booking_id"] = \
                promoted[0]["id"] if promoted else None
            return result

    def mark_no_show(self, booking_id, now=None):
        at = parse_datetime(now, "now") if now else self.now()
        with self.store.transaction() as conn:
            booking = _row(conn, "bookings", booking_id)
            if booking["status"] not in ("confirmed",):
                raise ConflictError(
                    f"cannot no-show a {booking['status']} booking")
            session = _row(conn, "sessions", booking["session_id"])
            if at < parse_datetime(session["starts_at"]):
                raise ConflictError(
                    "session has not started; cannot mark no-show")
            conn.execute(
                "UPDATE bookings SET status = 'no_show' WHERE id = ?",
                (booking_id,))
            fee = self._setting_int(conn, "no_show_fee_cents", 0)
            invoice_id = None
            if fee > 0:
                invoice_id = self._create_invoice(
                    conn, booking["student_id"],
                    [("No-show fee", 1, fee)])
            result = _row(conn, "bookings", booking_id)
            result["no_show_invoice_id"] = invoice_id
            return result

    def check_in(self, booking_id, now=None):
        """Check in, re-running the full booking safety gate as of
        the session date (waiver, medical, gear, status, rank, age,
        discipline, health flags). Allowed from 2 hours before the
        session start until 4 hours after it ends, so attendance
        cannot be farmed for future sessions."""
        at = parse_datetime(now, "now") if now else self.now()
        with self.store.transaction() as conn:
            booking = _row(conn, "bookings", booking_id)
            if booking["status"] == "checked_in":
                raise ConflictError("already checked in")
            if booking["status"] != "confirmed":
                raise ConflictError(
                    f"cannot check in a {booking['status']} booking")
            session = _row(conn, "sessions", booking["session_id"])
            if session["status"] != "scheduled":
                raise ConflictError("session is not scheduled")
            starts = parse_datetime(session["starts_at"])
            ends = parse_datetime(session["ends_at"])
            if at < starts - timedelta(hours=2):
                raise ConflictError(
                    "too early to check in (opens 2 hours before "
                    "the session)")
            if at > ends + timedelta(hours=4):
                raise ConflictError(
                    "too late to check in (closed 4 hours after "
                    "the session)")
            student = _row(conn, "students", booking["student_id"])
            class_type = _row(conn, "class_types",
                              session["class_type_id"]) \
                if session["class_type_id"] else None
            self._check_student_safety(conn, student, session,
                                       class_type, starts.date())
            if booking["invoice_id"]:
                inv = self._invoice_dict(conn, booking["invoice_id"])
                if inv["status"] in ("void", "refunded"):
                    raise ConflictError(
                        "booking invoice was voided/refunded; "
                        "check-in blocked")
            if booking["membership_id"]:
                membership = _row(conn, "memberships",
                                  booking["membership_id"])
                if membership["status"] == "cancelled":
                    raise ConflictError(
                        "membership was cancelled; check-in blocked")
            conn.execute(
                "UPDATE bookings SET status = 'checked_in', "
                "checked_in_at = ? WHERE id = ?",
                (at.isoformat(), booking_id))
            return _row(conn, "bookings", booking_id)

    # -- waitlist ---------------------------------------------------
    def join_waitlist(self, session_id, student_id):
        with self.store.transaction() as conn:
            session = _row(conn, "sessions", session_id)
            if session["status"] != "scheduled":
                raise ConflictError("session is not scheduled")
            if parse_datetime(session["ends_at"]) <= self.now():
                raise ConflictError("session is already over")
            _row(conn, "students", student_id)
            if conn.execute(
                    "SELECT 1 FROM bookings WHERE session_id = ? "
                    "AND student_id = ? AND status IN "
                    "('confirmed', 'checked_in')",
                    (session_id, student_id)).fetchone():
                raise ConflictError("student already booked")
            if conn.execute(
                    "SELECT 1 FROM waitlist WHERE session_id = ? "
                    "AND student_id = ? AND status = 'waiting'",
                    (session_id, student_id)).fetchone():
                raise ConflictError("student already on waitlist")
            cur = conn.execute(
                "INSERT INTO waitlist(session_id, student_id, status, "
                "created_at) VALUES (?,?, 'waiting', ?)",
                (session_id, student_id, self.now().isoformat()))
            return _row(conn, "waitlist", cur.lastrowid)

    def list_waitlist(self, session_id):
        with self.store.read() as conn:
            _row(conn, "sessions", session_id)
            return [dict(r) for r in conn.execute(
                "SELECT * FROM waitlist WHERE session_id = ? "
                "ORDER BY id", (session_id,))]

    def _promote_waitlist(self, conn, session_id):
        """Promote waitlisted students while spots remain, skipping
        ineligible entries (they stay waiting). Returns the list of
        bookings created, in promotion order."""
        session = _row(conn, "sessions", session_id)
        promoted = []
        while True:
            booked = conn.execute(
                "SELECT COUNT(*) FROM bookings WHERE session_id = ? "
                "AND status IN ('confirmed', 'checked_in')",
                (session_id,)).fetchone()[0]
            if booked >= session["capacity"]:
                return promoted
            progressed = False
            for entry in conn.execute(
                    "SELECT * FROM waitlist WHERE session_id = ? "
                    "AND status = 'waiting' ORDER BY id",
                    (session_id,)).fetchall():
                # Savepoint so a failed promotion attempt
                # (safety/credits) does not poison the transaction.
                conn.execute("SAVEPOINT promote")
                try:
                    booking = self._book_in_txn(
                        conn, session_id, entry["student_id"])
                except (ConflictError, ValidationError):
                    conn.execute("ROLLBACK TO promote")
                    conn.execute("RELEASE promote")
                    continue
                conn.execute("RELEASE promote")
                conn.execute(
                    "UPDATE waitlist SET status = 'promoted' "
                    "WHERE id = ?", (entry["id"],))
                promoted.append(booking)
                progressed = True
                break
            if not progressed:
                return promoted

    def promote_waitlist(self, session_id):
        with self.store.transaction() as conn:
            _row(conn, "sessions", session_id)
            return self._promote_waitlist(conn, session_id)

    # -- private lessons / seminars ---------------------------------
    def book_private_lesson(self, student_id, instructor_id, area_id,
                            starts_at, duration_minutes=60,
                            price_cents=0, discipline="",
                            use_credits=False, min_rank="", min_age=0,
                            max_age=0, is_sparring=False,
                            is_weapons=False, is_throws=False,
                            is_grappling=False,
                            required_certification=""):
        starts = parse_datetime(starts_at, "starts_at")
        require_int(duration_minutes, "duration_minutes",
                    minimum=15, maximum=480)
        require_money(price_cents, "price_cents")
        require_bool(use_credits, "use_credits")
        if discipline and discipline not in DISCIPLINES:
            raise ValidationError(f"unknown discipline: {discipline!r}")
        if min_rank:
            rank_index(min_rank)
        require_int(min_age, "min_age", minimum=0, maximum=120)
        require_int(max_age, "max_age", minimum=0, maximum=120)
        if max_age and max_age < min_age:
            raise ValidationError("max_age is below min_age")
        if required_certification and \
                required_certification not in CERT_TYPES:
            raise ValidationError("unknown required_certification")
        for label, val in (("is_sparring", is_sparring),
                           ("is_weapons", is_weapons),
                           ("is_throws", is_throws),
                           ("is_grappling", is_grappling)):
            require_bool(val, label)
        if (is_sparring or is_weapons) and not min_rank:
            min_rank = "yellow"
        with self.store.transaction() as conn:
            student = _row(conn, "students", student_id)
            disc = discipline or student["discipline"]
            session = self._create_session(
                conn, class_type_id=None, title="Private lesson",
                kind="private", discipline=disc,
                instructor_id=instructor_id, area_id=area_id,
                starts=starts,
                ends=starts + timedelta(minutes=duration_minutes),
                capacity=1, price_cents=price_cents,
                credit_cost=1 if use_credits else 0,
                min_rank=min_rank, min_age=min_age, max_age=max_age,
                is_sparring=is_sparring, is_weapons=is_weapons,
                is_throws=is_throws, is_grappling=is_grappling,
                required_certification=required_certification)
            booking = self._book_in_txn(conn, session["id"], student_id,
                                        use_credits=use_credits)
            return {"session": session, "booking": booking}

    def create_seminar(self, title, instructor_id, area_id, starts_at,
                       duration_minutes=180, capacity=None,
                       ticket_price_cents=0, discipline="",
                       min_rank="", min_age=0, max_age=0,
                       is_sparring=False, is_weapons=False,
                       is_throws=False, is_grappling=False,
                       required_certification=""):
        """Create a seminar. Capacity defaults to the area capacity.
        An empty discipline means open to all disciplines."""
        title = require_str(title, "title")
        starts = parse_datetime(starts_at, "starts_at")
        require_int(duration_minutes, "duration_minutes",
                    minimum=15, maximum=1440)
        if capacity is not None:
            require_int(capacity, "capacity", minimum=1, maximum=10000)
        require_money(ticket_price_cents, "ticket_price_cents")
        if discipline and discipline not in DISCIPLINES:
            raise ValidationError(f"unknown discipline: {discipline!r}")
        if min_rank:
            rank_index(min_rank)
        require_int(min_age, "min_age", minimum=0, maximum=120)
        require_int(max_age, "max_age", minimum=0, maximum=120)
        if max_age and max_age < min_age:
            raise ValidationError("max_age is below min_age")
        if required_certification and \
                required_certification not in CERT_TYPES:
            raise ValidationError("unknown required_certification")
        for label, val in (("is_sparring", is_sparring),
                           ("is_weapons", is_weapons),
                           ("is_throws", is_throws),
                           ("is_grappling", is_grappling)):
            require_bool(val, label)
        if (is_sparring or is_weapons) and not min_rank:
            min_rank = "yellow"
        with self.store.transaction() as conn:
            area = _row(conn, "areas", area_id)
            return self._create_session(
                conn, class_type_id=None, title=title, kind="seminar",
                discipline=discipline, instructor_id=instructor_id,
                area_id=area_id, starts=starts,
                ends=starts + timedelta(minutes=duration_minutes),
                capacity=capacity or area["capacity"],
                price_cents=ticket_price_cents,
                credit_cost=0, min_rank=min_rank, min_age=min_age,
                max_age=max_age, is_sparring=is_sparring,
                is_weapons=is_weapons, is_throws=is_throws,
                is_grappling=is_grappling,
                required_certification=required_certification)

    def sell_seminar_ticket(self, session_id, student_id):
        with self.store.transaction() as conn:
            session = _row(conn, "sessions", session_id)
            if session["kind"] != "seminar":
                raise ConflictError("session is not a seminar")
            return self._book_in_txn(conn, session_id, student_id,
                                     use_credits=False)

    # -- attendance / grading ---------------------------------------
    def attendance_count(self, student_id, since="", discipline=None,
                         kinds=None):
        """Checked-in sessions strictly after *since* (a class on
        the last grading day itself does not count toward the next
        grade). Optionally filter by session discipline and kind
        (e.g. kinds=("class",) for grading eligibility)."""
        with self.store.read() as conn:
            _row(conn, "students", student_id)
            rows = conn.execute(
                "SELECT s.starts_at, s.discipline, s.kind FROM "
                "bookings b JOIN sessions s ON s.id = b.session_id "
                "WHERE b.student_id = ? AND b.status = 'checked_in'",
                (student_id,)).fetchall()
        if discipline is not None:
            rows = [r for r in rows if r["discipline"] == discipline]
        if kinds is not None:
            rows = [r for r in rows if r["kind"] in kinds]
        if since:
            since_d = parse_date(since, "since")
            rows = [r for r in rows
                    if parse_datetime(r["starts_at"]).date() > since_d]
        return len(rows)

    def grading_eligibility(self, student_id, on_date="",
                            min_classes=None, min_days=None):
        on = parse_date(on_date, "on_date") if on_date else self.today()
        with self.store.read() as conn:
            student = _row(conn, "students", student_id)
            mc = min_classes if min_classes is not None else \
                self._setting_int(conn, "grading_min_classes", 20)
            md = min_days if min_days is not None else \
                self._setting_int(conn, "grading_min_days_in_grade", 90)
        require_int(mc, "min_classes", minimum=0)
        require_int(md, "min_days", minimum=0)
        since = student["last_grading_on"] or student["joined_on"]
        attended = self.attendance_count(
            student_id, since=since,
            discipline=student["discipline"], kinds=("class",))
        days = (on - parse_date(since)).days if since else 0
        ok, reasons = grading_eligible(attended, max(0, days), mc, md)
        return {"student_id": student_id, "eligible": ok,
                "reasons": reasons, "classes_attended": attended,
                "days_in_grade": max(0, days), "min_classes": mc,
                "min_days": md, "current_rank": student["rank"],
                "next_rank": next_rank(student["rank"])}

    def create_grading_exam(self, title, discipline, instructor_id,
                            starts_at, area_id=None, fee_cents=0,
                            target_rank="", min_classes=None,
                            min_days_in_grade=None, capacity=None,
                            duration_minutes=120):
        title = require_str(title, "title")
        if discipline not in DISCIPLINES:
            raise ValidationError(f"unknown discipline: {discipline!r}")
        starts = parse_datetime(starts_at, "starts_at")
        require_money(fee_cents, "fee_cents")
        if target_rank:
            rank_index(target_rank)
        if capacity is not None:
            require_int(capacity, "capacity",
                        minimum=1, maximum=10000)
        require_int(duration_minutes, "duration_minutes",
                    minimum=15, maximum=1440)
        ends = starts + timedelta(minutes=duration_minutes)
        if ends <= self.now():
            raise ConflictError("exam is already over")
        with self.store.transaction() as conn:
            instructor = _decode_instructor(
                conn, _row(conn, "instructors", instructor_id))
            if instructor["status"] != "active":
                raise ConflictError("examiner is not active")
            if discipline not in instructor["disciplines"]:
                raise ConflictError(
                    "examiner does not teach this discipline")
            if not rank_at_least(instructor["rank"],
                                 EXAMINE_MIN_RANK):
                raise ConflictError(
                    f"examiner rank {instructor['rank']} is below "
                    f"the {EXAMINE_MIN_RANK} minimum to examine")
            if target_rank and rank_index(instructor["rank"]) <= \
                    rank_index(target_rank):
                raise ConflictError(
                    "examiner rank must be above the target rank")
            if area_id is not None:
                area = _row(conn, "areas", area_id)
                if not area["active"]:
                    raise ConflictError("area is not active")
                if capacity is None:
                    capacity = area["capacity"]
                elif capacity > area["capacity"]:
                    raise ConflictError(
                        "capacity exceeds area capacity")
            if capacity is None:
                capacity = 30
            if instructor["availability"] and not is_available(
                    instructor["availability"], starts, ends):
                raise ConflictError(
                    "exam is outside examiner availability")
            self._check_session_conflicts(conn, instructor_id,
                                          area_id, starts, ends)
            mc = min_classes if min_classes is not None else \
                self._setting_int(conn, "grading_min_classes", 20)
            md = min_days_in_grade if min_days_in_grade is not None \
                else self._setting_int(
                    conn, "grading_min_days_in_grade", 90)
            require_int(mc, "min_classes", minimum=0, maximum=100000)
            require_int(md, "min_days_in_grade",
                        minimum=0, maximum=36500)
            cur = conn.execute(
                "INSERT INTO grading_exams(title, discipline, "
                "target_rank, instructor_id, area_id, starts_at, "
                "ends_at, duration_minutes, fee_cents, min_classes, "
                "min_days_in_grade, capacity, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (title, discipline, target_rank, instructor_id, area_id,
                 starts.isoformat(), ends.isoformat(),
                 duration_minutes, fee_cents, mc, md, capacity,
                 self.now().isoformat()))
            return _row(conn, "grading_exams", cur.lastrowid)

    def get_grading_exam(self, exam_id):
        with self.store.read() as conn:
            return _row(conn, "grading_exams", exam_id)

    def list_grading_exams(self, status=None):
        with self.store.read() as conn:
            out = [dict(r) for r in conn.execute(
                "SELECT * FROM grading_exams ORDER BY starts_at, id")]
        if status:
            out = [e for e in out if e["status"] == status]
        return out

    def update_grading_exam(self, exam_id, **fields):
        allowed = {"title", "fee_cents", "target_rank", "capacity",
                   "min_classes", "min_days_in_grade", "starts_at",
                   "duration_minutes", "instructor_id", "area_id"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update fields: {sorted(unknown)}")
        if not fields:
            raise ValidationError("no fields to update")
        if "title" in fields:
            fields["title"] = require_str(fields["title"], "title")
        if "fee_cents" in fields:
            require_money(fields["fee_cents"], "fee_cents")
        if fields.get("target_rank"):
            rank_index(fields["target_rank"])
        if "capacity" in fields:
            require_int(fields["capacity"], "capacity",
                        minimum=1, maximum=10000)
        if "duration_minutes" in fields:
            require_int(fields["duration_minutes"],
                        "duration_minutes", minimum=15, maximum=1440)
        for key in ("min_classes", "min_days_in_grade"):
            if key in fields:
                require_int(fields[key], key, minimum=0,
                            maximum=100000)
        with self.store.transaction() as conn:
            exam = _row(conn, "grading_exams", exam_id)
            if exam["status"] != "scheduled":
                raise ConflictError(
                    "only a scheduled exam can be updated")
            merged = {**exam, **fields}
            starts = parse_datetime(merged["starts_at"], "starts_at")
            ends = starts + timedelta(
                minutes=merged["duration_minutes"])
            if ends <= self.now():
                raise ConflictError("exam is already over")
            registered = conn.execute(
                "SELECT COUNT(*) FROM grading_entries WHERE "
                "exam_id = ? AND status = 'registered'",
                (exam_id,)).fetchone()[0]
            if merged["capacity"] < registered:
                raise ConflictError(
                    "capacity is below registered entries")
            instructor = _decode_instructor(conn, _row(
                conn, "instructors", merged["instructor_id"]))
            if instructor["status"] != "active":
                raise ConflictError("examiner is not active")
            if merged["discipline"] not in instructor["disciplines"]:
                raise ConflictError(
                    "examiner does not teach this discipline")
            if not rank_at_least(instructor["rank"],
                                 EXAMINE_MIN_RANK):
                raise ConflictError(
                    "examiner rank is below the minimum to examine")
            if merged["area_id"] is not None:
                area = _row(conn, "areas", merged["area_id"])
                if merged["capacity"] > area["capacity"]:
                    raise ConflictError(
                        "capacity exceeds area capacity")
            self._check_session_conflicts(
                conn, merged["instructor_id"], merged["area_id"],
                starts, ends, exclude_exam_id=exam_id)
            fields["starts_at"] = starts.isoformat()
            fields["ends_at"] = ends.isoformat()
            assignments = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(
                f"UPDATE grading_exams SET {assignments} WHERE id = ?",
                (*fields.values(), exam_id))
            return _row(conn, "grading_exams", exam_id)

    def cancel_grading_exam(self, exam_id):
        """Cancel an exam; registered entries are cancelled and
        their fees refunded/voided."""
        with self.store.transaction() as conn:
            exam = _row(conn, "grading_exams", exam_id)
            if exam["status"] == "cancelled":
                raise ConflictError("exam is already cancelled")
            for entry in conn.execute(
                    "SELECT * FROM grading_entries WHERE exam_id = ? "
                    "AND status = 'registered'",
                    (exam_id,)).fetchall():
                if entry["invoice_id"]:
                    inv = self._invoice_dict(conn,
                                             entry["invoice_id"])
                    if inv["paid_cents"] > 0:
                        conn.execute(
                            "INSERT INTO payments(invoice_id, "
                            "amount_cents, method, paid_on, reference, "
                            "created_at) VALUES (?,?,?,?,?,?)",
                            (entry["invoice_id"], -inv["paid_cents"],
                             "refund", self.today().isoformat(),
                             "grading exam cancelled",
                             self.now().isoformat()))
                        conn.execute(
                            "UPDATE invoices SET status = 'refunded' "
                            "WHERE id = ?", (entry["invoice_id"],))
                    elif inv["status"] not in ("void", "refunded"):
                        conn.execute(
                            "UPDATE invoices SET status = 'void' "
                            "WHERE id = ?", (entry["invoice_id"],))
                conn.execute(
                    "UPDATE grading_entries SET status = 'cancelled' "
                    "WHERE id = ?", (entry["id"],))
            conn.execute(
                "UPDATE grading_exams SET status = 'cancelled' "
                "WHERE id = ?", (exam_id,))
            return _row(conn, "grading_exams", exam_id)

    def register_for_grading(self, exam_id, student_id):
        with self.store.transaction() as conn:
            exam = _row(conn, "grading_exams", exam_id)
            if exam["status"] != "scheduled":
                raise ConflictError("exam is not scheduled")
            if parse_datetime(exam["starts_at"]) <= self.now():
                raise ConflictError("exam has already started")
            student = _row(conn, "students", student_id)
            if student["status"] != "active":
                raise ConflictError("student is not active")
            if student["discipline"] != exam["discipline"]:
                raise ConflictError(
                    "student discipline does not match exam")
            nxt = next_rank(student["rank"])
            if nxt is None:
                raise ConflictError("student is at the top rank")
            if exam["target_rank"] and exam["target_rank"] != nxt:
                raise ConflictError(
                    f"exam targets {exam['target_rank']}; student's "
                    f"next rank is {nxt}")
            exam_date = parse_datetime(exam["starts_at"]).date()
            if not student["waiver_expires_on"] or \
                    parse_date(student["waiver_expires_on"]) < exam_date:
                raise ConflictError("waiver expired; grading blocked")
            count = conn.execute(
                "SELECT COUNT(*) FROM grading_entries WHERE exam_id = ? "
                "AND status = 'registered'", (exam_id,)).fetchone()[0]
            if count >= exam["capacity"]:
                raise ConflictError("exam is full")
            elig = self.grading_eligibility(
                student_id, on_date=exam_date,
                min_classes=exam["min_classes"],
                min_days=exam["min_days_in_grade"])
            if not elig["eligible"]:
                raise ConflictError(
                    "not eligible: " + "; ".join(elig["reasons"]))
            invoice_id = None
            if exam["fee_cents"] > 0:
                invoice_id = self._create_invoice(
                    conn, student_id,
                    [(f"Grading exam: {exam['title']}", 1,
                      exam["fee_cents"])])
            try:
                cur = conn.execute(
                    "INSERT INTO grading_entries(exam_id, student_id, "
                    "status, from_rank, to_rank, invoice_id, "
                    "created_at) VALUES (?,?, 'registered', ?,?,?,?)",
                    (exam_id, student_id, student["rank"], nxt,
                     invoice_id, self.now().isoformat()))
            except Exception as exc:
                if "UNIQUE" in str(exc):
                    raise ConflictError(
                        "student already registered for this exam"
                    ) from None
                raise
            return _row(conn, "grading_entries", cur.lastrowid)

    def record_grading_result(self, entry_id, passed, on_date=""):
        """Record a result on/after the exam date, once the exam
        fee is paid. A pass promotes the student and issues the
        certificate number."""
        require_bool(passed, "passed")
        on = parse_date(on_date, "on_date") if on_date else self.today()
        with self.store.transaction() as conn:
            entry = _row(conn, "grading_entries", entry_id)
            if entry["status"] != "registered":
                raise ConflictError(
                    f"entry already decided ({entry['status']})")
            exam = _row(conn, "grading_exams", entry["exam_id"])
            exam_date = parse_datetime(exam["starts_at"]).date()
            if on < exam_date or self.today() < exam_date:
                raise ConflictError(
                    "grading result cannot be recorded before the "
                    "exam date")
            if entry["invoice_id"]:
                inv = self._invoice_dict(conn, entry["invoice_id"])
                if inv["balance_cents"] > 0:
                    raise ConflictError(
                        "grading fee is unpaid; result cannot be "
                        "recorded")
            student = _row(conn, "students", entry["student_id"])
            if student["status"] != "active":
                raise ConflictError("student is not active")
            certificate = ""
            if passed:
                if student["rank"] != entry["from_rank"]:
                    raise ConflictError(
                        "student rank changed since registration")
                certificate = (
                    f"CERT-{entry['exam_id']:04d}-{entry_id:04d}")
                conn.execute(
                    "UPDATE students SET rank = ?, last_grading_on = ? "
                    "WHERE id = ?",
                    (entry["to_rank"], on.isoformat(),
                     entry["student_id"]))
            conn.execute(
                "UPDATE grading_entries SET status = ?, result = ?, "
                "certificate_no = ? WHERE id = ?",
                ("passed" if passed else "failed",
                 "pass" if passed else "fail", certificate, entry_id))
            return _row(conn, "grading_entries", entry_id)

    def list_grading_entries(self, exam_id=None, student_id=None):
        with self.store.read() as conn:
            out = [dict(r) for r in conn.execute(
                "SELECT * FROM grading_entries ORDER BY id")]
        if exam_id is not None:
            out = [e for e in out if e["exam_id"] == exam_id]
        if student_id is not None:
            out = [e for e in out if e["student_id"] == student_id]
        return out

    # -- incidents --------------------------------------------------
    def log_incident(self, description, student_id=None,
                     session_id=None, occurred_at="",
                     severity="minor", action_taken="",
                     reported_by=""):
        description = require_str(description, "description",
                                  max_len=2000)
        if severity not in SEVERITIES:
            raise ValidationError(f"unknown severity: {severity!r}")
        occurred = parse_datetime(occurred_at, "occurred_at") \
            if occurred_at else self.now()
        with self.store.transaction() as conn:
            if student_id is not None:
                _row(conn, "students", student_id)
            if session_id is not None:
                _row(conn, "sessions", session_id)
            cur = conn.execute(
                "INSERT INTO incidents(student_id, session_id, "
                "occurred_at, severity, description, action_taken, "
                "reported_by, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (student_id, session_id, occurred.isoformat(), severity,
                 description,
                 require_str(action_taken, "action_taken",
                             allow_empty=True, max_len=2000),
                 require_str(reported_by, "reported_by",
                             allow_empty=True),
                 self.now().isoformat()))
            return _row(conn, "incidents", cur.lastrowid)

    def list_incidents(self, student_id=None, severity=None):
        with self.store.read() as conn:
            out = [dict(r) for r in conn.execute(
                "SELECT * FROM incidents ORDER BY occurred_at, id")]
        if student_id is not None:
            out = [i for i in out if i["student_id"] == student_id]
        if severity:
            out = [i for i in out if i["severity"] == severity]
        return out

    # -- retail -----------------------------------------------------
    def add_product(self, sku, name, price_cents, stock=0,
                    category="gear"):
        sku = require_str(sku, "sku", max_len=64)
        name = require_str(name, "name")
        require_money(price_cents, "price_cents")
        require_int(stock, "stock", minimum=0, maximum=MAX_STOCK)
        if category not in PRODUCT_CATEGORIES:
            raise ValidationError(f"unknown category: {category!r}")
        with self.store.transaction() as conn:
            if conn.execute("SELECT 1 FROM products WHERE sku = ?",
                            (sku,)).fetchone():
                raise ConflictError(f"sku {sku!r} already exists")
            cur = conn.execute(
                "INSERT INTO products(sku, name, category, price_cents, "
                "stock, created_at) VALUES (?,?,?,?,?,?)",
                (sku, name, category, price_cents, stock,
                 self.now().isoformat()))
            return _row(conn, "products", cur.lastrowid)

    def list_products(self, low_stock=None):
        with self.store.read() as conn:
            out = [dict(r) for r in conn.execute(
                "SELECT * FROM products ORDER BY name")]
        if low_stock is not None:
            require_int(low_stock, "low_stock", minimum=0)
            out = [p for p in out if p["stock"] <= low_stock]
        return out

    def get_product(self, product_id):
        with self.store.read() as conn:
            return _row(conn, "products", product_id)

    def update_product(self, product_id, **fields):
        allowed = {"sku", "name", "category", "price_cents", "stock",
                   "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update fields: {sorted(unknown)}")
        if not fields:
            raise ValidationError("no fields to update")
        if "sku" in fields:
            fields["sku"] = require_str(fields["sku"], "sku",
                                        max_len=64)
        if "name" in fields:
            fields["name"] = require_str(fields["name"], "name")
        if "category" in fields and fields["category"] not in \
                PRODUCT_CATEGORIES:
            raise ValidationError(
                f"unknown category: {fields['category']!r}")
        if "price_cents" in fields:
            require_money(fields["price_cents"], "price_cents")
        if "stock" in fields:
            require_int(fields["stock"], "stock",
                        minimum=0, maximum=MAX_STOCK)
        if "active" in fields:
            require_bool(fields["active"], "active")
            fields["active"] = 1 if fields["active"] else 0
        with self.store.transaction() as conn:
            _row(conn, "products", product_id)
            if "sku" in fields and conn.execute(
                    "SELECT 1 FROM products WHERE sku = ? AND id != ?",
                    (fields["sku"], product_id)).fetchone():
                raise ConflictError(
                    f"sku {fields['sku']!r} already exists")
            assignments = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(
                f"UPDATE products SET {assignments} WHERE id = ?",
                (*fields.values(), product_id))
            return _row(conn, "products", product_id)

    def deactivate_product(self, product_id):
        return self.update_product(product_id, active=False)

    def restock(self, product_id, qty):
        require_int(qty, "qty", minimum=1, maximum=MAX_QTY)
        with self.store.transaction() as conn:
            _row(conn, "products", product_id)
            conn.execute(
                "UPDATE products SET stock = stock + ? WHERE id = ?",
                (qty, product_id))
            return _row(conn, "products", product_id)

    def sell_product(self, product_id, qty=1, student_id=None):
        require_int(qty, "qty", minimum=1, maximum=MAX_QTY)
        with self.store.transaction() as conn:
            product = _row(conn, "products", product_id)
            if not product["active"]:
                raise ConflictError("product is not active")
            if product["stock"] < qty:
                raise ConflictError(
                    f"insufficient stock ({product['stock']} left)")
            if student_id is not None:
                _row(conn, "students", student_id)
            conn.execute(
                "UPDATE products SET stock = stock - ? WHERE id = ?",
                (qty, product_id))
            invoice_id = self._create_invoice(
                conn, student_id,
                [(product["name"], qty, product["price_cents"])])
            cur = conn.execute(
                "INSERT INTO sales(invoice_id, product_id, "
                "student_id, qty, status, created_at) "
                "VALUES (?,?,?,?, 'sold', ?)",
                (invoice_id, product_id, student_id, qty,
                 self.now().isoformat()))
            return {"product": _row(conn, "products", product_id),
                    "invoice": self._invoice_dict(conn, invoice_id),
                    "sale_id": cur.lastrowid}

    # -- equipment loans --------------------------------------------
    def add_equipment(self, name, category="gear", deposit_cents=0):
        name = require_str(name, "name")
        require_money(deposit_cents, "deposit_cents")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO equipment(name, category, deposit_cents, "
                "created_at) VALUES (?,?,?,?)",
                (name, require_str(category, "category"),
                 deposit_cents, self.now().isoformat()))
            return _row(conn, "equipment", cur.lastrowid)

    def list_equipment(self, status=None):
        with self.store.read() as conn:
            out = [dict(r) for r in conn.execute(
                "SELECT * FROM equipment ORDER BY name, id")]
        if status:
            out = [e for e in out if e["status"] == status]
        return out

    def get_equipment(self, equipment_id):
        with self.store.read() as conn:
            return _row(conn, "equipment", equipment_id)

    def update_equipment(self, equipment_id, **fields):
        allowed = {"name", "category", "deposit_cents", "status"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update fields: {sorted(unknown)}")
        if not fields:
            raise ValidationError("no fields to update")
        if "name" in fields:
            fields["name"] = require_str(fields["name"], "name")
        if "category" in fields:
            fields["category"] = require_str(fields["category"],
                                             "category")
        if "deposit_cents" in fields:
            require_money(fields["deposit_cents"], "deposit_cents")
        if "status" in fields and fields["status"] not in \
                EQUIPMENT_STATUSES:
            raise ValidationError(
                f"unknown equipment status: {fields['status']!r}")
        with self.store.transaction() as conn:
            current = _row(conn, "equipment", equipment_id)
            if current["status"] == "on_loan" and \
                    fields.get("status") not in (None, "on_loan"):
                raise ConflictError(
                    "equipment is on loan; return it before changing "
                    "its status")
            assignments = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(
                f"UPDATE equipment SET {assignments} WHERE id = ?",
                (*fields.values(), equipment_id))
            return _row(conn, "equipment", equipment_id)

    def deactivate_equipment(self, equipment_id):
        return self.update_equipment(equipment_id, status="retired")

    def loan_equipment(self, equipment_id, student_id, due_on="",
                       loaned_on=""):
        loaned = parse_date(loaned_on, "loaned_on") if loaned_on \
            else self.today()
        due = parse_date(due_on, "due_on") if due_on else None
        if due and due < loaned:
            raise ValidationError("due_on is before loaned_on")
        with self.store.transaction() as conn:
            equip = _row(conn, "equipment", equipment_id)
            if equip["status"] != "available":
                raise ConflictError(
                    f"equipment is {equip['status']}, not available")
            student = _row(conn, "students", student_id)
            if student["status"] != "active":
                raise ConflictError("student is not active")
            cur = conn.execute(
                "INSERT INTO equipment_loans(equipment_id, student_id, "
                "loaned_on, due_on, deposit_cents, status, created_at) "
                "VALUES (?,?,?,?,?, 'on_loan', ?)",
                (equipment_id, student_id, loaned.isoformat(),
                 due.isoformat() if due else "",
                 equip["deposit_cents"], self.now().isoformat()))
            conn.execute(
                "UPDATE equipment SET status = 'on_loan' WHERE id = ?",
                (equipment_id,))
            return _row(conn, "equipment_loans", cur.lastrowid)

    def return_equipment(self, loan_id, returned_on="",
                         deposit_returned_cents=None,
                         condition_notes="", damage_cents=None):
        """Return a loan. The deposit is cash held outside invoicing:
        a withheld part is deducted from that deposit and is NOT
        invoiced again (that would charge the student twice). Only
        damage above the deposit is invoiced, via damage_cents."""
        returned = parse_date(returned_on, "returned_on") \
            if returned_on else self.today()
        with self.store.transaction() as conn:
            loan = _row(conn, "equipment_loans", loan_id)
            if loan["status"] != "on_loan":
                raise ConflictError("loan is not open")
            if returned < parse_date(loan["loaned_on"]):
                raise ValidationError("returned_on is before loaned_on")
            if damage_cents is not None:
                require_money(damage_cents, "damage_cents")
                refund = max(0, loan["deposit_cents"] - damage_cents)
                if deposit_returned_cents is not None and \
                        deposit_returned_cents != refund:
                    raise ValidationError(
                        "deposit_returned_cents disagrees with "
                        "damage_cents")
            else:
                refund = loan["deposit_cents"] \
                    if deposit_returned_cents is None \
                    else deposit_returned_cents
            require_money(refund, "deposit_returned_cents")
            if refund > loan["deposit_cents"]:
                raise ConflictError(
                    "deposit returned exceeds deposit held")
            withheld = loan["deposit_cents"] - refund
            invoice_id = None
            if damage_cents is not None and \
                    damage_cents > loan["deposit_cents"]:
                invoice_id = self._create_invoice(
                    conn, loan["student_id"],
                    [("Equipment damage above deposit", 1,
                      damage_cents - loan["deposit_cents"])])
            conn.execute(
                "UPDATE equipment_loans SET status = 'returned', "
                "returned_on = ?, deposit_returned_cents = ?, "
                "condition_notes = ? WHERE id = ?",
                (returned.isoformat(), refund,
                 require_str(condition_notes, "condition_notes",
                             allow_empty=True), loan_id))
            conn.execute(
                "UPDATE equipment SET status = 'available' WHERE id = ?",
                (loan["equipment_id"],))
            result = _row(conn, "equipment_loans", loan_id)
            result["withheld_cents"] = withheld
            result["withheld_invoice_id"] = invoice_id
            return result

    def list_loans(self, student_id=None, status=None):
        with self.store.read() as conn:
            out = [dict(r) for r in conn.execute(
                "SELECT * FROM equipment_loans ORDER BY id")]
        if student_id is not None:
            out = [x for x in out if x["student_id"] == student_id]
        if status:
            out = [x for x in out if x["status"] == status]
        return out

    # -- payroll ----------------------------------------------------
    def instructor_payroll(self, instructor_id, start_date, end_date,
                           as_of=None):
        """Per-class fee + revenue share for sessions taught in the
        window. Only sessions that have started by *as_of* (default
        now) count -- payroll never pays for future, untaught
        sessions. Revenue base: price_cents x confirmed/checked-in
        bookings whose invoice is not void/refunded (credit bookings
        count at session price as attributed revenue). Cancelled
        sessions never pay."""
        start = parse_date(start_date, "start_date")
        end = parse_date(end_date, "end_date")
        if end < start:
            raise ValidationError("end_date is before start_date")
        cutoff = parse_datetime(as_of, "as_of") if as_of \
            else self.now()
        with self.store.read() as conn:
            instructor = _decode_instructor(
                conn, _row(conn, "instructors", instructor_id))
            sessions = [dict(r) for r in conn.execute(
                "SELECT * FROM sessions WHERE instructor_id = ? "
                "AND status = 'scheduled' ORDER BY starts_at",
                (instructor_id,))]
            total_fee = total_revenue = total_share = 0
            lines = []
            for sess in sessions:
                starts = parse_datetime(sess["starts_at"])
                day = starts.date()
                if not (start <= day <= end) or starts > cutoff:
                    continue
                booked = conn.execute(
                    "SELECT COUNT(*) FROM bookings b LEFT JOIN "
                    "invoices i ON i.id = b.invoice_id WHERE "
                    "b.session_id = ? AND b.status IN "
                    "('confirmed', 'checked_in') AND "
                    "(i.id IS NULL OR i.status NOT IN "
                    "('void', 'refunded'))",
                    (sess["id"],)).fetchone()[0]
                revenue = sess["price_cents"] * booked
                share = (revenue * instructor["revenue_share_bps"]
                         + 5000) // 10000
                fee = instructor["per_class_fee_cents"]
                total_fee += fee
                total_revenue += revenue
                total_share += share
                lines.append({"session_id": sess["id"],
                              "title": sess["title"],
                              "starts_at": sess["starts_at"],
                              "booked": booked,
                              "revenue_cents": revenue,
                              "fee_cents": fee, "share_cents": share})
            return {"instructor_id": instructor_id,
                    "instructor_name": instructor["name"],
                    "start_date": start.isoformat(),
                    "end_date": end.isoformat(),
                    "as_of": cutoff.isoformat(),
                    "projected": False,
                    "sessions_taught": len(lines),
                    "fees_cents": total_fee,
                    "attributed_revenue_cents": total_revenue,
                    "revenue_share_cents": total_share,
                    "total_pay_cents": total_fee + total_share,
                    "lines": lines}
