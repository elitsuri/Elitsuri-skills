"""Business logic for ConstructionDesk Pro.

:class:`ConstructionService` wraps a
:class:`~constructiondesk.store.Store` and is the only write path
into the database. Every method validates its inputs (raising
:class:`ValidationError`), checks referenced records exist (raising
:class:`NotFoundError`) and enforces state rules (raising
:class:`ConflictError`).

Conventions used across the whole API:

* Money is integer cents; material quantities are integer
  milli-units in stored/computed fields (``*_milli``), while quantity
  inputs are decimal strings such as ``"12.5"``.
* Dates are ISO ``YYYY-MM-DD`` strings; optional dates are ``""``
  when unset.
* Methods return plain dicts (or lists of dicts), never sqlite rows
  and never bare ids; a created record's id is ``result["id"]``.
* Every status transition runs inside a ``BEGIN IMMEDIATE``
  transaction and uses a conditional ``UPDATE ... WHERE status = ?``
  so two writers cannot both win the same transition.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, timedelta
from typing import Optional

from . import domain
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store

PROJECT_STATUSES = ("planned", "active", "on_hold", "completed", "cancelled")
TASK_STATUSES = ("pending", "in_progress", "done", "blocked", "cancelled")
SUBCONTRACT_STATUSES = ("draft", "active", "completed", "cancelled")
CHANGE_ORDER_STATUSES = ("draft", "submitted", "approved", "rejected")
INVOICE_STATUSES = ("unpaid", "partially_paid", "paid", "void")
SAFETY_RESULTS = ("pass", "fail", "na")

MAX_CREW_COUNT = 10_000

_PROJECT_TRANSITIONS = {
    "planned": ("active", "on_hold", "cancelled"),
    "active": ("on_hold", "completed", "cancelled"),
    "on_hold": ("active", "cancelled"),
    "completed": (),
    "cancelled": (),
}
_SUBCONTRACT_TRANSITIONS = {
    "draft": ("active", "cancelled"),
    "active": ("completed", "cancelled"),
    "completed": (),
    "cancelled": (),
}
_CHANGE_ORDER_TRANSITIONS = {
    "draft": ("submitted", "rejected"),
    "submitted": ("approved", "rejected"),
    "approved": (),
    "rejected": (),
}

# Accepted aliases when filtering invoices by status.
_INVOICE_STATUS_ALIASES = {
    "open": ("unpaid", "partially_paid"),
    "outstanding": ("unpaid", "partially_paid"),
    "partial": ("partially_paid",),
    "voided": ("void",),
}

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_RE = re.compile(r"^[+()\-.\s\d]+$")


def _clean_email(value: object) -> str:
    """Trim, validate and casefold an email for storage."""
    email = domain.clean_text(
        value, "email", required=False, max_len=254
    ).casefold()
    if email and not _EMAIL_RE.match(email):
        raise ValidationError(f"invalid email address: {email!r}")
    return email


def _clean_phone(value: object) -> str:
    phone = domain.clean_text(value, "phone", required=False, max_len=40)
    if phone and not _PHONE_RE.match(phone):
        raise ValidationError(f"invalid phone number: {phone!r}")
    return phone


def _optional_date(value: object, field: str) -> str:
    """Validate an optional date; ``None``/``""`` become ``""``."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    try:
        return domain.validate_date(value)
    except ValidationError as exc:
        raise ValidationError(f"{field}: {exc}") from None


def _required_date(value: object, field: str) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValidationError(f"{field} is required")
    try:
        return domain.validate_date(value)
    except ValidationError as exc:
        raise ValidationError(f"{field}: {exc}") from None


def _check_date_order(start: str, end: str, start_field: str,
                      end_field: str) -> None:
    if start and end and end < start:
        raise ValidationError(
            f"{end_field} ({end}) must not be before "
            f"{start_field} ({start})"
        )


def _clean_status(value: object, allowed: tuple, label: str) -> str:
    """Normalize a status input (``"in-progress"`` -> ``"in_progress"``,
    case-insensitive); reject anything outside the enum."""
    if isinstance(value, str):
        normalized = value.strip().lower().replace("-", "_").replace(" ", "_")
        if normalized in allowed:
            return normalized
    raise ValidationError(
        f"invalid {label} status: {value!r} "
        f"(expected one of {', '.join(allowed)})"
    )


