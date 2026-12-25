"""Business logic for SkiDesk Pro.

Every mutation runs inside one BEGIN IMMEDIATE transaction that
covers the validation reads as well as the writes (the ``_atomic``
decorator), so concurrent threads or processes can never both pass
a check-then-act guard: no double deposit release, double refund,
double restock or lost stock adjustment.  Money is integer cents.
Totals are always recomputed from line items plus
discount/late/damage/rush components and the tax snapshot taken when
the record was created, so a later tax-rate change never rewrites
history.
"""
from __future__ import annotations

import functools
import json
import sqlite3
from datetime import datetime, timedelta, timezone

from .domain import (ABILITY_LEVELS, CONDITIONS, EQUIPMENT_STATUSES,
                     EQUIPMENT_TYPES, INT_SETTINGS, JOB_STATUSES,
                     JOB_TRANSITIONS, OPEN_JOB_STATUSES, PAYMENT_KINDS,
                     PAYMENT_METHODS, RATE_PLANS, REF_TYPES,
                     STAFF_ROLES, TEXT_SETTINGS, format_money, iso,
                     late_fee_cents, normalize_code, optional_text,
                     overlaps, parse_date, parse_datetime, percent_of,
                     plan_units, require_bool, require_cents,
                     require_choice, require_email, require_int,
                     require_text, validate_text_setting)
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store

_RATE_COLUMN = {"half_day": "rate_half_day_cents",
                "day": "rate_day_cents",
                "weekend": "rate_weekend_cents",
                "week": "rate_week_cents"}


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


