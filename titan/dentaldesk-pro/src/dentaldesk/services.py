"""Business logic for DentalDesk Pro.

:class:`DentalService` wraps a :class:`~dentaldesk.store.Store` and is
the only write path into the database. Every method validates its
inputs (raising :class:`ValidationError`), checks referenced records
exist (raising :class:`NotFoundError`) and enforces state rules
(raising :class:`ConflictError`). Money is integer cents throughout.

Methods return plain dicts (JSON-friendly: booleans are real booleans)
or integer ids, never sqlite rows.
"""

from __future__ import annotations

import calendar
import re
import sqlite3
from datetime import date, datetime, timedelta
from typing import Optional

from . import domain
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store

MAX_QUANTITY = domain.MAX_QUANTITY
MAX_APPOINTMENT = timedelta(hours=8)

APPOINTMENT_STATUSES = (
    "scheduled", "confirmed", "completed", "cancelled", "no_show")
PLAN_STATUSES = ("draft", "approved", "completed", "cancelled")
LAB_STATUSES = ("ordered", "sent", "received", "fitted", "cancelled")
RECALL_TYPES = ("checkup", "hygiene")
# Default months until the next recall after completion, by type.
RECALL_INTERVAL_MONTHS = {"checkup": 12, "hygiene": 6}

# Legal appointment transitions. Completed/cancelled/no_show are
# terminal; "scheduled" is only ever the initial state.
_APPOINTMENT_TRANSITIONS = {
    "scheduled": ("confirmed", "completed", "cancelled", "no_show"),
    "confirmed": ("completed", "cancelled", "no_show"),
    "completed": (),
    "cancelled": (),
    "no_show": (),
}

# Legal lab-order transitions. Fitting is terminal; any in-flight order
# may be cancelled. Steps cannot be skipped.
_LAB_TRANSITIONS = {
    "ordered": ("sent", "cancelled"),
    "sent": ("received", "cancelled"),
    "received": ("fitted", "cancelled"),
    "fitted": (),
    "cancelled": (),
}

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+$")
_PHONE_RE = re.compile(r"^[+()\-.\s\d]+$")


def _clean_email(value: object) -> str:
    """Trim, validate and casefold an email for storage.

    Storing the casefolded form makes duplicate detection (and the
    unique index) agree even for Unicode case variants.
    """
    email = domain.clean_text(value, "email", 254).casefold()
    if email and not _EMAIL_RE.match(email):
        raise ValidationError(f"invalid email address: {email!r}")
    return email


def normalize_appointment_status(value: object) -> str:
    """Normalize an appointment status input ("no-show" -> "no_show",
    case-insensitive); reject anything outside the enum."""
    if isinstance(value, str):
        normalized = value.strip().lower().replace("-", "_")
        if normalized in APPOINTMENT_STATUSES:
            return normalized
    raise ValidationError(
        f"invalid appointment status: {value!r} "
        f"(expected one of {', '.join(APPOINTMENT_STATUSES)})")


def _clean_recall_type(value: object) -> str:
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in RECALL_TYPES:
            return normalized
    raise ValidationError(
        f"invalid recall type: {value!r} "
        f"(expected one of {', '.join(RECALL_TYPES)})")


def _add_months(day: date, months: int) -> date:
    """Add calendar months, clamping the day to the target month."""
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last_day))


def _clean_phone(value: object) -> str:
    phone = domain.clean_text(value, "phone", 40)
    if phone and not _PHONE_RE.match(phone):
        raise ValidationError(f"invalid phone number: {phone!r}")
    return phone


def _clean_quantity(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{field} must be an integer, got {type(value).__name__}"
        )
    if value < 0 or value > MAX_QUANTITY:
        raise ValidationError(
            f"{field} must be between 0 and {MAX_QUANTITY}, got {value}"
        )
    return value


def _row_to_dict(row: sqlite3.Row) -> dict:
    result = dict(row)
    for key in ("active", "voided"):
        if key in result:
            result[key] = bool(result[key])
    return result


