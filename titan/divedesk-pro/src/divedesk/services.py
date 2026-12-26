"""Business logic for DiveDesk Pro.

Every mutation runs inside one SQLite write transaction covering its
validation checks as well as its writes (see ``_atomic``), so safety
gates and money caps are enforced in the core, never only in the CLI
or dashboard:

- an expired (or unrecorded) tank VIP/hydro test blocks both fills
  and rental checkout;
- life-support gear only rents standalone to certified divers, and
  a planned depth beyond the customer's certification limit is
  rejected for rentals and guided dives alike;
- regulator/BCD/computer annual-service dates gate checkout;
- course enrollment requires a current medical form, a signed
  waiver, the prerequisite certification, logged dives and age;
- trip and course capacity can never be overbooked, equipment can
  never be double-booked, and a workshop job cannot reach ``ready``
  without a passed QC pressure test;
- payments and refunds are capped at money actually owed/held,
  refunds go back by the original tender, gift-card balances never
  go negative, and invoice numbers are sequential with no gaps on
  failure (the counter increment rolls back with the transaction).
"""
from __future__ import annotations

import functools
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone

from .domain import (
    BOOKING_STATUSES, CERT_LEVELS, CERT_RANK, CONDITIONS,
    COURSE_GRANTS, COURSE_LEVELS, COURSE_PREREQS, DEFAULT_SETTINGS,
    ENROLLMENT_STATUSES, EQUIPMENT_STATUSES, EQUIPMENT_TYPES,
    GAS_TYPES, GUIDE_ROLES, INT_SETTINGS, JOB_STATUSES,
    JOB_TRANSITIONS, LIFE_SUPPORT_TYPES, OPEN_JOB_STATUSES,
    PAYMENT_KINDS, PAYMENT_METHODS, RATE_PLANS, REF_TYPES,
    RENTAL_STATUSES, SALE_STATUSES, SERVICE_GATED_TYPES,
    SESSION_KINDS, STAFF_ROLES, TECHNICIAN_ROLES, TEXT_SETTINGS,
    TRIP_STATUSES, cert_at_least, depth_limit_m, format_money, iso,
    late_fee_cents, max_operating_depth_m, normalize_code, overlaps,
    parse_date, parse_datetime, percent_of, plan_units,
    qc_quarantine_active, require_bool,
    require_cents, require_choice, require_email, require_int,
    require_text, optional_text, tank_contents, validate_gas_mix,
    validate_text_setting,
)
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


