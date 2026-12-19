"""Business-logic services for GarageDesk Pro.

Every public function takes a :class:`~garagedesk.store.Store` as its
first argument, returns plain dicts/lists, and raises the errors from
:mod:`garagedesk.errors`.  Money inputs are major-unit values parsed
with :func:`~garagedesk.domain.parse_money`; stored and returned
amounts are integer cents (``*_cents``) with ``*_display`` strings for
the main money fields.  Quantities are stored as ``qty_milli``
(quantity * 1000) so fractional labor hours stay exact; a line total
is round-half-up(``qty_milli * unit_price_cents / 1000``).

Every multi-row write runs inside ``store.transaction()`` and every
conflict check (duplicate plate/SKU/bay name, appointment overlap,
stock sufficiency, one-charge-per-work-order, payment balance) is
performed inside that same transaction, so concurrent writers cannot
slip between the check and the write.

Ambiguities in the specification were resolved as follows:

- ``get_settings`` returns typed values (ints for numeric settings);
  ``update_setting`` takes ``labor_rate_cents`` in integer cents, as
  the key name says, and returns the full settings dict.
- ``assign_work_order`` treats ``None`` as "leave unchanged".
- ``set_work_order_status(..., "delivered")`` performs the same
  delivery side effects as :func:`deliver_work_order` (delivered date,
  warranty creation), using any ``odometer_out_km`` already stored.
- A warranty is created only when ``warranty_days > 0`` and at least
  one line is warranty-eligible; ``warranty_km == 0`` means no
  odometer limit (``odometer_limit_km`` is ``None``).
- Part lines consume ``ceil(qty)`` whole units from stock; removing
  the line (or cancelling the work order) restores only units the
  stock-movement ledger shows were consumed and not yet restored,
  so a line that never consumed stock cannot inflate it.
- A billed work order (non-void charge) is frozen: no line changes,
  estimate approval, or cancellation until the charge is voided.
  Approving an estimate stores its discount on the work order and
  billing applies it unless an explicit discount is passed.
- Odometer readings never roll back: work-order in/out, service
  records, and warranty claims are checked against the vehicle's
  stored odometer.  Inactive vehicles/customers cannot be booked,
  and inactive mechanics/bays cannot be assigned.
- ``adjust_stock`` returns the updated part; ``record_payment``
  returns the payment plus the charge's new status and balance.
- ``service_due`` considers only the latest record per vehicle and
  service kind, and a vehicle is due when either the date threshold
  or the odometer threshold (vehicle odometer + 500 km) is reached.
"""

from __future__ import annotations

import math
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from .domain import (
    APPOINTMENT_STATUSES,
    APPOINTMENT_TRANSITIONS,
    BAY_KINDS,
    CHARGE_KINDS,
    CHARGE_STATUSES,
    CUSTOMER_KINDS,
    ESTIMATE_STATUSES,
    ESTIMATE_TRANSITIONS,
    LINE_KINDS,
    MECHANIC_ROLES,
    PAYMENT_METHODS,
    SERVICE_KINDS,
    WARRANTY_STATUSES,
    WORK_ORDER_STATUSES,
    WORK_ORDER_TRANSITIONS,
    add_days,
    days_between,
    format_money,
    parse_date,
    parse_datetime,
    parse_money,
    tax_cents,
    validate_choice,
    validate_email,
    validate_int,
    validate_phone,
    validate_plate,
    validate_text,
)
from .errors import ConflictError, NotFoundError, StateError, ValidationError

__all__ = [
    "get_settings",
    "update_setting",
    "create_customer",
    "list_customers",
    "get_customer",
    "set_customer_active",
    "create_vehicle",
    "list_vehicles",
    "get_vehicle",
    "get_vehicle_by_plate",
    "update_odometer",
    "set_vehicle_active",
    "create_mechanic",
    "list_mechanics",
    "get_mechanic",
    "set_mechanic_active",
    "create_bay",
    "list_bays",
    "get_bay",
    "set_bay_active",
    "create_part",
    "list_parts",
    "get_part",
    "get_part_by_sku",
    "adjust_stock",
    "set_part_active",
    "create_appointment",
    "list_appointments",
    "get_appointment",
    "set_appointment_status",
    "create_work_order",
    "list_work_orders",
    "get_work_order",
    "set_work_order_status",
    "deliver_work_order",
    "assign_work_order",
    "add_work_order_line",
    "remove_work_order_line",
    "list_work_order_lines",
    "create_estimate",
    "add_estimate_line",
    "remove_estimate_line",
    "list_estimates",
    "get_estimate",
    "set_estimate_status",
    "approve_estimate",
    "bill_work_order",
    "create_charge",
    "list_charges",
    "get_charge",
    "void_charge",
    "record_payment",
    "void_payment",
    "list_payments",
    "list_warranties",
    "get_warranty",
    "claim_warranty",
    "expire_warranties",
    "record_service",
    "list_service_records",
    "service_due",
    "load_demo",
]

# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------

_SETTING_DEFAULTS = {
    "business_name": "GarageDesk Workshop",
    "currency": "ILS",
    "tax_rate_bps": 1800,
    "labor_rate_cents": 25000,
    "warranty_days": 90,
    "warranty_km": 5000,
    "service_reminder_days": 30,
    "low_stock_threshold": 5,
}
_INT_SETTINGS = (
    "tax_rate_bps",
    "labor_rate_cents",
    "warranty_days",
    "warranty_km",
    "service_reminder_days",
    "low_stock_threshold",
)

# Explicit magnitude caps (defense against absurd/overflowing inputs).
_MAX_ID = 10**12
_MAX_ODOMETER_KM = 10**7          # 10 million km
_MAX_STOCK_QTY = 10**9
_MAX_QTY_MILLI = 10**9            # 1 million units/hours per line


def _today() -> str:
    return date.today().isoformat()


def _optional_text(value, field, max_len=2000) -> str:
    if value is None:
        return ""
    return validate_text(value, field, required=False, max_len=max_len)


def _required_text(value, field, max_len=200) -> str:
    return validate_text(value, field, required=True, max_len=max_len)


def _id(value, field) -> int:
    return validate_int(value, field, minimum=1, maximum=_MAX_ID)


def _optional_id(value, field):
    if value is None or value == "":
        return None
    return _id(value, field)


def _active_flag(value, field="active") -> int:
    if isinstance(value, bool):
        return 1 if value else 0
    return validate_int(value, field, minimum=0, maximum=1)


def _money_non_negative(value, field) -> int:
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def _parse_qty_milli(value, field="qty") -> int:
    """Parse a decimal quantity into integer milli-units (max 3 dp, > 0)."""
    if isinstance(value, bool) or value is None:
        raise ValidationError(f"{field} must be a positive quantity")
    try:
        if isinstance(value, Decimal):
            amount = value
        elif isinstance(value, int):
            amount = Decimal(value)
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise ValidationError(f"{field} must be a positive quantity")
            amount = Decimal(str(value))
        elif isinstance(value, str):
            text = value.strip()
            if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)", text):
                raise ValidationError(f"{field} must be a positive quantity")
            amount = Decimal(text)
        else:
            raise ValidationError(f"{field} must be a positive quantity")
    except InvalidOperation:
        raise ValidationError(f"{field} must be a positive quantity") from None
    if not amount.is_finite():
        raise ValidationError(f"{field} must be a positive quantity")
    if amount.copy_abs() > Decimal(10) ** 7:
        raise ValidationError(f"{field} is too large")
    scaled = amount * 1000
    if scaled != scaled.to_integral_value():
        raise ValidationError(f"{field} must have at most three decimal places")
    qty_milli = int(scaled)
    if qty_milli <= 0:
        raise ValidationError(f"{field} must be greater than zero")
    if qty_milli > _MAX_QTY_MILLI:
        raise ValidationError(f"{field} is too large")
    return qty_milli


def _line_total_cents(qty_milli: int, unit_price_cents: int) -> int:
    """Round-half-up line total; inputs are non-negative by construction."""
    return (qty_milli * unit_price_cents + 500) // 1000


def _discount_cents(subtotal_cents: int, discount_bps: int) -> int:
    return (subtotal_cents * discount_bps + 5000) // 10000


def _validate_discount_bps(value) -> int:
    return validate_int(value, "discount_bps", minimum=0, maximum=10000)


def _fetch(store, table, record_id, label) -> dict:
    row = store.one(f"SELECT * FROM {table} WHERE id = ?", (record_id,))
    if row is None:
        raise NotFoundError(f"{label} {record_id} not found")
    return dict(row)


def _require(store, table, record_id, label) -> dict:
    """Existence check for a foreign key; returns the row."""
    return _fetch(store, table, record_id, label)


def _require_active(store, table, record_id, label) -> dict:
    """Existence + active check for entities that must be in service."""
    row = _fetch(store, table, record_id, label)
    if not row.get("active", 1):
        raise StateError(f"{label} {record_id} is inactive")
    return row


def _non_void_charge(store, work_order_id):
    """The live (non-void) charge for a work order, or None."""
    return store.one(
        "SELECT * FROM charges WHERE work_order_id = ? AND status != 'void'",
        (work_order_id,),
    )


def _require_bookable_vehicle(store, vehicle_id) -> dict:
    """Vehicle must exist, be active, and belong to an active customer."""
    vehicle = _require_active(store, "vehicles", vehicle_id, "vehicle")
    _require_active(store, "customers", vehicle["customer_id"], "customer")
    return vehicle


def _assert_work_order_not_billed(store, work_order_id, action: str) -> None:
    """Freeze a billed work order: once a non-void charge exists its
    lines/estimate approval/cancellation must not change under the
    invoice.  Voiding the charge unfreezes it."""
    charge = _non_void_charge(store, work_order_id)
    if charge is not None:
        raise StateError(
            f"cannot {action} work order {work_order_id}: it is billed "
            f"(charge {charge['id']}); void the charge first"
        )


def _insert(store, sql, params) -> int:
    cursor = store.execute(sql, params)
    return int(cursor.lastrowid)


def _with_display(row: dict, *cent_fields: str) -> dict:
    for field in cent_fields:
        if row.get(field) is not None:
            row[field[: -len("_cents")] + "_display"] = format_money(row[field])
    return row


def _line_dict(row) -> dict:
    line = dict(row)
    line["line_total_cents"] = _line_total_cents(
        line["qty_milli"], line["unit_price_cents"]
    )
    line["line_total_display"] = format_money(line["line_total_cents"])
    line["unit_price_display"] = format_money(line["unit_price_cents"])
    qty = Decimal(line["qty_milli"]) / Decimal(1000)
    line["qty"] = format(qty.normalize(), "f") if qty else "0"
    return line


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def get_settings(store) -> dict:
    """Return all settings with numeric values typed as ints."""
    stored = {
        row["key"]: row["value"]
        for row in store.all("SELECT key, value FROM settings")
    }
    settings = {}
    for key, default in _SETTING_DEFAULTS.items():
        raw = stored.get(key)
        if raw is None:
            settings[key] = default
        elif key in _INT_SETTINGS:
            try:
                settings[key] = int(raw)
            except (TypeError, ValueError):
                settings[key] = default
        else:
            settings[key] = raw
    settings["labor_rate_display"] = format_money(settings["labor_rate_cents"])
    return settings