class SkiService:
    def __init__(self, db_path="skidesk.db", clock=None):
        self.store = Store(db_path)
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    # ---------------------------------------------------------- util
    def now(self):
        moment = self.clock()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc)

    def today(self):
        return self.now().date()

    def close(self):
        self.store.close()

    def _get(self, table, row_id, label):
        require_int(row_id, f"{label}_id", minimum=1)
        row = self.store.query_one(
            f"SELECT * FROM {table} WHERE id=?", (row_id,))
        if not row:
            raise NotFoundError(f"{label} {row_id} not found")
        return row

    def _open_job_for_equipment(self, equipment_id,
                                exclude_job_id=None):
        """An open workshop job holding this fleet item, if any."""
        placeholders = ",".join("?" * len(OPEN_JOB_STATUSES))
        sql = ("SELECT id, ticket_number FROM service_jobs "
               f"WHERE equipment_id=? AND status IN ({placeholders})")
        params = [equipment_id, *OPEN_JOB_STATUSES]
        if exclude_job_id is not None:
            sql += " AND id<>?"
            params.append(exclude_job_id)
        return self.store.query_one(sql, params)

    def _setting_int(self, key):
        return int(self.store.get_setting(key))

    def _live_invoice(self, ref_type, ref_id):
        return self.store.query_one(
            "SELECT * FROM invoices WHERE ref_type=? AND ref_id=? "
            "AND status='issued'", (ref_type, ref_id))

    def settings(self):
        rows = self.store.query("SELECT key,value FROM settings")
        return {r["key"]: r["value"] for r in rows
                if r["key"] not in ("app_marker", "schema_version")}

    @_atomic
    def set_setting(self, key, value):
        key = require_text(key, "key", max_len=64)
        if key in INT_SETTINGS:
            value = require_int(value, key)
            low, high = INT_SETTINGS[key]
            if not low <= value <= high:
                raise ValidationError(
                    f"{key} must be between {low} and {high}")
            if key == "shop_close_hour" and value <= \
                    self._setting_int("shop_open_hour"):
                raise ValidationError(
                    "shop_close_hour must be after shop_open_hour")
            if key == "shop_open_hour" and value >= \
                    self._setting_int("shop_close_hour"):
                raise ValidationError(
                    "shop_open_hour must be before shop_close_hour")
            text = str(value)
        elif key in TEXT_SETTINGS:
            text = validate_text_setting(key, value)
        else:
            raise ValidationError(f"unknown setting: {key}")
        with self.store.transaction() as conn:
            conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, text))
        return self.settings()

    def _discount(self, subtotal, discount_cents=0, discount_bps=0,
                  reason=""):
        """Validate a discount; return (discount_cents, reason)."""
        require_cents(discount_cents, "discount_cents")
        require_int(discount_bps, "discount_bps", minimum=0,
                    maximum=10000)
        if discount_cents and discount_bps:
            raise ValidationError(
                "give discount_cents or discount_bps, not both")
        if discount_bps:
            discount_cents = percent_of(subtotal, discount_bps)
        cap = percent_of(subtotal, self._setting_int("max_discount_bps"))
        if discount_cents > cap:
            raise ValidationError(
                f"discount exceeds the configured cap of {cap} cents")
        if discount_cents > subtotal:
            raise ValidationError("discount exceeds subtotal")
        reason = optional_text(reason, "discount_reason")
        if discount_cents and not reason:
            raise ValidationError("a discount requires a reason")
        return discount_cents, reason

    # ----------------------------------------------------- customers
    @_atomic
    def add_customer(self, name, phone="", email="", height_cm=0,
                     weight_kg=0, boot_size="", ability_level="unknown",
                     waiver_signed=False, waiver_signed_on=None,
                     notes=""):
        name = require_text(name, "name")
        phone = optional_text(phone, "phone", max_len=40)
        email = require_email(email)
        require_int(height_cm, "height_cm", minimum=0, maximum=300)
        require_int(weight_kg, "weight_kg", minimum=0, maximum=500)
        boot_size = optional_text(boot_size, "boot_size", max_len=20)
        require_choice(ability_level, "ability_level", ABILITY_LEVELS)
        waiver_signed = require_bool(waiver_signed, "waiver_signed")
        signed_on = None
        if waiver_signed:
            signed_on = parse_date(waiver_signed_on or self.today(),
                                   "waiver_signed_on")
            if signed_on > self.today():
                raise ValidationError(
                    "waiver_signed_on cannot be in the future")
        elif waiver_signed_on:
            raise ValidationError(
                "waiver_signed_on given but waiver is not signed")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO customers(name,phone,email,height_cm,"
                "weight_kg,boot_size,ability_level,waiver_signed,"
                "waiver_signed_on,notes,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (name, phone, email, height_cm, weight_kg, boot_size,
                 ability_level, int(waiver_signed),
                 signed_on.isoformat() if signed_on else None,
                 optional_text(notes, "notes"), iso(self.now())))
            cid = cur.lastrowid
        return self.get_customer(cid)

    def get_customer(self, customer_id):
        return self._get("customers", customer_id, "customer")

    def list_customers(self, active_only=False, search=""):
        sql = "SELECT * FROM customers WHERE 1=1"
        params = []
        if active_only:
            sql += " AND active=1"
        if search:
            sql += " AND (name LIKE ? OR phone LIKE ? OR email LIKE ?)"
            like = f"%{search}%"
            params += [like, like, like]
        return self.store.query(sql + " ORDER BY name", params)

    @_atomic
    def update_customer(self, customer_id, **fields):
        self.get_customer(customer_id)
        allowed = {"name", "phone", "email", "height_cm", "weight_kg",
                   "boot_size", "ability_level", "notes", "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update customer fields: {sorted(unknown)}")
        if "name" in fields:
            fields["name"] = require_text(fields["name"], "name")
        if "email" in fields:
            fields["email"] = require_email(fields["email"])
        if "phone" in fields:
            fields["phone"] = optional_text(fields["phone"], "phone",
                                            max_len=40)
        if "boot_size" in fields:
            fields["boot_size"] = optional_text(
                fields["boot_size"], "boot_size", max_len=20)
        if "notes" in fields:
            fields["notes"] = optional_text(fields["notes"], "notes")
        if "ability_level" in fields:
            require_choice(fields["ability_level"], "ability_level",
                           ABILITY_LEVELS)
        if "height_cm" in fields:
            require_int(fields["height_cm"], "height_cm", minimum=0,
                        maximum=300)
        if "weight_kg" in fields:
            require_int(fields["weight_kg"], "weight_kg", minimum=0,
                        maximum=500)
        if "active" in fields:
            fields["active"] = int(require_bool(fields["active"],
                                                "active"))
        if not fields:
            raise ValidationError("no fields to update")
        sets = ", ".join(f"{k}=?" for k in fields)
        with self.store.transaction() as conn:
            conn.execute(f"UPDATE customers SET {sets} WHERE id=?",
                         (*fields.values(), customer_id))
        return self.get_customer(customer_id)

    @_atomic
    def sign_waiver(self, customer_id, signed_on=None):
        customer = self.get_customer(customer_id)
        if customer["waiver_signed"]:
            raise ConflictError("waiver is already signed")
        signed = parse_date(signed_on or self.today(),
                            "waiver_signed_on")
        if signed > self.today():
            raise ValidationError(
                "waiver_signed_on cannot be in the future")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE customers SET waiver_signed=1,"
                "waiver_signed_on=? WHERE id=?",
                (signed.isoformat(), customer_id))
        return self.get_customer(customer_id)

    # --------------------------------------------------------- staff
    @_atomic
    def add_staff(self, name, role="technician", email="", phone="",
                  hourly_rate_cents=0, notes=""):
        name = require_text(name, "name")
        require_choice(role, "role", STAFF_ROLES)
        require_cents(hourly_rate_cents, "hourly_rate_cents")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO staff(name,role,email,phone,"
                "hourly_rate_cents,notes,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (name, role, require_email(email),
                 optional_text(phone, "phone", max_len=40),
                 hourly_rate_cents, optional_text(notes, "notes"),
                 iso(self.now())))
            sid = cur.lastrowid
        return self.get_staff(sid)

    def get_staff(self, staff_id):
        return self._get("staff", staff_id, "staff")

    def list_staff(self, active_only=False):
        sql = "SELECT * FROM staff"
        if active_only:
            sql += " WHERE active=1"
        return self.store.query(sql + " ORDER BY name")

    @_atomic
    def set_staff_active(self, staff_id, active):
        self.get_staff(staff_id)
        with self.store.transaction() as conn:
            conn.execute("UPDATE staff SET active=? WHERE id=?",
                         (int(require_bool(active, "active")), staff_id))
        return self.get_staff(staff_id)

    # ----------------------------------------------------- equipment
    @_atomic
    def add_equipment(self, asset_code, equip_type, brand="", model="",
                      size_label="", length_cm=0, condition="good",
                      status="available", purchase_cost_cents=0,
                      rate_half_day_cents=0, rate_day_cents=0,
                      rate_weekend_cents=0, rate_week_cents=0,
                      deposit_cents=0, din_min_x10=None,
                      din_max_x10=None, notes=""):
        asset_code = normalize_code(asset_code, "asset_code")
        require_choice(equip_type, "equip_type", EQUIPMENT_TYPES)
        require_choice(condition, "condition", CONDITIONS)
        require_choice(status, "status", EQUIPMENT_STATUSES)
        if status == "rented":
            raise ValidationError(
                "new equipment cannot start in rented status")
        require_int(length_cm, "length_cm", minimum=0, maximum=300)
        for field, value in (
                ("purchase_cost_cents", purchase_cost_cents),
                ("rate_half_day_cents", rate_half_day_cents),
                ("rate_day_cents", rate_day_cents),
                ("rate_weekend_cents", rate_weekend_cents),
                ("rate_week_cents", rate_week_cents),
                ("deposit_cents", deposit_cents)):
            require_cents(value, field)
        if (din_min_x10 is None) != (din_max_x10 is None):
            raise ValidationError(
                "din_min_x10 and din_max_x10 must be given together")
        if din_min_x10 is not None:
            require_int(din_min_x10, "din_min_x10", minimum=5,
                        maximum=200)
            require_int(din_max_x10, "din_max_x10", minimum=5,
                        maximum=200)
            if din_min_x10 > din_max_x10:
                raise ValidationError(
                    "din_min_x10 must not exceed din_max_x10")
        if self.store.query_one(
                "SELECT id FROM equipment WHERE asset_code=?",
                (asset_code,)):
            raise ConflictError(
                f"asset_code {asset_code} already exists")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO equipment(asset_code,equip_type,brand,"
                "model,size_label,length_cm,condition,status,"
                "purchase_cost_cents,rate_half_day_cents,"
                "rate_day_cents,rate_weekend_cents,rate_week_cents,"
                "deposit_cents,din_min_x10,din_max_x10,notes,"
                "created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (asset_code, equip_type,
                 optional_text(brand, "brand", max_len=100),
                 optional_text(model, "model", max_len=100),
                 optional_text(size_label, "size_label", max_len=40),
                 length_cm, condition, status, purchase_cost_cents,
                 rate_half_day_cents, rate_day_cents,
                 rate_weekend_cents, rate_week_cents, deposit_cents,
                 din_min_x10, din_max_x10,
                 optional_text(notes, "notes"), iso(self.now())))
            eid = cur.lastrowid
        return self.get_equipment(eid)

    def get_equipment(self, equipment_id):
        return self._get("equipment", equipment_id, "equipment")

    def find_equipment(self, asset_code):
        row = self.store.query_one(
            "SELECT * FROM equipment WHERE asset_code=?",
            (normalize_code(asset_code, "asset_code"),))
        if not row:
            raise NotFoundError(f"equipment {asset_code} not found")
        return row

    def list_equipment(self, equip_type=None, status=None,
                       size_label=None):
        sql = "SELECT * FROM equipment WHERE 1=1"
        params = []
        if equip_type:
            require_choice(equip_type, "equip_type", EQUIPMENT_TYPES)
            sql += " AND equip_type=?"
            params.append(equip_type)
        if status:
            require_choice(status, "status", EQUIPMENT_STATUSES)
            sql += " AND status=?"
            params.append(status)
        if size_label:
            sql += " AND size_label=?"
            params.append(size_label)
        return self.store.query(sql + " ORDER BY asset_code", params)

    @_atomic
    def set_equipment_status(self, equipment_id, status,
                             condition=None):
        equip = self.get_equipment(equipment_id)
        require_choice(status, "status", EQUIPMENT_STATUSES)
        if equip["status"] == "rented" and status != "rented":
            raise ConflictError(
                "rented equipment changes status only via return")
        if status == "rented":
            raise ValidationError(
                "equipment becomes rented only via rental checkout")
        open_job = self._open_job_for_equipment(equipment_id)
        if open_job and (status == "available"
                         or status != equip["status"]):
            raise ConflictError(
                f"equipment is in the workshop ({open_job['ticket_number']}); "
                "its status changes when the job is picked up or "
                "cancelled")
        if condition is not None:
            require_choice(condition, "condition", CONDITIONS)
        with self.store.transaction() as conn:
            if condition is not None:
                conn.execute(
                    "UPDATE equipment SET status=?,condition=? "
                    "WHERE id=?", (status, condition, equipment_id))
            else:
                conn.execute(
                    "UPDATE equipment SET status=? WHERE id=?",
                    (status, equipment_id))
            if status == "available" and \
                    equip["status"] == "maintenance":
                # Coming back from the bench resets the service clock.
                conn.execute(
                    "UPDATE equipment SET rentals_since_service=0 "
                    "WHERE id=?", (equipment_id,))
        return self.get_equipment(equipment_id)

    @_atomic
    def update_equipment_rates(self, equipment_id, **rates):
        self.get_equipment(equipment_id)
        allowed = {"rate_half_day_cents", "rate_day_cents",
                   "rate_weekend_cents", "rate_week_cents",
                   "deposit_cents", "purchase_cost_cents"}
        unknown = set(rates) - allowed
        if unknown or not rates:
            raise ValidationError(
                f"invalid rate fields: {sorted(unknown)}")
        for key, value in rates.items():
            require_cents(value, key)
        sets = ", ".join(f"{k}=?" for k in rates)
        with self.store.transaction() as conn:
            conn.execute(f"UPDATE equipment SET {sets} WHERE id=?",
                         (*rates.values(), equipment_id))
        return self.get_equipment(equipment_id)

    # ---------------------------------------------- service catalog
    @_atomic
    def add_service(self, code, name, price_cents,
                    estimated_minutes=30, notes=""):
        code = normalize_code(code, "code")
        name = require_text(name, "name")
        require_cents(price_cents, "price_cents")
        require_int(estimated_minutes, "estimated_minutes", minimum=1,
                    maximum=100000)
        if self.store.query_one(
                "SELECT id FROM service_catalog WHERE code=?", (code,)):
            raise ConflictError(f"service code {code} already exists")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO service_catalog(code,name,price_cents,"
                "estimated_minutes,notes,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (code, name, price_cents, estimated_minutes,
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
        self._get("service_catalog", service_id, "service")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE service_catalog SET active=? WHERE id=?",
                (int(require_bool(active, "active")), service_id))
        return self._get("service_catalog", service_id, "service")

    @_atomic
    def seed_service_catalog(self):
        """Standard tuning/repair menu; no-op for existing codes."""
        menu = [
            ("WAX", "Hot wax", 2500, 20),
            ("EDGE", "Edge tune and sharpen", 3500, 30),
            ("FULL-TUNE", "Full tune (base, edges, wax)", 6500, 60),
            ("BIND-MOUNT", "Binding mount", 6000, 45),
            ("BIND-TEST", "Binding release test", 3000, 20),
            ("BASE-REPAIR", "Base repair (P-tex)", 4500, 40),
            ("BASE-GRIND", "Base grind / stone tune", 5500, 45),
            ("BOOT-FIT", "Boot fitting", 4000, 40),
            ("DEMO-TUNE", "Race tune", 9000, 90),
        ]
        added = []
        existing = {s["code"] for s in self.list_services()}
        for code, name, price, minutes in menu:
            if code not in existing:
                added.append(self.add_service(code, name, price,
                                              minutes))
        return added

    # ------------------------------------------------------ products
    @_atomic
    def add_product(self, sku, name, category="other", stock=0,
                    reorder_point=0, cost_cents=0, price_cents=0,
                    notes=""):
        sku = normalize_code(sku, "sku")
        name = require_text(name, "name")
        require_int(stock, "stock", minimum=0)
        require_int(reorder_point, "reorder_point", minimum=0)
        require_cents(cost_cents, "cost_cents")
        require_cents(price_cents, "price_cents")
        if self.store.query_one(
                "SELECT id FROM products WHERE sku=?", (sku,)):
            raise ConflictError(f"sku {sku} already exists")
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO products(sku,name,category,stock,"
                "reorder_point,cost_cents,price_cents,notes,"
                "created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (sku, name, optional_text(category, "category",
                                          max_len=60) or "other",
                 stock, reorder_point, cost_cents, price_cents,
                 optional_text(notes, "notes"), iso(self.now())))
            pid = cur.lastrowid
            if stock:
                conn.execute(
                    "INSERT INTO stock_moves(product_id,delta,"
                    "balance_after,reason,created_at) "
                    "VALUES(?,?,?,'opening',?)",
                    (pid, stock, stock, iso(self.now())))
        return self.get_product(pid)

    def get_product(self, product_id):
        return self._get("products", product_id, "product")

    def find_product(self, sku):
        row = self.store.query_one(
            "SELECT * FROM products WHERE sku=?",
            (normalize_code(sku, "sku"),))
        if not row:
            raise NotFoundError(f"product {sku} not found")
        return row

    def list_products(self, active_only=False, low_stock_only=False):
        sql = "SELECT * FROM products WHERE 1=1"
        if active_only:
            sql += " AND active=1"
        if low_stock_only:
            sql += " AND stock<=reorder_point"
        return self.store.query(sql + " ORDER BY sku")

    @_atomic
    def adjust_stock(self, product_id, delta, reason="adjust"):
        product = self.get_product(product_id)
        require_int(delta, "delta")
        if delta == 0:
            raise ValidationError("delta must not be zero")
        reason = require_text(reason, "reason", max_len=60)
        if reason in ("opening", "sale", "sale_return", "job_part",
                      "job_cancel_return"):
            # Reserved for internal stock moves, so a backup's
            # stock ledger can be tied to its sale/job reference.
            raise ValidationError(
                f"stock adjustment reason {reason!r} is reserved")
        new_stock = product["stock"] + delta
        if new_stock < 0:
            raise ConflictError(
                f"stock would go negative ({product['stock']} "
                f"+ {delta})")
        with self.store.transaction() as conn:
            conn.execute("UPDATE products SET stock=? WHERE id=?",
                         (new_stock, product_id))
            conn.execute(
                "INSERT INTO stock_moves(product_id,delta,"
                "balance_after,reason,created_at) VALUES(?,?,?,?,?)",
                (product_id, delta, new_stock, reason,
                 iso(self.now())))
        return self.get_product(product_id)

    def _move_stock(self, conn, product_id, delta, reason, ref_type,
                    ref_id):
        row = conn.execute("SELECT stock FROM products WHERE id=?",
                           (product_id,)).fetchone()
        new_stock = row[0] + delta
        if new_stock < 0:
            raise ConflictError("insufficient stock")
        conn.execute("UPDATE products SET stock=? WHERE id=?",
                     (new_stock, product_id))
        conn.execute(
            "INSERT INTO stock_moves(product_id,delta,balance_after,"
            "reason,ref_type,ref_id,created_at) VALUES(?,?,?,?,?,?,?)",
            (product_id, delta, new_stock, reason, ref_type, ref_id,
             iso(self.now())))
        return new_stock

    # ------------------------------------------------------- rentals
    def _blocking_rentals(self, conn, equipment_id, start, end,
                          exclude_rental_id=None):
        rows = conn.execute(
            "SELECT r.id, r.contract_number, r.start_at, r.end_at, "
            "r.status FROM rental_items ri JOIN rentals r "
            "ON r.id=ri.rental_id WHERE ri.equipment_id=? "
            "AND r.status IN ('reserved','checked_out') "
            "AND ri.returned_at IS NULL", (equipment_id,)).fetchall()
        blockers = []
        for row in rows:
            if exclude_rental_id and row[0] == exclude_rental_id:
                continue
            other_start = parse_datetime(row[2], "start_at")
            other_end = parse_datetime(row[3], "end_at")
            if overlaps(start, end, other_start, other_end):
                blockers.append({"id": row[0],
                                 "contract_number": row[1],
                                 "start_at": row[2], "end_at": row[3],
                                 "status": row[4]})
        return blockers

    def check_availability(self, equipment_id, start_at, end_at):
        equip = self.get_equipment(equipment_id)
        start = parse_datetime(start_at, "start_at")
        end = parse_datetime(end_at, "end_at")
        if end <= start:
            raise ValidationError("end_at must be after start_at")
        if equip["status"] in ("maintenance", "retired", "lost"):
            return {"available": False,
                    "reason": f"equipment is {equip['status']}",
                    "blockers": []}
        with self.store.lock:
            blockers = self._blocking_rentals(
                self.store.conn, equipment_id, start, end)
        return {"available": not blockers,
                "reason": "booked" if blockers else "free",
                "blockers": blockers}

    def search_availability(self, start_at, end_at, equip_type=None,
                            size_label=None, min_length_cm=None,
                            max_length_cm=None):
        start = parse_datetime(start_at, "start_at")
        end = parse_datetime(end_at, "end_at")
        if end <= start:
            raise ValidationError("end_at must be after start_at")
        candidates = self.list_equipment(equip_type=equip_type,
                                         size_label=size_label)
        result = []
        for equip in candidates:
            if equip["status"] in ("maintenance", "retired", "lost"):
                continue
            if min_length_cm is not None and \
                    equip["length_cm"] < min_length_cm:
                continue
            if max_length_cm is not None and \
                    equip["length_cm"] > max_length_cm:
                continue
            if self.check_availability(equip["id"], start,
                                       end)["available"]:
                result.append(equip)
        return result

    @_atomic
    def create_rental(self, customer_id, items, start_at, end_at,
                      discount_cents=0, discount_bps=0,
                      discount_reason="", notes=""):
        """items: [{equipment_id, rate_plan}] (rate_plan default day)."""
        customer = self.get_customer(customer_id)
        if not customer["active"]:
            raise ConflictError("customer is inactive")
        start = parse_datetime(start_at, "start_at")
        end = parse_datetime(end_at, "end_at")
        if end <= start:
            raise ValidationError("end_at must be after start_at")
        if not isinstance(items, (list, tuple)) or not items:
            raise ValidationError("a rental needs at least one item")
        seen = set()
        prepared = []
        for item in items:
            if not isinstance(item, dict) or \
                    "equipment_id" not in item:
                raise ValidationError(
                    "each item needs an equipment_id")
            equip = self.get_equipment(item["equipment_id"])
            if equip["id"] in seen:
                raise ValidationError(
                    "the same equipment appears twice in one rental")
            seen.add(equip["id"])
            plan = item.get("rate_plan", "day")
            require_choice(plan, "rate_plan", RATE_PLANS)
            if equip["status"] in ("maintenance", "retired", "lost"):
                raise ConflictError(
                    f"{equip['asset_code']} is {equip['status']} "
                    "and cannot be rented")
            open_job = self._open_job_for_equipment(equip["id"])
            if open_job:
                raise ConflictError(
                    f"{equip['asset_code']} is in the workshop "
                    f"({open_job['ticket_number']}) and cannot be "
                    "rented")
            rate = equip[_RATE_COLUMN[plan]]
            units = plan_units(plan, start, end)
            prepared.append((equip, plan, units, rate,
                             units * rate, equip["deposit_cents"]))
        subtotal = sum(p[4] for p in prepared)
        discount, reason = self._discount(subtotal, discount_cents,
                                          discount_bps,
                                          discount_reason)
        tax_bps = self._setting_int("tax_bps")
        tax = percent_of(subtotal - discount, tax_bps)
        deposit_required = sum(p[5] for p in prepared)
        with self.store.transaction() as conn:
            for equip, *_ in prepared:
                blockers = self._blocking_rentals(conn, equip["id"],
                                                  start, end)
                if blockers:
                    raise ConflictError(
                        f"{equip['asset_code']} is already booked "
                        f"for that period "
                        f"({blockers[0]['contract_number']})")
            number = "RNT-%06d" % self.store.next_counter(conn,
                                                          "rental")
            cur = conn.execute(
                "INSERT INTO rentals(contract_number,customer_id,"
                "status,start_at,end_at,subtotal_cents,"
                "discount_cents,discount_reason,tax_bps,tax_cents,"
                "total_cents,deposit_required_cents,notes,"
                "created_at) VALUES(?,?,'reserved',?,?,?,?,?,?,?,?,?,?,?)",
                (number, customer_id, iso(start), iso(end), subtotal,
                 discount, reason, tax_bps, tax,
                 subtotal - discount + tax, deposit_required,
                 optional_text(notes, "notes"), iso(self.now())))
            rental_id = cur.lastrowid
            for equip, plan, units, rate, line_total, deposit in \
                    prepared:
                conn.execute(
                    "INSERT INTO rental_items(rental_id,equipment_id,"
                    "rate_plan,units,unit_rate_cents,line_total_cents,"
                    "deposit_cents) VALUES(?,?,?,?,?,?,?)",
                    (rental_id, equip["id"], plan, units, rate,
                     line_total, deposit))
        return self.get_rental(rental_id)

    def _rental_view(self, rental):
        items = self.store.query(
            "SELECT ri.*, e.asset_code, e.equip_type, e.brand, "
            "e.model, e.size_label FROM rental_items ri "
            "JOIN equipment e ON e.id=ri.equipment_id "
            "WHERE ri.rental_id=? ORDER BY ri.id", (rental["id"],))
        rental = dict(rental)
        rental["items"] = items
        paid = self._paid("rental", rental["id"], "charge")
        deposit_net = self._paid("rental", rental["id"], "deposit")
        rental["paid_cents"] = paid
        rental["balance_cents"] = rental["total_cents"] - paid
        rental["deposit_collected_cents"] = deposit_net
        rental["deposit_due_cents"] = max(
            0, rental["deposit_required_cents"] - deposit_net)
        rental["unreturned_items"] = sum(
            1 for i in items if not i["returned_at"])
        rental["display_status"] = rental["status"]
        if rental["status"] == "checked_out" and \
                rental["unreturned_items"] and \
                parse_datetime(rental["end_at"], "end_at") < self.now():
            rental["display_status"] = "overdue"
        return rental

    def get_rental(self, rental_id):
        return self._rental_view(self._get("rentals", rental_id,
                                           "rental"))

    def list_rentals(self, status=None, customer_id=None,
                     overdue_only=False):
        sql = "SELECT * FROM rentals WHERE 1=1"
        params = []
        if status:
            if status == "overdue":
                overdue_only = True
            else:
                sql += " AND status=?"
                params.append(status)
        if customer_id:
            sql += " AND customer_id=?"
            params.append(customer_id)
        rows = [self._rental_view(r) for r in
                self.store.query(sql + " ORDER BY start_at", params)]
        if overdue_only:
            rows = [r for r in rows
                    if r["display_status"] == "overdue"]
        return rows

    @_atomic
    def checkout_rental(self, rental_id):
        rental = self.get_rental(rental_id)
        if rental["status"] != "reserved":
            raise ConflictError(
                f"only a reserved rental can be checked out "
                f"(status is {rental['status']})")
        customer = self.get_customer(rental["customer_id"])
        if not customer["active"]:
            raise ConflictError("customer is inactive")
        if not customer["waiver_signed"]:
            raise ConflictError(
                "customer has not signed the liability waiver")
        if self._setting_int("deposit_required") and \
                rental["deposit_due_cents"] > 0:
            raise ConflictError(
                "deposit must be collected before checkout "
                f"({rental['deposit_due_cents']} cents still due)")
        start = parse_datetime(rental["start_at"], "start_at")
        end = parse_datetime(rental["end_at"], "end_at")
        with self.store.transaction() as conn:
            for item in rental["items"]:
                equip = conn.execute(
                    "SELECT status, asset_code FROM equipment "
                    "WHERE id=?", (item["equipment_id"],)).fetchone()
                if equip[0] in ("maintenance", "retired", "lost",
                                "rented"):
                    raise ConflictError(
                        f"{equip[1]} is {equip[0]} and cannot be "
                        "checked out")
                open_job = self._open_job_for_equipment(
                    item["equipment_id"])
                if open_job:
                    raise ConflictError(
                        f"{equip[1]} is in the workshop "
                        f"({open_job['ticket_number']}) and cannot "
                        "be checked out")
                blockers = self._blocking_rentals(
                    conn, item["equipment_id"], start, end,
                    exclude_rental_id=rental_id)
                if blockers:
                    raise ConflictError(
                        f"{equip[1]} is booked by "
                        f"{blockers[0]['contract_number']}")
            conn.execute(
                "UPDATE rentals SET status='checked_out',"
                "checked_out_at=? WHERE id=?",
                (iso(self.now()), rental_id))
            for item in rental["items"]:
                conn.execute(
                    "UPDATE equipment SET status='rented',"
                    "rental_count=rental_count+1,"
                    "rentals_since_service=rentals_since_service+1 "
                    "WHERE id=?", (item["equipment_id"],))
        result = self.get_rental(rental_id)
        # Early pickup / late pickup is the shop's call, but flag
        # checkouts far outside the booked window instead of
        # silently marking equipment rented/overdue.
        now = self.now()
        if now < start - timedelta(hours=24):
            result["timing_warning"] = (
                "checkout is more than 24 hours before the booked "
                "start")
        elif now > end:
            result["timing_warning"] = (
                "checkout is after the booked end; the rental is "
                "already overdue")
        return result

    @_atomic
    def cancel_rental(self, rental_id):
        rental = self.get_rental(rental_id)
        if rental["status"] != "reserved":
            raise ConflictError(
                "only a reserved rental can be cancelled")
        if rental["paid_cents"] != 0 or \
                rental["deposit_collected_cents"] != 0:
            raise ConflictError(
                "refund all payments and the deposit before "
                "cancelling")
        live = self._live_invoice("rental", rental_id)
        if live:
            raise ConflictError(
                f"void invoice {live['number']} before cancelling "
                "the rental")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE rentals SET status='cancelled',"
                "cancelled_at=? WHERE id=?",
                (iso(self.now()), rental_id))
        return self.get_rental(rental_id)

    @_atomic
    def extend_rental(self, rental_id, new_end_at):
        rental = self.get_rental(rental_id)
        if rental["status"] not in ("reserved", "checked_out"):
            raise ConflictError(
                "only an open rental can be extended")
        new_end = parse_datetime(new_end_at, "new_end_at")
        start = parse_datetime(rental["start_at"], "start_at")
        old_end = parse_datetime(rental["end_at"], "end_at")
        if new_end <= old_end:
            raise ValidationError(
                "new_end_at must be after the current end")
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
                    # Already back on the shelf: its line is frozen
                    # at the price it was returned under.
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
                "UPDATE rentals SET end_at=?, subtotal_cents=? "
                "WHERE id=?", (iso(new_end), subtotal, rental_id))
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

    @_atomic
    def return_items(self, rental_id, returns):
        """returns: [{equipment_id, condition, damage_cents,
        damage_notes}].  Partial returns are supported; the late fee
        is assessed once, when the last item comes back (or on each
        partial return for the items returned late -- the fee is the
        maximum assessed so far, never double-counted)."""
        rental = self.get_rental(rental_id)
        if rental["status"] != "checked_out":
            raise ConflictError(
                "only a checked-out rental can accept returns")
        if not isinstance(returns, (list, tuple)) or not returns:
            raise ValidationError("returns must be a non-empty list")
        by_equipment = {i["equipment_id"]: i for i in rental["items"]}
        seen = set()
        prepared = []
        for entry in returns:
            if not isinstance(entry, dict) or \
                    "equipment_id" not in entry:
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
            damage_notes = optional_text(entry.get("damage_notes", ""),
                                         "damage_notes")
            if damage and not damage_notes:
                raise ValidationError(
                    "a damage charge requires damage_notes")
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
        """Return every unreturned item at once."""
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
        """Customer lost a rented item: charge (default: deposit +
        purchase cost is NOT assumed -- default is purchase cost)
        and retire the asset as lost."""
        rental = self.get_rental(rental_id)
        if rental["status"] != "checked_out":
            raise ConflictError("rental is not checked out")
        item = next((i for i in rental["items"]
                     if i["equipment_id"] == equipment_id), None)
        if item is None or item["returned_at"]:
            raise ConflictError("item is not out on this rental")
        equip = self.get_equipment(equipment_id)
        if charge_cents is None:
            charge_cents = equip["purchase_cost_cents"]
        require_cents(charge_cents, "charge_cents")
        return self._force_return(rental, item, "damaged",
                                  charge_cents, "lost by customer",
                                  "lost")

    def _force_return(self, rental, item, condition, damage, notes,
                      equip_status):
        now = self.now()
        end = parse_datetime(rental["end_at"], "end_at")
        fee = late_fee_cents(
            end, now, self._setting_int("late_fee_per_hour_cents"),
            self._setting_int("late_fee_cap_cents"))
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE rental_items SET returned_at=?,"
                "return_condition=?, damage_cents=?, damage_notes=? "
                "WHERE id=?",
                (iso(now), condition, damage, notes, item["id"]))
            conn.execute(
                "UPDATE equipment SET status=? WHERE id=?",
                (equip_status, item["equipment_id"]))
            remaining = conn.execute(
                "SELECT COUNT(*) FROM rental_items WHERE rental_id=? "
                "AND returned_at IS NULL",
                (rental["id"],)).fetchone()[0]
            late = max(rental["late_fee_cents"], fee)
            damage_total = rental["damage_cents"] + damage
            if remaining == 0:
                conn.execute(
                    "UPDATE rentals SET status='returned',"
                    "returned_at=?, late_fee_cents=?, damage_cents=? "
                    "WHERE id=?",
                    (iso(now), late, damage_total, rental["id"]))
            else:
                conn.execute(
                    "UPDATE rentals SET late_fee_cents=?,"
                    "damage_cents=? WHERE id=?",
                    (late, damage_total, rental["id"]))
            self._recompute_rental(conn, rental["id"])
        return self.get_rental(rental["id"])

    @_atomic
    def release_deposit(self, rental_id, method="card"):
        """Refund the held deposit minus any unpaid balance."""
        require_choice(method, "method", PAYMENT_METHODS)
        if method == "gift_card":
            raise ValidationError(
                "a deposit cannot be released to a gift card")
        rental = self.get_rental(rental_id)
        if rental["status"] != "returned":
            raise ConflictError(
                "deposit is released after the rental is returned")
        held = rental["deposit_collected_cents"]
        if held <= 0:
            raise ConflictError("no deposit is held")
        keep = min(held, max(0, rental["balance_cents"]))
        refund = held - keep
        with self.store.transaction() as conn:
            if keep:
                # Apply kept deposit to the charge balance.
                conn.execute(
                    "INSERT INTO payments(ref_type,ref_id,kind,"
                    "method,amount_cents,notes,created_at) "
                    "VALUES('rental',?,'deposit',?,?,'deposit applied "
                    "to balance',?)",
                    (rental_id, method, -keep, iso(self.now())))
                conn.execute(
                    "INSERT INTO payments(ref_type,ref_id,kind,"
                    "method,amount_cents,notes,created_at) "
                    "VALUES('rental',?,'charge',?,?,'paid from "
                    "deposit',?)",
                    (rental_id, method, keep, iso(self.now())))
            if refund:
                conn.execute(
                    "INSERT INTO payments(ref_type,ref_id,kind,"
                    "method,amount_cents,notes,created_at) "
                    "VALUES('rental',?,'deposit',?,?,'deposit "
                    "released',?)",
                    (rental_id, method, -refund, iso(self.now())))
        result = self.get_rental(rental_id)
        result["deposit_released_cents"] = refund
        result["deposit_applied_cents"] = keep
        return result

    # -------------------------------------------------- service jobs
    @_atomic
    def create_job(self, customer_id=None, equipment_id=None,
                   customer_equipment="", services=(), parts=(),
                   technician_id=None, promised_on=None,
                   rush_fee_cents=0, discount_cents=0, discount_bps=0,
                   discount_reason="", notes=""):
        """services: [{code, quantity}]; parts: [{product_id|sku,
        quantity}] -- parts are consumed from stock immediately."""
        if customer_id is not None:
            customer = self.get_customer(customer_id)
            if not customer["active"]:
                raise ConflictError("customer is inactive")
        if equipment_id is not None:
            equip = self.get_equipment(equipment_id)
            if equip["status"] in ("rented", "lost", "retired"):
                raise ConflictError(
                    f"fleet equipment that is {equip['status']} "
                    "cannot enter the workshop")
            open_job = self._open_job_for_equipment(equipment_id)
            if open_job:
                raise ConflictError(
                    f"{equip['asset_code']} already has an open "
                    f"workshop job ({open_job['ticket_number']})")
        customer_equipment = optional_text(customer_equipment,
                                           "customer_equipment")
        if equipment_id is None and not customer_equipment:
            raise ValidationError(
                "a job needs fleet equipment_id or a "
                "customer_equipment description")
        if technician_id is not None:
            tech = self.get_staff(technician_id)
            if not tech["active"]:
                raise ConflictError("technician is inactive")
        if promised_on is not None:
            promised_on = parse_date(promised_on, "promised_on")
            if promised_on < self.today():
                raise ValidationError(
                    "promised_on cannot be in the past")
        require_cents(rush_fee_cents, "rush_fee_cents")
        if not services and not parts:
            raise ValidationError(
                "a job needs at least one service or part")
        service_lines = []
        for entry in services or ():
            if not isinstance(entry, dict) or "code" not in entry:
                raise ValidationError("each service needs a code")
            code = normalize_code(entry["code"], "code")
            catalog = self.store.query_one(
                "SELECT * FROM service_catalog WHERE code=?", (code,))
            if not catalog:
                raise NotFoundError(f"service {code} not found")
            if not catalog["active"]:
                raise ConflictError(f"service {code} is inactive")
            qty = require_int(entry.get("quantity", 1), "quantity",
                              minimum=1)
            service_lines.append((catalog, qty))
        part_lines = []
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
                              minimum=1)
            part_lines.append((product, qty))
        # Aggregate duplicate part lines before the stock check.
        wanted = {}
        for product, qty in part_lines:
            wanted[product["id"]] = wanted.get(product["id"], 0) + qty
        for product, _qty in part_lines:
            if product["stock"] < wanted[product["id"]]:
                raise ConflictError(
                    f"insufficient stock for {product['sku']} "
                    f"({product['stock']} on hand)")
        services_cents = sum(c["price_cents"] * q
                             for c, q in service_lines)
        parts_cents = sum(p["price_cents"] * q for p, q in part_lines)
        subtotal = services_cents + parts_cents + rush_fee_cents
        discount, reason = self._discount(subtotal, discount_cents,
                                          discount_bps,
                                          discount_reason)
        tax_bps = self._setting_int("tax_bps")
        tax = percent_of(subtotal - discount, tax_bps)
        now = iso(self.now())
        with self.store.transaction() as conn:
            number = "JOB-%06d" % self.store.next_counter(conn, "job")
            cur = conn.execute(
                "INSERT INTO service_jobs(ticket_number,customer_id,"
                "equipment_id,customer_equipment,status,"
                "technician_id,promised_on,rush_fee_cents,"
                "discount_cents,discount_reason,services_cents,"
                "parts_cents,tax_bps,tax_cents,total_cents,"
                "received_at,notes,created_at) "
                "VALUES(?,?,?,?,'received',?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (number, customer_id, equipment_id, customer_equipment,
                 technician_id,
                 promised_on.isoformat() if promised_on else None,
                 rush_fee_cents, discount, reason, services_cents,
                 parts_cents, tax_bps, tax, subtotal - discount + tax,
                 now, optional_text(notes, "notes"), now))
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
                     catalog["estimated_minutes"] * qty))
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
            if equipment_id is not None:
                conn.execute(
                    "UPDATE equipment SET status='maintenance' "
                    "WHERE id=? AND status='available'",
                    (equipment_id,))
        return self.get_job(job_id)

    def _job_view(self, job):
        job = dict(job)
        job["services"] = self.store.query(
            "SELECT * FROM job_services WHERE job_id=? ORDER BY id",
            (job["id"],))
        job["parts"] = self.store.query(
            "SELECT * FROM job_parts WHERE job_id=? ORDER BY id",
            (job["id"],))
        paid = self._paid("job", job["id"], "charge")
        job["paid_cents"] = paid
        job["balance_cents"] = job["total_cents"] - paid
        job["estimated_minutes"] = sum(
            s["estimated_minutes"] for s in job["services"])
        job["overdue"] = bool(
            job["promised_on"] and job["status"] in
            ("received", "in_progress", "quality_check")
            and parse_date(job["promised_on"], "promised_on")
            < self.today())
        return job

    def get_job(self, job_id):
        return self._job_view(self._get("service_jobs", job_id, "job"))

    def list_jobs(self, status=None, technician_id=None,
                  overdue_only=False):
        sql = "SELECT * FROM service_jobs WHERE 1=1"
        params = []
        if status:
            require_choice(status, "status", JOB_STATUSES)
            sql += " AND status=?"
            params.append(status)
        if technician_id:
            sql += " AND technician_id=?"
            params.append(technician_id)
        rows = [self._job_view(r) for r in
                self.store.query(sql + " ORDER BY received_at",
                                 params)]
        if overdue_only:
            rows = [r for r in rows if r["overdue"]]
        return rows

    @_atomic
    def assign_technician(self, job_id, technician_id):
        job = self.get_job(job_id)
        if job["status"] in ("picked_up", "cancelled"):
            raise ConflictError("job is closed")
        tech = self.get_staff(technician_id)
        if not tech["active"]:
            raise ConflictError("technician is inactive")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE service_jobs SET technician_id=? WHERE id=?",
                (technician_id, job_id))
        return self.get_job(job_id)

    @_atomic
    def log_labor(self, job_id, minutes):
        job = self.get_job(job_id)
        if job["status"] in ("picked_up", "cancelled"):
            raise ConflictError("job is closed")
        require_int(minutes, "minutes", minimum=1, maximum=100000)
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE service_jobs SET labor_minutes="
                "labor_minutes+? WHERE id=?", (minutes, job_id))
        return self.get_job(job_id)

    @_atomic
    def advance_job(self, job_id, to_status):
        job = self.get_job(job_id)
        require_choice(to_status, "to_status", JOB_STATUSES)
        allowed = JOB_TRANSITIONS[job["status"]]
        if to_status not in allowed:
            raise ConflictError(
                f"job cannot move from {job['status']} to "
                f"{to_status}")
        if to_status == "in_progress" and \
                job["status"] == "received" and \
                not job["technician_id"]:
            raise ConflictError(
                "assign a technician before starting work")
        if to_status == "cancelled":
            return self.cancel_job(job_id)
        now = iso(self.now())
        with self.store.transaction() as conn:
            if to_status == "ready":
                conn.execute(
                    "UPDATE service_jobs SET status='ready',"
                    "ready_at=? WHERE id=?", (now, job_id))
            elif to_status == "picked_up":
                if job["balance_cents"] > 0:
                    raise ConflictError(
                        "balance must be paid before pickup "
                        f"({job['balance_cents']} cents due)")
                conn.execute(
                    "UPDATE service_jobs SET status='picked_up',"
                    "picked_up_at=? WHERE id=?", (now, job_id))
                if job["equipment_id"] and not \
                        self._open_job_for_equipment(
                            job["equipment_id"],
                            exclude_job_id=job_id):
                    conn.execute(
                        "UPDATE equipment SET status='available',"
                        "rentals_since_service=0 WHERE id=? "
                        "AND status='maintenance'",
                        (job["equipment_id"],))
            else:
                conn.execute(
                    "UPDATE service_jobs SET status=? WHERE id=?",
                    (to_status, job_id))
        return self.get_job(job_id)

    @_atomic
    def cancel_job(self, job_id):
        job = self.get_job(job_id)
        if job["status"] not in ("received", "in_progress"):
            raise ConflictError(
                "only a received or in-progress job can be cancelled")
        if job["paid_cents"] != 0:
            raise ConflictError(
                "refund payments before cancelling the job")
        live = self._live_invoice("job", job_id)
        if live:
            raise ConflictError(
                f"void invoice {live['number']} before cancelling "
                "the job")
        with self.store.transaction() as conn:
            for part in job["parts"]:
                back = part["quantity"] - part["returned_quantity"]
                if back:
                    self._move_stock(conn, part["product_id"], back,
                                     "job_cancel_return", "job",
                                     job_id)
                    conn.execute(
                        "UPDATE job_parts SET returned_quantity="
                        "quantity WHERE id=?", (part["id"],))
            conn.execute(
                "UPDATE service_jobs SET status='cancelled',"
                "cancelled_at=? WHERE id=?",
                (iso(self.now()), job_id))
            if job["equipment_id"] and not \
                    self._open_job_for_equipment(
                        job["equipment_id"], exclude_job_id=job_id):
                conn.execute(
                    "UPDATE equipment SET status='available' "
                    "WHERE id=? AND status='maintenance'",
                    (job["equipment_id"],))
        return self.get_job(job_id)

    @_atomic
    def add_job_part(self, job_id, product_id=None, sku=None,
                     quantity=1):
        job = self.get_job(job_id)
        if job["status"] not in ("received", "in_progress"):
            raise ConflictError(
                "parts can only be added before quality check")
        product = self.get_product(product_id) if product_id \
            else self.find_product(sku)
        if not product["active"]:
            raise ConflictError(
                f"product {product['sku']} is inactive")
        require_int(quantity, "quantity", minimum=1)
        if product["stock"] < quantity:
            raise ConflictError(
                f"insufficient stock for {product['sku']}")
        with self.store.transaction() as conn:
            conn.execute(
                "INSERT INTO job_parts(job_id,product_id,sku,"
                "description,quantity,unit_price_cents,"
                "line_total_cents) VALUES(?,?,?,?,?,?,?)",
                (job_id, product["id"], product["sku"],
                 product["name"], quantity, product["price_cents"],
                 product["price_cents"] * quantity))
            self._move_stock(conn, product["id"], -quantity,
                             "job_part", "job", job_id)
            self._recompute_job(conn, job_id)
        return self.get_job(job_id)

    def _recompute_job(self, conn, job_id):
        services = conn.execute(
            "SELECT COALESCE(SUM(line_total_cents),0) FROM "
            "job_services WHERE job_id=?", (job_id,)).fetchone()[0]
        parts = conn.execute(
            "SELECT COALESCE(SUM(line_total_cents),0) FROM job_parts "
            "WHERE job_id=?", (job_id,)).fetchone()[0]
        row = conn.execute(
            "SELECT rush_fee_cents, discount_cents, tax_bps FROM "
            "service_jobs WHERE id=?", (job_id,)).fetchone()
        taxable = services + parts + row[0] - row[1]
        tax = percent_of(taxable, row[2])
        conn.execute(
            "UPDATE service_jobs SET services_cents=?, parts_cents=?,"
            "tax_cents=?, total_cents=? WHERE id=?",
            (services, parts, tax, taxable + tax, job_id))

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
                              minimum=1)
            wanted[product["id"]] = wanted.get(product["id"], 0) + qty
            lines.append((product, qty))
        for product, _qty in lines:
            if product["stock"] < wanted[product["id"]]:
                raise ConflictError(
                    f"insufficient stock for {product['sku']} "
                    f"({product['stock']} on hand)")
        subtotal = sum(p["price_cents"] * q for p, q in lines)
        discount, reason = self._discount(subtotal, discount_cents,
                                          discount_bps,
                                          discount_reason)
        tax_bps = self._setting_int("tax_bps")
        tax = percent_of(subtotal - discount, tax_bps)
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO sales(customer_id,status,subtotal_cents,"
                "discount_cents,discount_reason,tax_bps,tax_cents,"
                "total_cents,notes,created_at) "
                "VALUES(?,'completed',?,?,?,?,?,?,?,?)",
                (customer_id, subtotal, discount, reason, tax_bps, tax,
                 subtotal - discount + tax,
                 optional_text(notes, "notes"), iso(self.now())))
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
        """Proportional value (discount + tax included) of the goods
        already returned.  Derived from the lines, so it is exact
        for a fully returned sale and absorbs rounding across
        partial returns."""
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
        paid = self._paid("sale", sale["id"], "charge")
        returned_value, gross_returned = self._returned_value(
            sale, sale["items"])
        sale["paid_cents"] = paid
        # Returned goods reduce what is owed whether or not they
        # were ever paid for; refunded_cents only tracks money
        # actually handed back, which is already netted in paid.
        sale["returned_value_cents"] = returned_value
        sale["gross_returned_cents"] = gross_returned
        sale["balance_cents"] = sale["total_cents"] \
            - returned_value - paid
        return sale

    def get_sale(self, sale_id):
        return self._sale_view(self._get("sales", sale_id, "sale"))

    def list_sales(self, customer_id=None):
        sql = "SELECT * FROM sales WHERE 1=1"
        params = []
        if customer_id:
            sql += " AND customer_id=?"
            params.append(customer_id)
        return [self._sale_view(r) for r in
                self.store.query(sql + " ORDER BY created_at", params)]

    @_atomic
    def return_sale_items(self, sale_id, returns):
        """returns: [{sku|product_id, quantity}].  Restocks, reduces
        the amount owed by the proportional value of the returned
        goods (discount and tax included), and refunds only the
        excess actually collected -- back to the original tender:
        active gift-card money returns to the card first, then
        each non-gift method up to what it collected, and a
        voided/expired card's share falls through to cash.
        Duplicate entries for one product are aggregated before the
        returnable-quantity check."""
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
                              minimum=1)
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
                can = item["quantity"] - item["returned_quantity"]
                take = min(can, remaining)
                if take:
                    allocations.append((item, take))
                    remaining -= take
        # Value of the sale after this return, and the cash excess.
        after_items = []
        taken = {item["id"]: take for item, take in allocations}
        for item in sale["items"]:
            clone = dict(item)
            clone["returned_quantity"] += taken.get(item["id"], 0)
            after_items.append(clone)
        returned_value_after, _gross = self._returned_value(
            sale, after_items)
        owed_after = sale["total_cents"] - returned_value_after
        refund = max(0, sale["paid_cents"] - owed_after)
        # Allocate the refund to the original tender: active gift
        # cards first (net of any earlier gift refunds), then each
        # non-gift method up to what was collected by that method.
        # A voided/expired card cannot be re-credited usefully, so
        # that share falls through to cash last.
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
            for row in rows:
                if remaining_refund == 0:
                    break
                if row["net"] <= 0:
                    continue
                card = self.store.query_one(
                    "SELECT * FROM gift_cards WHERE code=?",
                    (row["gift_card_code"],))
                if not card or card["voided"] or (
                        card["expires_on"] and parse_date(
                            card["expires_on"], "expires_on")
                        < self.today()):
                    continue
                share = min(remaining_refund, row["net"],
                            card["initial_cents"]
                            - card["balance_cents"])
                if share > 0:
                    gift_refunds.append((card, share))
                    remaining_refund -= share
            for method in ("cash", "card", "bank", "other"):
                if remaining_refund == 0:
                    break
                net = self.store.query_one(
                    "SELECT COALESCE(SUM(amount_cents),0) AS total "
                    "FROM payments WHERE ref_type='sale' AND "
                    "ref_id=? AND kind='charge' AND method=?",
                    (sale_id, method))["total"]
                share = min(remaining_refund, max(0, net))
                if share > 0:
                    method_refunds[method] = share
                    remaining_refund -= share
            if remaining_refund:
                # Only the voided/expired gift-card share can be
                # left; it falls through to cash.
                method_refunds["cash"] = \
                    method_refunds.get("cash", 0) + remaining_refund
                remaining_refund = 0
        cash_refund = method_refunds.get("cash", 0)
        with self.store.transaction() as conn:
            for item, take in allocations:
                conn.execute(
                    "UPDATE sale_items SET returned_quantity="
                    "returned_quantity+? WHERE id=?",
                    (take, item["id"]))
                self._move_stock(conn, item["product_id"], take,
                                 "sale_return", "sale", sale_id)
            for card, share in gift_refunds:
                new_balance = card["balance_cents"] + share
                conn.execute(
                    "UPDATE gift_cards SET balance_cents=? "
                    "WHERE id=?", (new_balance, card["id"]))
                conn.execute(
                    "INSERT INTO gift_ledger(gift_card_id,"
                    "delta_cents,balance_after,reason,ref_type,"
                    "ref_id,created_at) VALUES(?,?,?,"
                    "'refund','sale',?,?)",
                    (card["id"], share, new_balance, sale_id,
                     iso(self.now())))
                conn.execute(
                    "INSERT INTO payments(ref_type,ref_id,kind,"
                    "method,amount_cents,gift_card_code,notes,"
                    "created_at) VALUES('sale',?,'charge',"
                    "'gift_card',?,?,'sale return refund',?)",
                    (sale_id, -share, card["code"], iso(self.now())))
            for method, share in method_refunds.items():
                conn.execute(
                    "INSERT INTO payments(ref_type,ref_id,kind,"
                    "method,amount_cents,notes,created_at) "
                    "VALUES('sale',?,'charge',?,?,'sale return "
                    "refund',?)",
                    (sale_id, method, -share, iso(self.now())))
            total_qty = conn.execute(
                "SELECT COALESCE(SUM(quantity),0),"
                "COALESCE(SUM(returned_quantity),0) FROM sale_items "
                "WHERE sale_id=?", (sale_id,)).fetchone()
            status = "returned" if total_qty[0] == total_qty[1] \
                else "partially_returned"
            conn.execute(
                "UPDATE sales SET status=?, refunded_cents="
                "refunded_cents+? WHERE id=?",
                (status, refund, sale_id))
        result = self.get_sale(sale_id)
        result["refund_cents"] = refund
        result["refund_cash_cents"] = cash_refund
        result["refund_gift_card_cents"] = sum(
            share for _card, share in gift_refunds)
        result["refund_by_method"] = dict(
            method_refunds,
            gift_card=result["refund_gift_card_cents"])
        return result

    # ------------------------------------------------------ payments
    def _paid(self, ref_type, ref_id, kind="charge"):
        row = self.store.query_one(
            "SELECT COALESCE(SUM(amount_cents),0) AS total FROM "
            "payments WHERE ref_type=? AND ref_id=? AND kind=?",
            (ref_type, ref_id, kind))
        return row["total"]

    def _ref_totals(self, ref_type, ref_id):
        """(total_cents, paid_charge, deposit_net, deposit_required)"""
        if ref_type == "rental":
            rental = self.get_rental(ref_id)
            return (rental["total_cents"], rental["paid_cents"],
                    rental["deposit_collected_cents"],
                    rental["deposit_required_cents"], rental)
        if ref_type == "job":
            job = self.get_job(ref_id)
            return (job["total_cents"], job["paid_cents"], 0, 0, job)
        sale = self.get_sale(ref_id)
        return (sale["total_cents"] - sale["returned_value_cents"],
                sale["paid_cents"], 0, 0, sale)

    @_atomic
    def record_payment(self, ref_type, ref_id, amount_cents,
                       method="cash", kind="charge", notes=""):
        require_choice(ref_type, "ref_type", REF_TYPES)
        require_choice(method, "method", PAYMENT_METHODS)
        require_choice(kind, "kind", PAYMENT_KINDS)
        require_cents(amount_cents, "amount_cents", minimum=1)
        if method == "gift_card":
            raise ValidationError(
                "use redeem_gift_card for gift-card payments")
        if kind == "deposit" and ref_type != "rental":
            raise ValidationError(
                "deposits only apply to rentals")
        total, paid, deposit_net, deposit_required, record = \
            self._ref_totals(ref_type, ref_id)
        if ref_type == "rental" and record["status"] == "cancelled":
            raise ConflictError("rental is cancelled")
        if ref_type == "job" and record["status"] == "cancelled":
            raise ConflictError("job is cancelled")
        if ref_type == "sale" and record["status"] in (
                "returned", "cancelled"):
            raise ConflictError("sale is fully returned")
        if kind == "deposit" and record["status"] not in (
                "reserved", "checked_out"):
            # No re-collecting a deposit on a returned rental to
            # release it again in a loop.
            raise ConflictError(
                "a deposit can only be collected on a reserved or "
                "checked-out rental")
        if kind == "charge":
            if paid + amount_cents > total:
                raise ConflictError(
                    f"overpayment: balance is {total - paid} cents")
        else:
            if deposit_net + amount_cents > deposit_required:
                raise ConflictError(
                    "deposit overpayment: only "
                    f"{deposit_required - deposit_net} cents due")
        with self.store.transaction() as conn:
            # Re-check inside the write transaction so concurrent
            # payments can never over-collect.
            held = conn.execute(
                "SELECT COALESCE(SUM(amount_cents),0) FROM payments "
                "WHERE ref_type=? AND ref_id=? AND kind=?",
                (ref_type, ref_id, kind)).fetchone()[0]
            limit = total if kind == "charge" else deposit_required
            if held + amount_cents > limit:
                raise ConflictError(
                    f"overpayment: balance is {limit - held} cents")
            cur = conn.execute(
                "INSERT INTO payments(ref_type,ref_id,kind,method,"
                "amount_cents,notes,created_at) VALUES(?,?,?,?,?,?,?)",
                (ref_type, ref_id, kind, method, amount_cents,
                 optional_text(notes, "notes"), iso(self.now())))
            pid = cur.lastrowid
        return self._get("payments", pid, "payment")

    @_atomic
    def refund_payment(self, ref_type, ref_id, amount_cents,
                       method="cash", kind="charge", notes=""):
        require_choice(ref_type, "ref_type", REF_TYPES)
        require_choice(method, "method", PAYMENT_METHODS)
        require_choice(kind, "kind", PAYMENT_KINDS)
        require_cents(amount_cents, "amount_cents", minimum=1)
        if method == "gift_card":
            raise ValidationError(
                "gift-card payments are refunded back to the card "
                "via refund_to_gift_card")
        if kind == "deposit" and ref_type != "rental":
            raise ValidationError(
                "deposits only apply to rentals")
        if optional_text(notes, "notes") == "sale return refund":
            # Reserved for return_sale_items, so a backup can tie
            # sales.refunded_cents to those payment rows exactly.
            raise ValidationError(
                "payment note 'sale return refund' is reserved")
        total, paid, deposit_net, deposit_required, record = \
            self._ref_totals(ref_type, ref_id)
        # A refund goes back by the original tender: it can never
        # exceed the net collected by that same method.
        held = self.store.query_one(
            "SELECT COALESCE(SUM(amount_cents),0) AS total "
            "FROM payments WHERE ref_type=? AND ref_id=? AND "
            "kind=? AND method=?",
            (ref_type, ref_id, kind, method))["total"]
        if kind == "deposit":
            # Mid-rental the deposit is the shop's security, and
            # after return it leaves only via release_deposit
            # (which deducts any unpaid balance first).  A plain
            # deposit refund is only for unwinding a reservation.
            if record["status"] != "reserved":
                raise ConflictError(
                    "a deposit can be refunded directly only "
                    "before checkout; after return use "
                    "release_deposit")
            held = min(held, deposit_net)
        else:
            if method == "cash":
                # Money paid by a gift card that has since expired
                # or been voided cannot go back to the card, so --
                # exactly as in a sale return -- that share falls
                # through to a cash refund.  An active card's money
                # can never be cashed out.
                rows = self.store.query(
                    "SELECT p.gift_card_code, "
                    "SUM(p.amount_cents) AS net FROM payments p "
                    "JOIN gift_cards g "
                    "ON g.code=p.gift_card_code "
                    "WHERE p.ref_type=? AND p.ref_id=? AND "
                    "p.kind='charge' AND p.method='gift_card' AND "
                    "(g.voided=1 OR (g.expires_on IS NOT NULL AND "
                    "g.expires_on<?)) "
                    "GROUP BY p.gift_card_code",
                    (ref_type, ref_id, self.today().isoformat()))
                held += sum(max(0, row["net"]) for row in rows)
            held = min(held, paid)
        if amount_cents > held:
            raise ConflictError(
                f"cannot refund {amount_cents}; only {held} cents "
                "held")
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
        if ref_type:
            require_choice(ref_type, "ref_type", REF_TYPES)
            sql += " AND ref_type=?"
            params.append(ref_type)
        if ref_id:
            sql += " AND ref_id=?"
            params.append(ref_id)
        return self.store.query(sql + " ORDER BY id", params)

    # ---------------------------------------------------- gift cards
    @_atomic
    def issue_gift_card(self, amount_cents, code=None,
                        expires_on=None):
        require_cents(amount_cents, "amount_cents", minimum=1)
        issued = self.today()
        if expires_on is not None:
            expires = parse_date(expires_on, "expires_on")
            if expires < issued:
                raise ValidationError(
                    "expires_on cannot be before the issue date")
        else:
            days = self._setting_int("gift_card_expiry_days")
            expires = issued + timedelta(days=days) if days else None
        if code is not None:
            code = normalize_code(code, "code")
            if self.store.query_one(
                    "SELECT id FROM gift_cards WHERE code=?", (code,)):
                raise ConflictError(f"gift card {code} already exists")
        with self.store.transaction() as conn:
            if code is None:
                # Skip counter values a custom code already took.
                while True:
                    code = "GIFT-%06d" % self.store.next_counter(
                        conn, "gift_card")
                    if not conn.execute(
                            "SELECT id FROM gift_cards WHERE code=?",
                            (code,)).fetchone():
                        break
            cur = conn.execute(
                "INSERT INTO gift_cards(code,initial_cents,"
                "balance_cents,issued_on,expires_on,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (code, amount_cents, amount_cents, issued.isoformat(),
                 expires.isoformat() if expires else None,
                 iso(self.now())))
            gid = cur.lastrowid
            conn.execute(
                "INSERT INTO gift_ledger(gift_card_id,delta_cents,"
                "balance_after,reason,created_at) "
                "VALUES(?,?,?,'issue',?)",
                (gid, amount_cents, amount_cents, iso(self.now())))
        return self.get_gift_card(code)

    def get_gift_card(self, code):
        row = self.store.query_one(
            "SELECT * FROM gift_cards WHERE code=?",
            (normalize_code(code, "code"),))
        if not row:
            raise NotFoundError(f"gift card {code} not found")
        row["expired"] = bool(
            row["expires_on"] and parse_date(row["expires_on"],
                                             "expires_on")
            < self.today())
        return row

    def list_gift_cards(self):
        return self.store.query(
            "SELECT * FROM gift_cards ORDER BY code")

    @_atomic
    def void_gift_card(self, code, reason):
        card = self.get_gift_card(code)
        reason = require_text(reason, "reason")
        if card["voided"]:
            raise ConflictError("gift card is already void")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE gift_cards SET voided=1, void_reason=?,"
                "balance_cents=0 WHERE id=?", (reason, card["id"]))
            conn.execute(
                "INSERT INTO gift_ledger(gift_card_id,delta_cents,"
                "balance_after,reason,created_at) "
                "VALUES(?,?,0,'void',?)",
                (card["id"], -card["balance_cents"], iso(self.now())))
        return self.get_gift_card(code)

    @_atomic
    def redeem_gift_card(self, code, ref_type, ref_id, amount_cents):
        require_choice(ref_type, "ref_type", REF_TYPES)
        require_cents(amount_cents, "amount_cents", minimum=1)
        card = self.get_gift_card(code)
        if card["voided"]:
            raise ConflictError("gift card is void")
        if card["expired"]:
            raise ConflictError("gift card has expired")
        if amount_cents > card["balance_cents"]:
            raise ConflictError(
                f"gift card balance is {card['balance_cents']} cents")
        total, paid, _dn, _dr, record = self._ref_totals(ref_type,
                                                         ref_id)
        if record["status"] == "cancelled":
            raise ConflictError(f"{ref_type} is cancelled")
        if ref_type == "sale" and record["status"] == "returned":
            raise ConflictError("sale is fully returned")
        if paid + amount_cents > total:
            raise ConflictError(
                f"overpayment: balance is {total - paid} cents")
        with self.store.transaction() as conn:
            # Re-check inside the transaction (concurrent redeem)
            # and derive the new balance from the fresh row, never
            # from a stale precomputed value.
            fresh = conn.execute(
                "SELECT balance_cents, voided FROM gift_cards "
                "WHERE id=?", (card["id"],)).fetchone()
            if fresh[1] or amount_cents > fresh[0]:
                raise ConflictError("gift card balance changed")
            new_balance = fresh[0] - amount_cents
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
                "amount_cents,gift_card_code,created_at) "
                "VALUES(?,?,'charge','gift_card',?,?,?)",
                (ref_type, ref_id, amount_cents, card["code"],
                 iso(self.now())))
            pid = cur.lastrowid
        return self._get("payments", pid, "payment")

    @_atomic
    def refund_to_gift_card(self, code, ref_type, ref_id,
                            amount_cents):
        require_choice(ref_type, "ref_type", REF_TYPES)
        require_cents(amount_cents, "amount_cents", minimum=1)
        card = self.get_gift_card(code)
        if card["voided"]:
            raise ConflictError("gift card is void")
        if card["expired"]:
            # Re-crediting an expired card would trap the value
            # (unredeemable, excluded from liability).  Like a
            # sale return, that share falls through to cash via
            # refund_payment(method='cash').
            raise ConflictError(
                "gift card has expired; refund that share in cash "
                "via refund_payment instead")
        self._ref_totals(ref_type, ref_id)  # record must exist
        # Only money actually paid from this card (net of earlier
        # gift refunds, including sale-return refunds to the card)
        # can go back.
        row = self.store.query_one(
            "SELECT COALESCE(SUM(amount_cents),0) AS total FROM "
            "payments WHERE ref_type=? AND ref_id=? AND "
            "kind='charge' AND method='gift_card' AND "
            "gift_card_code=?",
            (ref_type, ref_id, card["code"]))
        if amount_cents > row["total"]:
            raise ConflictError(
                "cannot refund more than was paid from this card")
        with self.store.transaction() as conn:
            fresh = conn.execute(
                "SELECT balance_cents, initial_cents, voided FROM "
                "gift_cards WHERE id=?", (card["id"],)).fetchone()
            if fresh[2]:
                raise ConflictError("gift card is void")
            new_balance = fresh[0] + amount_cents
            if new_balance > fresh[1]:
                raise ConflictError(
                    "refund would exceed the card's initial value")
            conn.execute(
                "UPDATE gift_cards SET balance_cents=? WHERE id=?",
                (new_balance, card["id"]))
            conn.execute(
                "INSERT INTO gift_ledger(gift_card_id,delta_cents,"
                "balance_after,reason,ref_type,ref_id,created_at) "
                "VALUES(?,?,?,'refund',?,?,?)",
                (card["id"], amount_cents, new_balance, ref_type,
                 ref_id, iso(self.now())))
            cur = conn.execute(
                "INSERT INTO payments(ref_type,ref_id,kind,method,"
                "amount_cents,gift_card_code,notes,created_at) "
                "VALUES(?,?,'charge','gift_card',?,?,'gift card "
                "refund',?)",
                (ref_type, ref_id, -amount_cents, card["code"],
                 iso(self.now())))
            pid = cur.lastrowid
        return self._get("payments", pid, "payment")

    # ------------------------------------------------------ invoices
    @_atomic
    def create_invoice(self, ref_type, ref_id):
        """Sequential numbering; a voided number is never reused.
        One live invoice per record -- void it to reissue.  The
        line items and the header (shop name, currency symbol,
        customer name) are snapshotted at issuance, so later late
        fees, damage, added parts, returns or renames never
        rewrite an issued invoice.  Cancelled records and fully
        returned sales cannot be invoiced."""
        require_choice(ref_type, "ref_type", REF_TYPES)
        existing = self.store.query_one(
            "SELECT * FROM invoices WHERE ref_type=? AND ref_id=? "
            "AND status='issued'", (ref_type, ref_id))
        if existing:
            raise ConflictError(
                f"invoice {existing['number']} already issued for "
                "this record; void it before reissuing")
        snapshot_lines = []
        returns_cents = 0
        if ref_type == "rental":
            record = self.get_rental(ref_id)
            subtotal = record["subtotal_cents"] \
                + record["late_fee_cents"] + record["damage_cents"]
            discount, tax_bps = record["discount_cents"], \
                record["tax_bps"]
            tax, total = record["tax_cents"], record["total_cents"]
            customer_id = record["customer_id"]
            for item in record["items"]:
                snapshot_lines.append({
                    "label": f"{item['asset_code']} "
                             f"{item['equip_type']} "
                             f"{item['rate_plan']} x{item['units']}",
                    "amount_cents": item["line_total_cents"]})
            if record["late_fee_cents"]:
                snapshot_lines.append({
                    "label": "Late fee",
                    "amount_cents": record["late_fee_cents"]})
            if record["damage_cents"]:
                snapshot_lines.append({
                    "label": "Damage",
                    "amount_cents": record["damage_cents"]})
        elif ref_type == "job":
            record = self.get_job(ref_id)
            subtotal = record["services_cents"] \
                + record["parts_cents"] + record["rush_fee_cents"]
            discount, tax_bps = record["discount_cents"], \
                record["tax_bps"]
            tax, total = record["tax_cents"], record["total_cents"]
            customer_id = record["customer_id"]
            for svc in record["services"]:
                snapshot_lines.append({
                    "label": f"{svc['description']} "
                             f"x{svc['quantity']}",
                    "amount_cents": svc["line_total_cents"]})
            for part in record["parts"]:
                snapshot_lines.append({
                    "label": f"{part['description']} "
                             f"x{part['quantity']}",
                    "amount_cents": part["line_total_cents"]})
            if record["rush_fee_cents"]:
                snapshot_lines.append({
                    "label": "Rush fee",
                    "amount_cents": record["rush_fee_cents"]})
        else:
            record = self.get_sale(ref_id)
            # Invoice only the goods the customer kept: subtotal,
            # discount and tax are the kept shares, so
            # subtotal - discount + tax == total exactly and the
            # snapshot lines sum to the subtotal.
            kept_gross = record["subtotal_cents"] \
                - record["gross_returned_cents"]
            total = record["total_cents"] \
                - record["returned_value_cents"]
            subtotal = kept_gross
            tax_bps = record["tax_bps"]
            tax = _proportional(record["tax_cents"], kept_gross,
                                record["subtotal_cents"])
            discount = kept_gross + tax - total
            if discount < 0:
                discount = 0
                tax = total - kept_gross
            elif discount > record["discount_cents"]:
                discount = record["discount_cents"]
                tax = total - kept_gross + discount
            if tax < 0:  # rounding edge: keep identity, tax >= 0
                tax = 0
                discount = kept_gross - total
            customer_id = record["customer_id"]
            for item in record["items"]:
                kept_qty = item["quantity"] \
                    - item["returned_quantity"]
                if kept_qty:
                    snapshot_lines.append({
                        "label": f"{item['description']} "
                                 f"x{kept_qty}",
                        "amount_cents": kept_qty
                        * item["unit_price_cents"]})
                if item["returned_quantity"]:
                    snapshot_lines.append({
                        "label": f"Returned: {item['description']} "
                                 f"x{item['returned_quantity']} "
                                 "(not charged)",
                        "amount_cents": 0})
        if record["status"] == "cancelled":
            raise ConflictError(
                f"a cancelled {ref_type} cannot be invoiced")
        if ref_type == "sale" and record["status"] == "returned":
            raise ConflictError(
                "a fully returned sale cannot be invoiced")
        settings = self.settings()
        header = {
            "shop_name": settings.get("shop_name",
                                      "SkiDesk Pro Shop"),
            "currency_symbol": settings.get("currency_symbol",
                                            "$"),
            "customer_name": self.get_customer(customer_id)["name"]
            if customer_id else None,
        }
        lines_json = json.dumps(
            {"lines": snapshot_lines,
             "returns_cents": returns_cents,
             "header": header},
            ensure_ascii=False)
        with self.store.transaction() as conn:
            number = "INV-%06d" % self.store.next_counter(conn,
                                                          "invoice")
            cur = conn.execute(
                "INSERT INTO invoices(number,ref_type,ref_id,"
                "customer_id,subtotal_cents,discount_cents,tax_bps,"
                "tax_cents,total_cents,status,issued_at,lines_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,'issued',?,?)",
                (number, ref_type, ref_id, customer_id, subtotal,
                 discount, tax_bps, tax, total, iso(self.now()),
                 lines_json))
            iid = cur.lastrowid
        return self._get("invoices", iid, "invoice")

    def get_invoice(self, invoice_id):
        return self._get("invoices", invoice_id, "invoice")

    def find_invoice(self, number):
        row = self.store.query_one(
            "SELECT * FROM invoices WHERE number=?",
            (normalize_code(number, "number"),))
        if not row:
            raise NotFoundError(f"invoice {number} not found")
        return row

    def list_invoices(self, status=None):
        sql = "SELECT * FROM invoices WHERE 1=1"
        params = []
        if status:
            sql += " AND status=?"
            params.append(status)
        return self.store.query(sql + " ORDER BY number", params)

    @_atomic
    def void_invoice(self, invoice_id, reason):
        invoice = self.get_invoice(invoice_id)
        reason = require_text(reason, "reason")
        if invoice["status"] == "void":
            raise ConflictError("invoice is already void")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE invoices SET status='void', void_reason=?,"
                "voided_at=? WHERE id=?",
                (reason, iso(self.now()), invoice_id))
        return self.get_invoice(invoice_id)

    def invoice_text(self, invoice_id):
        """Plain-text receipt/invoice, ready to print or email.
        Renders only the snapshot taken at issuance (plus stored
        totals), so the printed lines always sum to the total."""
        invoice = self.get_invoice(invoice_id)
        settings = self.settings()

        def clean(text):
            # A name/label must never forge extra invoice lines.
            return "".join(ch if ord(ch) >= 32 and ord(ch) != 127
                           else " " for ch in str(text))

        snapshot = {"lines": [], "returns_cents": 0}
        try:
            parsed = json.loads(invoice.get("lines_json") or "{}")
            if isinstance(parsed, dict):
                snapshot = parsed
            elif isinstance(parsed, list):
                snapshot = {"lines": parsed, "returns_cents": 0}
        except (ValueError, TypeError):
            pass
        # Header snapshot taken at issuance; invoices issued
        # before it existed fall back to current values.
        header = snapshot.get("header") \
            if isinstance(snapshot.get("header"), dict) else {}
        symbol = header.get("currency_symbol") \
            or settings.get("currency_symbol", "$")
        lines = [clean(header.get("shop_name")
                       or settings.get("shop_name",
                                       "SkiDesk Pro Shop")),
                 f"Invoice {invoice['number']}",
                 f"Issued: {invoice['issued_at'][:10]}",
                 f"Reference: {invoice['ref_type']} "
                 f"#{invoice['ref_id']}"]
        customer_name = header.get("customer_name")
        if customer_name:
            lines.append(f"Customer: {clean(customer_name)}")
        elif invoice["customer_id"]:
            customer = self.get_customer(invoice["customer_id"])
            lines.append(f"Customer: {clean(customer['name'])}")
        lines.append("-" * 40)
        for entry in snapshot.get("lines", []):
            lines.append(
                f"{clean(entry['label'])}: "
                f"{format_money(entry['amount_cents'], symbol)}")
        lines.append("-" * 40)
        lines.append("Subtotal: " + format_money(
            invoice["subtotal_cents"], symbol))
        if invoice["discount_cents"]:
            lines.append("Discount: -" + format_money(
                invoice["discount_cents"], symbol))
        lines.append(
            f"Tax ({invoice['tax_bps'] / 100:g}%): "
            + format_money(invoice["tax_cents"], symbol))
        returns_cents = snapshot.get("returns_cents", 0)
        if returns_cents:
            lines.append("Less returns: -" + format_money(
                returns_cents, symbol))
        lines.append("TOTAL: " + format_money(invoice["total_cents"],
                                              symbol))
        if invoice["status"] == "void":
            lines.append(
                f"*** VOID: {clean(invoice['void_reason'])} ***")
        return "\n".join(lines) + "\n"

    # ---------------------------------------------------------- demo
    @_atomic
    def seed_demo(self, data=None):
        """Load demo data (dict as in examples/demo-data.json).
        No-op when customers already exist."""
        if self.list_customers():
            return {"seeded": False, "reason": "database not empty"}
        data = data or {}
        if data.get("settings"):
            for key, value in data["settings"].items():
                self.set_setting(key, value)
        customers = {}
        for entry in data.get("customers", []):
            key = entry.pop("key", entry["name"])
            customers[key] = self.add_customer(**entry)
        staff = {}
        for entry in data.get("staff", []):
            key = entry.pop("key", entry["name"])
            staff[key] = self.add_staff(**entry)
        equipment = {}
        for entry in data.get("equipment", []):
            equipment[entry["asset_code"]] = self.add_equipment(
                **entry)
        if data.get("seed_service_catalog", True):
            self.seed_service_catalog()
        for entry in data.get("services", []):
            self.add_service(**entry)
        products = {}
        for entry in data.get("products", []):
            products[entry["sku"]] = self.add_product(**entry)
        rentals = []
        for entry in data.get("rentals", []):
            items = [{"equipment_id": equipment[i["asset_code"]]["id"],
                      "rate_plan": i.get("rate_plan", "day")}
                     for i in entry["items"]]
            start = self.now() + timedelta(
                hours=entry.get("start_offset_hours", 0))
            end = start + timedelta(hours=entry.get("hours", 24))
            rental = self.create_rental(
                customers[entry["customer"]]["id"], items, start, end)
            if entry.get("collect_deposit") and \
                    rental["deposit_required_cents"]:
                self.record_payment(
                    "rental", rental["id"],
                    rental["deposit_required_cents"], kind="deposit",
                    method="card")
            if entry.get("checkout"):
                rental = self.checkout_rental(rental["id"])
            rentals.append(rental)
        jobs = []
        for entry in data.get("jobs", []):
            job = self.create_job(
                customer_id=customers[entry["customer"]]["id"]
                if entry.get("customer") else None,
                equipment_id=equipment[entry["asset_code"]]["id"]
                if entry.get("asset_code") else None,
                customer_equipment=entry.get("customer_equipment", ""),
                services=entry.get("services", []),
                parts=entry.get("parts", []),
                technician_id=staff[entry["technician"]]["id"]
                if entry.get("technician") else None,
                promised_on=(self.today() + timedelta(
                    days=entry["promised_in_days"])).isoformat()
                if "promised_in_days" in entry else None)
            jobs.append(job)
        return {"seeded": True, "customers": len(customers),
                "staff": len(staff), "equipment": len(equipment),
                "products": len(products), "rentals": len(rentals),
                "jobs": len(jobs)}
