"""Business-logic layer for HotelDesk Pro.

``HotelService`` wraps a :class:`~hoteldesk.store.Store` and implements
every mutating operation inside ``store.transaction()`` so that
read-check-write sequences (overlap checks, capacity checks, folio
updates) are atomic.  All methods return plain ``dict`` objects copied
from database rows.  Money is integer cents; money *inputs* are decimal
strings parsed by :func:`hoteldesk.domain.parse_money_to_cents`.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from .domain import (
    CHANNELS,
    CHARGE_KINDS,
    HOUSEKEEPING_STATUSES,
    MAINTENANCE_PRIORITIES,
    MAINTENANCE_STATUSES,
    PAYMENT_METHODS,
    RESERVATION_STATUSES,
    ROOM_STATUSES,
    cancellation_fee_cents,
    date_range,
    nights_between,
    parse_money_to_cents,
    percent_of_cents,
    today_iso,
    validate_choice,
    validate_date,
    validate_email,
    validate_int,
    validate_text,
)
from .errors import ConflictError, NotFoundError, ValidationError

_MAX_ID = 10**12
_ACTIVE_STATUSES = ("reserved", "checked_in")
MAX_QUOTE_NIGHTS = 366
# Charge kinds that are part of the booked price/fee and therefore
# cannot be voided manually (voiding them would silently erase the
# room price, tax, or a cancellation fee).
_NON_VOIDABLE_CHARGE_KINDS = ("room", "tax", "cancellation_fee")


def _row(row) -> dict:
    return dict(row)


class HotelService:
    """All hotel operations, backed by a ``Store`` instance."""

    def __init__(self, store):
        self.store = store

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _valid_id(value, field="id") -> int:
        return validate_int(value, field, minimum=1, maximum=_MAX_ID)

    def _get(self, table: str, row_id, label: str) -> dict:
        """Fetch one row by id or raise NotFoundError (table is internal)."""
        rid = self._valid_id(row_id, f"{label}_id")
        row = self.store.one(f"SELECT * FROM {table} WHERE id = ?", (rid,))
        if row is None:
            raise NotFoundError(f"{label} {rid} not found")
        return _row(row)

    def _insert(self, sql: str, params, conflict_msg: str) -> int:
        try:
            cursor = self.store.execute(sql, params)
        except sqlite3.IntegrityError as exc:
            raise ConflictError(conflict_msg) from exc
        return cursor.lastrowid

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def get_settings(self) -> dict:
        rows = self.store.all("SELECT key, value FROM settings", ())
        settings = {"property_name": "My Hotel", "currency": "USD", "tax_bp": 0}
        for row in rows:
            key, value = row["key"], row["value"]
            if key == "tax_bp":
                try:
                    settings[key] = int(value)
                except (TypeError, ValueError):
                    settings[key] = 0
            else:
                settings[key] = value
        return settings

    def update_settings(self, property_name=None, currency=None, tax_bp=None) -> dict:
        updates: dict[str, str] = {}
        if property_name is not None:
            updates["property_name"] = validate_text(
                property_name, "property_name", max_len=200
            )
        if currency is not None:
            code = validate_text(currency, "currency", max_len=10).upper()
            if not code.isalpha():
                raise ValidationError("currency must contain letters only")
            updates["currency"] = code
        if tax_bp is not None:
            updates["tax_bp"] = str(
                validate_int(tax_bp, "tax_bp", minimum=0, maximum=10000)
            )
        with self.store.transaction():
            for key, value in updates.items():
                self.store.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, value),
                )
        return self.get_settings()

    # ------------------------------------------------------------------
    # Room types
    # ------------------------------------------------------------------
    def add_room_type(self, name, capacity, base_rate, description="") -> dict:
        name = validate_text(name, "name", max_len=200)
        capacity = validate_int(capacity, "capacity", minimum=1, maximum=1000)
        base_rate_cents = parse_money_to_cents(base_rate)
        description = validate_text(
            description, "description", required=False, max_len=1000
        )
        with self.store.transaction():
            rid = self._insert(
                "INSERT INTO room_types (name, capacity, base_rate_cents, description) "
                "VALUES (?, ?, ?, ?)",
                (name, capacity, base_rate_cents, description),
                f"room type named {name!r} already exists",
            )
            return self.get_room_type(rid)

    def list_room_types(self) -> list[dict]:
        rows = self.store.all("SELECT * FROM room_types ORDER BY id", ())
        return [_row(r) for r in rows]

    def get_room_type(self, room_type_id) -> dict:
        return self._get("room_types", room_type_id, "room_type")

    # ------------------------------------------------------------------
    # Rooms
    # ------------------------------------------------------------------
    def add_room(self, room_type_id, number, floor=0, status="clean", notes="") -> dict:
        number = validate_text(number, "number", max_len=50)
        floor = validate_int(floor, "floor", minimum=-20, maximum=500)
        status = validate_choice(status, ROOM_STATUSES, "status")
        notes = validate_text(notes, "notes", required=False, max_len=1000)
        with self.store.transaction():
            room_type = self.get_room_type(room_type_id)
            rid = self._insert(
                "INSERT INTO rooms (room_type_id, number, floor, status, notes) "
                "VALUES (?, ?, ?, ?, ?)",
                (room_type["id"], number, floor, status, notes),
                f"room number {number!r} already exists",
            )
            return self.get_room(rid)

    def list_rooms(self, status=None) -> list[dict]:
        if status is None:
            rows = self.store.all("SELECT * FROM rooms ORDER BY id", ())
        else:
            status = validate_choice(status, ROOM_STATUSES, "status")
            rows = self.store.all(
                "SELECT * FROM rooms WHERE status = ? ORDER BY id", (status,)
            )
        return [_row(r) for r in rows]

    def get_room(self, room_id) -> dict:
        return self._get("rooms", room_id, "room")

    def set_room_status(self, room_id, status) -> dict:
        status = validate_choice(status, ROOM_STATUSES, "status")
        with self.store.transaction():
            room = self.get_room(room_id)
            self.store.execute(
                "UPDATE rooms SET status = ? WHERE id = ?", (status, room["id"])
            )
            return self.get_room(room["id"])

    # ------------------------------------------------------------------
    # Rate rules
    # ------------------------------------------------------------------
    def add_rate_rule(
        self, room_type_id, name, start_date, end_date, nightly_rate, priority=0
    ) -> dict:
        name = validate_text(name, "name", max_len=200)
        start_date = validate_date(start_date, "start_date")
        end_date = validate_date(end_date, "end_date")
        if end_date < start_date:
            raise ValidationError("end_date must not be before start_date")
        nightly_rate_cents = parse_money_to_cents(nightly_rate)
        priority = validate_int(priority, "priority", minimum=-100000, maximum=100000)
        with self.store.transaction():
            room_type = self.get_room_type(room_type_id)
            rid = self._insert(
                "INSERT INTO rate_rules (room_type_id, name, start_date, end_date, "
                "nightly_rate_cents, priority) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    room_type["id"],
                    name,
                    start_date,
                    end_date,
                    nightly_rate_cents,
                    priority,
                ),
                "rate rule could not be created",
            )
            row = self.store.one("SELECT * FROM rate_rules WHERE id = ?", (rid,))
            return _row(row)

    def list_rate_rules(self, room_type_id=None) -> list[dict]:
        if room_type_id is None:
            rows = self.store.all("SELECT * FROM rate_rules ORDER BY id", ())
        else:
            room_type = self.get_room_type(room_type_id)
            rows = self.store.all(
                "SELECT * FROM rate_rules WHERE room_type_id = ? ORDER BY id",
                (room_type["id"],),
            )
        return [_row(r) for r in rows]

    def delete_rate_rule(self, rate_rule_id) -> dict:
        with self.store.transaction():
            rule = self._get("rate_rules", rate_rule_id, "rate_rule")
            self.store.execute("DELETE FROM rate_rules WHERE id = ?", (rule["id"],))
            return rule

    # ------------------------------------------------------------------
    # Guests
    # ------------------------------------------------------------------
    def add_guest(self, full_name, email="", phone="", country="", notes="") -> dict:
        full_name = validate_text(full_name, "full_name", max_len=200)
        email = validate_email(email)
        phone = validate_text(phone, "phone", required=False, max_len=50)
        country = validate_text(country, "country", required=False, max_len=100)
        notes = validate_text(notes, "notes", required=False, max_len=1000)
        with self.store.transaction():
            rid = self._insert(
                "INSERT INTO guests (full_name, email, phone, country, notes) "
                "VALUES (?, ?, ?, ?, ?)",
                (full_name, email, phone, country, notes),
                "guest could not be created",
            )
            return self.get_guest(rid)

    def list_guests(self, search=None) -> list[dict]:
        if search is None or (isinstance(search, str) and not search.strip()):
            rows = self.store.all("SELECT * FROM guests ORDER BY id", ())
        else:
            term = validate_text(search, "search", max_len=200)
            escaped = (
                term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            rows = self.store.all(
                "SELECT * FROM guests WHERE full_name LIKE ? ESCAPE '\\' COLLATE NOCASE "
                "OR email LIKE ? ESCAPE '\\' COLLATE NOCASE "
                "OR phone LIKE ? ESCAPE '\\' COLLATE NOCASE ORDER BY id",
                (pattern, pattern, pattern),
            )
        return [_row(r) for r in rows]

    def get_guest(self, guest_id) -> dict:
        return self._get("guests", guest_id, "guest")

    # ------------------------------------------------------------------
    # Pricing
    # ------------------------------------------------------------------
    def nightly_rate_cents(self, room_type_id, night_date) -> int:
        night_date = validate_date(night_date, "night_date")
        room_type = self.get_room_type(room_type_id)
        row = self.store.one(
            "SELECT nightly_rate_cents FROM rate_rules "
            "WHERE room_type_id = ? AND start_date <= ? AND end_date >= ? "
            "ORDER BY priority DESC, id DESC LIMIT 1",
            (room_type["id"], night_date, night_date),
        )
        if row is not None:
            return int(row["nightly_rate_cents"])
        return int(room_type["base_rate_cents"])

    def quote(self, room_type_id, check_in, check_out) -> dict:
        check_in = validate_date(check_in, "check_in")
        check_out = validate_date(check_out, "check_out")
        nights = nights_between(check_in, check_out)
        if nights > MAX_QUOTE_NIGHTS:
            raise ValidationError(
                f"quote range must not exceed {MAX_QUOTE_NIGHTS} nights"
            )
        room_type = self.get_room_type(room_type_id)
        per_night = [
            {
                "date": night,
                "rate_cents": self.nightly_rate_cents(room_type["id"], night),
            }
            for night in date_range(check_in, check_out)
        ]
        room_total = sum(item["rate_cents"] for item in per_night)
        tax = percent_of_cents(room_total, self.get_settings()["tax_bp"])
        return {
            "room_type_id": room_type["id"],
            "check_in": check_in,
            "check_out": check_out,
            "nights": nights,
            "per_night": per_night,
            "room_total_cents": room_total,
            "tax_cents": tax,
            "grand_total_cents": room_total + tax,
            "first_night_cents": per_night[0]["rate_cents"] if per_night else 0,
        }

    # ------------------------------------------------------------------
    # Availability
    # ------------------------------------------------------------------
    def available_rooms(
        self, check_in, check_out, guests=1, room_type_id=None
    ) -> list[dict]:
        check_in = validate_date(check_in, "check_in")
        check_out = validate_date(check_out, "check_out")
        nights_between(check_in, check_out)  # raises unless check_out > check_in
        guests = validate_int(guests, "guests", minimum=1, maximum=1000)
        sql = (
            "SELECT rooms.* FROM rooms "
            "JOIN room_types ON room_types.id = rooms.room_type_id "
            "WHERE rooms.status != 'out_of_order' AND room_types.capacity >= ? "
            "AND NOT EXISTS (SELECT 1 FROM reservations "
            "WHERE reservations.room_id = rooms.id "
            "AND reservations.status IN ('reserved', 'checked_in') "
            "AND reservations.check_in < ? AND reservations.check_out > ?) "
        )
        params: list = [guests, check_out, check_in]
        if room_type_id is not None:
            room_type = self.get_room_type(room_type_id)
            sql += "AND rooms.room_type_id = ? "
            params.append(room_type["id"])
        sql += "ORDER BY rooms.id"
        rows = self.store.all(sql, tuple(params))
        return [_row(r) for r in rows]

    # ------------------------------------------------------------------
    # Reservations
    # ------------------------------------------------------------------
    def create_reservation(
        self,
        guest_id,
        room_id,
        check_in,
        check_out,
        adults=1,
        children=0,
        channel="direct",
        deposit="0",
        notes="",
    ) -> dict:
        check_in = validate_date(check_in, "check_in")
        check_out = validate_date(check_out, "check_out")
        nights = nights_between(check_in, check_out)
        adults = validate_int(adults, "adults", minimum=1, maximum=1000)
        children = validate_int(children, "children", minimum=0, maximum=1000)
        channel = validate_choice(channel, CHANNELS, "channel")
        deposit_cents = parse_money_to_cents(deposit)
        notes = validate_text(notes, "notes", required=False, max_len=1000)
        with self.store.transaction():
            guest = self.get_guest(guest_id)
            room = self.get_room(room_id)
            room_type = self.get_room_type(room["room_type_id"])
            if adults + children > room_type["capacity"]:
                raise ValidationError(
                    f"party of {adults + children} exceeds room capacity "
                    f"{room_type['capacity']}"
                )
            if room["status"] == "out_of_order":
                raise ConflictError(f"room {room['number']} is out of order")
            clash = self.store.one(
                "SELECT id FROM reservations WHERE room_id = ? "
                "AND status IN ('reserved', 'checked_in') "
                "AND check_in < ? AND check_out > ? LIMIT 1",
                (room["id"], check_out, check_in),
            )
            if clash is not None:
                raise ConflictError(
                    f"room {room['number']} is already booked for part of "
                    f"{check_in} to {check_out}"
                )
            pricing = self.quote(room_type["id"], check_in, check_out)
            if deposit_cents > pricing["grand_total_cents"]:
                raise ValidationError(
                    "deposit must not exceed the grand total "
                    f"({pricing['grand_total_cents']} cents)"
                )
            rid = self._insert(
                "INSERT INTO reservations (guest_id, room_id, check_in, check_out, "
                "adults, children, status, channel, total_room_cents, tax_cents, "
                "deposit_cents, cancellation_fee_cents, first_night_cents, notes) "
                "VALUES (?, ?, ?, ?, ?, ?, 'reserved', ?, ?, ?, ?, 0, ?, ?)",
                (
                    guest["id"],
                    room["id"],
                    check_in,
                    check_out,
                    adults,
                    children,
                    channel,
                    pricing["room_total_cents"],
                    pricing["tax_cents"],
                    deposit_cents,
                    # Snapshot the booked first-night rate: later rate
                    # changes must not change the cancellation fee.
                    pricing["first_night_cents"],
                    notes,
                ),
                "reservation could not be created",
            )
            # A zero-rate stay has no room charge row (charges must be
            # non-zero); the folio simply shows no room line.
            if pricing["room_total_cents"] > 0:
                self.store.execute(
                    "INSERT INTO charges (reservation_id, kind, description, "
                    "amount_cents, charge_date) VALUES (?, 'room', ?, ?, ?)",
                    (
                        rid,
                        f"Room charge ({nights} night{'s' if nights != 1 else ''})",
                        pricing["room_total_cents"],
                        check_in,
                    ),
                )
            if pricing["tax_cents"] > 0:
                self.store.execute(
                    "INSERT INTO charges (reservation_id, kind, description, "
                    "amount_cents, charge_date) VALUES (?, 'tax', 'Tax', ?, ?)",
                    (rid, pricing["tax_cents"], check_in),
                )
            if deposit_cents > 0:
                self.store.execute(
                    "INSERT INTO payments (reservation_id, amount_cents, method, "
                    "paid_date, reference) VALUES (?, ?, 'other', ?, 'deposit')",
                    (rid, deposit_cents, today_iso()),
                )
            return self.get_reservation(rid)

    def get_reservation(self, reservation_id) -> dict:
        return self._get("reservations", reservation_id, "reservation")

    def list_reservations(self, status=None, from_date=None, to_date=None) -> list[dict]:
        """List reservations; date filters bound ``check_in`` inclusively."""
        clauses: list[str] = []
        params: list = []
        if status is not None:
            clauses.append("status = ?")
            params.append(validate_choice(status, RESERVATION_STATUSES, "status"))
        if from_date is not None:
            clauses.append("check_in >= ?")
            params.append(validate_date(from_date, "from_date"))
        if to_date is not None:
            clauses.append("check_in <= ?")
            params.append(validate_date(to_date, "to_date"))
        sql = "SELECT * FROM reservations"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        rows = self.store.all(sql, tuple(params))
        return [_row(r) for r in rows]

    def _first_night_cents(self, reservation: dict) -> int:
        """Booked first-night rate snapshot (0 for legacy rows).

        Never recomputed from current rate rules, and capped at the
        booked room total so a fee can never exceed what was booked.
        """
        snapshot = reservation.get("first_night_cents") or 0
        return min(int(snapshot), int(reservation["total_room_cents"]))

    def _terminate_reservation(
        self, reservation: dict, new_status: str, fee_cents: int, fee_date: str
    ) -> dict:
        """Void room/tax charges, post any fee, set the terminal status."""
        self.store.execute(
            "UPDATE charges SET voided = 1 WHERE reservation_id = ? "
            "AND kind IN ('room', 'tax') AND voided = 0",
            (reservation["id"],),
        )
        if fee_cents > 0:
            label = (
                "Cancellation fee" if new_status == "cancelled" else "No-show fee"
            )
            self.store.execute(
                "INSERT INTO charges (reservation_id, kind, description, "
                "amount_cents, charge_date) VALUES (?, 'cancellation_fee', ?, ?, ?)",
                (reservation["id"], label, fee_cents, fee_date),
            )
        self.store.execute(
            "UPDATE reservations SET status = ?, cancellation_fee_cents = ? "
            "WHERE id = ?",
            (new_status, fee_cents, reservation["id"]),
        )
        return self.get_reservation(reservation["id"])

    def cancel_reservation(self, reservation_id, cancel_date=None) -> dict:
        cancel_date = (
            today_iso() if cancel_date is None else validate_date(cancel_date, "cancel_date")
        )
        with self.store.transaction():
            reservation = self.get_reservation(reservation_id)
            if reservation["status"] != "reserved":
                raise ConflictError(
                    f"only a reserved reservation can be cancelled "
                    f"(status is {reservation['status']})"
                )
            created_date = str(reservation.get("created_at") or "")[:10]
            try:
                created_date = validate_date(created_date, "created_at")
            except ValidationError:
                created_date = None  # legacy/imported row without a date
            if created_date is not None and cancel_date < created_date:
                raise ValidationError(
                    "cancel_date must not be before the reservation "
                    f"creation date ({created_date})"
                )
            if cancel_date > reservation["check_out"]:
                raise ValidationError(
                    "cancel_date must not be after check_out "
                    f"({reservation['check_out']})"
                )
            fee = cancellation_fee_cents(
                reservation["total_room_cents"],
                self._first_night_cents(reservation),
                reservation["check_in"],
                cancel_date,
            )
            fee = min(fee, int(reservation["total_room_cents"]))
            return self._terminate_reservation(
                reservation, "cancelled", fee, cancel_date
            )

    def mark_no_show(self, reservation_id, on_date=None) -> dict:
        on_date = (
            today_iso() if on_date is None else validate_date(on_date, "on_date")
        )
        with self.store.transaction():
            reservation = self.get_reservation(reservation_id)
            if reservation["status"] != "reserved":
                raise ConflictError(
                    f"only a reserved reservation can be marked no-show "
                    f"(status is {reservation['status']})"
                )
            if on_date < reservation["check_in"]:
                raise ConflictError(
                    "a reservation cannot be marked no-show before its "
                    f"check-in date ({reservation['check_in']})"
                )
            fee = self._first_night_cents(reservation)
            return self._terminate_reservation(
                reservation, "no_show", fee, on_date
            )

    def check_in(self, reservation_id, on_date=None) -> dict:
        on_date = (
            today_iso() if on_date is None else validate_date(on_date, "on_date")
        )
        with self.store.transaction():
            reservation = self.get_reservation(reservation_id)
            if reservation["status"] != "reserved":
                raise ConflictError(
                    f"only a reserved reservation can check in "
                    f"(status is {reservation['status']})"
                )
            if not reservation["check_in"] <= on_date < reservation["check_out"]:
                raise ConflictError(
                    f"check-in date {on_date} is outside the stay "
                    f"{reservation['check_in']} to {reservation['check_out']}"
                )
            room = self.get_room(reservation["room_id"])
            if room["status"] == "out_of_order":
                raise ConflictError(f"room {room['number']} is out of order")
            if room["status"] in ("dirty", "cleaning"):
                raise ConflictError(
                    f"room {room['number']} is {room['status']} and must "
                    "be cleaned before check-in"
                )
            occupant = self.store.one(
                "SELECT id FROM reservations WHERE room_id = ? "
                "AND status = 'checked_in' AND id != ? LIMIT 1",
                (room["id"], reservation["id"]),
            )
            if occupant is not None:
                raise ConflictError(
                    f"room {room['number']} already has a checked-in guest"
                )
            self.store.execute(
                "UPDATE reservations SET status = 'checked_in' WHERE id = ?",
                (reservation["id"],),
            )
            return self.get_reservation(reservation["id"])

    def check_out(self, reservation_id, on_date=None) -> dict:
        task_date = (
            today_iso() if on_date is None else validate_date(on_date, "on_date")
        )
        with self.store.transaction():
            reservation = self.get_reservation(reservation_id)
            if reservation["status"] != "checked_in":
                raise ConflictError(
                    f"only a checked-in reservation can check out "
                    f"(status is {reservation['status']})"
                )
            self.store.execute(
                "UPDATE reservations SET status = 'checked_out' WHERE id = ?",
                (reservation["id"],),
            )
            # Never overwrite out_of_order: a room taken out of service
            # during the stay stays out of service after check-out.
            self.store.execute(
                "UPDATE rooms SET status = 'dirty' WHERE id = ? "
                "AND status != 'out_of_order'",
                (reservation["room_id"],),
            )
            self.store.execute(
                "INSERT INTO housekeeping_tasks (room_id, reservation_id, "
                "task_date, status, assignee, notes) "
                "VALUES (?, ?, ?, 'pending', '', 'Turnover cleaning')",
                (reservation["room_id"], reservation["id"], task_date),
            )
            return self.get_reservation(reservation["id"])

    # ------------------------------------------------------------------
    # Folio: charges and payments
    # ------------------------------------------------------------------
    def add_charge(
        self, reservation_id, kind, amount, description="", charge_date=None
    ) -> dict:
        kind = validate_choice(kind, CHARGE_KINDS, "kind")
        amount_cents = parse_money_to_cents(amount, allow_negative=True)
        if amount_cents == 0:
            raise ValidationError("charge amount must not be zero")
        if kind == "cancellation_fee" and amount_cents < 0:
            raise ValidationError("cancellation_fee charge must be positive")
        description = validate_text(
            description, "description", required=False, max_len=500
        )
        charge_date = (
            today_iso()
            if charge_date is None
            else validate_date(charge_date, "charge_date")
        )
        with self.store.transaction():
            reservation = self.get_reservation(reservation_id)
            if reservation["status"] in ("cancelled", "no_show") and (
                kind != "cancellation_fee"
            ):
                raise ConflictError(
                    f"cannot add a {kind} charge to a {reservation['status']} "
                    "reservation"
                )
            cid = self._insert(
                "INSERT INTO charges (reservation_id, kind, description, "
                "amount_cents, charge_date) VALUES (?, ?, ?, ?, ?)",
                (reservation["id"], kind, description, amount_cents, charge_date),
                "charge could not be created",
            )
            row = self.store.one("SELECT * FROM charges WHERE id = ?", (cid,))
            return _row(row)

    def void_charge(self, charge_id) -> dict:
        with self.store.transaction():
            charge = self._get("charges", charge_id, "charge")
            if charge["voided"]:
                raise ConflictError(f"charge {charge['id']} is already voided")
            if charge["kind"] in _NON_VOIDABLE_CHARGE_KINDS:
                raise ConflictError(
                    f"{charge['kind']} charges cannot be voided; "
                    "record an 'other' adjustment instead"
                )
            self.store.execute(
                "UPDATE charges SET voided = 1 WHERE id = ?", (charge["id"],)
            )
            return self._get("charges", charge["id"], "charge")

    def add_payment(
        self, reservation_id, amount, method="card", paid_date=None, reference=""
    ) -> dict:
        amount_cents = parse_money_to_cents(amount)
        if amount_cents <= 0:
            raise ValidationError("payment amount must be greater than zero")
        method = validate_choice(method, PAYMENT_METHODS, "method")
        paid_date = (
            today_iso() if paid_date is None else validate_date(paid_date, "paid_date")
        )
        reference = validate_text(reference, "reference", required=False, max_len=200)
        with self.store.transaction():
            reservation = self.get_reservation(reservation_id)
            pid = self._insert(
                "INSERT INTO payments (reservation_id, amount_cents, method, "
                "paid_date, reference) VALUES (?, ?, ?, ?, ?)",
                (reservation["id"], amount_cents, method, paid_date, reference),
                "payment could not be created",
            )
            row = self.store.one("SELECT * FROM payments WHERE id = ?", (pid,))
            return _row(row)

    def void_payment(self, payment_id) -> dict:
        with self.store.transaction():
            payment = self._get("payments", payment_id, "payment")
            if payment["voided"]:
                raise ConflictError(f"payment {payment['id']} is already voided")
            self.store.execute(
                "UPDATE payments SET voided = 1 WHERE id = ?", (payment["id"],)
            )
            return self._get("payments", payment["id"], "payment")

    def folio(self, reservation_id) -> dict:
        reservation = self.get_reservation(reservation_id)
        charges = [
            _row(r)
            for r in self.store.all(
                "SELECT * FROM charges WHERE reservation_id = ? AND voided = 0 "
                "ORDER BY id",
                (reservation["id"],),
            )
        ]
        payments = [
            _row(r)
            for r in self.store.all(
                "SELECT * FROM payments WHERE reservation_id = ? AND voided = 0 "
                "ORDER BY id",
                (reservation["id"],),
            )
        ]
        charges_total = sum(c["amount_cents"] for c in charges)
        payments_total = sum(p["amount_cents"] for p in payments)
        return {
            "reservation": reservation,
            "charges": charges,
            "payments": payments,
            "charges_total_cents": charges_total,
            "payments_total_cents": payments_total,
            "balance_cents": charges_total - payments_total,
        }

    # ------------------------------------------------------------------
    # Housekeeping
    # ------------------------------------------------------------------
    def add_housekeeping(self, room_id, task_date, assignee="", notes="") -> dict:
        task_date = validate_date(task_date, "task_date")
        assignee = validate_text(assignee, "assignee", required=False, max_len=200)
        notes = validate_text(notes, "notes", required=False, max_len=1000)
        with self.store.transaction():
            room = self.get_room(room_id)
            tid = self._insert(
                "INSERT INTO housekeeping_tasks (room_id, reservation_id, "
                "task_date, status, assignee, notes) "
                "VALUES (?, NULL, ?, 'pending', ?, ?)",
                (room["id"], task_date, assignee, notes),
                "housekeeping task could not be created",
            )
            row = self.store.one(
                "SELECT * FROM housekeeping_tasks WHERE id = ?", (tid,)
            )
            return _row(row)

    def list_housekeeping(self, status=None, task_date=None) -> list[dict]:
        clauses: list[str] = []
        params: list = []
        if status is not None:
            clauses.append("status = ?")
            params.append(
                validate_choice(status, HOUSEKEEPING_STATUSES, "status")
            )
        if task_date is not None:
            clauses.append("task_date = ?")
            params.append(validate_date(task_date, "task_date"))
        sql = "SELECT * FROM housekeeping_tasks"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        return [_row(r) for r in self.store.all(sql, tuple(params))]

    def set_housekeeping_status(self, task_id, status) -> dict:
        status = validate_choice(status, HOUSEKEEPING_STATUSES, "status")
        with self.store.transaction():
            task = self._get("housekeeping_tasks", task_id, "housekeeping_task")
            self.store.execute(
                "UPDATE housekeeping_tasks SET status = ? WHERE id = ?",
                (status, task["id"]),
            )
            if status == "done":
                room = self.get_room(task["room_id"])
                occupied = self.store.one(
                    "SELECT id FROM reservations WHERE room_id = ? "
                    "AND status = 'checked_in' LIMIT 1",
                    (room["id"],),
                )
                # A room with a guest in house is never marked clean
                # (and out_of_order is never overwritten either).
                if occupied is None and room["status"] in ("dirty", "cleaning"):
                    self.store.execute(
                        "UPDATE rooms SET status = 'clean' WHERE id = ?",
                        (room["id"],),
                    )
            return self._get("housekeeping_tasks", task["id"], "housekeeping_task")

    # ------------------------------------------------------------------
    # Maintenance
    # ------------------------------------------------------------------
    def add_maintenance(
        self, room_id, title, priority="normal", reported_date=None, notes=""
    ) -> dict:
        title = validate_text(title, "title", max_len=200)
        priority = validate_choice(priority, MAINTENANCE_PRIORITIES, "priority")
        reported_date = (
            today_iso()
            if reported_date is None
            else validate_date(reported_date, "reported_date")
        )
        notes = validate_text(notes, "notes", required=False, max_len=1000)
        with self.store.transaction():
            room = self.get_room(room_id)
            tid = self._insert(
                "INSERT INTO maintenance_tickets (room_id, title, priority, "
                "status, reported_date, resolved_date, notes) "
                "VALUES (?, ?, ?, 'open', ?, '', ?)",
                (room["id"], title, priority, reported_date, notes),
                "maintenance ticket could not be created",
            )
            row = self.store.one(
                "SELECT * FROM maintenance_tickets WHERE id = ?", (tid,)
            )
            return _row(row)

    def list_maintenance(self, status=None) -> list[dict]:
        if status is None:
            rows = self.store.all(
                "SELECT * FROM maintenance_tickets ORDER BY id", ()
            )
        else:
            status = validate_choice(status, MAINTENANCE_STATUSES, "status")
            rows = self.store.all(
                "SELECT * FROM maintenance_tickets WHERE status = ? ORDER BY id",
                (status,),
            )
        return [_row(r) for r in rows]

    def set_maintenance_status(self, ticket_id, status, on_date=None) -> dict:
        status = validate_choice(status, MAINTENANCE_STATUSES, "status")
        resolved_date = ""
        if status == "resolved":
            resolved_date = (
                today_iso() if on_date is None else validate_date(on_date, "on_date")
            )
        elif on_date is not None:
            validate_date(on_date, "on_date")
        with self.store.transaction():
            ticket = self._get("maintenance_tickets", ticket_id, "maintenance_ticket")
            self.store.execute(
                "UPDATE maintenance_tickets SET status = ?, resolved_date = ? "
                "WHERE id = ?",
                (status, resolved_date, ticket["id"]),
            )
            return self._get("maintenance_tickets", ticket["id"], "maintenance_ticket")

    # ------------------------------------------------------------------
    # Demo data (fictional, relative to today)
    # ------------------------------------------------------------------
    def seed_demo(self) -> dict:
        with self.store.transaction():
            if self.list_room_types():
                raise ConflictError("demo data already seeded")

            today = date.fromisoformat(today_iso())

            def offset(days: int) -> str:
                return (today + timedelta(days=days)).isoformat()

            self.update_settings(
                property_name="HotelDesk Demo Hotel", currency="USD", tax_bp=1000
            )
            standard = self.add_room_type(
                "Standard Double", 2, "120.00", "Double bed, garden view"
            )
            family = self.add_room_type(
                "Family Suite", 4, "210.00", "Two rooms, kitchenette"
            )
            single = self.add_room_type("Single", 1, "75.00", "Single bed, desk")

            rooms = {}
            for number, room_type, floor in (
                ("101", standard, 1),
                ("102", standard, 1),
                ("103", standard, 1),
                ("104", single, 1),
                ("105", single, 1),
                ("106", single, 1),
                ("201", family, 2),
                ("202", family, 2),
            ):
                rooms[number] = self.add_room(room_type["id"], number, floor=floor)

            self.add_rate_rule(
                family["id"],
                "High season",
                offset(7),
                offset(30),
                "260.00",
                priority=10,
            )

            guests = [
                self.add_guest(
                    "Alice Example", "alice@example.com", "+1-555-0101", "Exampleland"
                ),
                self.add_guest(
                    "Bob Sample", "bob@example.com", "+1-555-0102", "Sampleland"
                ),
                self.add_guest(
                    "Carol Demo", "carol@example.com", "+1-555-0103", "Demoland"
                ),
                self.add_guest(
                    "Dan Fictional", "dan@example.com", "+1-555-0104", "Fictionland"
                ),
                self.add_guest(
                    "Eve Placeholder",
                    "eve@example.com",
                    "+1-555-0105",
                    "Placeholderland",
                ),
            ]

            # Currently staying: arrived yesterday, leaves in two days.
            staying = self.create_reservation(
                guests[0]["id"],
                rooms["101"]["id"],
                offset(-1),
                offset(2),
                adults=2,
                channel="direct",
            )
            self.check_in(staying["id"], on_date=offset(-1))

            # Future booking inside the high-season rate rule, with deposit.
            self.create_reservation(
                guests[1]["id"],
                rooms["201"]["id"],
                offset(7),
                offset(10),
                adults=2,
                children=2,
                channel="ota",
                deposit="100.00",
            )

            # Past stay, fully paid and checked out.
            past = self.create_reservation(
                guests[2]["id"],
                rooms["104"]["id"],
                offset(-5),
                offset(-3),
                adults=1,
                channel="phone",
            )
            self.check_in(past["id"], on_date=offset(-5))
            balance = self.folio(past["id"])["balance_cents"]
            self.add_payment(
                past["id"],
                f"{balance // 100}.{balance % 100:02d}",
                method="card",
                paid_date=offset(-3),
                reference="demo-payment",
            )
            self.check_out(past["id"], on_date=offset(-3))
            # The checkout generated the single demo housekeeping task;
            # bring it to today so the board shows work for today.  Room
            # 104 stays dirty until that task is marked done.
            self.store.execute(
                "UPDATE housekeeping_tasks SET task_date = ? WHERE reservation_id = ?",
                (offset(0), past["id"]),
            )

            self.add_maintenance(
                rooms["102"]["id"],
                "Dripping faucet",
                priority="normal",
                reported_date=offset(0),
                notes="Bathroom sink, slow drip",
            )

            counts = {}
            for key, table in (
                ("room_types", "room_types"),
                ("rooms", "rooms"),
                ("rate_rules", "rate_rules"),
                ("guests", "guests"),
                ("reservations", "reservations"),
                ("housekeeping_tasks", "housekeeping_tasks"),
                ("maintenance_tickets", "maintenance_tickets"),
            ):
                row = self.store.one(f"SELECT COUNT(*) AS n FROM {table}", ())
                counts[key] = int(row["n"])
            return counts