def update_setting(store, key, value) -> dict:
    """Validate and store one setting; returns the full settings dict.

    ``labor_rate_cents`` is given in integer cents (as the key name
    says); the other numeric settings are plain integers.
    """
    if not isinstance(key, str) or key.strip() not in _SETTING_DEFAULTS:
        allowed = ", ".join(sorted(_SETTING_DEFAULTS))
        raise ValidationError(f"key must be one of: {allowed}")
    key = key.strip()
    if key == "business_name":
        stored = _required_text(value, "business_name", max_len=200)
    elif key == "currency":
        if not isinstance(value, str) or not re.fullmatch(
            r"[A-Za-z]{3}", value.strip()
        ):
            raise ValidationError("currency must be a three-letter code")
        stored = value.strip().upper()
    elif key == "tax_rate_bps":
        stored = str(validate_int(value, key, minimum=0, maximum=10000))
    elif key == "service_reminder_days":
        stored = str(validate_int(value, key, minimum=0, maximum=365))
    elif key == "labor_rate_cents":
        stored = str(validate_int(value, key, minimum=0, maximum=10**12))
    elif key == "warranty_days":
        stored = str(validate_int(value, key, minimum=0, maximum=36500))
    elif key == "warranty_km":
        stored = str(validate_int(value, key, minimum=0, maximum=10**7))
    else:  # low_stock_threshold
        stored = str(validate_int(value, key, minimum=0,
                                   maximum=_MAX_STOCK_QTY))
    with store.transaction():
        store.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, stored),
        )
    return get_settings(store)


# ---------------------------------------------------------------------------
# Customers
# ---------------------------------------------------------------------------


def create_customer(
    store,
    full_name,
    kind="private",
    email="",
    phone="",
    address="",
    tax_id="",
    notes="",
) -> dict:
    name = _required_text(full_name, "full_name")
    kind = validate_choice(kind, CUSTOMER_KINDS, "kind")
    email = validate_email(email)
    phone = validate_phone(phone)
    address = _optional_text(address, "address", max_len=500)
    tax_id = _optional_text(tax_id, "tax_id", max_len=50)
    notes = _optional_text(notes, "notes")
    with store.transaction():
        customer_id = _insert(
            store,
            "INSERT INTO customers "
            "(full_name, kind, email, phone, address, tax_id, notes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (name, kind, email, phone, address, tax_id, notes),
        )
    return get_customer(store, customer_id)


def list_customers(store, active_only=False, kind=None) -> list:
    clauses, params = [], []
    if active_only:
        clauses.append("active = 1")
    if kind is not None:
        clauses.append("kind = ?")
        params.append(validate_choice(kind, CUSTOMER_KINDS, "kind"))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store.all(
        f"SELECT * FROM customers {where} ORDER BY full_name, id", params
    )
    return [dict(row) for row in rows]


def get_customer(store, customer_id) -> dict:
    return _fetch(store, "customers", _id(customer_id, "customer_id"), "customer")


def set_customer_active(store, customer_id, active) -> dict:
    customer_id = _id(customer_id, "customer_id")
    flag = _active_flag(active)
    with store.transaction():
        _fetch(store, "customers", customer_id, "customer")
        store.execute(
            "UPDATE customers SET active = ? WHERE id = ?", (flag, customer_id)
        )
    return get_customer(store, customer_id)


# ---------------------------------------------------------------------------
# Vehicles
# ---------------------------------------------------------------------------


def create_vehicle(
    store,
    customer_id,
    plate,
    make="",
    model="",
    year=None,
    vin="",
    fuel="",
    odometer_km=0,
    notes="",
) -> dict:
    customer_id = _id(customer_id, "customer_id")
    plate = validate_plate(plate)
    make = _optional_text(make, "make", max_len=100)
    model = _optional_text(model, "model", max_len=100)
    if year is None or year == "":
        year_value = None
    else:
        year_value = validate_int(year, "year", minimum=1950, maximum=2100)
    vin = _optional_text(vin, "vin", max_len=50)
    fuel = _optional_text(fuel, "fuel", max_len=50)
    odometer = validate_int(odometer_km, "odometer_km", minimum=0,
                            maximum=_MAX_ODOMETER_KM)
    notes = _optional_text(notes, "notes")
    with store.transaction():
        _require(store, "customers", customer_id, "customer")
        duplicate = store.one(
            "SELECT id FROM vehicles WHERE plate = ?", (plate,)
        )
        if duplicate is not None:
            raise ConflictError(f"plate {plate} is already registered")
        vehicle_id = _insert(
            store,
            "INSERT INTO vehicles "
            "(customer_id, plate, make, model, year, vin, fuel, "
            "odometer_km, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                customer_id,
                plate,
                make,
                model,
                year_value,
                vin,
                fuel,
                odometer,
                notes,
            ),
        )
    return get_vehicle(store, vehicle_id)


def list_vehicles(store, customer_id=None, active_only=False) -> list:
    clauses, params = [], []
    if customer_id is not None:
        clauses.append("v.customer_id = ?")
        params.append(_id(customer_id, "customer_id"))
    if active_only:
        clauses.append("v.active = 1")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store.all(
        "SELECT v.*, c.full_name AS customer_name FROM vehicles v "
        f"JOIN customers c ON c.id = v.customer_id {where} "
        "ORDER BY v.plate, v.id",
        params,
    )
    return [dict(row) for row in rows]


def get_vehicle(store, vehicle_id) -> dict:
    vehicle_id = _id(vehicle_id, "vehicle_id")
    row = store.one(
        "SELECT v.*, c.full_name AS customer_name FROM vehicles v "
        "JOIN customers c ON c.id = v.customer_id WHERE v.id = ?",
        (vehicle_id,),
    )
    if row is None:
        raise NotFoundError(f"vehicle {vehicle_id} not found")
    return dict(row)


def get_vehicle_by_plate(store, plate) -> dict:
    plate = validate_plate(plate)
    row = store.one(
        "SELECT v.*, c.full_name AS customer_name FROM vehicles v "
        "JOIN customers c ON c.id = v.customer_id WHERE v.plate = ?",
        (plate,),
    )
    if row is None:
        raise NotFoundError(f"vehicle with plate {plate} not found")
    return dict(row)


def update_odometer(store, vehicle_id, odometer_km) -> dict:
    """Set the vehicle odometer; it may never decrease."""
    vehicle_id = _id(vehicle_id, "vehicle_id")
    odometer = validate_int(odometer_km, "odometer_km", minimum=0,
                            maximum=_MAX_ODOMETER_KM)
    with store.transaction():
        vehicle = _fetch(store, "vehicles", vehicle_id, "vehicle")
        if odometer < vehicle["odometer_km"]:
            raise ValidationError(
                "odometer_km must not be lower than the current odometer "
                f"({vehicle['odometer_km']} km)"
            )
        store.execute(
            "UPDATE vehicles SET odometer_km = ? WHERE id = ?",
            (odometer, vehicle_id),
        )
    return get_vehicle(store, vehicle_id)


def set_vehicle_active(store, vehicle_id, active) -> dict:
    vehicle_id = _id(vehicle_id, "vehicle_id")
    flag = _active_flag(active)
    with store.transaction():
        _fetch(store, "vehicles", vehicle_id, "vehicle")
        store.execute(
            "UPDATE vehicles SET active = ? WHERE id = ?", (flag, vehicle_id)
        )
    return get_vehicle(store, vehicle_id)


# ---------------------------------------------------------------------------
# Mechanics and bays
# ---------------------------------------------------------------------------


def _mechanic_dict(row) -> dict:
    return _with_display(dict(row), "hourly_rate_cents")


def create_mechanic(
    store, full_name, role="mechanic", email="", phone="", hourly_rate=None
) -> dict:
    """Create a mechanic; ``hourly_rate`` is major units, defaulting to
    the settings labor rate when not given."""
    name = _required_text(full_name, "full_name")
    role = validate_choice(role, MECHANIC_ROLES, "role")
    email = validate_email(email)
    phone = validate_phone(phone)
    if hourly_rate is None or hourly_rate == "":
        rate_cents = get_settings(store)["labor_rate_cents"]
    else:
        rate_cents = _money_non_negative(hourly_rate, "hourly_rate")
    with store.transaction():
        mechanic_id = _insert(
            store,
            "INSERT INTO mechanics "
            "(full_name, role, email, phone, hourly_rate_cents) "
            "VALUES (?, ?, ?, ?, ?)",
            (name, role, email, phone, rate_cents),
        )
    return get_mechanic(store, mechanic_id)


def list_mechanics(store, active_only=False) -> list:
    where = "WHERE active = 1" if active_only else ""
    rows = store.all(
        f"SELECT * FROM mechanics {where} ORDER BY full_name, id"
    )
    return [_mechanic_dict(row) for row in rows]


def get_mechanic(store, mechanic_id) -> dict:
    row = _fetch(store, "mechanics", _id(mechanic_id, "mechanic_id"), "mechanic")
    return _mechanic_dict(row)


def set_mechanic_active(store, mechanic_id, active) -> dict:
    mechanic_id = _id(mechanic_id, "mechanic_id")
    flag = _active_flag(active)
    with store.transaction():
        _fetch(store, "mechanics", mechanic_id, "mechanic")
        store.execute(
            "UPDATE mechanics SET active = ? WHERE id = ?", (flag, mechanic_id)
        )
    return get_mechanic(store, mechanic_id)


def create_bay(store, name, kind="lift") -> dict:
    name = _required_text(name, "name", max_len=100)
    kind = validate_choice(kind, BAY_KINDS, "kind")
    with store.transaction():
        duplicate = store.one(
            "SELECT id FROM bays WHERE name = ? COLLATE NOCASE", (name,)
        )
        if duplicate is not None:
            raise ConflictError(f"bay {name} already exists")
        bay_id = _insert(
            store, "INSERT INTO bays (name, kind) VALUES (?, ?)", (name, kind)
        )
    return get_bay(store, bay_id)


def list_bays(store, active_only=False) -> list:
    where = "WHERE active = 1" if active_only else ""
    rows = store.all(f"SELECT * FROM bays {where} ORDER BY name, id")
    return [dict(row) for row in rows]


def get_bay(store, bay_id) -> dict:
    return _fetch(store, "bays", _id(bay_id, "bay_id"), "bay")


def set_bay_active(store, bay_id, active) -> dict:
    bay_id = _id(bay_id, "bay_id")
    flag = _active_flag(active)
    with store.transaction():
        _fetch(store, "bays", bay_id, "bay")
        store.execute(
            "UPDATE bays SET active = ? WHERE id = ?", (flag, bay_id)
        )
    return get_bay(store, bay_id)


# ---------------------------------------------------------------------------
# Parts and stock
# ---------------------------------------------------------------------------


def _part_dict(row) -> dict:
    part = _with_display(dict(row), "unit_cost_cents", "unit_price_cents")
    part["low_stock"] = part["stock_qty"] <= part["reorder_level"]
    return part


def _record_movement(store, part_id, delta_qty, reason, work_order_id=None,
                     moved_on=None, notes=""):
    return _insert(
        store,
        "INSERT INTO stock_movements "
        "(part_id, delta_qty, reason, work_order_id, moved_on, notes) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (part_id, delta_qty, reason, work_order_id, moved_on or _today(), notes),
    )


