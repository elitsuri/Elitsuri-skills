"""Service layer for BikeDesk Pro.

Every mutation runs in one BEGIN IMMEDIATE transaction under the
store lock; a rejected operation rolls back completely.  Money is
integer cents, currencies are never mixed or converted, and the
guarded job pipeline (estimate approval, deposit gate, QC epoch
gate) is enforced here, not in the CLI.
"""
from __future__ import annotations

import hashlib
import json
from datetime import timedelta

from .domain import (
    ASSIGNMENT_STAGES, BIKE_STATUSES, BIKE_TYPES, CLAIM_KINDS,
    CONDITION_GRADES, DEFAULT_SETTINGS, EXPENSE_CATEGORIES,
    EXTERNAL_METHODS, JOB_KINDS, OPEN_JOB_STATUSES, PART_CATEGORIES,
    PAYMENT_METHODS, PRICING_MODES, REMINDER_KINDS, STAFF_ROLES,
    TRANSITIONS, WARNING_CHANNELS, add_days, bps_of, check_no_unknown,
    normalize_identifier, optional_date, optional_text, parse_date,
    percent_ceil, phones_match, require_bool, require_cents,
    require_enum, require_int, require_text, round_half_up,
    shop_timezone, utc_now, validate_code, validate_currency,
    validate_email, validate_phone, validate_photo_refs,
    validate_setting, vat_split,
)
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


