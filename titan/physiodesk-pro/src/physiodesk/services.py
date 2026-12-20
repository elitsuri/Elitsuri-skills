"""Service layer for PhysioDesk Pro: all clinic business rules.

Every public method validates its inputs, raises
:class:`~physiodesk.errors.ValidationError` for bad input,
:class:`~physiodesk.errors.NotFoundError` for missing records and
:class:`~physiodesk.errors.ConflictError` for state conflicts, and
writes atomically. Money is integer agorot, gross (VAT included).

Multi-process safety: pure input validation may happen before the
write transaction, but every state or balance check that a write
depends on is (re-)done inside ``Store.transaction()`` (which holds
SQLite's ``BEGIN IMMEDIATE`` write lock), and key transitions use
conditional ``UPDATE ... WHERE <expected state>`` with a rowcount
check. Two processes completing/paying/refunding/cancelling/voiding
or booking at the same moment therefore cannot double-charge,
double-consume a plan/package session, overpay, over-refund or
double-book: the loser re-reads the winner's committed state and
gets a :class:`ConflictError`.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta

from .domain import (
    add_minutes,
    format_datetime,
    parse_date,
    parse_datetime,
    progress_percent,
    today_iso,
    validate_agorot,
    validate_int,
    validate_name,
    validate_optional_text,
    validate_pain,
    validate_percent,
    validate_phone,
    validate_rom,
    validate_working_hours,
    vat_split,
    within_working_hours,
)
from .errors import ConflictError, NotFoundError, ValidationError

APPOINTMENT_STATUSES = (
    "booked", "checked_in", "completed", "no_show", "late_cancel", "cancelled",
)
# Statuses that occupy the therapist/room/patient slot.
OCCUPYING_STATUSES = ("booked", "checked_in", "completed")
PLAN_STATUSES = ("active", "completed", "cancelled")
# A completed plan is terminal: it cannot be reactivated (or cancelled
# after the fact). A cancelled plan may be reactivated, but never
# jumped straight to completed.
PLAN_TRANSITIONS = {
    "active": ("completed", "cancelled"),
    "completed": (),
    "cancelled": ("active",),
}
CLAIM_STATUSES = ("draft", "submitted", "approved", "rejected", "paid")
CLAIM_TRANSITIONS = {
    "draft": ("submitted",),
    "submitted": ("approved", "rejected"),
    "approved": ("paid",),
    "rejected": ("submitted", "draft"),
    "paid": (),
}
WAITLIST_STATUSES = ("waiting", "offered", "booked", "cancelled")
PAYMENT_METHODS = ("cash", "card", "transfer", "check", "bit", "other")

# Late-cancel / no-show policy defaults: cancelling less than 24 hours
# before the start counts as a late cancel; the fee is 50% of the
# treatment price unless an explicit fee is given.
DEFAULT_LATE_CANCEL_HOURS = 24
DEFAULT_LATE_FEE_BP = 5000


class PhysioService:
    """Business operations over a :class:`~physiodesk.store.Store`."""

    def __init__(self, store):
        self.store = store

    # -- helpers -----------------------------------------------------

    @property
    def _conn(self):
        return self.store.conn

    @staticmethod
    def _row(row):
        return dict(row) if row is not None else None

    @staticmethod
    def _rows(rows):
        return [dict(row) for row in rows]

    @staticmethod
    def _validate_id(value, field):
        return validate_int(value, field, minimum=1, maximum=10**9)

    def _fetch(self, table, record_id, label):
        record_id = self._validate_id(record_id, f"{label}_id")
        row = self._conn.execute(
            f"SELECT * FROM {table} WHERE id = ?", (record_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"{label} {record_id} does not exist.")
        return dict(row)

    @staticmethod
    def _optional_date(value, field):
        if value is None or value == "":
            return None
        return parse_date(value).isoformat()

    @staticmethod
    def _require_updated(cursor, message):
        """Rowcount guard for conditional UPDATEs (race losers)."""
        if cursor.rowcount != 1:
            raise ConflictError(message)

    @staticmethod
    def _assert_appointment_due(appointment, action):
        """Block completing/no-showing a future-day appointment.

        Same-day early completion/no-show is allowed (the patient was
        seen, or failed to arrive, earlier than the booked slot), but
        an appointment starting after today cannot have happened yet.
        """
        start_date = parse_datetime(appointment["start_at"]).date()
        if start_date > date.today():
            raise ConflictError(
                f"Cannot {action} appointment {appointment['id']}: it "
                f"starts on {start_date.isoformat()}, which is after "
                "today. Complete or mark no-show on or after the "
                "appointment day.")

    # -- patients ----------------------------------------------------

    def add_patient(self, name, phone="", birth_year=None,
                    referring_doctor="", insurer="",
                    contraindications="", notes="") -> int:
        name = validate_name(name)
        phone = validate_phone(phone)
        if birth_year is not None:
            birth_year = validate_int(birth_year, "birth_year",
                                      minimum=1900, maximum=date.today().year)
        values = (
            name, phone, birth_year,
            validate_optional_text(referring_doctor, "referring_doctor",
                                   max_length=200),
            validate_optional_text(insurer, "insurer", max_length=200),
            validate_optional_text(contraindications, "contraindications"),
            validate_optional_text(notes, "notes"),
        )
        with self.store.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO patients (name, phone, birth_year,"
                " referring_doctor, insurer, contraindications, notes)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)", values)
            return cursor.lastrowid

    def get_patient(self, patient_id) -> dict:
        return self._fetch("patients", patient_id, "patient")

    def list_patients(self, active_only=False, search="") -> list:
        if search is None:
            search = ""
        if not isinstance(search, str) or len(search) > 200:
            raise ValidationError("search must be a string of at most "
                                  "200 characters.")
        sql = "SELECT * FROM patients WHERE 1 = 1"
        params = []
        if active_only:
            sql += " AND active = 1"
        if search:
            # Escape LIKE wildcards so % and _ in a name/phone are
            # searched literally, not as pattern metacharacters.
            escaped = (search.replace("\\", "\\\\")
                       .replace("%", "\\%").replace("_", "\\_"))
            sql += (" AND (name LIKE ? ESCAPE '\\'"
                    " OR phone LIKE ? ESCAPE '\\')")
            params += [f"%{escaped}%", f"%{escaped}%"]
        sql += " ORDER BY name, id"
        return self._rows(self._conn.execute(sql, params).fetchall())

    def set_patient_active(self, patient_id, active: bool) -> bool:
        patient_id = self._validate_id(patient_id, "patient_id")
        with self.store.transaction() as conn:
            self.get_patient(patient_id)
            cursor = conn.execute(
                "UPDATE patients SET active = ? WHERE id = ?",
                (1 if active else 0, patient_id))
            self._require_updated(cursor, "Patient changed concurrently.")
        return True

    # -- therapists, rooms, treatment types --------------------------

    def add_therapist(self, name, license_no="", specialties="",
                      working_hours=None) -> int:
        name = validate_name(name)
        hours = validate_working_hours(working_hours)
        with self.store.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO therapists (name, license_no, specialties,"
                " working_hours) VALUES (?, ?, ?, ?)",
                (name,
                 validate_optional_text(license_no, "license_no", max_length=64),
                 validate_optional_text(specialties, "specialties",
                                        max_length=500),
                 json.dumps(hours, sort_keys=True)))
            return cursor.lastrowid

    def get_therapist(self, therapist_id) -> dict:
        therapist = self._fetch("therapists", therapist_id, "therapist")
        therapist["working_hours"] = validate_working_hours(
            therapist["working_hours"] or "{}")
        return therapist

    def list_therapists(self, active_only=False) -> list:
        sql = "SELECT * FROM therapists"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY name, id"
        result = self._rows(self._conn.execute(sql).fetchall())
        for therapist in result:
            therapist["working_hours"] = validate_working_hours(
                therapist["working_hours"] or "{}")
        return result

    def add_room(self, name, equipment="") -> int:
        name = validate_name(name)
        with self.store.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO rooms (name, equipment) VALUES (?, ?)",
                (name, validate_optional_text(equipment, "equipment",
                                              max_length=500)))
            return cursor.lastrowid

    def list_rooms(self, active_only=False) -> list:
        sql = "SELECT * FROM rooms"
        if active_only:
            sql += " WHERE active = 1"
        return self._rows(self._conn.execute(sql + " ORDER BY name, id").fetchall())

    def add_treatment_type(self, name, duration_min, price_agorot,
                           requires_room=True, equipment="") -> int:
        name = validate_name(name)
        duration_min = validate_int(duration_min, "duration_min",
                                    minimum=5, maximum=480)
        price_agorot = validate_agorot(price_agorot, "price_agorot")
        with self.store.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO treatment_types (name, duration_min,"
                " price_agorot, requires_room, equipment)"
                " VALUES (?, ?, ?, ?, ?)",
                (name, duration_min, price_agorot,
                 1 if requires_room else 0,
                 validate_optional_text(equipment, "equipment", max_length=500)))
            return cursor.lastrowid

    def get_treatment_type(self, treatment_type_id) -> dict:
        return self._fetch("treatment_types", treatment_type_id, "treatment_type")

    def list_treatment_types(self, active_only=False) -> list:
        sql = "SELECT * FROM treatment_types"
        if active_only:
            sql += " WHERE active = 1"
        return self._rows(self._conn.execute(sql + " ORDER BY name, id").fetchall())

    # -- treatment plans ---------------------------------------------

    def add_plan(self, patient_id, diagnosis, prescribed_sessions,
                 therapist_id=None, goals="", intake_pain=None,
                 goal_pain=None, intake_rom_deg=None, goal_rom_deg=None,
                 started_on=None, expires_on=None) -> int:
        patient_id = self._validate_id(patient_id, "patient_id")
        if therapist_id is not None:
            therapist_id = self._validate_id(therapist_id, "therapist_id")
        diagnosis = validate_name(diagnosis, "diagnosis", max_length=500)
        prescribed_sessions = validate_int(
            prescribed_sessions, "prescribed_sessions", minimum=1, maximum=1000)
        started = self._optional_date(started_on, "started_on") or today_iso()
        expires = self._optional_date(expires_on, "expires_on")
        if expires and expires < started:
            raise ValidationError("expires_on must not be before started_on.")
        values = (
            patient_id, therapist_id, diagnosis,
            validate_optional_text(goals, "goals"),
            prescribed_sessions,
            validate_pain(intake_pain, "intake_pain"),
            validate_pain(goal_pain, "goal_pain"),
            validate_pain(intake_pain, "intake_pain"),
            validate_rom(intake_rom_deg, "intake_rom_deg"),
            validate_rom(goal_rom_deg, "goal_rom_deg"),
            validate_rom(intake_rom_deg, "intake_rom_deg"),
            started, expires)
        with self.store.transaction() as conn:
            patient = self.get_patient(patient_id)
            if not patient["active"]:
                raise ConflictError(
                    "Cannot open a plan for an inactive patient.")
            if therapist_id is not None:
                self._fetch("therapists", therapist_id, "therapist")
            cursor = conn.execute(
                "INSERT INTO plans (patient_id, therapist_id, diagnosis,"
                " goals, prescribed_sessions, intake_pain, goal_pain,"
                " latest_pain, intake_rom_deg, goal_rom_deg, latest_rom_deg,"
                " started_on, expires_on)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", values)
            return cursor.lastrowid

    @staticmethod
    def _decorate_plan(plan: dict) -> dict:
        plan = dict(plan)
        plan["remaining_sessions"] = max(
            0, plan["prescribed_sessions"] - plan["used_sessions"])
        plan["progress_pct"] = progress_percent(
            plan["intake_pain"], plan["goal_pain"], plan["latest_pain"],
            plan["intake_rom_deg"], plan["goal_rom_deg"],
            plan["latest_rom_deg"])
        plan["pain_improvement"] = (
            None if plan["intake_pain"] is None or plan["latest_pain"] is None
            else plan["intake_pain"] - plan["latest_pain"])
        return plan

    def get_plan(self, plan_id) -> dict:
        return self._decorate_plan(self._fetch("plans", plan_id, "plan"))

    def list_plans(self, patient_id=None, status=None) -> list:
        sql = "SELECT * FROM plans WHERE 1 = 1"
        params = []
        if patient_id is not None:
            self.get_patient(patient_id)
            sql += " AND patient_id = ?"
            params.append(patient_id)
        if status is not None:
            if status not in PLAN_STATUSES:
                raise ValidationError(f"status must be one of {PLAN_STATUSES}.")
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY id"
        return [self._decorate_plan(row)
                for row in self._rows(self._conn.execute(sql, params).fetchall())]

    def set_plan_status(self, plan_id, status) -> bool:
        plan_id = self._validate_id(plan_id, "plan_id")
        if status not in PLAN_STATUSES:
            raise ValidationError(f"status must be one of {PLAN_STATUSES}.")
        with self.store.transaction() as conn:
            plan = self._fetch("plans", plan_id, "plan")
            if plan["status"] == status:
                raise ConflictError(f"Plan is already {status}.")
            if status not in PLAN_TRANSITIONS[plan["status"]]:
                raise ConflictError(
                    f"A {plan['status']} plan cannot become {status}."
                    + (" Completed plans cannot be reactivated."
                       if plan["status"] == "completed" else ""))
            cursor = conn.execute(
                "UPDATE plans SET status = ? WHERE id = ? AND status = ?",
                (status, plan_id, plan["status"]))
            self._require_updated(cursor, "Plan changed concurrently.")
        return True

    def record_outcome(self, plan_id, pain=None, rom_deg=None) -> dict:
        """Record the latest pain score / ROM on a plan; returns the plan."""
        plan_id = self._validate_id(plan_id, "plan_id")
        pain = validate_pain(pain)
        rom_deg = validate_rom(rom_deg)
        if pain is None and rom_deg is None:
            raise ValidationError("Provide pain and/or rom_deg.")
        with self.store.transaction() as conn:
            self._fetch("plans", plan_id, "plan")
            if pain is not None:
                conn.execute("UPDATE plans SET latest_pain = ? WHERE id = ?",
                             (pain, plan_id))
            if rom_deg is not None:
                conn.execute(
                    "UPDATE plans SET latest_rom_deg = ? WHERE id = ?",
                    (rom_deg, plan_id))
        return self.get_plan(plan_id)

    # -- packages ------------------------------------------------------

    def buy_package(self, patient_id, name, total_sessions, price_agorot,
                    treatment_type_id=None, expires_on=None,
                    purchased_on=None, due_on=None) -> dict:
        """Sell a prepaid package; creates its charge. Returns both ids."""
        patient_id = self._validate_id(patient_id, "patient_id")
        if treatment_type_id is not None:
            treatment_type_id = self._validate_id(
                treatment_type_id, "treatment_type_id")
        name = validate_name(name)
        total_sessions = validate_int(total_sessions, "total_sessions",
                                      minimum=1, maximum=1000)
        price_agorot = validate_agorot(price_agorot, "price_agorot",
                                       allow_zero=False)
        purchased = self._optional_date(purchased_on, "purchased_on") or today_iso()
        expires = self._optional_date(expires_on, "expires_on")
        if expires and expires < purchased:
            raise ValidationError("expires_on must not be before purchased_on.")
        # Validate due_on before taking the write lock.
        self._optional_date(due_on, "due_on")
        with self.store.transaction() as conn:
            self.get_patient(patient_id)
            if treatment_type_id is not None:
                self.get_treatment_type(treatment_type_id)
            cursor = conn.execute(
                "INSERT INTO packages (patient_id, name, treatment_type_id,"
                " total_sessions, price_agorot, purchased_on, expires_on)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (patient_id, name, treatment_type_id, total_sessions,
                 price_agorot, purchased, expires))
            package_id = cursor.lastrowid
            charge_id = self._insert_charge(
                conn, patient_id, f"Package: {name}", price_agorot,
                package_id=package_id, due_on=due_on)
        return {"package_id": package_id, "charge_id": charge_id}

    @staticmethod
    def _decorate_package(package: dict, on_date=None) -> dict:
        package = dict(package)
        package["remaining_sessions"] = max(
            0, package["total_sessions"] - package["used_sessions"])
        day = parse_date(on_date) if on_date else date.today()
        package["expired"] = bool(
            package["expires_on"]
            and parse_date(package["expires_on"]) < day)
        return package

    def get_package(self, package_id) -> dict:
        return self._decorate_package(self._fetch("packages", package_id, "package"))

    def list_packages(self, patient_id=None) -> list:
        sql = "SELECT * FROM packages WHERE 1 = 1"
        params = []
        if patient_id is not None:
            self.get_patient(patient_id)
            sql += " AND patient_id = ?"
            params.append(patient_id)
        sql += " ORDER BY id"
        return [self._decorate_package(row)
                for row in self._rows(self._conn.execute(sql, params).fetchall())]

    def _consume_package(self, conn, package_id, patient_id,
                         treatment_type_id, on_date):
        package = self._fetch("packages", package_id, "package")
        if package["patient_id"] != patient_id:
            raise ConflictError("Package belongs to a different patient.")
        if not package["active"]:
            raise ConflictError("Package is inactive.")
        if package["treatment_type_id"] is not None \
                and package["treatment_type_id"] != treatment_type_id:
            raise ConflictError(
                "Package is restricted to a different treatment type.")
        if package["expires_on"] and parse_date(package["expires_on"]) < on_date:
            raise ConflictError(
                f"Package expired on {package['expires_on']}.")
        if package["used_sessions"] >= package["total_sessions"]:
            raise ConflictError("Package has no sessions remaining.")
        cursor = conn.execute(
            "UPDATE packages SET used_sessions = used_sessions + 1"
            " WHERE id = ? AND active = 1"
            " AND used_sessions < total_sessions", (package_id,))
        self._require_updated(
            cursor, "Package has no sessions remaining.")

    # -- appointments --------------------------------------------------

    def _check_conflicts(self, patient_id, therapist_id, room_id,
                         start, end, exclude_id=None):
        placeholders = ",".join("?" * len(OCCUPYING_STATUSES))
        conditions = ["patient_id = ?", "therapist_id = ?"]
        params = [patient_id, therapist_id]
        labels = ["patient", "therapist"]
        if room_id is not None:
            conditions.append("room_id = ?")
            params.append(room_id)
            labels.append("room")
        sql = (
            f"SELECT * FROM appointments WHERE status IN ({placeholders})"
            f" AND ({' OR '.join(conditions)})"
            " AND start_at < ? AND ? < end_at")
        query_params = list(OCCUPYING_STATUSES) + params + [
            format_datetime(end), format_datetime(start)]
        if exclude_id is not None:
            sql += " AND id != ?"
            query_params.append(exclude_id)
        for row in self._conn.execute(sql, query_params).fetchall():
            clash = dict(row)
            for label, condition_value in zip(labels, params):
                column = {"patient": "patient_id", "therapist": "therapist_id",
                          "room": "room_id"}[label]
                if clash[column] == condition_value:
                    raise ConflictError(
                        f"The {label} already has an appointment "
                        f"{clash['start_at']} to {clash['end_at']} "
                        f"(appointment {clash['id']}).")

    def book_appointment(self, patient_id, therapist_id, treatment_type_id,
                         start_at, room_id=None, plan_id=None, notes="",
                         enforce_working_hours=True) -> int:
        patient_id = self._validate_id(patient_id, "patient_id")
        therapist_id = self._validate_id(therapist_id, "therapist_id")
        treatment_type_id = self._validate_id(
            treatment_type_id, "treatment_type_id")
        if room_id is not None:
            room_id = self._validate_id(room_id, "room_id")
        if plan_id is not None:
            plan_id = self._validate_id(plan_id, "plan_id")
        start = parse_datetime(start_at)
        notes = validate_optional_text(notes, "notes")
        with self.store.transaction() as conn:
            return self._book_in_transaction(
                conn, patient_id, therapist_id, treatment_type_id, start,
                room_id=room_id, plan_id=plan_id, notes=notes,
                enforce_working_hours=enforce_working_hours)

    def _book_in_transaction(self, conn, patient_id, therapist_id,
                             treatment_type_id, start, room_id=None,
                             plan_id=None, notes="",
                             enforce_working_hours=True) -> int:
        """Book inside an open write transaction (all checks inside)."""
        patient = self.get_patient(patient_id)
        if not patient["active"]:
            raise ConflictError("Cannot book for an inactive patient.")
        therapist = self.get_therapist(therapist_id)
        if not therapist["active"]:
            raise ConflictError("Therapist is inactive.")
        treatment = self.get_treatment_type(treatment_type_id)
        if not treatment["active"]:
            raise ConflictError("Treatment type is inactive.")
        if treatment["requires_room"] and room_id is None:
            raise ValidationError(
                f"Treatment '{treatment['name']}' requires a room.")
        if room_id is not None:
            room = self._fetch("rooms", room_id, "room")
            if not room["active"]:
                raise ConflictError("Room is inactive.")
        if plan_id is not None:
            plan = self._fetch("plans", plan_id, "plan")
            if plan["patient_id"] != patient_id:
                raise ConflictError("Plan belongs to a different patient.")
            if plan["status"] != "active":
                raise ConflictError(f"Plan is {plan['status']}, not active.")
            if plan["used_sessions"] >= plan["prescribed_sessions"]:
                raise ConflictError(
                    "Plan has no prescribed sessions remaining.")
        # duration_min is bounded on creation/import; add_minutes
        # still guards against an out-of-range stored value.
        duration = validate_int(treatment["duration_min"], "duration_min",
                                minimum=1, maximum=480)
        end = add_minutes(start, duration)
        if enforce_working_hours and not within_working_hours(
                therapist["working_hours"], start, end):
            raise ConflictError(
                "Appointment falls outside the therapist's working hours.")
        self._check_conflicts(patient_id, therapist_id, room_id, start, end)
        cursor = conn.execute(
            "INSERT INTO appointments (patient_id, therapist_id,"
            " treatment_type_id, room_id, plan_id, start_at, end_at,"
            " duration_min, price_agorot, notes)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (patient_id, therapist_id, treatment_type_id, room_id,
             plan_id, format_datetime(start), format_datetime(end),
             duration, treatment["price_agorot"], notes))
        return cursor.lastrowid

    def get_appointment(self, appointment_id) -> dict:
        return self._fetch("appointments", appointment_id, "appointment")

    def list_appointments(self, date_from=None, date_to=None, status=None,
                          patient_id=None, therapist_id=None) -> list:
        sql = ("SELECT a.*, p.name AS patient_name, t.name AS therapist_name,"
               " tt.name AS treatment_name, r.name AS room_name"
               " FROM appointments a"
               " JOIN patients p ON p.id = a.patient_id"
               " JOIN therapists t ON t.id = a.therapist_id"
               " JOIN treatment_types tt ON tt.id = a.treatment_type_id"
               " LEFT JOIN rooms r ON r.id = a.room_id WHERE 1 = 1")
        params = []
        if date_from is not None:
            sql += " AND a.start_at >= ?"
            params.append(format_datetime(parse_datetime(date_from)))
        if date_to is not None:
            sql += " AND a.start_at < ?"
            params.append(format_datetime(parse_datetime(date_to)))
        if status is not None:
            if status not in APPOINTMENT_STATUSES:
                raise ValidationError(
                    f"status must be one of {APPOINTMENT_STATUSES}.")
            sql += " AND a.status = ?"
            params.append(status)
        if patient_id is not None:
            sql += " AND a.patient_id = ?"
            params.append(self._validate_id(patient_id, "patient_id"))
        if therapist_id is not None:
            sql += " AND a.therapist_id = ?"
            params.append(self._validate_id(therapist_id, "therapist_id"))
        sql += " ORDER BY a.start_at, a.id"
        return self._rows(self._conn.execute(sql, params).fetchall())

    def reschedule_appointment(self, appointment_id, new_start,
                               enforce_working_hours=True) -> bool:
        appointment_id = self._validate_id(appointment_id, "appointment_id")
        start = parse_datetime(new_start)
        with self.store.transaction() as conn:
            appointment = self.get_appointment(appointment_id)
            if appointment["status"] not in ("booked", "checked_in"):
                raise ConflictError(
                    f"Cannot reschedule a {appointment['status']} appointment.")
            therapist = self.get_therapist(appointment["therapist_id"])
            duration = validate_int(appointment["duration_min"],
                                    "duration_min", minimum=1, maximum=480)
            end = add_minutes(start, duration)
            if enforce_working_hours and not within_working_hours(
                    therapist["working_hours"], start, end):
                raise ConflictError(
                    "New time falls outside the therapist's working hours.")
            self._check_conflicts(
                appointment["patient_id"], appointment["therapist_id"],
                appointment["room_id"], start, end, exclude_id=appointment_id)
            cursor = conn.execute(
                "UPDATE appointments SET start_at = ?, end_at = ?"
                " WHERE id = ? AND status IN ('booked', 'checked_in')",
                (format_datetime(start), format_datetime(end), appointment_id))
            self._require_updated(
                cursor, "Appointment changed concurrently.")
        return True

    def check_in(self, appointment_id) -> bool:
        appointment_id = self._validate_id(appointment_id, "appointment_id")
        with self.store.transaction() as conn:
            appointment = self.get_appointment(appointment_id)
            if appointment["status"] != "booked":
                raise ConflictError(
                    f"Cannot check in a {appointment['status']} appointment.")
            cursor = conn.execute(
                "UPDATE appointments SET status = 'checked_in'"
                " WHERE id = ? AND status = 'booked'",
                (appointment_id,))
            self._require_updated(
                cursor, "Appointment changed concurrently.")
        return True

    def _fee_for(self, appointment, fee_agorot):
        if fee_agorot is not None:
            return validate_agorot(fee_agorot, "fee_agorot")
        return (appointment["price_agorot"] * DEFAULT_LATE_FEE_BP + 5000) // 10000

    def cancel_appointment(self, appointment_id, at=None, fee_agorot=None,
                           late_cancel_hours=DEFAULT_LATE_CANCEL_HOURS) -> dict:
        """Cancel; inside the late window it becomes a late cancel + fee.

        Returns status, fee charge id (or None) and any waitlist entry
        that matches the freed slot (marked 'offered').
        """
        appointment_id = self._validate_id(appointment_id, "appointment_id")
        late_cancel_hours = validate_int(
            late_cancel_hours, "late_cancel_hours", minimum=0, maximum=24 * 30)
        if fee_agorot is not None:
            fee_agorot = validate_agorot(fee_agorot, "fee_agorot")
        moment = parse_datetime(at) if at is not None else datetime.now()
        with self.store.transaction() as conn:
            appointment = self.get_appointment(appointment_id)
            if appointment["status"] not in ("booked", "checked_in"):
                raise ConflictError(
                    f"Cannot cancel a {appointment['status']} appointment.")
            start = parse_datetime(appointment["start_at"])
            is_late = start - moment < timedelta(hours=late_cancel_hours)
            status = "late_cancel" if is_late else "cancelled"
            fee = self._fee_for(appointment, fee_agorot) if is_late else 0
            cursor = conn.execute(
                "UPDATE appointments SET status = ? WHERE id = ?"
                " AND status IN ('booked', 'checked_in')",
                (status, appointment_id))
            self._require_updated(
                cursor, "Appointment changed concurrently.")
            charge_id = None
            if fee > 0:
                charge_id = self._insert_charge(
                    conn, appointment["patient_id"],
                    f"Late cancellation fee (appointment {appointment_id})",
                    fee, appointment_id=appointment_id)
            offer = self._offer_waitlist(conn, appointment)
        return {"appointment_id": appointment_id, "status": status,
                "fee_agorot": fee, "charge_id": charge_id,
                "waitlist_offer": offer}

    def mark_no_show(self, appointment_id, fee_agorot=None) -> dict:
        """Mark no-show (on/after the appointment day only) and charge fee."""
        appointment_id = self._validate_id(appointment_id, "appointment_id")
        if fee_agorot is not None:
            fee_agorot = validate_agorot(fee_agorot, "fee_agorot")
        with self.store.transaction() as conn:
            appointment = self.get_appointment(appointment_id)
            if appointment["status"] not in ("booked", "checked_in"):
                raise ConflictError(
                    f"Cannot mark a {appointment['status']} appointment "
                    "no-show.")
            self._assert_appointment_due(appointment, "mark no-show")
            fee = self._fee_for(appointment, fee_agorot)
            cursor = conn.execute(
                "UPDATE appointments SET status = 'no_show' WHERE id = ?"
                " AND status IN ('booked', 'checked_in')",
                (appointment_id,))
            self._require_updated(
                cursor, "Appointment changed concurrently.")
            charge_id = None
            if fee > 0:
                charge_id = self._insert_charge(
                    conn, appointment["patient_id"],
                    f"No-show fee (appointment {appointment_id})",
                    fee, appointment_id=appointment_id)
            offer = self._offer_waitlist(conn, appointment)
        return {"appointment_id": appointment_id, "status": "no_show",
                "fee_agorot": fee, "charge_id": charge_id,
                "waitlist_offer": offer}

    def complete_appointment(self, appointment_id, package_id=None,
                             create_charge=True, due_on=None) -> dict:
        """Complete a session: consume plan/package, charge if not prepaid.

        Only on or after the appointment day (same-day early is fine);
        a future-day appointment cannot be completed in advance.
        """
        appointment_id = self._validate_id(appointment_id, "appointment_id")
        if package_id is not None:
            package_id = self._validate_id(package_id, "package_id")
        self._optional_date(due_on, "due_on")
        with self.store.transaction() as conn:
            appointment = self.get_appointment(appointment_id)
            if appointment["status"] not in ("booked", "checked_in"):
                raise ConflictError(
                    f"Cannot complete a {appointment['status']} appointment.")
            self._assert_appointment_due(appointment, "complete")
            if package_id is None:
                # Respect a package already linked to the appointment
                # (e.g. by import) instead of charging again.
                package_id = appointment["package_id"]
            elif appointment["package_id"] is not None \
                    and appointment["package_id"] != package_id:
                raise ConflictError(
                    "Appointment is already linked to package "
                    f"{appointment['package_id']}.")
            session_date = parse_datetime(appointment["start_at"]).date()
            # Claim the appointment first with a conditional update:
            # a racing complete/cancel/no-show in another process
            # either already committed (state check above fails) or
            # waits on the write lock and then sees 'completed'.
            cursor = conn.execute(
                "UPDATE appointments SET status = 'completed',"
                " package_id = ? WHERE id = ?"
                " AND status IN ('booked', 'checked_in')",
                (package_id, appointment_id))
            self._require_updated(
                cursor, "Appointment changed concurrently.")
            if package_id is not None:
                self._consume_package(
                    conn, package_id, appointment["patient_id"],
                    appointment["treatment_type_id"], session_date)
            plan_completed = False
            if appointment["plan_id"] is not None:
                plan = self._fetch("plans", appointment["plan_id"], "plan")
                if plan["patient_id"] != appointment["patient_id"]:
                    raise ConflictError(
                        "Linked plan belongs to a different patient.")
                if plan["status"] != "active":
                    raise ConflictError(
                        f"Linked plan is {plan['status']}, not active.")
                if plan["used_sessions"] >= plan["prescribed_sessions"]:
                    raise ConflictError(
                        "Linked plan has no prescribed sessions "
                        "remaining; it cannot be completed beyond the "
                        "prescribed count.")
                plan_completed = (
                    plan["used_sessions"] + 1 >= plan["prescribed_sessions"])
                cursor = conn.execute(
                    "UPDATE plans SET used_sessions = used_sessions + 1,"
                    " status = CASE WHEN used_sessions + 1"
                    " >= prescribed_sessions THEN 'completed'"
                    " ELSE 'active' END"
                    " WHERE id = ? AND status = 'active'"
                    " AND used_sessions < prescribed_sessions",
                    (plan["id"],))
                self._require_updated(
                    cursor, "Linked plan changed concurrently.")
            charge_id = None
            if create_charge and package_id is None \
                    and appointment["price_agorot"] > 0:
                treatment = self.get_treatment_type(
                    appointment["treatment_type_id"])
                charge_id = self._insert_charge(
                    conn, appointment["patient_id"],
                    f"{treatment['name']} {appointment['start_at'][:10]}",
                    appointment["price_agorot"],
                    appointment_id=appointment_id, due_on=due_on)
        return {"appointment_id": appointment_id, "status": "completed",
                "charge_id": charge_id, "package_id": package_id,
                "plan_completed": plan_completed}

    # -- session notes (SOAP-lite) --------------------------------------

    def add_session_note(self, appointment_id, subjective="", objective="",
                         assessment="", plan="", pain_before=None,
                         pain_after=None, rom_deg=None,
                         exercises_prescribed="", adherence_pct=None) -> int:
        """Add a session note to a checked-in or completed appointment.

        Notes on booked (not yet seen), cancelled, late-cancelled or
        no-show appointments are rejected: there was no session to
        document.
        """
        appointment_id = self._validate_id(appointment_id, "appointment_id")
        pain_before = validate_pain(pain_before, "pain_before")
        pain_after = validate_pain(pain_after, "pain_after")
        rom_deg = validate_rom(rom_deg)
        adherence_pct = validate_percent(adherence_pct, "adherence_pct")
        values = (
            appointment_id,
            validate_optional_text(subjective, "subjective"),
            validate_optional_text(objective, "objective"),
            validate_optional_text(assessment, "assessment"),
            validate_optional_text(plan, "plan"),
            pain_before, pain_after, rom_deg,
            validate_optional_text(exercises_prescribed,
                                   "exercises_prescribed"),
            adherence_pct)
        with self.store.transaction() as conn:
            appointment = self.get_appointment(appointment_id)
            if appointment["status"] not in ("checked_in", "completed"):
                raise ConflictError(
                    "Session notes can only be added to a checked-in or "
                    f"completed appointment (this one is "
                    f"{appointment['status']}).")
            cursor = conn.execute(
                "INSERT INTO session_notes (appointment_id, subjective,"
                " objective, assessment, plan, pain_before, pain_after,"
                " rom_deg, exercises_prescribed, adherence_pct)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", values)
            note_id = cursor.lastrowid
            # Feed outcome measures back into the linked plan.
            if appointment["plan_id"] is not None:
                if pain_after is not None:
                    conn.execute(
                        "UPDATE plans SET latest_pain = ? WHERE id = ?",
                        (pain_after, appointment["plan_id"]))
                if rom_deg is not None:
                    conn.execute(
                        "UPDATE plans SET latest_rom_deg = ? WHERE id = ?",
                        (rom_deg, appointment["plan_id"]))
            return note_id

    def list_session_notes(self, appointment_id=None, patient_id=None) -> list:
        sql = ("SELECT n.* FROM session_notes n"
               " JOIN appointments a ON a.id = n.appointment_id WHERE 1 = 1")
        params = []
        if appointment_id is not None:
            sql += " AND n.appointment_id = ?"
            params.append(self._validate_id(appointment_id, "appointment_id"))
        if patient_id is not None:
            sql += " AND a.patient_id = ?"
            params.append(self._validate_id(patient_id, "patient_id"))
        sql += " ORDER BY n.id"
        return self._rows(self._conn.execute(sql, params).fetchall())

    # -- home exercise programs -----------------------------------------

    def add_exercise(self, name, description="", body_area="") -> int:
        name = validate_name(name)
        with self.store.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO exercises (name, description, body_area)"
                " VALUES (?, ?, ?)",
                (name, validate_optional_text(description, "description"),
                 validate_optional_text(body_area, "body_area", max_length=100)))
            return cursor.lastrowid

    def list_exercises(self) -> list:
        return self._rows(self._conn.execute(
            "SELECT * FROM exercises WHERE active = 1 ORDER BY name, id"
        ).fetchall())

    def assign_home_program(self, patient_id, name, items, plan_id=None) -> int:
        """Assign a home program. ``items``: list of dicts with
        exercise_id and optional sets/reps/frequency_per_week/notes."""
        patient_id = self._validate_id(patient_id, "patient_id")
        if plan_id is not None:
            plan_id = self._validate_id(plan_id, "plan_id")
        name = validate_name(name)
        if not isinstance(items, (list, tuple)) or not items \
                or len(items) > 200:
            raise ValidationError(
                "items must be a non-empty list of at most 200 entries.")
        prepared = []
        for item in items:
            if not isinstance(item, dict) or "exercise_id" not in item:
                raise ValidationError("Each item needs an exercise_id.")
            prepared.append((
                self._validate_id(item["exercise_id"], "exercise_id"),
                validate_int(item.get("sets", 3), "sets", minimum=1, maximum=50),
                validate_int(item.get("reps", 10), "reps", minimum=1, maximum=500),
                validate_int(item.get("frequency_per_week", 3),
                             "frequency_per_week", minimum=1, maximum=21),
                validate_optional_text(item.get("notes", ""), "notes"),
            ))
        with self.store.transaction() as conn:
            self.get_patient(patient_id)
            if plan_id is not None:
                plan = self._fetch("plans", plan_id, "plan")
                if plan["patient_id"] != patient_id:
                    raise ConflictError(
                        "Plan belongs to a different patient.")
            for exercise_id, *_rest in prepared:
                self._fetch("exercises", exercise_id, "exercise")
            cursor = conn.execute(
                "INSERT INTO home_programs (patient_id, plan_id, name)"
                " VALUES (?, ?, ?)", (patient_id, plan_id, name))
            program_id = cursor.lastrowid
            conn.executemany(
                "INSERT INTO program_items (program_id, exercise_id, sets,"
                " reps, frequency_per_week, notes) VALUES (?, ?, ?, ?, ?, ?)",
                [(program_id, *row) for row in prepared])
            return program_id

    def get_home_program(self, program_id) -> dict:
        program = self._fetch("home_programs", program_id, "home_program")
        items = self._rows(self._conn.execute(
            "SELECT pi.*, e.name AS exercise_name FROM program_items pi"
            " JOIN exercises e ON e.id = pi.exercise_id"
            " WHERE pi.program_id = ? ORDER BY pi.id", (program_id,)).fetchall())
        for item in items:
            totals = self._conn.execute(
                "SELECT COALESCE(SUM(done_sessions), 0),"
                " COALESCE(SUM(prescribed_sessions), 0)"
                " FROM adherence_logs WHERE program_item_id = ?",
                (item["id"],)).fetchone()
            done, prescribed = totals[0], totals[1]
            item["adherence_pct"] = (
                round(done * 100 / prescribed, 1) if prescribed else None)
        program["items"] = items
        return program

    def list_home_programs(self, patient_id=None) -> list:
        sql = "SELECT id FROM home_programs WHERE 1 = 1"
        params = []
        if patient_id is not None:
            self.get_patient(patient_id)
            sql += " AND patient_id = ?"
            params.append(patient_id)
        sql += " ORDER BY id"
        return [self.get_home_program(row[0])
                for row in self._conn.execute(sql, params).fetchall()]

    def log_adherence(self, program_item_id, log_date, done_sessions,
                      prescribed_sessions, notes="") -> int:
        program_item_id = self._validate_id(
            program_item_id, "program_item_id")
        day = parse_date(log_date).isoformat()
        done = validate_int(done_sessions, "done_sessions",
                            minimum=0, maximum=1000)
        prescribed = validate_int(prescribed_sessions, "prescribed_sessions",
                                  minimum=1, maximum=1000)
        if done > prescribed:
            raise ValidationError(
                "done_sessions cannot exceed prescribed_sessions.")
        notes = validate_optional_text(notes, "notes")
        with self.store.transaction() as conn:
            self._fetch("program_items", program_item_id, "program_item")
            cursor = conn.execute(
                "INSERT INTO adherence_logs (program_item_id, log_date,"
                " done_sessions, prescribed_sessions, notes)"
                " VALUES (?, ?, ?, ?, ?)",
                (program_item_id, day, done, prescribed, notes))
            return cursor.lastrowid

    # -- charges, payments, refunds --------------------------------------

    def _insert_charge(self, conn, patient_id, description, gross_agorot,
                       appointment_id=None, package_id=None, due_on=None):
        net, vat = vat_split(gross_agorot)
        cursor = conn.execute(
            "INSERT INTO charges (patient_id, appointment_id, package_id,"
            " description, gross_agorot, net_agorot, vat_agorot, due_on)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (patient_id, appointment_id, package_id, description,
             gross_agorot, net, vat,
             self._optional_date(due_on, "due_on")))
        return cursor.lastrowid

    def create_charge(self, patient_id, description, gross_agorot,
                      due_on=None) -> int:
        patient_id = self._validate_id(patient_id, "patient_id")
        description = validate_name(description, "description", max_length=500)
        gross_agorot = validate_agorot(gross_agorot, "gross_agorot",
                                       allow_zero=False)
        self._optional_date(due_on, "due_on")
        with self.store.transaction() as conn:
            self.get_patient(patient_id)
            return self._insert_charge(conn, patient_id, description,
                                       gross_agorot, due_on=due_on)

    def get_charge(self, charge_id) -> dict:
        charge = self._fetch("charges", charge_id, "charge")
        charge["balance_agorot"] = charge["gross_agorot"] - charge["paid_agorot"]
        return charge

    def list_charges(self, patient_id=None, status=None) -> list:
        sql = "SELECT * FROM charges WHERE 1 = 1"
        params = []
        if patient_id is not None:
            self.get_patient(patient_id)
            sql += " AND patient_id = ?"
            params.append(patient_id)
        if status is not None:
            if status not in ("open", "partial", "paid", "void"):
                raise ValidationError("Unknown charge status.")
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY id"
        result = self._rows(self._conn.execute(sql, params).fetchall())
        for charge in result:
            charge["balance_agorot"] = (
                charge["gross_agorot"] - charge["paid_agorot"])
        return result

    def _refresh_charge_status(self, conn, charge_id):
        charge = self._fetch("charges", charge_id, "charge")
        if charge["status"] == "void":
            return
        if charge["paid_agorot"] >= charge["gross_agorot"]:
            status = "paid"
        elif charge["paid_agorot"] > 0:
            status = "partial"
        else:
            status = "open"
        conn.execute("UPDATE charges SET status = ? WHERE id = ?",
                     (status, charge_id))

    def record_payment(self, charge_id, amount_agorot, method="cash",
                       note="") -> int:
        charge_id = self._validate_id(charge_id, "charge_id")
        amount_agorot = validate_agorot(amount_agorot, "amount_agorot",
                                        allow_zero=False)
        if method not in PAYMENT_METHODS:
            raise ValidationError(f"method must be one of {PAYMENT_METHODS}.")
        note = validate_optional_text(note, "note")
        with self.store.transaction() as conn:
            charge = self._fetch("charges", charge_id, "charge")
            if charge["status"] == "void":
                raise ConflictError("Cannot pay a void charge.")
            balance = charge["gross_agorot"] - charge["paid_agorot"]
            if amount_agorot > balance:
                raise ConflictError(
                    f"Payment {amount_agorot} exceeds balance {balance} "
                    "agorot.")
            cursor = conn.execute(
                "INSERT INTO payments (charge_id, amount_agorot, method, note)"
                " VALUES (?, ?, ?, ?)",
                (charge_id, amount_agorot, method, note))
            payment_id = cursor.lastrowid
            cursor = conn.execute(
                "UPDATE charges SET paid_agorot = paid_agorot + ?"
                " WHERE id = ? AND status != 'void'"
                " AND paid_agorot + ? <= gross_agorot",
                (amount_agorot, charge_id, amount_agorot))
            self._require_updated(
                cursor, "Charge changed concurrently; payment refused.")
            self._refresh_charge_status(conn, charge_id)
            return payment_id

    def record_refund(self, charge_id, amount_agorot, method="cash",
                      note="") -> int:
        """Refund money already paid: stored as a negative payment entry.

        ``paid_agorot`` therefore never goes below zero: a refund is
        capped at the amount currently paid, checked inside the write
        transaction and again in the conditional UPDATE.
        """
        charge_id = self._validate_id(charge_id, "charge_id")
        amount_agorot = validate_agorot(amount_agorot, "amount_agorot",
                                        allow_zero=False)
        if method not in PAYMENT_METHODS:
            raise ValidationError(f"method must be one of {PAYMENT_METHODS}.")
        note = validate_optional_text(note, "note") or "Refund"
        with self.store.transaction() as conn:
            charge = self._fetch("charges", charge_id, "charge")
            if charge["status"] == "void":
                raise ConflictError("Cannot refund a void charge.")
            if amount_agorot > charge["paid_agorot"]:
                raise ConflictError(
                    f"Refund {amount_agorot} exceeds amount paid "
                    f"{charge['paid_agorot']} agorot.")
            cursor = conn.execute(
                "INSERT INTO payments (charge_id, amount_agorot, method, note)"
                " VALUES (?, ?, ?, ?)",
                (charge_id, -amount_agorot, method, note))
            payment_id = cursor.lastrowid
            cursor = conn.execute(
                "UPDATE charges SET paid_agorot = paid_agorot - ?"
                " WHERE id = ? AND status != 'void'"
                " AND paid_agorot >= ?",
                (amount_agorot, charge_id, amount_agorot))
            self._require_updated(
                cursor, "Charge changed concurrently; refund refused.")
            self._refresh_charge_status(conn, charge_id)
            return payment_id

    def void_charge(self, charge_id) -> bool:
        """Void an unpaid charge (deactivating its package, if any).

        A package charge cannot be voided once any package session
        has been consumed: the clinic has already delivered treatment
        against it, so refund/adjust instead of voiding.
        """
        charge_id = self._validate_id(charge_id, "charge_id")
        with self.store.transaction() as conn:
            charge = self._fetch("charges", charge_id, "charge")
            if charge["status"] == "void":
                raise ConflictError("Charge is already void.")
            if charge["paid_agorot"] != 0:
                raise ConflictError(
                    "Cannot void a charge with payments; refund first.")
            if charge["package_id"] is not None:
                package = self._fetch(
                    "packages", charge["package_id"], "package")
                if package["used_sessions"] > 0:
                    raise ConflictError(
                        "Cannot void this package charge: "
                        f"{package['used_sessions']} package session(s) "
                        "have already been consumed.")
            cursor = conn.execute(
                "UPDATE charges SET status = 'void' WHERE id = ?"
                " AND status != 'void' AND paid_agorot = 0",
                (charge_id,))
            self._require_updated(
                cursor, "Charge changed concurrently; void refused.")
            if charge["package_id"] is not None:
                conn.execute(
                    "UPDATE packages SET active = 0 WHERE id = ?",
                    (charge["package_id"],))
        return True

    def list_payments(self, charge_id=None) -> list:
        sql = "SELECT * FROM payments WHERE 1 = 1"
        params = []
        if charge_id is not None:
            self._fetch("charges", charge_id, "charge")
            sql += " AND charge_id = ?"
            params.append(charge_id)
        return self._rows(self._conn.execute(sql + " ORDER BY id", params).fetchall())

    # -- insurer claims ---------------------------------------------------

    def create_claim(self, plan_id, sessions_approved, insurer="",
                     rate_agorot=0, copay_agorot=0, reference="") -> int:
        """Create the (single) insurer claim for a plan.

        One claim per plan is enforced here, inside the write
        transaction, and by a UNIQUE constraint/index on
        ``claims.plan_id`` in the schema.
        """
        plan_id = self._validate_id(plan_id, "plan_id")
        sessions_approved = validate_int(
            sessions_approved, "sessions_approved", minimum=1, maximum=1000)
        rate_agorot = validate_agorot(rate_agorot, "rate_agorot")
        copay_agorot = validate_agorot(copay_agorot, "copay_agorot")
        insurer = validate_optional_text(insurer, "insurer", max_length=200)
        reference = validate_optional_text(
            reference, "reference", max_length=100)
        with self.store.transaction() as conn:
            plan = self._fetch("plans", plan_id, "plan")
            existing = conn.execute(
                "SELECT id FROM claims WHERE plan_id = ?",
                (plan_id,)).fetchone()
            if existing is not None:
                raise ConflictError(
                    f"Plan {plan_id} already has claim {existing[0]}; "
                    "only one claim per plan is allowed.")
            if not insurer:
                insurer = self.get_patient(plan["patient_id"])["insurer"]
            try:
                cursor = conn.execute(
                    "INSERT INTO claims (plan_id, insurer,"
                    " sessions_approved, rate_agorot, copay_agorot,"
                    " reference) VALUES (?, ?, ?, ?, ?, ?)",
                    (plan_id, insurer, sessions_approved, rate_agorot,
                     copay_agorot, reference))
            except sqlite3.IntegrityError as exc:
                raise ConflictError(
                    f"Plan {plan_id} already has a claim; only one "
                    "claim per plan is allowed.") from exc
            return cursor.lastrowid

    def _decorate_claim(self, claim: dict) -> dict:
        claim = dict(claim)
        plan = self._fetch("plans", claim["plan_id"], "plan")
        claim["sessions_used"] = plan["used_sessions"]
        claim["sessions_remaining_approved"] = max(
            0, claim["sessions_approved"] - plan["used_sessions"])
        billable = min(plan["used_sessions"], claim["sessions_approved"])
        claim["claim_amount_agorot"] = billable * claim["rate_agorot"]
        claim["copay_total_agorot"] = billable * claim["copay_agorot"]
        return claim

    def get_claim(self, claim_id) -> dict:
        return self._decorate_claim(self._fetch("claims", claim_id, "claim"))

    def list_claims(self, status=None, plan_id=None) -> list:
        sql = "SELECT * FROM claims WHERE 1 = 1"
        params = []
        if status is not None:
            if status not in CLAIM_STATUSES:
                raise ValidationError(f"status must be one of {CLAIM_STATUSES}.")
            sql += " AND status = ?"
            params.append(status)
        if plan_id is not None:
            sql += " AND plan_id = ?"
            params.append(self._validate_id(plan_id, "plan_id"))
        sql += " ORDER BY id"
        return [self._decorate_claim(row)
                for row in self._rows(self._conn.execute(sql, params).fetchall())]

    def set_claim_status(self, claim_id, status, notes="") -> dict:
        claim_id = self._validate_id(claim_id, "claim_id")
        if status not in CLAIM_STATUSES:
            raise ValidationError(f"status must be one of {CLAIM_STATUSES}.")
        notes = validate_optional_text(notes, "notes")
        with self.store.transaction() as conn:
            claim = self._fetch("claims", claim_id, "claim")
            allowed = CLAIM_TRANSITIONS.get(claim["status"], ())
            if status not in allowed:
                raise ConflictError(
                    f"Claim cannot move from {claim['status']} to {status}; "
                    f"allowed: {', '.join(allowed) or 'none'}.")
            cursor = conn.execute(
                "UPDATE claims SET status = ?, notes = ?,"
                " updated_at = datetime('now','localtime')"
                " WHERE id = ? AND status = ?",
                (status, notes or claim["notes"], claim_id,
                 claim["status"]))
            self._require_updated(cursor, "Claim changed concurrently.")
        return self.get_claim(claim_id)

    # -- waitlist -----------------------------------------------------------

    def add_waitlist(self, patient_id, treatment_type_id, preferred_date,
                     therapist_id=None, notes="") -> int:
        patient_id = self._validate_id(patient_id, "patient_id")
        treatment_type_id = self._validate_id(
            treatment_type_id, "treatment_type_id")
        if therapist_id is not None:
            therapist_id = self._validate_id(therapist_id, "therapist_id")
        preferred = parse_date(preferred_date).isoformat()
        notes = validate_optional_text(notes, "notes")
        with self.store.transaction() as conn:
            self.get_patient(patient_id)
            self.get_treatment_type(treatment_type_id)
            if therapist_id is not None:
                self._fetch("therapists", therapist_id, "therapist")
            cursor = conn.execute(
                "INSERT INTO waitlist (patient_id, treatment_type_id,"
                " therapist_id, preferred_date, notes) VALUES (?, ?, ?, ?, ?)",
                (patient_id, treatment_type_id, therapist_id, preferred,
                 notes))
            return cursor.lastrowid

    def list_waitlist(self, status="waiting") -> list:
        sql = ("SELECT w.*, p.name AS patient_name FROM waitlist w"
               " JOIN patients p ON p.id = w.patient_id WHERE 1 = 1")
        params = []
        if status is not None:
            if status not in WAITLIST_STATUSES:
                raise ValidationError(
                    f"status must be one of {WAITLIST_STATUSES}.")
            sql += " AND w.status = ?"
            params.append(status)
        sql += " ORDER BY w.preferred_date, w.id"
        return self._rows(self._conn.execute(sql, params).fetchall())

    def set_waitlist_status(self, waitlist_id, status) -> bool:
        waitlist_id = self._validate_id(waitlist_id, "waitlist_id")
        if status not in WAITLIST_STATUSES:
            raise ValidationError(f"status must be one of {WAITLIST_STATUSES}.")
        with self.store.transaction() as conn:
            entry = self._fetch("waitlist", waitlist_id, "waitlist")
            cursor = conn.execute(
                "UPDATE waitlist SET status = ? WHERE id = ? AND status = ?",
                (status, waitlist_id, entry["status"]))
            self._require_updated(
                cursor, "Waitlist entry changed concurrently.")
        return True

    def _offer_waitlist(self, conn, freed_appointment):
        """Mark the first matching waiting entry 'offered'; return it/None."""
        freed_date = freed_appointment["start_at"][:10]
        row = conn.execute(
            "SELECT * FROM waitlist WHERE status = 'waiting'"
            " AND treatment_type_id = ? AND preferred_date = ?"
            " AND (therapist_id IS NULL OR therapist_id = ?)"
            " ORDER BY id LIMIT 1",
            (freed_appointment["treatment_type_id"], freed_date,
             freed_appointment["therapist_id"])).fetchone()
        if row is None:
            return None
        entry = dict(row)
        cursor = conn.execute(
            "UPDATE waitlist SET status = 'offered' WHERE id = ?"
            " AND status = 'waiting'", (entry["id"],))
        self._require_updated(
            cursor, "Waitlist entry changed concurrently.")
        entry["status"] = "offered"
        entry["freed_start_at"] = freed_appointment["start_at"]
        return entry

    def promote_waitlist(self, waitlist_id, start_at, therapist_id, room_id=None,
                         plan_id=None) -> int:
        """Book an offered/waiting entry into a concrete slot.

        Booking and marking the entry booked happen in one write
        transaction, so two processes cannot promote it twice.
        """
        waitlist_id = self._validate_id(waitlist_id, "waitlist_id")
        therapist_id = self._validate_id(therapist_id, "therapist_id")
        if room_id is not None:
            room_id = self._validate_id(room_id, "room_id")
        if plan_id is not None:
            plan_id = self._validate_id(plan_id, "plan_id")
        start = parse_datetime(start_at)
        with self.store.transaction() as conn:
            entry = self._fetch("waitlist", waitlist_id, "waitlist")
            if entry["status"] not in ("waiting", "offered"):
                raise ConflictError(
                    f"Waitlist entry is {entry['status']}, cannot promote.")
            appointment_id = self._book_in_transaction(
                conn, entry["patient_id"], therapist_id,
                entry["treatment_type_id"], start, room_id=room_id,
                plan_id=plan_id,
                notes=f"Promoted from waitlist {waitlist_id}")
            cursor = conn.execute(
                "UPDATE waitlist SET status = 'booked' WHERE id = ?"
                " AND status IN ('waiting', 'offered')", (waitlist_id,))
            self._require_updated(
                cursor, "Waitlist entry changed concurrently.")
        return appointment_id

    # -- demo seed ----------------------------------------------------------

    def seed_demo(self) -> dict:
        """Seed fictional demo data (refuses if data exists).

        The emptiness check and all seeding run under one write
        transaction, so two processes cannot both seed.
        """
        with self.store.transaction():
            return self._seed_demo()

    def _seed_demo(self) -> dict:
        counts = self.store.counts()
        if any(counts.values()):
            raise ConflictError(
                "Database already contains data; demo seed refused.")
        today = date.today()
        # Next Sunday..Thursday working days for demo appointments.
        def workday(offset):
            day = today + timedelta(days=offset)
            while day.weekday() in (4, 5):  # skip Fri/Sat for demo slots
                day += timedelta(days=1)
            return day

        therapist_a = self.add_therapist(
            "Demo Therapist Alpha", license_no="DEMO-1001",
            specialties="Orthopedic, sports rehabilitation")
        therapist_b = self.add_therapist(
            "Demo Therapist Beta", license_no="DEMO-1002",
            specialties="Neurological rehabilitation, balance")
        room_a = self.add_room("Treatment Room 1", equipment="Plinth, ultrasound")
        room_b = self.add_room("Gym Hall", equipment="Parallel bars, treadmill")
        eval_type = self.add_treatment_type("Initial evaluation", 60, 35000)
        session_type = self.add_treatment_type("Physiotherapy session", 45, 25000)
        hydro_type = self.add_treatment_type(
            "Hydrotherapy session", 40, 28000, equipment="Therapy pool")
        patients = [
            self.add_patient("Demo Patient One", phone="050-0000001",
                             birth_year=1985, referring_doctor="Demo Dr. A",
                             insurer="Demo HMO",
                             contraindications="Pacemaker - no electrotherapy"),
            self.add_patient("Demo Patient Two", phone="050-0000002",
                             birth_year=1972, insurer="Demo HMO"),
            self.add_patient("Demo Patient Three", phone="050-0000003",
                             birth_year=1998, insurer="Demo Insurance Co"),
            self.add_patient("Demo Patient Four", phone="050-0000004",
                             birth_year=1960),
        ]
        plan_a = self.add_plan(
            patients[0], "Rotator cuff tendinopathy (demo)", 12,
            therapist_id=therapist_a, goals="Pain-free overhead reach",
            intake_pain=8, goal_pain=2, intake_rom_deg=90, goal_rom_deg=170,
            started_on=today.isoformat(),
            expires_on=(today + timedelta(days=60)).isoformat())
        plan_b = self.add_plan(
            patients[1], "Post-stroke gait training (demo)", 20,
            therapist_id=therapist_b, goals="Independent indoor walking",
            intake_pain=5, goal_pain=2, intake_rom_deg=40, goal_rom_deg=100,
            started_on=today.isoformat(),
            expires_on=(today + timedelta(days=90)).isoformat())
        package = self.buy_package(
            patients[2], "10-session pack (demo)", 10, 220000,
            treatment_type_id=session_type,
            expires_on=(today + timedelta(days=120)).isoformat())
        self.record_payment(package["charge_id"], 110000, method="card")
        # Demo slots sit on today (so the dashboard is never empty,
        # even on a day off) and the next working day.
        day0, day1 = today, workday(1)
        appt_done = self.book_appointment(
            patients[0], therapist_a, eval_type, f"{day0} 09:00",
            room_id=room_a, plan_id=plan_a, enforce_working_hours=False)
        self.check_in(appt_done)
        self.complete_appointment(appt_done)
        self.add_session_note(
            appt_done, subjective="Shoulder pain at night (demo)",
            objective="Flexion 95 degrees (demo)",
            assessment="Improving (demo)", plan="Continue cuff program (demo)",
            pain_before=8, pain_after=6, rom_deg=95,
            exercises_prescribed="External rotation with band (demo)",
            adherence_pct=80)
        charge = self.list_charges(patient_id=patients[0])[0]
        self.record_payment(charge["id"], charge["gross_agorot"], method="card")
        self.book_appointment(patients[0], therapist_a, session_type,
                              f"{day1} 10:00", room_id=room_a, plan_id=plan_a)
        self.book_appointment(patients[1], therapist_b, session_type,
                              f"{day0} 11:00", room_id=room_b, plan_id=plan_b,
                              enforce_working_hours=False)
        self.book_appointment(patients[2], therapist_a, session_type,
                              f"{day1} 12:00", room_id=room_a)
        self.book_appointment(patients[3], therapist_b, hydro_type,
                              f"{day1} 09:00", room_id=room_b)
        exercise_a = self.add_exercise(
            "Band external rotation (demo)", body_area="Shoulder")
        exercise_b = self.add_exercise("Sit-to-stand (demo)", body_area="Legs")
        program = self.assign_home_program(
            patients[0], "Shoulder home program (demo)",
            [{"exercise_id": exercise_a, "sets": 3, "reps": 12,
              "frequency_per_week": 5}], plan_id=plan_a)
        item_id = self.get_home_program(program)["items"][0]["id"]
        self.log_adherence(item_id, today.isoformat(), 4, 5)
        self.assign_home_program(
            patients[1], "Gait home program (demo)",
            [{"exercise_id": exercise_b, "sets": 2, "reps": 10,
              "frequency_per_week": 7}], plan_id=plan_b)
        claim = self.create_claim(plan_a, 12, rate_agorot=18000,
                                  copay_agorot=4000, reference="DEMO-CLM-1")
        self.set_claim_status(claim, "submitted")
        self.add_waitlist(patients[3], session_type, day1.isoformat(),
                          therapist_id=therapist_a, notes="Mornings preferred")
        return self.store.counts()