def create_part(
    store,
    sku,
    name,
    category="",
    unit_cost="0",
    unit_price="0",
    stock_qty=0,
    reorder_level=None,
    supplier="",
) -> dict:
    """Create a part.  Money inputs are major units; a positive initial
    stock is recorded as a stock movement.  ``reorder_level`` defaults
    to the settings low-stock threshold."""
    sku = _required_text(sku, "sku", max_len=100)
    name = _required_text(name, "name")
    category = _optional_text(category, "category", max_len=100)
    cost_cents = _money_non_negative(unit_cost, "unit_cost")
    price_cents = _money_non_negative(unit_price, "unit_price")
    stock = validate_int(stock_qty, "stock_qty", minimum=0,
                         maximum=_MAX_STOCK_QTY)
    if reorder_level is None or reorder_level == "":
        reorder = get_settings(store)["low_stock_threshold"]
    else:
        reorder = validate_int(reorder_level, "reorder_level", minimum=0,
                               maximum=_MAX_STOCK_QTY)
    supplier = _optional_text(supplier, "supplier", max_len=200)
    with store.transaction():
        duplicate = store.one(
            "SELECT id FROM parts WHERE sku = ? COLLATE NOCASE", (sku,)
        )
        if duplicate is not None:
            raise ConflictError(f"sku {sku} already exists")
        part_id = _insert(
            store,
            "INSERT INTO parts "
            "(sku, name, category, unit_cost_cents, unit_price_cents, "
            "stock_qty, reorder_level, supplier) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (sku, name, category, cost_cents, price_cents, stock, reorder,
             supplier),
        )
        if stock > 0:
            _record_movement(store, part_id, stock, "initial_stock")
    return get_part(store, part_id)


def list_parts(store, active_only=False, low_stock_only=False) -> list:
    clauses = []
    if active_only:
        clauses.append("active = 1")
    if low_stock_only:
        clauses.append("stock_qty <= reorder_level")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store.all(f"SELECT * FROM parts {where} ORDER BY sku, id")
    return [_part_dict(row) for row in rows]


def get_part(store, part_id) -> dict:
    return _part_dict(_fetch(store, "parts", _id(part_id, "part_id"), "part"))


def get_part_by_sku(store, sku) -> dict:
    sku = _required_text(sku, "sku", max_len=100)
    row = store.one("SELECT * FROM parts WHERE sku = ? COLLATE NOCASE", (sku,))
    if row is None:
        raise NotFoundError(f"part with sku {sku} not found")
    return _part_dict(row)


def adjust_stock(store, part_id, delta_qty, reason, moved_on=None, notes="") -> dict:
    """Adjust stock by a signed delta; stock may never go negative.

    Writes a stock movement and returns the updated part.
    """
    part_id = _id(part_id, "part_id")
    delta = validate_int(delta_qty, "delta_qty",
                         minimum=-_MAX_STOCK_QTY, maximum=_MAX_STOCK_QTY)
    if delta == 0:
        raise ValidationError("delta_qty must not be zero")
    reason = _required_text(reason, "reason", max_len=200)
    moved = parse_date(moved_on, "moved_on") if moved_on else _today()
    notes = _optional_text(notes, "notes")
    with store.transaction():
        part = _fetch(store, "parts", part_id, "part")
        new_stock = part["stock_qty"] + delta
        if new_stock > _MAX_STOCK_QTY:
            raise ValidationError(
                f"stock_qty must be at most {_MAX_STOCK_QTY}")
        if new_stock < 0:
            raise ConflictError(
                f"insufficient stock for {part['sku']}: "
                f"{part['stock_qty']} in stock, adjustment of {delta} requested"
            )
        store.execute(
            "UPDATE parts SET stock_qty = ? WHERE id = ?", (new_stock, part_id)
        )
        _record_movement(store, part_id, delta, reason, moved_on=moved,
                         notes=notes)
    return get_part(store, part_id)


def set_part_active(store, part_id, active) -> dict:
    part_id = _id(part_id, "part_id")
    flag = _active_flag(active)
    with store.transaction():
        _fetch(store, "parts", part_id, "part")
        store.execute(
            "UPDATE parts SET active = ? WHERE id = ?", (flag, part_id)
        )
    return get_part(store, part_id)


# ---------------------------------------------------------------------------
# Appointments
# ---------------------------------------------------------------------------


def create_appointment(
    store,
    vehicle_id,
    starts_at,
    ends_at,
    mechanic_id=None,
    bay_id=None,
    service_kind="other",
    description="",
    notes="",
) -> dict:
    """Book an appointment.

    Conflicts with an overlapping appointment (half-open intervals, so
    back-to-back bookings are allowed) that is not cancelled/no-show
    and shares the mechanic, the bay, or the vehicle.
    """
    vehicle_id = _id(vehicle_id, "vehicle_id")
    starts = parse_datetime(starts_at, "starts_at")
    ends = parse_datetime(ends_at, "ends_at")
    if ends <= starts:
        raise ValidationError("ends_at must be after starts_at")
    mechanic_id = _optional_id(mechanic_id, "mechanic_id")
    bay_id = _optional_id(bay_id, "bay_id")
    service_kind = validate_choice(service_kind, SERVICE_KINDS, "service_kind")
    description = _optional_text(description, "description")
    notes = _optional_text(notes, "notes")
    with store.transaction():
        _require_bookable_vehicle(store, vehicle_id)
        if mechanic_id is not None:
            _require_active(store, "mechanics", mechanic_id, "mechanic")
        if bay_id is not None:
            _require_active(store, "bays", bay_id, "bay")
        clashes = store.all(
            "SELECT * FROM appointments "
            "WHERE status NOT IN ('cancelled', 'no_show') "
            "AND starts_at < ? AND ? < ends_at "
            "AND (vehicle_id = ? "
            "     OR (? IS NOT NULL AND mechanic_id = ?) "
            "     OR (? IS NOT NULL AND bay_id = ?)) "
            "ORDER BY starts_at, id",
            (ends, starts, vehicle_id, mechanic_id, mechanic_id, bay_id, bay_id),
        )
        if clashes:
            clash = clashes[0]
            if clash["vehicle_id"] == vehicle_id:
                resource = "vehicle"
            elif mechanic_id is not None and clash["mechanic_id"] == mechanic_id:
                resource = "mechanic"
            else:
                resource = "bay"
            raise ConflictError(
                f"{resource} already has appointment {clash['id']} from "
                f"{clash['starts_at']} to {clash['ends_at']}"
            )
        appointment_id = _insert(
            store,
            "INSERT INTO appointments "
            "(vehicle_id, mechanic_id, bay_id, starts_at, ends_at, "
            "service_kind, description, notes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (vehicle_id, mechanic_id, bay_id, starts, ends, service_kind,
             description, notes),
        )
    return get_appointment(store, appointment_id)


def list_appointments(
    store, on_date=None, status=None, mechanic_id=None, bay_id=None,
    vehicle_id=None,
) -> list:
    clauses, params = [], []
    if on_date is not None:
        clauses.append("date(a.starts_at) = ?")
        params.append(parse_date(on_date, "on_date"))
    if status is not None:
        clauses.append("a.status = ?")
        params.append(validate_choice(status, APPOINTMENT_STATUSES, "status"))
    if mechanic_id is not None:
        clauses.append("a.mechanic_id = ?")
        params.append(_id(mechanic_id, "mechanic_id"))
    if bay_id is not None:
        clauses.append("a.bay_id = ?")
        params.append(_id(bay_id, "bay_id"))
    if vehicle_id is not None:
        clauses.append("a.vehicle_id = ?")
        params.append(_id(vehicle_id, "vehicle_id"))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store.all(
        "SELECT a.*, v.plate AS plate, v.customer_id AS customer_id "
        "FROM appointments a JOIN vehicles v ON v.id = a.vehicle_id "
        f"{where} ORDER BY a.starts_at, a.id",
        params,
    )
    return [dict(row) for row in rows]


def get_appointment(store, appointment_id) -> dict:
    appointment_id = _id(appointment_id, "appointment_id")
    row = store.one(
        "SELECT a.*, v.plate AS plate, v.customer_id AS customer_id "
        "FROM appointments a JOIN vehicles v ON v.id = a.vehicle_id "
        "WHERE a.id = ?",
        (appointment_id,),
    )
    if row is None:
        raise NotFoundError(f"appointment {appointment_id} not found")
    return dict(row)


def set_appointment_status(store, appointment_id, status) -> dict:
    appointment_id = _id(appointment_id, "appointment_id")
    status = validate_choice(status, APPOINTMENT_STATUSES, "status")
    with store.transaction():
        appointment = _fetch(store, "appointments", appointment_id, "appointment")
        allowed = APPOINTMENT_TRANSITIONS[appointment["status"]]
        if status not in allowed:
            raise StateError(
                f"appointment cannot move from {appointment['status']} "
                f"to {status}"
            )
        store.execute(
            "UPDATE appointments SET status = ? WHERE id = ?",
            (status, appointment_id),
        )
    return get_appointment(store, appointment_id)


# ---------------------------------------------------------------------------
# Work orders
# ---------------------------------------------------------------------------


def create_work_order(
    store,
    vehicle_id,
    complaint="",
    mechanic_id=None,
    bay_id=None,
    appointment_id=None,
    odometer_in_km=None,
    promised_on=None,
    opened_on=None,
    notes="",
) -> dict:
    """Open a work order.

    ``opened_on`` defaults to today; ``odometer_in_km`` defaults to the
    vehicle's odometer, and a higher reading updates the vehicle.  An
    appointment, when given, must belong to the same vehicle.
    """
    vehicle_id = _id(vehicle_id, "vehicle_id")
    complaint = _optional_text(complaint, "complaint")
    mechanic_id = _optional_id(mechanic_id, "mechanic_id")
    bay_id = _optional_id(bay_id, "bay_id")
    appointment_id = _optional_id(appointment_id, "appointment_id")
    if odometer_in_km is None or odometer_in_km == "":
        odometer_in = None
    else:
        odometer_in = validate_int(odometer_in_km, "odometer_in_km",
                                   minimum=0, maximum=_MAX_ODOMETER_KM)
    promised = parse_date(promised_on, "promised_on") if promised_on else None
    opened = parse_date(opened_on, "opened_on") if opened_on else _today()
    notes = _optional_text(notes, "notes")
    with store.transaction():
        vehicle = _require_bookable_vehicle(store, vehicle_id)
        if mechanic_id is not None:
            _require_active(store, "mechanics", mechanic_id, "mechanic")
        if bay_id is not None:
            _require_active(store, "bays", bay_id, "bay")
        if appointment_id is not None:
            appointment = _require(
                store, "appointments", appointment_id, "appointment"
            )
            if appointment["vehicle_id"] != vehicle_id:
                raise ValidationError(
                    "appointment belongs to a different vehicle"
                )
        if odometer_in is None:
            odometer_in = vehicle["odometer_km"]
        elif odometer_in < vehicle["odometer_km"]:
            raise ValidationError(
                "odometer_in_km must not be lower than the vehicle's "
                f"odometer ({vehicle['odometer_km']} km)")
        elif odometer_in > vehicle["odometer_km"]:
            store.execute(
                "UPDATE vehicles SET odometer_km = ? WHERE id = ?",
                (odometer_in, vehicle_id),
            )
        work_order_id = _insert(
            store,
            "INSERT INTO work_orders "
            "(vehicle_id, appointment_id, mechanic_id, bay_id, complaint, "
            "odometer_in_km, opened_on, promised_on, notes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (vehicle_id, appointment_id, mechanic_id, bay_id, complaint,
             odometer_in, opened, promised, notes),
        )
    return get_work_order(store, work_order_id)


def _work_order_lines(store, work_order_id) -> list:
    rows = store.all(
        "SELECT * FROM work_order_lines WHERE work_order_id = ? ORDER BY id",
        (work_order_id,),
    )
    return [_line_dict(row) for row in rows]


def _work_order_totals(lines) -> dict:
    subtotal = sum(line["line_total_cents"] for line in lines)
    labor = sum(
        line["line_total_cents"] for line in lines if line["kind"] == "labor"
    )
    parts = sum(
        line["line_total_cents"] for line in lines if line["kind"] == "part"
    )
    return {
        "subtotal_cents": subtotal,
        "subtotal_display": format_money(subtotal),
        "labor_cents": labor,
        "labor_display": format_money(labor),
        "parts_cents": parts,
        "parts_display": format_money(parts),
    }