def _fingerprint(operation, params):
    blob = json.dumps({"op": operation, "params": params},
                      sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


class BikeService:
    def __init__(self, db_path="bikedesk.db", clock=None):
        self.store = Store(db_path)
        self.clock = clock

    def close(self):
        self.store.close()

    # -- time ------------------------------------------------------
    def _tz(self):
        return shop_timezone(self.store.setting("timezone", "UTC"))

    def now(self):
        return utc_now(self.clock).astimezone(self._tz())

    def today(self):
        return self.now().date()

    def _now_iso(self):
        return self.now().isoformat(timespec="seconds")

    def _check_as_of(self, as_of, field="as_of"):
        """Parse an as_of date; a future as_of is always rejected.

        A future date must never invent storage fees, expire gift
        cards, mark a bike unclaimed or pull future payroll in.
        """
        day = parse_date(as_of, field) if as_of else self.today()
        if day > self.today():
            raise ValidationError(f"{field} cannot be in the future")
        return day

    def _check_event_day(self, as_of, field="as_of"):
        """Date of a state-changing event (ready, delivered, warned,
        unclaimed, disposed, diagnosed): it happens today.

        A backdated event date would invent storage fees and void
        the disposal notice/warning/grace protection for a
        customer's bike, so an explicit past date is rejected just
        like a future one.  Computation dates that only look
        backwards (storage accrual, reports, gift expiry) keep using
        _check_as_of and may be in the past.
        """
        day = self._check_as_of(as_of, field)
        if day != self.today():
            raise ValidationError(
                f"{field} cannot be backdated; the event is recorded "
                "on the day it happens")
        return day

    # -- settings --------------------------------------------------
    def settings(self):
        result = {}
        for key in DEFAULT_SETTINGS:
            result[key] = self.store.setting(key, DEFAULT_SETTINGS[key])
        return result

    def _setting_int(self, key):
        return int(self.store.setting(key, DEFAULT_SETTINGS[key]))

    def update_settings(self, **fields):
        check_no_unknown(fields, DEFAULT_SETTINGS, "settings")
        if not fields:
            raise ValidationError("no settings supplied")
        validated = {k: validate_setting(k, v) for k, v in fields.items()}
        with self.store.transaction():
            for key, value in validated.items():
                self.store.set_setting(key, value)
        return self.settings()

    # -- generic helpers -------------------------------------------
    def _get(self, table, row_id, label):
        require_int(row_id, f"{label}_id", 1)
        row = self.store.get(table, row_id)
        if row is None:
            raise NotFoundError(f"{label} {row_id} not found")
        return row

    def _idem_replay(self, key, operation, params):
        """Return the stored result id for an exact retry, else None.

        Reusing a key for a different operation or different
        parameters is a conflict, never a silent second charge.
        """
        if not key:
            return None
        require_text(key, "idempotency_key", max_len=128)
        existing = self.store.find_one("idempotency_keys", key=key)
        if existing is None:
            return None
        if (existing["operation"] != operation
                or existing["fingerprint"] != _fingerprint(operation,
                                                            params)):
            raise ConflictError(
                "idempotency key already used for a different request")
        return existing["result_id"]

    def _idem_store(self, key, operation, params, result_id):
        if key:
            self.store.insert("idempotency_keys", {
                "key": key, "operation": operation,
                "fingerprint": _fingerprint(operation, params),
                "result_id": result_id, "created_at": self._now_iso()})

    def _check_contact_unique(self, table, phone, email, exclude_id=0):
        for row in self.store.all(table):
            if not row["active"] or row["id"] == exclude_id:
                continue
            if email and row["email"] and row["email"] == email:
                raise ConflictError("email already in use")
            if phone and row["phone"] and phones_match(phone,
                                                       row["phone"]):
                raise ConflictError("phone already in use")

    # -- customers -------------------------------------------------
    def add_customer(self, name, phone="", email="", address="",
                     credit_limit_cents=0, currency=None, notes=""):
        name = require_text(name, "name")
        phone = validate_phone(phone)
        email = validate_email(email)
        if not phone and not email:
            raise ValidationError("a phone or email is required")
        currency = validate_currency(
            currency or self.store.setting("currency", "USD"))
        values = {
            "name": name, "phone": phone, "email": email,
            "address": optional_text(address, "address"),
            "credit_limit_cents": require_cents(
                credit_limit_cents, "credit_limit_cents"),
            "currency": currency,
            "notes": optional_text(notes, "notes"), "active": 1,
            "created_at": self._now_iso(),
        }
        with self.store.transaction():
            self._check_contact_unique("customers", phone, email)
            row_id = self.store.insert("customers", values)
        return self.get_customer(row_id)

    def get_customer(self, customer_id):
        row = self._get("customers", customer_id, "customer")
        row["account_balance_cents"] = self.account_balance(customer_id)
        return row

    def list_customers(self, active_only=True, search=""):
        rows = self.store.all("customers")
        if active_only:
            rows = [r for r in rows if r["active"]]
        if search:
            needle = str(search).lower()
            rows = [r for r in rows if needle in r["name"].lower()
                    or needle in r["email"].lower()
                    or needle in r["phone"].lower()]
        for row in rows:
            row["account_balance_cents"] = self.account_balance(row["id"])
        return rows

    def update_customer(self, customer_id, **fields):
        allowed = {"name", "phone", "email", "address",
                   "credit_limit_cents", "currency", "notes"}
        check_no_unknown(fields, allowed, "customer fields")
        with self.store.transaction():
            row = self._get("customers", customer_id, "customer")
            updates = {}
            if "name" in fields:
                updates["name"] = require_text(fields["name"], "name")
            if "phone" in fields:
                updates["phone"] = validate_phone(fields["phone"])
            if "email" in fields:
                updates["email"] = validate_email(fields["email"])
            if "address" in fields:
                updates["address"] = optional_text(fields["address"],
                                                   "address")
            if "notes" in fields:
                updates["notes"] = optional_text(fields["notes"], "notes")
            if "credit_limit_cents" in fields:
                limit = require_cents(fields["credit_limit_cents"],
                                      "credit_limit_cents")
                if limit < self.account_balance(customer_id):
                    raise ConflictError(
                        "credit limit cannot drop below the account "
                        "balance owed")
                updates["credit_limit_cents"] = limit
            if "currency" in fields:
                currency = validate_currency(fields["currency"])
                if (currency != row["currency"]
                        and self.account_balance(customer_id) != 0):
                    raise ConflictError(
                        "cannot change currency with an account balance")
                updates["currency"] = currency
            phone = updates.get("phone", row["phone"])
            email = updates.get("email", row["email"])
            if not phone and not email:
                raise ValidationError("a phone or email is required")
            self._check_contact_unique("customers", phone, email,
                                       exclude_id=customer_id)
            self.store.update("customers", customer_id, updates)
        return self.get_customer(customer_id)

    def deactivate_customer(self, customer_id):
        with self.store.transaction():
            self._get("customers", customer_id, "customer")
            if self.account_balance(customer_id) > 0:
                raise ConflictError(
                    "customer still owes an account balance")
            for job in self.store.find("jobs", customer_id=customer_id):
                if job["status"] in OPEN_JOB_STATUSES:
                    raise ConflictError("customer has an open job")
            self.store.update("customers", customer_id, {"active": 0})
        return self.get_customer(customer_id)

    def reactivate_customer(self, customer_id):
        with self.store.transaction():
            row = self._get("customers", customer_id, "customer")
            self._check_contact_unique("customers", row["phone"],
                                       row["email"],
                                       exclude_id=customer_id)
            self.store.update("customers", customer_id, {"active": 1})
        return self.get_customer(customer_id)

    def account_balance(self, customer_id):
        """On-account receivable: account payments less refunds and
        settlements, in the customer's own currency."""
        balance = 0
        for payment in self.store.find("payments",
                                       customer_id=customer_id):
            if payment["kind"] == "settlement":
                balance -= payment["amount_cents"]
            elif payment["method"] == "account":
                if payment["kind"] in ("payment", "deposit"):
                    balance += payment["amount_cents"]
                elif payment["kind"] == "refund":
                    balance -= payment["amount_cents"]
        return balance

    def customer_statement(self, customer_id):
        customer = self.get_customer(customer_id)
        jobs = [self._job_view(j) for j in
                self.store.find("jobs", customer_id=customer_id)]
        sales = [self._sale_view(s) for s in
                 self.store.find("sales", customer_id=customer_id)]
        payments = self.store.find("payments", customer_id=customer_id)
        return {"customer": customer, "jobs": jobs, "sales": sales,
                "payments": payments,
                "account_balance_cents":
                    customer["account_balance_cents"]}

    # -- staff -----------------------------------------------------
    def add_staff(self, name, role="mechanic", email="", phone="",
                  hourly_rate_cents=0, piece_rate_cents=0,
                  commission_bps=0, currency=None, certification="",
                  certification_expires_on="", notes=""):
        values = {
            "name": require_text(name, "name"),
            "role": require_enum(role, "role", STAFF_ROLES),
            "email": validate_email(email),
            "phone": validate_phone(phone),
            "hourly_rate_cents": require_cents(hourly_rate_cents,
                                               "hourly_rate_cents"),
            "piece_rate_cents": require_cents(piece_rate_cents,
                                              "piece_rate_cents"),
            "commission_bps": require_int(commission_bps,
                                          "commission_bps", 0, 10000),
            "currency": validate_currency(
                currency or self.store.setting("currency", "USD")),
            "certification": optional_text(certification,
                                           "certification"),
            "certification_expires_on": optional_date(
                certification_expires_on, "certification_expires_on"),
            "notes": optional_text(notes, "notes"), "active": 1,
            "created_at": self._now_iso(),
        }
        with self.store.transaction():
            self._check_contact_unique("staff", values["phone"],
                                       values["email"])
            row_id = self.store.insert("staff", values)
        return self.get_staff(row_id)

    def get_staff(self, staff_id):
        return self._get("staff", staff_id, "staff")

    def list_staff(self, active_only=True):
        rows = self.store.all("staff")
        return [r for r in rows if r["active"]] if active_only else rows

    def update_staff(self, staff_id, **fields):
        allowed = {"name", "role", "email", "phone",
                   "hourly_rate_cents", "piece_rate_cents",
                   "commission_bps", "currency", "certification",
                   "certification_expires_on", "notes"}
        check_no_unknown(fields, allowed, "staff fields")
        with self.store.transaction():
            row = self._get("staff", staff_id, "staff")
            updates = {}
            for key, value in fields.items():
                if key == "name":
                    updates[key] = require_text(value, "name")
                elif key == "role":
                    updates[key] = require_enum(value, "role", STAFF_ROLES)
                elif key == "email":
                    updates[key] = validate_email(value)
                elif key == "phone":
                    updates[key] = validate_phone(value)
                elif key in ("hourly_rate_cents", "piece_rate_cents"):
                    updates[key] = require_cents(value, key)
                elif key == "commission_bps":
                    updates[key] = require_int(value, key, 0, 10000)
                elif key == "currency":
                    updates[key] = validate_currency(value)
                elif key == "certification_expires_on":
                    updates[key] = optional_date(value, key)
                else:
                    updates[key] = optional_text(value, key)
            self._check_contact_unique(
                "staff", updates.get("phone", row["phone"]),
                updates.get("email", row["email"]), exclude_id=staff_id)
            self.store.update("staff", staff_id, updates)
        return self.get_staff(staff_id)

    def deactivate_staff(self, staff_id):
        with self.store.transaction():
            self._get("staff", staff_id, "staff")
            for row in self.store.find("assignments", staff_id=staff_id):
                if row["status"] == "in_progress":
                    raise ConflictError(
                        "staff member has work in progress")
            self.store.update("staff", staff_id, {"active": 0})
        return self.get_staff(staff_id)

    def reactivate_staff(self, staff_id):
        with self.store.transaction():
            row = self._get("staff", staff_id, "staff")
            self._check_contact_unique("staff", row["phone"],
                                       row["email"],
                                       exclude_id=staff_id)
            self.store.update("staff", staff_id, {"active": 1})
        return self.get_staff(staff_id)

    def staff_expiry_warnings(self, as_of=None, within_days=30):
        day = self._check_as_of(as_of)
        require_int(within_days, "within_days", 0, 3650)
        horizon = day + timedelta(days=within_days)
        warnings = []
        for row in self.list_staff():
            expiry = row["certification_expires_on"]
            if expiry and parse_date(expiry) <= horizon:
                warnings.append({
                    "staff_id": row["id"], "name": row["name"],
                    "kind": "certification", "expires_on": expiry,
                    "expired": parse_date(expiry) < day})
        return warnings

    # -- labor catalog ---------------------------------------------
    def add_labor(self, code, name, job_kind="general_repair",
                  pricing="flat", flat_cents=0, hourly_cents=0,
                  default_minutes=60, currency=None, notes=""):
        code = validate_code(code, "code")
        pricing = require_enum(pricing, "pricing", PRICING_MODES)
        flat_cents = require_cents(flat_cents, "flat_cents")
        hourly_cents = require_cents(hourly_cents, "hourly_cents")
        if pricing == "flat" and flat_cents <= 0:
            raise ValidationError("flat labor needs a positive flat price")
        if pricing == "hourly" and hourly_cents <= 0:
            raise ValidationError(
                "hourly labor needs a positive hourly rate")
        values = {
            "code": code, "name": require_text(name, "name"),
            "job_kind": require_enum(job_kind, "job_kind", JOB_KINDS),
            "pricing": pricing, "flat_cents": flat_cents,
            "hourly_cents": hourly_cents,
            "default_minutes": require_int(default_minutes,
                                           "default_minutes", 0, 100000),
            "currency": validate_currency(
                currency or self.store.setting("currency", "USD")),
            "notes": optional_text(notes, "notes"), "active": 1,
            "created_at": self._now_iso(),
        }
        with self.store.transaction():
            if self.store.is_retired("labor_code", code):
                raise ConflictError("labor code was retired; never reused")
            for row in self.store.all("labor_catalog"):
                if normalize_identifier(row["code"]) == \
                        normalize_identifier(code):
                    raise ConflictError("labor code already exists")
            row_id = self.store.insert("labor_catalog", values)
        return self.get_labor(row_id)

    def get_labor(self, labor_id):
        return self._get("labor_catalog", labor_id, "labor")

    def get_labor_by_code(self, code):
        row = self.store.find_one("labor_catalog", code=code)
        if row is None:
            raise NotFoundError(f"labor code {code} not found")
        return row

    def list_labor(self, active_only=True):
        rows = self.store.all("labor_catalog")
        return [r for r in rows if r["active"]] if active_only else rows

    def update_labor(self, labor_id, **fields):
        allowed = {"name", "job_kind", "pricing", "flat_cents",
                   "hourly_cents", "default_minutes", "currency",
                   "notes"}
        check_no_unknown(fields, allowed, "labor fields")
        with self.store.transaction():
            row = self._get("labor_catalog", labor_id, "labor")
            updates = {}
            for key, value in fields.items():
                if key == "name":
                    updates[key] = require_text(value, "name")
                elif key == "job_kind":
                    updates[key] = require_enum(value, key, JOB_KINDS)
                elif key == "pricing":
                    updates[key] = require_enum(value, key, PRICING_MODES)
                elif key in ("flat_cents", "hourly_cents"):
                    updates[key] = require_cents(value, key)
                elif key == "default_minutes":
                    updates[key] = require_int(value, key, 0, 100000)
                elif key == "currency":
                    updates[key] = validate_currency(value)
                else:
                    updates[key] = optional_text(value, key)
            merged = {**row, **updates}
            if merged["pricing"] == "flat" and merged["flat_cents"] <= 0:
                raise ValidationError("flat labor needs a positive price")
            if (merged["pricing"] == "hourly"
                    and merged["hourly_cents"] <= 0):
                raise ValidationError("hourly labor needs a positive rate")
            self.store.update("labor_catalog", labor_id, updates)
        return self.get_labor(labor_id)

    def deactivate_labor(self, labor_id):
        with self.store.transaction():
            row = self._get("labor_catalog", labor_id, "labor")
            self.store.update("labor_catalog", labor_id, {"active": 0})
            self.store.retire_identifier("labor_code", row["code"])
        return self.get_labor(labor_id)

    # -- parts inventory -------------------------------------------
    def add_part(self, sku, name, category="other", stock=0,
                 reorder_point=0, cost_cents=0, price_cents=0,
                 currency=None, supplier="", notes=""):
        sku = validate_code(sku, "sku")
        stock = require_int(stock, "stock", 0, 10**9)
        values = {
            "sku": sku, "name": require_text(name, "name"),
            "category": require_enum(category, "category",
                                     PART_CATEGORIES),
            "stock": stock,
            "reorder_point": require_int(reorder_point,
                                         "reorder_point", 0, 10**9),
            "cost_cents": require_cents(cost_cents, "cost_cents"),
            "price_cents": require_cents(price_cents, "price_cents"),
            "currency": validate_currency(
                currency or self.store.setting("currency", "USD")),
            "supplier": optional_text(supplier, "supplier"),
            "notes": optional_text(notes, "notes"), "active": 1,
            "created_at": self._now_iso(),
        }
        with self.store.transaction():
            if self.store.is_retired("sku", sku):
                raise ConflictError("SKU was retired; never reused")
            for row in self.store.all("parts"):
                if normalize_identifier(row["sku"]) == \
                        normalize_identifier(sku):
                    raise ConflictError("SKU already exists")
            values["stock"] = 0
            row_id = self.store.insert("parts", values)
            if stock:
                self._stock_move(row_id, stock, "opening", "", 0,
                                 "opening stock")
        return self.get_part(row_id)

    def get_part(self, part_id):
        return self._get("parts", part_id, "part")

    def get_part_by_sku(self, sku):
        row = self.store.find_one("parts", sku=sku)
        if row is None:
            raise NotFoundError(f"part SKU {sku} not found")
        return row

    def list_parts(self, active_only=True, category=""):
        rows = self.store.all("parts")
        if active_only:
            rows = [r for r in rows if r["active"]]
        if category:
            require_enum(category, "category", PART_CATEGORIES)
            rows = [r for r in rows if r["category"] == category]
        return rows

    def update_part(self, part_id, **fields):
        allowed = {"name", "category", "reorder_point", "cost_cents",
                   "price_cents", "currency", "supplier", "notes"}
        check_no_unknown(fields, allowed, "part fields")
        with self.store.transaction():
            self._get("parts", part_id, "part")
            updates = {}
            for key, value in fields.items():
                if key == "name":
                    updates[key] = require_text(value, "name")
                elif key == "category":
                    updates[key] = require_enum(value, key,
                                                PART_CATEGORIES)
                elif key == "reorder_point":
                    updates[key] = require_int(value, key, 0, 10**9)
                elif key in ("cost_cents", "price_cents"):
                    updates[key] = require_cents(value, key)
                elif key == "currency":
                    updates[key] = validate_currency(value)
                else:
                    updates[key] = optional_text(value, key)
            self.store.update("parts", part_id, updates)
        return self.get_part(part_id)

    def deactivate_part(self, part_id):
        with self.store.transaction():
            row = self._get("parts", part_id, "part")
            self.store.update("parts", part_id, {"active": 0})
            self.store.retire_identifier("sku", row["sku"])
        return self.get_part(part_id)

    def _stock_move(self, part_id, delta, reason, ref_type, ref_id,
                    notes=""):
        part = self._get("parts", part_id, "part")
        balance = part["stock"] + delta
        if balance < 0:
            raise ConflictError(
                f"insufficient stock for {part['sku']}: "
                f"{part['stock']} available, {-delta} requested")
        self.store.update("parts", part_id, {"stock": balance})
        return self.store.insert("stock_moves", {
            "part_id": part_id, "delta": delta,
            "balance_after": balance, "reason": reason,
            "ref_type": ref_type, "ref_id": ref_id,
            "notes": optional_text(notes, "notes"),
            "created_at": self._now_iso()})

    def receive_stock(self, part_id, quantity, notes="",
                      idempotency_key=""):
        quantity = require_int(quantity, "quantity", 1, 10**9)
        params = {"part_id": part_id, "quantity": quantity,
                  "notes": notes or ""}
        with self.store.transaction():
            replay = self._idem_replay(idempotency_key, "receive_stock",
                                       params)
            if replay is not None:
                return self.get_part(part_id)
            self._get("parts", part_id, "part")
            move_id = self._stock_move(part_id, quantity, "receive",
                                       "", 0, notes)
            self._idem_store(idempotency_key, "receive_stock", params,
                             move_id)
        return self.get_part(part_id)

    def adjust_stock(self, part_id, delta, reason="adjust", notes=""):
        delta = require_int(delta, "delta", -10**9, 10**9)
        if delta == 0:
            raise ValidationError("delta cannot be zero")
        require_enum(reason, "reason", ("adjust", "waste", "receive"))
        if reason == "waste" and delta > 0:
            raise ValidationError("waste must reduce stock")
        with self.store.transaction():
            self._stock_move(part_id, delta, reason, "", 0, notes)
        return self.get_part(part_id)

    def stock_moves(self, part_id=0):
        if part_id:
            self._get("parts", part_id, "part")
            return self.store.find("stock_moves", part_id=part_id)
        return self.store.all("stock_moves")

    def low_stock(self):
        return [p for p in self.list_parts()
                if p["stock"] <= p["reorder_point"]]

    # -- bikes -----------------------------------------------------
    def add_bike(self, customer_id=0, serial_number="", brand="",
                 model="", bike_type="hybrid", frame_size_cm_x10=0,
                 wheel_size="", color="", model_year=0,
                 declared_value_cents=0, currency=None,
                 condition_grade="unknown", condition_report="",
                 photo_refs="", status="active", next_service_due="",
                 notes=""):
        serial_number = require_text(serial_number, "serial_number",
                                     max_len=64)
        status = require_enum(status, "status", BIKE_STATUSES)
        if status in ("disposed", "lost"):
            raise ValidationError("a new bike cannot start disposed/lost")
        if status == "for_sale" and customer_id:
            raise ValidationError("a for-sale bike has no customer owner")
        if status == "active" and not customer_id:
            raise ValidationError("an active bike needs a customer owner")
        values = {
            "customer_id": require_int(customer_id, "customer_id", 0),
            "serial_number": serial_number,
            "serial_norm": normalize_identifier(serial_number),
            "brand": optional_text(brand, "brand"),
            "model": optional_text(model, "model"),
            "bike_type": require_enum(bike_type, "bike_type", BIKE_TYPES),
            "frame_size_cm_x10": require_int(frame_size_cm_x10,
                                             "frame_size_cm_x10", 0, 2000),
            "wheel_size": optional_text(wheel_size, "wheel_size", 32),
            "color": optional_text(color, "color"),
            "model_year": require_int(model_year, "model_year", 0, 2100),
            "declared_value_cents": require_cents(
                declared_value_cents, "declared_value_cents"),
            "currency": validate_currency(
                currency or self.store.setting("currency", "USD")),
            "condition_grade": require_enum(condition_grade,
                                            "condition_grade",
                                            CONDITION_GRADES),
            "condition_report": optional_text(condition_report,
                                              "condition_report"),
            "photo_refs": validate_photo_refs(photo_refs),
            "status": status,
            "next_service_due": optional_date(next_service_due,
                                              "next_service_due"),
            "notes": optional_text(notes, "notes"), "active": 1,
            "created_at": self._now_iso(),
        }
        if values["model_year"] and values["model_year"] < 1900:
            raise ValidationError("model_year is implausible")
        with self.store.transaction():
            if customer_id:
                customer = self._get("customers", customer_id,
                                     "customer")
                if not customer["active"]:
                    raise ConflictError("customer is inactive")
            if self.store.is_retired("serial", serial_number):
                raise ConflictError(
                    "serial number was retired; never reused")
            for row in self.store.all("bikes"):
                if row["serial_norm"] == values["serial_norm"]:
                    raise ConflictError("serial number already registered")
            seq = self.store.next_sequence("bike_tag")
            values["tag_code"] = f"BIK-{seq:06d}"
            row_id = self.store.insert("bikes", values)
        return self.get_bike(row_id)

    def get_bike(self, bike_id):
        return self._get("bikes", bike_id, "bike")

    def get_bike_by_serial(self, serial_number):
        norm = normalize_identifier(serial_number)
        for row in self.store.all("bikes"):
            if row["serial_norm"] == norm:
                return row
        raise NotFoundError("bike serial not found")

    def list_bikes(self, active_only=True, customer_id=0, status=""):
        rows = self.store.all("bikes")
        if active_only:
            rows = [r for r in rows if r["active"]]
        if customer_id:
            rows = [r for r in rows if r["customer_id"] == customer_id]
        if status:
            require_enum(status, "status", BIKE_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        return rows

    def _bike_has_open_job(self, bike_id):
        return any(j["status"] in OPEN_JOB_STATUSES
                   for j in self.store.find("jobs", bike_id=bike_id))

    def update_bike(self, bike_id, **fields):
        allowed = {"customer_id", "serial_number", "brand", "model",
                   "bike_type", "frame_size_cm_x10", "wheel_size",
                   "color", "model_year", "declared_value_cents",
                   "currency", "condition_grade", "condition_report",
                   "photo_refs", "status", "next_service_due", "notes"}
        check_no_unknown(fields, allowed, "bike fields")
        with self.store.transaction():
            row = self._get("bikes", bike_id, "bike")
            frozen = {"customer_id", "serial_number",
                      "declared_value_cents", "currency"}
            if frozen & set(fields) and self._bike_has_open_job(bike_id):
                raise ConflictError(
                    "owner, serial and declared value are frozen while "
                    "a job is open on the bike")
            updates = {}
            for key, value in fields.items():
                if key == "customer_id":
                    updates[key] = require_int(value, key, 0)
                    if value:
                        customer = self._get("customers", value,
                                             "customer")
                        if not customer["active"]:
                            raise ConflictError(
                                "cannot transfer a bike to an "
                                "inactive customer")
                elif key == "serial_number":
                    serial = require_text(value, key, max_len=64)
                    if self.store.is_retired("serial", serial):
                        raise ConflictError(
                            "serial number was retired; never reused")
                    norm = normalize_identifier(serial)
                    for other in self.store.all("bikes"):
                        if (other["id"] != bike_id
                                and other["serial_norm"] == norm):
                            raise ConflictError(
                                "serial number already registered")
                    updates[key] = serial
                    updates["serial_norm"] = norm
                elif key == "bike_type":
                    updates[key] = require_enum(value, key, BIKE_TYPES)
                elif key == "frame_size_cm_x10":
                    updates[key] = require_int(value, key, 0, 2000)
                elif key == "model_year":
                    year = require_int(value, key, 0, 2100)
                    if year and year < 1900:
                        raise ValidationError("model_year is implausible")
                    updates[key] = year
                elif key == "declared_value_cents":
                    updates[key] = require_cents(value, key)
                elif key == "currency":
                    updates[key] = validate_currency(value)
                elif key == "condition_grade":
                    updates[key] = require_enum(value, key,
                                                CONDITION_GRADES)
                elif key == "photo_refs":
                    updates[key] = validate_photo_refs(value)
                elif key == "status":
                    status = require_enum(value, key, BIKE_STATUSES)
                    if status in ("disposed", "lost", "sold") and \
                            self._bike_has_open_job(bike_id):
                        raise ConflictError(
                            "bike has an open job; finish it first")
                    updates[key] = status
                elif key == "next_service_due":
                    updates[key] = optional_date(value, key)
                else:
                    updates[key] = optional_text(value, key)
            merged = {**row, **updates}
            if merged["status"] == "active" and not merged["customer_id"]:
                raise ValidationError(
                    "an active bike needs a customer owner")
            if merged["status"] == "for_sale" and merged["customer_id"]:
                raise ValidationError(
                    "a for-sale bike has no customer owner")
            self.store.update("bikes", bike_id, updates)
            if updates.get("status") in ("disposed", "lost", "sold"):
                self.store.retire_identifier("serial",
                                             merged["serial_number"])
                self.store.retire_identifier("bike_tag",
                                             merged["tag_code"])
        return self.get_bike(bike_id)

    def deactivate_bike(self, bike_id):
        with self.store.transaction():
            row = self._get("bikes", bike_id, "bike")
            if self._bike_has_open_job(bike_id):
                raise ConflictError("bike has an open job")
            self.store.update("bikes", bike_id, {"active": 0})
            self.store.retire_identifier("serial", row["serial_number"])
            self.store.retire_identifier("bike_tag", row["tag_code"])
        return self.get_bike(bike_id)

    def bike_history(self, bike_id):
        bike = self.get_bike(bike_id)
        jobs = [self._job_view(j) for j in
                self.store.find("jobs", bike_id=bike_id)]
        reminders = self.store.find("reminders", bike_id=bike_id)
        claims = self.store.find("claims", bike_id=bike_id)
        return {"bike": bike, "jobs": jobs, "reminders": reminders,
                "claims": claims}

    # -- jobs ------------------------------------------------------
    def _labor_line_values(self, job_currency, spec):
        if not isinstance(spec, dict):
            raise ValidationError("job lines must be objects")
        check_no_unknown(spec, {"service_code", "service_id",
                                "description", "quantity", "minutes",
                                "unit_price_cents", "notes"},
                         "job line fields")
        quantity = require_int(spec.get("quantity", 1), "quantity",
                               1, 100000)
        service = None
        if spec.get("service_id"):
            service = self._get("labor_catalog", spec["service_id"],
                                "labor")
        elif spec.get("service_code"):
            service = self.get_labor_by_code(spec["service_code"])
        if service is not None:
            if not service["active"]:
                raise ConflictError("labor item is inactive")
            if service["currency"] != job_currency:
                raise ValidationError(
                    "labor currency does not match job currency")
            pricing = service["pricing"]
            minutes = require_int(
                spec.get("minutes", service["default_minutes"]),
                "minutes", 0, 100000)
            if pricing == "flat":
                unit = service["flat_cents"]
                total = unit * quantity
            else:
                if minutes <= 0:
                    raise ValidationError(
                        "hourly labor needs positive minutes")
                unit = service["hourly_cents"]
                total = round_half_up(unit * minutes * quantity, 60)
            return {
                "service_id": service["id"],
                "service_code": service["code"],
                "description": optional_text(
                    spec.get("description", service["name"]),
                    "description") or service["name"],
                "pricing": pricing, "quantity": quantity,
                "minutes": minutes, "unit_price_cents": unit,
                "line_total_cents": total,
                "notes": optional_text(spec.get("notes", ""), "notes"),
                "created_at": self._now_iso(),
            }
        description = require_text(spec.get("description", ""),
                                   "description")
        unit = require_cents(spec.get("unit_price_cents", 0),
                             "unit_price_cents", minimum=1)
        return {
            "service_id": 0, "service_code": "",
            "description": description, "pricing": "flat",
            "quantity": quantity,
            "minutes": require_int(spec.get("minutes", 0), "minutes",
                                   0, 100000),
            "unit_price_cents": unit, "line_total_cents": unit * quantity,
            "notes": optional_text(spec.get("notes", ""), "notes"),
            "created_at": self._now_iso(),
        }

    def create_job(self, customer_id, bike_id, kind, lines=None,
                   currency=None, promised_on="", assigned_staff_id=0,
                   notes=""):
        kind = require_enum(kind, "kind", JOB_KINDS)
        lines = lines or []
        if not isinstance(lines, list):
            raise ValidationError("lines must be a list")
        with self.store.transaction():
            customer = self._get("customers", customer_id, "customer")
            if not customer["active"]:
                raise ConflictError("customer is inactive")
            bike = self._get("bikes", bike_id, "bike")
            if not bike["active"] or bike["status"] != "active":
                raise ConflictError("bike is not an active customer bike")
            if bike["customer_id"] != customer_id:
                raise ConflictError("bike does not belong to customer")
            if self._bike_has_open_job(bike_id):
                raise ConflictError("bike already has an open job")
            currency = validate_currency(
                currency or self.store.setting("currency", "USD"))
            if bike["currency"] != currency:
                raise ValidationError(
                    "bike declared-value currency does not match job "
                    "currency; currencies are never mixed")
            if assigned_staff_id:
                staff = self._get("staff", assigned_staff_id, "staff")
                if not staff["active"]:
                    raise ConflictError("assigned staff is inactive")
            promised = optional_date(promised_on, "promised_on")
            if promised and parse_date(promised) < self.today():
                raise ValidationError("promised_on cannot be in the past")
            line_values = [self._labor_line_values(currency, spec)
                           for spec in lines]
            seq = self.store.next_sequence("job_ticket")
            job_id = self.store.insert("jobs", {
                "ticket_number": f"JOB-{seq:06d}",
                "customer_id": customer_id, "bike_id": bike_id,
                "kind": kind, "status": "intake", "hold_from": "",
                "currency": currency, "estimate_cents": 0,
                "approved_cents": 0, "estimate_approved": 0,
                "deposit_percent": self._setting_int("deposit_percent"),
                "deposit_due_cents": 0, "labor_cents": 0,
                "parts_cents": 0, "storage_cents": 0, "total_cents": 0,
                "intake_on": self.today().isoformat(),
                "promised_on": promised, "diagnosed_on": "",
                "ready_on": "", "delivered_on": "", "cancelled_on": "",
                "unclaimed_on": "", "disposed_on": "", "rework_count": 0,
                "qc_epoch": 0, "reached_repair": 0, "write_off_cents": 0,
                "frozen_declared_cents": bike["declared_value_cents"],
                "frozen_declared_currency": bike["currency"],
                "claim_cap_multiplier_bps": self._setting_int(
                    "claim_cap_multiplier_bps"),
                "assigned_staff_id": assigned_staff_id or 0,
                "next_service_days": self._setting_int(
                    "next_service_days"),
                # Storage/disposal/QC policy, frozen onto the job
                # when it becomes ready (see advance_job): changing
                # settings after that never rewrites this job's
                # free period, disposal protection or QC gate.
                "free_storage_days": self._setting_int(
                    "free_storage_days"),
                "disposal_notice_days": self._setting_int(
                    "disposal_notice_days"),
                "disposal_min_warnings": self._setting_int(
                    "disposal_min_warnings"),
                "disposal_grace_days": self._setting_int(
                    "disposal_grace_days"),
                "qc_min_checks": self._setting_int("qc_min_checks"),
                "estimate_approved_by": "",
                "notes": optional_text(notes, "notes"),
                "created_at": self._now_iso(),
            })
            for values in line_values:
                values["job_id"] = job_id
                self.store.insert("job_lines", values)
            self._recompute_job(job_id)
        return self.get_job(job_id)

    def _recompute_job(self, job_id):
        job = self._get("jobs", job_id, "job")
        labor = sum(r["line_total_cents"] for r in
                    self.store.find("job_lines", job_id=job_id))
        parts = sum((r["quantity"] - r["returned_quantity"])
                    * r["unit_price_cents"] for r in
                    self.store.find("job_parts", job_id=job_id))
        storage = sum(r["amount_cents"] for r in
                      self.store.find("storage_fees", job_id=job_id))
        total = labor + parts + storage
        deposit_due = 0
        if job["estimate_approved"]:
            # Lines/parts/storage added after approval raise the
            # deposit due in step: approval of a small estimate can
            # never be used to fit expensive parts against a small
            # deposit.
            # Storage fees are excluded: they accrue after the
            # deposit gate has legitimately been passed.
            deposit_due = percent_ceil(
                max(job["approved_cents"], labor + parts),
                job["deposit_percent"])
        self.store.update("jobs", job_id, {
            "labor_cents": labor, "parts_cents": parts,
            "storage_cents": storage, "total_cents": total,
            "deposit_due_cents": deposit_due})
        return self._get("jobs", job_id, "job")

    def _job_view(self, job):
        view = dict(job)
        view["lines"] = self.store.find("job_lines", job_id=job["id"])
        view["parts"] = self.store.find("job_parts", job_id=job["id"])
        view["net_paid_cents"] = self._net_paid("job", job["id"])
        view["balance_cents"] = (job["total_cents"]
                                 - view["net_paid_cents"]
                                 - job["write_off_cents"])
        view["deposit_held_cents"] = view["net_paid_cents"]
        view["deposit_shortfall_cents"] = max(
            0, job["deposit_due_cents"] - view["net_paid_cents"])
        return view

    def get_job(self, job_id):
        return self._job_view(self._get("jobs", job_id, "job"))

    def list_jobs(self, status="", customer_id=0, bike_id=0):
        rows = self.store.all("jobs")
        if status:
            if status not in TRANSITIONS:
                raise ValidationError(f"unknown job status: {status}")
            rows = [r for r in rows if r["status"] == status]
        if customer_id:
            rows = [r for r in rows if r["customer_id"] == customer_id]
        if bike_id:
            rows = [r for r in rows if r["bike_id"] == bike_id]
        return [self._job_view(r) for r in rows]

    def _require_job_editable(self, job):
        if job["status"] not in ("intake", "diagnosed",
                                 "estimate_approved", "in_repair",
                                 "quality_check"):
            raise ConflictError(
                f"job lines cannot change while job is {job['status']}")

    def add_job_line(self, job_id, spec):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            self._require_job_editable(job)
            values = self._labor_line_values(job["currency"], spec)
            values["job_id"] = job_id
            line_id = self.store.insert("job_lines", values)
            self._recompute_job(job_id)
        return self._get("job_lines", line_id, "job line")

    def remove_job_line(self, job_id, line_id):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("intake", "diagnosed",
                                     "estimate_approved"):
                raise ConflictError(
                    "labor lines cannot be removed once repair starts")
            line = self._get("job_lines", line_id, "job line")
            if line["job_id"] != job_id:
                raise ConflictError("line does not belong to job")
            self.store.delete("job_lines", line_id)
            updated = self._recompute_job(job_id)
            if updated["total_cents"] < self._net_paid("job", job_id):
                raise ConflictError(
                    "removal would take the total below money already "
                    "collected; refund first")
        return self.get_job(job_id)

    def set_estimate(self, job_id, estimate_cents):
        estimate_cents = require_cents(estimate_cents, "estimate_cents",
                                       minimum=1)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("intake", "diagnosed"):
                raise ConflictError(
                    "estimate can only be set before approval")
            if estimate_cents < job["total_cents"]:
                raise ValidationError(
                    "estimate cannot undercut the current job total")
            self.store.update("jobs", job_id,
                              {"estimate_cents": estimate_cents})
        return self.get_job(job_id)

    def approve_estimate(self, job_id, approved_by="",
                         approved_cents=None):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] != "diagnosed":
                raise ConflictError(
                    "only a diagnosed job can have its estimate approved")
            approved = (job["estimate_cents"] if approved_cents is None
                        else require_cents(approved_cents,
                                           "approved_cents", minimum=1))
            if approved <= 0:
                raise ValidationError(
                    "set an estimate before approving it")
            if approved < job["total_cents"]:
                raise ValidationError(
                    "approved amount cannot undercut the job total; "
                    "a nominal approval cannot shrink the deposit gate")
            self.store.update("jobs", job_id, {
                "status": "estimate_approved",
                "estimate_cents": max(job["estimate_cents"], approved),
                "approved_cents": approved, "estimate_approved": 1,
                "estimate_approved_by": optional_text(
                    approved_by, "approved_by"),
                "notes": job["notes"]})
            self._recompute_job(job_id)
        return self.get_job(job_id)

    def _deposit_gate(self, job):
        if self._net_paid("job", job["id"]) < job["deposit_due_cents"]:
            raise ConflictError(
                f"deposit gate: {job['deposit_due_cents']} cents due, "
                f"{self._net_paid('job', job['id'])} held")

    def collect_deposit(self, job_id, amount_cents=None, method="cash",
                        staff_id=0, reference="", idempotency_key="",
                        gift_card_id=0):
        job = self._get("jobs", job_id, "job")
        if idempotency_key:
            existing = self.store.find_one(
                "idempotency_keys", key=idempotency_key)
            if existing is not None:
                # A retry of an already-recorded deposit replays (or
                # conflicts on different parameters) in
                # _record_payment, even though the deposit is now
                # fully collected.
                if amount_cents is None:
                    original = self.store.get(
                        "payments", existing["result_id"])
                    amount_cents = (original["amount_cents"]
                                    if original else 0)
                return self._record_payment(
                    "deposit", "job", job_id, amount_cents, method,
                    staff_id, reference, idempotency_key,
                    gift_card_id)
        remaining = (job["deposit_due_cents"]
                     - self._net_paid("job", job_id))
        if amount_cents is None:
            amount_cents = max(0, remaining)
            if amount_cents == 0:
                raise ConflictError("deposit already fully collected")
        else:
            amount_cents = require_cents(amount_cents, "amount_cents",
                                         minimum=1)
            if not job["estimate_approved"]:
                raise ConflictError(
                    "no deposit is due before the estimate is "
                    "approved; use record_payment for other money")
            if amount_cents > remaining:
                raise ConflictError(
                    f"deposit exceeds the {max(0, remaining)} cents "
                    "of deposit still due; use record_payment for "
                    "money beyond the deposit")
        return self._record_payment(
            "deposit", "job", job_id, amount_cents, method, staff_id,
            reference, idempotency_key, gift_card_id)

    def advance_job(self, job_id, target, as_of=None):
        day = self._check_event_day(as_of)
        if target not in TRANSITIONS:
            raise ValidationError(f"unknown job status: {target}")
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            current = job["status"]
            if target == "estimate_approved":
                raise ConflictError(
                    "use approve_estimate to approve an estimate")
            if target in ("delivered", "unclaimed", "disposed",
                          "cancelled", "on_hold"):
                raise ConflictError(
                    f"use the dedicated operation for {target}")
            if target not in TRANSITIONS[current]:
                raise ConflictError(
                    f"job cannot move from {current} to {target}; "
                    "stages cannot be skipped")
            if day < parse_date(job["intake_on"]):
                raise ValidationError(
                    "job event cannot precede the intake date")
            updates = {"status": target}
            if target == "diagnosed":
                updates["diagnosed_on"] = day.isoformat()
            elif target == "in_repair":
                if current == "quality_check":
                    # Rework: counted, and the QC epoch advances so
                    # any earlier pass -- even same-day -- is stale.
                    updates["rework_count"] = job["rework_count"] + 1
                    updates["qc_epoch"] = job["qc_epoch"] + 1
                else:
                    self._deposit_gate(job)
                updates["reached_repair"] = 1
            elif target == "quality_check":
                self._deposit_gate(job)
            elif target == "ready":
                self._deposit_gate(job)
                self._qc_gate(job)
                updates["ready_on"] = day.isoformat()
                # Freeze the storage/disposal/QC policy in force
                # now: later setting changes cannot retroactively
                # shrink the free period, weaken disposal
                # protection or rewrite the QC gate for this job.
                updates["free_storage_days"] = self._setting_int(
                    "free_storage_days")
                updates["disposal_notice_days"] = self._setting_int(
                    "disposal_notice_days")
                updates["disposal_min_warnings"] = self._setting_int(
                    "disposal_min_warnings")
                updates["disposal_grace_days"] = self._setting_int(
                    "disposal_grace_days")
                updates["qc_min_checks"] = self._setting_int(
                    "qc_min_checks")
            self.store.update("jobs", job_id, updates)
        return self.get_job(job_id)

    def hold_job(self, job_id, reason=""):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("intake", "diagnosed",
                                     "estimate_approved", "in_repair",
                                     "quality_check"):
                raise ConflictError(
                    f"a {job['status']} job cannot be put on hold")
            self.store.update("jobs", job_id, {
                "status": "on_hold", "hold_from": job["status"]})
        return self.get_job(job_id)

    def resume_job(self, job_id):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] != "on_hold" or not job["hold_from"]:
                raise ConflictError("job is not on hold")
            target = job["hold_from"]
            if target in ("in_repair", "quality_check"):
                self._deposit_gate(job)
            self.store.update("jobs", job_id,
                              {"status": target, "hold_from": ""})
        return self.get_job(job_id)

    def cancel_job(self, job_id, reason=""):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            cancellable_from = ("intake", "diagnosed",
                                "estimate_approved")
            effective = (job["hold_from"] if job["status"] == "on_hold"
                         else job["status"])
            if effective not in cancellable_from:
                raise ConflictError(
                    "a job cannot be cancelled once repair has started")
            if self._net_paid("job", job_id) != 0:
                raise ConflictError(
                    "refund all collected money before cancelling")
            self.store.update("jobs", job_id, {
                "status": "cancelled", "hold_from": "",
                "cancelled_on": self.today().isoformat()})
            self.store.retire_identifier("ticket", job["ticket_number"])
        return self.get_job(job_id)

    def deliver_job(self, job_id, as_of=None):
        day = self._check_event_day(as_of)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("ready", "unclaimed"):
                raise ConflictError(
                    f"a {job['status']} job cannot be delivered")
            if job["ready_on"] and day < parse_date(job["ready_on"]):
                raise ValidationError(
                    "delivered_on cannot precede the ready date")
            self._accrue_storage(job, day)
            job = self._get("jobs", job_id, "job")
            balance = (job["total_cents"]
                       - self._net_paid("job", job_id)
                       - job["write_off_cents"])
            if balance > 0:
                raise ConflictError(
                    f"balance of {balance} cents must be settled "
                    "(or put on the customer's credit account) before "
                    "delivery; storage fees may have accrued")
            if balance < 0:
                raise ConflictError(
                    "job is overpaid; refund the excess before delivery")
            self.store.update("jobs", job_id, {
                "status": "delivered",
                "delivered_on": day.isoformat()})
            if job["next_service_days"] > 0:
                due = day + timedelta(days=job["next_service_days"])
                self.store.insert("reminders", {
                    "bike_id": job["bike_id"],
                    "customer_id": job["customer_id"], "kind": "service",
                    "due_date": due.isoformat(), "status": "pending",
                    "notes": f"Next service after {job['ticket_number']}",
                    "completed_on": "", "created_at": self._now_iso()})
                self.store.update("bikes", job["bike_id"],
                                  {"next_service_due": due.isoformat()})
        return self.get_job(job_id)

    # -- QC --------------------------------------------------------
    def log_qc(self, job_id, brakes_ok, gears_ok, wheels_ok, torque_ok,
               test_ride_ok, safety_score, staff_id=0, notes="",
               logged_on=None):
        day = self._check_as_of(logged_on, "logged_on")
        safety_score = require_int(safety_score, "safety_score", 0, 100)
        checks = {
            "brakes_ok": require_bool(brakes_ok, "brakes_ok"),
            "gears_ok": require_bool(gears_ok, "gears_ok"),
            "wheels_ok": require_bool(wheels_ok, "wheels_ok"),
            "torque_ok": require_bool(torque_ok, "torque_ok"),
            "test_ride_ok": require_bool(test_ride_ok, "test_ride_ok"),
        }
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] != "quality_check":
                raise ConflictError(
                    "QC can only be logged in quality_check")
            if day < parse_date(job["intake_on"]):
                raise ValidationError(
                    "logged_on cannot precede the intake date")
            if staff_id:
                staff = self._get("staff", staff_id, "staff")
                if not staff["active"]:
                    raise ConflictError("staff member is inactive")
            threshold = self._setting_int("qc_min_safety_score")
            passed = int(all(checks.values())
                         and safety_score >= threshold)
            qc_id = self.store.insert("qc_checks", {
                "job_id": job_id, "staff_id": staff_id or 0,
                "logged_on": day.isoformat(), "epoch": job["qc_epoch"],
                **{k: int(v) for k, v in checks.items()},
                "safety_score": safety_score, "passed": passed,
                "threshold_min_score": threshold,
                "notes": optional_text(notes, "notes"),
                "created_at": self._now_iso()})
        return self._get("qc_checks", qc_id, "qc check")

    def qc_status(self, job_id):
        job = self._get("jobs", job_id, "job")
        checks = self.store.find("qc_checks", job_id=job_id)
        current = [c for c in checks if c["epoch"] == job["qc_epoch"]]
        passing = [c for c in current if c["passed"]]
        latest = current[-1] if current else None
        # Before ready the gate follows the current setting; once
        # ready, the minimum frozen at ready time is the record.
        required = (job["qc_min_checks"] if job["status"] in (
            "ready", "delivered", "unclaimed", "disposed")
            else self._setting_int("qc_min_checks"))
        return {
            "job_id": job_id, "epoch": job["qc_epoch"],
            "checks_in_epoch": len(current),
            "passing_in_epoch": len(passing),
            "required_passing": required,
            "latest_passed": bool(latest and latest["passed"]),
            "gate_passed": bool(latest and latest["passed"]
                                and len(passing) >= required),
            "checks": checks,
        }

    def _qc_gate(self, job):
        status = self.qc_status(job["id"])
        if not status["gate_passed"]:
            raise ConflictError(
                "QC gate: a fresh passing check in the current epoch "
                "is required before the bike is ready (a pass from "
                "before rework never counts)")

    # -- parts on jobs ---------------------------------------------
    def consume_parts(self, job_id, lines, idempotency_key=""):
        """Consume several parts all-or-nothing, billing the job.

        Every line is checked before any stock moves; a short line
        rolls the whole consumption back.  An idempotency key makes
        a retry return the original result without double-decrement.
        """
        if not isinstance(lines, list) or not lines:
            raise ValidationError("lines must be a non-empty list")
        params = {"job_id": job_id, "lines": lines}
        with self.store.transaction():
            replay = self._idem_replay(idempotency_key, "consume_parts",
                                       params)
            if replay is not None:
                return self.get_job(job_id)
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("in_repair", "quality_check"):
                raise ConflictError(
                    "parts can only be consumed once repair has "
                    "legitimately started (in_repair or quality_check; "
                    "never before the deposit gate or while on hold)")
            prepared = []
            wanted = {}
            for spec in lines:
                if not isinstance(spec, dict):
                    raise ValidationError("part lines must be objects")
                check_no_unknown(spec, {"part_id", "sku", "quantity",
                                        "unit_price_cents", "notes"},
                                 "part line fields")
                if spec.get("part_id"):
                    part = self._get("parts", spec["part_id"], "part")
                elif spec.get("sku"):
                    part = self.get_part_by_sku(spec["sku"])
                else:
                    raise ValidationError("part line needs part_id or sku")
                if not part["active"]:
                    raise ConflictError(f"part {part['sku']} is inactive")
                if part["currency"] != job["currency"]:
                    raise ValidationError(
                        "part currency does not match job currency")
                quantity = require_int(spec.get("quantity", 1),
                                       "quantity", 1, 10**9)
                unit = require_cents(
                    spec.get("unit_price_cents", part["price_cents"]),
                    "unit_price_cents")
                wanted[part["id"]] = wanted.get(part["id"], 0) + quantity
                prepared.append((part, quantity, unit, spec))
            for part_id, quantity in wanted.items():
                part = self._get("parts", part_id, "part")
                if part["stock"] < quantity:
                    raise ConflictError(
                        f"insufficient stock for {part['sku']}: "
                        f"{part['stock']} available, {quantity} requested")
            first_id = 0
            for part, quantity, unit, spec in prepared:
                row_id = self.store.insert("job_parts", {
                    "job_id": job_id, "part_id": part["id"],
                    "sku": part["sku"], "description": part["name"],
                    "quantity": quantity, "unit_price_cents": unit,
                    "unit_cost_cents": part["cost_cents"],
                    "line_total_cents": unit * quantity,
                    "returned_quantity": 0,
                    "notes": optional_text(spec.get("notes", ""), "notes"),
                    "created_at": self._now_iso()})
                first_id = first_id or row_id
                self._stock_move(part["id"], -quantity, "consume",
                                 "job", job_id)
            self._recompute_job(job_id)
            self._idem_store(idempotency_key, "consume_parts", params,
                             first_id)
        return self.get_job(job_id)

    def return_job_part(self, job_id, job_part_id, quantity):
        quantity = require_int(quantity, "quantity", 1, 10**9)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("in_repair", "quality_check"):
                raise ConflictError(
                    "parts can only be returned during repair/QC")
            row = self._get("job_parts", job_part_id, "job part")
            if row["job_id"] != job_id:
                raise ConflictError("part line does not belong to job")
            if row["returned_quantity"] + quantity > row["quantity"]:
                raise ConflictError("cannot return more than consumed")
            self.store.update("job_parts", job_part_id, {
                "returned_quantity": row["returned_quantity"] + quantity})
            self._stock_move(row["part_id"], quantity, "return_job",
                             "job", job_id)
            updated = self._recompute_job(job_id)
            if updated["total_cents"] < self._net_paid("job", job_id):
                raise ConflictError(
                    "return would take the total below money already "
                    "collected; refund first")
        return self.get_job(job_id)

    # -- money -----------------------------------------------------
    def _net_paid(self, target_type, target_id):
        total = 0
        for payment in self.store.find("payments",
                                       target_type=target_type,
                                       target_id=target_id):
            if payment["kind"] in ("payment", "deposit"):
                total += payment["amount_cents"]
            elif payment["kind"] == "refund":
                total -= payment["amount_cents"]
        return total

    def _method_bucket_net(self, target_type, target_id, method):
        """Net held in one refund bucket: gift money can only go back
        to a gift card, account money only off the account, external
        money only back externally."""
        bucket = ("gift_card" if method == "gift_card"
                  else "account" if method == "account" else "external")
        total = 0
        for payment in self.store.find("payments",
                                       target_type=target_type,
                                       target_id=target_id):
            payment_bucket = (
                "gift_card" if payment["method"] == "gift_card"
                else "account" if payment["method"] == "account"
                else "external")
            if payment_bucket != bucket:
                continue
            if payment["kind"] in ("payment", "deposit"):
                total += payment["amount_cents"]
            elif payment["kind"] == "refund":
                total -= payment["amount_cents"]
        return total

    def _target(self, target_type, target_id):
        if target_type == "job":
            row = self._get("jobs", target_id, "job")
            return row, row["total_cents"] - row["write_off_cents"], \
                row["customer_id"]
        if target_type == "sale":
            row = self._get("sales", target_id, "sale")
            return row, row["total_cents"], row["customer_id"]
        raise ValidationError("target_type must be job or sale")

    def record_payment(self, target_type, target_id, amount_cents,
                       method="cash", staff_id=0, reference="",
                       idempotency_key="", gift_card_id=0):
        return self._record_payment("payment", target_type, target_id,
                                    amount_cents, method, staff_id,
                                    reference, idempotency_key,
                                    gift_card_id)

    def _record_payment(self, kind, target_type, target_id, amount_cents,
                        method, staff_id, reference, idempotency_key,
                        gift_card_id):
        amount_cents = require_cents(amount_cents, "amount_cents",
                                     minimum=1)
        method = require_enum(method, "method", PAYMENT_METHODS)
        params = {"kind": kind, "target_type": target_type,
                  "target_id": target_id, "amount_cents": amount_cents,
                  "method": method, "staff_id": staff_id or 0,
                  "reference": reference or "",
                  "gift_card_id": gift_card_id or 0}
        with self.store.transaction():
            replay = self._idem_replay(idempotency_key, "payment", params)
            if replay is not None:
                return self._get("payments", replay, "payment")
            target, payable, customer_id = self._target(target_type,
                                                        target_id)
            if target_type == "job" and target["status"] in (
                    "cancelled", "disposed"):
                raise ConflictError(
                    f"cannot take payment on a {target['status']} job")
            if target_type == "sale" and target["status"] == "cancelled":
                raise ConflictError("cannot take payment on a "
                                    "cancelled sale")
            balance = payable - self._net_paid(target_type, target_id)
            if amount_cents > balance:
                raise ConflictError(
                    f"payment exceeds balance of {balance} cents")
            commission_bps = 0
            if staff_id:
                staff = self._get("staff", staff_id, "staff")
                if not staff["active"]:
                    raise ConflictError("staff member is inactive")
                commission_bps = staff["commission_bps"]
            card = None
            if method == "gift_card":
                if not gift_card_id:
                    raise ValidationError(
                        "gift_card_id is required for gift-card payment")
                card = self._get("gift_cards", gift_card_id, "gift card")
                if card["status"] != "active":
                    raise ConflictError("gift card is not active")
                if card["currency"] != target["currency"]:
                    raise ValidationError(
                        "gift card currency does not match; currencies "
                        "are never mixed")
                if card["expires_on"] and parse_date(
                        card["expires_on"]) < self.today():
                    raise ConflictError("gift card has expired")
                if card["balance_cents"] < amount_cents:
                    raise ConflictError("insufficient gift-card balance")
            elif gift_card_id:
                raise ValidationError(
                    "gift_card_id only applies to gift-card payments")
            if method == "account":
                if not customer_id:
                    raise ConflictError(
                        "on-account payment needs a customer")
                customer = self._get("customers", customer_id,
                                     "customer")
                if customer["currency"] != target["currency"]:
                    raise ValidationError(
                        "credit account currency does not match; "
                        "currencies are never mixed")
                if (self.account_balance(customer_id) + amount_cents
                        > customer["credit_limit_cents"]):
                    raise ConflictError(
                        "payment would exceed the customer's credit "
                        "limit")
            payment_id = self.store.insert("payments", {
                "kind": kind, "target_type": target_type,
                "target_id": target_id, "customer_id": customer_id,
                "gift_card_id": gift_card_id or 0,
                "amount_cents": amount_cents, "method": method,
                "currency": target["currency"],
                "staff_id": staff_id or 0,
                "commission_bps": commission_bps,
                "reference": optional_text(reference, "reference"),
                "idempotency_key": idempotency_key or "",
                "created_on": self.today().isoformat(),
                "created_at": self._now_iso()})
            if card is not None:
                self._gift_move(card, -amount_cents, "redeem",
                                target_type, target_id)
            self._idem_store(idempotency_key, "payment", params,
                             payment_id)
        return self._get("payments", payment_id, "payment")

    def refund(self, target_type, target_id, amount_cents, method="cash",
               staff_id=0, reference="", idempotency_key="",
               gift_card_id=0):
        amount_cents = require_cents(amount_cents, "amount_cents",
                                     minimum=1)
        method = require_enum(method, "method", PAYMENT_METHODS)
        params = {"target_type": target_type, "target_id": target_id,
                  "amount_cents": amount_cents, "method": method,
                  "staff_id": staff_id or 0,
                  "reference": reference or "",
                  "gift_card_id": gift_card_id or 0}
        with self.store.transaction():
            replay = self._idem_replay(idempotency_key, "refund", params)
            if replay is not None:
                return self._get("payments", replay, "payment")
            target, payable, customer_id = self._target(target_type,
                                                        target_id)
            if target_type == "job" and target["status"] == "disposed":
                raise ConflictError("cannot refund a disposed job")
            net = self._net_paid(target_type, target_id)
            if amount_cents > net:
                raise ConflictError(
                    f"refund exceeds net paid of {net} cents")
            if amount_cents > self._method_bucket_net(
                    target_type, target_id, method):
                raise ConflictError(
                    "refund exceeds money held via that method bucket "
                    "(gift money returns to a card, account money "
                    "comes off the account)")
            if target_type == "job" and target["reached_repair"] and \
                    target["status"] in ("in_repair", "quality_check",
                                         "ready", "unclaimed",
                                         "on_hold"):
                # Deposit refund rule after the gate: once repair has
                # started a refund can never drop held money below
                # the deposit due (including while on hold).
                if net - amount_cents < target["deposit_due_cents"]:
                    raise ConflictError(
                        "refund would drop held money below the "
                        "deposit due after repair has started")
            # The refunding staff member is recorded for audit but
            # carries no commission snapshot: commission reversal is
            # attributed in payroll to whoever earned it on the
            # original payments, whatever staff id the refund has.
            commission_bps = 0
            if staff_id:
                staff = self._get("staff", staff_id, "staff")
                if not staff["active"]:
                    raise ConflictError("staff member is inactive")
            card = None
            if method == "gift_card":
                if not gift_card_id:
                    raise ValidationError(
                        "gift_card_id is required for gift-card refund")
                card = self._get("gift_cards", gift_card_id, "gift card")
                if card["status"] != "active":
                    raise ConflictError(
                        "gift-card refunds go back onto a live card")
                if card["currency"] != target["currency"]:
                    raise ValidationError(
                        "gift card currency does not match")
                if card["expires_on"] and parse_date(
                        card["expires_on"]) < self.today():
                    raise ConflictError("gift card has expired")
                # Gift money returns to the very card it was redeemed
                # from, up to that card's net redemption on this
                # target -- never onto a different (e.g. fresher,
                # later-expiring) card.
                card_net = 0
                for payment in self.store.find(
                        "payments", target_type=target_type,
                        target_id=target_id):
                    if payment["gift_card_id"] != gift_card_id:
                        continue
                    if payment["kind"] in ("payment", "deposit"):
                        card_net += payment["amount_cents"]
                    elif payment["kind"] == "refund":
                        card_net -= payment["amount_cents"]
                if amount_cents > card_net:
                    raise ConflictError(
                        "gift-card refund exceeds what this card "
                        "paid on this target; gift money returns to "
                        "the card it came from")
            elif gift_card_id:
                raise ValidationError(
                    "gift_card_id only applies to gift-card refunds")
            payment_id = self.store.insert("payments", {
                "kind": "refund", "target_type": target_type,
                "target_id": target_id, "customer_id": customer_id,
                "gift_card_id": gift_card_id or 0,
                "amount_cents": amount_cents, "method": method,
                "currency": target["currency"],
                "staff_id": staff_id or 0,
                "commission_bps": commission_bps,
                "reference": optional_text(reference, "reference"),
                "idempotency_key": idempotency_key or "",
                "created_on": self.today().isoformat(),
                "created_at": self._now_iso()})
            if card is not None:
                self._gift_move(card, amount_cents, "refund",
                                target_type, target_id)
            self._idem_store(idempotency_key, "refund", params,
                             payment_id)
        return self._get("payments", payment_id, "payment")

    def settle_account(self, customer_id, amount_cents, method="cash",
                       staff_id=0, reference="", idempotency_key="",
                       gift_card_id=0):
        amount_cents = require_cents(amount_cents, "amount_cents",
                                     minimum=1)
        method = require_enum(method, "method",
                              EXTERNAL_METHODS + ("gift_card",))
        params = {"customer_id": customer_id,
                  "amount_cents": amount_cents, "method": method,
                  "staff_id": staff_id or 0,
                  "reference": reference or "",
                  "gift_card_id": gift_card_id or 0}
        with self.store.transaction():
            replay = self._idem_replay(idempotency_key, "settlement",
                                       params)
            if replay is not None:
                return self._get("payments", replay, "payment")
            customer = self._get("customers", customer_id, "customer")
            if amount_cents > self.account_balance(customer_id):
                raise ConflictError(
                    "settlement exceeds the account balance owed")
            card = None
            if method == "gift_card":
                if not gift_card_id:
                    raise ValidationError(
                        "gift_card_id is required for gift-card "
                        "settlement")
                card = self._get("gift_cards", gift_card_id, "gift card")
                if card["status"] != "active":
                    raise ConflictError("gift card is not active")
                if card["currency"] != customer["currency"]:
                    raise ValidationError(
                        "gift card currency does not match account")
                if card["expires_on"] and parse_date(
                        card["expires_on"]) < self.today():
                    raise ConflictError("gift card has expired")
                if card["balance_cents"] < amount_cents:
                    raise ConflictError("insufficient gift-card balance")
            elif gift_card_id:
                raise ValidationError(
                    "gift_card_id only applies to gift-card "
                    "settlements")
            commission_bps = 0
            if staff_id:
                staff = self._get("staff", staff_id, "staff")
                if not staff["active"]:
                    raise ConflictError("staff member is inactive")
                commission_bps = staff["commission_bps"]
            payment_id = self.store.insert("payments", {
                "kind": "settlement", "target_type": "customer",
                "target_id": customer_id, "customer_id": customer_id,
                "gift_card_id": gift_card_id or 0,
                "amount_cents": amount_cents, "method": method,
                "currency": customer["currency"],
                "staff_id": staff_id or 0,
                "commission_bps": commission_bps,
                "reference": optional_text(reference, "reference"),
                "idempotency_key": idempotency_key or "",
                "created_on": self.today().isoformat(),
                "created_at": self._now_iso()})
            if card is not None:
                self._gift_move(card, -amount_cents, "redeem",
                                "customer", customer_id)
            self._idem_store(idempotency_key, "settlement", params,
                             payment_id)
        return self._get("payments", payment_id, "payment")

    def list_payments(self, target_type="", target_id=0,
                      customer_id=0):
        rows = self.store.all("payments")
        if target_type:
            rows = [r for r in rows if r["target_type"] == target_type]
        if target_id:
            rows = [r for r in rows if r["target_id"] == target_id]
        if customer_id:
            rows = [r for r in rows if r["customer_id"] == customer_id]
        return rows

    # -- gift cards ------------------------------------------------
    def _gift_move(self, card, delta, kind, target_type="", target_id=0,
                   notes=""):
        balance = card["balance_cents"] + delta
        if balance < 0:
            raise ConflictError("gift-card balance cannot go negative")
        self.store.update("gift_cards", card["id"],
                          {"balance_cents": balance})
        self.store.insert("gift_ledger", {
            "gift_card_id": card["id"], "kind": kind,
            "delta_cents": delta, "balance_after_cents": balance,
            "target_type": target_type, "target_id": target_id,
            "notes": optional_text(notes, "notes"),
            "created_at": self._now_iso()})
        card["balance_cents"] = balance
        return balance

    def issue_gift_card(self, amount_cents, currency=None, code="",
                        notes="", idempotency_key=""):
        amount_cents = require_cents(amount_cents, "amount_cents",
                                     minimum=1)
        currency = validate_currency(
            currency or self.store.setting("currency", "USD"))
        params = {"amount_cents": amount_cents, "currency": currency,
                  "code": code or "", "notes": notes or ""}
        with self.store.transaction():
            replay = self._idem_replay(idempotency_key, "gift_issue",
                                       params)
            if replay is not None:
                return self.get_gift_card(replay)
            if code:
                code = validate_code(code, "code")
                if self.store.is_retired("gift_code", code):
                    raise ConflictError(
                        "gift-card code was retired; never reused")
                for row in self.store.all("gift_cards"):
                    if row["code_norm"] == normalize_identifier(code):
                        raise ConflictError("gift-card code exists")
            else:
                seq = self.store.next_sequence("gift_code")
                code = f"GC-{seq:06d}"
            expiry_days = self._setting_int("gift_card_expiry_days")
            expires = (self.today() + timedelta(days=expiry_days)
                       ).isoformat() if expiry_days else ""
            card_id = self.store.insert("gift_cards", {
                "code": code, "code_norm": normalize_identifier(code),
                "status": "active", "currency": currency,
                "initial_cents": amount_cents, "balance_cents": 0,
                "issued_on": self.today().isoformat(),
                "expires_on": expires,
                "notes": optional_text(notes, "notes"),
                "created_at": self._now_iso()})
            card = self._get("gift_cards", card_id, "gift card")
            self._gift_move(card, amount_cents, "issue", notes=notes)
            self._idem_store(idempotency_key, "gift_issue", params,
                             card_id)
        return self.get_gift_card(card_id)

    def get_gift_card(self, card_id):
        return self._get("gift_cards", card_id, "gift card")

    def get_gift_card_by_code(self, code):
        norm = normalize_identifier(code)
        for row in self.store.all("gift_cards"):
            if row["code_norm"] == norm:
                return row
        raise NotFoundError("gift card not found")

    def list_gift_cards(self, status=""):
        rows = self.store.all("gift_cards")
        if status:
            rows = [r for r in rows if r["status"] == status]
        return rows

    def gift_ledger(self, card_id=0):
        if card_id:
            self._get("gift_cards", card_id, "gift card")
            return self.store.find("gift_ledger", gift_card_id=card_id)
        return self.store.all("gift_ledger")

    def cancel_gift_card(self, card_id, payout_method="cash"):
        require_enum(payout_method, "payout_method", EXTERNAL_METHODS)
        with self.store.transaction():
            card = self._get("gift_cards", card_id, "gift card")
            if card["status"] != "active":
                raise ConflictError("only an active card can be "
                                    "cancelled")
            payout = card["balance_cents"]
            if payout:
                self._gift_move(card, -payout, "cancel_payout",
                                notes=f"paid out by {payout_method}")
            self.store.update("gift_cards", card_id,
                              {"status": "cancelled"})
            self.store.retire_identifier("gift_code", card["code"])
        result = self.get_gift_card(card_id)
        result["payout_cents"] = payout
        return result

    def expire_gift_cards(self, as_of=None):
        day = self._check_as_of(as_of)
        expired = []
        with self.store.transaction():
            for card in self.store.all("gift_cards"):
                if (card["status"] == "active" and card["expires_on"]
                        and parse_date(card["expires_on"]) < day):
                    if card["balance_cents"]:
                        self._gift_move(card, -card["balance_cents"],
                                        "expire")
                    self.store.update("gift_cards", card["id"],
                                      {"status": "expired"})
                    self.store.retire_identifier("gift_code",
                                                 card["code"])
                    expired.append(card["id"])
        return {"as_of": day.isoformat(), "expired_card_ids": expired}

    # -- invoices --------------------------------------------------
    def _invoiced_net(self, target_type, target_id):
        total = 0
        for invoice in self.store.find("invoices",
                                       target_type=target_type,
                                       target_id=target_id):
            if invoice["status"] == "void":
                continue
            if invoice["kind"] == "invoice":
                total += invoice["gross_cents"]
            elif invoice["kind"] == "credit":
                total -= invoice["gross_cents"]
        return total

    def issue_invoice(self, target_type, target_id, amount_cents=None,
                      notes=""):
        with self.store.transaction():
            target, payable, customer_id = self._target(target_type,
                                                        target_id)
            if target_type == "job" and target["status"] in (
                    "cancelled", "disposed"):
                raise ConflictError(
                    f"cannot invoice a {target['status']} job")
            remaining = payable - self._invoiced_net(target_type,
                                                     target_id)
            amount = remaining if amount_cents is None else require_cents(
                amount_cents, "amount_cents", minimum=1)
            if amount <= 0:
                raise ConflictError("nothing left to invoice; the "
                                    "invoiced total already matches")
            if amount > remaining:
                raise ConflictError(
                    "invoice would exceed the job/sale total; invoice "
                    "totals must match what the customer owes")
            vat_bps = self._setting_int("vat_bps")
            net, vat = vat_split(amount, vat_bps)
            parent = 0
            existing = [i for i in self.store.find(
                "invoices", target_type=target_type, target_id=target_id)
                if i["kind"] == "invoice" and i["status"] != "void"]
            if existing:
                parent = existing[0]["id"]
            seq = self.store.next_sequence("invoice")
            invoice_id = self.store.insert("invoices", {
                "number": f"INV-{seq:06d}", "kind": "invoice",
                "target_type": target_type, "target_id": target_id,
                "customer_id": customer_id, "parent_invoice_id": parent,
                "status": "issued", "currency": target["currency"],
                "vat_bps": vat_bps, "net_cents": net, "vat_cents": vat,
                "gross_cents": amount,
                "issued_on": self.today().isoformat(),
                "notes": optional_text(notes, "notes"),
                "created_at": self._now_iso()})
        return self._get("invoices", invoice_id, "invoice")

    def credit_note(self, target_type, target_id, amount_cents,
                    notes=""):
        amount_cents = require_cents(amount_cents, "amount_cents",
                                     minimum=1)
        with self.store.transaction():
            invoice_id = self._credit_note_locked(
                target_type, target_id, amount_cents, notes)
        return self._get("invoices", invoice_id, "invoice")

    def _credit_note_locked(self, target_type, target_id, amount_cents,
                            notes=""):
        target, payable, customer_id = self._target(target_type,
                                                    target_id)
        invoiced = self._invoiced_net(target_type, target_id)
        if amount_cents > invoiced:
            raise ConflictError(
                "credit note exceeds the invoiced total")
        net_paid = self._net_paid(target_type, target_id)
        if invoiced - amount_cents < net_paid:
            raise ConflictError(
                "credit cannot take the invoiced total below money "
                "already paid; refund first")
        existing = [i for i in self.store.find(
            "invoices", target_type=target_type, target_id=target_id)
            if i["kind"] == "invoice" and i["status"] != "void"]
        vat_bps = existing[0]["vat_bps"] if existing else \
            self._setting_int("vat_bps")
        net, vat = vat_split(amount_cents, vat_bps)
        seq = self.store.next_sequence("credit_note")
        return self.store.insert("invoices", {
            "number": f"CRN-{seq:06d}", "kind": "credit",
            "target_type": target_type, "target_id": target_id,
            "customer_id": customer_id,
            "parent_invoice_id": existing[0]["id"] if existing else 0,
            "status": "issued", "currency": target["currency"],
            "vat_bps": vat_bps, "net_cents": net, "vat_cents": vat,
            "gross_cents": amount_cents,
            "issued_on": self.today().isoformat(),
            "notes": optional_text(notes, "notes"),
            "created_at": self._now_iso()})

    def void_invoice(self, invoice_id, reason=""):
        with self.store.transaction():
            invoice = self._get("invoices", invoice_id, "invoice")
            if invoice["status"] == "void":
                raise ConflictError("invoice already void")
            if invoice["kind"] != "invoice":
                raise ConflictError("credit notes cannot be voided")
            credits = [i for i in self.store.find(
                "invoices", parent_invoice_id=invoice_id)
                if i["kind"] == "credit" and i["status"] != "void"]
            if credits:
                raise ConflictError(
                    "invoice has credit notes; it cannot be voided")
            invoiced_after = (self._invoiced_net(invoice["target_type"],
                                                 invoice["target_id"])
                              - invoice["gross_cents"])
            if invoiced_after < self._net_paid(invoice["target_type"],
                                               invoice["target_id"]):
                raise ConflictError(
                    "voiding would take the invoiced total below money "
                    "already paid; refund first")
            self.store.update("invoices", invoice_id, {"status": "void"})
            self.store.retire_identifier("invoice", invoice["number"])
        return self._get("invoices", invoice_id, "invoice")

    def get_invoice(self, invoice_id):
        return self._get("invoices", invoice_id, "invoice")

    def list_invoices(self, target_type="", target_id=0):
        rows = self.store.all("invoices")
        if target_type:
            rows = [r for r in rows if r["target_type"] == target_type]
        if target_id:
            rows = [r for r in rows if r["target_id"] == target_id]
        return rows

    # -- retail sales ----------------------------------------------
    def create_sale(self, lines, customer_id=0, currency=None,
                    discount_cents=0, discount_bps=0, staff_id=0,
                    notes="", idempotency_key=""):
        if not isinstance(lines, list) or not lines:
            raise ValidationError("lines must be a non-empty list")
        discount_cents = require_cents(discount_cents, "discount_cents")
        discount_bps = require_int(discount_bps, "discount_bps",
                                   0, 10000)
        if discount_cents and discount_bps:
            raise ValidationError(
                "give discount_cents or discount_bps, not both")
        params = {"lines": lines, "customer_id": customer_id or 0,
                  "currency": currency or "",
                  "staff_id": staff_id or 0, "notes": notes or "",
                  "discount_cents": discount_cents,
                  "discount_bps": discount_bps}
        with self.store.transaction():
            replay = self._idem_replay(idempotency_key, "sale", params)
            if replay is not None:
                return self.get_sale(replay)
            if customer_id:
                customer = self._get("customers", customer_id,
                                     "customer")
                if not customer["active"]:
                    raise ConflictError("customer is inactive")
            if staff_id:
                staff = self._get("staff", staff_id, "staff")
                if not staff["active"]:
                    raise ConflictError("staff member is inactive")
            currency = validate_currency(
                currency or self.store.setting("currency", "USD"))
            prepared = []
            wanted = {}
            for spec in lines:
                if not isinstance(spec, dict):
                    raise ValidationError("sale lines must be objects")
                check_no_unknown(spec, {"part_id", "sku", "quantity",
                                        "unit_price_cents"},
                                 "sale line fields")
                if spec.get("part_id"):
                    part = self._get("parts", spec["part_id"], "part")
                elif spec.get("sku"):
                    part = self.get_part_by_sku(spec["sku"])
                else:
                    raise ValidationError("sale line needs part_id or sku")
                if not part["active"]:
                    raise ConflictError(f"part {part['sku']} is inactive")
                if part["currency"] != currency:
                    raise ValidationError(
                        "part currency does not match sale currency")
                quantity = require_int(spec.get("quantity", 1),
                                       "quantity", 1, 10**9)
                unit = require_cents(
                    spec.get("unit_price_cents", part["price_cents"]),
                    "unit_price_cents")
                wanted[part["id"]] = wanted.get(part["id"], 0) + quantity
                prepared.append([part, quantity, unit])
            for part_id, quantity in wanted.items():
                part = self._get("parts", part_id, "part")
                if part["stock"] < quantity:
                    raise ConflictError(
                        f"insufficient stock for {part['sku']}")
            subtotal = sum(unit * qty for _, qty, unit in prepared)
            if discount_bps:
                discount_cents = bps_of(subtotal, discount_bps)
            if discount_cents > subtotal:
                raise ValidationError("discount exceeds subtotal")
            # Allocate the discount across lines by largest remainder
            # so each line's net (and any later return of its exact
            # discounted share) sums to the cent.
            shares = []
            remainders = []
            for index, (_, qty, unit) in enumerate(prepared):
                line_total = unit * qty
                share = (line_total * discount_cents // subtotal
                         if subtotal else 0)
                remainder = (line_total * discount_cents % subtotal
                             if subtotal else 0)
                shares.append(share)
                remainders.append((remainder, index))
            # Floor shares under-allocate the discount; hand the
            # remaining discount cents to the largest remainders
            # (ties to the earliest line) so the line nets sum
            # exactly to subtotal - discount.
            leftover = discount_cents - sum(shares)
            for _, index in sorted(remainders,
                                   key=lambda r: (-r[0], r[1])):
                if leftover <= 0:
                    break
                shares[index] += 1
                leftover -= 1
            nets = [unit * qty - share
                    for (_, qty, unit), share in zip(prepared, shares)]
            sale_id = self.store.insert("sales", {
                "customer_id": customer_id or 0, "status": "completed",
                "currency": currency, "subtotal_cents": subtotal,
                "discount_cents": discount_cents,
                "total_cents": subtotal - discount_cents,
                "returned_cents": 0, "staff_id": staff_id or 0,
                "notes": optional_text(notes, "notes"),
                "created_on": self.today().isoformat(),
                "created_at": self._now_iso()})
            for (part, quantity, unit), net in zip(prepared, nets):
                self.store.insert("sale_lines", {
                    "sale_id": sale_id, "part_id": part["id"],
                    "sku": part["sku"], "description": part["name"],
                    "quantity": quantity, "unit_price_cents": unit,
                    "line_total_cents": unit * quantity,
                    "net_cents": net, "returned_quantity": 0,
                    "returned_cents": 0,
                    "created_at": self._now_iso()})
                self._stock_move(part["id"], -quantity, "sale",
                                 "sale", sale_id)
            self._idem_store(idempotency_key, "sale", params, sale_id)
        return self.get_sale(sale_id)

    def _sale_view(self, sale):
        view = dict(sale)
        view["lines"] = self.store.find("sale_lines", sale_id=sale["id"])
        view["net_paid_cents"] = self._net_paid("sale", sale["id"])
        view["balance_cents"] = sale["total_cents"] - \
            view["net_paid_cents"]
        return view

    def get_sale(self, sale_id):
        return self._sale_view(self._get("sales", sale_id, "sale"))

    def list_sales(self, customer_id=0, status=""):
        rows = self.store.all("sales")
        if customer_id:
            rows = [r for r in rows if r["customer_id"] == customer_id]
        if status:
            rows = [r for r in rows if r["status"] == status]
        return [self._sale_view(r) for r in rows]

    def return_sale_line(self, sale_id, sale_line_id, quantity,
                         restock=True, refund_method="cash",
                         gift_card_id=0, staff_id=0):
        quantity = require_int(quantity, "quantity", 1, 10**9)
        restock = require_bool(restock, "restock")
        require_enum(refund_method, "refund_method", PAYMENT_METHODS)
        with self.store.transaction():
            sale = self._get("sales", sale_id, "sale")
            if sale["status"] in ("returned", "cancelled"):
                raise ConflictError(f"sale is {sale['status']}")
            line = self._get("sale_lines", sale_line_id, "sale line")
            if line["sale_id"] != sale_id:
                raise ConflictError("line does not belong to sale")
            new_returned_qty = line["returned_quantity"] + quantity
            if new_returned_qty > line["quantity"]:
                raise ConflictError("cannot return more than sold")
            # Exact discounted share, cumulative so partial returns
            # always sum to the line net to the cent.
            cumulative = round_half_up(
                line["net_cents"] * new_returned_qty, line["quantity"])
            amount = cumulative - line["returned_cents"]
            self.store.update("sale_lines", sale_line_id, {
                "returned_quantity": new_returned_qty,
                "returned_cents": cumulative})
            if restock:
                self._stock_move(line["part_id"], quantity,
                                 "return_sale", "sale", sale_id)
            returned_total = sale["returned_cents"] + amount
            new_total = (sale["subtotal_cents"]
                         - sale["discount_cents"] - returned_total)
            lines = self.store.find("sale_lines", sale_id=sale_id)
            fully = all(l["returned_quantity"] >= l["quantity"]
                        for l in lines)
            self.store.update("sales", sale_id, {
                "returned_cents": returned_total,
                "total_cents": new_total,
                "status": "returned" if fully else "partially_returned"})
            net_paid = self._net_paid("sale", sale_id)
            refund_amount = max(0, net_paid - new_total)
            refund_amount = min(refund_amount, amount) \
                if amount else refund_amount
            if refund_amount:
                # Reuse the refund path (bucket + gift rules) inside
                # the same transaction; failure rolls back the return.
                self.refund("sale", sale_id, refund_amount,
                            method=refund_method, staff_id=staff_id,
                            gift_card_id=gift_card_id,
                            reference="sale return")
            invoiced = self._invoiced_net("sale", sale_id)
            if invoiced > new_total:
                # Returns after invoicing auto-credit so invoiced
                # gross always equals what the customer kept.
                self._credit_note_locked("sale", sale_id,
                                         invoiced - new_total,
                                         "sale return")
        result = self.get_sale(sale_id)
        result["return_amount_cents"] = amount
        result["refund_cents"] = refund_amount
        return result

    # -- claims ----------------------------------------------------
    def _claim_cap(self, job):
        return (job["frozen_declared_cents"]
                * job["claim_cap_multiplier_bps"] // 10000)

    def file_claim(self, job_id, kind, claimed_cents, description=""):
        kind = require_enum(kind, "kind", CLAIM_KINDS)
        claimed_cents = require_cents(claimed_cents, "claimed_cents",
                                      minimum=1)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] in ("cancelled", "disposed"):
                raise ConflictError(
                    f"cannot claim on a {job['status']} job")
            if job["frozen_declared_currency"] != job["currency"]:
                raise ValidationError(
                    "declared value currency does not match job")
            claim_id = self.store.insert("claims", {
                "job_id": job_id, "bike_id": job["bike_id"],
                "kind": kind, "status": "open",
                "currency": job["currency"],
                "claimed_cents": claimed_cents, "approved_cents": 0,
                "paid_cents": 0, "cap_cents": self._claim_cap(job),
                "frozen_declared_cents": job["frozen_declared_cents"],
                "multiplier_bps": job["claim_cap_multiplier_bps"],
                "description": optional_text(description, "description"),
                "created_at": self._now_iso(), "resolved_on": ""})
        return self._get("claims", claim_id, "claim")

    def _claims_approved_total(self, job_id):
        return sum(c["approved_cents"] for c in
                   self.store.find("claims", job_id=job_id)
                   if c["status"] in ("approved", "paid"))

    def approve_claim(self, claim_id, approved_cents):
        approved_cents = require_cents(approved_cents, "approved_cents",
                                       minimum=1)
        with self.store.transaction():
            claim = self._get("claims", claim_id, "claim")
            if claim["status"] not in ("open", "investigating"):
                raise ConflictError(
                    f"a {claim['status']} claim cannot be approved")
            if approved_cents > claim["claimed_cents"]:
                raise ValidationError(
                    "approved cannot exceed the claimed amount")
            # One aggregate liability cap per job, against the
            # declared value frozen at intake -- including the
            # zero-cap case, which stays zero.
            others = self._claims_approved_total(claim["job_id"])
            if others + approved_cents > claim["cap_cents"]:
                raise ConflictError(
                    "aggregate approved claims would exceed the "
                    "liability cap from the frozen declared value")
            self.store.update("claims", claim_id, {
                "status": "approved", "approved_cents": approved_cents})
        return self._get("claims", claim_id, "claim")

    def investigate_claim(self, claim_id):
        with self.store.transaction():
            claim = self._get("claims", claim_id, "claim")
            if claim["paid_cents"]:
                raise ConflictError(
                    "a partially paid claim cannot be investigated")
            if claim["status"] != "open":
                raise ConflictError(
                    f"a {claim['status']} claim cannot be investigated")
            self.store.update("claims", claim_id,
                              {"status": "investigating"})
        return self._get("claims", claim_id, "claim")

    def reject_claim(self, claim_id, reason=""):
        with self.store.transaction():
            claim = self._get("claims", claim_id, "claim")
            if claim["paid_cents"]:
                raise ConflictError(
                    "a partially paid claim cannot be rejected")
            if claim["status"] in ("rejected", "paid"):
                raise ConflictError(
                    f"claim is already {claim['status']}")
            self.store.update("claims", claim_id, {
                "status": "rejected", "approved_cents": 0,
                "resolved_on": self.today().isoformat()})
        return self._get("claims", claim_id, "claim")

    def pay_claim(self, claim_id, amount_cents, method="bank"):
        amount_cents = require_cents(amount_cents, "amount_cents",
                                     minimum=1)
        require_enum(method, "method", EXTERNAL_METHODS)
        with self.store.transaction():
            claim = self._get("claims", claim_id, "claim")
            if claim["status"] != "approved":
                raise ConflictError("only an approved claim can be paid")
            if claim["paid_cents"] + amount_cents > \
                    claim["approved_cents"]:
                raise ConflictError(
                    "claim payment exceeds the approved amount")
            paid = claim["paid_cents"] + amount_cents
            self.store.update("claims", claim_id, {
                "paid_cents": paid,
                "status": "paid" if paid >= claim["approved_cents"]
                else "approved",
                "resolved_on": self.today().isoformat()
                if paid >= claim["approved_cents"] else ""})
        return self._get("claims", claim_id, "claim")

    def get_claim(self, claim_id):
        return self._get("claims", claim_id, "claim")

    def list_claims(self, job_id=0, status=""):
        rows = self.store.all("claims")
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        if status:
            rows = [r for r in rows if r["status"] == status]
        return rows

    # -- unclaimed bikes / storage ---------------------------------
    def _storage_due_days(self, job, day):
        if not job["ready_on"]:
            return 0
        ready = parse_date(job["ready_on"])
        # The free period frozen on the job at ready time, never
        # the current setting: raising it cannot retroactively
        # drop due days below days already charged.
        return max(0, (day - ready).days - job["free_storage_days"])

    def _accrue_storage(self, job, day):
        if job["status"] not in ("ready", "unclaimed", "delivered"):
            return 0
        due_days = self._storage_due_days(job, day)
        charged_days = sum(r["days_charged"] for r in
                           self.store.find("storage_fees",
                                           job_id=job["id"]))
        new_days = due_days - charged_days
        if new_days <= 0:
            return 0
        amount = new_days * self._setting_int(
            "storage_fee_cents_per_day")
        self.store.insert("storage_fees", {
            "job_id": job["id"], "as_of": day.isoformat(),
            "days_charged": new_days,
            "fee_cents_per_day": self._setting_int(
                "storage_fee_cents_per_day"),
            "amount_cents": amount,
            "created_at": self._now_iso()})
        self._recompute_job(job["id"])
        return amount

    def accrue_storage(self, job_id, as_of=None):
        day = self._check_as_of(as_of)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("ready", "unclaimed"):
                raise ConflictError(
                    "storage fees only accrue on ready/unclaimed jobs")
            if job["ready_on"] and day < parse_date(job["ready_on"]):
                raise ValidationError(
                    "storage cannot accrue as of a date before the "
                    "ready date")
            amount = self._accrue_storage(job, day)
        result = self.get_job(job_id)
        result["accrued_cents"] = amount
        return result

    def mark_unclaimed(self, job_id, as_of=None):
        day = self._check_event_day(as_of)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] != "ready":
                raise ConflictError("only a ready job can be unclaimed")
            if (day - parse_date(job["ready_on"])).days <= \
                    job["free_storage_days"]:
                raise ConflictError(
                    "bike is still inside the free storage period")
            self._accrue_storage(job, day)
            self.store.update("jobs", job_id, {
                "status": "unclaimed",
                "unclaimed_on": day.isoformat()})
        return self.get_job(job_id)

    def warn_customer(self, job_id, channel="email", notes="",
                      warned_on=None):
        channel = require_enum(channel, "channel", WARNING_CHANNELS)
        day = self._check_event_day(warned_on, "warned_on")
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("ready", "unclaimed"):
                raise ConflictError(
                    "collection warnings apply to ready/unclaimed jobs")
            if day < parse_date(job["ready_on"]):
                raise ValidationError(
                    "warned_on cannot precede the ready date")
            warning_id = self.store.insert("warnings", {
                "job_id": job_id, "channel": channel,
                "warned_on": day.isoformat(),
                "notes": optional_text(notes, "notes"),
                "created_at": self._now_iso()})
        return self._get("warnings", warning_id, "warning")

    def list_warnings(self, job_id):
        self._get("jobs", job_id, "job")
        return self.store.find("warnings", job_id=job_id)

    def storage_status(self, job_id, as_of=None):
        day = self._check_as_of(as_of)
        job = self._get("jobs", job_id, "job")
        free = (job["free_storage_days"] if job["ready_on"]
                else self._setting_int("free_storage_days"))
        warnings = self.store.find("warnings", job_id=job_id)
        counting = []
        if job["ready_on"]:
            free_end = parse_date(job["ready_on"]) + timedelta(days=free)
            counting = [w for w in warnings
                        if parse_date(w["warned_on"]) > free_end]
        return {
            "job_id": job_id, "status": job["status"],
            "ready_on": job["ready_on"], "free_storage_days": free,
            "storage_cents": job["storage_cents"],
            "due_days_as_of": self._storage_due_days(job, day),
            "warnings": len(warnings),
            "counting_warnings": len(counting),
            "disposal_notice_days": job["disposal_notice_days"],
            "disposal_min_warnings": job["disposal_min_warnings"],
        }

    def dispose_job(self, job_id, as_of=None):
        day = self._check_event_day(as_of)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] != "unclaimed":
                raise ConflictError(
                    "only an unclaimed job can be disposed of")
            self._accrue_storage(job, day)
            job = self._get("jobs", job_id, "job")
            notice = job["disposal_notice_days"]
            if (day - parse_date(job["ready_on"])).days < notice:
                raise ConflictError(
                    "disposal notice period has not elapsed")
            free_end = parse_date(job["ready_on"]) + timedelta(
                days=job["free_storage_days"])
            counting = [w for w in self.store.find("warnings",
                                                   job_id=job_id)
                        if parse_date(w["warned_on"]) > free_end]
            if len(counting) < job["disposal_min_warnings"]:
                raise ConflictError(
                    "not enough collection warnings after the free "
                    "storage period")
            grace = job["disposal_grace_days"]
            last_warning = max(parse_date(w["warned_on"])
                               for w in counting)
            if (day - last_warning).days < grace:
                raise ConflictError(
                    "final-warning grace period has not elapsed")
            balance = (job["total_cents"]
                       - self._net_paid("job", job_id)
                       - job["write_off_cents"])
            write_off = job["write_off_cents"] + max(0, balance)
            self.store.update("jobs", job_id, {
                "status": "disposed", "disposed_on": day.isoformat(),
                "write_off_cents": write_off})
            bike = self._get("bikes", job["bike_id"], "bike")
            self.store.update("bikes", bike["id"],
                              {"status": "disposed"})
            self.store.retire_identifier("serial",
                                         bike["serial_number"])
            self.store.retire_identifier("bike_tag", bike["tag_code"])
            self.store.retire_identifier("ticket", job["ticket_number"])
        return self.get_job(job_id)

    # -- service reminders -----------------------------------------
    def create_reminder(self, bike_id, due_date, kind="service",
                        notes=""):
        kind = require_enum(kind, "kind", REMINDER_KINDS)
        due = parse_date(due_date, "due_date").isoformat()
        with self.store.transaction():
            bike = self._get("bikes", bike_id, "bike")
            reminder_id = self.store.insert("reminders", {
                "bike_id": bike_id, "customer_id": bike["customer_id"],
                "kind": kind, "due_date": due, "status": "pending",
                "notes": optional_text(notes, "notes"),
                "completed_on": "", "created_at": self._now_iso()})
        return self._get("reminders", reminder_id, "reminder")

    def list_reminders(self, status="", bike_id=0):
        rows = self.store.all("reminders")
        if status:
            rows = [r for r in rows if r["status"] == status]
        if bike_id:
            rows = [r for r in rows if r["bike_id"] == bike_id]
        return rows

    def due_reminders(self, as_of=None, within_days=None):
        day = self._check_as_of(as_of)
        horizon_days = (self._setting_int("reminder_warning_days")
                        if within_days is None else require_int(
                            within_days, "within_days", 0, 3650))
        horizon = day + timedelta(days=horizon_days)
        rows = []
        for row in self.store.all("reminders"):
            if row["status"] != "pending":
                continue
            due = parse_date(row["due_date"])
            if due <= horizon:
                view = dict(row)
                view["overdue"] = due < day
                view["days_until_due"] = (due - day).days
                rows.append(view)
        return sorted(rows, key=lambda r: r["due_date"])

    def complete_reminder(self, reminder_id, dismiss=False):
        with self.store.transaction():
            row = self._get("reminders", reminder_id, "reminder")
            if row["status"] != "pending":
                raise ConflictError(f"reminder is {row['status']}")
            self.store.update("reminders", reminder_id, {
                "status": "dismissed" if dismiss else "done",
                "completed_on": self.today().isoformat()})
        return self._get("reminders", reminder_id, "reminder")

    # -- assignments / shifts / payroll ----------------------------
    def assign_mechanic(self, job_id, staff_id, stage="general",
                        piece_rate_cents=None, is_rework=False,
                        notes=""):
        stage = require_enum(stage, "stage", ASSIGNMENT_STAGES)
        is_rework = require_bool(is_rework, "is_rework")
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            staff = self._get("staff", staff_id, "staff")
            if not staff["active"]:
                raise ConflictError("staff member is inactive")
            if staff["currency"] != job["currency"]:
                raise ValidationError(
                    "staff currency does not match job currency")
            effective = (job["hold_from"] if job["status"] == "on_hold"
                         else job["status"])
            if effective not in ("in_repair", "quality_check"):
                raise ConflictError(
                    "assignments can only start while the job is in "
                    "repair or quality check (piece pay cannot be "
                    "created before the deposit gate or after the "
                    "bike is ready)")
            if is_rework:
                if job["rework_count"] == 0:
                    raise ConflictError(
                        "a rework assignment needs an actual rework "
                        "cycle")
                # One rework piece assignment per stage per rework
                # cycle: a single cycle can never pay the same
                # stage's piece rate repeatedly.  Cancelled
                # assignments do not consume the slot.
                existing = [row for row in self.store.find(
                    "assignments", job_id=job_id)
                    if row["is_rework"] and row["stage"] == stage
                    and row["status"] != "cancelled"]
                if len(existing) >= job["rework_count"]:
                    raise ConflictError(
                        "stage already has a rework assignment for "
                        "this rework cycle; piece rate pays once per "
                        "stage per cycle")
            if not is_rework:
                for row in self.store.find("assignments", job_id=job_id):
                    if (row["stage"] == stage
                            and row["status"] != "cancelled"
                            and not row["is_rework"]):
                        raise ConflictError(
                            "stage already assigned on this job; piece "
                            "rate pays once per stage unless declared "
                            "rework")
            rate = (staff["piece_rate_cents"]
                    if piece_rate_cents is None else require_cents(
                        piece_rate_cents, "piece_rate_cents"))
            assignment_id = self.store.insert("assignments", {
                "job_id": job_id, "staff_id": staff_id, "stage": stage,
                "status": "assigned", "piece_rate_cents": rate,
                "currency": job["currency"],
                "is_rework": int(is_rework), "started_on": "",
                "finished_on": "", "minutes": 0,
                "notes": optional_text(notes, "notes"),
                "created_at": self._now_iso()})
        return self._get("assignments", assignment_id, "assignment")

    def start_assignment(self, assignment_id, started_on=None):
        day = self._check_as_of(started_on, "started_on")
        with self.store.transaction():
            row = self._get("assignments", assignment_id, "assignment")
            if row["status"] != "assigned":
                raise ConflictError(
                    f"assignment is {row['status']}, not assigned")
            job = self._get("jobs", row["job_id"], "job")
            effective = (job["hold_from"] if job["status"] == "on_hold"
                         else job["status"])
            if effective not in ("in_repair", "quality_check"):
                raise ConflictError(
                    "assignment cannot start outside repair/QC")
            if day < parse_date(job["intake_on"]):
                raise ValidationError(
                    "started_on cannot precede the intake date")
            self.store.update("assignments", assignment_id, {
                "status": "in_progress", "started_on": day.isoformat()})
        return self._get("assignments", assignment_id, "assignment")

    def finish_assignment(self, assignment_id, minutes=0,
                          finished_on=None):
        day = self._check_as_of(finished_on, "finished_on")
        minutes = require_int(minutes, "minutes", 0, 100000)
        with self.store.transaction():
            row = self._get("assignments", assignment_id, "assignment")
            if row["status"] not in ("assigned", "in_progress"):
                raise ConflictError(
                    f"assignment is {row['status']}")
            job = self._get("jobs", row["job_id"], "job")
            if job["status"] in ("cancelled", "disposed"):
                raise ConflictError(
                    "cannot finish an assignment on a "
                    f"{job['status']} job")
            if day < parse_date(job["intake_on"]):
                raise ValidationError(
                    "finished_on cannot precede the intake date")
            if row["started_on"] and day < parse_date(
                    row["started_on"]):
                raise ValidationError(
                    "finished_on cannot precede started_on")
            self.store.update("assignments", assignment_id, {
                "status": "done", "finished_on": day.isoformat(),
                "started_on": row["started_on"] or day.isoformat(),
                "minutes": minutes})
        return self._get("assignments", assignment_id, "assignment")

    def cancel_assignment(self, assignment_id):
        with self.store.transaction():
            row = self._get("assignments", assignment_id, "assignment")
            if row["status"] == "done":
                raise ConflictError("a done assignment cannot be "
                                    "cancelled")
            self.store.update("assignments", assignment_id,
                              {"status": "cancelled"})
        return self._get("assignments", assignment_id, "assignment")

    def list_assignments(self, job_id=0, staff_id=0, status=""):
        rows = self.store.all("assignments")
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        if staff_id:
            rows = [r for r in rows if r["staff_id"] == staff_id]
        if status:
            rows = [r for r in rows if r["status"] == status]
        return rows

    def add_shift(self, staff_id, work_date, start_minute, end_minute,
                  notes=""):
        day = parse_date(work_date, "work_date")
        start_minute = require_int(start_minute, "start_minute", 0, 1439)
        end_minute = require_int(end_minute, "end_minute", 1, 1440)
        if end_minute <= start_minute:
            raise ValidationError("shift must end after it starts")
        with self.store.transaction():
            staff = self._get("staff", staff_id, "staff")
            if not staff["active"]:
                raise ConflictError("staff member is inactive")
            for row in self.store.find("shifts", staff_id=staff_id):
                if not row["active"] or row["work_date"] != \
                        day.isoformat():
                    continue
                if start_minute < row["end_minute"] and \
                        row["start_minute"] < end_minute:
                    raise ConflictError("shift overlaps an existing "
                                        "shift for this staff member")
            shift_id = self.store.insert("shifts", {
                "staff_id": staff_id, "work_date": day.isoformat(),
                "start_minute": start_minute, "end_minute": end_minute,
                "minutes": end_minute - start_minute,
                "hourly_rate_cents": staff["hourly_rate_cents"],
                "currency": staff["currency"],
                "notes": optional_text(notes, "notes"), "active": 1,
                "created_at": self._now_iso()})
        return self._get("shifts", shift_id, "shift")

    def list_shifts(self, staff_id=0, date_from="", date_to=""):
        rows = [r for r in self.store.all("shifts") if r["active"]]
        if staff_id:
            rows = [r for r in rows if r["staff_id"] == staff_id]
        if date_from:
            start = parse_date(date_from, "date_from").isoformat()
            rows = [r for r in rows if r["work_date"] >= start]
        if date_to:
            end = parse_date(date_to, "date_to").isoformat()
            rows = [r for r in rows if r["work_date"] <= end]
        return rows

    def delete_shift(self, shift_id):
        with self.store.transaction():
            self._get("shifts", shift_id, "shift")
            self.store.update("shifts", shift_id, {"active": 0})
        return self._get("shifts", shift_id, "shift")

    def payroll(self, date_from, date_to):
        """Hourly + piece + commission, grouped by currency.

        Rate snapshots are taken from the shift/assignment/payment
        rows, so later rate changes never rewrite history.  Future
        shifts/assignments earn nothing.  Commission is net of
        refunds, attributed to whoever earned it on the original
        payments.  A mechanic never ultimately earns both piece
        rate and commission on the same job: commission earned
        before the piece assignment finishes is clawed back in the
        finishing period, and later commission events on that job
        are suppressed.
        """
        start = parse_date(date_from, "date_from")
        end = parse_date(date_to, "date_to")
        if end < start:
            raise ValidationError("date_to precedes date_from")
        if end > self.today():
            raise ValidationError("date_to cannot be in the future")
        rows = {}

        def bucket(staff_id, currency):
            key = (staff_id, currency)
            if key not in rows:
                staff = self.store.get("staff", staff_id)
                rows[key] = {
                    "staff_id": staff_id,
                    "name": staff["name"] if staff else "",
                    "currency": currency, "hourly_cents": 0,
                    "piece_cents": 0, "commission_cents": 0,
                    "total_cents": 0, "shift_minutes": 0,
                    "assignments_done": 0}
            return rows[key]

        for shift in self.store.all("shifts"):
            if not shift["active"]:
                continue
            day = parse_date(shift["work_date"])
            if not start <= day <= end or day > self.today():
                continue
            entry = bucket(shift["staff_id"], shift["currency"])
            entry["hourly_cents"] += round_half_up(
                shift["minutes"] * shift["hourly_rate_cents"], 60)
            entry["shift_minutes"] += shift["minutes"]
        # Piece pay in period, and the earliest done-assignment
        # finish per (staff, job) for the piece/commission rule.
        piece_finish = {}
        for assignment in self.store.all("assignments"):
            if assignment["status"] != "done" or \
                    not assignment["finished_on"]:
                continue
            finished = parse_date(assignment["finished_on"])
            key = (assignment["staff_id"], assignment["job_id"])
            if key not in piece_finish or finished < piece_finish[key]:
                piece_finish[key] = finished
            if not start <= finished <= end or finished > self.today():
                continue
            entry = bucket(assignment["staff_id"],
                           assignment["currency"])
            entry["piece_cents"] += assignment["piece_rate_cents"]
            entry["assignments_done"] += 1
        # Commission events.  A refund reverses commission from the
        # staff who earned it on the original payments for that
        # target (most recent payment first), whatever staff id --
        # if any -- the refund itself was recorded with, so
        # commission is net of refunds in the normal workflow and a
        # refund recorded by someone else never docks them.
        events = []  # (staff_id, currency, day, cents, job_id)
        lots = {}    # (target_type, target_id) -> commission lots
        payments = sorted(self.store.all("payments"),
                          key=lambda r: (r["created_on"], r["id"]))
        for payment in payments:
            day = parse_date(payment["created_on"])
            job_id = (payment["target_id"]
                      if payment["target_type"] == "job" else 0)
            if payment["kind"] in ("payment", "deposit"):
                if not payment["staff_id"] or \
                        not payment["commission_bps"]:
                    continue
                commission = bps_of(payment["amount_cents"],
                                    payment["commission_bps"])
                events.append([payment["staff_id"],
                               payment["currency"], day, commission,
                               job_id])
                lots.setdefault(
                    (payment["target_type"], payment["target_id"]),
                    []).append({
                        "staff_id": payment["staff_id"],
                        "currency": payment["currency"],
                        "bps": payment["commission_bps"],
                        "remaining": payment["amount_cents"],
                        "commission_remaining": commission,
                        "job_id": job_id})
            elif payment["kind"] == "refund":
                amount = payment["amount_cents"]
                target_lots = lots.get(
                    (payment["target_type"], payment["target_id"]), [])
                for lot in reversed(target_lots):
                    if amount <= 0:
                        break
                    if lot["remaining"] <= 0:
                        continue
                    chunk = min(amount, lot["remaining"])
                    if chunk == lot["remaining"]:
                        reversal = lot["commission_remaining"]
                    else:
                        reversal = min(
                            bps_of(chunk, lot["bps"]),
                            lot["commission_remaining"])
                    lot["remaining"] -= chunk
                    lot["commission_remaining"] -= reversal
                    amount -= chunk
                    if reversal:
                        events.append([lot["staff_id"],
                                       lot["currency"], day,
                                       -reversal, lot["job_id"]])
        # Piece + commission on the same job never both stand, but
        # timing matters: commission earned before the piece
        # assignment finishes is paid in its own period and clawed
        # back in the period the assignment finishes (so a period
        # payroll run before the finish is not underpaid, and the
        # commission is not lost); commission events after the
        # finish are suppressed outright.
        kept = []
        clawback = {}
        for staff_id, currency, day, cents, job_id in events:
            finish = piece_finish.get((staff_id, job_id)) \
                if job_id else None
            if finish is not None and day > finish:
                continue
            kept.append((staff_id, currency, day, cents))
            if finish is not None:
                key = (staff_id, currency, finish)
                clawback[key] = clawback.get(key, 0) + cents
        for (staff_id, currency, finish), cents in clawback.items():
            if cents:
                kept.append((staff_id, currency, finish, -cents))
        for staff_id, currency, day, cents in kept:
            if start <= day <= end:
                bucket(staff_id, currency)["commission_cents"] += cents
        result = []
        for entry in rows.values():
            entry["total_cents"] = (entry["hourly_cents"]
                                    + entry["piece_cents"]
                                    + entry["commission_cents"])
            result.append(entry)
        return sorted(result, key=lambda r: (r["staff_id"],
                                             r["currency"]))

    # -- expenses --------------------------------------------------
    def add_expense(self, category, description, amount_cents,
                    currency=None, spent_on=None, vendor="", notes=""):
        day = self._check_as_of(spent_on, "spent_on")
        values = {
            "category": require_enum(category, "category",
                                     EXPENSE_CATEGORIES),
            "description": require_text(description, "description"),
            "amount_cents": require_cents(amount_cents, "amount_cents",
                                          minimum=1),
            "currency": validate_currency(
                currency or self.store.setting("currency", "USD")),
            "spent_on": day.isoformat(),
            "vendor": optional_text(vendor, "vendor"),
            "notes": optional_text(notes, "notes"), "active": 1,
            "created_at": self._now_iso(),
        }
        with self.store.transaction():
            expense_id = self.store.insert("expenses", values)
        return self._get("expenses", expense_id, "expense")

    def list_expenses(self, category=""):
        rows = [r for r in self.store.all("expenses") if r["active"]]
        if category:
            require_enum(category, "category", EXPENSE_CATEGORIES)
            rows = [r for r in rows if r["category"] == category]
        return rows

    def delete_expense(self, expense_id):
        with self.store.transaction():
            self._get("expenses", expense_id, "expense")
            self.store.update("expenses", expense_id, {"active": 0})
        return self._get("expenses", expense_id, "expense")

    # -- demo ------------------------------------------------------
    def demo_seed(self, data):
        if not isinstance(data, dict):
            raise ValidationError("demo data must be an object")
        if self.store.count("customers"):
            return {"seeded": False,
                    "reason": "database is not empty"}
        if data.get("settings"):
            self.update_settings(**data["settings"])
        customers = [self.add_customer(**row)
                     for row in data.get("customers", [])]
        staff = [self.add_staff(**row) for row in data.get("staff", [])]
        labor = [self.add_labor(**row) for row in data.get("labor", [])]
        parts = [self.add_part(**row) for row in data.get("parts", [])]
        bikes = []
        for row in data.get("bikes", []):
            row = dict(row)
            index = row.pop("customer_index", 0)
            row["customer_id"] = customers[index]["id"]
            bikes.append(self.add_bike(**row))
        jobs = []
        for row in data.get("jobs", []):
            row = dict(row)
            customer = customers[row.pop("customer_index", 0)]
            bike = bikes[row.pop("bike_index", 0)]
            jobs.append(self.create_job(customer["id"], bike["id"],
                                        row.pop("kind"),
                                        row.pop("lines", []), **row))
        for row in data.get("gift_cards", []):
            self.issue_gift_card(**row)
        for row in data.get("expenses", []):
            self.add_expense(**row)
        return {"seeded": True, "customers": len(customers),
                "staff": len(staff), "labor": len(labor),
                "parts": len(parts), "bikes": len(bikes),
                "jobs": len(jobs)}