def _clean_bool(value: object, field: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValidationError(f"{field} must be a boolean, got {value!r}")


def _row_to_dict(row: sqlite3.Row) -> dict:
    result = dict(row)
    for key in ("milestone", "voided", "resolved"):
        if key in result:
            result[key] = bool(result[key])
    return result


class ConstructionService:
    """All contractor operations, bound to one :class:`Store`."""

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

    def _require(self, table: str, value: object, field: str,
                 label: str) -> dict:
        return self._fetch_one(
            table, domain.validate_id(value, field), label
        )

    def _require_client(self, client_id: object) -> dict:
        return self._require("clients", client_id, "client_id", "client")

    def _require_project(self, project_id: object) -> dict:
        return self._require("projects", project_id, "project_id", "project")

    @staticmethod
    def _require_project_open(project: dict, what: str) -> None:
        """Reject new records on a completed/cancelled project.

        Completed and cancelled are terminal for operations: no new
        tasks, budget lines, materials, expenses, subcontracts,
        change orders, safety checks or daily logs may be added.
        Settling up stays possible: a completed project may still be
        invoiced (final billing) and paid, safety checks may still be
        resolved, records may still be voided, and already-planned
        materials may still be received/used.  A cancelled project
        may not be invoiced at all (see ``add_invoice``), though
        payments against its existing invoices remain recordable.
        """
        if project["status"] in ("completed", "cancelled"):
            raise ConflictError(
                f"cannot add {what} to a {project['status']} project")

    def _transition(self, table: str, record: dict, new_status: str,
                    transitions: dict, label: str) -> dict:
        """Conditionally move ``record`` to ``new_status``.

        Must be called inside a transaction. The UPDATE only matches
        while the row still holds the status we read, so a concurrent
        transition makes this one fail with :class:`ConflictError`
        instead of silently overwriting it.
        """
        current = record["status"]
        if new_status not in transitions.get(current, ()):
            raise ConflictError(
                f"cannot move {label} {record['id']} from "
                f"{current!r} to {new_status!r}"
            )
        cursor = self.conn.execute(
            f"UPDATE {table} SET status = ? WHERE id = ? AND status = ?",
            (new_status, record["id"], current),
        )
        if cursor.rowcount != 1:
            raise ConflictError(
                f"{label} {record['id']} changed concurrently; retry"
            )
        return self._fetch_one(table, record["id"], label)

    def _list(self, sql: str, params: tuple = ()) -> list[dict]:
        with self.store.lock:
            rows = self.conn.execute(sql, params).fetchall()
        return [_row_to_dict(row) for row in rows]

    # -- clients ---------------------------------------------------------

    def add_client(self, name: str, contact: str = "", email: str = "",
                   phone: str = "", address: str = "") -> dict:
        """Add a client and return the created record."""
        values = (
            domain.clean_text(name, "name", max_len=160),
            domain.clean_text(contact, "contact", required=False,
                              max_len=160),
            _clean_email(email),
            _clean_phone(phone),
            domain.clean_text(address, "address", required=False,
                              max_len=300),
        )
        with self.store.transaction():
            cursor = self.conn.execute(
                "INSERT INTO clients (name, contact, email, phone, address)"
                " VALUES (?, ?, ?, ?, ?)", values)
            return self._fetch_one("clients", int(cursor.lastrowid), "client")

    def get_client(self, client_id: int) -> dict:
        with self.store.lock:
            return self._require_client(client_id)

    def list_clients(self, search: str = "") -> list[dict]:
        """List clients ordered by name; ``search`` matches a
        case-insensitive substring of name, contact, email, phone or
        address."""
        term = domain.clean_text(search, "search", required=False,
                                 max_len=200)
        if not term:
            return self._list(
                "SELECT * FROM clients"
                " ORDER BY name COLLATE NOCASE, id")
        escaped = (term.replace("\\", "\\\\").replace("%", "\\%")
                   .replace("_", "\\_"))
        pattern = f"%{escaped}%"
        return self._list(
            "SELECT * FROM clients WHERE"
            " name LIKE ? ESCAPE '\\' COLLATE NOCASE"
            " OR contact LIKE ? ESCAPE '\\' COLLATE NOCASE"
            " OR email LIKE ? ESCAPE '\\' COLLATE NOCASE"
            " OR phone LIKE ? ESCAPE '\\'"
            " OR address LIKE ? ESCAPE '\\' COLLATE NOCASE"
            " ORDER BY name COLLATE NOCASE, id",
            (pattern,) * 5)

    # -- projects --------------------------------------------------------

    def add_project(self, client_id: int, name: str, site_address: str = "",
                    contract_cents: int = 0, start_date: str = "",
                    end_date: str = "", manager: str = "") -> dict:
        """Add a project (status ``planned``) and return the record.

        ``contract_cents`` may be zero (e.g. time-and-materials) but
        never negative. When both dates are given, ``end_date`` must
        not be before ``start_date``.
        """
        clean_name = domain.clean_text(name, "name", max_len=200)
        clean_site = domain.clean_text(site_address, "site_address",
                                       required=False, max_len=300)
        clean_contract = domain.validate_cents(
            contract_cents, "contract_cents", allow_zero=True)
        clean_start = _optional_date(start_date, "start_date")
        clean_end = _optional_date(end_date, "end_date")
        _check_date_order(clean_start, clean_end, "start_date", "end_date")
        clean_manager = domain.clean_text(manager, "manager",
                                          required=False, max_len=160)
        with self.store.transaction():
            client = self._require_client(client_id)
            cursor = self.conn.execute(
                "INSERT INTO projects (client_id, name, site_address,"
                " contract_cents, start_date, end_date, manager, status)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'planned')",
                (client["id"], clean_name, clean_site, clean_contract,
                 clean_start, clean_end, clean_manager))
            return self._fetch_one("projects", int(cursor.lastrowid),
                                   "project")

    def get_project(self, project_id: int) -> dict:
        with self.store.lock:
            return self._require_project(project_id)

    def list_projects(self, status: Optional[str] = None,
                      client_id: Optional[int] = None) -> list[dict]:
        """List projects, optionally filtered by status and/or client.
        Filtering by a client that does not exist yields an empty list."""
        clauses, params = [], []
        if status is not None and status != "":
            clauses.append("status = ?")
            params.append(_clean_status(status, PROJECT_STATUSES, "project"))
        if client_id is not None:
            clauses.append("client_id = ?")
            params.append(domain.validate_id(client_id, "client_id"))
        sql = "SELECT * FROM projects"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        return self._list(sql, tuple(params))

    def set_project_status(self, project_id: int, status: str) -> dict:
        """Move a project through its lifecycle and return it.

        planned -> active/on_hold/cancelled; active ->
        on_hold/completed/cancelled; on_hold -> active/cancelled.
        Completed and cancelled are terminal.
        """
        new_status = _clean_status(status, PROJECT_STATUSES, "project")
        with self.store.transaction():
            project = self._require_project(project_id)
            return self._transition("projects", project, new_status,
                                    _PROJECT_TRANSITIONS, "project")

    # -- budget lines ----------------------------------------------------

    def add_budget_line(self, project_id: int, category: str,
                        planned_cents: int, notes: str = "") -> dict:
        clean_category = domain.clean_text(category, "category", max_len=120)
        clean_planned = domain.validate_cents(
            planned_cents, "planned_cents", allow_zero=True)
        clean_notes = domain.clean_text(notes, "notes", required=False,
                                        max_len=1000)
        with self.store.transaction():
            project = self._require_project(project_id)
            self._require_project_open(project, "a budget line")
            cursor = self.conn.execute(
                "INSERT INTO budget_lines"
                " (project_id, category, planned_cents, notes)"
                " VALUES (?, ?, ?, ?)",
                (project["id"], clean_category, clean_planned, clean_notes))
            return self._fetch_one("budget_lines", int(cursor.lastrowid),
                                   "budget line")

    def list_budget_lines(self, project_id: int) -> list[dict]:
        pid = domain.validate_id(project_id, "project_id")
        return self._list(
            "SELECT * FROM budget_lines WHERE project_id = ? ORDER BY id",
            (pid,))

    # -- tasks -----------------------------------------------------------

    def add_task(self, project_id: int, title: str, due_date: str = "",
                 assignee: str = "", milestone: bool = False,
                 depends_on_id: Optional[int] = None) -> dict:
        """Add a task (status ``pending``, progress 0).

        ``depends_on_id`` must reference another task of the same
        project; dependency cycles are rejected.
        """
        clean_title = domain.clean_text(title, "title", max_len=240)
        clean_due = _optional_date(due_date, "due_date")
        clean_assignee = domain.clean_text(assignee, "assignee",
                                           required=False, max_len=160)
        clean_milestone = _clean_bool(milestone, "milestone")
        with self.store.transaction():
            project = self._require_project(project_id)
            self._require_project_open(project, "a task")
            dependency_id = None
            if depends_on_id is not None:
                dependency = self._require(
                    "tasks", depends_on_id, "depends_on_id", "task")
                if dependency["project_id"] != project["id"]:
                    raise ValidationError(
                        "depends_on_id must belong to the same project")
                dependency_id = dependency["id"]
                # Walk the predecessor chain: a new task cannot close
                # a cycle (nothing points at it yet), but an already
                # corrupt chain is refused rather than extended.
                seen = {dependency_id}
                cursor_id = dependency["depends_on_id"]
                while cursor_id is not None:
                    if cursor_id in seen:
                        raise ConflictError(
                            "dependency chain contains a cycle")
                    seen.add(cursor_id)
                    row = self.conn.execute(
                        "SELECT depends_on_id FROM tasks WHERE id = ?",
                        (cursor_id,)).fetchone()
                    if row is None:
                        break
                    cursor_id = row[0]
            cursor = self.conn.execute(
                "INSERT INTO tasks (project_id, title, due_date, assignee,"
                " milestone, depends_on_id, status, progress_percent)"
                " VALUES (?, ?, ?, ?, ?, ?, 'pending', 0)",
                (project["id"], clean_title, clean_due, clean_assignee,
                 int(clean_milestone), dependency_id))
            return self._fetch_one("tasks", int(cursor.lastrowid), "task")

    def get_task(self, task_id: int) -> dict:
        with self.store.lock:
            return self._require("tasks", task_id, "task_id", "task")

    def list_tasks(self, project_id: Optional[int] = None,
                   status: Optional[str] = None) -> list[dict]:
        clauses, params = [], []
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(domain.validate_id(project_id, "project_id"))
        if status is not None and status != "":
            clauses.append("status = ?")
            params.append(_clean_status(status, TASK_STATUSES, "task"))
        sql = "SELECT * FROM tasks"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY (due_date = ''), due_date, id"
        return self._list(sql, tuple(params))

    def set_task_progress(self, task_id: int, progress_percent: int,
                          status: Optional[str] = None) -> dict:
        """Update a task's progress (and optionally its status).

        Rules: progress 100 means ``done`` and ``done`` means progress
        100; ``pending`` means progress 0; without an explicit status,
        positive progress moves a pending/blocked task to
        ``in_progress`` and dropping a done task below 100 reopens it.
        A task cannot start (``in_progress``/``done``, or ``blocked``
        with progress > 0) while its dependency is not ``done``;
        ``blocked``/``pending`` at progress 0 and cancelling are
        always allowed while waiting on a dependency.  Reopening or
        cancelling a task whose dependent has already started
        (``in_progress``/``done``, or ``blocked`` with progress > 0)
        conflicts.  Cancelled tasks are terminal.
        """
        progress = domain.validate_percent(progress_percent)
        explicit = None
        if status is not None and status != "":
            explicit = _clean_status(status, TASK_STATUSES, "task")
        if explicit == "done":
            progress = 100
        elif progress == 100:
            if explicit is not None:
                raise ValidationError(
                    "progress 100 implies status 'done', "
                    f"not {explicit!r}")
            explicit = "done"
        if explicit == "pending" and progress > 0:
            raise ValidationError(
                "a pending task must have progress 0; use "
                "'in_progress' or 'blocked' for started work")
        with self.store.transaction():
            task = self._require("tasks", task_id, "task_id", "task")
            current = task["status"]
            if current == "cancelled":
                raise ConflictError(
                    f"task {task['id']} is cancelled and cannot change")
            if explicit is not None:
                new_status = explicit
            elif progress > 0:
                new_status = "in_progress"
            elif current == "done":
                new_status = "pending"
            else:
                new_status = current
            if new_status == "cancelled":
                progress = task["progress_percent"]
            # A dependent that already started relies on this task
            # staying done; reopening/cancelling it would strand the
            # dependent in an impossible state.
            reopening = (
                new_status == "cancelled"
                or (current == "done" and new_status != "done")
                or (current == "in_progress" and new_status == "pending"))
            if reopening:
                dependent = self.conn.execute(
                    "SELECT id, status FROM tasks"
                    " WHERE depends_on_id = ? AND (status IN"
                    " ('in_progress', 'done')"
                    " OR (status = 'blocked' AND progress_percent > 0))"
                    " ORDER BY id LIMIT 1", (task["id"],)).fetchone()
                if dependent is not None:
                    raise ConflictError(
                        f"task {task['id']} cannot be reopened or "
                        f"cancelled: dependent task {dependent[0]} is "
                        f"already {dependent[1]!r}")
            starting = new_status in ("in_progress", "done") or (
                new_status == "blocked" and progress > 0)
            if starting and task["depends_on_id"] is not None:
                dependency = self._fetch_one(
                    "tasks", task["depends_on_id"], "task")
                if dependency["status"] != "done":
                    raise ConflictError(
                        f"task {task['id']} depends on task "
                        f"{dependency['id']} which is "
                        f"{dependency['status']!r}, not 'done'")
            cursor = self.conn.execute(
                "UPDATE tasks SET status = ?, progress_percent = ?"
                " WHERE id = ? AND status = ?",
                (new_status, progress, task["id"], current))
            if cursor.rowcount != 1:
                raise ConflictError(
                    f"task {task['id']} changed concurrently; retry")
            return self._fetch_one("tasks", task["id"], "task")

    # -- subcontractors and subcontracts ---------------------------------

    def add_subcontractor(self, name: str, trade: str = "",
                          contact: str = "", email: str = "",
                          phone: str = "") -> dict:
        values = (
            domain.clean_text(name, "name", max_len=160),
            domain.clean_text(trade, "trade", required=False, max_len=120),
            domain.clean_text(contact, "contact", required=False,
                              max_len=160),
            _clean_email(email),
            _clean_phone(phone),
        )
        with self.store.transaction():
            cursor = self.conn.execute(
                "INSERT INTO subcontractors"
                " (name, trade, contact, email, phone)"
                " VALUES (?, ?, ?, ?, ?)", values)
            return self._fetch_one("subcontractors",
                                   int(cursor.lastrowid), "subcontractor")

    def get_subcontractor(self, subcontractor_id: int) -> dict:
        with self.store.lock:
            return self._require("subcontractors", subcontractor_id,
                                 "subcontractor_id", "subcontractor")

    def list_subcontractors(self) -> list[dict]:
        return self._list(
            "SELECT * FROM subcontractors"
            " ORDER BY name COLLATE NOCASE, id")

    def add_subcontract(self, project_id: int, subcontractor_id: int,
                        trade: str, agreed_cents: int,
                        start_date: str = "", end_date: str = "") -> dict:
        """Add a subcontract (status ``draft``) and return it."""
        clean_trade = domain.clean_text(trade, "trade", max_len=120)
        clean_agreed = domain.validate_cents(
            agreed_cents, "agreed_cents", allow_zero=True)
        clean_start = _optional_date(start_date, "start_date")
        clean_end = _optional_date(end_date, "end_date")
        _check_date_order(clean_start, clean_end, "start_date", "end_date")
        with self.store.transaction():
            project = self._require_project(project_id)
            self._require_project_open(project, "a subcontract")
            subcontractor = self._require(
                "subcontractors", subcontractor_id,
                "subcontractor_id", "subcontractor")
            cursor = self.conn.execute(
                "INSERT INTO subcontracts (project_id, subcontractor_id,"
                " trade, agreed_cents, start_date, end_date, status)"
                " VALUES (?, ?, ?, ?, ?, ?, 'draft')",
                (project["id"], subcontractor["id"], clean_trade,
                 clean_agreed, clean_start, clean_end))
            return self._fetch_one("subcontracts", int(cursor.lastrowid),
                                   "subcontract")

    def list_subcontracts(self, project_id: Optional[int] = None,
                          ) -> list[dict]:
        if project_id is None:
            return self._list("SELECT * FROM subcontracts ORDER BY id")
        pid = domain.validate_id(project_id, "project_id")
        return self._list(
            "SELECT * FROM subcontracts WHERE project_id = ? ORDER BY id",
            (pid,))

    def set_subcontract_status(self, subcontract_id: int,
                               status: str) -> dict:
        """draft -> active/cancelled; active -> completed/cancelled.
        Completed and cancelled are terminal."""
        new_status = _clean_status(status, SUBCONTRACT_STATUSES,
                                   "subcontract")
        with self.store.transaction():
            subcontract = self._require(
                "subcontracts", subcontract_id,
                "subcontract_id", "subcontract")
            return self._transition("subcontracts", subcontract, new_status,
                                    _SUBCONTRACT_TRANSITIONS, "subcontract")

    # -- materials ---------------------------------------------------------

    def _material_dict(self, record: dict) -> dict:
        """Enrich a material row with computed quantity/cost fields."""
        planned = record["planned_qty_milli"]
        received = record["received_qty_milli"]
        used = record["used_qty_milli"]
        record = dict(record)
        record["on_hand_milli"] = received - used
        record["on_hand_qty_milli"] = record["on_hand_milli"]
        record["shortage_milli"] = max(planned - received, 0)
        record["shortage_qty_milli"] = record["shortage_milli"]
        # Round half up to whole cents.
        record["planned_cost_cents"] = (
            planned * record["unit_cost_cents"] + 500) // 1000
        record["planned_qty"] = domain.format_milli(planned)
        record["received_qty"] = domain.format_milli(received)
        record["used_qty"] = domain.format_milli(used)
        record["on_hand"] = domain.format_milli(received - used)
        record["shortage"] = domain.format_milli(record["shortage_milli"])
        return record

    def add_material(self, project_id: int, name: str, unit: str,
                     planned_qty: object, unit_cost_cents: int,
                     supplier: str = "") -> dict:
        """Add a planned material and return it with computed fields.

        ``planned_qty`` is a decimal string (or int/Decimal) with at
        most three decimal places, stored as integer milli-units.
        """
        clean_name = domain.clean_text(name, "name", max_len=200)
        clean_unit = domain.clean_text(unit, "unit", max_len=40)
        planned_milli = domain.parse_qty_to_milli(planned_qty, "planned_qty")
        clean_cost = domain.validate_cents(
            unit_cost_cents, "unit_cost_cents", allow_zero=True)
        if planned_milli * clean_cost > domain.MAX_CENTS * 1000:
            raise ValidationError(
                "planned material cost exceeds the maximum amount")
        clean_supplier = domain.clean_text(supplier, "supplier",
                                           required=False, max_len=160)
        with self.store.transaction():
            project = self._require_project(project_id)
            self._require_project_open(project, "a material")
            cursor = self.conn.execute(
                "INSERT INTO materials (project_id, name, unit,"
                " planned_qty_milli, unit_cost_cents, supplier)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (project["id"], clean_name, clean_unit, planned_milli,
                 clean_cost, clean_supplier))
            return self._material_dict(self._fetch_one(
                "materials", int(cursor.lastrowid), "material"))

    def get_material(self, material_id: int) -> dict:
        with self.store.lock:
            return self._material_dict(self._require(
                "materials", material_id, "material_id", "material"))

    def list_materials(self, project_id: Optional[int] = None,
                       low_only: bool = False) -> list[dict]:
        """List materials with computed fields. ``low_only`` keeps only
        materials whose received quantity is still below plan
        (``shortage_milli > 0``)."""
        low = _clean_bool(low_only, "low_only")
        clauses, params = [], []
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(domain.validate_id(project_id, "project_id"))
        if low:
            clauses.append("received_qty_milli < planned_qty_milli")
        sql = "SELECT * FROM materials"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY name COLLATE NOCASE, id"
        return [self._material_dict(row) for row in self._list(sql,
                                                                tuple(params))]

    def receive_material(self, material_id: int, qty: object) -> dict:
        """Record a delivery of ``qty`` units; returns the material."""
        milli = domain.parse_qty_to_milli(qty, "qty")
        mid = domain.validate_id(material_id, "material_id")
        with self.store.transaction():
            material = self._fetch_one("materials", mid, "material")
            if material["received_qty_milli"] + milli > domain.MAX_QTY_MILLI:
                raise ConflictError(
                    "received quantity would exceed the maximum")
            cursor = self.conn.execute(
                "UPDATE materials"
                " SET received_qty_milli = received_qty_milli + ?"
                " WHERE id = ? AND received_qty_milli + ? <= ?",
                (milli, mid, milli, domain.MAX_QTY_MILLI))
            if cursor.rowcount != 1:
                raise ConflictError(
                    f"material {mid} changed concurrently; retry")
            return self._material_dict(
                self._fetch_one("materials", mid, "material"))

    def use_material(self, material_id: int, qty: object) -> dict:
        """Record consumption of ``qty`` units. Using more than the
        on-hand quantity (received minus already used) conflicts."""
        milli = domain.parse_qty_to_milli(qty, "qty")
        mid = domain.validate_id(material_id, "material_id")
        with self.store.transaction():
            self._fetch_one("materials", mid, "material")
            cursor = self.conn.execute(
                "UPDATE materials"
                " SET used_qty_milli = used_qty_milli + ?"
                " WHERE id = ?"
                "   AND received_qty_milli - used_qty_milli >= ?",
                (milli, mid, milli))
            if cursor.rowcount != 1:
                raise ConflictError(
                    f"material {mid} does not have "
                    f"{domain.format_milli(milli)} units on hand")
            return self._material_dict(
                self._fetch_one("materials", mid, "material"))

    # -- expenses ----------------------------------------------------------

    def add_expense(self, project_id: int, category: str,
                    amount_cents: int, expense_date: str, vendor: str = "",
                    budget_line_id: Optional[int] = None,
                    notes: str = "") -> dict:
        """Add an expense. A given ``budget_line_id`` must belong to
        the same project."""
        clean_category = domain.clean_text(category, "category", max_len=120)
        clean_amount = domain.validate_cents(amount_cents, "amount_cents")
        clean_date = _required_date(expense_date, "expense_date")
        clean_vendor = domain.clean_text(vendor, "vendor", required=False,
                                         max_len=160)
        clean_notes = domain.clean_text(notes, "notes", required=False,
                                        max_len=1000)
        with self.store.transaction():
            project = self._require_project(project_id)
            self._require_project_open(project, "an expense")
            line_id = None
            if budget_line_id is not None:
                line = self._require("budget_lines", budget_line_id,
                                     "budget_line_id", "budget line")
                if line["project_id"] != project["id"]:
                    raise ValidationError(
                        "budget_line_id must belong to the same project")
                line_id = line["id"]
            cursor = self.conn.execute(
                "INSERT INTO expenses (project_id, budget_line_id, category,"
                " amount_cents, expense_date, vendor, notes)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (project["id"], line_id, clean_category, clean_amount,
                 clean_date, clean_vendor, clean_notes))
            return self._fetch_one("expenses", int(cursor.lastrowid),
                                   "expense")

    def list_expenses(self, project_id: Optional[int] = None) -> list[dict]:
        if project_id is None:
            return self._list(
                "SELECT * FROM expenses ORDER BY expense_date, id")
        pid = domain.validate_id(project_id, "project_id")
        return self._list(
            "SELECT * FROM expenses WHERE project_id = ?"
            " ORDER BY expense_date, id", (pid,))

    def void_expense(self, expense_id: int, reason: str) -> dict:
        """Void an expense (reason required). Voided expenses are
        excluded from every total; voiding twice conflicts."""
        clean_reason = domain.clean_text(reason, "reason", max_len=500)
        eid = domain.validate_id(expense_id, "expense_id")
        with self.store.transaction():
            self._fetch_one("expenses", eid, "expense")
            cursor = self.conn.execute(
                "UPDATE expenses SET voided = 1, void_reason = ?"
                " WHERE id = ? AND voided = 0", (clean_reason, eid))
            if cursor.rowcount != 1:
                raise ConflictError(f"expense {eid} is already voided")
            return self._fetch_one("expenses", eid, "expense")

    # -- change orders -----------------------------------------------------

    def add_change_order(self, project_id: int, title: str,
                         amount_cents: int, description: str = "") -> dict:
        """Add a change order (status ``draft``). The amount is signed
        and must be non-zero; negative orders reduce the contract."""
        clean_title = domain.clean_text(title, "title", max_len=240)
        clean_amount = domain.validate_cents(
            amount_cents, "amount_cents", allow_negative=True)
        clean_description = domain.clean_text(
            description, "description", required=False, max_len=2000)
        with self.store.transaction():
            project = self._require_project(project_id)
            self._require_project_open(project, "a change order")
            cursor = self.conn.execute(
                "INSERT INTO change_orders"
                " (project_id, title, amount_cents, description, status)"
                " VALUES (?, ?, ?, ?, 'draft')",
                (project["id"], clean_title, clean_amount,
                 clean_description))
            return self._fetch_one("change_orders", int(cursor.lastrowid),
                                   "change order")

    def list_change_orders(self, project_id: Optional[int] = None,
                           status: Optional[str] = None) -> list[dict]:
        clauses, params = [], []
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(domain.validate_id(project_id, "project_id"))
        if status is not None and status != "":
            clauses.append("status = ?")
            params.append(_clean_status(status, CHANGE_ORDER_STATUSES,
                                        "change order"))
        sql = "SELECT * FROM change_orders"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        return self._list(sql, tuple(params))

    def _revised_contract_cents(self, project: dict) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) AS total"
            " FROM change_orders WHERE project_id = ? AND status = 'approved'",
            (project["id"],)).fetchone()
        return int(project["contract_cents"]) + int(row[0])

    def revised_contract_cents(self, project_id: int) -> int:
        """Contract value plus all approved change orders."""
        with self.store.lock:
            project = self._require_project(project_id)
            return self._revised_contract_cents(project)

    def set_change_order_status(self, change_order_id: int,
                                status: str) -> dict:
        """draft -> submitted/rejected; submitted -> approved/rejected.

        Approved and rejected are terminal, so an order can never be
        approved twice. Approval conflicts when it would drive the
        revised contract below zero or below what has already been
        invoiced, and when the project is cancelled.
        """
        new_status = _clean_status(status, CHANGE_ORDER_STATUSES,
                                   "change order")
        with self.store.transaction():
            order = self._require("change_orders", change_order_id,
                                  "change_order_id", "change order")
            if new_status == "approved":
                if order["status"] != "submitted":
                    raise ConflictError(
                        f"cannot move change order {order['id']} from "
                        f"{order['status']!r} to 'approved'")
                project = self._require_project(order["project_id"])
                if project["status"] in ("completed", "cancelled"):
                    raise ConflictError(
                        "cannot approve a change order on a "
                        f"{project['status']} project")
                revised_after = (self._revised_contract_cents(project)
                                 + order["amount_cents"])
                if revised_after < 0:
                    raise ConflictError(
                        "approving this change order would make the "
                        "revised contract negative")
                invoiced = self._invoiced_cents(project["id"])
                if revised_after < invoiced:
                    raise ConflictError(
                        "approving this change order would drop the "
                        "revised contract below the amount already "
                        "invoiced")
            return self._transition("change_orders", order, new_status,
                                    _CHANGE_ORDER_TRANSITIONS,
                                    "change order")

    # -- invoices and payments ---------------------------------------------

    def _invoiced_cents(self, project_id: int) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM invoices"
            " WHERE project_id = ? AND status <> 'void'",
            (project_id,)).fetchone()
        return int(row[0])

    def _paid_cents(self, invoice_id: int) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM payments"
            " WHERE invoice_id = ?", (invoice_id,)).fetchone()
        return int(row[0])

    def _invoice_dict(self, record: dict) -> dict:
        record = dict(record)
        paid = self._paid_cents(record["id"])
        record["paid_cents"] = paid
        record["balance_cents"] = (
            0 if record["status"] == "void"
            else record["amount_cents"] - paid)
        record["outstanding_cents"] = record["balance_cents"]
        return record

    def add_invoice(self, project_id: int, amount_cents: int,
                    issue_date: str, due_date: str,
                    description: str = "") -> dict:
        """Issue a progress invoice with the next ``INV-####`` number.

        Cancelled projects cannot be invoiced (a completed project
        still can: final billing after handover), and the total of
        non-void invoices may never exceed the revised contract.
        Numbers are ``INV-`` plus a zero-padded sequence (minimum four
        digits, at most twelve); non-conforming legacy numbers in the
        table are ignored when computing the next sequence value.
        """
        clean_amount = domain.validate_cents(amount_cents, "amount_cents")
        clean_issue = _required_date(issue_date, "issue_date")
        clean_due = _required_date(due_date, "due_date")
        _check_date_order(clean_issue, clean_due, "issue_date", "due_date")
        clean_description = domain.clean_text(
            description, "description", required=False, max_len=1000)
        with self.store.transaction():
            project = self._require_project(project_id)
            if project["status"] == "cancelled":
                raise ConflictError("cannot invoice a cancelled project")
            revised = self._revised_contract_cents(project)
            already = self._invoiced_cents(project["id"])
            if already + clean_amount > revised:
                raise ConflictError(
                    "invoice would exceed the revised contract: "
                    f"already invoiced {already} of {revised} cents")
            for _attempt in range(5):
                highest = 0
                for (existing,) in self.conn.execute(
                        "SELECT number FROM invoices"
                        " WHERE number LIKE 'INV-%'"):
                    suffix = str(existing)[4:]
                    # Only INV-<1..12 digits> participates; a legacy
                    # or hand-edited number such as INV-9999999999999
                    # or INV-ABC must not poison the sequence (SQLite
                    # CAST would silently truncate/zero those).
                    if suffix.isdigit() and len(suffix) <= 12:
                        highest = max(highest, int(suffix))
                if highest >= 999_999_999_999:
                    raise ConflictError(
                        "invoice number sequence is exhausted")
                number = f"INV-{highest + 1:04d}"
                try:
                    cursor = self.conn.execute(
                        "INSERT INTO invoices (project_id, number,"
                        " amount_cents, issue_date, due_date,"
                        " description, status)"
                        " VALUES (?, ?, ?, ?, ?, ?, 'unpaid')",
                        (project["id"], number, clean_amount, clean_issue,
                         clean_due, clean_description))
                except sqlite3.IntegrityError:
                    continue  # recompute against the winning writer
                return self._invoice_dict(self._fetch_one(
                    "invoices", int(cursor.lastrowid), "invoice"))
            raise ConflictError(
                "could not allocate a unique invoice number; retry")

    def get_invoice(self, invoice_id: int) -> dict:
        with self.store.lock:
            return self._invoice_dict(self._require(
                "invoices", invoice_id, "invoice_id", "invoice"))

    def list_invoices(self, project_id: Optional[int] = None,
                      status: Optional[str] = None) -> list[dict]:
        """List invoices with ``paid_cents``/``balance_cents``.

        ``status`` is one of unpaid/partially_paid/paid/void; the
        aliases ``open``/``outstanding`` (unpaid + partially paid),
        ``partial`` and ``voided`` are also accepted.
        """
        clauses, params = [], []
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(domain.validate_id(project_id, "project_id"))
        if status is not None and status != "":
            if isinstance(status, str):
                key = status.strip().lower().replace("-", "_") \
                    .replace(" ", "_")
            else:
                key = ""
            if key in _INVOICE_STATUS_ALIASES:
                wanted = _INVOICE_STATUS_ALIASES[key]
            else:
                wanted = (_clean_status(status, INVOICE_STATUSES,
                                        "invoice"),)
            clauses.append(
                "status IN (%s)" % ", ".join("?" * len(wanted)))
            params.extend(wanted)
        sql = "SELECT * FROM invoices"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY issue_date, id"
        with self.store.lock:
            rows = self._list(sql, tuple(params))
            return [self._invoice_dict(row) for row in rows]

    def void_invoice(self, invoice_id: int, reason: str) -> dict:
        """Void an invoice (reason required). Only possible while no
        payments have been recorded against it."""
        clean_reason = domain.clean_text(reason, "reason", max_len=500)
        iid = domain.validate_id(invoice_id, "invoice_id")
        with self.store.transaction():
            invoice = self._fetch_one("invoices", iid, "invoice")
            if invoice["status"] == "void":
                raise ConflictError(f"invoice {iid} is already void")
            if self._paid_cents(iid) > 0:
                raise ConflictError(
                    f"invoice {iid} has payments and cannot be voided")
            cursor = self.conn.execute(
                "UPDATE invoices SET status = 'void', void_reason = ?"
                " WHERE id = ? AND status = ?",
                (clean_reason, iid, invoice["status"]))
            if cursor.rowcount != 1:
                raise ConflictError(
                    f"invoice {iid} changed concurrently; retry")
            return self._invoice_dict(self._fetch_one("invoices", iid,
                                                      "invoice"))

    def record_payment(self, invoice_id: int, amount_cents: int,
                       payment_date: str, method: str = "") -> dict:
        """Record a payment against an invoice. Overpaying (or paying
        a void invoice) conflicts. The invoice status is updated to
        ``partially_paid``/``paid`` in the same transaction, and the
        returned payment carries ``paid_cents``/``balance_cents`` and
        ``invoice_status`` for convenience."""
        clean_amount = domain.validate_cents(amount_cents, "amount_cents")
        clean_date = _required_date(payment_date, "payment_date")
        clean_method = domain.clean_text(method, "method", required=False,
                                         max_len=60)
        iid = domain.validate_id(invoice_id, "invoice_id")
        with self.store.transaction():
            invoice = self._fetch_one("invoices", iid, "invoice")
            if invoice["status"] == "void":
                raise ConflictError(f"invoice {iid} is void")
            paid_before = self._paid_cents(iid)
            if paid_before + clean_amount > invoice["amount_cents"]:
                raise ConflictError(
                    "payment would overpay invoice "
                    f"{invoice['number']}: balance is "
                    f"{invoice['amount_cents'] - paid_before} cents")
            cursor = self.conn.execute(
                "INSERT INTO payments"
                " (invoice_id, amount_cents, payment_date, method)"
                " VALUES (?, ?, ?, ?)",
                (iid, clean_amount, clean_date, clean_method))
            paid_after = paid_before + clean_amount
            new_status = ("paid" if paid_after == invoice["amount_cents"]
                          else "partially_paid")
            update = self.conn.execute(
                "UPDATE invoices SET status = ?"
                " WHERE id = ? AND status = ?",
                (new_status, iid, invoice["status"]))
            if update.rowcount != 1:
                raise ConflictError(
                    f"invoice {iid} changed concurrently; retry")
            payment = self._fetch_one("payments", int(cursor.lastrowid),
                                      "payment")
            payment["project_id"] = invoice["project_id"]
            payment["paid_cents"] = paid_after
            payment["balance_cents"] = invoice["amount_cents"] - paid_after
            payment["invoice_status"] = new_status
            return payment

    def list_payments(self, invoice_id: Optional[int] = None,
                      project_id: Optional[int] = None) -> list[dict]:
        clauses, params = [], []
        if invoice_id is not None:
            clauses.append("payments.invoice_id = ?")
            params.append(domain.validate_id(invoice_id, "invoice_id"))
        if project_id is not None:
            clauses.append("invoices.project_id = ?")
            params.append(domain.validate_id(project_id, "project_id"))
        sql = ("SELECT payments.*, invoices.project_id AS project_id"
               " FROM payments JOIN invoices"
               " ON invoices.id = payments.invoice_id")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY payments.payment_date, payments.id"
        return self._list(sql, tuple(params))

    def invoice_balance(self, invoice_id: int) -> dict:
        """Balance summary for one invoice: amount, paid, outstanding."""
        with self.store.lock:
            invoice = self._invoice_dict(self._require(
                "invoices", invoice_id, "invoice_id", "invoice"))
        return {
            "invoice_id": invoice["id"],
            "project_id": invoice["project_id"],
            "number": invoice["number"],
            "status": invoice["status"],
            "amount_cents": invoice["amount_cents"],
            "paid_cents": invoice["paid_cents"],
            "balance_cents": invoice["balance_cents"],
            "outstanding_cents": invoice["outstanding_cents"],
        }

    def project_balance(self, project_id: int) -> dict:
        """Money summary for one project, all in integer cents.

        Voided expenses and void invoices are excluded;
        ``committed_subcontracts_cents`` counts active and completed
        subcontracts only.
        """
        with self.store.lock, self.store.read_transaction():
            project = self._require_project(project_id)
            pid = project["id"]
            revised = self._revised_contract_cents(project)
            invoiced = self._invoiced_cents(pid)
            paid = int(self.conn.execute(
                "SELECT COALESCE(SUM(payments.amount_cents), 0)"
                " FROM payments JOIN invoices"
                " ON invoices.id = payments.invoice_id"
                " WHERE invoices.project_id = ?"
                "   AND invoices.status <> 'void'", (pid,)).fetchone()[0])
            expenses = int(self.conn.execute(
                "SELECT COALESCE(SUM(amount_cents), 0) FROM expenses"
                " WHERE project_id = ? AND voided = 0", (pid,)).fetchone()[0])
            budget = int(self.conn.execute(
                "SELECT COALESCE(SUM(planned_cents), 0) FROM budget_lines"
                " WHERE project_id = ?", (pid,)).fetchone()[0])
            committed = int(self.conn.execute(
                "SELECT COALESCE(SUM(agreed_cents), 0) FROM subcontracts"
                " WHERE project_id = ?"
                "   AND status IN ('active', 'completed')",
                (pid,)).fetchone()[0])
        return {
            "project_id": pid,
            "contract_cents": project["contract_cents"],
            "revised_contract_cents": revised,
            "invoiced_cents": invoiced,
            "paid_cents": paid,
            "outstanding_cents": invoiced - paid,
            "expenses_cents": expenses,
            "budget_planned_cents": budget,
            "committed_subcontracts_cents": committed,
            "remaining_to_invoice_cents": revised - invoiced,
        }

    # -- safety checks -------------------------------------------------------

    def add_safety_check(self, project_id: int, check_date: str,
                         inspector: str, item: str, result: str,
                         corrective_due: str = "", notes: str = "") -> dict:
        """Record a safety inspection item (result pass/fail/na)."""
        clean_date = _required_date(check_date, "check_date")
        clean_inspector = domain.clean_text(inspector, "inspector",
                                            max_len=160)
        clean_item = domain.clean_text(item, "item", max_len=300)
        if isinstance(result, str) and result.strip().lower() in (
                "n/a", "n.a.", "not_applicable"):
            clean_result = "na"
        else:
            clean_result = _clean_status(result, SAFETY_RESULTS,
                                         "safety result")
        clean_due = _optional_date(corrective_due, "corrective_due")
        if clean_due and clean_due < clean_date:
            raise ValidationError(
                "corrective_due must not be before check_date")
        clean_notes = domain.clean_text(notes, "notes", required=False,
                                        max_len=1000)
        with self.store.transaction():
            project = self._require_project(project_id)
            self._require_project_open(project, "a safety check")
            cursor = self.conn.execute(
                "INSERT INTO safety_checks (project_id, check_date,"
                " inspector, item, result, corrective_due, notes)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (project["id"], clean_date, clean_inspector, clean_item,
                 clean_result, clean_due, clean_notes))
            return self._fetch_one("safety_checks", int(cursor.lastrowid),
                                   "safety check")

    def list_safety_checks(self, project_id: Optional[int] = None,
                           open_only: bool = False) -> list[dict]:
        """List safety checks. ``open_only`` keeps unresolved failures."""
        open_flag = _clean_bool(open_only, "open_only")
        clauses, params = [], []
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(domain.validate_id(project_id, "project_id"))
        if open_flag:
            clauses.append("result = 'fail' AND resolved = 0")
        sql = "SELECT * FROM safety_checks"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY check_date, id"
        return self._list(sql, tuple(params))

    def resolve_safety_check(self, safety_check_id: int,
                             resolved_date: str) -> dict:
        """Mark a failed safety check resolved. Only unresolved
        failures can be resolved, on/after the check date."""
        clean_date = _required_date(resolved_date, "resolved_date")
        sid = domain.validate_id(safety_check_id, "safety_check_id")
        with self.store.transaction():
            check = self._fetch_one("safety_checks", sid, "safety check")
            if check["result"] != "fail":
                raise ConflictError(
                    "only a failed safety check can be resolved")
            if check["resolved"]:
                raise ConflictError(
                    f"safety check {sid} is already resolved")
            if clean_date < check["check_date"]:
                raise ValidationError(
                    "resolved_date must not be before check_date")
            cursor = self.conn.execute(
                "UPDATE safety_checks SET resolved = 1, resolved_date = ?"
                " WHERE id = ? AND result = 'fail' AND resolved = 0",
                (clean_date, sid))
            if cursor.rowcount != 1:
                raise ConflictError(
                    f"safety check {sid} changed concurrently; retry")
            return self._fetch_one("safety_checks", sid, "safety check")

    # -- daily logs ----------------------------------------------------------

    def add_daily_log(self, project_id: int, log_date: str, crew_count: int,
                      weather: str = "", work_done: str = "",
                      delays: str = "") -> dict:
        clean_date = _required_date(log_date, "log_date")
        if isinstance(crew_count, bool) or not isinstance(crew_count, int):
            raise ValidationError(
                "crew_count must be an integer, got "
                f"{type(crew_count).__name__}")
        if not 0 <= crew_count <= MAX_CREW_COUNT:
            raise ValidationError(
                f"crew_count must be between 0 and {MAX_CREW_COUNT}")
        clean_weather = domain.clean_text(weather, "weather",
                                          required=False, max_len=200)
        clean_work = domain.clean_text(work_done, "work_done",
                                       required=False, max_len=2000)
        clean_delays = domain.clean_text(delays, "delays", required=False,
                                         max_len=2000)
        with self.store.transaction():
            project = self._require_project(project_id)
            self._require_project_open(project, "a daily log")
            cursor = self.conn.execute(
                "INSERT INTO daily_logs (project_id, log_date, crew_count,"
                " weather, work_done, delays) VALUES (?, ?, ?, ?, ?, ?)",
                (project["id"], clean_date, crew_count, clean_weather,
                 clean_work, clean_delays))
            return self._fetch_one("daily_logs", int(cursor.lastrowid),
                                   "daily log")

    def list_daily_logs(self, project_id: Optional[int] = None,
                        ) -> list[dict]:
        if project_id is None:
            return self._list(
                "SELECT * FROM daily_logs ORDER BY log_date, id")
        pid = domain.validate_id(project_id, "project_id")
        return self._list(
            "SELECT * FROM daily_logs WHERE project_id = ?"
            " ORDER BY log_date, id", (pid,))

    # -- demo data -------------------------------------------------------------

    def _counts(self) -> dict:
        counts = {}
        for table in ("clients", "projects", "budget_lines", "tasks",
                      "subcontractors", "subcontracts", "materials",
                      "expenses", "change_orders", "invoices", "payments",
                      "safety_checks", "daily_logs"):
            counts[table] = int(self.conn.execute(
                f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        return counts

    def seed_demo(self, today: Optional[object] = None) -> dict:
        """Populate an empty database with realistic fictional data.

        Idempotent: when clients already exist, nothing is added and
        the existing row counts are returned. Dates are relative to
        ``today`` (a date, datetime or ISO string; default: today).
        Returns a dict of row counts per table.
        """
        if today is None:
            base = date.today()
        elif isinstance(today, datetime):
            base = today.date()
        elif isinstance(today, date):
            base = today
        else:
            base = date.fromisoformat(domain.validate_date(today))

        def day(offset: int) -> str:
            return (base + timedelta(days=offset)).isoformat()

        with self.store.transaction():
            existing = self.conn.execute(
                "SELECT COUNT(*) FROM clients").fetchone()[0]
            if existing:
                return self._counts()

            harbor = self.add_client(
                "Harbor View Properties", contact="Dana Whitfield",
                email="projects@harborview.example.com",
                phone="+1-555-010-1001",
                address="12 Harbor Way, Springfield")
            meadow = self.add_client(
                "Meadowbrook Retail Group", contact="Priya Nair",
                email="build@meadowbrook.example.com",
                phone="+1-555-010-1002",
                address="480 Meadowbrook Drive, Springfield")
            okafor = self.add_client(
                "The Okafor Family", contact="Chidi Okafor",
                email="okafor.home@example.com",
                phone="+1-555-010-1003",
                address="7 Linden Court, Springfield")

            kitchen = self.add_project(
                harbor["id"], "Harbor View kitchen remodel",
                site_address="12 Harbor Way, Unit 4B",
                contract_cents=8_450_000, start_date=day(-45),
                end_date=day(30), manager="Sam Reyes")
            self.set_project_status(kitchen["id"], "active")
            storefront = self.add_project(
                meadow["id"], "Meadowbrook storefront fit-out",
                site_address="480 Meadowbrook Drive",
                contract_cents=21_000_000, start_date=day(-10),
                end_date=day(80), manager="Sam Reyes")
            self.set_project_status(storefront["id"], "active")
            extension = self.add_project(
                okafor["id"], "Linden Court rear extension",
                site_address="7 Linden Court",
                contract_cents=13_275_000, start_date=day(21),
                end_date=day(140), manager="Jo Lindqvist")
            bathroom = self.add_project(
                okafor["id"], "Linden Court bathroom refresh",
                site_address="7 Linden Court",
                contract_cents=1_890_000, start_date=day(-120),
                end_date=day(-60), manager="Jo Lindqvist")
            self.set_project_status(bathroom["id"], "active")
            self.set_project_status(bathroom["id"], "completed")

            for category, planned in (("Demolition", 420_000),
                                      ("Cabinetry", 2_650_000),
                                      ("Electrical", 780_000),
                                      ("Plumbing", 640_000),
                                      ("Finishes", 1_150_000)):
                self.add_budget_line(kitchen["id"], category, planned)
            self.add_budget_line(storefront["id"], "Glazing", 4_900_000)
            self.add_budget_line(storefront["id"], "HVAC", 2_300_000)
            self.add_budget_line(extension["id"], "Foundations", 2_850_000)

            demo = self.add_task(kitchen["id"], "Demolish existing kitchen",
                                 due_date=day(-38), assignee="Crew A")
            self.set_task_progress(demo["id"], 100)
            rough = self.add_task(
                kitchen["id"], "Rough-in plumbing and electrical",
                due_date=day(-5), assignee="Crew B",
                depends_on_id=demo["id"])
            self.set_task_progress(rough["id"], 100)
            cabinets = self.add_task(
                kitchen["id"], "Install cabinets", due_date=day(9),
                assignee="Crew A", depends_on_id=rough["id"])
            self.set_task_progress(cabinets["id"], 40)
            self.add_task(kitchen["id"], "Final inspection",
                          due_date=day(28), milestone=True,
                          depends_on_id=cabinets["id"])
            self.add_task(storefront["id"], "Submit glazing shop drawings",
                          due_date=day(6), assignee="Office")
            self.add_task(extension["id"], "Excavate footings",
                          due_date=day(24), assignee="Crew C")

            spark = self.add_subcontractor(
                "Bright Spark Electric", trade="Electrical",
                contact="Marta Ruiz",
                email="office@brightspark.example.com",
                phone="+1-555-010-2001")
            flow = self.add_subcontractor(
                "FlowRight Plumbing", trade="Plumbing",
                contact="Tom Becker",
                email="jobs@flowright.example.com",
                phone="+1-555-010-2002")
            glaze = self.add_subcontractor(
                "ClearLine Glazing", trade="Glazing",
                contact="Ana Sousa",
                email="quotes@clearline.example.com",
                phone="+1-555-010-2003")
            electric = self.add_subcontract(
                kitchen["id"], spark["id"], "Electrical", 735_000,
                start_date=day(-30), end_date=day(12))
            self.set_subcontract_status(electric["id"], "active")
            plumbing = self.add_subcontract(
                kitchen["id"], flow["id"], "Plumbing", 598_000,
                start_date=day(-32), end_date=day(4))
            self.set_subcontract_status(plumbing["id"], "active")
            self.set_subcontract_status(plumbing["id"], "completed")
            self.add_subcontract(storefront["id"], glaze["id"], "Glazing",
                                 4_620_000, start_date=day(15),
                                 end_date=day(55))

            tiles = self.add_material(kitchen["id"], "Porcelain floor tile",
                                      "sqm", "42.5", 6_800,
                                      supplier="Tile Depot")
            self.receive_material(tiles["id"], "42.5")
            self.use_material(tiles["id"], "18.25")
            cabinets_mat = self.add_material(
                kitchen["id"], "Shaker cabinet units", "pcs", "14",
                92_500, supplier="Cabinet Works")
            self.receive_material(cabinets_mat["id"], "9")
            self.add_material(storefront["id"], "Aluminium storefront frame",
                              "m", "36.75", 41_200,
                              supplier="Metal Supply Co")
            concrete = self.add_material(
                extension["id"], "Ready-mix concrete C30", "m3", "18.5",
                16_900, supplier="City Concrete")
            self.receive_material(concrete["id"], "0.5")

            self.add_expense(kitchen["id"], "Demolition", 398_500,
                             day(-37), vendor="HaulAway Ltd")
            self.add_expense(kitchen["id"], "Cabinetry", 1_240_000,
                             day(-12), vendor="Cabinet Works")
            duplicate = self.add_expense(kitchen["id"], "Cabinetry",
                                         1_240_000, day(-12),
                                         vendor="Cabinet Works")
            self.void_expense(duplicate["id"], "Duplicate entry")
            self.add_expense(storefront["id"], "Permits", 185_000, day(-9),
                             vendor="City permits office")

            extra = self.add_change_order(
                kitchen["id"], "Add under-cabinet lighting", 145_000,
                description="Client-requested LED strips and dimmers")
            self.set_change_order_status(extra["id"], "submitted")
            self.set_change_order_status(extra["id"], "approved")
            pending_co = self.add_change_order(
                storefront["id"], "Upgrade entrance canopy", 620_000)
            self.set_change_order_status(pending_co["id"], "submitted")

            first = self.add_invoice(kitchen["id"], 2_535_000, day(-40),
                                     day(-10),
                                     description="Deposit - 30%")
            self.record_payment(first["id"], 2_535_000, day(-35),
                                method="bank transfer")
            second = self.add_invoice(kitchen["id"], 2_535_000, day(-8),
                                      day(22),
                                      description="Progress billing 2")
            self.record_payment(second["id"], 1_000_000, day(-3),
                                method="bank transfer")
            self.add_invoice(bathroom["id"], 1_890_000, day(-62), day(-32),
                             description="Final invoice")

            self.add_safety_check(kitchen["id"], day(-20), "R. Alvarez",
                                  "Scaffold guardrails", "pass")
            ladder = self.add_safety_check(
                kitchen["id"], day(-6), "R. Alvarez",
                "Extension ladder footing", "fail",
                corrective_due=day(1),
                notes="Ladder on loose gravel; add stabilizer")
            old_fail = self.add_safety_check(
                storefront["id"], day(-4), "K. Mensah",
                "Dust extraction on saw", "fail", corrective_due=day(-2))
            self.resolve_safety_check(old_fail["id"], day(-2))
            self.add_safety_check(storefront["id"], day(-4), "K. Mensah",
                                  "Fire extinguisher tag", "na")
            _ = ladder  # left open on purpose for the demo dashboard

            self.add_daily_log(kitchen["id"], day(-2), 6,
                               weather="Clear, 18C",
                               work_done="Cabinet bases set and levelled",
                               delays="")
            self.add_daily_log(kitchen["id"], day(-1), 5,
                               weather="Light rain",
                               work_done="Tile layout marked out",
                               delays="Tile delivery arrived two hours late")
            self.add_daily_log(storefront["id"], day(-1), 8,
                               weather="Overcast",
                               work_done="Framing of bulkhead completed")

            return self._counts()