def get_work_order(store, work_order_id) -> dict:
    """Work order with its lines and subtotal/labor/parts totals."""
    work_order_id = _id(work_order_id, "work_order_id")
    row = store.one(
        "SELECT w.*, v.plate AS plate, v.customer_id AS customer_id "
        "FROM work_orders w JOIN vehicles v ON v.id = w.vehicle_id "
        "WHERE w.id = ?",
        (work_order_id,),
    )
    if row is None:
        raise NotFoundError(f"work order {work_order_id} not found")
    work_order = dict(row)
    lines = _work_order_lines(store, work_order_id)
    work_order["lines"] = lines
    work_order.update(_work_order_totals(lines))
    return work_order


def list_work_orders(store, status=None, vehicle_id=None, mechanic_id=None) -> list:
    clauses, params = [], []
    if status is not None:
        clauses.append("w.status = ?")
        params.append(validate_choice(status, WORK_ORDER_STATUSES, "status"))
    if vehicle_id is not None:
        clauses.append("w.vehicle_id = ?")
        params.append(_id(vehicle_id, "vehicle_id"))
    if mechanic_id is not None:
        clauses.append("w.mechanic_id = ?")
        params.append(_id(mechanic_id, "mechanic_id"))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store.all(
        "SELECT w.*, v.plate AS plate, v.customer_id AS customer_id "
        "FROM work_orders w JOIN vehicles v ON v.id = w.vehicle_id "
        f"{where} ORDER BY w.opened_on DESC, w.id DESC",
        params,
    )
    result = []
    for row in rows:
        work_order = dict(row)
        lines = _work_order_lines(store, work_order["id"])
        work_order["line_count"] = len(lines)
        work_order.update(_work_order_totals(lines))
        result.append(work_order)
    return result


def assign_work_order(store, work_order_id, mechanic_id=None, bay_id=None) -> dict:
    """Assign a mechanic and/or bay; ``None`` leaves that field unchanged."""
    work_order_id = _id(work_order_id, "work_order_id")
    mechanic_id = _optional_id(mechanic_id, "mechanic_id")
    bay_id = _optional_id(bay_id, "bay_id")
    with store.transaction():
        work_order = _fetch(store, "work_orders", work_order_id, "work order")
        if work_order["status"] in ("delivered", "cancelled"):
            raise StateError(
                f"cannot assign a {work_order['status']} work order"
            )
        if mechanic_id is not None:
            _require_active(store, "mechanics", mechanic_id, "mechanic")
            store.execute(
                "UPDATE work_orders SET mechanic_id = ? WHERE id = ?",
                (mechanic_id, work_order_id),
            )
        if bay_id is not None:
            _require_active(store, "bays", bay_id, "bay")
            store.execute(
                "UPDATE work_orders SET bay_id = ? WHERE id = ?",
                (bay_id, work_order_id),
            )
    return get_work_order(store, work_order_id)


# Movement reasons that consume/restore stock on behalf of a work order.
_WO_STOCK_REASONS = ("work_order_line", "work_order_line_removed",
                     "work_order_cancelled")


def _restorable_units(store, work_order_id, part_id) -> int:
    """Units consumed for this work order+part and not yet restored,
    derived from stock_movements (never from the line quantity alone,
    so imported/fabricated lines cannot inflate stock)."""
    placeholders = ", ".join("?" for _ in _WO_STOCK_REASONS)
    row = store.one(
        "SELECT COALESCE(SUM(delta_qty), 0) AS net FROM stock_movements "
        f"WHERE work_order_id = ? AND part_id = ? AND reason IN ({placeholders})",
        (work_order_id, part_id, *_WO_STOCK_REASONS),
    )
    net = int(row["net"]) if row else 0
    return max(0, -net)


def _restore_part_stock(store, work_order_id, part_id, units, reason) -> int:
    """Restore up to ``units``, capped at what was actually consumed
    and not yet restored.  Returns the units actually restored.
    Caller holds the transaction."""
    restore = min(units, _restorable_units(store, work_order_id, part_id))
    if restore > 0:
        store.execute(
            "UPDATE parts SET stock_qty = stock_qty + ? WHERE id = ?",
            (restore, part_id),
        )
        _record_movement(store, part_id, restore, reason,
                         work_order_id=work_order_id)
    return restore


def _restore_work_order_stock(store, work_order_id) -> None:
    """Restore every part unit this work order consumed (on cancel).
    Idempotent: the movement ledger caps each part at its net
    consumption, so a second call restores nothing."""
    placeholders = ", ".join("?" for _ in _WO_STOCK_REASONS)
    rows = store.all(
        "SELECT DISTINCT part_id FROM stock_movements "
        f"WHERE work_order_id = ? AND reason IN ({placeholders})",
        (work_order_id, *_WO_STOCK_REASONS),
    )
    for row in rows:
        _restore_part_stock(
            store, work_order_id, row["part_id"],
            _restorable_units(store, work_order_id, row["part_id"]),
            "work_order_cancelled",
        )


def _create_delivery_warranty(store, work_order, delivered_on, odometer_out):
    """Create the single summary warranty for a delivered work order.

    Returns the warranty dict, or ``None`` when warranties are disabled
    (``warranty_days == 0``), no line is warranty-eligible, or a
    warranty already exists for the work order.  Must be called inside
    a transaction.
    """
    settings = get_settings(store)
    if settings["warranty_days"] <= 0:
        return None
    existing = store.one(
        "SELECT id FROM warranties WHERE work_order_id = ?",
        (work_order["id"],),
    )
    if existing is not None:
        return None
    lines = _work_order_lines(store, work_order["id"])
    eligible = [line for line in lines if line["warranty_eligible"]]
    if not eligible:
        return None
    description = "Warranty: " + "; ".join(
        line["description"] for line in eligible
    )
    if len(description) > 1000:
        description = description[:997] + "..."
    expires_on = add_days(delivered_on, settings["warranty_days"])
    if odometer_out is not None and settings["warranty_km"] > 0:
        odometer_limit = odometer_out + settings["warranty_km"]
    else:
        odometer_limit = None
    warranty_id = _insert(
        store,
        "INSERT INTO warranties "
        "(work_order_id, vehicle_id, description, starts_on, expires_on, "
        "odometer_limit_km) VALUES (?, ?, ?, ?, ?, ?)",
        (work_order["id"], work_order["vehicle_id"], description,
         delivered_on, expires_on, odometer_limit),
    )
    return dict(_fetch(store, "warranties", warranty_id, "warranty"))


def _deliver_locked(store, work_order, odometer_out, delivered_on):
    """Delivery side effects; caller holds the transaction and has
    already validated the transition to ``delivered``."""
    if odometer_out is not None:
        vehicle = _fetch(store, "vehicles", work_order["vehicle_id"], "vehicle")
        floor = max(work_order["odometer_in_km"], vehicle["odometer_km"])
        if odometer_out < floor:
            raise ValidationError(
                "odometer_out_km must not be lower than "
                f"{floor} km (the higher of odometer_in_km and the "
                "vehicle's odometer)"
            )
        store.execute(
            "UPDATE work_orders SET status = 'delivered', delivered_on = ?, "
            "odometer_out_km = ? WHERE id = ?",
            (delivered_on, odometer_out, work_order["id"]),
        )
        if odometer_out > vehicle["odometer_km"]:
            store.execute(
                "UPDATE vehicles SET odometer_km = ? WHERE id = ?",
                (odometer_out, work_order["vehicle_id"]),
            )
    else:
        odometer_out = work_order.get("odometer_out_km")
        if odometer_out is not None:
            vehicle = _fetch(
                store, "vehicles", work_order["vehicle_id"], "vehicle")
            floor = max(work_order["odometer_in_km"], vehicle["odometer_km"])
            if odometer_out < floor:
                raise ValidationError(
                    "odometer_out_km must not be lower than "
                    f"{floor} km (the higher of odometer_in_km and the "
                    "vehicle's odometer)")
        store.execute(
            "UPDATE work_orders SET status = 'delivered', delivered_on = ? "
            "WHERE id = ?",
            (delivered_on, work_order["id"]),
        )
    return _create_delivery_warranty(
        store, work_order, delivered_on, odometer_out
    )


def set_work_order_status(store, work_order_id, status, on_date=None) -> dict:
    """Move a work order through WORK_ORDER_TRANSITIONS.

    Entering ``ready`` sets ``completed_on``; entering ``delivered``
    sets ``delivered_on`` and creates the delivery warranty, exactly
    like :func:`deliver_work_order` without a new odometer reading.
    """
    work_order_id = _id(work_order_id, "work_order_id")
    status = validate_choice(status, WORK_ORDER_STATUSES, "status")
    effective = parse_date(on_date, "on_date") if on_date else _today()
    warranty = None
    with store.transaction():
        work_order = _fetch(store, "work_orders", work_order_id, "work order")
        allowed = WORK_ORDER_TRANSITIONS[work_order["status"]]
        if status not in allowed:
            raise StateError(
                f"work order cannot move from {work_order['status']} "
                f"to {status}"
            )
        if status == "cancelled":
            # A billed work order cannot be cancelled under its invoice;
            # void the charge first.  Cancelling returns every part
            # unit the work order consumed to stock (once).
            _assert_work_order_not_billed(store, work_order_id, "cancel")
            _restore_work_order_stock(store, work_order_id)
            store.execute(
                "UPDATE work_orders SET status = ? WHERE id = ?",
                (status, work_order_id),
            )
        elif status == "ready":
            store.execute(
                "UPDATE work_orders SET status = ?, completed_on = ? "
                "WHERE id = ?",
                (status, effective, work_order_id),
            )
        elif status == "delivered":
            warranty = _deliver_locked(store, work_order, None, effective)
        elif work_order["status"] == "ready":
            # Leaving ready (back to quality_check/in_progress) means
            # the job is no longer complete.
            store.execute(
                "UPDATE work_orders SET status = ?, completed_on = NULL "
                "WHERE id = ?",
                (status, work_order_id),
            )
        else:
            store.execute(
                "UPDATE work_orders SET status = ? WHERE id = ?",
                (status, work_order_id),
            )
    result = get_work_order(store, work_order_id)
    result["warranty"] = warranty
    return result


def deliver_work_order(store, work_order_id, odometer_out_km=None,
                       on_date=None) -> dict:
    """Deliver a ``ready`` work order.

    Validates ``odometer_out_km >= odometer_in_km`` when given, updates
    the vehicle odometer, sets ``delivered_on``, and creates one
    warranty summarizing the warranty-eligible lines when
    ``warranty_days > 0``.  The returned work order carries the created
    warranty (or ``None``) under ``warranty``.
    """
    work_order_id = _id(work_order_id, "work_order_id")
    if odometer_out_km is None or odometer_out_km == "":
        odometer_out = None
    else:
        odometer_out = validate_int(
            odometer_out_km, "odometer_out_km", minimum=0,
            maximum=_MAX_ODOMETER_KM,
        )
    delivered_on = parse_date(on_date, "on_date") if on_date else _today()
    with store.transaction():
        work_order = _fetch(store, "work_orders", work_order_id, "work order")
        if "delivered" not in WORK_ORDER_TRANSITIONS[work_order["status"]]:
            raise StateError(
                f"work order in status {work_order['status']} "
                "cannot be delivered"
            )
        warranty = _deliver_locked(
            store, work_order, odometer_out, delivered_on
        )
    result = get_work_order(store, work_order_id)
    result["warranty"] = warranty
    return result