class DentalService:
    """All practice operations, bound to one :class:`Store`."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.conn = store.conn

    # -- internal helpers ----------------------------------------------

    def _fetch_one(self, table: str, record_id: int, label: str) -> dict:
        row = self.conn.execute(
            f"SELECT * FROM {table} WHERE id = ?", (record_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"{label} {record_id} not found")
        return _row_to_dict(row)

    def _require_patient(self, patient_id: object) -> dict:
        return self._fetch_one(
            "patients", domain.validate_id(patient_id, "patient_id"), "patient"
        )

    def _require_dentist(self, dentist_id: object) -> dict:
        return self._fetch_one(
            "dentists", domain.validate_id(dentist_id, "dentist_id"), "dentist"
        )

    # -- patients -------------------------------------------------------

    def add_patient(
        self,
        name: str,
        phone: str = "",
        email: str = "",
        birth_date: Optional[str] = None,
        allergies: str = "",
        notes: str = "",
    ) -> int:
        """Add a patient and return the new id.

        A non-empty email must be unique across patients
        (case-insensitive); duplicates raise :class:`ConflictError`.
        """
        clean_name = domain.clean_text(name, "name", 120, required=True)
        clean_phone = _clean_phone(phone)
        clean_email = _clean_email(email)
        clean_allergies = domain.clean_text(allergies, "allergies", 500)
        clean_notes = domain.clean_text(notes, "notes", 2000)
        if birth_date is None or birth_date == "":
            clean_birth = None
        else:
            clean_birth = domain.validate_date(birth_date)
            if date.fromisoformat(clean_birth) > date.today():
                raise ValidationError("birth_date cannot be in the future")
        with self.store.transaction():
            try:
                cursor = self.conn.execute(
                    "INSERT INTO patients"
                    " (name, phone, email, birth_date, allergies, notes)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (clean_name, clean_phone, clean_email,
                     clean_birth, clean_allergies, clean_notes),
                )
            except sqlite3.IntegrityError:
                raise ConflictError(
                    f"a patient with email {clean_email!r} already exists"
                ) from None
            return int(cursor.lastrowid)

    def get_patient(self, patient_id: int) -> dict:
        return self._require_patient(patient_id)

    def list_patients(self, search: str = "") -> list[dict]:
        """List patients ordered by name; ``search`` matches a
        case-insensitive substring of name, phone or email."""
        term = domain.clean_text(search, "search", 200)
        if not term:
            rows = self.conn.execute(
                "SELECT * FROM patients ORDER BY name COLLATE NOCASE, id"
            ).fetchall()
        else:
            escaped = (
                term.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            rows = self.conn.execute(
                "SELECT * FROM patients WHERE"
                " name LIKE ? ESCAPE '\\' COLLATE NOCASE"
                " OR phone LIKE ? ESCAPE '\\'"
                " OR email LIKE ? ESCAPE '\\' COLLATE NOCASE"
                " ORDER BY name COLLATE NOCASE, id",
                (pattern, pattern, pattern),
            ).fetchall()
        return [_row_to_dict(row) for row in rows]

    # -- dentists -------------------------------------------------------

    def add_dentist(
        self,
        name: str,
        specialty: str = "",
        phone: str = "",
        email: str = "",
    ) -> int:
        values = (
            domain.clean_text(name, "name", 120, required=True),
            domain.clean_text(specialty, "specialty", 120),
            _clean_phone(phone),
            _clean_email(email),
        )
        with self.store.transaction():
            cursor = self.conn.execute(
                "INSERT INTO dentists (name, specialty, phone, email)"
                " VALUES (?, ?, ?, ?)", values)
            return int(cursor.lastrowid)

    def get_dentist(self, dentist_id: int) -> dict:
        return self._require_dentist(dentist_id)

    def list_dentists(self, active_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM dentists"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY name COLLATE NOCASE, id"
        return [_row_to_dict(row) for row in self.conn.execute(sql)]

    def set_dentist_active(self, dentist_id: int, active: bool) -> dict:
        """Activate/deactivate a dentist; returns the updated record."""
        if isinstance(active, bool):
            flag = active
        elif isinstance(active, int) and active in (0, 1):
            flag = bool(active)
        else:
            raise ValidationError("active must be a boolean")
        record_id = domain.validate_id(dentist_id, "dentist_id")
        with self.store.transaction():
            self._require_dentist(record_id)
            cursor = self.conn.execute(
                "UPDATE dentists SET active = ? WHERE id = ?",
                (1 if flag else 0, record_id),
            )
            if cursor.rowcount != 1:
                raise NotFoundError(f"dentist {record_id} not found")
            return self.get_dentist(record_id)

    # -- appointments ---------------------------------------------------

    def book_appointment(
        self,
        patient_id: int,
        dentist_id: int,
        start: str,
        end: str,
        reason: str = "",
    ) -> int:
        """Book a scheduled appointment and return its id.

        The existence checks, overlap check and insert all run inside
        ``BEGIN IMMEDIATE``, so two writers cannot both book the same
        slot. An overlapping *scheduled* or *confirmed* appointment
        for the same dentist **or** the same patient raises
        :class:`ConflictError`; back-to-back bookings are fine.
        Duration must be positive and at most 8 hours, and the dentist
        must be active.
        """
        start_at = domain.validate_datetime(start)
        end_at = domain.validate_datetime(end)
        start_dt = datetime.fromisoformat(start_at)
        end_dt = datetime.fromisoformat(end_at)
        if end_dt <= start_dt:
            raise ValidationError("appointment end must be after its start")
        if end_dt - start_dt > MAX_APPOINTMENT:
            raise ValidationError("appointment cannot exceed 8 hours")
        clean_reason = domain.clean_text(reason, "reason", 500)
        with self.store.transaction():
            patient = self._require_patient(patient_id)
            dentist = self._require_dentist(dentist_id)
            if not dentist["active"]:
                raise ConflictError(
                    f"dentist {dentist['id']} is inactive and cannot "
                    "take appointments"
                )
            clash = self.conn.execute(
                "SELECT id, dentist_id, patient_id FROM appointments"
                " WHERE status IN ('scheduled', 'confirmed')"
                "   AND (dentist_id = ? OR patient_id = ?)"
                "   AND start_at < ? AND end_at > ?"
                " LIMIT 1",
                (dentist["id"], patient["id"], end_at, start_at),
            ).fetchone()
            if clash is not None:
                who = (
                    "dentist" if clash["dentist_id"] == dentist["id"]
                    else "patient"
                )
                raise ConflictError(
                    f"{who} already has a scheduled appointment "
                    f"(#{clash['id']}) overlapping {start_at} - {end_at}"
                )
            cursor = self.conn.execute(
                "INSERT INTO appointments"
                " (patient_id, dentist_id, start_at, end_at, reason)"
                " VALUES (?, ?, ?, ?, ?)",
                (patient["id"], dentist["id"], start_at, end_at,
                 clean_reason),
            )
            return int(cursor.lastrowid)

    @staticmethod
    def _appointment_dict(row: sqlite3.Row) -> dict:
        result = _row_to_dict(row)
        # Friendly aliases alongside the column names.
        result["start"] = result["start_at"]
        result["end"] = result["end_at"]
        return result

    def get_appointment(self, appointment_id: int) -> dict:
        record_id = domain.validate_id(appointment_id, "appointment_id")
        row = self.conn.execute(
            "SELECT * FROM appointments WHERE id = ?", (record_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"appointment {record_id} not found")
        return self._appointment_dict(row)

    def list_appointments(
        self,
        date: Optional[str] = None,
        dentist_id: Optional[int] = None,
        patient_id: Optional[int] = None,
        status: Optional[str] = None,
    ) -> list[dict]:
        """List appointments chronologically, with optional filters.

        ``date`` (YYYY-MM-DD) matches appointments starting that day.
        Filter ids are not required to exist; unknown ids simply match
        nothing.
        """
        clauses: list[str] = []
        params: list[object] = []
        if date is not None:
            clauses.append("substr(start_at, 1, 10) = ?")
            params.append(domain.validate_date(date))
        if dentist_id is not None:
            clauses.append("dentist_id = ?")
            params.append(domain.validate_id(dentist_id, "dentist_id"))
        if patient_id is not None:
            clauses.append("patient_id = ?")
            params.append(domain.validate_id(patient_id, "patient_id"))
        if status is not None:
            clauses.append("status = ?")
            params.append(normalize_appointment_status(status))
        sql = "SELECT * FROM appointments"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY start_at, id"
        return [
            self._appointment_dict(row)
            for row in self.conn.execute(sql, params)
        ]

    def set_appointment_status(
        self, appointment_id: int, status: str
    ) -> dict:
        """Move an appointment through its lifecycle.

        scheduled -> confirmed -> completed; scheduled or confirmed ->
        cancelled / no_show (the "no-show" spelling is accepted and
        stored as ``no_show``). Terminal appointments cannot change
        state again. The read, transition check and conditional update
        run inside one ``BEGIN IMMEDIATE`` transaction, so a concurrent
        transition cannot be overwritten or resurrected.
        """
        target = normalize_appointment_status(status)
        record_id = domain.validate_id(appointment_id, "appointment_id")
        with self.store.transaction():
            appointment = self.get_appointment(record_id)
            current = appointment["status"]
            if target not in _APPOINTMENT_TRANSITIONS.get(current, ()):
                raise ConflictError(
                    f"cannot move appointment from {current!r} "
                    f"to {target!r}")
            cursor = self.conn.execute(
                "UPDATE appointments SET status = ?"
                " WHERE id = ? AND status = ?",
                (target, record_id, current))
            if cursor.rowcount != 1:
                raise ConflictError(
                    f"appointment {record_id} changed concurrently")
            return self.get_appointment(record_id)

    # -- treatment plans ------------------------------------------------

    def create_treatment_plan(
        self, patient_id: int, dentist_id: int, title: str
    ) -> int:
        clean_title = domain.clean_text(title, "title", 200, required=True)
        with self.store.transaction():
            patient = self._require_patient(patient_id)
            dentist = self._require_dentist(dentist_id)
            cursor = self.conn.execute(
                "INSERT INTO treatment_plans"
                " (patient_id, dentist_id, title) VALUES (?, ?, ?)",
                (patient["id"], dentist["id"], clean_title))
            return int(cursor.lastrowid)

    def _require_plan(self, plan_id: object) -> dict:
        return self._fetch_one(
            "treatment_plans",
            domain.validate_id(plan_id, "plan_id"),
            "treatment plan",
        )

    def _require_plan_item(self, item_id: object) -> dict:
        return self._fetch_one(
            "plan_items",
            domain.validate_id(item_id, "item_id"),
            "plan item",
        )

    def add_plan_item(
        self,
        plan_id: int,
        tooth: int,
        procedure: str,
        price_cents: int,
        surfaces: str = "",
    ) -> int:
        """Add a pending item to a *draft* plan; returns the item id.

        Approval locks the agreed scope, so items cannot be added to an
        approved (or completed/cancelled) plan. The plan-status check
        and insert run inside one write transaction.
        """
        values = (
            domain.validate_tooth(tooth),
            domain.validate_surfaces(surfaces),
            domain.clean_text(procedure, "procedure", 200, required=True),
            domain.validate_cents(price_cents, "price_cents",
                                  allow_zero=True),
        )
        record_id = domain.validate_id(plan_id, "plan_id")
        with self.store.transaction():
            plan = self._require_plan(record_id)
            if plan["status"] != "draft":
                raise ConflictError(
                    f"items can only be added to a draft plan "
                    f"(plan is {plan['status']!r})")
            cursor = self.conn.execute(
                "INSERT INTO plan_items"
                " (plan_id, tooth, surfaces, procedure, price_cents)"
                " VALUES (?, ?, ?, ?, ?)",
                (plan["id"],) + values)
            return int(cursor.lastrowid)

    def approve_plan(self, plan_id: int) -> dict:
        """Approve a draft plan; it must contain a non-cancelled item."""
        record_id = domain.validate_id(plan_id, "plan_id")
        with self.store.transaction():
            plan = self._require_plan(record_id)
            if plan["status"] != "draft":
                raise ConflictError(
                    f"only a draft plan can be approved (plan is "
                    f"{plan['status']!r})")
            count = self.conn.execute(
                "SELECT COUNT(*) AS n FROM plan_items"
                " WHERE plan_id = ? AND status != 'cancelled'",
                (plan["id"],),
            ).fetchone()["n"]
            if count < 1:
                raise ConflictError(
                    "cannot approve a plan with no treatment items")
            cursor = self.conn.execute(
                "UPDATE treatment_plans SET status = 'approved'"
                " WHERE id = ? AND status = 'draft'",
                (plan["id"],))
            if cursor.rowcount != 1:
                raise ConflictError(
                    f"plan {record_id} changed concurrently")
            return self.get_plan(plan["id"])

    def _maybe_complete_plan(self, plan_id: int) -> None:
        """Auto-complete a plan once nothing is pending and at least one
        item was actually completed."""
        plan = self._require_plan(plan_id)
        if plan["status"] != "approved":
            return
        stats = self.conn.execute(
            "SELECT"
            " SUM(status = 'pending') AS pending,"
            " SUM(status = 'completed') AS completed"
            " FROM plan_items WHERE plan_id = ?",
            (plan_id,),
        ).fetchone()
        if (
            stats["pending"] == 0
            and (stats["completed"] or 0) >= 1
        ):
            self.conn.execute(
                "UPDATE treatment_plans SET status = 'completed'"
                " WHERE id = ? AND status = 'approved'",
                (plan_id,),
            )

    def complete_plan_item(self, item_id: int, completed_date: str) -> int:
        """Complete a pending item of an *approved* plan and charge.

        Returns the new charge id, or ``0`` when the item price is zero
        (no charge is created). The charge is linked both ways
        (``plan_items.charge_id`` and ``charges.plan_item_id``). The
        plan auto-completes when every item is completed or cancelled.

        Everything - item/plan reads, state checks, charge insert and
        the conditional item update - runs inside one
        ``BEGIN IMMEDIATE`` transaction, so two concurrent completions
        cannot both charge: the second sees the completed item (or its
        conditional update matches no row) and conflicts.
        """
        clean_date = domain.validate_date(completed_date)
        record_id = domain.validate_id(item_id, "item_id")
        with self.store.transaction():
            item = self._require_plan_item(record_id)
            if item["status"] != "pending":
                raise ConflictError(
                    f"plan item is already {item['status']!r}")
            plan = self._require_plan(item["plan_id"])
            if plan["status"] != "approved":
                raise ConflictError(
                    f"items can only be completed on an approved plan "
                    f"(plan is {plan['status']!r})")
            charge_id = 0
            if item["price_cents"] > 0:
                description = (
                    f"{item['procedure']} (tooth {item['tooth']}"
                    + (f", surfaces {item['surfaces']}"
                       if item["surfaces"] else "")
                    + ")"
                )
                charge_id = self.add_charge(
                    plan["patient_id"], description,
                    item["price_cents"], clean_date,
                    plan_item_id=item["id"])
            cursor = self.conn.execute(
                "UPDATE plan_items SET status = 'completed',"
                " completed_date = ?, charge_id = ?"
                " WHERE id = ? AND status = 'pending'",
                (clean_date, charge_id or None, item["id"]))
            if cursor.rowcount != 1:
                raise ConflictError(
                    f"plan item {record_id} changed concurrently")
            self._maybe_complete_plan(plan["id"])
            return charge_id

    def cancel_plan_item(self, item_id: int) -> dict:
        """Cancel a pending item (draft or approved plan; no charge)."""
        record_id = domain.validate_id(item_id, "item_id")
        with self.store.transaction():
            item = self._require_plan_item(record_id)
            if item["status"] != "pending":
                raise ConflictError(
                    f"only a pending plan item can be cancelled "
                    f"(item is {item['status']!r})")
            plan = self._require_plan(item["plan_id"])
            if plan["status"] not in ("draft", "approved"):
                raise ConflictError(
                    f"cannot cancel items on a {plan['status']} plan")
            cursor = self.conn.execute(
                "UPDATE plan_items SET status = 'cancelled'"
                " WHERE id = ? AND status = 'pending'",
                (item["id"],))
            if cursor.rowcount != 1:
                raise ConflictError(
                    f"plan item {record_id} changed concurrently")
            self._maybe_complete_plan(item["plan_id"])
            return self._require_plan_item(item["id"])

    def get_plan(self, plan_id: int) -> dict:
        """Return a plan with its ``items`` and cent totals.

        ``total_cents`` sums non-cancelled items, ``completed_cents``
        sums completed items and ``remaining_cents`` is the difference
        (the value of work still pending).
        """
        plan = self._require_plan(plan_id)
        rows = self.conn.execute(
            "SELECT * FROM plan_items WHERE plan_id = ? ORDER BY id",
            (plan["id"],),
        ).fetchall()
        items = [_row_to_dict(row) for row in rows]
        total = sum(
            item["price_cents"] for item in items
            if item["status"] != "cancelled"
        )
        completed = sum(
            item["price_cents"] for item in items
            if item["status"] == "completed"
        )
        plan["items"] = items
        plan["total_cents"] = total
        plan["completed_cents"] = completed
        plan["remaining_cents"] = total - completed
        return plan

    def list_plans(
        self,
        patient_id: Optional[int] = None,
        status: Optional[str] = None,
    ) -> list[dict]:
        """List plans (without items) with optional filters."""
        clauses: list[str] = []
        params: list[object] = []
        if patient_id is not None:
            clauses.append("patient_id = ?")
            params.append(domain.validate_id(patient_id, "patient_id"))
        if status is not None:
            if status not in PLAN_STATUSES:
                raise ValidationError(f"invalid plan status: {status!r}")
            clauses.append("status = ?")
            params.append(status)
        sql = "SELECT * FROM treatment_plans"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        return [_row_to_dict(row) for row in self.conn.execute(sql, params)]

    # -- visits ----------------------------------------------------------

    def record_visit(
        self,
        patient_id: int,
        dentist_id: int,
        visit_date: str,
        summary: str,
        diagnosis: str = "",
        appointment_id: Optional[int] = None,
    ) -> int:
        """Record a clinical visit; returns the visit id.

        When ``appointment_id`` is given it must exist and belong to the
        same patient and dentist. Checks and insert share one write
        transaction.
        """
        clean_date = domain.validate_date(visit_date)
        clean_summary = domain.clean_text(
            summary, "summary", 2000, required=True)
        clean_diagnosis = domain.clean_text(diagnosis, "diagnosis", 2000)
        with self.store.transaction():
            patient = self._require_patient(patient_id)
            dentist = self._require_dentist(dentist_id)
            clean_appointment = None
            if appointment_id is not None:
                appointment = self.get_appointment(appointment_id)
                if (appointment["patient_id"] != patient["id"]
                        or appointment["dentist_id"] != dentist["id"]):
                    raise ValidationError(
                        "appointment does not belong to this "
                        "patient/dentist")
                clean_appointment = appointment["id"]
            cursor = self.conn.execute(
                "INSERT INTO visits"
                " (patient_id, dentist_id, appointment_id, visit_date,"
                "  summary, diagnosis)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (patient["id"], dentist["id"], clean_appointment,
                 clean_date, clean_summary, clean_diagnosis))
            return int(cursor.lastrowid)

    def list_visits(self, patient_id: int) -> list[dict]:
        """List a patient's visits chronologically."""
        patient = self._require_patient(patient_id)
        rows = self.conn.execute(
            "SELECT * FROM visits WHERE patient_id = ?"
            " ORDER BY visit_date, id",
            (patient["id"],),
        ).fetchall()
        return [_row_to_dict(row) for row in rows]

    # -- lab orders ------------------------------------------------------

    def create_lab_order(
        self,
        patient_id: int,
        lab_name: str,
        work_type: str,
        due_date: str,
        cost_cents: int = 0,
        tooth: Optional[int] = None,
    ) -> int:
        values = (
            domain.clean_text(lab_name, "lab_name", 120, required=True),
            domain.clean_text(work_type, "work_type", 200, required=True),
            None if tooth is None else domain.validate_tooth(tooth),
            domain.validate_date(due_date),
            domain.validate_cents(cost_cents, "cost_cents",
                                  allow_zero=True),
        )
        with self.store.transaction():
            patient = self._require_patient(patient_id)
            cursor = self.conn.execute(
                "INSERT INTO lab_orders"
                " (patient_id, lab_name, work_type, tooth, due_date,"
                "  cost_cents) VALUES (?, ?, ?, ?, ?, ?)",
                (patient["id"],) + values)
            return int(cursor.lastrowid)

    def get_lab_order(self, lab_order_id: int) -> dict:
        return self._fetch_one(
            "lab_orders",
            domain.validate_id(lab_order_id, "lab_order_id"),
            "lab order",
        )

    def set_lab_status(self, lab_order_id: int, status: str) -> dict:
        """Advance a lab order: ordered -> sent -> received -> fitted.

        Cancelling is allowed from any non-fitted, non-cancelled state
        (ordered, sent or received). Steps cannot be skipped and
        terminal states (fitted, cancelled) cannot change. Read,
        transition check and conditional update share one write
        transaction.
        """
        if not isinstance(status, str) \
                or status.strip().lower() not in LAB_STATUSES:
            raise ValidationError(
                f"invalid lab order status: {status!r} "
                f"(expected one of {', '.join(LAB_STATUSES)})")
        target = status.strip().lower()
        record_id = domain.validate_id(lab_order_id, "lab_order_id")
        with self.store.transaction():
            order = self.get_lab_order(record_id)
            if target not in _LAB_TRANSITIONS[order["status"]]:
                raise ConflictError(
                    f"cannot move lab order from {order['status']!r} "
                    f"to {target!r}")
            cursor = self.conn.execute(
                "UPDATE lab_orders SET status = ?"
                " WHERE id = ? AND status = ?",
                (target, record_id, order["status"]))
            if cursor.rowcount != 1:
                raise ConflictError(
                    f"lab order {record_id} changed concurrently")
            return self.get_lab_order(record_id)

    def list_lab_orders(
        self, status: Optional[str] = None
    ) -> list[dict]:
        clauses = ""
        params: list[object] = []
        if status is not None:
            if status not in LAB_STATUSES:
                raise ValidationError(f"invalid lab order status: {status!r}")
            clauses = " WHERE status = ?"
            params.append(status)
        rows = self.conn.execute(
            f"SELECT * FROM lab_orders{clauses} ORDER BY due_date, id",
            params,
        ).fetchall()
        return [_row_to_dict(row) for row in rows]

    # -- supplies --------------------------------------------------------

    def add_supply(
        self,
        name: str,
        unit: str = "pcs",
        quantity: int = 0,
        reorder_level: int = 0,
        unit_cost_cents: int = 0,
    ) -> int:
        """Add a supply item; names are unique case-insensitively.

        A positive opening quantity is recorded as an initial stock
        movement so the movement ledger explains the balance.
        """
        clean_name = domain.clean_text(name, "name", 120, required=True)
        clean_unit = domain.clean_text(unit, "unit", 32, required=True)
        clean_quantity = _clean_quantity(quantity, "quantity")
        clean_reorder = _clean_quantity(reorder_level, "reorder_level")
        clean_cost = domain.validate_cents(
            unit_cost_cents, "unit_cost_cents", allow_zero=True
        )
        with self.store.transaction():
            try:
                cursor = self.conn.execute(
                    "INSERT INTO supplies"
                    " (name, unit, quantity, reorder_level,"
                    "  unit_cost_cents)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (clean_name, clean_unit, clean_quantity,
                     clean_reorder, clean_cost),
                )
            except sqlite3.IntegrityError:
                raise ConflictError(
                    f"a supply named {clean_name!r} already exists"
                ) from None
            supply_id = int(cursor.lastrowid)
            if clean_quantity > 0:
                self.conn.execute(
                    "INSERT INTO supply_movements"
                    " (supply_id, delta, reason) VALUES (?, ?, ?)",
                    (supply_id, clean_quantity, "initial stock"),
                )
            return supply_id

    def get_supply(self, supply_id: int) -> dict:
        return self._fetch_one(
            "supplies", domain.validate_id(supply_id, "supply_id"), "supply"
        )

    def adjust_supply(
        self, supply_id: int, delta: int, reason: str = ""
    ) -> int:
        """Adjust stock by ``delta`` (non-zero) and return the new
        quantity. A non-empty ``reason`` is required for audit (the
        internal opening-stock movement written by :meth:`add_supply`
        is the only exemption). Stock can never go negative; every
        adjustment writes a movement row in the same transaction as
        the conditional quantity update."""
        if isinstance(delta, bool) or not isinstance(delta, int):
            raise ValidationError(
                f"delta must be an integer, got {type(delta).__name__}")
        if delta == 0:
            raise ValidationError("delta must be non-zero")
        if abs(delta) > MAX_QUANTITY:
            raise ValidationError(f"delta exceeds {MAX_QUANTITY}")
        clean_reason = domain.clean_text(
            reason, "reason", 500, required=True)
        record_id = domain.validate_id(supply_id, "supply_id")
        with self.store.transaction():
            fresh = self.get_supply(record_id)
            new_quantity = fresh["quantity"] + delta
            if new_quantity < 0:
                raise ConflictError(
                    f"insufficient stock for {fresh['name']!r}: "
                    f"have {fresh['quantity']}, adjustment {delta}")
            if new_quantity > MAX_QUANTITY:
                raise ConflictError(
                    f"stock for {fresh['name']!r} would exceed "
                    f"{MAX_QUANTITY}")
            cursor = self.conn.execute(
                "UPDATE supplies SET quantity = ?"
                " WHERE id = ? AND quantity = ?",
                (new_quantity, record_id, fresh["quantity"]))
            if cursor.rowcount != 1:
                raise ConflictError(
                    f"supply {record_id} changed concurrently")
            self.conn.execute(
                "INSERT INTO supply_movements (supply_id, delta, reason)"
                " VALUES (?, ?, ?)",
                (record_id, delta, clean_reason))
            return new_quantity

    def list_supplies(self, low_only: bool = False) -> list[dict]:
        """List supplies by name. ``low_only`` keeps items at or below
        their reorder level."""
        sql = "SELECT * FROM supplies"
        if low_only:
            sql += " WHERE quantity <= reorder_level"
        sql += " ORDER BY name COLLATE NOCASE, id"
        return [_row_to_dict(row) for row in self.conn.execute(sql)]

    def list_supply_movements(self, supply_id: int) -> list[dict]:
        supply = self.get_supply(supply_id)
        rows = self.conn.execute(
            "SELECT * FROM supply_movements WHERE supply_id = ?"
            " ORDER BY id",
            (supply["id"],),
        ).fetchall()
        return [_row_to_dict(row) for row in rows]

    # -- charges and payments --------------------------------------------

    def add_charge(
        self,
        patient_id: int,
        description: str,
        amount_cents: int,
        charge_date: str,
        visit_id: Optional[int] = None,
        plan_item_id: Optional[int] = None,
    ) -> int:
        """Charge a patient a positive amount; returns the charge id.

        A linked visit must belong to the patient; a linked plan item
        must belong to a plan of the same patient. All checks and the
        insert share one write transaction.
        """
        values = (
            domain.clean_text(description, "description", 500,
                              required=True),
            domain.validate_cents(amount_cents),
            domain.validate_date(charge_date),
        )
        with self.store.transaction():
            patient = self._require_patient(patient_id)
            clean_visit = None
            if visit_id is not None:
                visit = self._fetch_one(
                    "visits", domain.validate_id(visit_id, "visit_id"),
                    "visit")
                if visit["patient_id"] != patient["id"]:
                    raise ValidationError(
                        "visit does not belong to this patient")
                clean_visit = visit["id"]
            clean_item = None
            if plan_item_id is not None:
                item = self._require_plan_item(plan_item_id)
                plan = self._require_plan(item["plan_id"])
                if plan["patient_id"] != patient["id"]:
                    raise ValidationError(
                        "plan item does not belong to this patient")
                clean_item = item["id"]
            cursor = self.conn.execute(
                "INSERT INTO charges"
                " (patient_id, visit_id, plan_item_id, description,"
                "  amount_cents, charge_date)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (patient["id"], clean_visit, clean_item) + values)
            return int(cursor.lastrowid)

    def get_charge(self, charge_id: int) -> dict:
        return self._fetch_one(
            "charges", domain.validate_id(charge_id, "charge_id"), "charge"
        )

    def void_charge(self, charge_id: int, reason: str = "") -> dict:
        """Void a charge so it no longer counts toward the balance.

        A non-empty ``reason`` is required and stored in
        ``void_reason`` for audit. Blocked when voiding would drive
        the patient's balance negative (for example, the charge was
        already paid). Read, balance check and conditional update
        share one write transaction.
        """
        clean_reason = domain.clean_text(
            reason, "reason", 500, required=True)
        record_id = domain.validate_id(charge_id, "charge_id")
        with self.store.transaction():
            fresh = self.get_charge(record_id)
            if fresh["voided"]:
                raise ConflictError(
                    f"charge {fresh['id']} is already voided")
            balance = self.patient_balance(fresh["patient_id"])
            if balance["balance_cents"] - fresh["amount_cents"] < 0:
                raise ConflictError(
                    "voiding this charge would make the patient "
                    "balance negative; refund or adjust the payment "
                    "first")
            cursor = self.conn.execute(
                "UPDATE charges SET voided = 1, void_reason = ?"
                " WHERE id = ? AND voided = 0",
                (clean_reason, record_id))
            if cursor.rowcount != 1:
                raise ConflictError(
                    f"charge {record_id} changed concurrently")
            return self.get_charge(record_id)

    def record_payment(
        self,
        patient_id: int,
        amount_cents: int,
        payment_date: str,
        method: str = "card",
    ) -> int:
        """Record a positive payment; overpayment becomes credit."""
        values = (
            domain.validate_cents(amount_cents),
            domain.validate_date(payment_date),
            domain.clean_text(method, "method", 32,
                              required=True).lower(),
        )
        with self.store.transaction():
            patient = self._require_patient(patient_id)
            cursor = self.conn.execute(
                "INSERT INTO payments"
                " (patient_id, amount_cents, payment_date, method)"
                " VALUES (?, ?, ?, ?)",
                (patient["id"],) + values)
            return int(cursor.lastrowid)

    def patient_balance(self, patient_id: int) -> dict:
        """Return charged/paid/balance cents for a patient.

        ``balance_cents`` is positive when the patient owes the
        practice and negative when the patient is in credit. Voided
        charges are excluded.
        """
        patient = self._require_patient(patient_id)
        charged = self.conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM charges"
            " WHERE patient_id = ? AND voided = 0",
            (patient["id"],),
        ).fetchone()["total"]
        paid = self.conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM payments"
            " WHERE patient_id = ?",
            (patient["id"],),
        ).fetchone()["total"]
        return {
            "patient_id": patient["id"],
            "charged_cents": int(charged),
            "paid_cents": int(paid),
            "balance_cents": int(charged) - int(paid),
        }

    def list_charges(
        self, patient_id: Optional[int] = None
    ) -> list[dict]:
        clauses = ""
        params: list[object] = []
        if patient_id is not None:
            clauses = " WHERE patient_id = ?"
            params.append(domain.validate_id(patient_id, "patient_id"))
        rows = self.conn.execute(
            f"SELECT * FROM charges{clauses}"
            " ORDER BY charge_date, id",
            params,
        ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def list_payments(
        self, patient_id: Optional[int] = None
    ) -> list[dict]:
        clauses = ""
        params: list[object] = []
        if patient_id is not None:
            clauses = " WHERE patient_id = ?"
            params.append(domain.validate_id(patient_id, "patient_id"))
        rows = self.conn.execute(
            f"SELECT * FROM payments{clauses}"
            " ORDER BY payment_date, id",
            params,
        ).fetchall()
        return [_row_to_dict(row) for row in rows]

    # -- recalls ----------------------------------------------------------

    def set_recall(
        self, patient_id: int, recall_type: str, due_date: str
    ) -> int:
        """Set the pending recall of a type for a patient.

        ``recall_type`` must be ``checkup`` or ``hygiene``
        (case-insensitive; stored lowercase). One pending recall per
        patient+type: setting again replaces the pending due date and
        returns the same id instead of stacking a duplicate (also
        enforced by a partial unique index).
        """
        clean_type = _clean_recall_type(recall_type)
        clean_due = domain.validate_date(due_date)
        with self.store.transaction():
            patient = self._require_patient(patient_id)
            existing = self.conn.execute(
                "SELECT id FROM recalls WHERE patient_id = ?"
                " AND recall_type = ? AND status = 'pending'",
                (patient["id"], clean_type)).fetchone()
            if existing is not None:
                cursor = self.conn.execute(
                    "UPDATE recalls SET due_date = ?"
                    " WHERE id = ? AND status = 'pending'",
                    (clean_due, existing["id"]))
                if cursor.rowcount != 1:
                    raise ConflictError(
                        "recall changed concurrently")
                return int(existing["id"])
            cursor = self.conn.execute(
                "INSERT INTO recalls (patient_id, recall_type, due_date)"
                " VALUES (?, ?, ?)",
                (patient["id"], clean_type, clean_due))
            return int(cursor.lastrowid)

    def get_recall(self, recall_id: int) -> dict:
        return self._fetch_one(
            "recalls", domain.validate_id(recall_id, "recall_id"), "recall"
        )

    def complete_recall(
        self,
        recall_id: int,
        completed_date: str,
        next_due: Optional[str] = None,
    ) -> dict:
        """Complete a pending recall and schedule the next one.

        The next pending recall of the same type is created with
        ``next_due`` when given, else ``completed_date`` plus the
        default interval (checkup 12 months, hygiene 6 months,
        calendar months with the day clamped to the target month).
        The returned dict is the completed recall plus
        ``next_recall_id`` and ``next_due_date``. Read, conditional
        update and successor insert share one write transaction, so a
        double completion cannot create two successors.
        """
        clean_date = domain.validate_date(completed_date)
        clean_next = (None if next_due is None
                      else domain.validate_date(next_due))
        record_id = domain.validate_id(recall_id, "recall_id")
        with self.store.transaction():
            recall = self.get_recall(record_id)
            if recall["status"] != "pending":
                raise ConflictError(
                    f"recall {recall['id']} is already "
                    f"{recall['status']!r}")
            cursor = self.conn.execute(
                "UPDATE recalls SET status = 'done',"
                " completed_date = ?"
                " WHERE id = ? AND status = 'pending'",
                (clean_date, record_id))
            if cursor.rowcount != 1:
                raise ConflictError(
                    f"recall {record_id} changed concurrently")
            recall_type = recall["recall_type"]
            if clean_next is None:
                months = RECALL_INTERVAL_MONTHS.get(recall_type, 12)
                clean_next = _add_months(
                    date.fromisoformat(clean_date), months).isoformat()
            # A pending successor of the same type cannot normally
            # exist (this recall was the pending one), but legacy data
            # might hold one; replace its due date rather than fail.
            existing = self.conn.execute(
                "SELECT id FROM recalls WHERE patient_id = ?"
                " AND recall_type = ? AND status = 'pending'",
                (recall["patient_id"], recall_type)).fetchone()
            if existing is not None:
                self.conn.execute(
                    "UPDATE recalls SET due_date = ? WHERE id = ?",
                    (clean_next, existing["id"]))
                next_id = int(existing["id"])
            else:
                cursor = self.conn.execute(
                    "INSERT INTO recalls"
                    " (patient_id, recall_type, due_date)"
                    " VALUES (?, ?, ?)",
                    (recall["patient_id"], recall_type, clean_next))
                next_id = int(cursor.lastrowid)
            result = self.get_recall(record_id)
            result["next_recall_id"] = next_id
            result["next_due_date"] = clean_next
            return result

    def list_recalls(
        self,
        due_before: Optional[str] = None,
        include_done: bool = False,
    ) -> list[dict]:
        """List recalls by due date.

        ``due_before`` keeps recalls due on or before that date
        (inclusive cutoff). Completed recalls are hidden unless
        ``include_done`` is set.
        """
        clauses: list[str] = []
        params: list[object] = []
        if not include_done:
            clauses.append("status = 'pending'")
        if due_before is not None:
            clauses.append("due_date <= ?")
            params.append(domain.validate_date(due_before))
        sql = "SELECT * FROM recalls"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY due_date, id"
        return [_row_to_dict(row) for row in self.conn.execute(sql, params)]

    # -- demo seed --------------------------------------------------------

    def seed_demo(self, today: Optional[object] = None) -> dict:
        """Populate an empty practice with realistic fictional demo data.

        Creates 3 dentists, 6 patients, appointments (completed,
        scheduled, no-show), treatment plans (one item completed and
        charged), charges/payments including one arrears case and one
        credit case, a lab order, supplies including low stock, and
        recalls that are overdue, due soon and completed.

        Raises :class:`ConflictError` when patients already exist, so
        real data is never mixed with demo data. Returns row counts.
        """
        if today is None:
            base = date.today()
        elif isinstance(today, datetime):
            base = today.date()
        elif isinstance(today, date):
            base = today
        else:
            base = date.fromisoformat(domain.validate_date(today))  # type: ignore[arg-type]

        def day(offset: int) -> str:
            return (base + timedelta(days=offset)).isoformat()

        def at(offset: int, time: str) -> str:
            return f"{day(offset)}T{time}"

        with self.store.transaction():
            existing = self.conn.execute(
                "SELECT COUNT(*) AS n FROM patients"
            ).fetchone()["n"]
            if existing:
                raise ConflictError(
                    "demo data can only be seeded into an empty practice"
                )

            dr_levi = self.add_dentist(
                "Dr. Maya Levi", "General dentistry",
                "050-1000001", "maya.levi@example.com",
            )
            dr_cohen = self.add_dentist(
                "Dr. Noam Cohen", "Orthodontics",
                "050-1000002", "noam.cohen@example.com",
            )
            dr_shani = self.add_dentist(
                "Dr. Tal Shani", "Endodontics",
                "050-1000003", "tal.shani@example.com",
            )

            patients = [
                self.add_patient(
                    "Dana Levi", "050-2000001", "dana.levi@example.com",
                    "1990-04-12", allergies="Penicillin",
                ),
                self.add_patient(
                    "Yossi Cohen", "050-2000002", "yossi.cohen@example.com",
                    "1985-09-03",
                ),
                self.add_patient(
                    "Rina Azulay", "050-2000003", "rina.azulay@example.com",
                    "1978-01-25", notes="Prefers morning appointments",
                ),
                self.add_patient(
                    "Omar Haddad", "050-2000004", "omar.haddad@example.com",
                    "2001-06-17",
                ),
                self.add_patient(
                    "Yael Bar", "050-2000005", "yael.bar@example.com",
                    "1995-11-30", allergies="Latex",
                ),
                self.add_patient(
                    "Eitan Raz", "050-2000006", "eitan.raz@example.com",
                    "1969-02-14",
                ),
            ]
            dana, yossi, rina, omar, yael, eitan = patients

            # Appointments: a completed past visit, today's schedule,
            # upcoming bookings and one no-show.
            past_appt = self.book_appointment(
                dana, dr_levi, at(-7, "09:00"), at(-7, "09:45"),
                "Checkup and cleaning",
            )
            self.set_appointment_status(past_appt, "completed")
            self.book_appointment(
                yossi, dr_cohen, at(0, "10:00"), at(0, "10:30"),
                "Braces adjustment",
            )
            self.book_appointment(
                rina, dr_levi, at(0, "11:00"), at(0, "12:00"),
                "Crown preparation",
            )
            self.book_appointment(
                omar, dr_shani, at(2, "08:30"), at(2, "09:30"),
                "Root canal, second session",
            )
            self.book_appointment(
                yael, dr_levi, at(3, "13:00"), at(3, "13:30"),
                "Whitening consultation",
            )
            missed = self.book_appointment(
                eitan, dr_levi, at(-3, "15:00"), at(-3, "15:30"),
                "Filling",
            )
            self.set_appointment_status(missed, "no_show")

            # Visits tied to the completed appointment and a walk-in.
            self.record_visit(
                dana, dr_levi, day(-7),
                "Routine checkup and scale-and-polish completed.",
                diagnosis="Mild gingivitis, upper right quadrant",
                appointment_id=past_appt,
            )
            self.record_visit(
                omar, dr_shani, day(-14),
                "First root canal session; canals cleaned and dressed.",
                diagnosis="Irreversible pulpitis, tooth 36",
            )

            # Treatment plan for Rina: approved, one item already done
            # (which charges her), two still pending.
            rina_plan = self.create_treatment_plan(
                rina, dr_levi, "Crown and restorations"
            )
            exam_item = self.add_plan_item(
                rina_plan, 16, "Examination and X-rays", 25000
            )
            self.add_plan_item(
                rina_plan, 16, "Porcelain crown", 180000, surfaces="MOD"
            )
            self.add_plan_item(
                rina_plan, 26, "Composite filling", 45000, surfaces="MO"
            )
            self.approve_plan(rina_plan)
            self.complete_plan_item(exam_item, day(-5))

            # Draft plan for Omar (not yet approved).
            omar_plan = self.create_treatment_plan(
                omar, dr_shani, "Root canal completion"
            )
            self.add_plan_item(
                omar_plan, 36, "Root canal obturation", 95000
            )
            self.add_plan_item(omar_plan, 36, "Post and core", 60000)

            # Billing: Dana paid in full; Yossi is in arrears (old
            # charge, only partly paid); Yael overpaid and is in credit.
            self.add_charge(dana, "Checkup and cleaning", 30000, day(-7))
            self.record_payment(dana, 30000, day(-7), method="card")
            self.add_charge(yossi, "Orthodontic treatment, stage 1",
                            240000, day(-60))
            self.record_payment(yossi, 80000, day(-45), method="transfer")
            self.add_charge(yael, "Whitening consultation", 15000, day(-2))
            self.record_payment(yael, 20000, day(-2), method="cash")

            # Lab work for Rina's crown, already sent to the lab.
            lab_id = self.create_lab_order(
                rina, "BrightLab Dental", "Porcelain crown",
                day(6), cost_cents=55000, tooth=16,
            )
            self.set_lab_status(lab_id, "sent")
            self.create_lab_order(
                eitan, "BrightLab Dental", "Night guard",
                day(10), cost_cents=20000,
            )

            # Supplies, two of them at/below reorder level.
            self.add_supply("Nitrile gloves (box)", "box", 24, 6, 3200)
            self.add_supply("Composite resin A2", "syringe", 2, 4, 8500)
            self.add_supply("Local anesthetic cartridges", "pcs",
                            8, 20, 450)
            self.add_supply("Sterilization pouches", "pack", 15, 5, 1900)
            self.add_supply("Impression material", "kit", 3, 2, 12000)

            # Recalls: one overdue, one due soon, one done whose
            # completion scheduled the next checkup a year out.
            self.set_recall(eitan, "checkup", day(-12))
            self.set_recall(dana, "hygiene", day(4))
            done_recall = self.set_recall(yossi, "checkup", day(-20))
            self.complete_recall(done_recall, day(-18))

            counts = {}
            for key, table in (
                ("dentists", "dentists"),
                ("patients", "patients"),
                ("appointments", "appointments"),
                ("treatment_plans", "treatment_plans"),
                ("plan_items", "plan_items"),
                ("visits", "visits"),
                ("lab_orders", "lab_orders"),
                ("supplies", "supplies"),
                ("charges", "charges"),
                ("payments", "payments"),
                ("recalls", "recalls"),
            ):
                counts[key] = int(
                    self.conn.execute(
                        f"SELECT COUNT(*) AS n FROM {table}"
                    ).fetchone()["n"]
                )
            return counts
