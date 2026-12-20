"""Service layer for OptiDesk Pro: all optical-shop business rules.

Every public method validates its inputs, raises
:class:`~optidesk.errors.ValidationError` for bad input,
:class:`~optidesk.errors.NotFoundError` for missing records and
:class:`~optidesk.errors.ConflictError` for state conflicts, and
writes atomically. Money is integer agorot; catalog prices are gross
(VAT included) unless an order is explicitly priced net.

Multi-process safety: pure input validation may happen before the
write transaction, but every state, balance or stock check that a
write depends on is (re-)done inside ``Store.transaction()`` (which
holds SQLite's ``BEGIN IMMEDIATE`` write lock), and key transitions
use conditional ``UPDATE ... WHERE <expected state>`` with a rowcount
check. Two processes reserving the last frame, paying, refunding,
cancelling or booking at the same moment therefore cannot oversell
stock, overpay, over-refund or double-book: the loser re-reads the
winner's committed state and gets a :class:`ConflictError`.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from .domain import (
    add_minutes,
    add_months,
    format_datetime,
    format_pd,
    format_power,
    order_totals,
    parse_date,
    parse_datetime,
    parse_pd,
    spherical_equivalent_q,
    today_iso,
    validate_agorot,
    validate_email,
    validate_eye,
    validate_int,
    validate_name,
    validate_optional_text,
    validate_phone,
    validate_refractive_index,
    validate_working_hours,
    within_working_hours,
)
from .errors import ConflictError, NotFoundError, ValidationError

LENS_TYPES = ("single", "bifocal", "progressive", "reading", "other")
SUPPLIER_KINDS = ("lab", "frames", "lenses", "other")
ORDER_STATUSES = (
    "draft", "sent_to_lab", "in_production", "ready", "delivered",
    "cancelled",
)
# Strict lifecycle: each step forward, cancellation only before the
# goods are ready (a ready pair is finished work; refund and handle
# outside the order flow if it truly must be abandoned).
ORDER_TRANSITIONS = {
    "draft": ("sent_to_lab", "cancelled"),
    "sent_to_lab": ("in_production", "cancelled"),
    "in_production": ("ready", "cancelled"),
    "ready": ("delivered",),
    "delivered": (),
    "cancelled": (),
}
LAB_ORDER_STATUSES = ("pending", "sent", "in_production", "received",
                      "cancelled")
LAB_ORDER_TRANSITIONS = {
    "pending": ("sent", "cancelled"),
    "sent": ("in_production", "received", "cancelled"),
    "in_production": ("received", "cancelled"),
    "received": (),
    "cancelled": (),
}
APPOINTMENT_STATUSES = ("booked", "completed", "no_show", "cancelled")
# Statuses that occupy the optometrist/room/customer slot.
OCCUPYING_STATUSES = ("booked", "completed")
WAITLIST_STATUSES = ("waiting", "offered", "booked", "cancelled")
PAYMENT_KINDS = ("deposit", "payment", "refund")
PAYMENT_METHODS = ("cash", "card", "transfer", "check", "bit", "other")
WARRANTY_COMPONENTS = ("frame", "lens")
CLAIM_STATUSES = ("open", "approved", "rejected", "resolved")
CLAIM_TRANSITIONS = {
    "open": ("approved", "rejected"),
    "approved": ("resolved",),
    "rejected": (),
    "resolved": (),
}
STOCK_REASONS = ("initial", "restock", "sale", "reservation", "release",
                 "adjustment", "damage", "return")
# Reasons only the order flow itself may record (frame reserved at
# order creation, released at cancellation). A manual adjustment must
# never forge them, or the movement history would lie about orders.
SYSTEM_STOCK_REASONS = ("reservation", "release", "reserve")
MANUAL_STOCK_REASONS = tuple(
    reason for reason in STOCK_REASONS
    if reason not in SYSTEM_STOCK_REASONS)
WAITLIST_TRANSITIONS = {
    "waiting": ("offered", "booked", "cancelled"),
    "offered": ("waiting", "booked", "cancelled"),
    # Booked and cancelled are terminal: a booked entry became a real
    # appointment and a cancelled entry was given up, so neither may
    # silently re-enter the queue as "waiting".
    "booked": (),
    "cancelled": (),
}

DEFAULT_PRESCRIPTION_VALID_MONTHS = 24
DEFAULT_FRAME_WARRANTY_MONTHS = 12
DEFAULT_LENS_WARRANTY_MONTHS = 24


class OptiService:
    """Business operations over a :class:`~optidesk.store.Store`."""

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
    def _check_choice(value, allowed, field):
        if value not in allowed:
            raise ValidationError(
                f"{field} must be one of {', '.join(allowed)}.")
        return value

    @staticmethod
    def _require_active_customer(conn, customer_id):
        """Fetch a customer inside a transaction; block inactive ones.

        New prescriptions, orders and appointments (and waitlist
        entries, which become appointments) are refused for inactive
        customers, so deactivating a customer actually stops new work
        instead of only hiding them from the recall list. Existing
        records and payments on existing orders are unaffected.
        """
        row = conn.execute(
            "SELECT active FROM customers WHERE id = ?",
            (customer_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"customer {customer_id} does not exist.")
        if not row[0]:
            raise ConflictError(
                f"customer {customer_id} is inactive; reactivate the "
                "customer before adding new records.")

    # -- customers ---------------------------------------------------

    def add_customer(self, name, phone="", email="", birth_year=None,
                     address="", notes="") -> int:
        name = validate_name(name)
        phone = validate_phone(phone)
        email = validate_email(email)
        if birth_year is not None:
            birth_year = validate_int(birth_year, "birth_year",
                                      minimum=1900,
                                      maximum=date.today().year)
        values = (
            name, phone, email, birth_year,
            validate_optional_text(address, "address", max_length=500),
            validate_optional_text(notes, "notes"),
        )
        with self.store.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO customers"
                " (name, phone, email, birth_year, address, notes)"
                " VALUES (?, ?, ?, ?, ?, ?)", values)
            return cursor.lastrowid

    def get_customer(self, customer_id) -> dict:
        return self._fetch("customers", customer_id, "customer")

    def list_customers(self, active_only=False, search="") -> list:
        search = validate_optional_text(search, "search", max_length=200)
        sql = "SELECT * FROM customers WHERE 1 = 1"
        params = []
        if active_only:
            sql += " AND active = 1"
        if search:
            sql += (" AND (name LIKE ? ESCAPE '\\'"
                    " OR phone LIKE ? ESCAPE '\\'"
                    " OR email LIKE ? ESCAPE '\\')")
            like = "%" + search.replace("\\", "\\\\") \
                .replace("%", "\\%").replace("_", "\\_") + "%"
            params += [like, like, like]
        sql += " ORDER BY name, id"
        return self._rows(self._conn.execute(sql, params).fetchall())

    def set_customer_active(self, customer_id, active: bool) -> bool:
        customer_id = self._validate_id(customer_id, "customer_id")
        with self.store.transaction() as conn:
            cursor = conn.execute(
                "UPDATE customers SET active = ? WHERE id = ?",
                (1 if active else 0, customer_id))
            if cursor.rowcount != 1:
                raise NotFoundError(
                    f"customer {customer_id} does not exist.")
        return True

    # -- optometrists, rooms, exam types, suppliers ------------------

    def add_optometrist(self, name, license_no="", specialties="",
                        working_hours=None) -> int:
        name = validate_name(name)
        hours = validate_working_hours(working_hours)
        values = (
            name,
            validate_optional_text(license_no, "license_no", max_length=64),
            validate_optional_text(specialties, "specialties",
                                   max_length=500),
            json.dumps(hours, sort_keys=True),
        )
        with self.store.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO optometrists"
                " (name, license_no, specialties, working_hours)"
                " VALUES (?, ?, ?, ?)", values)
            return cursor.lastrowid

    def get_optometrist(self, optometrist_id) -> dict:
        row = self._fetch("optometrists", optometrist_id, "optometrist")
        row["working_hours"] = validate_working_hours(row["working_hours"])
        return row

    def list_optometrists(self, active_only=False) -> list:
        sql = "SELECT * FROM optometrists"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY name, id"
        rows = self._rows(self._conn.execute(sql).fetchall())
        for row in rows:
            row["working_hours"] = validate_working_hours(
                row["working_hours"])
        return rows

    def add_room(self, name, equipment="") -> int:
        values = (validate_name(name),
                  validate_optional_text(equipment, "equipment",
                                         max_length=500))
        with self.store.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO rooms (name, equipment) VALUES (?, ?)", values)
            return cursor.lastrowid

    def list_rooms(self, active_only=False) -> list:
        sql = "SELECT * FROM rooms"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY name, id"
        return self._rows(self._conn.execute(sql).fetchall())

    def add_exam_type(self, name, duration_min, price_agorot,
                      requires_room=True) -> int:
        values = (
            validate_name(name),
            validate_int(duration_min, "duration_min",
                         minimum=1, maximum=480),
            validate_agorot(price_agorot, "price_agorot"),
            1 if requires_room else 0,
        )
        with self.store.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO exam_types"
                " (name, duration_min, price_agorot, requires_room)"
                " VALUES (?, ?, ?, ?)", values)
            return cursor.lastrowid

    def get_exam_type(self, exam_type_id) -> dict:
        return self._fetch("exam_types", exam_type_id, "exam_type")

    def list_exam_types(self, active_only=False) -> list:
        sql = "SELECT * FROM exam_types"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY name, id"
        return self._rows(self._conn.execute(sql).fetchall())

    def add_supplier(self, name, contact_name="", phone="", email="",
                     kind="lab", notes="") -> int:
        values = (
            validate_name(name),
            validate_optional_text(contact_name, "contact_name",
                                   max_length=200),
            validate_phone(phone),
            validate_email(email),
            self._check_choice(kind, SUPPLIER_KINDS, "kind"),
            validate_optional_text(notes, "notes"),
        )
        with self.store.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO suppliers"
                " (name, contact_name, phone, email, kind, notes)"
                " VALUES (?, ?, ?, ?, ?, ?)", values)
            return cursor.lastrowid

    def get_supplier(self, supplier_id) -> dict:
        return self._fetch("suppliers", supplier_id, "supplier")

    def list_suppliers(self, active_only=False, kind=None) -> list:
        sql = "SELECT * FROM suppliers WHERE 1 = 1"
        params = []
        if active_only:
            sql += " AND active = 1"
        if kind is not None:
            self._check_choice(kind, SUPPLIER_KINDS, "kind")
            sql += " AND kind = ?"
            params.append(kind)
        sql += " ORDER BY name, id"
        return self._rows(self._conn.execute(sql, params).fetchall())

    # -- prescriptions ------------------------------------------------

    @staticmethod
    def _decorate_prescription(row: dict) -> dict:
        row = dict(row)
        for side in ("r", "l"):
            row[f"{side}_sph"] = format_power(row[f"{side}_sph_q"])
            row[f"{side}_cyl"] = format_power(row[f"{side}_cyl_q"])
            row[f"{side}_add"] = format_power(row[f"{side}_add_q"])
            row[f"{side}_spherical_equivalent_eighths"] = \
                spherical_equivalent_q(row[f"{side}_sph_q"],
                                       row[f"{side}_cyl_q"])
        row["pd_mm"] = format_pd(row["pd_tenths"]) \
            if row["pd_tenths"] is not None else None
        return row

    def add_prescription(self, customer_id, r_sph, l_sph, *,
                         r_cyl=0, r_axis=None, r_add=None,
                         l_cyl=0, l_axis=None, l_add=None,
                         pd_mm=None, prescriber="", issued_on=None,
                         expires_on=None,
                         valid_months=DEFAULT_PRESCRIPTION_VALID_MONTHS,
                         notes="") -> int:
        """Record a prescription. Powers are diopters (0.25 steps).

        ``expires_on`` defaults to ``issued_on`` + ``valid_months``
        calendar months; that date drives the recall list.
        """
        customer_id = self._validate_id(customer_id, "customer_id")
        right = validate_eye(r_sph, r_cyl, r_axis, r_add, "r")
        left = validate_eye(l_sph, l_cyl, l_axis, l_add, "l")
        pd_tenths = None if pd_mm is None else parse_pd(pd_mm)
        prescriber = validate_optional_text(prescriber, "prescriber",
                                            max_length=200)
        notes = validate_optional_text(notes, "notes")
        issued = parse_date(issued_on) if issued_on else date.today()
        if expires_on:
            expires = parse_date(expires_on)
        else:
            valid_months = validate_int(valid_months, "valid_months",
                                        minimum=1, maximum=120)
            expires = add_months(issued, valid_months)
        if expires < issued:
            raise ValidationError(
                "expires_on must not be before issued_on.")
        values = (
            customer_id, prescriber, issued.isoformat(),
            expires.isoformat(),
            right["sph_q"], right["cyl_q"], right["axis"], right["add_q"],
            left["sph_q"], left["cyl_q"], left["axis"], left["add_q"],
            pd_tenths, notes,
        )
        with self.store.transaction() as conn:
            self._require_active_customer(conn, customer_id)
            cursor = conn.execute(
                "INSERT INTO prescriptions (customer_id, prescriber,"
                " issued_on, expires_on, r_sph_q, r_cyl_q, r_axis,"
                " r_add_q, l_sph_q, l_cyl_q, l_axis, l_add_q, pd_tenths,"
                " notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values)
            return cursor.lastrowid

    def get_prescription(self, prescription_id) -> dict:
        return self._decorate_prescription(
            self._fetch("prescriptions", prescription_id, "prescription"))

    def list_prescriptions(self, customer_id=None) -> list:
        """Prescription history, newest first (per customer if given)."""
        sql = "SELECT * FROM prescriptions"
        params = []
        if customer_id is not None:
            customer_id = self._validate_id(customer_id, "customer_id")
            sql += " WHERE customer_id = ?"
            params.append(customer_id)
        sql += " ORDER BY issued_on DESC, id DESC"
        return [self._decorate_prescription(row)
                for row in self._rows(
                    self._conn.execute(sql, params).fetchall())]

    def latest_prescription(self, customer_id):
        """The customer's most recent prescription, or None."""
        customer_id = self._validate_id(customer_id, "customer_id")
        self._fetch("customers", customer_id, "customer")
        row = self._conn.execute(
            "SELECT * FROM prescriptions WHERE customer_id = ?"
            " ORDER BY issued_on DESC, id DESC LIMIT 1",
            (customer_id,)).fetchone()
        return self._decorate_prescription(dict(row)) if row else None

    def expiring_prescriptions(self, within_days=30, today=None) -> list:
        """Latest-per-customer prescriptions expiring soon or expired.

        Only each customer's newest prescription counts (an old one
        superseded by a newer exam must not trigger a recall), and
        only for active customers. Sorted by expiry, most urgent
        first; ``days_until_expiry`` is negative when already expired.
        """
        within_days = validate_int(within_days, "within_days",
                                   minimum=0, maximum=3650)
        today = parse_date(today) if today else date.today()
        horizon = (today + timedelta(days=within_days)).isoformat()
        rows = self._rows(self._conn.execute(
            "SELECT p.*, c.name AS customer_name, c.phone AS customer_phone,"
            " c.email AS customer_email"
            " FROM prescriptions p"
            " JOIN customers c ON c.id = p.customer_id AND c.active = 1"
            " WHERE p.expires_on <= ?"
            " AND p.id = (SELECT p2.id FROM prescriptions p2"
            "             WHERE p2.customer_id = p.customer_id"
            "             ORDER BY p2.issued_on DESC, p2.id DESC LIMIT 1)"
            " ORDER BY p.expires_on, p.id", (horizon,)).fetchall())
        result = []
        for row in rows:
            decorated = self._decorate_prescription(row)
            decorated["days_until_expiry"] = (
                parse_date(row["expires_on"]) - today).days
            result.append(decorated)
        return result

    # -- frames and stock ---------------------------------------------

    def _record_movement(self, conn, frame_id, delta, reason,
                         order_id=None, note=""):
        conn.execute(
            "INSERT INTO stock_movements"
            " (frame_id, delta, reason, order_id, note)"
            " VALUES (?, ?, ?, ?, ?)",
            (frame_id, delta, reason, order_id, note))

    def add_frame(self, brand, model, price_agorot, color="", size="",
                  sku="", supplier_id=None, cost_agorot=0, stock_qty=0,
                  reorder_level=1) -> int:
        values = (
            validate_name(brand, "brand"),
            validate_name(model, "model"),
            validate_optional_text(color, "color", max_length=100),
            validate_optional_text(size, "size", max_length=100),
            validate_optional_text(sku, "sku", max_length=100),
            None if supplier_id is None else self._validate_id(
                supplier_id, "supplier_id"),
            validate_agorot(cost_agorot, "cost_agorot"),
            validate_agorot(price_agorot, "price_agorot"),
            validate_int(stock_qty, "stock_qty",
                         minimum=0, maximum=100000),
            validate_int(reorder_level, "reorder_level",
                         minimum=0, maximum=100000),
        )
        with self.store.transaction() as conn:
            if values[5] is not None and conn.execute(
                    "SELECT 1 FROM suppliers WHERE id = ?",
                    (values[5],)).fetchone() is None:
                raise NotFoundError(
                    f"supplier {values[5]} does not exist.")
            cursor = conn.execute(
                "INSERT INTO frames (brand, model, color, size, sku,"
                " supplier_id, cost_agorot, price_agorot, stock_qty,"
                " reorder_level) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values)
            frame_id = cursor.lastrowid
            if values[8]:
                self._record_movement(conn, frame_id, values[8], "initial",
                                      note="Opening stock")
            return frame_id

    def get_frame(self, frame_id) -> dict:
        return self._fetch("frames", frame_id, "frame")

    def list_frames(self, active_only=False, search="") -> list:
        search = validate_optional_text(search, "search", max_length=200)
        sql = "SELECT * FROM frames WHERE 1 = 1"
        params = []
        if active_only:
            sql += " AND active = 1"
        if search:
            sql += (" AND (brand LIKE ? ESCAPE '\\'"
                    " OR model LIKE ? ESCAPE '\\'"
                    " OR sku LIKE ? ESCAPE '\\')")
            like = "%" + search.replace("\\", "\\\\") \
                .replace("%", "\\%").replace("_", "\\_") + "%"
            params += [like, like, like]
        sql += " ORDER BY brand, model, id"
        return self._rows(self._conn.execute(sql, params).fetchall())

    def adjust_stock(self, frame_id, delta, reason="adjustment",
                     note="") -> dict:
        """Apply an audited stock movement; stock may never go negative."""
        frame_id = self._validate_id(frame_id, "frame_id")
        delta = validate_int(delta, "delta",
                             minimum=-100000, maximum=100000)
        if delta == 0:
            raise ValidationError("delta must not be 0.")
        if reason in SYSTEM_STOCK_REASONS:
            raise ValidationError(
                f"reason {reason!r} is reserved for the order flow "
                "(frame reservation/release) and cannot be used for a "
                "manual stock adjustment.")
        self._check_choice(reason, MANUAL_STOCK_REASONS, "reason")
        note = validate_optional_text(note, "note", max_length=500)
        with self.store.transaction() as conn:
            cursor = conn.execute(
                "UPDATE frames SET stock_qty = stock_qty + ?"
                " WHERE id = ? AND stock_qty + ? >= 0",
                (delta, frame_id, delta))
            if cursor.rowcount != 1:
                row = conn.execute(
                    "SELECT stock_qty FROM frames WHERE id = ?",
                    (frame_id,)).fetchone()
                if row is None:
                    raise NotFoundError(f"frame {frame_id} does not exist.")
                raise ConflictError(
                    f"Stock of frame {frame_id} is {row[0]}; applying "
                    f"delta {delta} would make it negative.")
            self._record_movement(conn, frame_id, delta, reason, note=note)
            return dict(conn.execute(
                "SELECT * FROM frames WHERE id = ?",
                (frame_id,)).fetchone())

    def list_stock_movements(self, frame_id=None) -> list:
        sql = "SELECT * FROM stock_movements"
        params = []
        if frame_id is not None:
            frame_id = self._validate_id(frame_id, "frame_id")
            sql += " WHERE frame_id = ?"
            params.append(frame_id)
        sql += " ORDER BY id"
        return self._rows(self._conn.execute(sql, params).fetchall())

    def low_stock_frames(self) -> list:
        """Active frames at or below their reorder level."""
        return self._rows(self._conn.execute(
            "SELECT * FROM frames WHERE active = 1"
            " AND stock_qty <= reorder_level"
            " ORDER BY stock_qty, brand, model, id").fetchall())

    # -- lens catalog ---------------------------------------------------

    def add_lens(self, name, price_agorot, lens_type="single",
                 refractive_index="1.50", coatings="", supplier_id=None,
                 cost_agorot=0) -> int:
        refractive_index = validate_refractive_index(refractive_index)
        values = (
            validate_name(name),
            self._check_choice(lens_type, LENS_TYPES, "lens_type"),
            refractive_index,
            validate_optional_text(coatings, "coatings", max_length=500),
            None if supplier_id is None else self._validate_id(
                supplier_id, "supplier_id"),
            validate_agorot(cost_agorot, "cost_agorot"),
            validate_agorot(price_agorot, "price_agorot"),
        )
        with self.store.transaction() as conn:
            if values[4] is not None and conn.execute(
                    "SELECT 1 FROM suppliers WHERE id = ?",
                    (values[4],)).fetchone() is None:
                raise NotFoundError(
                    f"supplier {values[4]} does not exist.")
            cursor = conn.execute(
                "INSERT INTO lenses (name, lens_type, refractive_index,"
                " coatings, supplier_id, cost_agorot, price_agorot)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)", values)
            return cursor.lastrowid

    def get_lens(self, lens_id) -> dict:
        return self._fetch("lenses", lens_id, "lens")

    def list_lenses(self, active_only=False, lens_type=None) -> list:
        sql = "SELECT * FROM lenses WHERE 1 = 1"
        params = []
        if active_only:
            sql += " AND active = 1"
        if lens_type is not None:
            self._check_choice(lens_type, LENS_TYPES, "lens_type")
            sql += " AND lens_type = ?"
            params.append(lens_type)
        sql += " ORDER BY lens_type, name, id"
        return self._rows(self._conn.execute(sql, params).fetchall())

    # -- orders --------------------------------------------------------

    @staticmethod
    def _decorate_order(row: dict) -> dict:
        row = dict(row)
        row["balance_agorot"] = row["gross_agorot"] - row["paid_agorot"]
        row["line_total_agorot"] = (
            row["frame_price_agorot"]
            + row["lens_price_agorot"] * row["lens_qty"]
            + row["extras_agorot"])
        return row

    def create_order(self, customer_id, prescription_id=None,
                     frame_id=None, lens_id=None, lens_qty=2,
                     extras=None, discount_agorot=0, vat_inclusive=True,
                     deposit_agorot=0, deposit_method="cash",
                     promised_on=None, due_on=None, notes="") -> dict:
        """Create a draft order, reserving the frame from stock.

        Prices are snapshotted from the catalog at creation time, so
        later catalog price changes never rewrite an existing order.
        ``extras`` is a list of dicts {description, qty,
        unit_price_agorot}. A deposit, if given, is recorded as the
        first payment. The frame's stock is decremented (audited
        ``reservation`` movement); an out-of-stock frame is a conflict.
        """
        customer_id = self._validate_id(customer_id, "customer_id")
        prescription_id = None if prescription_id is None else \
            self._validate_id(prescription_id, "prescription_id")
        frame_id = None if frame_id is None else self._validate_id(
            frame_id, "frame_id")
        lens_id = None if lens_id is None else self._validate_id(
            lens_id, "lens_id")
        lens_qty = validate_int(lens_qty, "lens_qty", minimum=0, maximum=10)
        if lens_id is None and lens_qty not in (0, 2):
            raise ValidationError(
                "lens_qty must be 0 or 2 when no lens is selected.")
        if lens_id is not None and lens_qty < 1:
            raise ValidationError("lens_qty must be at least 1 with a lens.")
        discount_agorot = validate_agorot(discount_agorot, "discount_agorot")
        deposit_agorot = validate_agorot(deposit_agorot, "deposit_agorot")
        self._check_choice(deposit_method, PAYMENT_METHODS, "deposit_method")
        promised_on = self._optional_date(promised_on, "promised_on")
        due_on = self._optional_date(due_on, "due_on")
        notes = validate_optional_text(notes, "notes")
        clean_extras = []
        for item in extras or []:
            if not isinstance(item, dict):
                raise ValidationError("each extra must be an object.")
            clean_extras.append((
                validate_name(item.get("description"), "description"),
                validate_int(item.get("qty", 1), "qty",
                             minimum=1, maximum=1000),
                validate_agorot(item.get("unit_price_agorot"),
                                "unit_price_agorot"),
            ))
        extras_total = sum(qty * price for _d, qty, price in clean_extras)

        with self.store.transaction() as conn:
            self._require_active_customer(conn, customer_id)
            if prescription_id is not None:
                row = conn.execute(
                    "SELECT customer_id FROM prescriptions WHERE id = ?",
                    (prescription_id,)).fetchone()
                if row is None:
                    raise NotFoundError(
                        f"prescription {prescription_id} does not exist.")
                if row[0] != customer_id:
                    raise ConflictError(
                        f"prescription {prescription_id} belongs to a "
                        "different customer.")
            frame_price = 0
            if frame_id is not None:
                row = conn.execute(
                    "SELECT price_agorot, stock_qty, active FROM frames"
                    " WHERE id = ?", (frame_id,)).fetchone()
                if row is None:
                    raise NotFoundError(f"frame {frame_id} does not exist.")
                if not row[2]:
                    raise ConflictError(f"frame {frame_id} is inactive.")
                frame_price = row[0]
            lens_price = 0
            if lens_id is not None:
                row = conn.execute(
                    "SELECT price_agorot, active FROM lenses WHERE id = ?",
                    (lens_id,)).fetchone()
                if row is None:
                    raise NotFoundError(f"lens {lens_id} does not exist.")
                if not row[1]:
                    raise ConflictError(f"lens {lens_id} is inactive.")
                lens_price = row[0]
            line_total = frame_price + lens_price * lens_qty + extras_total
            gross, net, vat = order_totals(
                line_total, discount_agorot, bool(vat_inclusive))
            if deposit_agorot > gross:
                raise ConflictError(
                    "deposit_agorot must not exceed the order total.")
            if frame_id is not None:
                cursor = conn.execute(
                    "UPDATE frames SET stock_qty = stock_qty - 1"
                    " WHERE id = ? AND stock_qty >= 1", (frame_id,))
                if cursor.rowcount != 1:
                    raise ConflictError(
                        f"frame {frame_id} is out of stock.")
            cursor = conn.execute(
                "INSERT INTO orders (customer_id, prescription_id,"
                " frame_id, lens_id, lens_qty, frame_price_agorot,"
                " lens_price_agorot, extras_agorot, discount_agorot,"
                " vat_inclusive, gross_agorot, net_agorot, vat_agorot,"
                " paid_agorot, status, promised_on, due_on, notes)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " 'draft', ?, ?, ?)",
                (customer_id, prescription_id, frame_id, lens_id,
                 lens_qty, frame_price, lens_price, extras_total,
                 discount_agorot, 1 if vat_inclusive else 0,
                 gross, net, vat, deposit_agorot,
                 promised_on, due_on, notes))
            order_id = cursor.lastrowid
            for description, qty, unit_price in clean_extras:
                conn.execute(
                    "INSERT INTO order_extras"
                    " (order_id, description, qty, unit_price_agorot)"
                    " VALUES (?, ?, ?, ?)",
                    (order_id, description, qty, unit_price))
            if frame_id is not None:
                self._record_movement(
                    conn, frame_id, -1, "reservation", order_id=order_id,
                    note=f"Reserved for order {order_id}")
            if deposit_agorot:
                conn.execute(
                    "INSERT INTO payments (order_id, kind, amount_agorot,"
                    " method, note) VALUES (?, 'deposit', ?, ?, 'Deposit')",
                    (order_id, deposit_agorot, deposit_method))
            return self._decorate_order(dict(conn.execute(
                "SELECT * FROM orders WHERE id = ?",
                (order_id,)).fetchone()))

    def get_order(self, order_id) -> dict:
        order = self._decorate_order(
            self._fetch("orders", order_id, "order"))
        order["extras"] = self._rows(self._conn.execute(
            "SELECT * FROM order_extras WHERE order_id = ? ORDER BY id",
            (order["id"],)).fetchall())
        return order

    def list_orders(self, customer_id=None, status=None) -> list:
        sql = ("SELECT o.*, c.name AS customer_name FROM orders o"
               " JOIN customers c ON c.id = o.customer_id WHERE 1 = 1")
        params = []
        if customer_id is not None:
            customer_id = self._validate_id(customer_id, "customer_id")
            sql += " AND o.customer_id = ?"
            params.append(customer_id)
        if status is not None:
            self._check_choice(status, ORDER_STATUSES, "status")
            sql += " AND o.status = ?"
            params.append(status)
        sql += " ORDER BY o.id DESC"
        return [self._decorate_order(row) for row in self._rows(
            self._conn.execute(sql, params).fetchall())]

    def set_order_status(self, order_id, status, *,
                         frame_warranty_months=
                         DEFAULT_FRAME_WARRANTY_MONTHS,
                         lens_warranty_months=
                         DEFAULT_LENS_WARRANTY_MONTHS,
                         delivered_on=None) -> dict:
        """Move an order along its lifecycle (strict transitions).

        Cancelling releases the reserved frame back to stock and is
        refused while money is still held (refund first, so the books
        never silently keep a deposit). Delivering creates the
        warranty record (frame/lens months from the delivery date).
        """
        order_id = self._validate_id(order_id, "order_id")
        self._check_choice(status, ORDER_STATUSES, "status")
        frame_warranty_months = validate_int(
            frame_warranty_months, "frame_warranty_months",
            minimum=0, maximum=240)
        lens_warranty_months = validate_int(
            lens_warranty_months, "lens_warranty_months",
            minimum=0, maximum=240)
        delivered = parse_date(delivered_on) if delivered_on \
            else date.today()
        if status == "delivered" and delivered > add_months(
                date.today(), 12):
            raise ValidationError(
                "delivered_on must not be more than one year in the "
                "future.")
        with self.store.transaction() as conn:
            row = conn.execute("SELECT * FROM orders WHERE id = ?",
                               (order_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"order {order_id} does not exist.")
            order = dict(row)
            current = order["status"]
            if status not in ORDER_TRANSITIONS[current]:
                raise ConflictError(
                    f"Order {order_id} cannot move from {current} to "
                    f"{status}. Allowed: "
                    f"{', '.join(ORDER_TRANSITIONS[current]) or 'none'}.")
            if status == "cancelled" and order["paid_agorot"] > 0:
                raise ConflictError(
                    f"Order {order_id} still holds "
                    f"{order['paid_agorot']} agorot; refund it before "
                    "cancelling.")
            cursor = conn.execute(
                "UPDATE orders SET status = ?,"
                " delivered_on = CASE WHEN ? = 'delivered'"
                "   THEN ? ELSE delivered_on END,"
                " updated_at = datetime('now','localtime')"
                " WHERE id = ? AND status = ?",
                (status, status, delivered.isoformat(), order_id, current))
            self._require_updated(
                cursor, f"Order {order_id} changed concurrently.")
            if status == "cancelled" and order["frame_id"] is not None:
                conn.execute(
                    "UPDATE frames SET stock_qty = stock_qty + 1"
                    " WHERE id = ?", (order["frame_id"],))
                self._record_movement(
                    conn, order["frame_id"], 1, "release",
                    order_id=order_id,
                    note=f"Released by cancelling order {order_id}")
            if status == "delivered":
                conn.execute(
                    "INSERT INTO warranties (order_id, starts_on,"
                    " frame_months, lens_months, frame_expires_on,"
                    " lens_expires_on) VALUES (?, ?, ?, ?, ?, ?)",
                    (order_id, delivered.isoformat(),
                     frame_warranty_months, lens_warranty_months,
                     add_months(delivered,
                                frame_warranty_months).isoformat(),
                     add_months(delivered,
                                lens_warranty_months).isoformat()))
            return self._decorate_order(dict(conn.execute(
                "SELECT * FROM orders WHERE id = ?",
                (order_id,)).fetchone()))

    # -- lab orders -----------------------------------------------------

    def create_lab_order(self, order_id, supplier_id, reference="",
                         expected_on=None, cost_agorot=0, notes="") -> int:
        order_id = self._validate_id(order_id, "order_id")
        supplier_id = self._validate_id(supplier_id, "supplier_id")
        values = (
            order_id, supplier_id,
            validate_optional_text(reference, "reference", max_length=100),
            self._optional_date(expected_on, "expected_on"),
            validate_agorot(cost_agorot, "cost_agorot"),
            validate_optional_text(notes, "notes"),
        )
        with self.store.transaction() as conn:
            row = conn.execute("SELECT status FROM orders WHERE id = ?",
                               (order_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"order {order_id} does not exist.")
            if row[0] in ("delivered", "cancelled"):
                raise ConflictError(
                    f"Order {order_id} is {row[0]}; no lab work can be "
                    "added.")
            if conn.execute("SELECT 1 FROM suppliers WHERE id = ?",
                            (supplier_id,)).fetchone() is None:
                raise NotFoundError(
                    f"supplier {supplier_id} does not exist.")
            cursor = conn.execute(
                "INSERT INTO lab_orders (order_id, supplier_id, reference,"
                " expected_on, cost_agorot, notes)"
                " VALUES (?, ?, ?, ?, ?, ?)", values)
            return cursor.lastrowid

    def set_lab_order_status(self, lab_order_id, status, on_date=None) -> dict:
        lab_order_id = self._validate_id(lab_order_id, "lab_order_id")
        self._check_choice(status, LAB_ORDER_STATUSES, "status")
        when = parse_date(on_date) if on_date else date.today()
        with self.store.transaction() as conn:
            row = conn.execute("SELECT * FROM lab_orders WHERE id = ?",
                               (lab_order_id,)).fetchone()
            if row is None:
                raise NotFoundError(
                    f"lab_order {lab_order_id} does not exist.")
            current = row["status"]
            if status not in LAB_ORDER_TRANSITIONS[current]:
                raise ConflictError(
                    f"Lab order {lab_order_id} cannot move from "
                    f"{current} to {status}.")
            if status != "cancelled":
                parent = conn.execute(
                    "SELECT status FROM orders WHERE id = ?",
                    (row["order_id"],)).fetchone()
                if parent is not None and parent[0] == "cancelled":
                    raise ConflictError(
                        f"Order {row['order_id']} is cancelled; its "
                        "lab order cannot progress (cancel the lab "
                        "order instead).")
            if status == "received" and row["sent_on"] \
                    and when.isoformat() < row["sent_on"]:
                raise ValidationError(
                    "received_on must not be before sent_on "
                    f"({row['sent_on']}).")
            cursor = conn.execute(
                "UPDATE lab_orders SET status = ?,"
                " sent_on = CASE WHEN ? = 'sent' AND sent_on IS NULL"
                "   THEN ? ELSE sent_on END,"
                " received_on = CASE WHEN ? = 'received'"
                "   THEN ? ELSE received_on END"
                " WHERE id = ? AND status = ?",
                (status, status, when.isoformat(),
                 status, when.isoformat(), lab_order_id, current))
            self._require_updated(
                cursor, f"Lab order {lab_order_id} changed concurrently.")
            return dict(conn.execute(
                "SELECT * FROM lab_orders WHERE id = ?",
                (lab_order_id,)).fetchone())

    def list_lab_orders(self, status=None, supplier_id=None,
                        order_id=None) -> list:
        sql = ("SELECT l.*, s.name AS supplier_name FROM lab_orders l"
               " JOIN suppliers s ON s.id = l.supplier_id WHERE 1 = 1")
        params = []
        if status is not None:
            self._check_choice(status, LAB_ORDER_STATUSES, "status")
            sql += " AND l.status = ?"
            params.append(status)
        if supplier_id is not None:
            supplier_id = self._validate_id(supplier_id, "supplier_id")
            sql += " AND l.supplier_id = ?"
            params.append(supplier_id)
        if order_id is not None:
            order_id = self._validate_id(order_id, "order_id")
            sql += " AND l.order_id = ?"
            params.append(order_id)
        sql += " ORDER BY l.id DESC"
        return self._rows(self._conn.execute(sql, params).fetchall())

    # -- payments -------------------------------------------------------

    def _apply_payment(self, order_id, amount_agorot, kind, method, note):
        order_id = self._validate_id(order_id, "order_id")
        amount_agorot = validate_agorot(
            amount_agorot, "amount_agorot", allow_zero=False)
        self._check_choice(method, PAYMENT_METHODS, "method")
        note = validate_optional_text(note, "note", max_length=500)
        with self.store.transaction() as conn:
            row = conn.execute("SELECT * FROM orders WHERE id = ?",
                               (order_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"order {order_id} does not exist.")
            order = dict(row)
            recorded = conn.execute(
                "SELECT COALESCE(SUM(amount_agorot), 0) FROM payments"
                " WHERE order_id = ?", (order_id,)).fetchone()[0]
            if recorded != order["paid_agorot"]:
                # Only reachable if the books were imported
                # inconsistently (e.g. an orders CSV whose payments
                # have not been imported yet). Fail closed rather
                # than refund money that was never recorded as paid.
                raise ConflictError(
                    f"Order {order_id} is inconsistent: paid_agorot "
                    f"is {order['paid_agorot']} but its payment rows "
                    f"sum to {recorded}. Import the matching payments "
                    "or fix the order before taking money on it.")
            if kind == "refund":
                if amount_agorot > order["paid_agorot"]:
                    raise ConflictError(
                        f"Refund of {amount_agorot} exceeds the "
                        f"{order['paid_agorot']} agorot paid on order "
                        f"{order_id}.")
                delta = -amount_agorot
            else:
                if order["status"] == "cancelled":
                    raise ConflictError(
                        f"Order {order_id} is cancelled; payments are "
                        "not accepted.")
                if order["paid_agorot"] + amount_agorot \
                        > order["gross_agorot"]:
                    raise ConflictError(
                        f"Payment of {amount_agorot} would overpay order "
                        f"{order_id} (total {order['gross_agorot']}, "
                        f"already paid {order['paid_agorot']}).")
                delta = amount_agorot
            cursor = conn.execute(
                "INSERT INTO payments (order_id, kind, amount_agorot,"
                " method, note) VALUES (?, ?, ?, ?, ?)",
                (order_id, kind, delta, method, note))
            payment_id = cursor.lastrowid
            conn.execute(
                "UPDATE orders SET paid_agorot = paid_agorot + ?,"
                " updated_at = datetime('now','localtime') WHERE id = ?",
                (delta, order_id))
            return payment_id

    def record_payment(self, order_id, amount_agorot, method="cash",
                       note="") -> int:
        return self._apply_payment(order_id, amount_agorot, "payment",
                                   method, note)

    def record_deposit(self, order_id, amount_agorot, method="cash",
                       note="Deposit") -> int:
        return self._apply_payment(order_id, amount_agorot, "deposit",
                                   method, note)

    def record_refund(self, order_id, amount_agorot, method="cash",
                      note="") -> int:
        """Refund money held on an order (stored as a negative payment)."""
        return self._apply_payment(order_id, amount_agorot, "refund",
                                   method, note)

    def list_payments(self, order_id=None) -> list:
        sql = "SELECT * FROM payments"
        params = []
        if order_id is not None:
            order_id = self._validate_id(order_id, "order_id")
            sql += " WHERE order_id = ?"
            params.append(order_id)
        sql += " ORDER BY id"
        return self._rows(self._conn.execute(sql, params).fetchall())

    # -- warranties and claims -------------------------------------------

    def get_warranty(self, order_id):
        """Warranty for a delivered order, or None if not delivered."""
        order_id = self._validate_id(order_id, "order_id")
        self._fetch("orders", order_id, "order")
        row = self._conn.execute(
            "SELECT * FROM warranties WHERE order_id = ?",
            (order_id,)).fetchone()
        return dict(row) if row else None

    def list_warranties(self, active_on=None) -> list:
        sql = ("SELECT w.*, o.customer_id FROM warranties w"
               " JOIN orders o ON o.id = w.order_id")
        params = []
        if active_on is not None:
            when = parse_date(active_on).isoformat()
            sql += (" WHERE w.starts_on <= ?"
                    " AND (w.frame_expires_on >= ?"
                    "      OR w.lens_expires_on >= ?)")
            params += [when, when, when]
        sql += " ORDER BY w.id DESC"
        return self._rows(self._conn.execute(sql, params).fetchall())

    def open_warranty_claim(self, order_id, component, description,
                            opened_on=None, notes="") -> int:
        """Open a claim; the component must still be under warranty."""
        order_id = self._validate_id(order_id, "order_id")
        self._check_choice(component, WARRANTY_COMPONENTS, "component")
        description = validate_name(description, "description")
        opened = parse_date(opened_on) if opened_on else date.today()
        notes = validate_optional_text(notes, "notes")
        with self.store.transaction() as conn:
            warranty = conn.execute(
                "SELECT * FROM warranties WHERE order_id = ?",
                (order_id,)).fetchone()
            if warranty is None:
                if conn.execute("SELECT 1 FROM orders WHERE id = ?",
                                (order_id,)).fetchone() is None:
                    raise NotFoundError(f"order {order_id} does not exist.")
                raise ConflictError(
                    f"Order {order_id} has no warranty (not delivered).")
            expires = warranty[f"{component}_expires_on"]
            if opened.isoformat() > expires:
                raise ConflictError(
                    f"The {component} warranty for order {order_id} "
                    f"expired on {expires}.")
            if opened.isoformat() < warranty["starts_on"]:
                raise ValidationError(
                    "opened_on must not be before the warranty start.")
            cursor = conn.execute(
                "INSERT INTO warranty_claims (warranty_id, component,"
                " description, opened_on, notes) VALUES (?, ?, ?, ?, ?)",
                (warranty["id"], component, description,
                 opened.isoformat(), notes))
            return cursor.lastrowid

    def set_claim_status(self, claim_id, status, resolved_on=None) -> dict:
        claim_id = self._validate_id(claim_id, "claim_id")
        self._check_choice(status, CLAIM_STATUSES, "status")
        resolved = parse_date(resolved_on) if resolved_on else date.today()
        with self.store.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM warranty_claims WHERE id = ?",
                (claim_id,)).fetchone()
            if row is None:
                raise NotFoundError(
                    f"warranty_claim {claim_id} does not exist.")
            current = row["status"]
            if status not in CLAIM_TRANSITIONS[current]:
                raise ConflictError(
                    f"Claim {claim_id} cannot move from {current} to "
                    f"{status}.")
            if status in ("resolved", "rejected") \
                    and resolved.isoformat() < row["opened_on"]:
                raise ValidationError(
                    "resolved_on must not be before opened_on "
                    f"({row['opened_on']}).")
            cursor = conn.execute(
                "UPDATE warranty_claims SET status = ?,"
                " resolved_on = CASE WHEN ? IN ('resolved', 'rejected')"
                "   THEN ? ELSE resolved_on END"
                " WHERE id = ? AND status = ?",
                (status, status, resolved.isoformat(), claim_id, current))
            self._require_updated(
                cursor, f"Claim {claim_id} changed concurrently.")
            return dict(conn.execute(
                "SELECT * FROM warranty_claims WHERE id = ?",
                (claim_id,)).fetchone())

    def list_warranty_claims(self, status=None, order_id=None) -> list:
        sql = ("SELECT wc.*, w.order_id FROM warranty_claims wc"
               " JOIN warranties w ON w.id = wc.warranty_id WHERE 1 = 1")
        params = []
        if status is not None:
            self._check_choice(status, CLAIM_STATUSES, "status")
            sql += " AND wc.status = ?"
            params.append(status)
        if order_id is not None:
            order_id = self._validate_id(order_id, "order_id")
            sql += " AND w.order_id = ?"
            params.append(order_id)
        sql += " ORDER BY wc.id DESC"
        return self._rows(self._conn.execute(sql, params).fetchall())

    # -- eye-exam appointments -------------------------------------------

    def _check_conflicts(self, conn, customer_id, optometrist_id, room_id,
                         start, end, exclude_id=None):
        placeholders = ", ".join("?" * len(OCCUPYING_STATUSES))
        sql = (f"SELECT id, customer_id, optometrist_id, room_id"
               f" FROM appointments WHERE status IN ({placeholders})"
               " AND start_at < ? AND ? < end_at")
        params = [*OCCUPYING_STATUSES, format_datetime(end),
                  format_datetime(start)]
        if exclude_id is not None:
            sql += " AND id != ?"
            params.append(exclude_id)
        for row in conn.execute(sql, params).fetchall():
            if row["optometrist_id"] == optometrist_id:
                raise ConflictError(
                    "The optometrist already has an appointment "
                    "overlapping this time.")
            if room_id is not None and row["room_id"] == room_id:
                raise ConflictError(
                    "The room is already booked for this time.")
            if row["customer_id"] == customer_id:
                raise ConflictError(
                    "The customer already has an appointment "
                    "overlapping this time.")

    def book_appointment(self, customer_id, optometrist_id, exam_type_id,
                         start_at, room_id=None, notes="",
                         enforce_working_hours=True) -> int:
        customer_id = self._validate_id(customer_id, "customer_id")
        optometrist_id = self._validate_id(optometrist_id, "optometrist_id")
        exam_type_id = self._validate_id(exam_type_id, "exam_type_id")
        room_id = None if room_id is None else self._validate_id(
            room_id, "room_id")
        start = parse_datetime(start_at)
        notes = validate_optional_text(notes, "notes")
        with self.store.transaction() as conn:
            return self._book_in_transaction(
                conn, customer_id, optometrist_id, exam_type_id, start,
                room_id, notes, enforce_working_hours)

    def _book_in_transaction(self, conn, customer_id, optometrist_id,
                             exam_type_id, start, room_id, notes,
                             enforce_working_hours):
        self._require_active_customer(conn, customer_id)
        optometrist = conn.execute(
            "SELECT * FROM optometrists WHERE id = ?",
            (optometrist_id,)).fetchone()
        if optometrist is None:
            raise NotFoundError(
                f"optometrist {optometrist_id} does not exist.")
        exam = conn.execute("SELECT * FROM exam_types WHERE id = ?",
                            (exam_type_id,)).fetchone()
        if exam is None:
            raise NotFoundError(
                f"exam_type {exam_type_id} does not exist.")
        if room_id is not None and conn.execute(
                "SELECT 1 FROM rooms WHERE id = ?",
                (room_id,)).fetchone() is None:
            raise NotFoundError(f"room {room_id} does not exist.")
        if exam["requires_room"] and room_id is None:
            raise ValidationError(
                f"Exam type '{exam['name']}' requires a room.")
        end = add_minutes(start, exam["duration_min"])
        if enforce_working_hours:
            hours = validate_working_hours(optometrist["working_hours"])
            if not within_working_hours(hours, start, end):
                raise ConflictError(
                    "The appointment is outside the optometrist's "
                    "working hours.")
        self._check_conflicts(conn, customer_id, optometrist_id, room_id,
                              start, end)
        cursor = conn.execute(
            "INSERT INTO appointments (customer_id, optometrist_id,"
            " exam_type_id, room_id, start_at, end_at, duration_min,"
            " price_agorot, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (customer_id, optometrist_id, exam_type_id, room_id,
             format_datetime(start), format_datetime(end),
             exam["duration_min"], exam["price_agorot"], notes))
        return cursor.lastrowid

    def get_appointment(self, appointment_id) -> dict:
        return self._fetch("appointments", appointment_id, "appointment")

    def list_appointments(self, date_from=None, date_to=None, status=None,
                          customer_id=None, optometrist_id=None) -> list:
        sql = ("SELECT a.*, c.name AS customer_name,"
               " o.name AS optometrist_name, e.name AS exam_name,"
               " r.name AS room_name FROM appointments a"
               " JOIN customers c ON c.id = a.customer_id"
               " JOIN optometrists o ON o.id = a.optometrist_id"
               " JOIN exam_types e ON e.id = a.exam_type_id"
               " LEFT JOIN rooms r ON r.id = a.room_id WHERE 1 = 1")
        params = []
        if date_from is not None:
            sql += " AND a.start_at >= ?"
            params.append(format_datetime(parse_datetime(date_from)))
        if date_to is not None:
            sql += " AND a.start_at < ?"
            params.append(format_datetime(parse_datetime(date_to)))
        if status is not None:
            self._check_choice(status, APPOINTMENT_STATUSES, "status")
            sql += " AND a.status = ?"
            params.append(status)
        if customer_id is not None:
            customer_id = self._validate_id(customer_id, "customer_id")
            sql += " AND a.customer_id = ?"
            params.append(customer_id)
        if optometrist_id is not None:
            optometrist_id = self._validate_id(
                optometrist_id, "optometrist_id")
            sql += " AND a.optometrist_id = ?"
            params.append(optometrist_id)
        sql += " ORDER BY a.start_at, a.id"
        return self._rows(self._conn.execute(sql, params).fetchall())

    def _set_appointment_status(self, appointment_id, status) -> dict:
        appointment_id = self._validate_id(
            appointment_id, "appointment_id")
        with self.store.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM appointments WHERE id = ?",
                (appointment_id,)).fetchone()
            if row is None:
                raise NotFoundError(
                    f"appointment {appointment_id} does not exist.")
            if row["status"] != "booked":
                raise ConflictError(
                    f"Appointment {appointment_id} is {row['status']}; "
                    f"only a booked appointment can become {status}.")
            if status in ("completed", "no_show"):
                start = parse_datetime(row["start_at"])
                if start > datetime.now():
                    raise ConflictError(
                        f"Cannot mark appointment {appointment_id} "
                        f"{status}: it starts at "
                        f"{format_datetime(start)}, in the future.")
            cursor = conn.execute(
                "UPDATE appointments SET status = ?"
                " WHERE id = ? AND status = 'booked'",
                (status, appointment_id))
            self._require_updated(
                cursor,
                f"Appointment {appointment_id} changed concurrently.")
            if status == "cancelled":
                self._offer_waitlist(conn, dict(row))
            return dict(conn.execute(
                "SELECT * FROM appointments WHERE id = ?",
                (appointment_id,)).fetchone())

    def complete_appointment(self, appointment_id) -> dict:
        return self._set_appointment_status(appointment_id, "completed")

    def mark_no_show(self, appointment_id) -> dict:
        return self._set_appointment_status(appointment_id, "no_show")

    def cancel_appointment(self, appointment_id) -> dict:
        return self._set_appointment_status(appointment_id, "cancelled")

    def reschedule_appointment(self, appointment_id, new_start,
                               enforce_working_hours=True) -> dict:
        appointment_id = self._validate_id(
            appointment_id, "appointment_id")
        start = parse_datetime(new_start)
        with self.store.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM appointments WHERE id = ?",
                (appointment_id,)).fetchone()
            if row is None:
                raise NotFoundError(
                    f"appointment {appointment_id} does not exist.")
            appointment = dict(row)
            if appointment["status"] != "booked":
                raise ConflictError(
                    f"Appointment {appointment_id} is "
                    f"{appointment['status']}; only a booked appointment "
                    "can be rescheduled.")
            end = add_minutes(start, appointment["duration_min"])
            if enforce_working_hours:
                optometrist = conn.execute(
                    "SELECT working_hours FROM optometrists WHERE id = ?",
                    (appointment["optometrist_id"],)).fetchone()
                hours = validate_working_hours(optometrist[0])
                if not within_working_hours(hours, start, end):
                    raise ConflictError(
                        "The new time is outside the optometrist's "
                        "working hours.")
            self._check_conflicts(
                conn, appointment["customer_id"],
                appointment["optometrist_id"], appointment["room_id"],
                start, end, exclude_id=appointment_id)
            cursor = conn.execute(
                "UPDATE appointments SET start_at = ?, end_at = ?"
                " WHERE id = ? AND status = 'booked'",
                (format_datetime(start), format_datetime(end),
                 appointment_id))
            self._require_updated(
                cursor,
                f"Appointment {appointment_id} changed concurrently.")
            return dict(conn.execute(
                "SELECT * FROM appointments WHERE id = ?",
                (appointment_id,)).fetchone())

    # -- waitlist ---------------------------------------------------------

    def add_waitlist(self, customer_id, exam_type_id, preferred_date,
                     optometrist_id=None, notes="") -> int:
        values = (
            self._validate_id(customer_id, "customer_id"),
            self._validate_id(exam_type_id, "exam_type_id"),
            None if optometrist_id is None else self._validate_id(
                optometrist_id, "optometrist_id"),
            parse_date(preferred_date).isoformat(),
            validate_optional_text(notes, "notes"),
        )
        with self.store.transaction() as conn:
            self._require_active_customer(conn, values[0])
            for table, record_id, label in (
                    ("exam_types", values[1], "exam_type"),
                    ("optometrists", values[2], "optometrist")):
                if record_id is not None and conn.execute(
                        f"SELECT 1 FROM {table} WHERE id = ?",
                        (record_id,)).fetchone() is None:
                    raise NotFoundError(
                        f"{label} {record_id} does not exist.")
            cursor = conn.execute(
                "INSERT INTO waitlist (customer_id, exam_type_id,"
                " optometrist_id, preferred_date, notes)"
                " VALUES (?, ?, ?, ?, ?)", values)
            return cursor.lastrowid

    def list_waitlist(self, status="waiting") -> list:
        sql = ("SELECT w.*, c.name AS customer_name FROM waitlist w"
               " JOIN customers c ON c.id = w.customer_id")
        params = []
        if status is not None:
            self._check_choice(status, WAITLIST_STATUSES, "status")
            sql += " WHERE w.status = ?"
            params.append(status)
        sql += " ORDER BY w.preferred_date, w.id"
        return self._rows(self._conn.execute(sql, params).fetchall())

    def set_waitlist_status(self, waitlist_id, status) -> bool:
        waitlist_id = self._validate_id(waitlist_id, "waitlist_id")
        self._check_choice(status, WAITLIST_STATUSES, "status")
        with self.store.transaction() as conn:
            row = conn.execute(
                "SELECT status FROM waitlist WHERE id = ?",
                (waitlist_id,)).fetchone()
            if row is None:
                raise NotFoundError(
                    f"waitlist {waitlist_id} does not exist.")
            current = row[0]
            if status != current and status not in \
                    WAITLIST_TRANSITIONS[current]:
                raise ConflictError(
                    f"Waitlist entry {waitlist_id} cannot move from "
                    f"{current} to {status}.")
            conn.execute(
                "UPDATE waitlist SET status = ? WHERE id = ?",
                (status, waitlist_id))
        return True

    def _offer_waitlist(self, conn, freed_appointment):
        """Mark the first matching waiting entry as offered."""
        freed_date = parse_datetime(
            freed_appointment["start_at"]).date().isoformat()
        row = conn.execute(
            "SELECT id FROM waitlist WHERE status = 'waiting'"
            " AND exam_type_id = ? AND preferred_date = ?"
            " AND (optometrist_id IS NULL OR optometrist_id = ?)"
            " ORDER BY id LIMIT 1",
            (freed_appointment["exam_type_id"], freed_date,
             freed_appointment["optometrist_id"])).fetchone()
        if row:
            conn.execute(
                "UPDATE waitlist SET status = 'offered' WHERE id = ?",
                (row[0],))

    def promote_waitlist(self, waitlist_id, start_at, optometrist_id,
                         room_id=None, enforce_working_hours=True) -> int:
        """Book a waiting/offered entry into a real appointment."""
        waitlist_id = self._validate_id(waitlist_id, "waitlist_id")
        optometrist_id = self._validate_id(optometrist_id, "optometrist_id")
        room_id = None if room_id is None else self._validate_id(
            room_id, "room_id")
        start = parse_datetime(start_at)
        with self.store.transaction() as conn:
            row = conn.execute("SELECT * FROM waitlist WHERE id = ?",
                               (waitlist_id,)).fetchone()
            if row is None:
                raise NotFoundError(
                    f"waitlist {waitlist_id} does not exist.")
            if row["status"] not in ("waiting", "offered"):
                raise ConflictError(
                    f"Waitlist entry {waitlist_id} is {row['status']}; "
                    "only waiting/offered entries can be promoted.")
            appointment_id = self._book_in_transaction(
                conn, row["customer_id"], optometrist_id,
                row["exam_type_id"], start, room_id, row["notes"],
                enforce_working_hours)
            conn.execute(
                "UPDATE waitlist SET status = 'booked' WHERE id = ?",
                (waitlist_id,))
            return appointment_id

    # -- demo seed --------------------------------------------------------

    def seed_demo(self) -> dict:
        """Seed a fictional optical shop into an empty database."""
        with self.store.transaction():
            counts = self.store.counts()
            if any(counts.values()):
                raise ConflictError(
                    "Demo data can only be seeded into an empty "
                    "database.")
            return self._seed_demo()

    def _seed_demo(self) -> dict:
        today = date.today()

        def workday(offset):
            day = today + timedelta(days=offset)
            while day.weekday() == 5:  # Saturday closed
                day += timedelta(days=1)
            return day

        optometrist = self.add_optometrist(
            "Demo Optometrist", license_no="DEMO-OPT-1",
            specialties="Refraction, contact lenses")
        room = self.add_room("Exam Room 1", equipment="Phoropter, slit lamp")
        exam = self.add_exam_type("Full eye exam", 30, 15000)
        lab = self.add_supplier("Demo Lens Lab", kind="lab",
                                phone="03-0000000")
        self.add_supplier("Demo Frame Co", kind="frames",
                          phone="03-0000001")
        customers = [
            self.add_customer("Demo Customer One", phone="050-0000001",
                              birth_year=1985),
            self.add_customer("Demo Customer Two", phone="050-0000002",
                              birth_year=1972),
            self.add_customer("Demo Customer Three", phone="050-0000003",
                              birth_year=1998),
            self.add_customer("Demo Customer Four", phone="050-0000004",
                              birth_year=1960),
        ]
        prescriptions = [
            self.add_prescription(
                customers[0], "-2.50", "-2.75", r_cyl="-0.75", r_axis=180,
                l_cyl="-0.50", l_axis=175, pd_mm="63.5",
                prescriber="Demo Optometrist",
                issued_on=(today - timedelta(days=30)).isoformat()),
            self.add_prescription(
                customers[1], "+1.25", "+1.50", r_add="+2.00",
                l_add="+2.00", pd_mm="64.0",
                prescriber="Demo Optometrist",
                issued_on=(today - timedelta(days=700)).isoformat()),
            self.add_prescription(
                customers[2], "-5.00", "-4.75", r_cyl="-1.25", r_axis=10,
                l_cyl="-1.00", l_axis=170, pd_mm="61.0",
                prescriber="External clinic (demo)",
                issued_on=(today - timedelta(days=90)).isoformat()),
        ]
        frames = [
            self.add_frame("DemoBrand", "Aviator Classic", 54900,
                           color="Gold", size="58-14", sku="DB-AV-58",
                           cost_agorot=21000, stock_qty=4),
            self.add_frame("DemoBrand", "Round Retro", 42900,
                           color="Tortoise", size="49-21", sku="DB-RR-49",
                           cost_agorot=16000, stock_qty=2),
            self.add_frame("NorthPeak", "Sport Wrap", 64900,
                           color="Black", size="62-15", sku="NP-SW-62",
                           cost_agorot=26000, stock_qty=1),
        ]
        lenses = [
            self.add_lens("Demo Single Vision 1.60 AR", 39900,
                          lens_type="single", refractive_index="1.60",
                          coatings="Anti-reflective, scratch resistant",
                          supplier_id=lab, cost_agorot=12000),
            self.add_lens("Demo Progressive 1.67 Premium", 129900,
                          lens_type="progressive",
                          refractive_index="1.67",
                          coatings="Anti-reflective, blue-light filter",
                          supplier_id=lab, cost_agorot=52000),
        ]
        delivered = self.create_order(
            customers[0], prescription_id=prescriptions[0],
            frame_id=frames[0], lens_id=lenses[0],
            extras=[{"description": "Hard case", "qty": 1,
                     "unit_price_agorot": 4900}],
            deposit_agorot=50000, deposit_method="card",
            promised_on=workday(7).isoformat())
        self.set_order_status(delivered["id"], "sent_to_lab")
        lab_order = self.create_lab_order(
            delivered["id"], lab, reference="DEMO-LAB-1",
            expected_on=workday(5).isoformat(), cost_agorot=12000)
        self.set_lab_order_status(lab_order, "sent")
        self.set_lab_order_status(lab_order, "received")
        self.set_order_status(delivered["id"], "in_production")
        self.set_order_status(delivered["id"], "ready")
        self.set_order_status(delivered["id"], "delivered")
        self.record_payment(
            delivered["id"], delivered["balance_agorot"], method="card")
        in_lab = self.create_order(
            customers[1], prescription_id=prescriptions[1],
            frame_id=frames[1], lens_id=lenses[1],
            discount_agorot=10000, deposit_agorot=80000,
            promised_on=workday(10).isoformat(),
            due_on=workday(10).isoformat())
        self.set_order_status(in_lab["id"], "sent_to_lab")
        self.create_lab_order(in_lab["id"], lab, reference="DEMO-LAB-2",
                              expected_on=workday(8).isoformat(),
                              cost_agorot=52000)
        self.create_order(
            customers[2], prescription_id=prescriptions[2],
            frame_id=frames[2], lens_id=lenses[0],
            promised_on=workday(12).isoformat())
        self.book_appointment(
            customers[3], optometrist, exam,
            f"{workday(0).isoformat()} 10:00", room_id=room)
        self.book_appointment(
            customers[0], optometrist, exam,
            f"{workday(1).isoformat()} 11:00", room_id=room)
        self.add_waitlist(customers[2], exam, workday(1).isoformat(),
                          optometrist_id=optometrist)
        return self.store.counts()