# ---------------------------------------------------------------------------
# Work order lines
# ---------------------------------------------------------------------------


def _resolve_line_price(store, kind, unit_price, part, mechanic_id,
                        fallback_mechanic_id=None) -> int:
    """Default unit price: part price for parts, mechanic/settings rate
    for labor, zero otherwise."""
    if unit_price is not None and unit_price != "":
        return _money_non_negative(unit_price, "unit_price")
    if kind == "part" and part is not None:
        return part["unit_price_cents"]
    if kind == "labor":
        rate_mechanic_id = mechanic_id or fallback_mechanic_id
        if rate_mechanic_id is not None:
            mechanic = _require(store, "mechanics", rate_mechanic_id, "mechanic")
            return mechanic["hourly_rate_cents"]
        return get_settings(store)["labor_rate_cents"]
    return 0


def _validate_line_inputs(store, kind, description, qty, unit_price, part_id,
                          mechanic_id, fallback_mechanic_id=None):
    """Shared validation for work-order and estimate lines.

    Returns ``(kind, description, qty_milli, price_cents, part_row)``.
    Existence of the part/mechanic is checked here; the caller must
    hold a transaction when it will also consume stock.
    """
    kind = validate_choice(kind, LINE_KINDS, "kind")
    description = _required_text(description, "description", max_len=500)
    qty_milli = _parse_qty_milli(qty)
    part_id = _optional_id(part_id, "part_id")
    mechanic_id = _optional_id(mechanic_id, "mechanic_id")
    if part_id is not None and kind != "part":
        raise ValidationError("part_id is only allowed for part lines")
    part = None
    if part_id is not None:
        part = _require(store, "parts", part_id, "part")
    if mechanic_id is not None:
        _require_active(store, "mechanics", mechanic_id, "mechanic")
    price_cents = _resolve_line_price(
        store, kind, unit_price, part, mechanic_id, fallback_mechanic_id
    )
    return kind, description, qty_milli, price_cents, part, part_id, mechanic_id


def _consume_part_stock(store, part, qty_milli, work_order_id):
    """Consume ceil(qty) units; caller holds the transaction."""
    units = -(-qty_milli // 1000)  # ceil for positive quantities
    fresh = _fetch(store, "parts", part["id"], "part")
    if fresh["stock_qty"] < units:
        raise ConflictError(
            f"insufficient stock for {fresh['sku']}: "
            f"{fresh['stock_qty']} in stock, {units} required"
        )
    store.execute(
        "UPDATE parts SET stock_qty = stock_qty - ? WHERE id = ?",
        (units, part["id"]),
    )
    _record_movement(
        store, part["id"], -units, "work_order_line",
        work_order_id=work_order_id,
    )
    return units


def add_work_order_line(
    store,
    work_order_id,
    kind,
    description,
    qty="1",
    unit_price=None,
    part_id=None,
    mechanic_id=None,
    warranty_eligible=True,
) -> dict:
    """Add a line to a work order, consuming part stock when applicable.

    Part lines with a ``part_id`` consume ``ceil(qty)`` units and
    default to the part's price; labor lines default to the mechanic's
    rate (line mechanic, else the work order's mechanic) or the
    settings labor rate.  Delivered/cancelled work orders reject lines.
    """
    work_order_id = _id(work_order_id, "work_order_id")
    eligible = _active_flag(warranty_eligible, "warranty_eligible")
    with store.transaction():
        work_order = _fetch(store, "work_orders", work_order_id, "work order")
        if work_order["status"] in ("delivered", "cancelled"):
            raise StateError(
                f"cannot add lines to a {work_order['status']} work order"
            )
        _assert_work_order_not_billed(store, work_order_id, "add lines to")
        (kind, description, qty_milli, price_cents, part, part_id,
         mechanic_id) = _validate_line_inputs(
            store, kind, description, qty, unit_price, part_id, mechanic_id,
            fallback_mechanic_id=work_order["mechanic_id"],
        )
        if kind == "part" and part is not None:
            _consume_part_stock(store, part, qty_milli, work_order_id)
        line_id = _insert(
            store,
            "INSERT INTO work_order_lines "
            "(work_order_id, kind, description, qty_milli, "
            "unit_price_cents, part_id, mechanic_id, warranty_eligible) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (work_order_id, kind, description, qty_milli, price_cents,
             part_id, mechanic_id, eligible),
        )
        row = _fetch(store, "work_order_lines", line_id, "work order line")
    return _line_dict(row)


def remove_work_order_line(store, line_id) -> dict:
    """Remove a line, restoring any part stock it consumed."""
    line_id = _id(line_id, "line_id")
    with store.transaction():
        line = _fetch(store, "work_order_lines", line_id, "work order line")
        work_order = _fetch(
            store, "work_orders", line["work_order_id"], "work order"
        )
        if work_order["status"] in ("delivered", "cancelled"):
            raise StateError(
                f"cannot remove lines from a {work_order['status']} "
                "work order"
            )
        _assert_work_order_not_billed(
            store, line["work_order_id"], "remove lines from")
        store.execute("DELETE FROM work_order_lines WHERE id = ?", (line_id,))
        if line["kind"] == "part" and line["part_id"] is not None:
            # Restore only stock this work order actually consumed and
            # has not already restored (movement ledger), so removing
            # a line that never consumed stock cannot inflate it.
            units = -(-line["qty_milli"] // 1000)
            _restore_part_stock(
                store, line["work_order_id"], line["part_id"], units,
                "work_order_line_removed",
            )
    return _line_dict(line)


def list_work_order_lines(store, work_order_id) -> list:
    work_order_id = _id(work_order_id, "work_order_id")
    _fetch(store, "work_orders", work_order_id, "work order")
    return _work_order_lines(store, work_order_id)


# ---------------------------------------------------------------------------
# Estimates
# ---------------------------------------------------------------------------


def create_estimate(store, work_order_id, valid_until=None, discount_bps=0,
                    notes="") -> dict:
    work_order_id = _id(work_order_id, "work_order_id")
    valid = parse_date(valid_until, "valid_until") if valid_until else None
    discount_bps = _validate_discount_bps(discount_bps)
    notes = _optional_text(notes, "notes")
    with store.transaction():
        work_order = _fetch(store, "work_orders", work_order_id, "work order")
        if work_order["status"] in ("delivered", "cancelled"):
            raise StateError(
                f"cannot estimate a {work_order['status']} work order"
            )
        estimate_id = _insert(
            store,
            "INSERT INTO estimates "
            "(work_order_id, valid_until, discount_bps, notes) "
            "VALUES (?, ?, ?, ?)",
            (work_order_id, valid, discount_bps, notes),
        )
    return get_estimate(store, estimate_id)


def _estimate_lines(store, estimate_id) -> list:
    rows = store.all(
        "SELECT * FROM estimate_lines WHERE estimate_id = ? ORDER BY id",
        (estimate_id,),
    )
    return [_line_dict(row) for row in rows]


def _estimate_totals(store, estimate, lines) -> dict:
    subtotal = sum(line["line_total_cents"] for line in lines)
    discount = _discount_cents(subtotal, estimate["discount_bps"])
    taxable = subtotal - discount
    rate = get_settings(store)["tax_rate_bps"]
    tax = tax_cents(taxable, rate)
    total = taxable + tax
    return {
        "subtotal_cents": subtotal,
        "subtotal_display": format_money(subtotal),
        "discount_cents": discount,
        "discount_display": format_money(discount),
        "taxable_cents": taxable,
        "tax_cents": tax,
        "tax_display": format_money(tax),
        "tax_rate_bps": rate,
        "total_cents": total,
        "total_display": format_money(total),
    }


def get_estimate(store, estimate_id) -> dict:
    """Estimate with lines and subtotal/discount/tax/total at the
    current settings tax rate."""
    estimate_id = _id(estimate_id, "estimate_id")
    estimate = _fetch(store, "estimates", estimate_id, "estimate")
    lines = _estimate_lines(store, estimate_id)
    estimate["lines"] = lines
    estimate.update(_estimate_totals(store, estimate, lines))
    return estimate


def list_estimates(store, work_order_id=None, status=None) -> list:
    clauses, params = [], []
    if work_order_id is not None:
        clauses.append("work_order_id = ?")
        params.append(_id(work_order_id, "work_order_id"))
    if status is not None:
        clauses.append("status = ?")
        params.append(validate_choice(status, ESTIMATE_STATUSES, "status"))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store.all(
        f"SELECT * FROM estimates {where} ORDER BY id DESC", params
    )
    result = []
    for row in rows:
        estimate = dict(row)
        lines = _estimate_lines(store, estimate["id"])
        estimate["line_count"] = len(lines)
        estimate.update(_estimate_totals(store, estimate, lines))
        result.append(estimate)
    return result


def add_estimate_line(
    store,
    estimate_id,
    kind,
    description,
    qty="1",
    unit_price=None,
    part_id=None,
    mechanic_id=None,
    warranty_eligible=True,
) -> dict:
    """Add a line to a draft estimate.  Same shape as a work-order
    line, but no stock is consumed; ``mechanic_id`` only selects the
    default labor rate.  Once sent, an estimate is frozen: its lines
    (including ``warranty_eligible``) are what the customer saw."""
    estimate_id = _id(estimate_id, "estimate_id")
    eligible = _active_flag(warranty_eligible, "warranty_eligible")
    with store.transaction():
        estimate = _fetch(store, "estimates", estimate_id, "estimate")
        if estimate["status"] != "draft":
            raise StateError(
                f"cannot add lines to a {estimate['status']} estimate; "
                "only draft estimates are editable"
            )
        work_order = _fetch(
            store, "work_orders", estimate["work_order_id"], "work order"
        )
        (kind, description, qty_milli, price_cents, _part, part_id,
         _mechanic_id) = _validate_line_inputs(
            store, kind, description, qty, unit_price, part_id, mechanic_id,
            fallback_mechanic_id=work_order["mechanic_id"],
        )
        line_id = _insert(
            store,
            "INSERT INTO estimate_lines "
            "(estimate_id, kind, description, qty_milli, "
            "unit_price_cents, part_id, warranty_eligible) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (estimate_id, kind, description, qty_milli, price_cents, part_id,
             eligible),
        )
        row = _fetch(store, "estimate_lines", line_id, "estimate line")
    return _line_dict(row)


def remove_estimate_line(store, line_id) -> dict:
    line_id = _id(line_id, "line_id")
    with store.transaction():
        line = _fetch(store, "estimate_lines", line_id, "estimate line")
        estimate = _fetch(store, "estimates", line["estimate_id"], "estimate")
        if estimate["status"] != "draft":
            raise StateError(
                f"cannot remove lines from a {estimate['status']} estimate; "
                "only draft estimates are editable"
            )
        store.execute("DELETE FROM estimate_lines WHERE id = ?", (line_id,))
    return _line_dict(line)


def set_estimate_status(store, estimate_id, status, on_date=None) -> dict:
    """Move an estimate through ESTIMATE_TRANSITIONS.

    Approving through this entry point performs the full approval
    (lines copied into the work order, stock consumed, discount
    carried), exactly like :func:`approve_estimate`; it never merely
    flips the status.
    """
    estimate_id = _id(estimate_id, "estimate_id")
    status = validate_choice(status, ESTIMATE_STATUSES, "status")
    decided = parse_date(on_date, "on_date") if on_date else _today()
    if status == "approved":
        return approve_estimate(store, estimate_id, on_date=decided)
    with store.transaction():
        estimate = _fetch(store, "estimates", estimate_id, "estimate")
        allowed = ESTIMATE_TRANSITIONS[estimate["status"]]
        if status not in allowed:
            raise StateError(
                f"estimate cannot move from {estimate['status']} to {status}"
            )
        if status in ("rejected", "expired"):
            store.execute(
                "UPDATE estimates SET status = ?, decided_on = ? WHERE id = ?",
                (status, decided, estimate_id),
            )
        else:
            store.execute(
                "UPDATE estimates SET status = ? WHERE id = ?",
                (status, estimate_id),
            )
    return get_estimate(store, estimate_id)