def _atomic(method):
    """Run a mutation in one write transaction, validation included.

    Uniqueness/integrity failures surface as ConflictError instead of
    a raw sqlite3 traceback."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.store.transaction():
            try:
                return method(self, *args, **kwargs)
            except sqlite3.IntegrityError as exc:
                raise ConflictError(str(exc)) from exc
    return wrapper


def _proportional(total, part, whole):
    """total * part / whole rounded half-up, integer math only."""
    if whole <= 0 or part <= 0:
        return 0
    if part >= whole:
        return total
    return (2 * total * part + whole) // (2 * whole)


# Billable record tables, keyed by payment/invoice ref_type.
_REF_TABLES = {
    "rental": ("rentals", "rental"),
    "job": ("service_jobs", "service job"),
    "sale": ("sales", "sale"),
    "enrollment": ("enrollments", "enrollment"),
    "trip_booking": ("trip_bookings", "trip booking"),
    "fill": ("tank_fills", "tank fill"),
}
_CANCELLED_STATUSES = ("cancelled", "cancelled_weather", "dropped")


class DiveService:
    def __init__(self, db_path="divedesk.db", clock=None):
        self.store = Store(db_path)
        self._clock = clock

    def now(self):
        if self._clock is not None:
            moment = self._clock()
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            return moment.astimezone(timezone.utc)
        return datetime.now(timezone.utc)

    def today(self):
        return self.now().date()

    def close(self):
        self.store.close()

    def _get(self, table, row_id, label):
        require_int(row_id, f"{label}_id", minimum=1)
        row = self.store.query_one(
            f"SELECT * FROM {table} WHERE id=?", (row_id,))
        if row is None:
            raise NotFoundError(f"{label} {row_id} not found")
        return row

    def _setting_int(self, key):
        return int(self.store.get_setting(key))

    def _live_invoice(self, ref_type, ref_id):
        return self.store.query_one(
            "SELECT * FROM invoices WHERE ref_type=? AND ref_id=? "
            "AND status='issued'", (ref_type, ref_id))

    def _block_if_live_invoice(self, ref_type, ref_id, action):
        invoice = self._live_invoice(ref_type, ref_id)
        if invoice:
            raise ConflictError(
                f"void invoice {invoice['number']} before {action}")

    # ------------------------------------------------------ settings
    def settings(self):
        rows = self.store.query(
            "SELECT key, value FROM settings ORDER BY key")
        result = dict(DEFAULT_SETTINGS)
        for row in rows:
            if row["key"] in DEFAULT_SETTINGS:
                result[row["key"]] = row["value"]
        return result

    @_atomic
    def set_setting(self, key, value):
        if key in INT_SETTINGS:
            low, high = INT_SETTINGS[key]
            if isinstance(value, str) and value.strip().lstrip("-") \
                    .isdigit():
                value = int(value)
            require_int(value, key, minimum=low, maximum=high)
            text = str(value)
        elif key in TEXT_SETTINGS:
            text = validate_text_setting(key, value)
        else:
            raise ValidationError(f"unknown setting {key!r}")
        with self.store.transaction() as conn:
            conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, text))
        return self.settings()

    def _discount(self, subtotal, discount_cents=0, discount_bps=0,
                  discount_reason=""):
        """Validate a discount against the configured cap."""
        require_cents(discount_cents, "discount_cents")
        require_int(discount_bps, "discount_bps", minimum=0,
                    maximum=10000)
        if discount_cents and discount_bps:
            raise ValidationError(
                "give discount_cents or discount_bps, not both")
        discount = discount_cents or percent_of(subtotal,
                                                discount_bps)
        if discount > subtotal:
            raise ValidationError("discount exceeds the subtotal")
        cap = percent_of(subtotal,
                         self._setting_int("max_discount_bps"))
        if discount > cap:
            raise ValidationError(
                f"discount {discount} exceeds the configured cap "
                f"of {cap} cents")
        reason = optional_text(discount_reason, "discount_reason")
        if discount and not reason:
            raise ValidationError(
                "a discount requires a discount_reason")
        return discount, reason

    def _taxed_total(self, subtotal, discount):
        tax_bps = self._setting_int("tax_bps")
        tax = percent_of(subtotal - discount, tax_bps)
        return tax_bps, tax, subtotal - discount + tax

    # ----------------------------------------------------- customers
    @_atomic
    def add_customer(self, name, phone="", email="",
                     date_of_birth=None, cert_level="none",
                     cert_agency="", cert_number="",
                     nitrox_certified=False, logged_dives=0,
                     suit_size="", medical_form_on=None,
                     waiver_signed=False, waiver_signed_on=None,
                     notes=""):
        name = require_text(name, "name", max_len=120)
        require_choice(cert_level, "cert_level", CERT_LEVELS)
        require_int(logged_dives, "logged_dives", minimum=0,
                    maximum=100000)
        dob = None
        if date_of_birth is not None:
            dob = parse_date(date_of_birth, "date_of_birth")
            if dob > self.today():
                raise ValidationError(
                    "date_of_birth cannot be in the future")
        medical = None
        if medical_form_on is not None:
            medical = parse_date(medical_form_on, "medical_form_on")
            if medical > self.today():
                raise ValidationError(
                    "medical_form_on cannot be in the future")
        waiver = require_bool(waiver_signed, "waiver_signed")
        waiver_on = None
        if waiver:
            waiver_on = parse_date(waiver_signed_on, "waiver_signed_on") \
                if waiver_signed_on is not None else self.today()
        elif waiver_signed_on is not None:
            raise ValidationError(
                "waiver_signed_on given but waiver is not signed")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO customers(name,phone,email,"
                "date_of_birth,cert_level,cert_agency,cert_number,"
                "nitrox_certified,logged_dives,suit_size,"
                "medical_form_on,waiver_signed,waiver_signed_on,"
                "notes,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,"
                "?,?,?)",
                (name, optional_text(phone, "phone", max_len=40),
                 require_email(email),
                 dob.isoformat() if dob else None, cert_level,
                 optional_text(cert_agency, "cert_agency", max_len=60),
                 optional_text(cert_number, "cert_number", max_len=60),
                 1 if require_bool(nitrox_certified,
                                   "nitrox_certified") else 0,
                 logged_dives,
                 optional_text(suit_size, "suit_size", max_len=20),
                 medical.isoformat() if medical else None,
                 1 if waiver else 0,
                 waiver_on.isoformat() if waiver_on else None,
                 optional_text(notes, "notes"), iso(self.now())))
            cid = cur.lastrowid
        return self.get_customer(cid)

    def _customer_view(self, row):
        customer = dict(row)
        customer["depth_limit_m"] = depth_limit_m(row["cert_level"])
        return customer

    def get_customer(self, customer_id):
        return self._customer_view(
            self._get("customers", customer_id, "customer"))

    def list_customers(self, active_only=False, search=""):
        sql = "SELECT * FROM customers WHERE 1=1"
        params = []
        if active_only:
            sql += " AND active=1"
        if search:
            if not isinstance(search, str):
                raise ValidationError("search must be text")
            sql += (" AND (name LIKE ? ESCAPE '\\' OR email LIKE ? "
                    "ESCAPE '\\' OR phone LIKE ? ESCAPE '\\')")
            escaped = search.replace("\\", "\\\\") \
                .replace("%", "\\%").replace("_", "\\_")
            needle = f"%{escaped}%"
            params += [needle, needle, needle]
        return [self._customer_view(r) for r in
                self.store.query(sql + " ORDER BY name", params)]

    @_atomic
    def update_customer(self, customer_id, **fields):
        customer = self.get_customer(customer_id)
        allowed = {
            "name", "phone", "email", "date_of_birth", "cert_level",
            "cert_agency", "cert_number", "nitrox_certified",
            "logged_dives", "suit_size", "medical_form_on", "notes",
            "active",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update customer fields: "
                f"{', '.join(sorted(unknown))}")
        updates = {}
        for key, value in fields.items():
            if key == "name":
                updates[key] = require_text(value, key, max_len=120)
            elif key == "email":
                updates[key] = require_email(value)
            elif key == "cert_level":
                updates[key] = require_choice(value, key, CERT_LEVELS)
            elif key == "logged_dives":
                updates[key] = require_int(value, key, minimum=0,
                                           maximum=100000)
            elif key in ("nitrox_certified", "active"):
                updates[key] = 1 if require_bool(value, key) else 0
            elif key in ("date_of_birth", "medical_form_on"):
                if value is None:
                    updates[key] = None
                else:
                    parsed = parse_date(value, key)
                    if parsed > self.today():
                        raise ValidationError(
                            f"{key} cannot be in the future")
                    updates[key] = parsed.isoformat()
            elif key == "phone":
                updates[key] = optional_text(value, key, max_len=40)
            elif key in ("cert_agency", "cert_number"):
                updates[key] = optional_text(value, key, max_len=60)
            elif key == "suit_size":
                updates[key] = optional_text(value, key, max_len=20)
            else:
                updates[key] = optional_text(value, key)
        if updates:
            assignments = ", ".join(f"{k}=?" for k in updates)
            with self.store.transaction() as conn:
                conn.execute(
                    f"UPDATE customers SET {assignments} WHERE id=?",
                    (*updates.values(), customer["id"]))
        return self.get_customer(customer_id)

    @_atomic
    def sign_waiver(self, customer_id, signed_on=None):
        customer = self.get_customer(customer_id)
        when = parse_date(signed_on, "signed_on") \
            if signed_on is not None else self.today()
        if when > self.today():
            raise ValidationError("signed_on cannot be in the future")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE customers SET waiver_signed=1, "
                "waiver_signed_on=? WHERE id=?",
                (when.isoformat(), customer["id"]))
        return self.get_customer(customer_id)

    @_atomic
    def record_medical(self, customer_id, form_on=None):
        customer = self.get_customer(customer_id)
        when = parse_date(form_on, "form_on") \
            if form_on is not None else self.today()
        if when > self.today():
            raise ValidationError("form_on cannot be in the future")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE customers SET medical_form_on=? WHERE id=?",
                (when.isoformat(), customer["id"]))
        return self.get_customer(customer_id)

    # --------------------------------------------------------- staff
    @_atomic
    def add_staff(self, name, role="technician", email="", phone="",
                  hourly_rate_cents=0, cert_level="none", notes=""):
        require_choice(role, "role", STAFF_ROLES)
        require_choice(cert_level, "cert_level", CERT_LEVELS)
        require_cents(hourly_rate_cents, "hourly_rate_cents")
        if role in GUIDE_ROLES and not cert_at_least(
                cert_level, "divemaster"):
            raise ValidationError(
                f"a {role} must hold at least divemaster "
                "certification")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO staff(name,role,email,phone,"
                "hourly_rate_cents,cert_level,notes,created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (require_text(name, "name", max_len=120), role,
                 require_email(email),
                 optional_text(phone, "phone", max_len=40),
                 hourly_rate_cents, cert_level,
                 optional_text(notes, "notes"), iso(self.now())))
            sid = cur.lastrowid
        return self.get_staff(sid)

    def get_staff(self, staff_id):
        return self._get("staff", staff_id, "staff")

    def list_staff(self, active_only=False, role=None):
        sql = "SELECT * FROM staff WHERE 1=1"
        params = []
        if active_only:
            sql += " AND active=1"
        if role is not None:
            require_choice(role, "role", STAFF_ROLES)
            sql += " AND role=?"
            params.append(role)
        return self.store.query(sql + " ORDER BY name", params)

    @_atomic
    def set_staff_active(self, staff_id, active):
        staff = self.get_staff(staff_id)
        with self.store.transaction() as conn:
            conn.execute("UPDATE staff SET active=? WHERE id=?",
                         (1 if require_bool(active, "active") else 0,
                          staff["id"]))
        return self.get_staff(staff_id)

    def _require_staff_role(self, staff_id, roles, label):
        staff = self.get_staff(staff_id)
        if not staff["active"]:
            raise ConflictError(f"{label} {staff['name']} is inactive")
        if staff["role"] not in roles:
            raise ValidationError(
                f"{label} must be one of: {', '.join(roles)}")
        return staff

    # ----------------------------------------------------- equipment
    @_atomic
    def add_equipment(self, asset_code, equip_type, brand="",
                      model="", size_label="", serial_number="",
                      condition="good", status="available",
                      purchase_cost_cents=0, rate_half_day_cents=0,
                      rate_day_cents=0, rate_weekend_cents=0,
                      rate_week_cents=0, deposit_cents=0,
                      last_service_on=None, service_due_on=None,
                      vip_expires_on=None, hydro_expires_on=None,
                      tank_volume_l_x10=0, notes=""):
        asset_code = normalize_code(asset_code, "asset_code")
        require_choice(equip_type, "equip_type", EQUIPMENT_TYPES)
        require_choice(condition, "condition", CONDITIONS)
        require_choice(status, "status", EQUIPMENT_STATUSES)
        if status == "rented":
            raise ValidationError(
                "new equipment cannot start out rented")
        if condition == "damaged" and status == "available":
            # Known-damaged gear is quarantined in maintenance,
            # never sitting in the rentable fleet.
            status = "maintenance"
        for field, value in (
                ("purchase_cost_cents", purchase_cost_cents),
                ("rate_half_day_cents", rate_half_day_cents),
                ("rate_day_cents", rate_day_cents),
                ("rate_weekend_cents", rate_weekend_cents),
                ("rate_week_cents", rate_week_cents),
                ("deposit_cents", deposit_cents)):
            require_cents(value, field)
        require_int(tank_volume_l_x10, "tank_volume_l_x10",
                    minimum=0, maximum=10000)
        serial = optional_text(serial_number, "serial_number",
                               max_len=80) or None
        dates = {}
        for field, value in (
                ("last_service_on", last_service_on),
                ("service_due_on", service_due_on),
                ("vip_expires_on", vip_expires_on),
                ("hydro_expires_on", hydro_expires_on)):
            dates[field] = parse_date(value, field).isoformat() \
                if value is not None else None
        if equip_type != "tank" and (dates["vip_expires_on"]
                                     or dates["hydro_expires_on"]):
            raise ValidationError(
                "VIP/hydro dates only apply to tanks")
        if self.store.query_one(
                "SELECT id FROM equipment WHERE asset_code=?",
                (asset_code,)):
            raise ConflictError(f"asset_code {asset_code} exists")
        if serial and self.store.query_one(
                "SELECT id FROM equipment WHERE serial_number=?",
                (serial,)):
            raise ConflictError(f"serial_number {serial} exists")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO equipment(asset_code,serial_number,"
                "equip_type,brand,model,size_label,condition,status,"
                "purchase_cost_cents,rate_half_day_cents,"
                "rate_day_cents,rate_weekend_cents,rate_week_cents,"
                "deposit_cents,last_service_on,service_due_on,"
                "vip_expires_on,hydro_expires_on,tank_volume_l_x10,"
                "notes,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,"
                "?,?,?,?,?,?,?,?,?)",
                (asset_code, serial, equip_type,
                 optional_text(brand, "brand", max_len=80),
                 optional_text(model, "model", max_len=80),
                 optional_text(size_label, "size_label", max_len=40),
                 condition, status, purchase_cost_cents,
                 rate_half_day_cents, rate_day_cents,
                 rate_weekend_cents, rate_week_cents, deposit_cents,
                 dates["last_service_on"], dates["service_due_on"],
                 dates["vip_expires_on"], dates["hydro_expires_on"],
                 tank_volume_l_x10, optional_text(notes, "notes"),
                 iso(self.now())))
            eid = cur.lastrowid
        return self.get_equipment(eid)

    def _equipment_qc_quarantined(self, equipment_id):
        """QC quarantine is equipment-level state derived from the
        whole job history: a QC failure quarantines the item until
        a later job passes QC and is picked up. Cancelling any
        later job (received, in progress, ...) never clears it."""
        jobs = self.store.query(
            "SELECT status, qc_passed, qc_quarantine FROM "
            "service_jobs WHERE equipment_id=? ORDER BY id",
            (equipment_id,))
        return qc_quarantine_active(jobs)

    def _equipment_view(self, row):
        equip = dict(row)
        equip["current_gas_type"] = None
        equip["current_o2_percent_x10"] = None
        equip["current_mod_m"] = None
        equip["qc_quarantined"] = \
            self._equipment_qc_quarantined(equip["id"])
        if equip["equip_type"] == "tank":
            # Renting the tank rents its gas too. Contents are
            # conservative across cancelled fills: voiding a fill
            # record does not prove the gas is not in the tank
            # (see domain.tank_contents).
            fills = self.store.query(
                "SELECT gas_type, o2_percent_x10, mod_m, status "
                "FROM tank_fills WHERE equipment_id=? ORDER BY id",
                (equip["id"],))
            contents = tank_contents(fills)
            if contents:
                equip["current_gas_type"] = contents["gas_type"]
                equip["current_o2_percent_x10"] = \
                    contents["o2_percent_x10"]
                equip["current_mod_m"] = contents["mod_m"]
        return equip

    def get_equipment(self, equipment_id):
        return self._equipment_view(
            self._get("equipment", equipment_id, "equipment"))

    def find_equipment(self, asset_code):
        code = normalize_code(asset_code, "asset_code")
        row = self.store.query_one(
            "SELECT * FROM equipment WHERE asset_code=?", (code,))
        if row is None:
            raise NotFoundError(f"equipment {code} not found")
        return self._equipment_view(row)

    def list_equipment(self, equip_type=None, status=None,
                       size_label=None):
        sql = "SELECT * FROM equipment WHERE 1=1"
        params = []
        if equip_type is not None:
            require_choice(equip_type, "equip_type", EQUIPMENT_TYPES)
            sql += " AND equip_type=?"
            params.append(equip_type)
        if status is not None:
            require_choice(status, "status", EQUIPMENT_STATUSES)
            sql += " AND status=?"
            params.append(status)
        if size_label:
            sql += " AND size_label=?"
            params.append(size_label)
        return [self._equipment_view(r) for r in
                self.store.query(sql + " ORDER BY asset_code",
                                 params)]

    @_atomic
    def set_equipment_status(self, equipment_id, status,
                             condition=None):
        equip = self.get_equipment(equipment_id)
        require_choice(status, "status", EQUIPMENT_STATUSES)
        if condition is not None:
            require_choice(condition, "condition", CONDITIONS)
        if equip["status"] == "rented" and status != "rented":
            raise ConflictError(
                "equipment is out on a rental; return it first")
        if status == "rented":
            raise ValidationError(
                "equipment becomes rented only via rental checkout")
        if self._open_job_for_equipment(equipment_id) \
                and status != "maintenance":
            raise ConflictError(
                "equipment has an open workshop job")
        effective_condition = condition if condition is not None \
            else equip["condition"]
        if status == "available" \
                and effective_condition == "damaged":
            raise ConflictError(
                f"{equip['asset_code']} is damaged; repair it and "
                "record a non-damaged condition before returning "
                "it to the available fleet")
        if status == "available" and equip["qc_quarantined"]:
            # Equipment-level quarantine (whole job history), so
            # an intervening created-and-cancelled job cannot
            # launder QC-failed gear back into the fleet.
            raise ConflictError(
                f"{equip['asset_code']} failed QC and is "
                "quarantined; it stays in maintenance until a "
                "workshop job passes QC and is picked up")
        with self.store.transaction() as conn:
            if condition is not None:
                conn.execute(
                    "UPDATE equipment SET status=?, condition=? "
                    "WHERE id=?", (status, condition, equipment_id))
            else:
                conn.execute(
                    "UPDATE equipment SET status=? WHERE id=?",
                    (status, equipment_id))
        return self.get_equipment(equipment_id)

    @_atomic
    def update_equipment(self, equipment_id, **fields):
        equip = self.get_equipment(equipment_id)
        allowed = {
            "brand", "model", "size_label", "condition",
            "purchase_cost_cents", "rate_half_day_cents",
            "rate_day_cents", "rate_weekend_cents",
            "rate_week_cents", "deposit_cents", "last_service_on",
            "service_due_on", "vip_expires_on", "hydro_expires_on",
            "tank_volume_l_x10", "notes",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update equipment fields: "
                f"{', '.join(sorted(unknown))} (asset_code and "
                "serial_number are permanent)")
        updates = {}
        for key, value in fields.items():
            if key.endswith("_cents"):
                updates[key] = require_cents(value, key)
            elif key == "condition":
                updates[key] = require_choice(value, key, CONDITIONS)
            elif key == "tank_volume_l_x10":
                updates[key] = require_int(value, key, minimum=0,
                                           maximum=10000)
            elif key.endswith("_on"):
                if key in ("vip_expires_on", "hydro_expires_on") \
                        and equip["equip_type"] != "tank":
                    raise ValidationError(
                        "VIP/hydro dates only apply to tanks")
                updates[key] = parse_date(value, key).isoformat() \
                    if value is not None else None
            elif key == "notes":
                updates[key] = optional_text(value, key)
            else:
                updates[key] = optional_text(value, key, max_len=80)
        # Note: no field update (condition back to good, a fresh
        # service date, ...) clears a QC quarantine -- that is
        # equipment-level history and only a QC-passed, picked-up
        # job releases it. Status itself is not updatable here.
        if updates.get("condition") == "damaged" \
                and equip["status"] == "available":
            updates["status"] = "maintenance"
        if updates:
            assignments = ", ".join(f"{k}=?" for k in updates)
            with self.store.transaction() as conn:
                conn.execute(
                    f"UPDATE equipment SET {assignments} WHERE id=?",
                    (*updates.values(), equipment_id))
        return self.get_equipment(equipment_id)

    def _open_job_for_equipment(self, equipment_id):
        placeholders = ",".join("?" * len(OPEN_JOB_STATUSES))
        return self.store.query_one(
            f"SELECT * FROM service_jobs WHERE equipment_id=? "
            f"AND status IN ({placeholders})",
            (equipment_id, *OPEN_JOB_STATUSES))

    # ---- safety gates (core, shared by rentals and fills) ----
    def _tank_gate(self, equip, on_date):
        """Expired/unrecorded VIP or hydro blocks fill and rent."""
        if equip["equip_type"] != "tank":
            return
        for field, label in (("vip_expires_on", "VIP"),
                             ("hydro_expires_on", "hydrostatic")):
            expires = equip[field]
            if not expires:
                raise ConflictError(
                    f"tank {equip['asset_code']} has no {label} "
                    "test on record; it cannot be filled or rented")
            if parse_date(expires, field) < on_date:
                raise ConflictError(
                    f"tank {equip['asset_code']} {label} test "
                    f"expired on {expires}; it cannot be filled "
                    "or rented")

    def _service_gate(self, equip, on_date):
        if equip["equip_type"] not in SERVICE_GATED_TYPES:
            return
        due = equip["service_due_on"]
        if not due:
            raise ConflictError(
                f"{equip['asset_code']} has no annual service "
                "date on record; it cannot be rented")
        if parse_date(due, "service_due_on") < on_date:
            raise ConflictError(
                f"{equip['asset_code']} annual service was due "
                f"{due}; it cannot be rented")

    def _cert_gate_for_rental(self, customer, equip_rows,
                              planned_max_depth_m):
        require_int(planned_max_depth_m, "planned_max_depth_m",
                    minimum=0, maximum=200)
        limit = depth_limit_m(customer["cert_level"])
        if planned_max_depth_m > limit:
            raise ConflictError(
                f"planned depth {planned_max_depth_m}m exceeds the "
                f"{customer['cert_level']} limit of {limit}m")
        life_support = [e for e in equip_rows
                        if e["equip_type"] in LIFE_SUPPORT_TYPES]
        if life_support and not cert_at_least(
                customer["cert_level"], "open_water"):
            codes = ", ".join(e["asset_code"] for e in life_support)
            raise ConflictError(
                f"life-support gear ({codes}) rents standalone "
                "only to open_water certified divers or above")

    @staticmethod
    def _condition_gate(equip):
        if equip["condition"] == "damaged":
            raise ConflictError(
                f"{equip['asset_code']} is damaged and cannot be "
                "rented or checked out until it is repaired")

    def _qc_quarantine_gate(self, equip):
        quarantined = equip["qc_quarantined"] \
            if "qc_quarantined" in equip else \
            self._equipment_qc_quarantined(equip["id"])
        if quarantined:
            raise ConflictError(
                f"{equip['asset_code']} failed QC and is "
                "quarantined; it cannot be rented, checked out "
                "or filled until a workshop job passes QC and "
                "is picked up")

    def _gas_gate(self, customer, equip_rows, planned_max_depth_m):
        """A tank rents with whatever gas the last fill put in it:
        nitrox/trimix contents need the matching certification,
        and the planned depth may not exceed the mix MOD."""
        for equip in equip_rows:
            if equip["equip_type"] != "tank":
                continue
            view = equip if "current_gas_type" in equip else \
                self._equipment_view(equip)
            gas = view["current_gas_type"]
            if gas in ("nitrox", "trimix") \
                    and not customer["nitrox_certified"]:
                raise ConflictError(
                    f"tank {equip['asset_code']} contains {gas}; "
                    "it rents only to nitrox-certified divers")
            if gas == "trimix" and not cert_at_least(
                    customer["cert_level"], "advanced_open_water"):
                raise ConflictError(
                    f"tank {equip['asset_code']} contains trimix; "
                    "it rents only to advanced_open_water divers "
                    "or above")
            if gas in ("nitrox", "trimix") \
                    and not planned_max_depth_m:
                # Depth 0 means "unspecified" (the CLI default);
                # it must not silently skip the MOD and
                # certification-depth gates for enriched gas.
                # An explicit planned depth is required, and it
                # is then checked against both limits.
                raise ConflictError(
                    f"tank {equip['asset_code']} contains {gas} "
                    f"(MOD {view['current_mod_m']}m); declare an "
                    "explicit planned_max_depth_m within the MOD "
                    "and the diver's certification limit -- an "
                    "unspecified depth (0) cannot rent enriched "
                    "gas")
            if gas in ("nitrox", "trimix") \
                    and view["current_mod_m"] is not None \
                    and planned_max_depth_m > view["current_mod_m"]:
                raise ConflictError(
                    f"planned depth {planned_max_depth_m}m exceeds "
                    f"the {view['current_mod_m']}m MOD of the "
                    f"{gas} in tank {equip['asset_code']}")

    @staticmethod
    def _cover_date(end):
        """Last calendar date a rental ending at `end` occupies."""
        return (end - timedelta(microseconds=1)).date()

    def _rental_safety_gates(self, customer, equip_rows, end,
                             planned_max_depth_m):
        """Condition, tank-test/service coverage for the WHOLE
        rental period (not just its first day), certification and
        tank-gas gates. Shared by create, checkout and extend."""
        cover = self._cover_date(end)
        for equip in equip_rows:
            self._condition_gate(equip)
            self._qc_quarantine_gate(equip)
            self._tank_gate(equip, cover)
            self._service_gate(equip, cover)
        self._cert_gate_for_rental(customer, equip_rows,
                                   planned_max_depth_m)
        self._gas_gate(customer, equip_rows, planned_max_depth_m)

    # ------------------------------------------------ service catalog
    @_atomic
    def add_service(self, code, name, price_cents,
                    estimated_minutes=30, resets_service=False,
                    extends_vip=False, extends_hydro=False,
                    notes=""):
        code = normalize_code(code, "code")
        require_cents(price_cents, "price_cents")
        require_int(estimated_minutes, "estimated_minutes",
                    minimum=0, maximum=100000)
        if self.store.query_one(
                "SELECT id FROM service_catalog WHERE code=?",
                (code,)):
            raise ConflictError(f"service code {code} exists")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO service_catalog(code,name,price_cents,"
                "estimated_minutes,resets_service,extends_vip,"
                "extends_hydro,notes,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (code, require_text(name, "name", max_len=120),
                 price_cents, estimated_minutes,
                 1 if require_bool(resets_service,
                                   "resets_service") else 0,
                 1 if require_bool(extends_vip, "extends_vip") else 0,
                 1 if require_bool(extends_hydro,
                                   "extends_hydro") else 0,
                 optional_text(notes, "notes"), iso(self.now())))
            sid = cur.lastrowid
        return self._get("service_catalog", sid, "service")

    def list_services(self, active_only=False):
        sql = "SELECT * FROM service_catalog"
        if active_only:
            sql += " WHERE active=1"
        return self.store.query(sql + " ORDER BY code")

    @_atomic
    def set_service_active(self, service_id, active):
        service = self._get("service_catalog", service_id, "service")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE service_catalog SET active=? WHERE id=?",
                (1 if require_bool(active, "active") else 0,
                 service["id"]))
        return self._get("service_catalog", service_id, "service")

    @_atomic
    def seed_service_catalog(self):
        """Idempotently seed the standard dive-service catalog."""
        catalog = [
            ("REG-ANNUAL", "Regulator annual service", 12000, 90,
             True, False, False),
            ("BCD-SERVICE", "BCD service and inflator check", 7000,
             45, True, False, False),
            ("COMP-BATTERY", "Dive computer battery and pressure "
             "test", 4500, 30, True, False, False),
            ("TANK-VIP", "Tank visual inspection (VIP)", 2500, 20,
             False, True, False),
            ("TANK-HYDRO", "Tank hydrostatic test", 6000, 30,
             False, False, True),
            ("O-RING-KIT", "O-ring kit replacement", 1800, 20,
             False, False, False),
            ("REG-OVERHAUL", "Regulator full overhaul", 18000, 150,
             True, False, False),
            ("DRYSUIT-LEAK", "Drysuit leak test and seal check",
             9000, 60, False, False, False),
        ]
        created = 0
        for code, name, price, minutes, resets, vip, hydro in catalog:
            if not self.store.query_one(
                    "SELECT id FROM service_catalog WHERE code=?",
                    (code,)):
                self.add_service(code, name, price,
                                 estimated_minutes=minutes,
                                 resets_service=resets,
                                 extends_vip=vip, extends_hydro=hydro)
                created += 1
        return {"created": created,
                "services": self.list_services()}

    # ------------------------------------------------------ products
    @_atomic
    def add_product(self, sku, name, category="other", stock=0,
                    reorder_point=0, cost_cents=0, price_cents=0,
                    notes=""):
        sku = normalize_code(sku, "sku")
        require_int(stock, "stock", minimum=0, maximum=10 ** 9)
        require_int(reorder_point, "reorder_point", minimum=0,
                    maximum=10 ** 9)
        require_cents(cost_cents, "cost_cents")
        require_cents(price_cents, "price_cents")
        if self.store.query_one(
                "SELECT id FROM products WHERE sku=?", (sku,)):
            raise ConflictError(f"sku {sku} exists")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO products(sku,name,category,stock,"
                "reorder_point,cost_cents,price_cents,notes,"
                "created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (sku, require_text(name, "name", max_len=160),
                 optional_text(category, "category", max_len=60)
                 or "other", stock, reorder_point, cost_cents,
                 price_cents, optional_text(notes, "notes"),
                 iso(self.now())))
            pid = cur.lastrowid
            if stock:
                self._move_stock(conn, pid, stock, "initial", "", None,
                                 already_applied=True)
        return self.get_product(pid)

    def get_product(self, product_id):
        return self._get("products", product_id, "product")

    def find_product(self, sku):
        code = normalize_code(sku, "sku")
        row = self.store.query_one(
            "SELECT * FROM products WHERE sku=?", (code,))
        if row is None:
            raise NotFoundError(f"product {code} not found")
        return row

    def list_products(self, active_only=False, low_stock_only=False):
        sql = "SELECT * FROM products WHERE 1=1"
        if active_only:
            sql += " AND active=1"
        if low_stock_only:
            sql += " AND stock<=reorder_point"
        return self.store.query(sql + " ORDER BY sku")

    @_atomic
    def set_product_active(self, product_id, active):
        product = self.get_product(product_id)
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE products SET active=? WHERE id=?",
                (1 if require_bool(active, "active") else 0,
                 product["id"]))
        return self.get_product(product_id)

    def _move_stock(self, conn, product_id, delta, reason, ref_type,
                    ref_id, already_applied=False):
        row = conn.execute(
            "SELECT stock FROM products WHERE id=?",
            (product_id,)).fetchone()
        balance = row[0] if already_applied else row[0] + delta
        if balance < 0:
            raise ConflictError("stock cannot go negative")
        if not already_applied:
            conn.execute(
                "UPDATE products SET stock=? WHERE id=?",
                (balance, product_id))
        conn.execute(
            "INSERT INTO stock_moves(product_id,delta,"
            "balance_after,reason,ref_type,ref_id,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (product_id, delta, balance, reason, ref_type or "",
             ref_id, iso(self.now())))
        return balance

    @_atomic
    def adjust_stock(self, product_id, delta, reason="adjust"):
        product = self.get_product(product_id)
        require_int(delta, "delta", maximum=10 ** 9)
        if delta == 0:
            raise ValidationError("delta must not be zero")
        reason = require_text(reason, "reason", max_len=60)
        if reason in ("initial", "sale", "sale_return", "job_part",
                      "job_cancel"):
            raise ValidationError(
                f"stock reason {reason!r} is reserved for "
                "system movements")
        with self.store.transaction() as conn:
            self._move_stock(conn, product["id"], delta, reason,
                             "", None)
        return self.get_product(product_id)

    # ------------------------------------------------------- rentals
    def _blocking_rentals(self, conn, equipment_id, start, end,
                          exclude_rental_id=None):
        rows = conn.execute(
            "SELECT r.id, r.contract_number, r.start_at, r.end_at "
            "FROM rental_items i JOIN rentals r ON r.id=i.rental_id "
            "WHERE i.equipment_id=? AND r.status IN "
            "('reserved','checked_out') AND i.returned_at IS NULL",
            (equipment_id,)).fetchall()
        blockers = []
        for row in rows:
            if exclude_rental_id and row[0] == exclude_rental_id:
                continue
            other_start = parse_datetime(row[2], "start_at")
            other_end = parse_datetime(row[3], "end_at")
            if overlaps(start, end, other_start, other_end):
                blockers.append({"id": row[0],
                                 "contract_number": row[1],
                                 "start_at": row[2],
                                 "end_at": row[3]})
        return blockers

    def check_availability(self, equipment_id, start_at, end_at):
        equip = self.get_equipment(equipment_id)
        start = parse_datetime(start_at, "start_at")
        end = parse_datetime(end_at, "end_at")
        if end <= start:
            raise ValidationError("end_at must be after start_at")
        with self.store.transaction() as conn:
            blockers = self._blocking_rentals(conn, equipment_id,
                                              start, end)
        return {"equipment_id": equipment_id,
                "asset_code": equip["asset_code"],
                "available": not blockers
                and not equip["qc_quarantined"]
                and equip["status"] in ("available", "rented"),
                "status": equip["status"], "blockers": blockers}

    def search_availability(self, start_at, end_at, equip_type=None,
                            size_label=None):
        start = parse_datetime(start_at, "start_at")
        end = parse_datetime(end_at, "end_at")
        if end <= start:
            raise ValidationError("end_at must be after start_at")
        result = []
        for equip in self.list_equipment(equip_type=equip_type,
                                         size_label=size_label):
            if equip["status"] not in ("available", "rented") \
                    or equip["qc_quarantined"]:
                continue
            with self.store.transaction() as conn:
                blockers = self._blocking_rentals(
                    conn, equip["id"], start, end)
            if not blockers:
                result.append(equip)
        return result

    @_atomic
    def create_rental(self, customer_id, items, start_at, end_at,
                      planned_max_depth_m=0, discount_cents=0,
                      discount_bps=0, discount_reason="", notes=""):
        customer = self.get_customer(customer_id)
        if not customer["active"]:
            raise ConflictError("customer is inactive")
        start = parse_datetime(start_at, "start_at")
        end = parse_datetime(end_at, "end_at")
        if end <= start:
            raise ValidationError("end_at must be after start_at")
        if not isinstance(items, (list, tuple)) or not items:
            raise ValidationError("a rental needs at least one item")
        prepared = []
        seen = set()
        for entry in items:
            if not isinstance(entry, dict):
                raise ValidationError("each item must be an object")
            if "equipment_id" in entry:
                equip = self.get_equipment(entry["equipment_id"])
            elif "asset_code" in entry:
                equip = self.find_equipment(entry["asset_code"])
            else:
                raise ValidationError(
                    "each item needs equipment_id or asset_code")
            if equip["id"] in seen:
                raise ValidationError(
                    f"duplicate equipment {equip['asset_code']}")
            seen.add(equip["id"])
            plan = entry.get("rate_plan", "day")
            require_choice(plan, "rate_plan", RATE_PLANS)
            if equip["status"] in ("maintenance", "retired", "lost"):
                raise ConflictError(
                    f"{equip['asset_code']} is {equip['status']} "
                    "and cannot be rented")
            units = plan_units(plan, start, end)
            rate = equip[f"rate_{plan}_cents"]
            prepared.append((equip, plan, units, rate))
        self._rental_safety_gates(
            customer, [p[0] for p in prepared], end,
            planned_max_depth_m)
        subtotal = sum(units * rate
                       for _e, _p, units, rate in prepared)
        discount, reason = self._discount(
            subtotal, discount_cents, discount_bps, discount_reason)
        tax_bps, tax, total = self._taxed_total(subtotal, discount)
        deposit_required = sum(e["deposit_cents"]
                               for e, _p, _u, _r in prepared)
        with self.store.transaction() as conn:
            for equip, _plan, _units, _rate in prepared:
                blockers = self._blocking_rentals(
                    conn, equip["id"], start, end)
                if blockers:
                    raise ConflictError(
                        f"{equip['asset_code']} is already booked "
                        f"by {blockers[0]['contract_number']} for "
                        "an overlapping period")
            number = self.store.next_counter(conn, "rental")
            cur = conn.execute(
                "INSERT INTO rentals(contract_number,customer_id,"
                "status,start_at,end_at,planned_max_depth_m,"
                "subtotal_cents,discount_cents,discount_reason,"
                "tax_bps,tax_cents,total_cents,"
                "deposit_required_cents,notes,created_at) "
                "VALUES(?,?,'reserved',?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"RNT-{number:06d}", customer_id, iso(start),
                 iso(end), planned_max_depth_m, subtotal, discount,
                 reason, tax_bps, tax, total, deposit_required,
                 optional_text(notes, "notes"), iso(self.now())))
            rental_id = cur.lastrowid
            for equip, plan, units, rate in prepared:
                conn.execute(
                    "INSERT INTO rental_items(rental_id,"
                    "equipment_id,rate_plan,units,unit_rate_cents,"
                    "line_total_cents,deposit_cents) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (rental_id, equip["id"], plan, units, rate,
                     units * rate, equip["deposit_cents"]))
        return self.get_rental(rental_id)

    def _paid(self, ref_type, ref_id, kind="charge"):
        row = self.store.query_one(
            "SELECT COALESCE(SUM(amount_cents),0) AS total FROM "
            "payments WHERE ref_type=? AND ref_id=? AND kind=?",
            (ref_type, ref_id, kind))
        return row["total"]

    def _rental_view(self, rental):
        rental = dict(rental)
        rental["items"] = self.store.query(
            "SELECT i.*, e.asset_code, e.equip_type, e.size_label "
            "FROM rental_items i JOIN equipment e "
            "ON e.id=i.equipment_id WHERE i.rental_id=? ORDER BY i.id",
            (rental["id"],))
        rental["paid_cents"] = self._paid("rental", rental["id"])
        rental["deposit_collected_cents"] = self._paid(
            "rental", rental["id"], kind="deposit")
        rental["balance_cents"] = rental["total_cents"] \
            - rental["paid_cents"]
        rental["overdue"] = bool(
            rental["status"] == "checked_out"
            and parse_datetime(rental["end_at"], "end_at")
            < self.now()
            and any(not i["returned_at"] for i in rental["items"]))
        return rental

    def get_rental(self, rental_id):
        return self._rental_view(
            self._get("rentals", rental_id, "rental"))

    def list_rentals(self, status=None, customer_id=None,
                     overdue_only=False):
        sql = "SELECT * FROM rentals WHERE 1=1"
        params = []
        if status is not None:
            if status == "overdue":
                overdue_only = True
            else:
                require_choice(status, "status", RENTAL_STATUSES)
                sql += " AND status=?"
                params.append(status)
        if customer_id:
            sql += " AND customer_id=?"
            params.append(customer_id)
        rentals = [self._rental_view(r) for r in
                   self.store.query(sql + " ORDER BY start_at",
                                    params)]
        if overdue_only:
            rentals = [r for r in rentals if r["overdue"]]
        return rentals

    @_atomic
    def checkout_rental(self, rental_id):
        rental = self.get_rental(rental_id)
        if rental["status"] != "reserved":
            raise ConflictError("only a reserved rental can check out")
        start = parse_datetime(rental["start_at"], "start_at")
        end = parse_datetime(rental["end_at"], "end_at")
        now = self.now()
        if now < start:
            raise ConflictError(
                "rental does not start until "
                f"{rental['start_at']}; gear cannot check out "
                "before its start")
        if now >= end:
            raise ConflictError(
                "rental period already ended at "
                f"{rental['end_at']}; extend or rebook it before "
                "checkout")
        customer = self.get_customer(rental["customer_id"])
        if not customer["active"]:
            raise ConflictError("customer is inactive")
        if not customer["waiver_signed"]:
            raise ConflictError(
                "liability waiver must be signed before checkout")
        if self._setting_int("deposit_required") \
                and rental["deposit_collected_cents"] \
                < rental["deposit_required_cents"]:
            raise ConflictError(
                "deposit must be collected before checkout "
                f"({rental['deposit_collected_cents']} of "
                f"{rental['deposit_required_cents']} cents held)")
        equip_rows = [self.get_equipment(i["equipment_id"])
                      for i in rental["items"]]
        # Re-check every safety gate at the counter, including
        # test/service coverage through the rental end: gear that
        # went out of test between booking and pickup stays ashore.
        self._rental_safety_gates(
            customer, equip_rows, end,
            rental["planned_max_depth_m"])
        for equip in equip_rows:
            if equip["status"] != "available":
                raise ConflictError(
                    f"{equip['asset_code']} is {equip['status']}, "
                    "not available for checkout")
        with self.store.transaction() as conn:
            for equip in equip_rows:
                blockers = self._blocking_rentals(
                    conn, equip["id"],
                    parse_datetime(rental["start_at"], "start_at"),
                    parse_datetime(rental["end_at"], "end_at"),
                    exclude_rental_id=rental_id)
                if blockers:
                    raise ConflictError(
                        f"{equip['asset_code']} is booked by "
                        f"{blockers[0]['contract_number']}")
                conn.execute(
                    "UPDATE equipment SET status='rented', "
                    "rental_count=rental_count+1, "
                    "rentals_since_service="
                    "rentals_since_service+1 WHERE id=?",
                    (equip["id"],))
            conn.execute(
                "UPDATE rentals SET status='checked_out', "
                "checked_out_at=? WHERE id=?",
                (iso(self.now()), rental_id))
        return self.get_rental(rental_id)

    @_atomic
    def cancel_rental(self, rental_id):
        rental = self.get_rental(rental_id)
        if rental["status"] != "reserved":
            raise ConflictError(
                "only a reserved rental can be cancelled")
        self._block_if_live_invoice("rental", rental_id,
                                    "cancelling the rental")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE rentals SET status='cancelled', "
                "cancelled_at=? WHERE id=?",
                (iso(self.now()), rental_id))
        return self.get_rental(rental_id)

    @_atomic
    def extend_rental(self, rental_id, new_end_at):
        rental = self.get_rental(rental_id)
        if rental["status"] not in ("reserved", "checked_out"):
            raise ConflictError("only an open rental can be extended")
        new_end = parse_datetime(new_end_at, "new_end_at")
        start = parse_datetime(rental["start_at"], "start_at")
        old_end = parse_datetime(rental["end_at"], "end_at")
        if new_end <= old_end:
            raise ValidationError(
                "new_end_at must be after the current end")
        self._block_if_live_invoice(
            "rental", rental_id, "extending the rental")
        customer = self.get_customer(rental["customer_id"])
        if not customer["active"]:
            raise ConflictError("customer is inactive")
        if rental["status"] == "checked_out" \
                and not customer["waiver_signed"]:
            raise ConflictError(
                "liability waiver must be signed to extend")
        open_equip = [self.get_equipment(i["equipment_id"])
                      for i in rental["items"]
                      if not i["returned_at"]]
        self._rental_safety_gates(
            customer, open_equip, new_end,
            rental["planned_max_depth_m"])
        # Extending while overdue does not erase the late fee
        # already accrued against the old end.
        late = rental["late_fee_cents"]
        if rental["status"] == "checked_out":
            late = max(late, late_fee_cents(
                old_end, self.now(),
                self._setting_int("late_fee_per_hour_cents"),
                self._setting_int("late_fee_cap_cents")))
        with self.store.transaction() as conn:
            for item in rental["items"]:
                if item["returned_at"]:
                    continue
                blockers = self._blocking_rentals(
                    conn, item["equipment_id"], start, new_end,
                    exclude_rental_id=rental_id)
                if blockers:
                    raise ConflictError(
                        f"{item['asset_code']} is booked by "
                        f"{blockers[0]['contract_number']} in the "
                        "extension period")
            subtotal = 0
            for item in rental["items"]:
                if item["returned_at"]:
                    subtotal += item["line_total_cents"]
                    continue
                units = plan_units(item["rate_plan"], start, new_end)
                line_total = units * item["unit_rate_cents"]
                subtotal += line_total
                conn.execute(
                    "UPDATE rental_items SET units=?,"
                    "line_total_cents=? WHERE id=?",
                    (units, line_total, item["id"]))
            conn.execute(
                "UPDATE rentals SET end_at=?, subtotal_cents=?, "
                "late_fee_cents=? WHERE id=?",
                (iso(new_end), subtotal, late, rental_id))
            self._recompute_rental(conn, rental_id)
        return self.get_rental(rental_id)

    def _recompute_rental(self, conn, rental_id):
        row = conn.execute(
            "SELECT subtotal_cents, discount_cents, late_fee_cents,"
            "damage_cents, tax_bps FROM rentals WHERE id=?",
            (rental_id,)).fetchone()
        subtotal, discount, late, damage, tax_bps = row
        taxable = subtotal - discount + late + damage
        tax = percent_of(taxable, tax_bps)
        conn.execute(
            "UPDATE rentals SET tax_cents=?, total_cents=? WHERE id=?",
            (tax, taxable + tax, rental_id))

    @staticmethod
    def _damage_cap(equip):
        """Damage/lost charges cap at replacement value."""
        return max(equip["purchase_cost_cents"],
                   equip["deposit_cents"])

    @_atomic
    def return_items(self, rental_id, returns):
        """Partial returns supported; late fee is the maximum
        assessed so far, never double-counted."""
        rental = self.get_rental(rental_id)
        if rental["status"] != "checked_out":
            raise ConflictError(
                "only a checked-out rental can accept returns")
        if not isinstance(returns, (list, tuple)) or not returns:
            raise ValidationError("returns must be a non-empty list")
        by_equipment = {i["equipment_id"]: i
                        for i in rental["items"]}
        seen = set()
        prepared = []
        for entry in returns:
            if not isinstance(entry, dict) \
                    or "equipment_id" not in entry:
                raise ValidationError(
                    "each return needs an equipment_id")
            eid = entry["equipment_id"]
            if eid in seen:
                raise ValidationError("duplicate equipment in returns")
            seen.add(eid)
            item = by_equipment.get(eid)
            if item is None:
                raise ValidationError(
                    "that equipment is not part of this rental")
            if item["returned_at"]:
                raise ConflictError(
                    f"{item['asset_code']} was already returned")
            condition = entry.get("condition", "good")
            require_choice(condition, "condition", CONDITIONS)
            damage = require_cents(entry.get("damage_cents", 0),
                                   "damage_cents")
            damage_notes = optional_text(
                entry.get("damage_notes", ""), "damage_notes")
            if damage and not damage_notes:
                raise ValidationError(
                    "a damage charge requires damage_notes")
            equip = self.get_equipment(eid)
            cap = self._damage_cap(equip)
            if damage > cap:
                raise ValidationError(
                    f"damage charge {damage} exceeds the "
                    f"replacement-value cap of {cap} cents for "
                    f"{equip['asset_code']}")
            prepared.append((item, condition, damage, damage_notes))
        now = self.now()
        end = parse_datetime(rental["end_at"], "end_at")
        fee_now = late_fee_cents(
            end, now, self._setting_int("late_fee_per_hour_cents"),
            self._setting_int("late_fee_cap_cents"))
        with self.store.transaction() as conn:
            damage_total = rental["damage_cents"]
            for item, condition, damage, damage_notes in prepared:
                conn.execute(
                    "UPDATE rental_items SET returned_at=?,"
                    "return_condition=?, damage_cents=?,"
                    "damage_notes=? WHERE id=?",
                    (iso(now), condition, damage, damage_notes,
                     item["id"]))
                damage_total += damage
                new_status = "maintenance" if condition == "damaged" \
                    else "available"
                conn.execute(
                    "UPDATE equipment SET status=?, condition=? "
                    "WHERE id=?",
                    (new_status, condition, item["equipment_id"]))
            remaining = conn.execute(
                "SELECT COUNT(*) FROM rental_items WHERE rental_id=? "
                "AND returned_at IS NULL", (rental_id,)).fetchone()[0]
            late = max(rental["late_fee_cents"], fee_now)
            if remaining == 0:
                conn.execute(
                    "UPDATE rentals SET status='returned',"
                    "returned_at=?, late_fee_cents=?, damage_cents=? "
                    "WHERE id=?",
                    (iso(now), late, damage_total, rental_id))
            else:
                conn.execute(
                    "UPDATE rentals SET late_fee_cents=?,"
                    "damage_cents=? WHERE id=?",
                    (late, damage_total, rental_id))
            self._recompute_rental(conn, rental_id)
        return self.get_rental(rental_id)

    @_atomic
    def return_rental(self, rental_id, condition="good",
                      damage_cents=0, damage_notes=""):
        rental = self.get_rental(rental_id)
        unreturned = [i for i in rental["items"]
                      if not i["returned_at"]]
        if not unreturned:
            raise ConflictError("nothing left to return")
        returns = [{"equipment_id": i["equipment_id"],
                    "condition": condition,
                    "damage_cents": damage_cents if idx == 0 else 0,
                    "damage_notes": damage_notes if idx == 0 else ""}
                   for idx, i in enumerate(unreturned)]
        return self.return_items(rental_id, returns)

    @_atomic
    def mark_equipment_lost(self, rental_id, equipment_id,
                            charge_cents=None):
        """Lost item: charge defaults to (and caps at) replacement
        value -- purchase cost, else the deposit held for it."""
        rental = self.get_rental(rental_id)
        if rental["status"] != "checked_out":
            raise ConflictError("rental is not checked out")
        item = next((i for i in rental["items"]
                     if i["equipment_id"] == equipment_id), None)
        if item is None or item["returned_at"]:
            raise ConflictError("item is not out on this rental")
        equip = self.get_equipment(equipment_id)
        cap = self._damage_cap(equip)
        if charge_cents is None:
            charge_cents = cap
        require_cents(charge_cents, "charge_cents")
        if charge_cents > cap:
            raise ValidationError(
                f"lost charge {charge_cents} exceeds the "
                f"replacement-value cap of {cap} cents")
        now = self.now()
        end = parse_datetime(rental["end_at"], "end_at")
        fee = late_fee_cents(
            end, now, self._setting_int("late_fee_per_hour_cents"),
            self._setting_int("late_fee_cap_cents"))
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE rental_items SET returned_at=?,"
                "return_condition='damaged', damage_cents=?,"
                "damage_notes='lost by customer' WHERE id=?",
                (iso(now), charge_cents, item["id"]))
            conn.execute(
                "UPDATE equipment SET status='lost' WHERE id=?",
                (equipment_id,))
            remaining = conn.execute(
                "SELECT COUNT(*) FROM rental_items WHERE rental_id=? "
                "AND returned_at IS NULL", (rental_id,)).fetchone()[0]
            late = max(rental["late_fee_cents"], fee)
            damage_total = rental["damage_cents"] + charge_cents
            if remaining == 0:
                conn.execute(
                    "UPDATE rentals SET status='returned',"
                    "returned_at=?, late_fee_cents=?, damage_cents=? "
                    "WHERE id=?",
                    (iso(now), late, damage_total, rental_id))
            else:
                conn.execute(
                    "UPDATE rentals SET late_fee_cents=?,"
                    "damage_cents=? WHERE id=?",
                    (late, damage_total, rental_id))
            self._recompute_rental(conn, rental_id)
        return self.get_rental(rental_id)

    @_atomic
    def release_deposit(self, rental_id):
        """Refund the held deposit minus any unpaid balance, back
        by the original deposit tender(s)."""
        rental = self.get_rental(rental_id)
        if rental["status"] not in ("returned", "cancelled"):
            raise ConflictError(
                "deposit is released after the rental is returned "
                "or cancelled")
        held = rental["deposit_collected_cents"]
        if held <= 0:
            raise ConflictError("no deposit is held")
        # A cancelled rental never went out: the whole deposit
        # goes back, none of it is applied to the rental charge.
        keep = 0 if rental["status"] == "cancelled" else \
            min(held, max(0, rental["balance_cents"]))
        refund = held - keep
        tenders = self.store.query(
            "SELECT method, gift_card_code, "
            "SUM(amount_cents) AS net FROM payments "
            "WHERE ref_type='rental' AND ref_id=? AND kind='deposit' "
            "GROUP BY method, gift_card_code ORDER BY MIN(id)",
            (rental_id,))
        with self.store.transaction() as conn:
            remaining_keep = keep
            remaining_refund = refund
            for tender in tenders:
                net = tender["net"]
                if net <= 0:
                    continue
                method = tender["method"]
                if method == "gift_card" and tender["gift_card_code"]:
                    card_row = self.store.query_one(
                        "SELECT * FROM gift_cards WHERE code=?",
                        (tender["gift_card_code"],))
                    if card_row is None or \
                            self._gift_card_dead(card_row):
                        # Dead card: its deposit share is released
                        # as cash instead of being trapped.
                        method = "cash"
                        tender = dict(tender, gift_card_code="")
                applied = min(net, remaining_keep)
                if applied:
                    conn.execute(
                        "INSERT INTO payments(ref_type,ref_id,kind,"
                        "method,amount_cents,gift_card_code,notes,"
                        "created_at) VALUES('rental',?,'deposit',"
                        "?,?,?,'deposit applied to balance',?)",
                        (rental_id, method, -applied,
                         tender["gift_card_code"], iso(self.now())))
                    conn.execute(
                        "INSERT INTO payments(ref_type,ref_id,kind,"
                        "method,amount_cents,gift_card_code,notes,"
                        "created_at) VALUES('rental',?,'charge',"
                        "?,?,?,'paid from deposit',?)",
                        (rental_id, method, applied,
                         tender["gift_card_code"], iso(self.now())))
                    if method == "gift_card":
                        # The card funded the deposit; applying it
                        # to the charge keeps the same card on the
                        # charge payment, ledger unchanged in total.
                        pass
                    remaining_keep -= applied
                    net -= applied
                back = min(net, remaining_refund)
                if back:
                    conn.execute(
                        "INSERT INTO payments(ref_type,ref_id,kind,"
                        "method,amount_cents,gift_card_code,notes,"
                        "created_at) VALUES('rental',?,'deposit',"
                        "?,?,?,'deposit released',?)",
                        (rental_id, method, -back,
                         tender["gift_card_code"], iso(self.now())))
                    if method == "gift_card" and \
                            tender["gift_card_code"]:
                        self._gift_credit(
                            conn, tender["gift_card_code"], back,
                            "deposit released", "rental", rental_id,
                            allow_expired_fallback=True)
                    remaining_refund -= back
            if remaining_keep or remaining_refund:
                raise ConflictError(
                    "deposit tenders do not cover the held amount")
        result = self.get_rental(rental_id)
        result["deposit_released_cents"] = refund
        result["deposit_applied_cents"] = keep
        return result

    # -------------------------------------------------- service jobs
    @_atomic
    def create_job(self, customer_id=None, equipment_id=None,
                   customer_equipment="", services=(), parts=(),
                   technician_id=None, promised_on=None,
                   rush_fee_cents=0, discount_cents=0,
                   discount_bps=0, discount_reason="", notes=""):
        if customer_id is not None:
            customer = self.get_customer(customer_id)
            if not customer["active"]:
                raise ConflictError("customer is inactive")
        equip = None
        if equipment_id is not None:
            equip = self.get_equipment(equipment_id)
            if equip["status"] in ("rented", "retired", "lost"):
                raise ConflictError(
                    f"{equip['asset_code']} is {equip['status']} "
                    "and cannot enter the workshop")
            if self._open_job_for_equipment(equipment_id):
                raise ConflictError(
                    f"{equip['asset_code']} already has an open "
                    "workshop job")
        customer_equipment = optional_text(
            customer_equipment, "customer_equipment", max_len=200)
        if equip is None and not customer_equipment:
            raise ValidationError(
                "a job needs fleet equipment_id or a "
                "customer_equipment description")
        if technician_id is not None:
            self._require_staff_role(technician_id,
                                     TECHNICIAN_ROLES, "technician")
        require_cents(rush_fee_cents, "rush_fee_cents")
        promised = parse_date(promised_on, "promised_on").isoformat() \
            if promised_on is not None else None
        service_lines = []
        for entry in services or ():
            if isinstance(entry, str):
                entry = {"code": entry}
            if not isinstance(entry, dict):
                raise ValidationError("each service must be an object")
            if "service_id" in entry:
                catalog = self._get("service_catalog",
                                    entry["service_id"], "service")
            elif "code" in entry:
                code = normalize_code(entry["code"], "code")
                catalog = self.store.query_one(
                    "SELECT * FROM service_catalog WHERE code=?",
                    (code,))
                if catalog is None:
                    raise NotFoundError(f"service {code} not found")
            else:
                raise ValidationError(
                    "each service needs service_id or code")
            if not catalog["active"]:
                raise ConflictError(
                    f"service {catalog['code']} is inactive")
            qty = require_int(entry.get("quantity", 1), "quantity",
                              minimum=1, maximum=1000)
            service_lines.append((catalog, qty))
        part_lines = []
        wanted = {}
        for entry in parts or ():
            if not isinstance(entry, dict):
                raise ValidationError("each part must be an object")
            if "product_id" in entry:
                product = self.get_product(entry["product_id"])
            elif "sku" in entry:
                product = self.find_product(entry["sku"])
            else:
                raise ValidationError(
                    "each part needs product_id or sku")
            if not product["active"]:
                raise ConflictError(
                    f"product {product['sku']} is inactive")
            qty = require_int(entry.get("quantity", 1), "quantity",
                              minimum=1, maximum=10 ** 6)
            wanted[product["id"]] = wanted.get(product["id"], 0) + qty
            part_lines.append((product, qty))
        for product, _qty in part_lines:
            if product["stock"] < wanted[product["id"]]:
                raise ConflictError(
                    f"insufficient stock for {product['sku']} "
                    f"({product['stock']} on hand)")
        services_cents = sum(c["price_cents"] * q
                             for c, q in service_lines)
        parts_cents = sum(p["price_cents"] * q
                          for p, q in part_lines)
        subtotal = services_cents + parts_cents + rush_fee_cents
        discount, reason = self._discount(
            subtotal, discount_cents, discount_bps, discount_reason)
        tax_bps, tax, total = self._taxed_total(subtotal, discount)
        with self.store.transaction() as conn:
            number = self.store.next_counter(conn, "job")
            cur = conn.execute(
                "INSERT INTO service_jobs(ticket_number,customer_id,"
                "equipment_id,customer_equipment,status,"
                "technician_id,promised_on,rush_fee_cents,"
                "discount_cents,discount_reason,services_cents,"
                "parts_cents,tax_bps,tax_cents,total_cents,"
                "received_at,notes,created_at) VALUES(?,?,?,?,"
                "'received',?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"JOB-{number:06d}", customer_id, equipment_id,
                 customer_equipment, technician_id, promised,
                 rush_fee_cents, discount, reason, services_cents,
                 parts_cents, tax_bps, tax, total,
                 iso(self.now()), optional_text(notes, "notes"),
                 iso(self.now())))
            job_id = cur.lastrowid
            for catalog, qty in service_lines:
                conn.execute(
                    "INSERT INTO job_services(job_id,service_id,"
                    "service_code,description,quantity,"
                    "unit_price_cents,line_total_cents,"
                    "estimated_minutes) VALUES(?,?,?,?,?,?,?,?)",
                    (job_id, catalog["id"], catalog["code"],
                     catalog["name"], qty, catalog["price_cents"],
                     catalog["price_cents"] * qty,
                     catalog["estimated_minutes"]))
            for product, qty in part_lines:
                conn.execute(
                    "INSERT INTO job_parts(job_id,product_id,sku,"
                    "description,quantity,unit_price_cents,"
                    "line_total_cents) VALUES(?,?,?,?,?,?,?)",
                    (job_id, product["id"], product["sku"],
                     product["name"], qty, product["price_cents"],
                     product["price_cents"] * qty))
                self._move_stock(conn, product["id"], -qty,
                                 "job_part", "job", job_id)
            if equip is not None:
                conn.execute(
                    "UPDATE equipment SET status='maintenance' "
                    "WHERE id=?", (equipment_id,))
        return self.get_job(job_id)

    def _job_view(self, job):
        job = dict(job)
        job["services"] = self.store.query(
            "SELECT * FROM job_services WHERE job_id=? ORDER BY id",
            (job["id"],))
        job["parts"] = self.store.query(
            "SELECT * FROM job_parts WHERE job_id=? ORDER BY id",
            (job["id"],))
        job["paid_cents"] = self._paid("job", job["id"])
        job["balance_cents"] = job["total_cents"] - job["paid_cents"]
        job["overdue"] = bool(
            job["status"] in OPEN_JOB_STATUSES
            and job["promised_on"]
            and parse_date(job["promised_on"], "promised_on")
            < self.today())
        return job

    def get_job(self, job_id):
        return self._job_view(
            self._get("service_jobs", job_id, "service job"))

    def list_jobs(self, status=None, technician_id=None):
        sql = "SELECT * FROM service_jobs WHERE 1=1"
        params = []
        if status is not None:
            require_choice(status, "status", JOB_STATUSES)
            sql += " AND status=?"
            params.append(status)
        if technician_id:
            sql += " AND technician_id=?"
            params.append(technician_id)
        return [self._job_view(r) for r in
                self.store.query(sql + " ORDER BY received_at",
                                 params)]

    @_atomic
    def assign_technician(self, job_id, technician_id):
        job = self.get_job(job_id)
        if job["status"] not in OPEN_JOB_STATUSES:
            raise ConflictError("job is closed")
        self._require_staff_role(technician_id, TECHNICIAN_ROLES,
                                 "technician")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE service_jobs SET technician_id=? WHERE id=?",
                (technician_id, job_id))
        return self.get_job(job_id)

    @_atomic
    def log_labor(self, job_id, minutes):
        job = self.get_job(job_id)
        if job["status"] not in OPEN_JOB_STATUSES:
            raise ConflictError("job is closed")
        require_int(minutes, "minutes", minimum=1, maximum=100000)
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE service_jobs SET labor_minutes="
                "labor_minutes+? WHERE id=?", (minutes, job_id))
        return self.get_job(job_id)

    @_atomic
    def record_qc(self, job_id, passed, pressure_bar=0, notes=""):
        """Record the QC pressure test. Only in quality_check; a
        pass is required before the job may advance to ready."""
        job = self.get_job(job_id)
        if job["status"] != "quality_check":
            raise ConflictError(
                "QC can only be recorded in quality_check")
        passed = require_bool(passed, "passed")
        require_int(pressure_bar, "pressure_bar", minimum=0,
                    maximum=1000)
        if passed and pressure_bar < 100:
            raise ValidationError(
                "a passed QC pressure test needs a real test "
                "pressure of at least 100 bar")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE service_jobs SET qc_passed=?, "
                "qc_pressure_bar=?, qc_notes=?, qc_at=?, "
                "qc_quarantine=? WHERE id=?",
                (1 if passed else 0, pressure_bar,
                 optional_text(notes, "notes"), iso(self.now()),
                 0 if passed else 1, job_id))
        return self.get_job(job_id)

    @_atomic
    def advance_job(self, job_id, to_status):
        job = self.get_job(job_id)
        require_choice(to_status, "to_status", JOB_STATUSES)
        allowed = JOB_TRANSITIONS[job["status"]]
        if to_status not in allowed:
            raise ConflictError(
                f"job cannot move {job['status']} -> {to_status}")
        if to_status == "ready" and job["qc_passed"] != 1:
            raise ConflictError(
                "QC pressure test must pass before the job is "
                "ready (record_qc)")
        if to_status == "in_progress" \
                and job["status"] == "quality_check":
            # Rework loop: the QC record is cleared so a fresh
            # test is required next time around, but the gear
            # stays quarantined (qc_quarantine) until a test
            # passes -- cancelling now must not free failed gear.
            with self.store.transaction() as conn:
                conn.execute(
                    "UPDATE service_jobs SET status='in_progress',"
                    "qc_passed=NULL, qc_pressure_bar=0, qc_at=NULL,"
                    "qc_quarantine=1 WHERE id=?", (job_id,))
            return self.get_job(job_id)
        if to_status == "cancelled":
            return self.cancel_job(job_id)
        if to_status == "picked_up":
            if job["balance_cents"] > 0:
                raise ConflictError(
                    "pickup is blocked until the balance is paid "
                    f"({job['balance_cents']} cents due)")
            with self.store.transaction() as conn:
                conn.execute(
                    "UPDATE service_jobs SET status='picked_up',"
                    "picked_up_at=? WHERE id=?",
                    (iso(self.now()), job_id))
                if job["equipment_id"]:
                    self._return_equipment_from_job(conn, job)
            return self.get_job(job_id)
        with self.store.transaction() as conn:
            if to_status == "ready":
                conn.execute(
                    "UPDATE service_jobs SET status='ready',"
                    "ready_at=? WHERE id=?",
                    (iso(self.now()), job_id))
            else:
                conn.execute(
                    "UPDATE service_jobs SET status=? WHERE id=?",
                    (to_status, job_id))
        return self.get_job(job_id)

    def _return_equipment_from_job(self, conn, job):
        """Fleet gear returns to available at pickup; catalog flags
        reset the annual-service / VIP / hydro clocks."""
        equip = self.get_equipment(job["equipment_id"])
        flags = {"resets_service": 0, "extends_vip": 0,
                 "extends_hydro": 0}
        for line in job["services"]:
            if line["service_id"]:
                catalog = self._get("service_catalog",
                                    line["service_id"], "service")
                for key in flags:
                    flags[key] = flags[key] or catalog[key]
        today = self.today()
        # Pickup of a QC-passed job is the one event that clears
        # an equipment-level QC quarantine (the job row is
        # already marked picked_up, so the history check sees
        # the release); damaged gear stays in maintenance.
        updates = {"status": "maintenance"
                   if equip["condition"] == "damaged"
                   or job["qc_passed"] != 1
                   or self._equipment_qc_quarantined(equip["id"])
                   else "available",
                   "rentals_since_service": 0}
        if flags["resets_service"]:
            updates["last_service_on"] = today.isoformat()
            updates["service_due_on"] = (
                today + timedelta(days=self._setting_int(
                    "service_interval_days"))).isoformat()
        if flags["extends_vip"] and equip["equip_type"] == "tank":
            updates["vip_expires_on"] = (
                today + timedelta(days=self._setting_int(
                    "vip_interval_days"))).isoformat()
        if flags["extends_hydro"] and equip["equip_type"] == "tank":
            updates["hydro_expires_on"] = (
                today + timedelta(days=self._setting_int(
                    "hydro_interval_days"))).isoformat()
        assignments = ", ".join(f"{k}=?" for k in updates)
        conn.execute(
            f"UPDATE equipment SET {assignments} WHERE id=?",
            (*updates.values(), equip["id"]))

    @_atomic
    def cancel_job(self, job_id):
        job = self.get_job(job_id)
        if job["status"] not in ("received", "in_progress"):
            raise ConflictError(
                "only a received/in-progress job can be cancelled")
        self._block_if_live_invoice("job", job_id,
                                    "cancelling the job")
        with self.store.transaction() as conn:
            for part in job["parts"]:
                remaining = part["quantity"] \
                    - part["returned_quantity"]
                if remaining:
                    self._move_stock(conn, part["product_id"],
                                     remaining, "job_cancel", "job",
                                     job_id)
                    conn.execute(
                        "UPDATE job_parts SET returned_quantity="
                        "quantity WHERE id=?", (part["id"],))
            conn.execute(
                "UPDATE service_jobs SET status='cancelled',"
                "cancelled_at=? WHERE id=?",
                (iso(self.now()), job_id))
            if job["equipment_id"]:
                equip = self.get_equipment(job["equipment_id"])
                # Gear that was being worked on -- and above all
                # gear that failed QC -- is quarantined in
                # maintenance, not returned to the rental fleet.
                # Only a job cancelled before work started frees
                # it, and never while an earlier QC quarantine is
                # still active on the equipment: cancelling this
                # (later) job must not clear that quarantine.
                quarantined = equip["qc_quarantined"] \
                    or job["status"] != "received" \
                    or equip["condition"] == "damaged"
                conn.execute(
                    "UPDATE equipment SET status=? WHERE id=?",
                    ("maintenance" if quarantined else "available",
                     job["equipment_id"]))
        return self.get_job(job_id)

    @_atomic
    def add_job_part(self, job_id, product_id=None, sku=None,
                     quantity=1):
        job = self.get_job(job_id)
        if job["status"] not in ("received", "in_progress"):
            raise ConflictError(
                "parts can only be added before quality check")
        self._block_if_live_invoice(
            "job", job_id, "adding parts to the job")
        if product_id is not None:
            product = self.get_product(product_id)
        elif sku is not None:
            product = self.find_product(sku)
        else:
            raise ValidationError("give product_id or sku")
        if not product["active"]:
            raise ConflictError(f"product {product['sku']} inactive")
        qty = require_int(quantity, "quantity", minimum=1,
                          maximum=10 ** 6)
        if product["stock"] < qty:
            raise ConflictError(
                f"insufficient stock for {product['sku']}")
        with self.store.transaction() as conn:
            conn.execute(
                "INSERT INTO job_parts(job_id,product_id,sku,"
                "description,quantity,unit_price_cents,"
                "line_total_cents) VALUES(?,?,?,?,?,?,?)",
                (job_id, product["id"], product["sku"],
                 product["name"], qty, product["price_cents"],
                 product["price_cents"] * qty))
            self._move_stock(conn, product["id"], -qty, "job_part",
                             "job", job_id)
            parts_cents = job["parts_cents"] \
                + product["price_cents"] * qty
            conn.execute(
                "UPDATE service_jobs SET parts_cents=? WHERE id=?",
                (parts_cents, job_id))
            self._recompute_job(conn, job_id)
        return self.get_job(job_id)

    def _recompute_job(self, conn, job_id):
        row = conn.execute(
            "SELECT services_cents, parts_cents, rush_fee_cents, "
            "discount_cents, tax_bps FROM service_jobs WHERE id=?",
            (job_id,)).fetchone()
        services, parts, rush, discount, tax_bps = row
        taxable = services + parts + rush - discount
        tax = percent_of(taxable, tax_bps)
        conn.execute(
            "UPDATE service_jobs SET tax_cents=?, total_cents=? "
            "WHERE id=?", (tax, taxable + tax, job_id))

    # --------------------------------------------------------- sales
    @_atomic
    def create_sale(self, items, customer_id=None, discount_cents=0,
                    discount_bps=0, discount_reason="", notes=""):
        if customer_id is not None:
            customer = self.get_customer(customer_id)
            if not customer["active"]:
                raise ConflictError("customer is inactive")
        if not isinstance(items, (list, tuple)) or not items:
            raise ValidationError("a sale needs at least one item")
        lines = []
        wanted = {}
        for entry in items:
            if not isinstance(entry, dict):
                raise ValidationError("each item must be an object")
            if "product_id" in entry:
                product = self.get_product(entry["product_id"])
            elif "sku" in entry:
                product = self.find_product(entry["sku"])
            else:
                raise ValidationError(
                    "each item needs product_id or sku")
            if not product["active"]:
                raise ConflictError(
                    f"product {product['sku']} is inactive")
            qty = require_int(entry.get("quantity", 1), "quantity",
                              minimum=1, maximum=10 ** 6)
            wanted[product["id"]] = wanted.get(product["id"], 0) + qty
            lines.append((product, qty))
        for product, _qty in lines:
            if product["stock"] < wanted[product["id"]]:
                raise ConflictError(
                    f"insufficient stock for {product['sku']} "
                    f"({product['stock']} on hand)")
        subtotal = sum(p["price_cents"] * q for p, q in lines)
        discount, reason = self._discount(
            subtotal, discount_cents, discount_bps, discount_reason)
        tax_bps, tax, total = self._taxed_total(subtotal, discount)
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO sales(customer_id,status,subtotal_cents,"
                "discount_cents,discount_reason,tax_bps,tax_cents,"
                "total_cents,notes,created_at) VALUES(?,'completed',"
                "?,?,?,?,?,?,?,?)",
                (customer_id, subtotal, discount, reason, tax_bps,
                 tax, total, optional_text(notes, "notes"),
                 iso(self.now())))
            sale_id = cur.lastrowid
            for product, qty in lines:
                conn.execute(
                    "INSERT INTO sale_items(sale_id,product_id,sku,"
                    "description,quantity,unit_price_cents,"
                    "line_total_cents) VALUES(?,?,?,?,?,?,?)",
                    (sale_id, product["id"], product["sku"],
                     product["name"], qty, product["price_cents"],
                     product["price_cents"] * qty))
                self._move_stock(conn, product["id"], -qty, "sale",
                                 "sale", sale_id)
        return self.get_sale(sale_id)

    @staticmethod
    def _returned_value(sale, items):
        gross_returned = sum(
            i["returned_quantity"] * i["unit_price_cents"]
            for i in items)
        if not gross_returned or not sale["subtotal_cents"]:
            return 0, gross_returned
        if all(i["returned_quantity"] >= i["quantity"]
               for i in items):
            return sale["total_cents"], gross_returned
        return (_proportional(sale["total_cents"], gross_returned,
                              sale["subtotal_cents"]),
                gross_returned)

    def _sale_view(self, sale):
        sale = dict(sale)
        sale["items"] = self.store.query(
            "SELECT * FROM sale_items WHERE sale_id=? ORDER BY id",
            (sale["id"],))
        sale["paid_cents"] = self._paid("sale", sale["id"])
        returned_value, gross = self._returned_value(sale,
                                                     sale["items"])
        sale["returned_value_cents"] = returned_value
        sale["gross_returned_cents"] = gross
        sale["balance_cents"] = sale["total_cents"] \
            - returned_value - sale["paid_cents"]
        return sale

    def get_sale(self, sale_id):
        return self._sale_view(self._get("sales", sale_id, "sale"))

    def list_sales(self, customer_id=None, status=None):
        sql = "SELECT * FROM sales WHERE 1=1"
        params = []
        if customer_id:
            sql += " AND customer_id=?"
            params.append(customer_id)
        if status is not None:
            require_choice(status, "status", SALE_STATUSES)
            sql += " AND status=?"
            params.append(status)
        return [self._sale_view(r) for r in
                self.store.query(sql + " ORDER BY created_at",
                                 params)]

    @_atomic
    def return_sale_items(self, sale_id, returns):
        """Restock, reduce the amount owed by the proportional
        value of returned goods (discount + tax included), and
        refund only the excess actually collected -- back to the
        original tender: active gift-card money returns to the
        card first, then each non-gift method up to what it
        collected; a voided/expired card's share falls to cash."""
        sale = self.get_sale(sale_id)
        if sale["status"] in ("returned", "cancelled"):
            raise ConflictError("sale is already fully returned")
        if not isinstance(returns, (list, tuple)) or not returns:
            raise ValidationError("returns must be a non-empty list")
        by_product = {}
        for item in sale["items"]:
            by_product.setdefault(item["product_id"], []).append(item)
        wanted = {}
        for entry in returns:
            if not isinstance(entry, dict):
                raise ValidationError("each return must be an object")
            if "product_id" in entry:
                pid = require_int(entry["product_id"], "product_id",
                                  minimum=1)
            elif "sku" in entry:
                pid = self.find_product(entry["sku"])["id"]
            else:
                raise ValidationError(
                    "each return needs product_id or sku")
            qty = require_int(entry.get("quantity", 1), "quantity",
                              minimum=1, maximum=10 ** 6)
            if pid not in by_product:
                raise ValidationError(
                    "that product is not part of this sale")
            wanted[pid] = wanted.get(pid, 0) + qty
        allocations = []
        for pid, qty in wanted.items():
            lines = by_product[pid]
            available = sum(i["quantity"] - i["returned_quantity"]
                            for i in lines)
            if qty > available:
                raise ConflictError(
                    f"cannot return {qty}; only {available} "
                    "returnable")
            remaining = qty
            for item in lines:
                if remaining == 0:
                    break
                take = min(item["quantity"]
                           - item["returned_quantity"], remaining)
                if take:
                    allocations.append((item, take))
                    remaining -= take
        after_items = []
        taken = {item["id"]: take for item, take in allocations}
        for item in sale["items"]:
            clone = dict(item)
            clone["returned_quantity"] += taken.get(item["id"], 0)
            after_items.append(clone)
        fully_returned = all(
            i["returned_quantity"] >= i["quantity"]
            for i in after_items)
        # Any return changes the invoiced total; void first so
        # the VAT record never stands overstated.
        self._block_if_live_invoice(
            "sale", sale_id, "returning sale items")
        returned_value_after, _gross = self._returned_value(
            sale, after_items)
        owed_after = sale["total_cents"] - returned_value_after
        refund = max(0, sale["paid_cents"] - owed_after)
        gift_refunds = []
        method_refunds = {}
        remaining_refund = refund
        if refund:
            rows = self.store.query(
                "SELECT gift_card_code, SUM(amount_cents) AS net "
                "FROM payments WHERE ref_type='sale' AND ref_id=? "
                "AND kind='charge' AND method='gift_card' "
                "GROUP BY gift_card_code ORDER BY gift_card_code",
                (sale_id,))
            expired_share = 0
            for row in rows:
                if row["net"] <= 0:
                    continue
                card = self.store.query_one(
                    "SELECT * FROM gift_cards WHERE code=?",
                    (row["gift_card_code"],))
                if card is None or self._gift_card_dead(card):
                    expired_share += row["net"]
                    continue
                if remaining_refund == 0:
                    continue
                back = min(row["net"], remaining_refund)
                gift_refunds.append((row["gift_card_code"], back))
                remaining_refund -= back
            if remaining_refund:
                rows = self.store.query(
                    "SELECT method, SUM(amount_cents) AS net FROM "
                    "payments WHERE ref_type='sale' AND ref_id=? "
                    "AND kind='charge' AND method!='gift_card' "
                    "GROUP BY method ORDER BY MIN(id)", (sale_id,))
                for row in rows:
                    if remaining_refund == 0:
                        break
                    if row["net"] <= 0:
                        continue
                    back = min(row["net"], remaining_refund)
                    method_refunds[row["method"]] = \
                        method_refunds.get(row["method"], 0) + back
                    remaining_refund -= back
            if remaining_refund:
                # Only dead gift-card money remains: cash.
                back = min(expired_share, remaining_refund)
                if back:
                    method_refunds["cash"] = \
                        method_refunds.get("cash", 0) + back
                    remaining_refund -= back
            if remaining_refund:
                raise ConflictError(
                    "refund exceeds money collected by tender")
        with self.store.transaction() as conn:
            for item, take in allocations:
                conn.execute(
                    "UPDATE sale_items SET returned_quantity="
                    "returned_quantity+? WHERE id=?",
                    (take, item["id"]))
                self._move_stock(conn, item["product_id"], take,
                                 "sale_return", "sale", sale_id)
            status = "returned" if fully_returned \
                else "partially_returned"
            conn.execute(
                "UPDATE sales SET status=?, refunded_cents="
                "refunded_cents+? WHERE id=?",
                (status, refund, sale_id))
            for code, amount in gift_refunds:
                conn.execute(
                    "INSERT INTO payments(ref_type,ref_id,kind,"
                    "method,amount_cents,gift_card_code,notes,"
                    "created_at) VALUES('sale',?,'charge',"
                    "'gift_card',?,?,'sale return refund',?)",
                    (sale_id, -amount, code, iso(self.now())))
                self._gift_credit(conn, code, amount,
                                  "sale return", "sale", sale_id)
            for method, amount in method_refunds.items():
                conn.execute(
                    "INSERT INTO payments(ref_type,ref_id,kind,"
                    "method,amount_cents,notes,created_at) "
                    "VALUES('sale',?,'charge',?,?,'sale return "
                    "refund',?)",
                    (sale_id, method, -amount, iso(self.now())))
        result = self.get_sale(sale_id)
        result["refund_cents"] = refund
        return result

    # ---------------------------------------------------- tank fills
    @_atomic
    def create_fill(self, equipment_id, gas_type="air",
                    o2_percent_x10=None, helium_percent_x10=None,
                    measured_o2_x10=None, customer_id=None,
                    filled_by_id=None, start_pressure_bar=0,
                    end_pressure_bar=0, price_cents=None, notes=""):
        """Log a fill-station fill. Gates, in core: tank only,
        VIP/hydro current, mix + analyzer reading sane, nitrox /
        trimix only for appropriately certified customers, and the
        tank must be on the premises (not rented out/maintenance).
        """
        equip = self.get_equipment(equipment_id)
        if equip["equip_type"] != "tank":
            raise ValidationError(
                f"{equip['asset_code']} is a "
                f"{equip['equip_type']}, not a tank")
        if equip["status"] in ("rented", "maintenance", "retired",
                               "lost"):
            raise ConflictError(
                f"tank {equip['asset_code']} is {equip['status']} "
                "and cannot be filled")
        self._tank_gate(equip, self.today())
        self._condition_gate(equip)
        self._qc_quarantine_gate(equip)
        require_choice(gas_type, "gas_type", GAS_TYPES)
        if gas_type in ("nitrox", "trimix"):
            if customer_id is None:
                raise ValidationError(
                    f"{gas_type} fills require a certified "
                    "customer_id; enriched gas is never filled "
                    "anonymously")
            if filled_by_id is None:
                raise ValidationError(
                    f"{gas_type} fills require filled_by_id "
                    "(the fill operator)")
        o2, helium, measured = validate_gas_mix(
            gas_type, o2_percent_x10, helium_percent_x10,
            measured_o2_x10)
        if customer_id is not None:
            customer = self.get_customer(customer_id)
            if not customer["active"]:
                raise ConflictError("customer is inactive")
            if gas_type in ("nitrox", "trimix") \
                    and not customer["nitrox_certified"]:
                raise ConflictError(
                    f"{gas_type} fills require a nitrox-certified "
                    "customer")
            if gas_type == "trimix" and not cert_at_least(
                    customer["cert_level"], "advanced_open_water"):
                raise ConflictError(
                    "trimix fills require advanced_open_water "
                    "certification or above")
        if filled_by_id is not None:
            self._require_staff_role(
                filled_by_id,
                TECHNICIAN_ROLES + GUIDE_ROLES + ("manager",),
                "fill operator")
        require_int(start_pressure_bar, "start_pressure_bar",
                    minimum=0, maximum=400)
        require_int(end_pressure_bar, "end_pressure_bar",
                    minimum=0, maximum=400)
        if 0 < end_pressure_bar < 50:
            raise ValidationError(
                "end_pressure_bar must be at least 50 bar for a "
                "real fill (0 means unrecorded)")
        if end_pressure_bar and start_pressure_bar \
                and end_pressure_bar <= start_pressure_bar:
            raise ValidationError(
                "end pressure must exceed start pressure")
        if price_cents is None:
            price_cents = self._setting_int(
                f"fill_price_{gas_type}_cents")
        require_cents(price_cents, "price_cents")
        tax_bps, tax, total = self._taxed_total(price_cents, 0)
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO tank_fills(equipment_id,customer_id,"
                "filled_by_id,gas_type,o2_percent_x10,"
                "helium_percent_x10,measured_o2_x10,mod_m,"
                "start_pressure_bar,end_pressure_bar,price_cents,"
                "tax_bps,tax_cents,total_cents,status,notes,"
                "created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,"
                "'completed',?,?)",
                (equipment_id, customer_id, filled_by_id, gas_type,
                 o2, helium, measured, max_operating_depth_m(o2),
                 start_pressure_bar, end_pressure_bar, price_cents,
                 tax_bps, tax, total,
                 optional_text(notes, "notes"), iso(self.now())))
            fill_id = cur.lastrowid
        return self.get_fill(fill_id)

    def _fill_view(self, fill):
        fill = dict(fill)
        equip = self.store.query_one(
            "SELECT asset_code FROM equipment WHERE id=?",
            (fill["equipment_id"],))
        fill["asset_code"] = equip["asset_code"] if equip else ""
        fill["paid_cents"] = self._paid("fill", fill["id"])
        fill["balance_cents"] = fill["total_cents"] \
            - fill["paid_cents"]
        return fill

    def get_fill(self, fill_id):
        return self._fill_view(
            self._get("tank_fills", fill_id, "tank fill"))

    def list_fills(self, equipment_id=None, gas_type=None,
                   customer_id=None):
        sql = "SELECT * FROM tank_fills WHERE 1=1"
        params = []
        if equipment_id:
            sql += " AND equipment_id=?"
            params.append(equipment_id)
        if gas_type is not None:
            require_choice(gas_type, "gas_type", GAS_TYPES)
            sql += " AND gas_type=?"
            params.append(gas_type)
        if customer_id:
            sql += " AND customer_id=?"
            params.append(customer_id)
        return [self._fill_view(r) for r in
                self.store.query(sql + " ORDER BY created_at, id",
                                 params)]

    @_atomic
    def cancel_fill(self, fill_id):
        """Void a fill's charge. This never erases the tank's
        recorded gas: the fill may physically have happened, so
        the contents stay conservatively gated (certification +
        MOD + explicit planned depth) until a later completed
        fill -- e.g. an air fill -- resets them for certain."""
        fill = self.get_fill(fill_id)
        if fill["status"] == "cancelled":
            raise ConflictError("fill is already cancelled")
        self._block_if_live_invoice("fill", fill_id,
                                    "cancelling the fill")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE tank_fills SET status='cancelled' WHERE id=?",
                (fill_id,))
        return self.get_fill(fill_id)

    # ------------------------------------------------------- courses
    @_atomic
    def create_course(self, code, level, instructor_id, capacity=8,
                      price_cents=0, title=None, starts_on=None,
                      ends_on=None, notes=""):
        code = normalize_code(code, "code")
        require_choice(level, "level", COURSE_LEVELS)
        self._require_staff_role(instructor_id, ("instructor",),
                                 "instructor")
        require_int(capacity, "capacity", minimum=1, maximum=1000)
        require_cents(price_cents, "price_cents")
        starts = parse_date(starts_on, "starts_on") \
            if starts_on is not None else None
        ends = parse_date(ends_on, "ends_on") \
            if ends_on is not None else None
        if starts and ends and ends < starts:
            raise ValidationError("ends_on is before starts_on")
        if self.store.query_one(
                "SELECT id FROM courses WHERE code=?", (code,)):
            raise ConflictError(f"course code {code} exists")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO courses(code,level,title,instructor_id,"
                "capacity,price_cents,starts_on,ends_on,status,"
                "notes,created_at) VALUES(?,?,?,?,?,?,?,?,"
                "'scheduled',?,?)",
                (code, level,
                 optional_text(title, "title", max_len=160)
                 or level.replace("_", " ").title(),
                 instructor_id, capacity, price_cents,
                 starts.isoformat() if starts else None,
                 ends.isoformat() if ends else None,
                 optional_text(notes, "notes"), iso(self.now())))
            course_id = cur.lastrowid
        return self.get_course(course_id)

    def _course_view(self, course):
        course = dict(course)
        course["enrolled_count"] = self.store.query_one(
            "SELECT COUNT(*) AS n FROM enrollments WHERE "
            "course_id=? AND status IN ('enrolled','completed')",
            (course["id"],))["n"]
        course["seats_left"] = course["capacity"] \
            - course["enrolled_count"]
        course["sessions"] = self.store.query(
            "SELECT * FROM course_sessions WHERE course_id=? "
            "ORDER BY starts_at", (course["id"],))
        return course

    def get_course(self, course_id):
        return self._course_view(
            self._get("courses", course_id, "course"))

    def list_courses(self, level=None, status=None):
        sql = "SELECT * FROM courses WHERE 1=1"
        params = []
        if level is not None:
            require_choice(level, "level", COURSE_LEVELS)
            sql += " AND level=?"
            params.append(level)
        if status is not None:
            sql += " AND status=?"
            params.append(status)
        return [self._course_view(r) for r in
                self.store.query(sql + " ORDER BY starts_on, code",
                                 params)]

    @_atomic
    def _require_course_instructor(self, course):
        if course["instructor_id"] is not None:
            self._require_staff_role(
                course["instructor_id"], ("instructor",),
                "instructor")

    def add_session(self, course_id, starts_at, ends_at,
                    kind="classroom", location="", notes=""):
        course = self.get_course(course_id)
        if course["status"] == "cancelled":
            raise ConflictError("course is cancelled")
        self._require_course_instructor(course)
        require_choice(kind, "kind", SESSION_KINDS)
        start = parse_datetime(starts_at, "starts_at")
        end = parse_datetime(ends_at, "ends_at")
        if end <= start:
            raise ValidationError("ends_at must be after starts_at")
        # Instructor double-booking across all their courses.
        clash = self.store.query(
            "SELECT s.id, c.code, s.starts_at, s.ends_at FROM "
            "course_sessions s JOIN courses c ON c.id=s.course_id "
            "WHERE c.instructor_id=? AND c.status!='cancelled'",
            (course["instructor_id"],))
        for other in clash:
            if overlaps(start, end,
                        parse_datetime(other["starts_at"],
                                       "starts_at"),
                        parse_datetime(other["ends_at"], "ends_at")):
                raise ConflictError(
                    f"instructor already teaches {other['code']} "
                    "in that period")
        # ...and cannot guide a boat trip at the same time.
        guided = self.store.query(
            "SELECT title, departs_at, returns_at FROM trips "
            "WHERE guide_id=? AND status='scheduled'",
            (course["instructor_id"],))
        for other in guided:
            if overlaps(start, end,
                        parse_datetime(other["departs_at"],
                                       "departs_at"),
                        parse_datetime(other["returns_at"],
                                       "returns_at")):
                raise ConflictError(
                    f"instructor already guides trip "
                    f"'{other['title']}' in that period")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO course_sessions(course_id,kind,"
                "starts_at,ends_at,location,notes,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (course_id, kind, iso(start), iso(end),
                 optional_text(location, "location", max_len=160),
                 optional_text(notes, "notes"), iso(self.now())))
            session_id = cur.lastrowid
        return self._get("course_sessions", session_id, "session")

    def list_sessions(self, course_id):
        self.get_course(course_id)
        return self.store.query(
            "SELECT * FROM course_sessions WHERE course_id=? "
            "ORDER BY starts_at", (course_id,))

    @_atomic
    def cancel_course(self, course_id):
        course = self.get_course(course_id)
        if course["status"] == "cancelled":
            raise ConflictError("course is already cancelled")
        if course["enrolled_count"]:
            raise ConflictError(
                "course has active enrollments; cancel them first")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE courses SET status='cancelled' WHERE id=?",
                (course_id,))
        return self.get_course(course_id)

    def _enrollment_gates(self, course, customer):
        """Medical, waiver, prerequisite, dives and age gates.

        Medical currency is judged against TODAY (enrollment /
        completion reality), never against a possibly backdated
        or far-future course start: a 2020 course cannot launder
        a years-stale form, and a 2028 course does not reject a
        form that is current now (it is re-checked at
        completion). Age is judged at the later of today and the
        course start, so a student who reaches the minimum age
        by the start date may enroll."""
        if not customer["active"]:
            raise ConflictError("customer is inactive")
        if not customer["waiver_signed"]:
            raise ConflictError(
                "liability waiver must be signed before enrollment")
        today = self.today()
        starts = parse_date(course["starts_on"], "starts_on") \
            if course["starts_on"] else today
        reference = max(today, starts)
        if not customer["medical_form_on"]:
            raise ConflictError(
                "a medical form is required before enrollment")
        medical = parse_date(customer["medical_form_on"],
                             "medical_form_on")
        if medical < today - timedelta(days=365):
            raise ConflictError(
                "medical form is older than 12 months; a current "
                "form is required")
        required_cert, min_dives, min_age = \
            COURSE_PREREQS[course["level"]]
        if not cert_at_least(customer["cert_level"], required_cert):
            raise ConflictError(
                f"{course['level']} requires {required_cert} "
                f"certification (customer holds "
                f"{customer['cert_level']})")
        if customer["logged_dives"] < min_dives:
            raise ConflictError(
                f"{course['level']} requires {min_dives} logged "
                f"dives (customer has {customer['logged_dives']})")
        if not customer["date_of_birth"]:
            raise ConflictError(
                "date of birth is required before enrollment "
                "(minimum-age check)")
        dob = parse_date(customer["date_of_birth"], "date_of_birth")
        age = reference.year - dob.year - (
            (reference.month, reference.day) < (dob.month, dob.day))
        if age < min_age:
            raise ConflictError(
                f"{course['level']} minimum age is {min_age} "
                f"(customer is {age})")

    @_atomic
    def enroll(self, course_id, customer_id, discount_cents=0,
               discount_bps=0, discount_reason="", notes=""):
        course = self.get_course(course_id)
        if course["status"] == "cancelled":
            raise ConflictError("course is cancelled")
        self._require_course_instructor(course)
        customer = self.get_customer(customer_id)
        self._enrollment_gates(course, customer)
        duplicate = self.store.query_one(
            "SELECT id FROM enrollments WHERE course_id=? AND "
            "customer_id=? AND status IN ('enrolled','completed')",
            (course_id, customer_id))
        if duplicate:
            raise ConflictError(
                "customer is already enrolled in this course")
        if course["enrolled_count"] >= course["capacity"]:
            raise ConflictError(
                f"course {course['code']} is full "
                f"({course['capacity']} seats)")
        price = course["price_cents"]
        discount, reason = self._discount(
            price, discount_cents, discount_bps, discount_reason)
        tax_bps, tax, total = self._taxed_total(price, discount)
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO enrollments(course_id,customer_id,"
                "status,price_cents,discount_cents,discount_reason,"
                "tax_bps,tax_cents,total_cents,notes,created_at) "
                "VALUES(?,?,'enrolled',?,?,?,?,?,?,?,?)",
                (course_id, customer_id, price, discount, reason,
                 tax_bps, tax, total,
                 optional_text(notes, "notes"), iso(self.now())))
            enrollment_id = cur.lastrowid
        return self.get_enrollment(enrollment_id)

    def _enrollment_view(self, enrollment):
        enrollment = dict(enrollment)
        enrollment["paid_cents"] = self._paid(
            "enrollment", enrollment["id"])
        enrollment["balance_cents"] = enrollment["total_cents"] \
            - enrollment["paid_cents"]
        course = self.store.query_one(
            "SELECT code, level FROM courses WHERE id=?",
            (enrollment["course_id"],))
        enrollment["course_code"] = course["code"] if course else ""
        enrollment["course_level"] = course["level"] if course \
            else ""
        return enrollment

    def get_enrollment(self, enrollment_id):
        return self._enrollment_view(
            self._get("enrollments", enrollment_id, "enrollment"))

    def list_enrollments(self, course_id=None, customer_id=None,
                         status=None):
        sql = "SELECT * FROM enrollments WHERE 1=1"
        params = []
        if course_id:
            sql += " AND course_id=?"
            params.append(course_id)
        if customer_id:
            sql += " AND customer_id=?"
            params.append(customer_id)
        if status is not None:
            require_choice(status, "status", ENROLLMENT_STATUSES)
            sql += " AND status=?"
            params.append(status)
        return [self._enrollment_view(r) for r in
                self.store.query(sql + " ORDER BY created_at, id",
                                 params)]

    @_atomic
    def cancel_enrollment(self, enrollment_id, dropped=False):
        enrollment = self.get_enrollment(enrollment_id)
        if enrollment["status"] != "enrolled":
            raise ConflictError(
                "only an active enrollment can be cancelled")
        self._block_if_live_invoice(
            "enrollment", enrollment_id, "cancelling the enrollment")
        status = "dropped" if require_bool(dropped, "dropped") \
            else "cancelled"
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE enrollments SET status=?, cancelled_at=? "
                "WHERE id=?",
                (status, iso(self.now()), enrollment_id))
        return self.get_enrollment(enrollment_id)

    @_atomic
    def complete_enrollment(self, enrollment_id):
        """Issue certification: gates re-checked, balance must be
        paid, certificate number is sequential and never reused,
        and the customer's certification record is upgraded (never
        downgraded)."""
        enrollment = self.get_enrollment(enrollment_id)
        if enrollment["status"] != "enrolled":
            raise ConflictError("enrollment is not active")
        if enrollment["balance_cents"] > 0:
            raise ConflictError(
                "certification is issued once the course balance "
                f"is paid ({enrollment['balance_cents']} cents due)")
        course = self.get_course(enrollment["course_id"])
        customer = self.get_customer(enrollment["customer_id"])
        self._enrollment_gates(course, customer)
        with self.store.transaction() as conn:
            number = self.store.next_counter(conn, "certification")
            cert_number = f"CERT-{number:06d}"
            conn.execute(
                "UPDATE enrollments SET status='completed',"
                "certification_number=?, completed_at=? WHERE id=?",
                (cert_number, iso(self.now()), enrollment_id))
            grants = COURSE_GRANTS[course["level"]]
            updates = {}
            if grants and CERT_RANK[grants] > CERT_RANK[
                    customer["cert_level"]]:
                updates["cert_level"] = grants
                updates["cert_number"] = cert_number
                updates["cert_agency"] = \
                    self.store.get_setting("shop_name")
            if course["level"] == "nitrox":
                updates["nitrox_certified"] = 1
                if not customer["cert_number"]:
                    updates["cert_number"] = cert_number
            if updates:
                assignments = ", ".join(f"{k}=?" for k in updates)
                conn.execute(
                    f"UPDATE customers SET {assignments} WHERE id=?",
                    (*updates.values(), customer["id"]))
        return self.get_enrollment(enrollment_id)

    # --------------------------------------------------------- trips
    @_atomic
    def create_trip(self, title, guide_id, departs_at, returns_at,
                    capacity=12, price_per_seat_cents=0,
                    max_depth_m=18, min_cert_level="open_water",
                    site_name="", notes=""):
        self._require_staff_role(guide_id, GUIDE_ROLES, "guide")
        departs = parse_datetime(departs_at, "departs_at")
        returns = parse_datetime(returns_at, "returns_at")
        if returns <= departs:
            raise ValidationError(
                "returns_at must be after departs_at")
        require_int(capacity, "capacity", minimum=1, maximum=1000)
        require_cents(price_per_seat_cents, "price_per_seat_cents")
        require_int(max_depth_m, "max_depth_m", minimum=1,
                    maximum=200)
        require_choice(min_cert_level, "min_cert_level", CERT_LEVELS)
        if max_depth_m > depth_limit_m(min_cert_level) \
                and min_cert_level != "none":
            raise ValidationError(
                f"trip depth {max_depth_m}m exceeds the "
                f"{min_cert_level} limit of "
                f"{depth_limit_m(min_cert_level)}m; raise "
                "min_cert_level or lower max_depth_m")
        clash = self.store.query(
            "SELECT title, departs_at, returns_at FROM trips "
            "WHERE guide_id=? AND status='scheduled'", (guide_id,))
        for other in clash:
            if overlaps(departs, returns,
                        parse_datetime(other["departs_at"],
                                       "departs_at"),
                        parse_datetime(other["returns_at"],
                                       "returns_at")):
                raise ConflictError(
                    f"guide already leads '{other['title']}' in "
                    "that period")
        # ...and cannot teach a course session at the same time.
        sessions = self.store.query(
            "SELECT c.code, s.starts_at, s.ends_at FROM "
            "course_sessions s JOIN courses c ON c.id=s.course_id "
            "WHERE c.instructor_id=? AND c.status!='cancelled'",
            (guide_id,))
        for other in sessions:
            if overlaps(departs, returns,
                        parse_datetime(other["starts_at"],
                                       "starts_at"),
                        parse_datetime(other["ends_at"], "ends_at")):
                raise ConflictError(
                    f"guide already teaches {other['code']} in "
                    "that period")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO trips(title,guide_id,departs_at,"
                "returns_at,capacity,price_per_seat_cents,"
                "max_depth_m,min_cert_level,site_name,status,notes,"
                "created_at) VALUES(?,?,?,?,?,?,?,?,?,'scheduled',"
                "?,?)",
                (require_text(title, "title", max_len=160), guide_id,
                 iso(departs), iso(returns), capacity,
                 price_per_seat_cents, max_depth_m, min_cert_level,
                 optional_text(site_name, "site_name", max_len=160),
                 optional_text(notes, "notes"), iso(self.now())))
            trip_id = cur.lastrowid
        return self.get_trip(trip_id)

    def _trip_view(self, trip):
        trip = dict(trip)
        row = self.store.query_one(
            "SELECT COALESCE(SUM(seats),0) AS seats FROM "
            "trip_bookings WHERE trip_id=? AND status IN "
            "('booked','checked_in')", (trip["id"],))
        trip["booked_seats"] = row["seats"]
        trip["seats_left"] = trip["capacity"] - row["seats"]
        return trip

    def get_trip(self, trip_id):
        return self._trip_view(self._get("trips", trip_id, "trip"))

    def list_trips(self, status=None):
        sql = "SELECT * FROM trips WHERE 1=1"
        params = []
        if status is not None:
            require_choice(status, "status", TRIP_STATUSES)
            sql += " AND status=?"
            params.append(status)
        return [self._trip_view(r) for r in
                self.store.query(sql + " ORDER BY departs_at",
                                 params)]

    def _trip_diver_gate(self, trip, customer):
        """Waiver / certification / depth gate for ONE diver."""
        if not customer["active"]:
            raise ConflictError(
                f"customer {customer['name']} is inactive")
        if not customer["waiver_signed"]:
            raise ConflictError(
                f"liability waiver must be signed before booking "
                f"({customer['name']})")
        if not cert_at_least(customer["cert_level"],
                             trip["min_cert_level"]):
            raise ConflictError(
                f"trip requires {trip['min_cert_level']} "
                f"certification ({customer['name']} holds "
                f"{customer['cert_level']})")
        limit = depth_limit_m(customer["cert_level"])
        if trip["max_depth_m"] > limit:
            raise ConflictError(
                f"trip depth {trip['max_depth_m']}m exceeds "
                f"{customer['name']}'s {customer['cert_level']} "
                f"limit of {limit}m")

    @_atomic
    def book_trip(self, trip_id, customer_id, seats=1,
                  passenger_customer_ids=None,
                  discount_cents=0, discount_bps=0,
                  discount_reason="", notes=""):
        """Book seats for named divers only: every seat beyond
        the booker needs a passenger_customer_id, and every
        diver passes the waiver/certification/depth gate."""
        trip = self.get_trip(trip_id)
        if trip["status"] != "scheduled":
            raise ConflictError(f"trip is {trip['status']}")
        if parse_datetime(trip["departs_at"], "departs_at") \
                < self.now():
            raise ConflictError("trip has already departed")
        require_int(seats, "seats", minimum=1, maximum=1000)
        passengers = list(passenger_customer_ids or [])
        for pid in passengers:
            require_int(pid, "passenger_customer_id", minimum=1)
        if len(passengers) != seats - 1:
            raise ValidationError(
                f"{seats} seat(s) need {seats - 1} named "
                "passenger_customer_ids (one diver per seat); "
                f"got {len(passengers)}")
        diver_ids = [customer_id, *passengers]
        if len(set(diver_ids)) != len(diver_ids):
            raise ValidationError(
                "each seat must be a different diver")
        divers = [self.get_customer(cid) for cid in diver_ids]
        for diver in divers:
            self._trip_diver_gate(trip, diver)
        already = set()
        for row in self.store.query(
                "SELECT customer_id FROM trip_bookings WHERE "
                "trip_id=? AND status IN ('booked','checked_in')",
                (trip_id,)):
            already.add(row["customer_id"])
        for row in self.store.query(
                "SELECT p.customer_id FROM trip_passengers p JOIN "
                "trip_bookings b ON b.id=p.booking_id WHERE "
                "b.trip_id=? AND b.status IN "
                "('booked','checked_in')", (trip_id,)):
            already.add(row["customer_id"])
        for diver in divers:
            if diver["id"] in already:
                raise ConflictError(
                    f"{diver['name']} is already booked on this "
                    "trip")
        if seats > trip["seats_left"]:
            raise ConflictError(
                f"only {trip['seats_left']} seats left on this "
                "trip; overbooking is not allowed")
        subtotal = seats * trip["price_per_seat_cents"]
        discount, reason = self._discount(
            subtotal, discount_cents, discount_bps, discount_reason)
        tax_bps, tax, total = self._taxed_total(subtotal, discount)
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO trip_bookings(trip_id,customer_id,"
                "seats,status,subtotal_cents,discount_cents,"
                "discount_reason,tax_bps,tax_cents,total_cents,"
                "notes,created_at) VALUES(?,?,?,'booked',?,?,?,?,"
                "?,?,?,?)",
                (trip_id, customer_id, seats, subtotal, discount,
                 reason, tax_bps, tax, total,
                 optional_text(notes, "notes"), iso(self.now())))
            booking_id = cur.lastrowid
            for pid in passengers:
                conn.execute(
                    "INSERT INTO trip_passengers(booking_id,"
                    "customer_id) VALUES(?,?)", (booking_id, pid))
        return self.get_booking(booking_id)

    def _booking_view(self, booking):
        booking = dict(booking)
        booking["paid_cents"] = self._paid("trip_booking",
                                           booking["id"])
        booking["balance_cents"] = booking["total_cents"] \
            - booking["paid_cents"]
        passengers = self.store.query(
            "SELECT p.customer_id, c.name AS customer_name, "
            "c.phone, c.cert_level, c.cert_number, "
            "c.nitrox_certified, c.logged_dives FROM "
            "trip_passengers p JOIN customers c "
            "ON c.id=p.customer_id WHERE p.booking_id=? "
            "ORDER BY p.id", (booking["id"],))
        for passenger in passengers:
            passenger["depth_limit_m"] = depth_limit_m(
                passenger["cert_level"])
        booking["passengers"] = passengers
        booking["passenger_customer_ids"] = [
            p["customer_id"] for p in passengers]
        return booking

    def get_booking(self, booking_id):
        return self._booking_view(
            self._get("trip_bookings", booking_id, "trip booking"))

    def list_bookings(self, trip_id=None, customer_id=None,
                      status=None):
        sql = "SELECT * FROM trip_bookings WHERE 1=1"
        params = []
        if trip_id:
            sql += " AND trip_id=?"
            params.append(trip_id)
        if customer_id:
            sql += " AND customer_id=?"
            params.append(customer_id)
        if status is not None:
            require_choice(status, "status", BOOKING_STATUSES)
            sql += " AND status=?"
            params.append(status)
        return [self._booking_view(r) for r in
                self.store.query(sql + " ORDER BY created_at, id",
                                 params)]

    def trip_manifest(self, trip_id):
        trip = self.get_trip(trip_id)
        rows = self.store.query(
            "SELECT b.*, c.name AS customer_name, c.phone, "
            "c.cert_level, c.cert_number, c.nitrox_certified, "
            "c.logged_dives FROM trip_bookings b JOIN customers c "
            "ON c.id=b.customer_id WHERE b.trip_id=? AND b.status "
            "IN ('booked','checked_in') ORDER BY c.name",
            (trip_id,))
        manifest = []
        for row in rows:
            entry = self._booking_view(row)
            entry["depth_limit_m"] = depth_limit_m(row["cert_level"])
            manifest.append(entry)
        return {"trip": trip, "manifest": manifest,
                "total_seats": sum(m["seats"] for m in manifest)}

    @_atomic
    def cancel_booking(self, booking_id):
        booking = self.get_booking(booking_id)
        if booking["status"] not in ("booked",):
            raise ConflictError(
                "only a booked seat can be cancelled")
        self._block_if_live_invoice(
            "trip_booking", booking_id, "cancelling the booking")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE trip_bookings SET status='cancelled',"
                "cancelled_at=? WHERE id=?",
                (iso(self.now()), booking_id))
        return self.get_booking(booking_id)

    @_atomic
    def check_in_booking(self, booking_id):
        booking = self.get_booking(booking_id)
        if booking["status"] != "booked":
            raise ConflictError("booking is not awaiting check-in")
        trip = self.get_trip(booking["trip_id"])
        if trip["status"] != "scheduled":
            raise ConflictError(f"trip is {trip['status']}")
        if trip["guide_id"] is not None:
            self._require_staff_role(trip["guide_id"], GUIDE_ROLES,
                                     "guide")
        # Re-check every diver at the dock: certification, waiver
        # or active status may have changed since booking.
        diver_ids = [booking["customer_id"],
                     *booking["passenger_customer_ids"]]
        for cid in diver_ids:
            self._trip_diver_gate(trip, self.get_customer(cid))
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE trip_bookings SET status='checked_in' "
                "WHERE id=?", (booking_id,))
        return self.get_booking(booking_id)

    @_atomic
    def cancel_trip(self, trip_id, weather=False, reason=""):
        """Cancel a trip (weather or otherwise): every live booking
        is cancelled with it, so payments become refundable and no
        seat stays sold on a boat that is not going out."""
        trip = self.get_trip(trip_id)
        if trip["status"] != "scheduled":
            raise ConflictError(f"trip is already {trip['status']}")
        weather = require_bool(weather, "weather")
        status = "cancelled_weather" if weather else "cancelled"
        live = self.list_bookings(trip_id=trip_id)
        for booking in live:
            if booking["status"] in ("booked", "checked_in"):
                self._block_if_live_invoice(
                    "trip_booking", booking["id"],
                    "cancelling the trip")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE trips SET status=?, weather_notes=? "
                "WHERE id=?",
                (status, optional_text(reason, "reason"), trip_id))
            conn.execute(
                "UPDATE trip_bookings SET status='cancelled',"
                "cancelled_at=? WHERE trip_id=? AND status IN "
                "('booked','checked_in')",
                (iso(self.now()), trip_id))
        return self.get_trip(trip_id)

    @_atomic
    def complete_trip(self, trip_id):
        trip = self.get_trip(trip_id)
        if trip["status"] != "scheduled":
            raise ConflictError(f"trip is {trip['status']}")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE trip_bookings SET status='no_show' WHERE "
                "trip_id=? AND status='booked'", (trip_id,))
            conn.execute(
                "UPDATE trips SET status='completed' WHERE id=?",
                (trip_id,))
        return self.get_trip(trip_id)

    # ------------------------------------------- payments & refunds
    def _billable(self, ref_type, ref_id):
        """Unified view of anything money can be taken against."""
        require_choice(ref_type, "ref_type", REF_TYPES)
        table, label = _REF_TABLES[ref_type]
        row = self._get(table, ref_id, label)
        if ref_type == "rental":
            record = self._rental_view(row)
            lines = [(f"{i['asset_code']} {i['equip_type']} "
                      f"({i['rate_plan']} x{i['units']})",
                      i["line_total_cents"])
                     for i in record["items"]]
            if record["late_fee_cents"]:
                lines.append(("Late fee", record["late_fee_cents"]))
            if record["damage_cents"]:
                lines.append(("Damage / lost charge",
                              record["damage_cents"]))
            subtotal = record["subtotal_cents"] \
                + record["late_fee_cents"] + record["damage_cents"]
            return {"record": record, "status": record["status"],
                    "customer_id": record["customer_id"],
                    "subtotal_cents": subtotal,
                    "discount_cents": record["discount_cents"],
                    "tax_bps": record["tax_bps"],
                    "tax_cents": record["tax_cents"],
                    "total_cents": record["total_cents"],
                    "paid_cents": record["paid_cents"],
                    "deposit_net_cents":
                        record["deposit_collected_cents"],
                    "deposit_required_cents":
                        record["deposit_required_cents"],
                    "returns_cents": 0, "lines": lines}
        if ref_type == "job":
            record = self._job_view(row)
            lines = [(f"{s['description']} x{s['quantity']}",
                      s["line_total_cents"])
                     for s in record["services"]]
            lines += [(f"Part: {p['description']} x{p['quantity']}",
                       p["line_total_cents"])
                      for p in record["parts"]
                      if p["quantity"] > p["returned_quantity"]]
            # Cancelled jobs restock parts; their frozen part lines
            # still describe what was fitted before cancellation.
            if record["status"] == "cancelled":
                lines = [(f"{s['description']} x{s['quantity']}",
                          s["line_total_cents"])
                         for s in record["services"]] + [
                    (f"Part: {p['description']} x{p['quantity']}",
                     p["line_total_cents"]) for p in record["parts"]]
            if record["rush_fee_cents"]:
                lines.append(("Rush fee", record["rush_fee_cents"]))
            return {"record": record, "status": record["status"],
                    "customer_id": record["customer_id"],
                    "subtotal_cents": record["services_cents"]
                    + record["parts_cents"]
                    + record["rush_fee_cents"],
                    "discount_cents": record["discount_cents"],
                    "tax_bps": record["tax_bps"],
                    "tax_cents": record["tax_cents"],
                    "total_cents": record["total_cents"],
                    "paid_cents": record["paid_cents"],
                    "deposit_net_cents": 0,
                    "deposit_required_cents": 0,
                    "returns_cents": 0, "lines": lines}
        if ref_type == "sale":
            record = self._sale_view(row)
            lines = [(f"{i['description']} x{i['quantity']}",
                      i["line_total_cents"])
                     for i in record["items"]]
            return {"record": record, "status": record["status"],
                    "customer_id": record["customer_id"],
                    "subtotal_cents": record["subtotal_cents"],
                    "discount_cents": record["discount_cents"],
                    "tax_bps": record["tax_bps"],
                    "tax_cents": record["tax_cents"],
                    "total_cents": record["total_cents"]
                    - record["returned_value_cents"],
                    "paid_cents": record["paid_cents"],
                    "deposit_net_cents": 0,
                    "deposit_required_cents": 0,
                    "returns_cents": record["returned_value_cents"],
                    "lines": lines}
        if ref_type == "enrollment":
            record = self._enrollment_view(row)
            lines = [(f"Course {record['course_code']} "
                      f"({record['course_level']})",
                      record["price_cents"])]
            return {"record": record, "status": record["status"],
                    "customer_id": record["customer_id"],
                    "subtotal_cents": record["price_cents"],
                    "discount_cents": record["discount_cents"],
                    "tax_bps": record["tax_bps"],
                    "tax_cents": record["tax_cents"],
                    "total_cents": record["total_cents"],
                    "paid_cents": record["paid_cents"],
                    "deposit_net_cents": 0,
                    "deposit_required_cents": 0,
                    "returns_cents": 0, "lines": lines}
        if ref_type == "trip_booking":
            record = self._booking_view(row)
            trip = self.get_trip(record["trip_id"])
            lines = [(f"{trip['title']} x{record['seats']} seat(s)",
                      record["subtotal_cents"])]
            return {"record": record, "status": record["status"],
                    "customer_id": record["customer_id"],
                    "subtotal_cents": record["subtotal_cents"],
                    "discount_cents": record["discount_cents"],
                    "tax_bps": record["tax_bps"],
                    "tax_cents": record["tax_cents"],
                    "total_cents": record["total_cents"],
                    "paid_cents": record["paid_cents"],
                    "deposit_net_cents": 0,
                    "deposit_required_cents": 0,
                    "returns_cents": 0, "lines": lines}
        record = self._fill_view(row)
        lines = [(f"{record['gas_type']} fill "
                  f"{record['asset_code']} "
                  f"(O2 {record['o2_percent_x10'] / 10:.1f}%)",
                  record["price_cents"])]
        return {"record": record, "status": record["status"],
                "customer_id": record["customer_id"],
                "subtotal_cents": record["price_cents"],
                "discount_cents": 0,
                "tax_bps": record["tax_bps"],
                "tax_cents": record["tax_cents"],
                "total_cents": record["total_cents"],
                "paid_cents": record["paid_cents"],
                "deposit_net_cents": 0,
                "deposit_required_cents": 0,
                "returns_cents": 0, "lines": lines}

    def _check_payable(self, ref_type, billable, kind):
        status = billable["status"]
        if kind == "deposit":
            if ref_type != "rental":
                raise ValidationError(
                    "deposits only apply to rentals")
            if status not in ("reserved", "checked_out"):
                raise ConflictError(
                    "a deposit can only be collected on a reserved "
                    "or checked-out rental")
            return
        if status in _CANCELLED_STATUSES:
            raise ConflictError(f"{ref_type} is {status}")
        if ref_type == "sale" and status == "returned":
            raise ConflictError("sale is fully returned")

    @_atomic
    def record_payment(self, ref_type, ref_id, amount_cents,
                       method="cash", kind="charge", notes=""):
        require_choice(method, "method", PAYMENT_METHODS)
        require_choice(kind, "kind", PAYMENT_KINDS)
        require_cents(amount_cents, "amount_cents", minimum=1)
        if method == "gift_card":
            raise ValidationError(
                "use redeem_gift_card for gift-card payments")
        billable = self._billable(ref_type, ref_id)
        self._check_payable(ref_type, billable, kind)
        if kind == "charge":
            balance = billable["total_cents"] \
                - billable["paid_cents"]
            if amount_cents > balance:
                raise ConflictError(
                    f"overpayment: balance is {balance} cents")
        else:
            due = billable["deposit_required_cents"] \
                - billable["deposit_net_cents"]
            if amount_cents > due:
                raise ConflictError(
                    f"deposit overpayment: only {due} cents due")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO payments(ref_type,ref_id,kind,method,"
                "amount_cents,notes,created_at) VALUES(?,?,?,?,?,?,?)",
                (ref_type, ref_id, kind, method, amount_cents,
                 optional_text(notes, "notes"), iso(self.now())))
            pid = cur.lastrowid
        return self._get("payments", pid, "payment")

    def _tender_held(self, ref_type, ref_id, kind, method):
        row = self.store.query_one(
            "SELECT COALESCE(SUM(amount_cents),0) AS total FROM "
            "payments WHERE ref_type=? AND ref_id=? AND kind=? "
            "AND method=?", (ref_type, ref_id, kind, method))
        return row["total"]

    def _dead_gift_share(self, ref_type, ref_id, kind):
        """Net gift-card money whose card is voided/expired: it
        cannot go back to the card, so it falls through to cash."""
        rows = self.store.query(
            "SELECT p.gift_card_code, SUM(p.amount_cents) AS net "
            "FROM payments p JOIN gift_cards g "
            "ON g.code=p.gift_card_code WHERE p.ref_type=? AND "
            "p.ref_id=? AND p.kind=? AND p.method='gift_card' AND "
            "(g.voided=1 OR (g.expires_on IS NOT NULL AND "
            "g.expires_on<?)) GROUP BY p.gift_card_code",
            (ref_type, ref_id, kind, self.today().isoformat()))
        return sum(max(0, row["net"]) for row in rows)

    @_atomic
    def refund_payment(self, ref_type, ref_id, amount_cents,
                       method="cash", kind="charge", notes=""):
        """Refund by the original tender only, capped at the net
        collected by that method (dead gift-card share -> cash)."""
        require_choice(method, "method", PAYMENT_METHODS)
        require_choice(kind, "kind", PAYMENT_KINDS)
        require_cents(amount_cents, "amount_cents", minimum=1)
        if method == "gift_card":
            raise ValidationError(
                "gift-card payments are refunded back to the card "
                "via refund_to_gift_card")
        if optional_text(notes, "notes") == "sale return refund":
            raise ValidationError(
                "payment note 'sale return refund' is reserved")
        billable = self._billable(ref_type, ref_id)
        if ref_type == "enrollment" \
                and billable["status"] == "completed":
            raise ConflictError(
                "certification has been issued for this "
                "enrollment; its payment cannot be refunded")
        held = self._tender_held(ref_type, ref_id, kind, method)
        if kind == "deposit":
            if ref_type != "rental":
                raise ValidationError(
                    "deposits only apply to rentals")
            if billable["status"] not in ("reserved", "cancelled"):
                raise ConflictError(
                    "a deposit can be refunded directly only "
                    "before checkout or after cancellation; after "
                    "return use release_deposit")
            if method == "cash":
                held += self._dead_gift_share(ref_type, ref_id,
                                              kind)
            held = min(held, billable["deposit_net_cents"])
        else:
            if method == "cash":
                held += self._dead_gift_share(ref_type, ref_id,
                                              kind)
            held = min(held, billable["paid_cents"])
        if amount_cents > held:
            raise ConflictError(
                f"cannot refund {amount_cents}; only {held} cents "
                f"held by {method}")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO payments(ref_type,ref_id,kind,method,"
                "amount_cents,notes,created_at) VALUES(?,?,?,?,?,?,?)",
                (ref_type, ref_id, kind, method, -amount_cents,
                 optional_text(notes, "notes") or "refund",
                 iso(self.now())))
            pid = cur.lastrowid
        return self._get("payments", pid, "payment")

    def list_payments(self, ref_type=None, ref_id=None):
        sql = "SELECT * FROM payments WHERE 1=1"
        params = []
        if ref_type is not None:
            require_choice(ref_type, "ref_type", REF_TYPES)
            sql += " AND ref_type=?"
            params.append(ref_type)
        if ref_id:
            sql += " AND ref_id=?"
            params.append(ref_id)
        return self.store.query(sql + " ORDER BY id", params)

    # ---------------------------------------------------- gift cards
    def _gift_card_dead(self, card):
        if card["voided"]:
            return True
        return bool(card["expires_on"]
                    and parse_date(card["expires_on"], "expires_on")
                    < self.today())

    @_atomic
    def issue_gift_card(self, amount_cents, code=None,
                        expires_on=None):
        require_cents(amount_cents, "amount_cents", minimum=1)
        issued = self.today()
        if expires_on is not None:
            expires = parse_date(expires_on, "expires_on")
            if expires < issued:
                raise ValidationError(
                    "expires_on cannot be before today")
        else:
            days = self._setting_int("gift_card_expiry_days")
            expires = issued + timedelta(days=days) if days else None
        with self.store.transaction() as conn:
            if code is None:
                number = self.store.next_counter(conn, "gift_card")
                code = f"GIFT-{number:06d}"
            else:
                code = normalize_code(code, "code")
                if self.store.query_one(
                        "SELECT id FROM gift_cards WHERE code=?",
                        (code,)):
                    raise ConflictError(f"gift card {code} exists")
            cur = conn.execute(
                "INSERT INTO gift_cards(code,initial_cents,"
                "balance_cents,issued_on,expires_on,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (code, amount_cents, amount_cents,
                 issued.isoformat(),
                 expires.isoformat() if expires else None,
                 iso(self.now())))
            card_id = cur.lastrowid
            conn.execute(
                "INSERT INTO gift_ledger(gift_card_id,delta_cents,"
                "balance_after,reason,created_at) VALUES(?,?,?,"
                "'issue',?)",
                (card_id, amount_cents, amount_cents,
                 iso(self.now())))
        return self.get_gift_card(code)

    def get_gift_card(self, code):
        code = normalize_code(code, "code")
        row = self.store.query_one(
            "SELECT * FROM gift_cards WHERE code=?", (code,))
        if row is None:
            raise NotFoundError(f"gift card {code} not found")
        card = dict(row)
        card["expired"] = bool(
            card["expires_on"]
            and parse_date(card["expires_on"], "expires_on")
            < self.today())
        card["ledger"] = self.store.query(
            "SELECT * FROM gift_ledger WHERE gift_card_id=? "
            "ORDER BY id", (card["id"],))
        return card

    def list_gift_cards(self):
        return [self.get_gift_card(r["code"]) for r in
                self.store.query(
                    "SELECT code FROM gift_cards ORDER BY code")]

    @_atomic
    def void_gift_card(self, code, reason):
        card = self.get_gift_card(code)
        reason = require_text(reason, "reason", max_len=200)
        if card["voided"]:
            raise ConflictError("gift card is already voided")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE gift_cards SET voided=1, void_reason=? "
                "WHERE id=?", (reason, card["id"]))
            conn.execute(
                "INSERT INTO gift_ledger(gift_card_id,delta_cents,"
                "balance_after,reason,created_at) VALUES(?,0,?,"
                "'void',?)",
                (card["id"], card["balance_cents"], iso(self.now())))
        return self.get_gift_card(code)

    def _gift_credit(self, conn, code, amount, reason, ref_type,
                     ref_id, allow_expired_fallback=False):
        row = conn.execute(
            "SELECT * FROM gift_cards WHERE code=?",
            (code,)).fetchone()
        if row is None:
            raise NotFoundError(f"gift card {code} not found")
        card = dict(row)
        if self._gift_card_dead(card) and not allow_expired_fallback:
            raise ConflictError(
                "cannot credit a voided/expired gift card")
        balance = card["balance_cents"] + amount
        conn.execute(
            "UPDATE gift_cards SET balance_cents=? WHERE id=?",
            (balance, card["id"]))
        conn.execute(
            "INSERT INTO gift_ledger(gift_card_id,delta_cents,"
            "balance_after,reason,ref_type,ref_id,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (card["id"], amount, balance, reason, ref_type, ref_id,
             iso(self.now())))
        return balance

    @_atomic
    def redeem_gift_card(self, code, ref_type, ref_id, amount_cents,
                         kind="charge"):
        require_choice(kind, "kind", PAYMENT_KINDS)
        require_cents(amount_cents, "amount_cents", minimum=1)
        card = self.get_gift_card(code)
        if card["voided"]:
            raise ConflictError("gift card is voided")
        if card["expired"]:
            raise ConflictError("gift card is expired")
        if amount_cents > card["balance_cents"]:
            raise ConflictError(
                f"gift card balance is {card['balance_cents']} "
                "cents")
        billable = self._billable(ref_type, ref_id)
        self._check_payable(ref_type, billable, kind)
        if kind == "charge":
            balance = billable["total_cents"] \
                - billable["paid_cents"]
            if amount_cents > balance:
                raise ConflictError(
                    f"overpayment: balance is {balance} cents")
        else:
            due = billable["deposit_required_cents"] \
                - billable["deposit_net_cents"]
            if amount_cents > due:
                raise ConflictError(
                    f"deposit overpayment: only {due} cents due")
        with self.store.transaction() as conn:
            new_balance = card["balance_cents"] - amount_cents
            conn.execute(
                "UPDATE gift_cards SET balance_cents=? WHERE id=?",
                (new_balance, card["id"]))
            conn.execute(
                "INSERT INTO gift_ledger(gift_card_id,delta_cents,"
                "balance_after,reason,ref_type,ref_id,created_at) "
                "VALUES(?,?,?,'redeem',?,?,?)",
                (card["id"], -amount_cents, new_balance, ref_type,
                 ref_id, iso(self.now())))
            cur = conn.execute(
                "INSERT INTO payments(ref_type,ref_id,kind,method,"
                "amount_cents,gift_card_code,notes,created_at) "
                "VALUES(?,?,?,'gift_card',?,?,?,?)",
                (ref_type, ref_id, kind, amount_cents, card["code"],
                 "gift card redemption", iso(self.now())))
            pid = cur.lastrowid
        return self._get("payments", pid, "payment")

    @_atomic
    def refund_to_gift_card(self, code, ref_type, ref_id,
                            amount_cents, kind="charge"):
        require_choice(kind, "kind", PAYMENT_KINDS)
        require_cents(amount_cents, "amount_cents", minimum=1)
        card = self.get_gift_card(code)
        if self._gift_card_dead(card):
            raise ConflictError(
                "cannot refund onto a voided/expired gift card; "
                "that share falls through to a cash refund")
        billable = self._billable(ref_type, ref_id)
        if ref_type == "enrollment" \
                and billable["status"] == "completed":
            raise ConflictError(
                "certification has been issued for this "
                "enrollment; its payment cannot be refunded")
        row = self.store.query_one(
            "SELECT COALESCE(SUM(amount_cents),0) AS net FROM "
            "payments WHERE ref_type=? AND ref_id=? AND kind=? "
            "AND method='gift_card' AND gift_card_code=?",
            (ref_type, ref_id, kind, card["code"]))
        held = row["net"]
        if kind == "deposit":
            if billable["status"] not in ("reserved", "cancelled"):
                raise ConflictError(
                    "a deposit can be refunded directly only "
                    "before checkout or after cancellation; after "
                    "return use release_deposit")
            held = min(held, billable["deposit_net_cents"])
        else:
            held = min(held, billable["paid_cents"])
        if amount_cents > held:
            raise ConflictError(
                f"cannot refund {amount_cents} to this card; only "
                f"{held} cents held from it")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO payments(ref_type,ref_id,kind,method,"
                "amount_cents,gift_card_code,notes,created_at) "
                "VALUES(?,?,?,'gift_card',?,?,?,?)",
                (ref_type, ref_id, kind, -amount_cents,
                 card["code"], "refund to gift card",
                 iso(self.now())))
            pid = cur.lastrowid
            self._gift_credit(conn, card["code"], amount_cents,
                              "refund", ref_type, ref_id)
        return self._get("payments", pid, "payment")

    # ------------------------------------------------------ invoices
    @_atomic
    def create_invoice(self, ref_type, ref_id):
        """Sequential VAT invoice with a frozen line/header
        snapshot. The counter increments inside the transaction,
        so a failed creation leaves no gap."""
        billable = self._billable(ref_type, ref_id)
        if billable["status"] in _CANCELLED_STATUSES:
            raise ConflictError(
                f"cannot invoice a {billable['status']} {ref_type}")
        if ref_type == "sale" and billable["status"] == "returned":
            raise ConflictError(
                "cannot invoice a fully returned sale")
        live = self._live_invoice(ref_type, ref_id)
        if live:
            raise ConflictError(
                f"{ref_type} already has live invoice "
                f"{live['number']}; void it first")
        customer_name = ""
        if billable["customer_id"]:
            customer = self.store.query_one(
                "SELECT name FROM customers WHERE id=?",
                (billable["customer_id"],))
            customer_name = customer["name"] if customer else ""
        snapshot = {
            "shop_name": self.store.get_setting("shop_name"),
            "currency_symbol":
                self.store.get_setting("currency_symbol"),
            "currency": self.store.get_setting("currency"),
            "customer_name": customer_name,
            "lines": [{"description": desc, "amount_cents": amount}
                      for desc, amount in billable["lines"]],
            "returns_cents": billable["returns_cents"],
        }
        with self.store.transaction() as conn:
            number = self.store.next_counter(conn, "invoice")
            cur = conn.execute(
                "INSERT INTO invoices(number,ref_type,ref_id,"
                "customer_id,subtotal_cents,discount_cents,tax_bps,"
                "tax_cents,total_cents,status,issued_at,lines_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,'issued',?,?)",
                (f"INV-{number:06d}", ref_type, ref_id,
                 billable["customer_id"], billable["subtotal_cents"],
                 billable["discount_cents"], billable["tax_bps"],
                 billable["tax_cents"], billable["total_cents"],
                 iso(self.now()),
                 json.dumps(snapshot, sort_keys=True)))
            invoice_id = cur.lastrowid
        return self.get_invoice(invoice_id)

    def get_invoice(self, invoice_id):
        invoice = dict(self._get("invoices", invoice_id, "invoice"))
        invoice["snapshot"] = json.loads(invoice["lines_json"])
        return invoice

    def find_invoice(self, number):
        text = require_text(number, "number", max_len=40).upper()
        row = self.store.query_one(
            "SELECT id FROM invoices WHERE number=?", (text,))
        if row is None:
            raise NotFoundError(f"invoice {text} not found")
        return self.get_invoice(row["id"])

    def list_invoices(self, status=None):
        sql = "SELECT id FROM invoices WHERE 1=1"
        params = []
        if status is not None:
            require_choice(status, "status", ("issued", "void"))
            sql += " AND status=?"
            params.append(status)
        return [self.get_invoice(r["id"]) for r in
                self.store.query(sql + " ORDER BY number", params)]

    @_atomic
    def void_invoice(self, invoice_id, reason):
        invoice = self.get_invoice(invoice_id)
        reason = require_text(reason, "reason", max_len=200)
        if invoice["status"] == "void":
            raise ConflictError("invoice is already void")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE invoices SET status='void', void_reason=?,"
                "voided_at=? WHERE id=?",
                (reason, iso(self.now()), invoice_id))
        return self.get_invoice(invoice_id)

    def invoice_text(self, invoice_id):
        invoice = self.get_invoice(invoice_id)
        snap = invoice["snapshot"]

        def clean(text):
            return "".join(ch if ord(ch) >= 32 else " "
                           for ch in str(text))

        symbol = snap.get("currency_symbol", "$")
        lines = [
            clean(snap.get("shop_name", "DiveDesk Pro Shop")),
            f"Invoice {invoice['number']}"
            + (" (VOID)" if invoice["status"] == "void" else ""),
            f"Issued: {invoice['issued_at'][:10]}",
        ]
        if snap.get("customer_name"):
            lines.append(f"Customer: {clean(snap['customer_name'])}")
        lines.append("-" * 48)
        for line in snap.get("lines", []):
            lines.append(
                f"{clean(line['description']):<36} "
                f"{format_money(line['amount_cents'], symbol):>11}")
        if invoice["discount_cents"]:
            lines.append(
                f"{'Discount':<36} "
                f"{format_money(-invoice['discount_cents'], symbol):>11}")
        tax_label = f"VAT ({invoice['tax_bps'] / 100:.2f}%)"
        lines.append(
            f"{tax_label:<36} "
            f"{format_money(invoice['tax_cents'], symbol):>11}")
        if snap.get("returns_cents"):
            lines.append(
                f"{'Returns':<36} "
                f"{format_money(-snap['returns_cents'], symbol):>11}")
        lines.append("-" * 48)
        lines.append(
            f"{'Total':<36} "
            f"{format_money(invoice['total_cents'], symbol):>11}")
        return "\n".join(lines) + "\n"

    # ----------------------------------------------------- demo seed
    @_atomic
    def seed_demo(self, data):
        """Load fictional demo data into an empty database."""
        if not isinstance(data, dict):
            raise ValidationError("demo data must be an object")
        existing = self.store.query_one(
            "SELECT COUNT(*) AS n FROM customers")["n"]
        if existing:
            return {"seeded": False,
                    "reason": "database already has customers"}
        for key, value in (data.get("settings") or {}).items():
            self.set_setting(key, value)
        staff = {}
        for entry in data.get("staff", []):
            entry = dict(entry)
            key = entry.pop("key")
            staff[key] = self.add_staff(**entry)
        customers = {}
        for entry in data.get("customers", []):
            entry = dict(entry)
            key = entry.pop("key")
            customers[key] = self.add_customer(**entry)
        equipment = {}
        for entry in data.get("equipment", []):
            entry = dict(entry)
            key = entry.pop("key", entry["asset_code"])
            equipment[key] = self.add_equipment(**entry)
        products = {}
        for entry in data.get("products", []):
            entry = dict(entry)
            key = entry.pop("key", entry["sku"])
            products[key] = self.add_product(**entry)
        self.seed_service_catalog()
        courses = {}
        for entry in data.get("courses", []):
            entry = dict(entry)
            key = entry.pop("key")
            entry["instructor_id"] = staff[entry.pop("instructor")]["id"]
            courses[key] = self.create_course(**entry)
        trips = {}
        for entry in data.get("trips", []):
            entry = dict(entry)
            key = entry.pop("key")
            entry["guide_id"] = staff[entry.pop("guide")]["id"]
            trips[key] = self.create_trip(**entry)
        now = self.now()
        summary = {"seeded": True, "staff": len(staff),
                   "customers": len(customers),
                   "equipment": len(equipment),
                   "products": len(products),
                   "courses": len(courses), "trips": len(trips)}
        demo_rental = data.get("demo_rental")
        if demo_rental:
            items = [{"asset_code": code, "rate_plan": "day"}
                     for code in demo_rental["asset_codes"]]
            rental = self.create_rental(
                customers[demo_rental["customer"]]["id"], items,
                now, now + timedelta(days=1),
                planned_max_depth_m=demo_rental.get(
                    "planned_max_depth_m", 18))
            if rental["deposit_required_cents"]:
                self.record_payment(
                    "rental", rental["id"],
                    rental["deposit_required_cents"],
                    kind="deposit", method="card")
            self.checkout_rental(rental["id"])
            summary["rental"] = rental["contract_number"]
        demo_job = data.get("demo_job")
        if demo_job:
            job = self.create_job(
                customer_id=customers[demo_job["customer"]]["id"],
                customer_equipment=demo_job["customer_equipment"],
                services=demo_job.get("services", []),
                technician_id=staff[demo_job["technician"]]["id"]
                if demo_job.get("technician") else None)
            summary["job"] = job["ticket_number"]
        demo_fill = data.get("demo_fill")
        if demo_fill:
            fill = self.create_fill(
                equipment[demo_fill["tank"]]["id"],
                gas_type=demo_fill.get("gas_type", "air"),
                o2_percent_x10=demo_fill.get("o2_percent_x10"),
                measured_o2_x10=demo_fill.get("measured_o2_x10"),
                customer_id=customers[demo_fill["customer"]]["id"]
                if demo_fill.get("customer") else None,
                filled_by_id=staff[demo_fill["filled_by"]]["id"]
                if demo_fill.get("filled_by") else None,
                end_pressure_bar=demo_fill.get("end_pressure_bar", 200))
            summary["fill_id"] = fill["id"]
        return summary
