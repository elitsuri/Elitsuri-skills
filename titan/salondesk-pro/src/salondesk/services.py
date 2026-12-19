"""Business logic for SalonDesk Pro.

``SalonService`` is the single entry point used by the CLI and the web
UI. Every multi-step operation runs inside ``Store.transaction()``
(which holds the store lock and a ``BEGIN IMMEDIATE`` write lock), so
concurrent callers cannot double-book a stylist/station, complete an
appointment twice, oversell stock, overpay a charge, or over-redeem a
gift card.

Money is integer cents; VAT and commission are integer basis points
(default VAT 1800 bp = 18%).
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from .domain import (
    DEFAULT_VAT_BP,
    MAX_QUANTITY,
    add_minutes,
    format_datetime,
    now_local_iso,
    overlaps,
    parse_date,
    parse_datetime,
    today_iso,
    validate_bp,
    validate_cents,
    validate_email,
    validate_int,
    validate_name,
    validate_optional_text,
    vat_amount,
)
from .errors import ConflictError, NotFoundError, ValidationError

APPOINTMENT_STATUSES = ("scheduled", "confirmed", "completed", "cancelled", "no_show")
ACTIVE_APPOINTMENT_STATUSES = ("scheduled", "confirmed")
CHARGE_STATUSES = ("open", "partial", "paid", "void")
WAITLIST_STATUSES = ("waiting", "offered", "booked", "cancelled", "expired", "done")
# Methods a human may record manually. "gift_card" is deliberately not
# here: a gift-card payment may only be created by redeem_gift_card,
# which decrements a real card balance in the same transaction. Cash
# reports exclude gift_card redemption payments (the cash was counted
# when the card was sold), so they are never double-counted.
PAYMENT_METHODS = ("cash", "card", "transfer", "other")
ALL_PAYMENT_METHODS = PAYMENT_METHODS + ("gift_card",)


class SalonService:
    """All salon operations, backed by a :class:`~salondesk.store.Store`."""

    def __init__(self, store):
        self.store = store

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    @property
    def _conn(self):
        return self.store.conn

    @staticmethod
    def _row(row):
        return dict(row) if row is not None else None

    @staticmethod
    def _rows(rows):
        return [dict(r) for r in rows]

    @staticmethod
    def _validate_id(value, field):
        return validate_int(value, field, minimum=1, maximum=10**12)

    def _fetch(self, table, record_id, label):
        record_id = self._validate_id(record_id, f"{label}_id")
        row = self._conn.execute(
            f"SELECT * FROM {table} WHERE id = ?", (record_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"{label} {record_id} not found.")
        return dict(row)

    @staticmethod
    def _optional_date(value, field):
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        try:
            return parse_date(value).isoformat()
        except ValidationError:
            raise ValidationError(f"{field} must be a valid YYYY-MM-DD date.") from None

    # ------------------------------------------------------------------
    # Clients
    # ------------------------------------------------------------------
    def add_client(self, name, phone="", email="", notes="", birthday=None) -> int:
        name = validate_name(name)
        phone = validate_optional_text(phone, "phone", max_length=50)
        email = validate_email(email)
        notes = validate_optional_text(notes, "notes")
        birthday_iso = self._optional_date(birthday, "birthday")
        with self.store.transaction():
            cur = self._conn.execute(
                "INSERT INTO clients (name, phone, email, notes, birthday, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (name, phone, email, notes, birthday_iso, now_local_iso()),
            )
            return cur.lastrowid

    def list_clients(self, active_only=False) -> list:
        sql = "SELECT * FROM clients"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY name, id"
        with self.store.lock:
            return self._rows(self._conn.execute(sql).fetchall())

    def get_client(self, client_id) -> dict:
        with self.store.lock:
            return self._fetch("clients", client_id, "client")

    def deactivate_client(self, client_id) -> bool:
        with self.store.transaction():
            self._fetch("clients", client_id, "client")
            self._conn.execute(
                "UPDATE clients SET active = 0 WHERE id = ?", (client_id,)
            )
            return True

    # ------------------------------------------------------------------
    # Stylists, services, stations
    # ------------------------------------------------------------------
    def add_stylist(self, name, role="stylist", commission_bp=3000) -> int:
        name = validate_name(name)
        role = validate_name(role, "role", max_length=100)
        commission_bp = validate_bp(commission_bp, "commission_bp")
        with self.store.transaction():
            cur = self._conn.execute(
                "INSERT INTO stylists (name, role, commission_bp) VALUES (?, ?, ?)",
                (name, role, commission_bp),
            )
            return cur.lastrowid

    def list_stylists(self) -> list:
        with self.store.lock:
            return self._rows(
                self._conn.execute(
                    "SELECT * FROM stylists ORDER BY name, id"
                ).fetchall()
            )

    def add_service(self, name, duration_min, price_cents, category="") -> int:
        name = validate_name(name)
        duration_min = validate_int(
            duration_min, "duration_min", minimum=1, maximum=24 * 60
        )
        price_cents = validate_cents(price_cents, "price_cents")
        category = validate_optional_text(category, "category", max_length=100)
        with self.store.transaction():
            cur = self._conn.execute(
                "INSERT INTO services (name, duration_min, price_cents, category) "
                "VALUES (?, ?, ?, ?)",
                (name, duration_min, price_cents, category),
            )
            return cur.lastrowid

    def list_services(self) -> list:
        with self.store.lock:
            return self._rows(
                self._conn.execute(
                    "SELECT * FROM services ORDER BY category, name, id"
                ).fetchall()
            )

    def add_station(self, name) -> int:
        name = validate_name(name)
        with self.store.transaction():
            cur = self._conn.execute(
                "INSERT INTO stations (name) VALUES (?)", (name,)
            )
            return cur.lastrowid

    def list_stations(self) -> list:
        with self.store.lock:
            return self._rows(
                self._conn.execute(
                    "SELECT * FROM stations ORDER BY name, id"
                ).fetchall()
            )

    # ------------------------------------------------------------------
    # Appointments
    # ------------------------------------------------------------------
    def _check_conflicts(self, stylist_id, station_id, start, end, exclude_id=None):
        rows = self._conn.execute(
            "SELECT * FROM appointments WHERE status IN ('scheduled', 'confirmed') "
            "AND (stylist_id = ? OR station_id = ?)",
            (stylist_id, station_id),
        ).fetchall()
        for row in rows:
            if exclude_id is not None and row["id"] == exclude_id:
                continue
            if overlaps(start, end, row["start_at"], row["end_at"]):
                who = "stylist" if row["stylist_id"] == stylist_id else "station"
                raise ConflictError(
                    f"The {who} is already booked from {row['start_at']} "
                    f"to {row['end_at']} (appointment {row['id']})."
                )

    def book_appointment(
        self, client_id, stylist_id, service_id, station_id, start, notes=""
    ) -> int:
        notes = validate_optional_text(notes, "notes")
        start_dt = parse_datetime(start)
        with self.store.transaction():
            client = self._fetch("clients", client_id, "client")
            stylist = self._fetch("stylists", stylist_id, "stylist")
            service = self._fetch("services", service_id, "service")
            station = self._fetch("stations", station_id, "station")
            for label, record in (
                ("client", client),
                ("stylist", stylist),
                ("service", service),
                ("station", station),
            ):
                if not record["active"]:
                    raise ConflictError(f"Cannot book: {label} is inactive.")
            end_dt = add_minutes(start_dt, service["duration_min"])
            self._check_conflicts(stylist_id, station_id, start_dt, end_dt)
            cur = self._conn.execute(
                "INSERT INTO appointments (client_id, stylist_id, service_id, "
                "station_id, start_at, end_at, duration_min, price_cents, "
                "status, notes, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'scheduled', ?, ?)",
                (
                    client_id,
                    stylist_id,
                    service_id,
                    station_id,
                    format_datetime(start_dt),
                    format_datetime(end_dt),
                    service["duration_min"],
                    service["price_cents"],
                    notes,
                    now_local_iso(),
                ),
            )
            return cur.lastrowid

    def get_appointment(self, appointment_id) -> dict:
        with self.store.lock:
            return self._fetch("appointments", appointment_id, "appointment")

    def list_appointments(self, date_from=None, date_to=None, status=None) -> list:
        clauses, params = [], []
        if status is not None:
            if status not in APPOINTMENT_STATUSES:
                raise ValidationError(
                    f"status must be one of {', '.join(APPOINTMENT_STATUSES)}."
                )
            clauses.append("status = ?")
            params.append(status)
        if date_from is not None:
            clauses.append("start_at >= ?")
            params.append(format_datetime(parse_datetime(date_from)))
        if date_to is not None:
            if isinstance(date_to, str) and len(date_to.strip()) == 10:
                # A bare date means "through the end of that day".
                # Compare the date part directly: adding a day would
                # overflow for 9999-12-31.
                clauses.append("substr(start_at, 1, 10) <= ?")
                params.append(parse_date(date_to).isoformat())
            elif isinstance(date_to, date) and not hasattr(date_to, "hour"):
                clauses.append("substr(start_at, 1, 10) <= ?")
                params.append(date_to.isoformat())
            else:
                clauses.append("start_at <= ?")
                params.append(format_datetime(parse_datetime(date_to)))
        sql = "SELECT * FROM appointments"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY start_at, id"
        with self.store.lock:
            return self._rows(self._conn.execute(sql, params).fetchall())

    def reschedule_appointment(self, appointment_id, new_start) -> bool:
        start_dt = parse_datetime(new_start)
        with self.store.transaction():
            appt = self._fetch("appointments", appointment_id, "appointment")
            if appt["status"] not in ACTIVE_APPOINTMENT_STATUSES:
                raise ConflictError(
                    f"Cannot reschedule an appointment with status "
                    f"'{appt['status']}'."
                )
            end_dt = add_minutes(start_dt, appt["duration_min"])
            self._check_conflicts(
                appt["stylist_id"],
                appt["station_id"],
                start_dt,
                end_dt,
                exclude_id=appointment_id,
            )
            self._conn.execute(
                "UPDATE appointments SET start_at = ?, end_at = ? WHERE id = ?",
                (format_datetime(start_dt), format_datetime(end_dt), appointment_id),
            )
            return True

    def cancel_appointment(self, appointment_id) -> bool:
        with self.store.transaction():
            appt = self._fetch("appointments", appointment_id, "appointment")
            if appt["status"] not in ACTIVE_APPOINTMENT_STATUSES:
                raise ConflictError(
                    f"Cannot cancel an appointment with status '{appt['status']}'."
                )
            self._conn.execute(
                "UPDATE appointments SET status = 'cancelled' WHERE id = ?",
                (appointment_id,),
            )
            return True

    def mark_no_show(self, appointment_id, fee_cents=None):
        """Mark a no-show; optionally create a fee charge. Returns charge id or None."""
        if fee_cents is not None:
            fee_cents = validate_cents(fee_cents, "fee_cents")
        with self.store.transaction():
            appt = self._fetch("appointments", appointment_id, "appointment")
            if appt["status"] not in ACTIVE_APPOINTMENT_STATUSES:
                raise ConflictError(
                    f"Cannot mark no-show for status '{appt['status']}'."
                )
            self._conn.execute(
                "UPDATE appointments SET status = 'no_show' WHERE id = ?",
                (appointment_id,),
            )
            if fee_cents:
                return self.create_charge(
                    appt["client_id"],
                    "No-show fee",
                    fee_cents,
                    due_on=today_iso(),
                    appointment_id=appointment_id,
                )
            return None

    def complete_appointment(self, appointment_id, package_id=None):
        """Complete an appointment.

        With a package: validates ownership, remaining sessions and
        expiry, consumes one session and returns ``None`` (no charge).
        Otherwise creates a charge from the booked price snapshot and
        returns its id. Completing twice fails atomically.
        """
        with self.store.transaction():
            appt = self._fetch("appointments", appointment_id, "appointment")
            if appt["status"] not in ACTIVE_APPOINTMENT_STATUSES:
                raise ConflictError(
                    f"Cannot complete an appointment with status "
                    f"'{appt['status']}'."
                )
            if package_id is not None:
                package = self._fetch("packages", package_id, "package")
                if package["client_id"] != appt["client_id"]:
                    raise ConflictError(
                        "Package belongs to a different client."
                    )
                if not package["active"]:
                    raise ConflictError("Package is inactive.")
                if package["used_sessions"] >= package["total_sessions"]:
                    raise ConflictError("Package has no sessions left.")
                if package["expires_on"] and package["expires_on"] < today_iso():
                    raise ConflictError("Package has expired.")
                cur = self._conn.execute(
                    "UPDATE packages SET used_sessions = used_sessions + 1 "
                    "WHERE id = ? AND used_sessions < total_sessions",
                    (package_id,),
                )
                if cur.rowcount != 1:
                    raise ConflictError("Package has no sessions left.")
                cur = self._conn.execute(
                    "UPDATE appointments SET status = 'completed', package_id = ? "
                    "WHERE id = ? AND status IN ('scheduled', 'confirmed')",
                    (package_id, appointment_id),
                )
                if cur.rowcount != 1:
                    raise ConflictError("Appointment was already completed.")
                return None
            cur = self._conn.execute(
                "UPDATE appointments SET status = 'completed' WHERE id = ? "
                "AND status IN ('scheduled', 'confirmed')",
                (appointment_id,),
            )
            if cur.rowcount != 1:
                raise ConflictError("Appointment was already completed.")
            service = self._fetch("services", appt["service_id"], "service")
            return self.create_charge(
                appt["client_id"],
                f"Appointment: {service['name']}",
                appt["price_cents"],
                due_on=today_iso(),
                appointment_id=appointment_id,
            )

    # ------------------------------------------------------------------
    # Packages
    # ------------------------------------------------------------------
    def buy_package(self, client_id, name, total_sessions, price_cents,
                    expires_on=None) -> dict:
        name = validate_name(name)
        total_sessions = validate_int(
            total_sessions, "total_sessions", minimum=1, maximum=10000
        )
        price_cents = validate_cents(price_cents, "price_cents")
        expires_iso = self._optional_date(expires_on, "expires_on")
        with self.store.transaction():
            self._fetch("clients", client_id, "client")
            cur = self._conn.execute(
                "INSERT INTO packages (client_id, name, total_sessions, "
                "price_cents, expires_on) VALUES (?, ?, ?, ?, ?)",
                (client_id, name, total_sessions, price_cents, expires_iso),
            )
            package_id = cur.lastrowid
            charge_id = self.create_charge(
                client_id,
                f"Package: {name} ({total_sessions} sessions)",
                price_cents,
                due_on=today_iso(),
                package_id=package_id,
            )
            return {"package_id": package_id, "charge_id": charge_id}

    def list_packages(self, client_id=None) -> list:
        sql = "SELECT * FROM packages"
        params = []
        if client_id is not None:
            self._validate_id(client_id, "client_id")
            sql += " WHERE client_id = ?"
            params.append(client_id)
        sql += " ORDER BY id"
        with self.store.lock:
            return self._rows(self._conn.execute(sql, params).fetchall())

    # ------------------------------------------------------------------
    # Products and stock
    # ------------------------------------------------------------------
    def add_product(self, sku, name, stock=0, cost_cents=0, price_cents=0,
                    reorder_level=5) -> int:
        sku = validate_name(sku, "sku", max_length=100)
        name = validate_name(name)
        stock = validate_int(stock, "stock", minimum=0, maximum=MAX_QUANTITY)
        cost_cents = validate_cents(cost_cents, "cost_cents")
        price_cents = validate_cents(price_cents, "price_cents")
        reorder_level = validate_int(
            reorder_level, "reorder_level", minimum=0, maximum=MAX_QUANTITY
        )
        with self.store.transaction():
            try:
                cur = self._conn.execute(
                    "INSERT INTO products (sku, name, stock, cost_cents, "
                    "price_cents, reorder_level) VALUES (?, ?, ?, ?, ?, ?)",
                    (sku, name, stock, cost_cents, price_cents, reorder_level),
                )
            except sqlite3.IntegrityError:
                raise ConflictError(f"SKU '{sku}' already exists.") from None
            product_id = cur.lastrowid
            if stock:
                self._conn.execute(
                    "INSERT INTO stock_movements (product_id, delta, reason, "
                    "created_at) VALUES (?, ?, 'initial stock', ?)",
                    (product_id, stock, now_local_iso()),
                )
            return product_id

    def list_products(self) -> list:
        with self.store.lock:
            return self._rows(
                self._conn.execute(
                    "SELECT * FROM products ORDER BY name, id"
                ).fetchall()
            )

    def adjust_stock(self, product_id, delta, reason="") -> int:
        """Adjust stock by ``delta`` (may be negative); never below zero."""
        delta = validate_int(
            delta, "delta", minimum=-MAX_QUANTITY, maximum=MAX_QUANTITY
        )
        reason = validate_optional_text(reason, "reason", max_length=500)
        with self.store.transaction():
            product = self._fetch("products", product_id, "product")
            new_stock = product["stock"] + delta
            if new_stock < 0:
                raise ConflictError(
                    f"Stock cannot go negative (have {product['stock']}, "
                    f"adjustment {delta})."
                )
            if delta != 0:
                cur = self._conn.execute(
                    "UPDATE products SET stock = stock + ? "
                    "WHERE id = ? AND stock + ? >= 0",
                    (delta, product_id, delta),
                )
                if cur.rowcount != 1:
                    raise ConflictError("Stock cannot go negative.")
                self._conn.execute(
                    "INSERT INTO stock_movements (product_id, delta, reason, "
                    "created_at) VALUES (?, ?, ?, ?)",
                    (product_id, delta, reason or "adjustment", now_local_iso()),
                )
            return new_stock

    def sell_product(self, client_id, product_id, qty=1) -> int:
        """Sell ``qty`` units: decrement stock, log movement, create charge."""
        qty = validate_int(qty, "qty", minimum=1, maximum=MAX_QUANTITY)
        with self.store.transaction():
            self._fetch("clients", client_id, "client")
            product = self._fetch("products", product_id, "product")
            if not product["active"]:
                raise ConflictError("Product is inactive.")
            if product["stock"] < qty:
                raise ConflictError(
                    f"Not enough stock: have {product['stock']}, need {qty}."
                )
            cur = self._conn.execute(
                "UPDATE products SET stock = stock - ? "
                "WHERE id = ? AND stock >= ?",
                (qty, product_id, qty),
            )
            if cur.rowcount != 1:
                raise ConflictError("Not enough stock.")
            self._conn.execute(
                "INSERT INTO stock_movements (product_id, delta, reason, "
                "created_at) VALUES (?, ?, 'sale', ?)",
                (product_id, -qty, now_local_iso()),
            )
            subtotal = product["price_cents"] * qty
            validate_cents(subtotal, "subtotal_cents")
            return self.create_charge(
                client_id,
                f"Product sale: {product['name']} x{qty}",
                subtotal,
                due_on=today_iso(),
                product_id=product_id,
                qty=qty,
            )

    # ------------------------------------------------------------------
    # Charges and payments
    # ------------------------------------------------------------------
    def create_charge(self, client_id, description, subtotal_cents,
                      discount_cents=0, vat_bp=DEFAULT_VAT_BP, due_on=None,
                      appointment_id=None, package_id=None, product_id=None,
                      qty=None) -> int:
        """Create a charge. ``package_id``/``product_id``+``qty`` link the
        charge to what it sold, so voiding it can reverse the effect."""
        description = validate_name(description, "description", max_length=500)
        if package_id is not None:
            package_id = self._validate_id(package_id, "package_id")
        if product_id is not None:
            product_id = self._validate_id(product_id, "product_id")
            qty = validate_int(qty, "qty", minimum=1, maximum=MAX_QUANTITY)
        elif qty is not None:
            raise ValidationError("qty requires product_id.")
        subtotal_cents = validate_cents(subtotal_cents, "subtotal_cents")
        discount_cents = validate_cents(discount_cents, "discount_cents")
        vat_bp = validate_bp(vat_bp, "vat_bp")
        if discount_cents > subtotal_cents:
            raise ValidationError("discount_cents cannot exceed subtotal_cents.")
        due_iso = self._optional_date(due_on, "due_on")
        vat = vat_amount(subtotal_cents - discount_cents, vat_bp)
        total = subtotal_cents - discount_cents + vat
        validate_cents(total, "total_cents")
        with self.store.transaction():
            self._fetch("clients", client_id, "client")
            if appointment_id is not None:
                self._fetch("appointments", appointment_id, "appointment")
            if package_id is not None:
                self._fetch("packages", package_id, "package")
            if product_id is not None:
                self._fetch("products", product_id, "product")
            status = "paid" if total == 0 else "open"
            cur = self._conn.execute(
                "INSERT INTO charges (client_id, appointment_id, description, "
                "subtotal_cents, discount_cents, vat_cents, total_cents, "
                "status, due_on, created_at, package_id, product_id, qty) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    client_id,
                    appointment_id,
                    description,
                    subtotal_cents,
                    discount_cents,
                    vat,
                    total,
                    status,
                    due_iso,
                    now_local_iso(),
                    package_id,
                    product_id,
                    qty,
                ),
            )
            return cur.lastrowid

    def get_charge(self, charge_id) -> dict:
        with self.store.lock:
            return self._fetch("charges", charge_id, "charge")

    def list_charges(self, client_id=None, status=None) -> list:
        clauses, params = [], []
        if client_id is not None:
            self._validate_id(client_id, "client_id")
            clauses.append("client_id = ?")
            params.append(client_id)
        if status is not None:
            if status not in CHARGE_STATUSES:
                raise ValidationError(
                    f"status must be one of {', '.join(CHARGE_STATUSES)}."
                )
            clauses.append("status = ?")
            params.append(status)
        sql = "SELECT * FROM charges"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self.store.lock:
            return self._rows(self._conn.execute(sql, params).fetchall())

    def _apply_payment(self, charge, amount_cents, method):
        """Insert a payment row and update the charge. Caller holds the tx."""
        remaining = charge["total_cents"] - charge["paid_cents"]
        if amount_cents > remaining:
            raise ConflictError(
                f"Payment {amount_cents} exceeds remaining balance {remaining}."
            )
        cur = self._conn.execute(
            "INSERT INTO payments (charge_id, amount_cents, method, created_at) "
            "VALUES (?, ?, ?, ?)",
            (charge["id"], amount_cents, method, now_local_iso()),
        )
        new_paid = charge["paid_cents"] + amount_cents
        new_status = "paid" if new_paid >= charge["total_cents"] else "partial"
        self._conn.execute(
            "UPDATE charges SET paid_cents = ?, status = ? WHERE id = ?",
            (new_paid, new_status, charge["id"]),
        )
        return cur.lastrowid

    def record_payment(self, charge_id, amount_cents, method="cash") -> int:
        amount_cents = validate_cents(
            amount_cents, "amount_cents", allow_zero=False
        )
        if method == "gift_card":
            raise ValidationError(
                "method 'gift_card' cannot be recorded manually; redeem a "
                "real gift card against the charge instead."
            )
        if method not in PAYMENT_METHODS:
            raise ValidationError(
                f"method must be one of {', '.join(PAYMENT_METHODS)}."
            )
        with self.store.transaction():
            charge = self._fetch("charges", charge_id, "charge")
            if charge["status"] == "void":
                raise ConflictError("Cannot pay a void charge.")
            if charge["status"] == "paid":
                raise ConflictError("Charge is already paid.")
            return self._apply_payment(charge, amount_cents, method)

    def void_charge(self, charge_id) -> bool:
        """Void an unpaid charge, reversing what it sold.

        A package charge deactivates its package (blocked with
        :class:`ConflictError` once any session has been used, since
        those sessions were really delivered). A product-sale charge
        restores the stock and logs a reversal movement. Charges
        created before linkage existed have no package/product link
        and void without reversal. Appointment charges need no
        reversal here: commission reports exclude appointments whose
        only charge is void.
        """
        with self.store.transaction():
            charge = self._fetch("charges", charge_id, "charge")
            if charge["status"] == "void":
                raise ConflictError("Charge is already void.")
            if charge["paid_cents"] != 0:
                raise ConflictError(
                    "Only a charge with no payments can be voided."
                )
            package_id = charge.get("package_id")
            if package_id is not None:
                package = self._fetch("packages", package_id, "package")
                if package["used_sessions"] > 0:
                    raise ConflictError(
                        "Cannot void: package sessions have already been "
                        f"used ({package['used_sessions']} of "
                        f"{package['total_sessions']})."
                    )
            product_id = charge.get("product_id")
            qty = charge.get("qty") or 0
            if product_id is not None and qty:
                self._fetch("products", product_id, "product")
            self._conn.execute(
                "UPDATE charges SET status = 'void' WHERE id = ?", (charge_id,)
            )
            if package_id is not None:
                self._conn.execute(
                    "UPDATE packages SET active = 0 WHERE id = ?", (package_id,)
                )
            if product_id is not None and qty:
                self._conn.execute(
                    "UPDATE products SET stock = stock + ? WHERE id = ?",
                    (qty, product_id),
                )
                self._conn.execute(
                    "INSERT INTO stock_movements (product_id, delta, reason, "
                    "created_at) VALUES (?, ?, ?, ?)",
                    (product_id, qty, f"void of charge {charge_id}",
                     now_local_iso()),
                )
            return True

    # ------------------------------------------------------------------
    # Waitlist
    # ------------------------------------------------------------------
    def add_waitlist(self, client_id, service_id, preferred_date, notes="") -> int:
        notes = validate_optional_text(notes, "notes")
        preferred_iso = parse_date(preferred_date).isoformat()
        with self.store.transaction():
            self._fetch("clients", client_id, "client")
            self._fetch("services", service_id, "service")
            cur = self._conn.execute(
                "INSERT INTO waitlist (client_id, service_id, preferred_date, "
                "notes, created_at) VALUES (?, ?, ?, ?, ?)",
                (client_id, service_id, preferred_iso, notes, now_local_iso()),
            )
            return cur.lastrowid

    def list_waitlist(self, status="waiting") -> list:
        sql = "SELECT * FROM waitlist"
        params = []
        if status is not None:
            if status not in WAITLIST_STATUSES:
                raise ValidationError(
                    f"status must be one of {', '.join(WAITLIST_STATUSES)}."
                )
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY preferred_date, id"
        with self.store.lock:
            return self._rows(self._conn.execute(sql, params).fetchall())

    def set_waitlist_status(self, waitlist_id, status) -> bool:
        if status not in WAITLIST_STATUSES:
            raise ValidationError(
                f"status must be one of {', '.join(WAITLIST_STATUSES)}."
            )
        with self.store.transaction():
            self._fetch("waitlist", waitlist_id, "waitlist entry")
            self._conn.execute(
                "UPDATE waitlist SET status = ? WHERE id = ?",
                (status, waitlist_id),
            )
            return True

    # ------------------------------------------------------------------
    # Gift cards
    # ------------------------------------------------------------------
    def issue_gift_card(self, code, amount_cents, client_id=None) -> int:
        code = validate_name(code, "code", max_length=100)
        amount_cents = validate_cents(
            amount_cents, "amount_cents", allow_zero=False
        )
        with self.store.transaction():
            if client_id is not None:
                self._fetch("clients", client_id, "client")
            try:
                cur = self._conn.execute(
                    "INSERT INTO gift_cards (code, client_id, balance_cents, "
                    "initial_cents) VALUES (?, ?, ?, ?)",
                    (code, client_id, amount_cents, amount_cents),
                )
            except sqlite3.IntegrityError:
                raise ConflictError(f"Gift card code '{code}' already exists.") from None
            return cur.lastrowid

    def redeem_gift_card(self, code, charge_id, amount_cents=None) -> int:
        """Redeem a gift card against a charge; returns amount redeemed.

        With ``amount_cents=None`` redeems the smaller of the card
        balance and the charge's remaining balance. Acts as a payment.
        """
        code = validate_name(code, "code", max_length=100)
        if amount_cents is not None:
            amount_cents = validate_cents(
                amount_cents, "amount_cents", allow_zero=False
            )
        with self.store.transaction():
            row = self._conn.execute(
                "SELECT * FROM gift_cards WHERE code = ?", (code,)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"gift card '{code}' not found.")
            card = dict(row)
            if not card["active"]:
                raise ConflictError("Gift card is inactive.")
            if card["balance_cents"] <= 0:
                raise ConflictError("Gift card has no balance left.")
            charge = self._fetch("charges", charge_id, "charge")
            if charge["status"] == "void":
                raise ConflictError("Cannot pay a void charge.")
            if charge["status"] == "paid":
                raise ConflictError("Charge is already paid.")
            remaining = charge["total_cents"] - charge["paid_cents"]
            amount = (
                min(card["balance_cents"], remaining)
                if amount_cents is None
                else amount_cents
            )
            if amount > card["balance_cents"]:
                raise ConflictError(
                    f"Amount {amount} exceeds gift card balance "
                    f"{card['balance_cents']}."
                )
            if amount > remaining:
                raise ConflictError(
                    f"Amount {amount} exceeds remaining balance {remaining}."
                )
            cur = self._conn.execute(
                "UPDATE gift_cards SET balance_cents = balance_cents - ? "
                "WHERE id = ? AND balance_cents >= ?",
                (amount, card["id"], amount),
            )
            if cur.rowcount != 1:
                raise ConflictError("Gift card has insufficient balance.")
            self._apply_payment(charge, amount, "gift_card")
            return amount

    # ------------------------------------------------------------------
    # Expenses
    # ------------------------------------------------------------------
    def add_expense(self, description, amount_cents, category="",
                    spent_on=None) -> int:
        description = validate_name(description, "description", max_length=500)
        amount_cents = validate_cents(
            amount_cents, "amount_cents", allow_zero=False
        )
        category = validate_optional_text(category, "category", max_length=100)
        spent_iso = self._optional_date(spent_on, "spent_on") or today_iso()
        with self.store.transaction():
            cur = self._conn.execute(
                "INSERT INTO expenses (description, amount_cents, category, "
                "spent_on) VALUES (?, ?, ?, ?)",
                (description, amount_cents, category, spent_iso),
            )
            return cur.lastrowid

    def list_expenses(self) -> list:
        with self.store.lock:
            return self._rows(
                self._conn.execute(
                    "SELECT * FROM expenses ORDER BY spent_on, id"
                ).fetchall()
            )

    # ------------------------------------------------------------------
    # Demo data (fictional)
    # ------------------------------------------------------------------
    def _counts(self):
        tables = (
            "clients", "stylists", "services", "stations", "appointments",
            "packages", "products", "charges", "waitlist", "gift_cards",
            "expenses",
        )
        return {
            table: self._conn.execute(
                f"SELECT COUNT(*) AS n FROM {table}"
            ).fetchone()["n"]
            for table in tables
        }

    def seed_demo(self) -> dict:
        """Insert fictional demo data once; return row counts.

        Idempotent: if any client already exists, nothing is inserted
        and the current counts are returned.
        """
        with self.store.transaction():
            existing = self._conn.execute(
                "SELECT COUNT(*) AS n FROM clients"
            ).fetchone()["n"]
            if existing:
                return self._counts()
            today = date.today()
            tomorrow = today + timedelta(days=1)
            clients = [
                self.add_client("Demo Client One", phone="050-0000001",
                                email="one@example.com"),
                self.add_client("Demo Client Two", phone="050-0000002",
                                email="two@example.com"),
                self.add_client("Demo Client Three", phone="050-0000003"),
                self.add_client("Demo Client Four", phone="050-0000004"),
            ]
            stylists = [
                self.add_stylist("Demo Stylist Alpha", "senior stylist", 3500),
                self.add_stylist("Demo Stylist Beta", "stylist", 3000),
                self.add_stylist("Demo Barber Gamma", "barber", 3000),
            ]
            services = [
                self.add_service("Haircut", 45, 12000, "hair"),
                self.add_service("Color Treatment", 90, 32000, "color"),
                self.add_service("Beard Trim", 30, 6000, "barber"),
                self.add_service("Blowout", 40, 9000, "hair"),
                self.add_service("Kids Haircut", 30, 7000, "hair"),
            ]
            stations = [
                self.add_station("Station 1"),
                self.add_station("Station 2"),
                self.add_station("Barber Chair"),
            ]
            self.book_appointment(
                clients[0], stylists[0], services[0], stations[0],
                f"{today.isoformat()} 10:00", notes="Demo appointment",
            )
            self.book_appointment(
                clients[1], stylists[1], services[1], stations[1],
                f"{today.isoformat()} 11:00",
            )
            self.book_appointment(
                clients[2], stylists[2], services[2], stations[2],
                f"{tomorrow.isoformat()} 09:30",
            )
            self.buy_package(
                clients[0], "Haircut 5-Pack", 5, 50000,
                expires_on=(today + timedelta(days=180)).isoformat(),
            )
            self.add_product("DEMO-SHAMPOO", "Demo Shampoo 250ml", stock=12,
                             cost_cents=2500, price_cents=5900, reorder_level=4)
            self.add_product("DEMO-OIL", "Demo Hair Oil 100ml", stock=8,
                             cost_cents=3000, price_cents=7900, reorder_level=3)
            self.add_product("DEMO-WAX", "Demo Styling Wax", stock=3,
                             cost_cents=1500, price_cents=4500, reorder_level=5)
            self.issue_gift_card("DEMO-GIFT-100", 10000, client_id=clients[3])
            self.add_waitlist(clients[3], services[0], tomorrow.isoformat(),
                              notes="Prefers morning")
            self.add_expense("Demo supplies order", 25000, "supplies",
                             spent_on=today.isoformat())
            self.add_expense("Demo laundry service", 8000, "operations",
                             spent_on=today.isoformat())
            return self._counts()