def approve_estimate(store, estimate_id, on_date=None) -> dict:
    """Approve an estimate and copy its lines into the work order.

    Atomic: part stock is consumed for the copied lines, and if any
    part is short nothing is copied and the estimate stays
    unapproved.  The work order moves to ``approved`` when its current
    status allows that transition, and the estimate's discount is
    stored on the work order (``approved_discount_bps``) so billing
    applies it by default.  Expired estimates (``valid_until`` before
    the approval date), a second approved estimate for the same work
    order, and approving into a billed work order are rejected.
    """
    estimate_id = _id(estimate_id, "estimate_id")
    decided = parse_date(on_date, "on_date") if on_date else _today()
    with store.transaction():
        estimate = _fetch(store, "estimates", estimate_id, "estimate")
        if "approved" not in ESTIMATE_TRANSITIONS[estimate["status"]]:
            raise StateError(
                f"estimate in status {estimate['status']} cannot be approved"
            )
        if estimate["valid_until"] and estimate["valid_until"] < decided:
            raise StateError(
                f"estimate expired on {estimate['valid_until']} and "
                "cannot be approved")
        work_order = _fetch(
            store, "work_orders", estimate["work_order_id"], "work order"
        )
        if work_order["status"] in ("delivered", "cancelled"):
            raise StateError(
                f"cannot copy estimate lines into a "
                f"{work_order['status']} work order"
            )
        _assert_work_order_not_billed(
            store, work_order["id"], "approve an estimate for")
        already = store.one(
            "SELECT id FROM estimates WHERE work_order_id = ? "
            "AND status = 'approved' AND id != ?",
            (work_order["id"], estimate_id),
        )
        if already is not None:
            raise ConflictError(
                f"work order {work_order['id']} already has approved "
                f"estimate {already['id']}")
        lines = _estimate_lines(store, estimate_id)
        # Pre-check aggregated stock so a shortage aborts before any
        # line is copied (the transaction would roll back anyway).
        required = {}
        for line in lines:
            if line["kind"] == "part" and line["part_id"] is not None:
                units = -(-line["qty_milli"] // 1000)
                required[line["part_id"]] = required.get(line["part_id"], 0) + units
        for part_id, units in required.items():
            part = _fetch(store, "parts", part_id, "part")
            if part["stock_qty"] < units:
                raise ConflictError(
                    f"insufficient stock for {part['sku']}: "
                    f"{part['stock_qty']} in stock, {units} required"
                )
        for line in lines:
            if line["kind"] == "part" and line["part_id"] is not None:
                part = _fetch(store, "parts", line["part_id"], "part")
                _consume_part_stock(
                    store, part, line["qty_milli"], work_order["id"]
                )
            _insert(
                store,
                "INSERT INTO work_order_lines "
                "(work_order_id, kind, description, qty_milli, "
                "unit_price_cents, part_id, mechanic_id, warranty_eligible) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (work_order["id"], line["kind"], line["description"],
                 line["qty_milli"], line["unit_price_cents"],
                 line["part_id"], work_order["mechanic_id"]
                 if line["kind"] == "labor" else None,
                 line.get("warranty_eligible", 1)),
            )
        store.execute(
            "UPDATE estimates SET status = 'approved', decided_on = ? "
            "WHERE id = ?",
            (decided, estimate_id),
        )
        store.execute(
            "UPDATE work_orders SET approved_discount_bps = ? WHERE id = ?",
            (estimate["discount_bps"], work_order["id"]),
        )
        if "approved" in WORK_ORDER_TRANSITIONS[work_order["status"]]:
            store.execute(
                "UPDATE work_orders SET status = 'approved' WHERE id = ?",
                (work_order["id"],),
            )
    return get_estimate(store, estimate_id)


# ---------------------------------------------------------------------------
# Billing and payments
# ---------------------------------------------------------------------------


def _charge_dict(store, row) -> dict:
    charge = dict(row)
    paid_row = store.one(
        "SELECT COALESCE(SUM(amount_cents), 0) AS paid FROM payments "
        "WHERE charge_id = ? AND voided = 0",
        (charge["id"],),
    )
    charge["paid_cents"] = int(paid_row["paid"]) if paid_row else 0
    charge["balance_cents"] = charge["total_cents"] - charge["paid_cents"]
    _with_display(
        charge, "subtotal_cents", "discount_cents", "tax_cents",
        "total_cents", "paid_cents", "balance_cents",
    )
    return charge


def _recompute_charge_status(store, charge_id):
    """Recompute unpaid/partial/paid from non-void payments.

    Caller holds the transaction.  Void charges keep their status.
    """
    charge = _fetch(store, "charges", charge_id, "charge")
    if charge["status"] == "void":
        return charge
    paid_row = store.one(
        "SELECT COALESCE(SUM(amount_cents), 0) AS paid FROM payments "
        "WHERE charge_id = ? AND voided = 0",
        (charge_id,),
    )
    paid = int(paid_row["paid"]) if paid_row else 0
    if paid >= charge["total_cents"]:
        status = "paid"
    elif paid > 0:
        status = "partial"
    else:
        status = "unpaid"
    if status != charge["status"]:
        store.execute(
            "UPDATE charges SET status = ? WHERE id = ?", (status, charge_id)
        )
        charge["status"] = status
    return charge


def bill_work_order(store, work_order_id, due_date, discount_bps=None,
                    on_date=None) -> dict:
    """Bill a ready/delivered work order.

    Requires at least one line and no existing non-void charge for the
    work order.  Tax is charged on (subtotal - discount) at the
    current settings rate; the customer comes from the vehicle.
    ``discount_bps=None`` (the default) applies the discount carried
    from the approved estimate (``approved_discount_bps``, 0 when no
    estimate was approved); pass an explicit value (including 0) to
    override it.  ``on_date`` (default today) determines the charge
    ``period`` (``YYYY-MM``).  A zero-total charge is born ``paid``.
    """
    work_order_id = _id(work_order_id, "work_order_id")
    due = parse_date(due_date, "due_date")
    if discount_bps is not None:
        discount_bps = _validate_discount_bps(discount_bps)
    billed_on = parse_date(on_date, "on_date") if on_date else _today()
    with store.transaction():
        work_order = _fetch(store, "work_orders", work_order_id, "work order")
        if work_order["status"] not in ("ready", "delivered"):
            raise StateError(
                f"work order in status {work_order['status']} cannot be "
                "billed; it must be ready or delivered"
            )
        lines = _work_order_lines(store, work_order_id)
        if not lines:
            raise StateError("cannot bill a work order with no lines")
        existing = store.one(
            "SELECT id FROM charges WHERE work_order_id = ? "
            "AND status != 'void'",
            (work_order_id,),
        )
        if existing is not None:
            raise ConflictError(
                f"work order {work_order_id} already has charge "
                f"{existing['id']}"
            )
        vehicle = _fetch(store, "vehicles", work_order["vehicle_id"], "vehicle")
        if discount_bps is None:
            discount_bps = work_order.get("approved_discount_bps") or 0
        subtotal = sum(line["line_total_cents"] for line in lines)
        discount = _discount_cents(subtotal, discount_bps)
        taxable = subtotal - discount
        rate = get_settings(store)["tax_rate_bps"]
        tax = tax_cents(taxable, rate)
        total = taxable + tax
        charge_id = _insert(
            store,
            "INSERT INTO charges "
            "(customer_id, work_order_id, kind, description, "
            "subtotal_cents, discount_cents, tax_cents, total_cents, "
            "tax_rate_bps, due_date, status, period) "
            "VALUES (?, ?, 'work_order', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (vehicle["customer_id"], work_order_id,
             f"Work order #{work_order_id}", subtotal, discount, tax, total,
             rate, due, "paid" if total == 0 else "unpaid", billed_on[:7]),
        )
        row = _fetch(store, "charges", charge_id, "charge")
    return _charge_dict(store, row)


def create_charge(store, customer_id, kind, description, amount, due_date,
                  taxable=True, on_date=None) -> dict:
    """Create a manual charge; ``amount`` is major units, zero allowed
    (a zero-total charge is born ``paid``), negative rejected.  Tax at
    the settings rate is added when ``taxable``.  Manual kinds are
    ``service``/``other`` only: ``work_order`` charges must come from
    :func:`bill_work_order` so they link to a work order.  ``on_date``
    (default today) determines the billing ``period`` (``YYYY-MM``).
    """
    customer_id = _id(customer_id, "customer_id")
    kind = validate_choice(kind, CHARGE_KINDS, "kind")
    if kind == "work_order":
        raise ValidationError(
            "kind 'work_order' requires a work order; use bill_work_order")
    description = _required_text(description, "description", max_len=500)
    subtotal = parse_money(amount, "amount")
    if subtotal < 0:
        raise ValidationError("amount must not be negative")
    due = parse_date(due_date, "due_date")
    billed_on = parse_date(on_date, "on_date") if on_date else _today()
    if not isinstance(taxable, bool):
        taxable = bool(_active_flag(taxable, "taxable"))
    with store.transaction():
        _require(store, "customers", customer_id, "customer")
        rate = get_settings(store)["tax_rate_bps"] if taxable else 0
        tax = tax_cents(subtotal, rate)
        total = subtotal + tax
        charge_id = _insert(
            store,
            "INSERT INTO charges "
            "(customer_id, work_order_id, kind, description, "
            "subtotal_cents, discount_cents, tax_cents, total_cents, "
            "tax_rate_bps, due_date, status, period) "
            "VALUES (?, NULL, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)",
            (customer_id, kind, description, subtotal, tax, total,
             rate, due, "paid" if total == 0 else "unpaid", billed_on[:7]),
        )
        row = _fetch(store, "charges", charge_id, "charge")
    return _charge_dict(store, row)


def list_charges(store, customer_id=None, status=None) -> list:
    clauses, params = [], []
    if customer_id is not None:
        clauses.append("customer_id = ?")
        params.append(_id(customer_id, "customer_id"))
    if status is not None:
        clauses.append("status = ?")
        params.append(validate_choice(status, CHARGE_STATUSES, "status"))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store.all(
        f"SELECT * FROM charges {where} ORDER BY due_date, id", params
    )
    return [_charge_dict(store, row) for row in rows]


def get_charge(store, charge_id) -> dict:
    """Charge with ``paid_cents`` and ``balance_cents``."""
    row = _fetch(store, "charges", _id(charge_id, "charge_id"), "charge")
    return _charge_dict(store, row)


def void_charge(store, charge_id) -> dict:
    """Void a charge; rejected while non-void payments exist."""
    charge_id = _id(charge_id, "charge_id")
    with store.transaction():
        charge = _fetch(store, "charges", charge_id, "charge")
        if charge["status"] == "void":
            raise StateError(f"charge {charge_id} is already void")
        payment = store.one(
            "SELECT id FROM payments WHERE charge_id = ? AND voided = 0",
            (charge_id,),
        )
        if payment is not None:
            raise StateError(
                "cannot void a charge with payments; void the payments first"
            )
        store.execute(
            "UPDATE charges SET status = 'void' WHERE id = ?", (charge_id,)
        )
        row = _fetch(store, "charges", charge_id, "charge")
    return _charge_dict(store, row)


def _payment_dict(row) -> dict:
    return _with_display(dict(row), "amount_cents")


def record_payment(store, charge_id, payment_date, amount, method="cash",
                   reference="") -> dict:
    """Record a payment; overpayment and void charges are rejected.

    Returns the payment dict plus the charge's new ``charge_status``
    and ``balance_cents``.
    """
    charge_id = _id(charge_id, "charge_id")
    paid_on = parse_date(payment_date, "payment_date")
    amount_cents = parse_money(amount, "amount")
    if amount_cents <= 0:
        raise ValidationError("amount must be greater than zero")
    method = validate_choice(method, PAYMENT_METHODS, "method")
    reference = _optional_text(reference, "reference", max_len=200)
    with store.transaction():
        charge = _fetch(store, "charges", charge_id, "charge")
        if charge["status"] == "void":
            raise StateError("cannot record a payment on a void charge")
        paid_row = store.one(
            "SELECT COALESCE(SUM(amount_cents), 0) AS paid FROM payments "
            "WHERE charge_id = ? AND voided = 0",
            (charge_id,),
        )
        already_paid = int(paid_row["paid"]) if paid_row else 0
        if reference:
            duplicate = store.one(
                "SELECT id FROM payments WHERE charge_id = ? AND voided = 0 "
                "AND payment_date = ? AND amount_cents = ? AND method = ? "
                "AND reference = ?",
                (charge_id, paid_on, amount_cents, method, reference),
            )
            if duplicate is not None:
                raise ConflictError(
                    f"payment with reference {reference!r} for this "
                    "amount, date, and method already exists "
                    f"(payment {duplicate['id']})")
        balance = charge["total_cents"] - already_paid
        if amount_cents > balance:
            raise ValidationError(
                f"amount {format_money(amount_cents)} exceeds the "
                f"outstanding balance {format_money(balance)}"
            )
        payment_id = _insert(
            store,
            "INSERT INTO payments "
            "(charge_id, payment_date, amount_cents, method, reference) "
            "VALUES (?, ?, ?, ?, ?)",
            (charge_id, paid_on, amount_cents, method, reference),
        )
        updated_charge = _recompute_charge_status(store, charge_id)
        row = _fetch(store, "payments", payment_id, "payment")
        new_balance = updated_charge["total_cents"] - (
            already_paid + amount_cents
        )
    payment = _payment_dict(row)
    payment["charge_status"] = updated_charge["status"]
    payment["balance_cents"] = new_balance
    payment["balance_display"] = format_money(new_balance)
    return payment


def void_payment(store, payment_id) -> dict:
    """Void a payment and recompute the charge status."""
    payment_id = _id(payment_id, "payment_id")
    with store.transaction():
        payment = _fetch(store, "payments", payment_id, "payment")
        if payment["voided"]:
            raise StateError(f"payment {payment_id} is already voided")
        store.execute(
            "UPDATE payments SET voided = 1 WHERE id = ?", (payment_id,)
        )
        _recompute_charge_status(store, payment["charge_id"])
        row = _fetch(store, "payments", payment_id, "payment")
    return _payment_dict(row)


def list_payments(store, charge_id=None) -> list:
    clauses, params = [], []
    if charge_id is not None:
        clauses.append("charge_id = ?")
        params.append(_id(charge_id, "charge_id"))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store.all(
        f"SELECT * FROM payments {where} ORDER BY payment_date, id", params
    )
    return [_payment_dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Warranties
# ---------------------------------------------------------------------------


def list_warranties(store, vehicle_id=None, status=None) -> list:
    clauses, params = [], []
    if vehicle_id is not None:
        clauses.append("w.vehicle_id = ?")
        params.append(_id(vehicle_id, "vehicle_id"))
    if status is not None:
        clauses.append("w.status = ?")
        params.append(validate_choice(status, WARRANTY_STATUSES, "status"))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store.all(
        "SELECT w.*, v.plate AS plate FROM warranties w "
        f"JOIN vehicles v ON v.id = w.vehicle_id {where} "
        "ORDER BY w.expires_on, w.id",
        params,
    )
    return [dict(row) for row in rows]


def get_warranty(store, warranty_id) -> dict:
    warranty_id = _id(warranty_id, "warranty_id")
    row = store.one(
        "SELECT w.*, v.plate AS plate FROM warranties w "
        "JOIN vehicles v ON v.id = w.vehicle_id WHERE w.id = ?",
        (warranty_id,),
    )
    if row is None:
        raise NotFoundError(f"warranty {warranty_id} not found")
    return dict(row)


def claim_warranty(store, warranty_id, claim_notes, on_date=None,
                   odometer_km=None) -> dict:
    """Claim an active warranty.

    Rejected when the claim date is before ``starts_on`` or past
    ``expires_on`` (the expiry day itself is valid, whether or not
    :func:`expire_warranties` has run), or when the effective odometer
    -- the higher of the supplied reading and the vehicle's stored
    odometer, so a low supplied reading cannot hide a rollback -- is
    over ``odometer_limit_km``.
    """
    warranty_id = _id(warranty_id, "warranty_id")
    claim_notes = _required_text(claim_notes, "claim_notes", max_len=1000)
    claimed_on = parse_date(on_date, "on_date") if on_date else _today()
    if odometer_km is None or odometer_km == "":
        odometer = None
    else:
        odometer = validate_int(odometer_km, "odometer_km", minimum=0,
                            maximum=_MAX_ODOMETER_KM)
    with store.transaction():
        warranty = _fetch(store, "warranties", warranty_id, "warranty")
        if warranty["status"] != "active":
            raise StateError(
                f"warranty in status {warranty['status']} cannot be claimed"
            )
        if claimed_on < warranty["starts_on"]:
            raise StateError(
                f"warranty does not start until {warranty['starts_on']}"
            )
        if claimed_on > warranty["expires_on"]:
            raise StateError(
                f"warranty expired on {warranty['expires_on']}"
            )
        vehicle = _fetch(store, "vehicles", warranty["vehicle_id"], "vehicle")
        effective_odometer = max(odometer or 0, vehicle["odometer_km"])
        if (
            warranty["odometer_limit_km"] is not None
            and effective_odometer > warranty["odometer_limit_km"]
        ):
            raise StateError(
                f"odometer {effective_odometer} km exceeds the warranty "
                f"limit of {warranty['odometer_limit_km']} km"
            )
        store.execute(
            "UPDATE warranties SET status = 'claimed', claim_notes = ? "
            "WHERE id = ?",
            (claim_notes, warranty_id),
        )
    return get_warranty(store, warranty_id)


def expire_warranties(store, on_date) -> int:
    """Flip active warranties past expiry to ``expired``; returns count.

    A warranty is still valid on its ``expires_on`` date, so only
    ``expires_on < on_date`` rows flip.
    """
    effective = parse_date(on_date, "on_date")
    with store.transaction():
        cursor = store.execute(
            "UPDATE warranties SET status = 'expired' "
            "WHERE status = 'active' AND expires_on < ?",
            (effective,),
        )
        count = cursor.rowcount if cursor.rowcount is not None else 0
    return int(count)


# ---------------------------------------------------------------------------
# Service records
# ---------------------------------------------------------------------------


def record_service(
    store,
    vehicle_id,
    service_kind,
    performed_on,
    odometer_km=None,
    next_due_on=None,
    next_due_km=None,
    work_order_id=None,
    notes="",
) -> dict:
    """Record a performed service.

    ``odometer_km`` defaults to the vehicle's odometer; a higher
    reading updates the vehicle.
    """
    vehicle_id = _id(vehicle_id, "vehicle_id")
    service_kind = validate_choice(service_kind, SERVICE_KINDS, "service_kind")
    performed = parse_date(performed_on, "performed_on")
    if odometer_km is None or odometer_km == "":
        odometer = None
    else:
        odometer = validate_int(odometer_km, "odometer_km", minimum=0,
                            maximum=_MAX_ODOMETER_KM)
    next_on = parse_date(next_due_on, "next_due_on") if next_due_on else None
    if next_due_km is None or next_due_km == "":
        next_km = None
    else:
        next_km = validate_int(next_due_km, "next_due_km", minimum=0,
                               maximum=_MAX_ODOMETER_KM)
    work_order_id = _optional_id(work_order_id, "work_order_id")
    notes = _optional_text(notes, "notes")
    with store.transaction():
        vehicle = _require(store, "vehicles", vehicle_id, "vehicle")
        if work_order_id is not None:
            work_order = _require(
                store, "work_orders", work_order_id, "work order"
            )
            if work_order["vehicle_id"] != vehicle_id:
                raise ValidationError(
                    "work order belongs to a different vehicle"
                )
        if odometer is None:
            odometer = vehicle["odometer_km"]
        elif odometer < vehicle["odometer_km"]:
            raise ValidationError(
                "odometer_km must not be lower than the vehicle's "
                f"odometer ({vehicle['odometer_km']} km)")
        elif odometer > vehicle["odometer_km"]:
            store.execute(
                "UPDATE vehicles SET odometer_km = ? WHERE id = ?",
                (odometer, vehicle_id),
            )
        record_id = _insert(
            store,
            "INSERT INTO service_records "
            "(vehicle_id, work_order_id, service_kind, performed_on, "
            "odometer_km, next_due_on, next_due_km, notes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (vehicle_id, work_order_id, service_kind, performed, odometer,
             next_on, next_km, notes),
        )
        row = _fetch(store, "service_records", record_id, "service record")
    return dict(row)


def list_service_records(store, vehicle_id=None) -> list:
    clauses, params = [], []
    if vehicle_id is not None:
        clauses.append("s.vehicle_id = ?")
        params.append(_id(vehicle_id, "vehicle_id"))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store.all(
        "SELECT s.*, v.plate AS plate FROM service_records s "
        f"JOIN vehicles v ON v.id = s.vehicle_id {where} "
        "ORDER BY s.performed_on DESC, s.id DESC",
        params,
    )
    return [dict(row) for row in rows]


def service_due(store, on_date, within_days=None) -> list:
    """Vehicles due (or overdue) for service.

    Only the latest record per vehicle and service kind counts.  A
    record is due when ``next_due_on <= on_date + within_days``
    (``within_days`` defaults to the settings reminder window) or
    ``next_due_km <= vehicle odometer + 500``.  Each row adds
    ``plate``, ``customer_id``, ``vehicle_odometer_km``,
    ``days_until``/``km_until`` (negative when overdue, ``None`` when
    that threshold is not set) and overdue flags.
    """
    effective = parse_date(on_date, "on_date")
    if within_days is None:
        within = get_settings(store)["service_reminder_days"]
    else:
        within = validate_int(within_days, "within_days", minimum=0,
                              maximum=3650)
    horizon = add_days(effective, within)
    rows = store.all(
        "SELECT s.*, v.plate AS plate, v.customer_id AS customer_id, "
        "v.odometer_km AS vehicle_odometer_km "
        "FROM service_records s JOIN vehicles v ON v.id = s.vehicle_id "
        "ORDER BY s.vehicle_id, s.service_kind, s.performed_on, s.id"
    )
    latest = {}
    for row in rows:  # ordered, so the last write per key is the latest
        latest[(row["vehicle_id"], row["service_kind"])] = dict(row)
    due = []
    for record in latest.values():
        date_due = (
            record["next_due_on"] is not None
            and record["next_due_on"] <= horizon
        )
        km_due = (
            record["next_due_km"] is not None
            and record["next_due_km"] <= record["vehicle_odometer_km"] + 500
        )
        if not (date_due or km_due):
            continue
        record["days_until"] = (
            days_between(effective, record["next_due_on"])
            if record["next_due_on"] is not None
            else None
        )
        record["km_until"] = (
            record["next_due_km"] - record["vehicle_odometer_km"]
            if record["next_due_km"] is not None
            else None
        )
        record["overdue_by_date"] = (
            record["days_until"] is not None and record["days_until"] < 0
        )
        record["overdue_by_km"] = (
            record["km_until"] is not None and record["km_until"] < 0
        )
        record["is_overdue"] = (
            record["overdue_by_date"] or record["overdue_by_km"]
        )
        record["overdue"] = record["is_overdue"]
        due.append(record)
    due.sort(
        key=lambda r: (
            r["next_due_on"] is None,
            r["next_due_on"] or "",
            r["km_until"] is None,
            r["km_until"] if r["km_until"] is not None else 0,
            r["vehicle_id"],
            r["service_kind"],
        )
    )
    return due


# ---------------------------------------------------------------------------
# Demo data (fictional only, dates relative to today)
# ---------------------------------------------------------------------------


def load_demo(store) -> dict:
    """Load fictional demo data; raises ConflictError if customers exist.

    Creates 3 customers, 4 vehicles, 3 mechanics, 3 bays, 8 parts,
    appointments, work orders in several statuses, an approved
    estimate, a billed and partially paid delivered work order (which
    also creates its warranty), an overdue manual charge, and service
    records with one due soon.  Returns a summary of counts/ids.
    """
    today = _today()
    with store.transaction():
        existing = store.one("SELECT id FROM customers LIMIT 1")
        if existing is not None:
            raise ConflictError(
                "demo data can only be loaded into an empty database"
            )

        dana = create_customer(
            store, "Dana Levi", kind="private",
            email="dana.levi@example.com", phone="+972-50-555-0101",
            address="12 Demo Street, Sample Town",
        )
        omar = create_customer(
            store, "Omar Haddad", kind="private",
            email="omar.haddad@example.com", phone="+972-52-555-0102",
            address="4 Example Road, Sample Town",
        )
        fleet = create_customer(
            store, "Northwind Fleet Ltd", kind="fleet",
            email="fleet@northwind.example.com", phone="+972-3-555-0103",
            address="100 Industrial Way, Sample Town", tax_id="51-5550103",
        )

        corolla = create_vehicle(
            store, dana["id"], "12-345-67", make="Toyota", model="Corolla",
            year=2019, fuel="petrol", odometer_km=84500,
        )
        golf = create_vehicle(
            store, omar["id"], "98-765-43", make="Volkswagen", model="Golf",
            year=2018, fuel="diesel", odometer_km=132000,
        )
        transit = create_vehicle(
            store, fleet["id"], "55-111-22", make="Ford", model="Transit",
            year=2021, fuel="diesel", odometer_km=61000,
        )
        i20 = create_vehicle(
            store, fleet["id"], "55-111-33", make="Hyundai", model="i20",
            year=2022, fuel="petrol", odometer_km=28900,
        )

        maya = create_mechanic(
            store, "Maya Cohen", role="senior",
            email="maya@garagedesk.example.com", hourly_rate="300",
        )
        yossi = create_mechanic(
            store, "Yossi Bar", role="mechanic",
            email="yossi@garagedesk.example.com",
        )
        lena = create_mechanic(
            store, "Lena Fischer", role="diagnostician",
            email="lena@garagedesk.example.com", hourly_rate="340",
        )

        bay1 = create_bay(store, "Bay 1", kind="lift")
        bay2 = create_bay(store, "Bay 2", kind="lift")
        bay3 = create_bay(store, "Diagnostics Bay", kind="diagnostics")

        oil_filter = create_part(
            store, "OF-100", "Oil filter", category="filters",
            unit_cost="18", unit_price="35", stock_qty=24, reorder_level=6,
            supplier="Demo Parts Co",
        )
        brake_pads = create_part(
            store, "BP-220", "Front brake pads", category="brakes",
            unit_cost="120", unit_price="210", stock_qty=8, reorder_level=4,
            supplier="Demo Parts Co",
        )
        battery = create_part(
            store, "BT-70", "Battery 70Ah", category="electrical",
            unit_cost="320", unit_price="520", stock_qty=5, reorder_level=2,
            supplier="Sample Supply",
        )
        create_part(
            store, "SP-4", "Spark plug", category="engine",
            unit_cost="22", unit_price="45", stock_qty=40, reorder_level=12,
            supplier="Demo Parts Co",
        )
        create_part(
            store, "AF-310", "Air filter", category="filters",
            unit_cost="30", unit_price="65", stock_qty=3, reorder_level=5,
            supplier="Sample Supply",
        )
        create_part(
            store, "SH-90", "Shock absorber", category="suspension",
            unit_cost="240", unit_price="430", stock_qty=6, reorder_level=2,
            supplier="Demo Parts Co",
        )
        create_part(
            store, "CL-55", "Coolant 5L", category="fluids",
            unit_cost="45", unit_price="85", stock_qty=15, reorder_level=4,
            supplier="Sample Supply",
        )
        create_part(
            store, "WB-18", "Wiper blade 18in", category="accessories",
            unit_cost="15", unit_price="38", stock_qty=2, reorder_level=6,
            supplier="Demo Parts Co",
        )

        appt_today = create_appointment(
            store, corolla["id"], f"{today} 09:00", f"{today} 10:00",
            mechanic_id=maya["id"], bay_id=bay1["id"], service_kind="oil",
            description="Annual oil service",
        )
        create_appointment(
            store, golf["id"], f"{add_days(today, 1)} 11:00",
            f"{add_days(today, 1)} 12:30", mechanic_id=yossi["id"],
            bay_id=bay2["id"], service_kind="brakes",
            description="Brake inspection and pads",
        )
        past = create_appointment(
            store, transit["id"], f"{add_days(today, -2)} 08:00",
            f"{add_days(today, -2)} 09:30", mechanic_id=lena["id"],
            bay_id=bay3["id"], service_kind="inspection",
            description="Fleet inspection",
        )
        set_appointment_status(store, past["id"], "checked_in")
        set_appointment_status(store, past["id"], "completed")

        # Open work order linked to today's appointment.
        wo_open = create_work_order(
            store, corolla["id"], complaint="Annual service and check-up",
            mechanic_id=maya["id"], bay_id=bay1["id"],
            appointment_id=appt_today["id"], opened_on=today,
            promised_on=add_days(today, 1),
        )
        add_work_order_line(
            store, wo_open["id"], "labor", "Oil service labor", qty="1.5",
            mechanic_id=maya["id"],
        )
        add_work_order_line(
            store, wo_open["id"], "part", "Oil filter",
            part_id=oil_filter["id"],
        )

        # Awaiting-approval work order whose estimate gets approved,
        # copying lines in and moving it to approved.
        wo_estimate = create_work_order(
            store, golf["id"], complaint="Grinding noise when braking",
            mechanic_id=yossi["id"], bay_id=bay2["id"],
            opened_on=add_days(today, -1), promised_on=add_days(today, 2),
        )
        set_work_order_status(store, wo_estimate["id"], "diagnosing")
        set_work_order_status(store, wo_estimate["id"], "awaiting_approval")
        estimate = create_estimate(
            store, wo_estimate["id"], valid_until=add_days(today, 14),
            notes="Brake pads and labor",
        )
        add_estimate_line(
            store, estimate["id"], "part", "Front brake pads",
            part_id=brake_pads["id"],
        )
        add_estimate_line(
            store, estimate["id"], "labor", "Brake replacement labor",
            qty="2", mechanic_id=yossi["id"],
        )
        set_estimate_status(store, estimate["id"], "sent")
        approve_estimate(store, estimate["id"])

        # In-progress fleet work order.
        wo_progress = create_work_order(
            store, transit["id"], complaint="Battery warning light",
            mechanic_id=lena["id"], bay_id=bay3["id"],
            opened_on=add_days(today, -1),
        )
        set_work_order_status(store, wo_progress["id"], "diagnosing")
        set_work_order_status(store, wo_progress["id"], "in_progress")
        add_work_order_line(
            store, wo_progress["id"], "labor", "Electrical diagnosis",
            qty="1", mechanic_id=lena["id"],
        )
        add_work_order_line(
            store, wo_progress["id"], "part", "Battery 70Ah",
            part_id=battery["id"],
        )

        # Ready work order.
        wo_ready = create_work_order(
            store, i20["id"], complaint="Wiper blades worn",
            mechanic_id=yossi["id"], opened_on=add_days(today, -3),
        )
        add_work_order_line(
            store, wo_ready["id"], "service", "Wiper blade replacement",
            qty="1", unit_price="76",
        )
        set_work_order_status(store, wo_ready["id"], "approved")
        set_work_order_status(store, wo_ready["id"], "in_progress")
        set_work_order_status(store, wo_ready["id"], "quality_check")
        set_work_order_status(
            store, wo_ready["id"], "ready", on_date=today
        )

        # Delivered, billed, partially paid work order; delivery
        # creates its warranty.
        wo_done = create_work_order(
            store, corolla["id"], complaint="Front brakes squealing",
            mechanic_id=maya["id"], bay_id=bay1["id"],
            odometer_in_km=84500, opened_on=add_days(today, -6),
        )
        add_work_order_line(
            store, wo_done["id"], "part", "Front brake pads",
            part_id=brake_pads["id"],
        )
        add_work_order_line(
            store, wo_done["id"], "labor", "Brake replacement labor",
            qty="2", mechanic_id=maya["id"],
        )
        set_work_order_status(store, wo_done["id"], "approved")
        set_work_order_status(store, wo_done["id"], "in_progress")
        set_work_order_status(store, wo_done["id"], "quality_check")
        set_work_order_status(
            store, wo_done["id"], "ready", on_date=add_days(today, -5)
        )
        delivered = deliver_work_order(
            store, wo_done["id"], odometer_out_km=84510,
            on_date=add_days(today, -5),
        )
        charge = bill_work_order(
            store, wo_done["id"], due_date=add_days(today, 9),
            on_date=add_days(today, -5),
        )
        half = charge["total_cents"] // 2
        record_payment(
            store, charge["id"], add_days(today, -4),
            format_money(half), method="card", reference="DEMO-PAY-1",
        )

        # Overdue manual charge for the fleet customer.
        overdue = create_charge(
            store, fleet["id"], "service", "Monthly fleet inspection plan",
            "450", due_date=add_days(today, -20), taxable=True,
        )

        record_service(
            store, corolla["id"], "oil", add_days(today, -170),
            odometer_km=84510, next_due_on=add_days(today, 5),
            next_due_km=86000, notes="Synthetic oil",
        )
        record_service(
            store, golf["id"], "brakes", add_days(today, -90),
            odometer_km=132000, next_due_on=add_days(today, 120),
            next_due_km=145000,
        )
        record_service(
            store, transit["id"], "inspection", add_days(today, -2),
            odometer_km=61000, next_due_on=add_days(today, 180),
            next_due_km=75000, work_order_id=wo_progress["id"],
        )

    return {
        "customers": 3,
        "vehicles": 4,
        "mechanics": 3,
        "bays": 3,
        "parts": 8,
        "appointments": 3,
        "work_orders": 5,
        "estimates": 1,
        "charges": 2,
        "warranty_id": (
            delivered["warranty"]["id"] if delivered["warranty"] else None
        ),
        "billed_charge_id": charge["id"],
        "overdue_charge_id": overdue["id"],
    }
