"""Transactional service layer for FrameDesk Pro.

Every mutation runs inside one BEGIN IMMEDIATE transaction on the
serialized store: a rejected operation rolls back completely, and
concurrent payments can never over-collect a balance. Money is
integer cents; dimensions are integer millimetres; currencies are
never mixed or converted. Idempotency keys make retries of payments,
deposits, gift-card issue/redeem, stock moves, material cutting and
retail sales exactly-once.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from . import domain as d
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store, canonical_identifier


class FrameService:
    def __init__(self, db_path="framedesk.db", clock=None):
        self.store = Store(db_path)
        self._clock = clock  # callable -> aware datetime, for tests

    def close(self):
        self.store.close()

    def now(self):
        if self._clock:
            moment = self._clock()
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            return moment.astimezone(timezone.utc)
        return datetime.now(timezone.utc)

    def today(self):
        return self.now().astimezone(self.shop_tz()).date()

    def _stamp(self):
        return self.now().isoformat()

    def shop_tz(self):
        return d.shop_timezone(self.store.setting("timezone", "UTC"))

    # -- settings ---------------------------------------------------------
    def settings(self):
        rows = {r["key"]: r["value"]
                for r in self.store.all("settings")}
        return {k: rows.get(k, v)
                for k, v in d.DEFAULT_SETTINGS.items()}

    def _setting_int(self, key):
        raw = self.store.setting(key, d.DEFAULT_SETTINGS[key])
        try:
            return int(raw)
        except (TypeError, ValueError):
            raise ValidationError(f"setting {key} is not a number")

    def update_settings(self, **values):
        if not values:
            raise ValidationError("no settings given")
        cleaned = {k: _validate_setting(k, v)
                   for k, v in values.items()}
        with self.store.transaction():
            if "currency" in cleaned and \
                    cleaned["currency"] != self._shop_currency():
                self._check_currency_change_allowed(
                    cleaned["currency"])
            for key, value in cleaned.items():
                self.store.set_setting(key, value)
            return self.settings()

    def _check_currency_change_allowed(self, new_currency):
        """The shop currency denominates account balances, catalog
        and inventory prices, staff hourly rates and credit
        limits, none of which carry a conversion. Changing it
        after any of those exist would silently re-denominate
        money, so it is only allowed on a studio that has not
        entered money yet (currencies are never converted)."""
        blockers = []
        if any(c["account_balance_cents"]
               for c in self.store.all("customers")):
            blockers.append("outstanding account balances")
        if any(c["credit_limit_cents"]
               for c in self.store.all("customers")):
            blockers.append("customer credit limits")
        if self.store.count("inventory_items"):
            blockers.append("inventory prices")
        if any(st["hourly_rate_cents"]
               for st in self.store.all("staff")):
            blockers.append("staff hourly rates")
        if any(sv["price_cents"]
               for sv in self.store.all("service_catalog")):
            blockers.append("service catalog prices")
        for table, label in (("jobs", "jobs"),
                             ("retail_sales", "retail sales"),
                             ("gift_cards", "gift cards"),
                             ("payments", "payments"),
                             ("expenses", "expenses"),
                             ("shifts", "shifts")):
            if self.store.count(table):
                blockers.append(label)
        if any(a["declared_value_cents"]
               for a in self.store.all("artworks")):
            blockers.append("declared artwork values")
        if blockers:
            raise ConflictError(
                "shop currency cannot change to "
                f"{new_currency} while the studio has "
                + ", ".join(blockers)
                + "; existing money is denominated in "
                f"{self._shop_currency()} and currencies are "
                "never converted. Set the currency before "
                "entering prices, rates or balances.")

    # -- helpers ------------------------------------------------------------
    def _get(self, table, row_id, label):
        d.require_int(row_id, f"{label}_id", 1)
        row = self.store.get(table, row_id)
        if row is None:
            raise NotFoundError(f"{label} {row_id} not found")
        return row

    def _active(self, table, row_id, label):
        row = self._get(table, row_id, label)
        if not row.get("active", 1):
            raise ConflictError(f"{label} {row_id} is inactive")
        return row

    def _idempotent(self, key, operation, fingerprint, create):
        """Run create() exactly once per idempotency key.

        Caller holds the transaction. A replay with the same key and
        fingerprint returns the original result id; the same key with
        a different fingerprint is a conflict, never a second charge.
        """
        if not key:
            return create()
        key = d.require_text(key, "idempotency_key", max_len=200)
        # A padded stored key (e.g. from a restore) is the same
        # key; exact lookup would let the operation run twice.
        existing = next(
            (row for row in self.store.all("idempotency_keys")
             if str(row["key"]).strip() == key), None)
        if existing:
            if existing["operation"] != operation or \
                    existing["fingerprint"] != fingerprint:
                raise ConflictError(
                    "idempotency key was already used for a "
                    "different operation")
            return existing["result_id"]
        result_id = create()
        self.store.insert("idempotency_keys", {
            "key": key, "operation": operation,
            "fingerprint": fingerprint, "result_id": result_id,
            "created_at": self._stamp()})
        return result_id

    @staticmethod
    def _fingerprint(*parts):
        raw = json.dumps(parts, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()

    def _shop_currency(self):
        return self.store.setting("currency", "USD")

    def _require_account_currency(self, currency, customer=None):
        if currency != self._shop_currency():
            raise ValidationError(
                "on-account balances are kept in the shop currency "
                f"({self._shop_currency()}); currencies are never "
                "converted")
        frozen = (customer or {}).get("account_currency") or ""
        if frozen and frozen != currency:
            raise ValidationError(
                "this customer's account balance is denominated "
                f"in {frozen}; currencies are never converted")

    def _set_account_balance(self, customer, new_balance,
                             currency=""):
        """Write an account balance with its frozen currency.

        The currency is frozen when a balance first arises and
        cleared only when the balance returns to zero, so a later
        shop-currency change can never re-denominate money owed.
        """
        frozen = customer.get("account_currency") or currency
        self.store.update("customers", customer["id"], {
            "account_balance_cents": new_balance,
            "account_currency": frozen if new_balance else ""})

    def _account_currency(self, customer):
        return customer.get("account_currency") \
            or self._shop_currency()

    def _require_not_future(self, day, field="as_of"):
        if day > self.today():
            raise ValidationError(
                f"{field} cannot be in the future "
                f"({day.isoformat()} is after "
                f"{self.today().isoformat()})")
        return day

    def _as_of(self, as_of, field="as_of"):
        day = d.parse_date(as_of, field) if as_of else self.today()
        return self._require_not_future(day, field)

    def _find_by_code(self, table, column, code):
        """Padding- and case-insensitive code identity lookup,
        so a restored padded service/SKU/tag/ticket/invoice/
        gift code still blocks (and is found by) its clean
        form."""
        folded = canonical_identifier(code)
        for row in self.store.all(table):
            if canonical_identifier(row[column]) == folded:
                return row
        return None

    def _commission_snapshot(self, staff_id):
        if not staff_id:
            return 0
        return self._active("staff", staff_id, "staff")[
            "commission_bps"]

    # -- customers ------------------------------------------------------------
    def add_customer(self, name, phone="", email="", address="",
                     source="walk_in", credit_limit_cents=0,
                     notes=""):
        name = d.require_text(name, "name", max_len=200)
        phone = d.validate_phone(phone)
        email = d.validate_email(email)
        if not phone and not email:
            raise ValidationError(
                "a customer needs a phone number or an email")
        d.require_enum(source, "source", d.CUSTOMER_SOURCES)
        d.require_cents(credit_limit_cents, "credit_limit_cents")
        with self.store.transaction():
            self._check_contact_unique(phone, email)
            cid = self.store.insert("customers", {
                "name": name, "phone": phone, "email": email,
                "address": d.optional_text(address, "address"),
                "source": source,
                "credit_limit_cents": credit_limit_cents,
                "account_balance_cents": 0, "account_currency": "",
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp()})
            return self.get_customer(cid)

    def _check_contact_unique(self, phone, email, exclude_id=0):
        norm_phone = d.normalize_phone(phone)
        for row in self.store.all("customers"):
            if row["id"] == exclude_id or not row["active"]:
                continue
            if norm_phone and \
                    d.normalize_phone(row["phone"]) == norm_phone:
                raise ConflictError(
                    "an active customer already uses this phone")
            if email and canonical_identifier(row["email"]) \
                    == canonical_identifier(email):
                raise ConflictError(
                    "an active customer already uses this email")

    def update_customer(self, customer_id, **fields):
        allowed = {"name", "phone", "email", "address", "source",
                   "credit_limit_cents", "notes"}
        d.check_no_unknown(fields, allowed, "customer fields")
        if not fields:
            raise ValidationError("no fields to update")
        with self.store.transaction():
            customer = self._get("customers", customer_id, "customer")
            updates = {}
            if "name" in fields:
                updates["name"] = d.require_text(
                    fields["name"], "name", max_len=200)
            if "phone" in fields:
                updates["phone"] = d.validate_phone(fields["phone"])
            if "email" in fields:
                updates["email"] = d.validate_email(fields["email"])
            if "address" in fields:
                updates["address"] = d.optional_text(
                    fields["address"], "address")
            if "source" in fields:
                updates["source"] = d.require_enum(
                    fields["source"], "source", d.CUSTOMER_SOURCES)
            if "credit_limit_cents" in fields:
                limit = d.require_cents(
                    fields["credit_limit_cents"],
                    "credit_limit_cents")
                if limit < customer["account_balance_cents"]:
                    raise ValidationError(
                        "credit limit cannot drop below the current "
                        "account balance")
                updates["credit_limit_cents"] = limit
            if "notes" in fields:
                updates["notes"] = d.optional_text(
                    fields["notes"], "notes")
            phone = updates.get("phone", customer["phone"])
            email = updates.get("email", customer["email"])
            if not phone and not email:
                raise ValidationError(
                    "a customer needs a phone number or an email")
            self._check_contact_unique(phone, email,
                                       exclude_id=customer_id)
            self.store.update("customers", customer_id, updates)
            return self.get_customer(customer_id)

    def deactivate_customer(self, customer_id):
        with self.store.transaction():
            customer = self._get("customers", customer_id, "customer")
            if not customer["active"]:
                raise ConflictError("customer is already inactive")
            if customer["account_balance_cents"]:
                raise ConflictError(
                    "customer has an outstanding account balance")
            open_jobs = [j for j in self.store.find(
                "jobs", customer_id=customer_id)
                if j["status"] in d.ACTIVE_JOB_STATUSES]
            if open_jobs:
                raise ConflictError(
                    "customer has open framing jobs")
            self.store.update("customers", customer_id, {"active": 0})
            return self.get_customer(customer_id)

    def reactivate_customer(self, customer_id):
        with self.store.transaction():
            customer = self._get("customers", customer_id, "customer")
            if customer["active"]:
                raise ConflictError("customer is already active")
            self._check_contact_unique(customer["phone"],
                                       customer["email"],
                                       exclude_id=customer_id)
            self.store.update("customers", customer_id, {"active": 1})
            return self.get_customer(customer_id)

    def get_customer(self, customer_id):
        return self._get("customers", customer_id, "customer")

    def list_customers(self, active_only=True, search=""):
        rows = self.store.all("customers")
        if active_only:
            rows = [r for r in rows if r["active"]]
        if search:
            needle = str(search).lower()
            rows = [r for r in rows
                    if needle in r["name"].lower()
                    or needle in r["email"].lower()
                    or needle in r["phone"].lower()]
        return rows

    def customer_statement(self, customer_id):
        customer = self.get_customer(customer_id)
        jobs = self.store.find("jobs", customer_id=customer_id)
        payments = self.store.find("payments",
                                   customer_id=customer_id)
        by_currency = {}
        for job in jobs:
            if job["status"] in ("cancelled", "disposed"):
                continue
            paid = self._job_paid(job["id"])
            bucket = by_currency.setdefault(job["currency"], {
                "jobs": 0, "total_cents": 0, "paid_cents": 0,
                "balance_cents": 0})
            bucket["jobs"] += 1
            bucket["total_cents"] += job["total_cents"]
            bucket["paid_cents"] += paid
            bucket["balance_cents"] += job["total_cents"] - paid
        return {"customer": customer, "jobs": jobs,
                "payments": payments, "by_currency": by_currency,
                "account_balance_cents":
                    customer["account_balance_cents"],
                "account_currency":
                    self._account_currency(customer)}

    def settle_account(self, customer_id, amount_cents, method="cash",
                       staff_id=0, reference="",
                       idempotency_key=""):
        d.require_cents(amount_cents, "amount_cents", 1)
        d.require_enum(method, "method",
                       ("cash", "card", "bank_transfer", "other"))
        with self.store.transaction():
            fingerprint = self._fingerprint(
                "settle", customer_id, amount_cents, method,
                staff_id or 0, reference or "")

            def create():
                customer = self._get("customers", customer_id,
                                     "customer")
                if amount_cents > customer["account_balance_cents"]:
                    raise ValidationError(
                        "settlement exceeds the account balance of "
                        f"{customer['account_balance_cents']}")
                self._set_account_balance(
                    customer,
                    customer["account_balance_cents"]
                    - amount_cents)
                return self.store.insert("payments", {
                    "kind": "account_settlement", "job_id": 0,
                    "retail_sale_id": 0, "customer_id": customer_id,
                    "gift_card_id": 0, "amount_cents": amount_cents,
                    "method": method,
                    "currency": self._account_currency(customer),
                    "staff_id": staff_id or 0,
                    "reference": d.optional_text(reference,
                                                 "reference"),
                    "idempotency_key": idempotency_key or "",
                    "commission_bps":
                        self._commission_snapshot(staff_id),
                    "created_at": self._stamp()})

            pid = self._idempotent(idempotency_key, "settle_account",
                                   fingerprint, create)
            return self._get("payments", pid, "payment")

    # -- staff ------------------------------------------------------------------
    def add_staff(self, name, role="framer", email="", phone="",
                  hourly_rate_cents=0, piece_rate_bps=0,
                  commission_bps=0, certification="",
                  certification_expires_on="",
                  insurance_expires_on="", notes=""):
        name = d.require_text(name, "name", max_len=200)
        d.require_enum(role, "role", d.STAFF_ROLES)
        email = d.validate_email(email)
        phone = d.validate_phone(phone)
        d.require_cents(hourly_rate_cents, "hourly_rate_cents")
        d.require_int(piece_rate_bps, "piece_rate_bps", 0, 10000)
        d.require_int(commission_bps, "commission_bps", 0, 10000)
        with self.store.transaction():
            self._check_staff_contact_unique(phone, email)
            sid = self.store.insert("staff", {
                "name": name, "role": role, "email": email,
                "phone": phone,
                "hourly_rate_cents": hourly_rate_cents,
                "piece_rate_bps": piece_rate_bps,
                "commission_bps": commission_bps,
                "certification": d.optional_text(certification,
                                                 "certification"),
                "certification_expires_on": d.optional_date(
                    certification_expires_on,
                    "certification_expires_on"),
                "insurance_expires_on": d.optional_date(
                    insurance_expires_on, "insurance_expires_on"),
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp()})
            return self.get_staff(sid)

    def _check_staff_contact_unique(self, phone, email,
                                    exclude_id=0):
        norm_phone = d.normalize_phone(phone)
        for row in self.store.all("staff"):
            if row["id"] == exclude_id or not row["active"]:
                continue
            if norm_phone and \
                    d.normalize_phone(row["phone"]) == norm_phone:
                raise ConflictError(
                    "an active staff member already uses this "
                    "phone")
            if email and canonical_identifier(row["email"]) \
                    == canonical_identifier(email):
                raise ConflictError(
                    "an active staff member already uses this "
                    "email")

    def update_staff(self, staff_id, **fields):
        allowed = {"name", "role", "email", "phone",
                   "hourly_rate_cents", "piece_rate_bps",
                   "commission_bps", "certification",
                   "certification_expires_on", "insurance_expires_on",
                   "notes"}
        d.check_no_unknown(fields, allowed, "staff fields")
        if not fields:
            raise ValidationError("no fields to update")
        with self.store.transaction():
            staff = self._get("staff", staff_id, "staff")
            updates = {}
            for key, value in fields.items():
                if key == "name":
                    updates[key] = d.require_text(value, key,
                                                  max_len=200)
                elif key == "role":
                    updates[key] = d.require_enum(value, key,
                                                  d.STAFF_ROLES)
                elif key == "email":
                    updates[key] = d.validate_email(value)
                elif key == "phone":
                    updates[key] = d.validate_phone(value)
                elif key == "hourly_rate_cents":
                    updates[key] = d.require_cents(value, key)
                elif key in ("piece_rate_bps", "commission_bps"):
                    updates[key] = d.require_int(value, key, 0, 10000)
                elif key.endswith("_expires_on"):
                    updates[key] = d.optional_date(value, key)
                else:
                    updates[key] = d.optional_text(value, key)
            self._check_staff_contact_unique(
                updates.get("phone", staff["phone"]),
                updates.get("email", staff["email"]),
                exclude_id=staff_id)
            self.store.update("staff", staff_id, updates)
            return self.get_staff(staff_id)

    def deactivate_staff(self, staff_id):
        with self.store.transaction():
            staff = self._get("staff", staff_id, "staff")
            if not staff["active"]:
                raise ConflictError("staff member is already inactive")
            open_assignments = [a for a in self.store.find(
                "assignments", staff_id=staff_id)
                if a["status"] in ("assigned", "in_progress")]
            if open_assignments:
                raise ConflictError(
                    "staff member has open bench assignments")
            self.store.update("staff", staff_id, {"active": 0})
            return self.get_staff(staff_id)

    def get_staff(self, staff_id):
        return self._get("staff", staff_id, "staff")

    def list_staff(self, active_only=True):
        rows = self.store.all("staff")
        return [r for r in rows if r["active"]] if active_only \
            else rows

    def staff_expiry_warnings(self, as_of=None):
        day = self._as_of(as_of)
        horizon = day + timedelta(
            days=self._setting_int("insurance_warn_days"))
        warnings = []
        for staff in self.list_staff():
            for field in ("certification_expires_on",
                          "insurance_expires_on"):
                if staff[field]:
                    expires = d.parse_date(staff[field])
                    if expires <= horizon:
                        warnings.append({
                            "staff_id": staff["id"],
                            "name": staff["name"], "field": field,
                            "expires_on": staff[field],
                            "expired": expires < day,
                            "days_left": (expires - day).days})
        return warnings

    # -- service catalog ----------------------------------------------------------
    def add_service(self, code, name, category="other", unit="job",
                    price_cents=0, turnaround_days=0, notes=""):
        code = d.validate_code(code)
        name = d.require_text(name, "name", max_len=200)
        d.require_enum(category, "category", d.SERVICE_CATEGORIES)
        d.require_enum(unit, "unit", d.PRICE_UNITS)
        d.require_cents(price_cents, "price_cents")
        d.require_int(turnaround_days, "turnaround_days", 0, 3650)
        with self.store.transaction():
            if self._find_by_code("service_catalog", "code", code):
                raise ConflictError(
                    f"service code {code} already exists")
            sid = self.store.insert("service_catalog", {
                "code": code, "name": name, "category": category,
                "unit": unit, "price_cents": price_cents,
                "turnaround_days": turnaround_days,
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp()})
            return self.get_service(sid)

    def update_service(self, service_id, **fields):
        allowed = {"name", "category", "unit", "price_cents",
                   "turnaround_days", "notes"}
        d.check_no_unknown(fields, allowed, "service fields")
        if not fields:
            raise ValidationError("no fields to update")
        with self.store.transaction():
            self._get("service_catalog", service_id, "service")
            updates = {}
            for key, value in fields.items():
                if key == "name":
                    updates[key] = d.require_text(value, key,
                                                  max_len=200)
                elif key == "category":
                    updates[key] = d.require_enum(
                        value, key, d.SERVICE_CATEGORIES)
                elif key == "unit":
                    updates[key] = d.require_enum(value, key,
                                                  d.PRICE_UNITS)
                elif key == "price_cents":
                    updates[key] = d.require_cents(value, key)
                elif key == "turnaround_days":
                    updates[key] = d.require_int(value, key, 0, 3650)
                else:
                    updates[key] = d.optional_text(value, key)
            self.store.update("service_catalog", service_id, updates)
            return self.get_service(service_id)

    def deactivate_service(self, service_id):
        with self.store.transaction():
            service = self._get("service_catalog", service_id,
                                "service")
            if not service["active"]:
                raise ConflictError("service is already inactive")
            self.store.update("service_catalog", service_id,
                              {"active": 0})
            return self.get_service(service_id)

    def get_service(self, service_id):
        return self._get("service_catalog", service_id, "service")

    def get_service_by_code(self, code):
        row = self._find_by_code("service_catalog", "code", code)
        if row is None:
            raise NotFoundError(f"service {code} not found")
        return row

    def list_services(self, active_only=True):
        rows = self.store.all("service_catalog")
        return [r for r in rows if r["active"]] if active_only \
            else rows

    # -- materials inventory --------------------------------------------------------
    def add_inventory_item(self, sku, name, category="other",
                           unit="piece", price_basis="per_piece",
                           quantity=0, reorder_level=0, cost_cents=0,
                           retail_price_cents=0, profile_width_mm=0,
                           sheet_width_mm=0, sheet_height_mm=0,
                           supplier="", notes=""):
        sku = d.validate_code(sku, "sku")
        name = d.require_text(name, "name", max_len=200)
        d.require_enum(category, "category", d.INVENTORY_CATEGORIES)
        d.require_enum(unit, "unit", d.INVENTORY_UNITS)
        d.require_enum(price_basis, "price_basis", d.PRICE_BASES)
        if category in d.CATEGORY_UNITS and \
                unit not in d.CATEGORY_UNITS[category]:
            raise ValidationError(
                f"{category} is stocked in "
                f"{'/'.join(d.CATEGORY_UNITS[category])}, not {unit}")
        if category in d.CATEGORY_BASES and \
                price_basis not in d.CATEGORY_BASES[category]:
            raise ValidationError(
                f"{category} is priced "
                f"{'/'.join(d.CATEGORY_BASES[category])}, not "
                f"{price_basis}")
        d.require_int(quantity, "quantity", 0, d.MAX_QUANTITY)
        d.require_int(reorder_level, "reorder_level", 0,
                      d.MAX_QUANTITY)
        d.require_cents(cost_cents, "cost_cents")
        d.require_cents(retail_price_cents, "retail_price_cents")
        d.require_mm(profile_width_mm, "profile_width_mm", 0,
                     d.MAX_MOULDING_WIDTH_MM)
        d.require_mm(sheet_width_mm, "sheet_width_mm", 0,
                     d.MAX_SHEET_MM)
        d.require_mm(sheet_height_mm, "sheet_height_mm", 0,
                     d.MAX_SHEET_MM)
        if category == "moulding" and not profile_width_mm:
            raise ValidationError(
                "a moulding needs its profile_width_mm")
        if unit == "sheet" and not (sheet_width_mm
                                    and sheet_height_mm):
            raise ValidationError(
                "sheet stock needs sheet_width_mm and "
                "sheet_height_mm so cuts can be planned")
        with self.store.transaction():
            if self._find_by_code("inventory_items", "sku", sku):
                raise ConflictError(f"SKU {sku} already exists")
            iid = self.store.insert("inventory_items", {
                "sku": sku, "name": name, "category": category,
                "unit": unit, "price_basis": price_basis,
                "quantity": quantity, "reorder_level": reorder_level,
                "cost_cents": cost_cents,
                "retail_price_cents": retail_price_cents,
                "profile_width_mm": profile_width_mm,
                "sheet_width_mm": sheet_width_mm,
                "sheet_height_mm": sheet_height_mm,
                "supplier": d.optional_text(supplier, "supplier"),
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp()})
            if quantity:
                self.store.insert("stock_moves", {
                    "item_id": iid, "delta": quantity,
                    "balance_after": quantity, "reason": "receive",
                    "job_id": 0, "retail_sale_id": 0,
                    "notes": "opening stock",
                    "created_at": self._stamp()})
            return self.get_inventory_item(iid)

    def update_inventory_item(self, item_id, **fields):
        allowed = {"name", "reorder_level", "cost_cents",
                   "retail_price_cents", "profile_width_mm",
                   "sheet_width_mm", "sheet_height_mm", "supplier",
                   "notes"}
        d.check_no_unknown(fields, allowed, "inventory fields")
        if not fields:
            raise ValidationError("no fields to update")
        with self.store.transaction():
            self._get("inventory_items", item_id, "inventory item")
            if {"profile_width_mm", "sheet_width_mm",
                    "sheet_height_mm"} & set(fields):
                chosen_open = any(
                    item_id in (j["moulding_item_id"],
                                j["mat_item_id"], j["glass_item_id"],
                                j["backing_item_id"])
                    and j["status"] in d.ACTIVE_JOB_STATUSES
                    for j in self.store.all("jobs"))
                cut = bool(self.store.find("cut_records",
                                           item_id=item_id))
                if chosen_open or cut:
                    raise ConflictError(
                        "material dimensions are frozen while the "
                        "item is chosen on an open job or has cut "
                        "records; the cut plan depends on them")
            updates = {}
            for key, value in fields.items():
                if key == "name":
                    updates[key] = d.require_text(value, key,
                                                  max_len=200)
                elif key == "reorder_level":
                    updates[key] = d.require_int(
                        value, key, 0, d.MAX_QUANTITY)
                elif key in ("cost_cents", "retail_price_cents"):
                    updates[key] = d.require_cents(value, key)
                elif key == "profile_width_mm":
                    updates[key] = d.require_mm(
                        value, key, 0, d.MAX_MOULDING_WIDTH_MM)
                elif key in ("sheet_width_mm", "sheet_height_mm"):
                    updates[key] = d.require_mm(
                        value, key, 0, d.MAX_SHEET_MM)
                else:
                    updates[key] = d.optional_text(value, key)
            self.store.update("inventory_items", item_id, updates)
            return self.get_inventory_item(item_id)

    def deactivate_inventory_item(self, item_id):
        with self.store.transaction():
            item = self._get("inventory_items", item_id,
                             "inventory item")
            if not item["active"]:
                raise ConflictError("item is already inactive")
            self.store.update("inventory_items", item_id,
                              {"active": 0})
            return self.get_inventory_item(item_id)

    def get_inventory_item(self, item_id):
        return self._get("inventory_items", item_id, "inventory item")

    def get_inventory_by_sku(self, sku):
        row = self._find_by_code("inventory_items", "sku", sku)
        if row is None:
            raise NotFoundError(f"inventory item {sku} not found")
        return row

    def list_inventory(self, active_only=True, low_only=False,
                       category=""):
        rows = self.store.all("inventory_items")
        if category:
            d.require_enum(category, "category",
                           d.INVENTORY_CATEGORIES)
            rows = [r for r in rows if r["category"] == category]
        if active_only:
            rows = [r for r in rows if r["active"]]
        if low_only:
            rows = [r for r in rows
                    if r["quantity"] <= r["reorder_level"]]
        return rows

    def _move_stock(self, item, delta, reason, job_id=0,
                    retail_sale_id=0, notes=""):
        """Apply a stock delta and log it; caller holds transaction."""
        new_quantity = item["quantity"] + delta
        if new_quantity > d.MAX_QUANTITY:
            raise ValidationError(
                "stock quantity exceeds the maximum supported "
                "quantity")
        if new_quantity < 0:
            raise ConflictError(
                f"insufficient stock of {item['sku']}: have "
                f"{item['quantity']} {item['unit']}, need {-delta}")
        self.store.update("inventory_items", item["id"],
                          {"quantity": new_quantity})
        move_id = self.store.insert("stock_moves", {
            "item_id": item["id"], "delta": delta,
            "balance_after": new_quantity, "reason": reason,
            "job_id": job_id or 0,
            "retail_sale_id": retail_sale_id or 0,
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp()})
        return move_id

    def adjust_stock(self, item_id, delta, reason="adjust", job_id=0,
                     notes="", idempotency_key=""):
        d.require_int(delta, "delta", -d.MAX_QUANTITY, d.MAX_QUANTITY)
        if delta == 0:
            raise ValidationError("delta must not be zero")
        d.require_enum(reason, "reason", d.STOCK_REASONS)
        with self.store.transaction():
            fingerprint = self._fingerprint(
                "stock", item_id, delta, reason, job_id or 0,
                notes or "")

            def create():
                item = self._active("inventory_items", item_id,
                                    "inventory item")
                if job_id:
                    self._get("jobs", job_id, "job")
                return self._move_stock(item, delta, reason,
                                        job_id=job_id, notes=notes)

            move_id = self._idempotent(idempotency_key,
                                       "adjust_stock", fingerprint,
                                       create)
            return self._get("stock_moves", move_id, "stock move")

    def receive_stock(self, item_id, quantity, notes="",
                      idempotency_key=""):
        d.require_int(quantity, "quantity", 1, d.MAX_QUANTITY)
        return self.adjust_stock(item_id, quantity, "receive",
                                 notes=notes,
                                 idempotency_key=idempotency_key)

    def consume_stock(self, item_id, quantity, job_id, notes="",
                      idempotency_key=""):
        d.require_int(quantity, "quantity", 1, d.MAX_QUANTITY)
        return self.adjust_stock(item_id, -quantity, "consume",
                                 job_id=job_id, notes=notes,
                                 idempotency_key=idempotency_key)

    def return_stock_to_shelf(self, item_id, quantity, job_id,
                              notes="", idempotency_key=""):
        d.require_int(quantity, "quantity", 1, d.MAX_QUANTITY)
        return self.adjust_stock(item_id, quantity, "job_return",
                                 job_id=job_id, notes=notes,
                                 idempotency_key=idempotency_key)

    def list_stock_moves(self, item_id=0, job_id=0):
        rows = self.store.all("stock_moves")
        if item_id:
            rows = [r for r in rows if r["item_id"] == item_id]
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    def low_stock(self):
        return self.list_inventory(low_only=True)

    def stock_count(self, item_id, counted_quantity, notes=""):
        d.require_int(counted_quantity, "counted_quantity", 0,
                      d.MAX_QUANTITY)
        with self.store.transaction():
            item = self._active("inventory_items", item_id,
                                "inventory item")
            delta = counted_quantity - item["quantity"]
            if delta == 0:
                return {"item": item, "delta": 0, "move": None}
            move_id = self._move_stock(item, delta, "count",
                                       notes=notes)
            return {"item": self.get_inventory_item(item_id),
                    "delta": delta,
                    "move": self._get("stock_moves", move_id,
                                      "stock move")}

    # -- artwork registry -----------------------------------------------------------
    def add_artwork(self, customer_id=0, title="", artist="",
                    medium="print", year_created=0, width_mm=0,
                    height_mm=0, depth_mm=0,
                    declared_value_cents=0, currency="",
                    condition_grade="unknown", condition_report="",
                    provenance_notes="", photo_refs="",
                    status="in_studio", insurance_expires_on="",
                    notes=""):
        title = d.require_text(title, "title", max_len=300)
        d.require_enum(medium, "medium", d.ARTWORK_MEDIA)
        d.require_enum(condition_grade, "condition_grade",
                       d.CONDITION_GRADES)
        d.require_enum(status, "status", d.ARTWORK_STATUSES)
        d.require_int(year_created, "year_created", 0, 2100)
        width = d.require_mm(width_mm, "width_mm",
                             d.MIN_ARTWORK_MM, d.MAX_ARTWORK_MM)
        height = d.require_mm(height_mm, "height_mm",
                              d.MIN_ARTWORK_MM, d.MAX_ARTWORK_MM)
        d.require_mm(depth_mm, "depth_mm", 0, 2000)
        d.require_cents(declared_value_cents,
                        "declared_value_cents")
        currency = d.validate_currency(
            currency or self._shop_currency())
        photo_refs = d.validate_photo_refs(photo_refs)
        if status == "for_sale" and customer_id:
            raise ValidationError(
                "studio-owned for-sale artwork has no customer")
        with self.store.transaction():
            if customer_id:
                self._active("customers", customer_id, "customer")
            seq = self.store.next_sequence("artwork_tag")
            tag = f"ART-{seq:06d}"
            aid = self.store.insert("artworks", {
                "tag_code": tag, "customer_id": customer_id or 0,
                "title": title,
                "artist": d.optional_text(artist, "artist"),
                "medium": medium, "year_created": year_created,
                "width_mm": width, "height_mm": height,
                "depth_mm": depth_mm,
                "declared_value_cents": declared_value_cents,
                "currency": currency,
                "condition_grade": condition_grade,
                "condition_report": d.optional_text(
                    condition_report, "condition_report"),
                "provenance_notes": d.optional_text(
                    provenance_notes, "provenance_notes"),
                "photo_refs": photo_refs, "status": status,
                "insurance_expires_on": d.optional_date(
                    insurance_expires_on, "insurance_expires_on"),
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp()})
            return self.get_artwork(aid)

    def update_artwork(self, artwork_id, **fields):
        allowed = {"title", "artist", "medium", "year_created",
                   "width_mm", "height_mm", "depth_mm",
                   "declared_value_cents", "currency",
                   "condition_grade", "condition_report",
                   "provenance_notes", "photo_refs",
                   "insurance_expires_on", "notes"}
        d.check_no_unknown(fields, allowed, "artwork fields")
        if not fields:
            raise ValidationError("no fields to update")
        with self.store.transaction():
            artwork = self._get("artworks", artwork_id, "artwork")
            if artwork["status"] in ("sold", "disposed", "lost"):
                raise ConflictError(
                    f"a {artwork['status']} artwork cannot be edited")
            open_jobs = [j for j in self.store.find(
                "jobs", artwork_id=artwork_id)
                if j["status"] in d.ACTIVE_JOB_STATUSES]
            if open_jobs and ({"width_mm", "height_mm"}
                              & set(fields)):
                raise ConflictError(
                    "artwork dimensions are frozen while a framing "
                    "job is open; the cut list depends on them")
            updates = {}
            for key, value in fields.items():
                if key == "title":
                    updates[key] = d.require_text(value, key,
                                                  max_len=300)
                elif key == "medium":
                    updates[key] = d.require_enum(value, key,
                                                  d.ARTWORK_MEDIA)
                elif key == "condition_grade":
                    updates[key] = d.require_enum(
                        value, key, d.CONDITION_GRADES)
                elif key == "year_created":
                    updates[key] = d.require_int(value, key, 0, 2100)
                elif key in ("width_mm", "height_mm"):
                    updates[key] = d.require_mm(
                        value, key, d.MIN_ARTWORK_MM,
                        d.MAX_ARTWORK_MM)
                elif key == "depth_mm":
                    updates[key] = d.require_mm(value, key, 0, 2000)
                elif key == "declared_value_cents":
                    updates[key] = d.require_cents(value, key)
                elif key == "currency":
                    updates[key] = d.validate_currency(value)
                elif key == "photo_refs":
                    updates[key] = d.validate_photo_refs(value)
                elif key == "insurance_expires_on":
                    updates[key] = d.optional_date(value, key)
                else:
                    updates[key] = d.optional_text(value, key)
            self.store.update("artworks", artwork_id, updates)
            return self.get_artwork(artwork_id)

    def deactivate_artwork(self, artwork_id):
        with self.store.transaction():
            artwork = self._get("artworks", artwork_id, "artwork")
            if not artwork["active"]:
                raise ConflictError("artwork is already inactive")
            open_jobs = [j for j in self.store.find(
                "jobs", artwork_id=artwork_id)
                if j["status"] in d.ACTIVE_JOB_STATUSES]
            if open_jobs:
                raise ConflictError(
                    "artwork has an open framing job")
            self.store.update("artworks", artwork_id, {"active": 0})
            return self.get_artwork(artwork_id)

    def get_artwork(self, artwork_id):
        return self._get("artworks", artwork_id, "artwork")

    def get_artwork_by_tag(self, tag_code):
        row = self._find_by_code("artworks", "tag_code", tag_code)
        if row is None:
            raise NotFoundError(f"artwork {tag_code} not found")
        return row

    def list_artworks(self, customer_id=0, status="", medium="",
                      active_only=True):
        rows = self.store.all("artworks")
        if status:
            d.require_enum(status, "status", d.ARTWORK_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if medium:
            d.require_enum(medium, "medium", d.ARTWORK_MEDIA)
            rows = [r for r in rows if r["medium"] == medium]
        if customer_id:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        if active_only:
            rows = [r for r in rows if r["active"]]
        return rows

    def artwork_history(self, artwork_id):
        artwork = self.get_artwork(artwork_id)
        return {"artwork": artwork,
                "jobs": self.store.find("jobs",
                                        artwork_id=artwork_id),
                "claims": self.store.find("claims",
                                          artwork_id=artwork_id)}

    def artwork_insurance_warnings(self, as_of=None):
        day = self._as_of(as_of)
        horizon = day + timedelta(
            days=self._setting_int("insurance_warn_days"))
        warnings = []
        for art in self.list_artworks():
            if art["insurance_expires_on"]:
                expires = d.parse_date(art["insurance_expires_on"])
                if expires <= horizon:
                    warnings.append({
                        "artwork_id": art["id"],
                        "tag_code": art["tag_code"],
                        "title": art["title"],
                        "expires_on": art["insurance_expires_on"],
                        "expired": expires < day,
                        "days_left": (expires - day).days})
        return warnings

    # -- geometry / quoting (pure, exposed for the CLI) ------------------------------
    def geometry(self, artwork_width_mm, artwork_height_mm,
                 mat_border_mm=0, moulding_width_mm=30,
                 mat_overlap_mm=None, glass_clearance_mm=None,
                 kerf_mm=None, waste_bps=None):
        return d.frame_geometry(
            artwork_width_mm, artwork_height_mm, mat_border_mm,
            moulding_width_mm,
            self._setting_int("default_mat_overlap_mm")
            if mat_overlap_mm is None else mat_overlap_mm,
            self._setting_int("default_glass_clearance_mm")
            if glass_clearance_mm is None else glass_clearance_mm,
            self._setting_int("default_kerf_mm")
            if kerf_mm is None else kerf_mm,
            self._setting_int("default_waste_bps")
            if waste_bps is None else waste_bps)

    def cut_list(self, artwork_width_mm, artwork_height_mm,
                 mat_border_mm=0, moulding_width_mm=30,
                 mat_overlap_mm=None, glass_clearance_mm=None,
                 kerf_mm=None, waste_bps=None):
        geo = self.geometry(artwork_width_mm, artwork_height_mm,
                            mat_border_mm, moulding_width_mm,
                            mat_overlap_mm, glass_clearance_mm,
                            kerf_mm, waste_bps)
        return {
            "moulding_pieces_mm": geo["moulding_pieces_mm"],
            "moulding_required_mm": geo["moulding_required_mm"],
            "mat_outer_mm": [geo["mat_outer_width_mm"],
                             geo["mat_outer_height_mm"]],
            "mat_window_mm": [geo["window_width_mm"],
                              geo["window_height_mm"]],
            "glass_mm": [geo["glass_width_mm"],
                         geo["glass_height_mm"]],
            "backing_mm": [geo["backing_width_mm"],
                           geo["backing_height_mm"]],
            "outer_mm": [geo["outer_width_mm"],
                         geo["outer_height_mm"]],
            "geometry": geo,
        }

    def price_quote(self, artwork_width_mm, artwork_height_mm,
                    **kwargs):
        defaults = {
            "mat_overlap_mm":
                self._setting_int("default_mat_overlap_mm"),
            "glass_clearance_mm":
                self._setting_int("default_glass_clearance_mm"),
            "kerf_mm": self._setting_int("default_kerf_mm"),
            "waste_bps": self._setting_int("default_waste_bps"),
        }
        defaults.update({k: v for k, v in kwargs.items()
                         if v is not None})
        return d.quote_frame(artwork_width_mm, artwork_height_mm,
                             **defaults)

    def mat_suggestion(self, artwork_width_mm, artwork_height_mm,
                       style="standard"):
        return d.suggest_mat_border(artwork_width_mm,
                                    artwork_height_mm, style)

    def standard_fit(self, width_mm, height_mm):
        return d.standard_size_fit(width_mm, height_mm)

    def sheets_plan(self, piece_width_mm, piece_height_mm,
                    sheet_width_mm, sheet_height_mm):
        return d.sheets_needed(piece_width_mm, piece_height_mm,
                               sheet_width_mm, sheet_height_mm)

    # -- framing jobs ---------------------------------------------------------------
    def _job_geometry(self, job, artwork):
        # Kerf/waste are frozen into the job plan at intake (the
        # same values the materials were priced with), so a later
        # settings change can never make the cut consume more
        # stock than the approved estimate priced.
        return d.frame_geometry(
            artwork["width_mm"], artwork["height_mm"],
            job["mat_border_mm"], job["moulding_width_mm"],
            job["mat_overlap_mm"], job["glass_clearance_mm"],
            job.get("kerf_mm", self._setting_int("default_kerf_mm")),
            job.get("waste_bps",
                    self._setting_int("default_waste_bps")))

    def _material_price(self, job, artwork):
        """Snapshot price of the chosen cut materials, in cents.

        Moulding is priced per metre on the required length (kerf
        and waste included); sheet goods per square metre on the
        piece area, or per sheet on the sheets the piece needs.
        Materials not chosen price at zero.
        """
        geo = self._job_geometry(job, artwork)
        total = 0
        breakdown = {}
        if job["moulding_item_id"]:
            item = self._active("inventory_items",
                                job["moulding_item_id"], "moulding")
            if item["category"] != "moulding":
                raise ValidationError(
                    "moulding_item_id must be a moulding item")
            cents = d.price_material(geo["moulding_required_mm"],
                                     item["retail_price_cents"],
                                     "per_meter")
            breakdown["moulding_cents"] = cents
            total += cents
        sheet_plan = (
            ("mat_item_id", "mat_board",
             geo["mat_outer_width_mm"], geo["mat_outer_height_mm"],
             geo["mat_board_area_mm2"], "mat_cents"),
            ("glass_item_id", "glass",
             geo["glass_width_mm"], geo["glass_height_mm"],
             geo["glass_area_mm2"], "glass_cents"),
            ("backing_item_id", "backing",
             geo["backing_width_mm"], geo["backing_height_mm"],
             geo["backing_area_mm2"], "backing_cents"),
        )
        for field, category, pw, ph, area, key in sheet_plan:
            if not job[field]:
                continue
            item = self._active("inventory_items", job[field],
                                category)
            if item["category"] != category:
                raise ValidationError(
                    f"{field} must be a {category} item")
            # The piece must fit the stocked sheet at design
            # time, whatever the price basis, so an uncuttable
            # design is rejected before the estimate goes out.
            plan = d.sheets_needed(pw, ph,
                                   item["sheet_width_mm"],
                                   item["sheet_height_mm"])
            if item["price_basis"] == "per_sheet":
                cents = d.price_material(plan["sheets"],
                                         item["retail_price_cents"],
                                         "per_sheet")
            else:
                cents = d.price_material(area,
                                         item["retail_price_cents"],
                                         "per_sqm")
            breakdown[key] = cents
            total += cents
        breakdown["materials_cents"] = total
        breakdown["geometry"] = geo
        return breakdown

    def create_job(self, customer_id, artwork_id, kind, lines,
                   currency="", discount_cents=0, discount_bps=0,
                   promised_on="", site_address="",
                   assigned_staff_id=0, notes="",
                   deposit_percent=None, mat_border_mm=0,
                   moulding_width_mm=30, mat_overlap_mm=None,
                   glass_clearance_mm=None, glass_type="clear",
                   mat_type="standard", mount_type="hinge",
                   moulding_item_id=0, mat_item_id=0,
                   glass_item_id=0, backing_item_id=0):
        d.require_enum(kind, "kind", d.JOB_KINDS)
        d.require_enum(glass_type, "glass_type", d.GLASS_TYPES)
        d.require_enum(mat_type, "mat_type", d.MAT_TYPES)
        d.require_enum(mount_type, "mount_type", d.MOUNT_TYPES)
        if not isinstance(lines, (list, tuple)) or not lines:
            raise ValidationError("a job needs at least one line")
        if len(lines) > 200:
            raise ValidationError("a job allows at most 200 lines")
        d.require_cents(discount_cents, "discount_cents")
        d.require_int(discount_bps, "discount_bps", 0,
                      d.MAX_DISCOUNT_BPS)
        if discount_cents and discount_bps:
            raise ValidationError(
                "give discount_cents or discount_bps, not both")
        if promised_on:
            promised = d.parse_date(promised_on, "promised_on")
            if promised < self.today():
                raise ValidationError(
                    "promised_on cannot be in the past")
            promised_on = promised.isoformat()
        if kind == "installation" and not str(site_address).strip():
            raise ValidationError(
                "an installation job needs a site_address")
        if mat_overlap_mm is None:
            mat_overlap_mm = self._setting_int(
                "default_mat_overlap_mm")
        if glass_clearance_mm is None:
            glass_clearance_mm = self._setting_int(
                "default_glass_clearance_mm")
        with self.store.transaction():
            self._active("customers", customer_id, "customer")
            artwork = self._active("artworks", artwork_id, "artwork")
            if artwork["customer_id"] and \
                    artwork["customer_id"] != customer_id:
                raise ValidationError(
                    "artwork belongs to a different customer")
            if artwork["status"] in ("disposed", "lost"):
                raise ConflictError(
                    f"cannot open a job on a {artwork['status']} "
                    "artwork")
            if artwork["status"] == "for_sale":
                raise ConflictError(
                    "a for-sale studio artwork cannot go on a "
                    "customer job before it is sold; sell it "
                    "first so the sale and the job never overlap")
            if artwork["status"] == "sold" and \
                    artwork["customer_id"] != customer_id:
                raise ConflictError(
                    "a sold artwork can only come back for work "
                    "for its recorded buyer")
            open_jobs = [j for j in self.store.find(
                "jobs", artwork_id=artwork_id)
                if j["status"] in d.ACTIVE_JOB_STATUSES]
            if open_jobs:
                raise ConflictError(
                    "artwork already has an open framing job")
            if assigned_staff_id:
                self._active("staff", assigned_staff_id, "staff")
            currency = d.validate_currency(
                currency or self._shop_currency())
            # Geometry is validated before anything is written: an
            # impossible package never becomes a job.
            draft = {
                "mat_border_mm": d.require_mm(
                    mat_border_mm, "mat_border_mm", 0,
                    d.MAX_MAT_BORDER_MM),
                "moulding_width_mm": d.require_mm(
                    moulding_width_mm, "moulding_width_mm", 0,
                    d.MAX_MOULDING_WIDTH_MM),
                "mat_overlap_mm": d.require_mm(
                    mat_overlap_mm, "mat_overlap_mm", 0, 50),
                "glass_clearance_mm": d.require_mm(
                    glass_clearance_mm, "glass_clearance_mm", 0, 50),
                "moulding_item_id": moulding_item_id or 0,
                "mat_item_id": mat_item_id or 0,
                "glass_item_id": glass_item_id or 0,
                "backing_item_id": backing_item_id or 0,
            }
            if kind == "mat_only" and not draft["mat_border_mm"]:
                raise ValidationError(
                    "a mat_only job needs a mat_border_mm")
            if mat_type == "none" and draft["mat_border_mm"]:
                raise ValidationError(
                    "mat_type is none but a mat border is set")
            if kind not in d.CUTTING_JOB_KINDS and any(
                    draft[field] for field in
                    ("moulding_item_id", "mat_item_id",
                     "glass_item_id", "backing_item_id")):
                raise ValidationError(
                    f"a {kind} job cuts no materials, so cut "
                    "materials cannot be chosen on it; fit "
                    "hardware instead")
            draft["kerf_mm"] = self._setting_int("default_kerf_mm")
            draft["waste_bps"] = self._setting_int(
                "default_waste_bps")
            materials = self._material_price(draft, artwork)
            resolved = [self._resolve_line(line) for line in lines]
            lines_total = sum(r["line_total_cents"] for r in resolved)
            subtotal = lines_total + materials["materials_cents"]
            discount = discount_cents or d.bps_of(subtotal,
                                                  discount_bps)
            if discount > subtotal:
                raise ValidationError("discount exceeds the subtotal")
            if subtotal and discount * 10000 > \
                    subtotal * d.MAX_DISCOUNT_BPS:
                raise ValidationError(
                    "discount exceeds the maximum allowed share")
            if deposit_percent is None:
                deposit_percent = self._setting_int("deposit_percent")
            d.require_int(deposit_percent, "deposit_percent", 0, 100)
            if subtotal > d.MAX_CENTS:
                raise ValidationError(
                    "job total exceeds the maximum supported "
                    "amount")
            # Freeze the liability cap at intake from the declared
            # value (only when it is denominated in the job
            # currency; currencies are never converted), the
            # initial job total and the multiplier. Later edits
            # to lines, declared value or settings can never
            # move it, and restore recomputes it from exactly
            # these frozen inputs.
            claim_multiplier = self._setting_int(
                "claim_cap_multiplier")
            claim_basis = subtotal - discount
            declared_same_currency = \
                artwork["declared_value_cents"] \
                if artwork["currency"] == currency else 0
            claim_cap = self._compute_claim_cap(
                declared_same_currency, claim_basis,
                claim_multiplier)
            seq = self.store.next_sequence("ticket")
            jid = self.store.insert("jobs", {
                "ticket_number": f"FRM-{seq:06d}",
                "customer_id": customer_id, "artwork_id": artwork_id,
                "kind": kind, "status": "intake", "hold_from": "",
                "currency": currency,
                "mat_border_mm": draft["mat_border_mm"],
                "moulding_width_mm": draft["moulding_width_mm"],
                "mat_overlap_mm": draft["mat_overlap_mm"],
                "glass_clearance_mm": draft["glass_clearance_mm"],
                "glass_type": glass_type, "mat_type": mat_type,
                "mount_type": mount_type,
                "moulding_item_id": draft["moulding_item_id"],
                "mat_item_id": draft["mat_item_id"],
                "glass_item_id": draft["glass_item_id"],
                "backing_item_id": draft["backing_item_id"],
                "materials_cents": materials["materials_cents"],
                "subtotal_cents": subtotal,
                "discount_cents": discount,
                "discount_bps": discount_bps,
                "storage_fee_cents": 0,
                "total_cents": subtotal - discount,
                "estimate_cents": subtotal - discount,
                "approved_estimate_cents": 0,
                "estimate_approved": 0,
                "deposit_percent": deposit_percent,
                "deposit_due_cents": 0,
                "intake_on": self.today().isoformat(),
                "promised_on": promised_on, "ready_on": "",
                "delivered_on": "", "cancelled_on": "",
                "disposed_on": "", "storage_assessed_through": "",
                "rework_count": 0,
                "site_address": d.optional_text(site_address,
                                                "site_address"),
                "assigned_staff_id": assigned_staff_id or 0,
                "declared_value_cents":
                    artwork["declared_value_cents"],
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp(),
                "supplementary_cents": 0,
                "claim_cap_cents": claim_cap,
                "declared_currency": artwork["currency"],
                "claim_cap_basis_cents": claim_basis,
                "claim_cap_multiplier": claim_multiplier,
                "kerf_mm": draft["kerf_mm"],
                "waste_bps": draft["waste_bps"]})
            for line in resolved:
                self._insert_line(jid, line)
            if kind != "installation":
                self.store.update("artworks", artwork_id,
                                  {"status": "in_studio"})
            return self.job_detail(jid)

    def _resolve_line(self, line):
        if not isinstance(line, dict):
            raise ValidationError("each job line must be an object")
        d.check_no_unknown(line, {"service_code", "service_id",
                                  "description", "quantity",
                                  "unit_price_cents", "category",
                                  "unit", "notes"}, "job line fields")
        quantity = d.require_int(line.get("quantity", 1), "quantity",
                                 1, d.MAX_QUANTITY)
        service = None
        if line.get("service_code"):
            service = self.get_service_by_code(line["service_code"])
            if not service["active"]:
                raise ConflictError(
                    f"service {line['service_code']} is inactive")
        elif line.get("service_id"):
            service = self._active("service_catalog",
                                   line["service_id"], "service")
        if service:
            description = line.get("description") or service["name"]
            unit_price = line.get("unit_price_cents",
                                  service["price_cents"])
            category = service["category"]
            unit = service["unit"]
            service_id, service_code = service["id"], service["code"]
        else:
            description = line.get("description", "")
            if "unit_price_cents" not in line:
                raise ValidationError(
                    "a free-form line needs unit_price_cents")
            unit_price = line["unit_price_cents"]
            category = d.require_enum(line.get("category", "other"),
                                      "category",
                                      d.SERVICE_CATEGORIES)
            unit = d.require_enum(line.get("unit", "job"), "unit",
                                  d.PRICE_UNITS)
            service_id, service_code = 0, ""
        unit_price = d.require_cents(unit_price, "unit_price_cents")
        return {"service_id": service_id,
                "service_code": service_code, "category": category,
                "description": d.require_text(description,
                                              "description",
                                              max_len=300),
                "unit": unit, "quantity": quantity,
                "unit_price_cents": unit_price,
                "line_total_cents": d.money_product(
                    quantity, unit_price),
                "item_id": 0,
                "notes": d.optional_text(line.get("notes", ""),
                                         "notes")}

    def _insert_line(self, job_id, line):
        return self.store.insert("job_lines", {
            "job_id": job_id, **line, "created_at": self._stamp()})

    def _job_lines(self, job_id):
        return self.store.find("job_lines", job_id=job_id)

    def _recompute_job(self, job_id):
        job = self._get("jobs", job_id, "job")
        lines_total = sum(l["line_total_cents"]
                          for l in self._job_lines(job_id))
        subtotal = lines_total + job["materials_cents"]
        if job["discount_bps"]:
            discount = d.bps_of(subtotal, job["discount_bps"])
        else:
            discount = min(job["discount_cents"], subtotal)
        total = subtotal - discount + job["storage_fee_cents"] \
            + job.get("supplementary_cents", 0)
        if subtotal > d.MAX_CENTS or total > d.MAX_CENTS \
                or total < 0:
            raise ValidationError(
                "job total exceeds the maximum supported amount")
        if total < self._job_paid(job_id):
            raise ConflictError(
                "job total cannot drop below what was paid net "
                "of refunds; refund first")
        updates = {"subtotal_cents": subtotal,
                   "discount_cents": discount,
                   "total_cents": total}
        if not job["estimate_approved"]:
            # The estimate tracks the current total until it is
            # approved, so a pre-approval deposit is never
            # collected against a stale initial estimate.
            updates["estimate_cents"] = total
        self.store.update("jobs", job_id, updates)
        return self._get("jobs", job_id, "job")

    def get_job(self, job_id):
        return self._get("jobs", job_id, "job")

    def get_job_by_ticket(self, ticket_number):
        row = self._find_by_code("jobs", "ticket_number",
                                 ticket_number)
        if row is None:
            raise NotFoundError(f"job {ticket_number} not found")
        return row

    def _job_paid(self, job_id):
        paid = sum(p["amount_cents"] for p in self.store.find(
            "payments", job_id=job_id))
        refunded = sum(r["amount_cents"] for r in self.store.find(
            "refunds", job_id=job_id))
        return paid - refunded

    def _net_deposits(self, job_id):
        deposits = [p for p in self.store.find("payments",
                                               job_id=job_id)
                    if p["kind"] == "deposit"]
        refunded = 0
        deposit_ids = {p["id"] for p in deposits}
        for refund in self.store.find("refunds", job_id=job_id):
            if refund["payment_id"] in deposit_ids:
                refunded += refund["amount_cents"]
        return sum(p["amount_cents"] for p in deposits) - refunded

    def job_detail(self, job_id):
        job = self.get_job(job_id)
        paid = self._job_paid(job_id)
        detail = dict(job)
        detail["lines"] = self._job_lines(job_id)
        detail["paid_cents"] = paid
        detail["deposits_cents"] = self._net_deposits(job_id)
        detail["balance_cents"] = job["total_cents"] - paid
        artwork = self.store.get("artworks", job["artwork_id"])
        detail["artwork"] = artwork
        detail["customer"] = self.store.get("customers",
                                            job["customer_id"])
        detail["geometry"] = self._job_geometry(job, artwork) \
            if artwork else None
        detail["cut_records"] = self.list_cut_records(job_id)
        detail["qc"] = self.qc_status(job_id)
        return detail

    def list_jobs(self, status="", kind="", customer_id=0,
                  artwork_id=0, staff_id=0):
        rows = self.store.all("jobs")
        if status:
            d.require_enum(status, "status", d.JOB_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if kind:
            d.require_enum(kind, "kind", d.JOB_KINDS)
            rows = [r for r in rows if r["kind"] == kind]
        if customer_id:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        if artwork_id:
            rows = [r for r in rows if r["artwork_id"] == artwork_id]
        if staff_id:
            rows = [r for r in rows
                    if r["assigned_staff_id"] == staff_id]
        return rows

    def _live_standard_invoice(self, job_id):
        for invoice in self.store.find("invoices", job_id=job_id):
            if invoice["kind"] == "standard" and \
                    invoice["status"] != "void":
                return invoice
        return None

    def _block_total_change_if_invoiced(self, job_id, action):
        if self._live_standard_invoice(job_id):
            raise ConflictError(
                f"cannot {action}: a live invoice already covers "
                "this job; issue a supplementary or credit "
                "invoice instead")

    def add_job_line(self, job_id, line):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in d.LINE_EDITABLE_STATUSES:
                raise ConflictError(
                    "job lines can only change during intake/design; "
                    f"job is {job['status']}")
            self._block_total_change_if_invoiced(job_id,
                                                 "add a line")
            line_id = self._insert_line(job_id,
                                        self._resolve_line(line))
            self._recompute_job(job_id)
            return self._get("job_lines", line_id, "job line")

    def remove_job_line(self, job_id, line_id):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in d.LINE_EDITABLE_STATUSES:
                raise ConflictError(
                    "job lines can only change during intake/design")
            self._block_total_change_if_invoiced(job_id,
                                                 "remove a line")
            line = self._get("job_lines", line_id, "job line")
            if line["job_id"] != job_id:
                raise ValidationError(
                    "line does not belong to this job")
            if line["item_id"]:
                raise ConflictError(
                    "a consumed-material line cannot be deleted; "
                    "return the material to the shelf instead")
            if len(self._job_lines(job_id)) <= 1:
                raise ConflictError(
                    "a job must keep at least one line")
            self.store.delete("job_lines", line_id)
            self._recompute_job(job_id)
            return self.job_detail(job_id)

    def set_job_discount(self, job_id, discount_cents=0,
                         discount_bps=0):
        d.require_cents(discount_cents, "discount_cents")
        d.require_int(discount_bps, "discount_bps", 0,
                      d.MAX_DISCOUNT_BPS)
        if discount_cents and discount_bps:
            raise ValidationError(
                "give discount_cents or discount_bps, not both")
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in d.LINE_EDITABLE_STATUSES:
                raise ConflictError(
                    "discount can only change during intake/design")
            self._block_total_change_if_invoiced(
                job_id, "change the discount")
            subtotal = job["subtotal_cents"]
            discount = discount_cents or d.bps_of(subtotal,
                                                  discount_bps)
            if discount > subtotal or (
                    subtotal and discount * 10000
                    > subtotal * d.MAX_DISCOUNT_BPS):
                raise ValidationError(
                    "discount exceeds the maximum allowed share")
            self.store.update("jobs", job_id, {
                "discount_cents": discount,
                "discount_bps": discount_bps})
            self._recompute_job(job_id)
            return self.job_detail(job_id)

    def update_job(self, job_id, **fields):
        allowed = {"promised_on", "site_address",
                   "assigned_staff_id", "notes", "deposit_percent",
                   "mat_border_mm", "moulding_width_mm",
                   "mat_overlap_mm", "glass_clearance_mm",
                   "glass_type", "mat_type", "mount_type",
                   "moulding_item_id", "mat_item_id", "glass_item_id",
                   "backing_item_id"}
        d.check_no_unknown(fields, allowed, "job fields")
        if not fields:
            raise ValidationError("no fields to update")
        design_fields = allowed - {"promised_on", "site_address",
                                   "assigned_staff_id", "notes"}
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] in d.TERMINAL_JOB_STATUSES:
                raise ConflictError(
                    f"a {job['status']} job cannot be edited")
            if design_fields & set(fields) and \
                    job["status"] not in d.LINE_EDITABLE_STATUSES:
                raise ConflictError(
                    "the design (geometry/materials) is frozen once "
                    "the estimate is approved")
            updates = {}
            for key, value in fields.items():
                if key == "promised_on":
                    updates[key] = d.optional_date(value, key)
                elif key == "assigned_staff_id":
                    if value:
                        self._active("staff", value, "staff")
                    updates[key] = value or 0
                elif key == "deposit_percent":
                    updates[key] = d.require_int(value, key, 0, 100)
                elif key == "mat_border_mm":
                    updates[key] = d.require_mm(
                        value, key, 0, d.MAX_MAT_BORDER_MM)
                elif key == "moulding_width_mm":
                    updates[key] = d.require_mm(
                        value, key, 0, d.MAX_MOULDING_WIDTH_MM)
                elif key in ("mat_overlap_mm",
                             "glass_clearance_mm"):
                    updates[key] = d.require_mm(value, key, 0, 50)
                elif key == "glass_type":
                    updates[key] = d.require_enum(value, key,
                                                  d.GLASS_TYPES)
                elif key == "mat_type":
                    updates[key] = d.require_enum(value, key,
                                                  d.MAT_TYPES)
                elif key == "mount_type":
                    updates[key] = d.require_enum(value, key,
                                                  d.MOUNT_TYPES)
                elif key.endswith("_item_id"):
                    updates[key] = d.require_int(value, key, 0)
                else:
                    updates[key] = d.optional_text(value, key)
            merged = {**job, **updates}
            if job["kind"] not in d.CUTTING_JOB_KINDS and any(
                    merged[field] for field in
                    ("moulding_item_id", "mat_item_id",
                     "glass_item_id", "backing_item_id")):
                raise ValidationError(
                    f"a {job['kind']} job cuts no materials, so "
                    "cut materials cannot be chosen on it")
            if design_fields & set(fields):
                self._block_total_change_if_invoiced(
                    job_id, "change the design")
                artwork = self._get("artworks", job["artwork_id"],
                                    "artwork")
                materials = self._material_price(merged, artwork)
                updates["materials_cents"] = \
                    materials["materials_cents"]
            self.store.update("jobs", job_id, updates)
            if design_fields & set(fields):
                self._recompute_job(job_id)
            return self.job_detail(job_id)

    def approve_estimate(self, job_id, approved_cents=None,
                         approved_by=""):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("intake", "design"):
                raise ConflictError(
                    "an estimate is approved from intake/design; "
                    f"job is {job['status']}")
            if approved_cents is None:
                approved_cents = job["total_cents"]
            d.require_cents(approved_cents, "approved_cents")
            if approved_cents != job["total_cents"]:
                raise ValidationError(
                    "approved amount must equal the current job "
                    f"total of {job['total_cents']}; adjust lines "
                    "or discount first")
            deposit_due = d.percent_of(approved_cents,
                                       job["deposit_percent"])
            self.store.update("jobs", job_id, {
                "status": "estimate_approved",
                "estimate_cents": approved_cents,
                "approved_estimate_cents": approved_cents,
                "estimate_approved": 1,
                "deposit_due_cents": deposit_due,
                "notes": (job["notes"] + (
                    f" Estimate approved by {approved_by}."
                    if approved_by else "")).strip()})
            return self.job_detail(job_id)

    def reject_estimate(self, job_id, reason=""):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("intake", "design"):
                raise ConflictError(
                    "only an unapproved estimate can be rejected")
            return self._cancel_job(job, reason or
                                    "estimate rejected")

    def _check_deposit_gate(self, job):
        """Net-of-refund deposit gate, re-checked at every
        production stage: a deposit refunded after cutting (or
        any refund that drops net paid below the frozen deposit
        due) blocks the next stage until it is topped up."""
        due = job["deposit_due_cents"]
        if due and self._job_paid(job["id"]) < due:
            raise ConflictError(
                "the deposit must be collected before production "
                f"continues: due {due}, net collected "
                f"{self._job_paid(job['id'])}; collect the "
                "shortfall first")

    def _check_cutting_done(self, job):
        if job["kind"] not in d.CUTTING_JOB_KINDS:
            return
        chosen = [(job["moulding_item_id"], "moulding"),
                  (job["mat_item_id"], "mat_board"),
                  (job["glass_item_id"], "glass"),
                  (job["backing_item_id"], "backing")]
        chosen = [(i, k) for i, k in chosen if i]
        if not chosen:
            return
        cut = {(r["item_id"], r["material_kind"])
               for r in self.list_cut_records(job["id"])}
        missing = [kind for item_id, kind in chosen
                   if (item_id, kind) not in cut]
        if missing:
            raise ConflictError(
                "materials must be cut before assembly; not yet "
                "cut: " + ", ".join(missing))

    def advance_job(self, job_id, target):
        d.require_enum(target, "target", d.JOB_STATUSES)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if target == "delivered":
                return self._deliver_job(job)
            if target == "cancelled":
                return self._cancel_job(job)
            if target == "disposed":
                return self._dispose_job(job)
            if target == "estimate_approved":
                raise ConflictError(
                    "use approve_estimate so the approved amount "
                    "and deposit are recorded")
            if target not in d.JOB_TRANSITIONS[job["status"]]:
                raise ConflictError(
                    f"job cannot go from {job['status']} to "
                    f"{target}")
            if target == "cutting":
                if not job["estimate_approved"]:
                    raise ConflictError(
                        "the estimate must be approved before "
                        "cutting")
                self._check_deposit_gate(job)
            if target == "assembly" and \
                    job["status"] == "cutting":
                self._check_cutting_done(job)
                self._check_deposit_gate(job)
            if target in ("quality_check", "ready"):
                self._check_deposit_gate(job)
            if target == "ready":
                self._check_qc_gate(job)
            updates = {"status": target}
            if target == "ready":
                updates["ready_on"] = self.today().isoformat()
            if target == "assembly" and \
                    job["status"] == "quality_check":
                updates["rework_count"] = job["rework_count"] + 1
            if target == "on_hold":
                updates["hold_from"] = job["status"]
            if target == "unclaimed":
                self._check_unclaimed_eligible(job)
            self.store.update("jobs", job_id, updates)
            return self.job_detail(job_id)

    def hold_job(self, job_id, reason=""):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in d.HOLDABLE_STATUSES:
                raise ConflictError(
                    f"a {job['status']} job cannot go on hold")
            self.store.update("jobs", job_id, {
                "status": "on_hold", "hold_from": job["status"],
                "notes": (job["notes"] + (
                    f" On hold: {reason}" if reason else "")
                ).strip()})
            return self.job_detail(job_id)

    def resume_job(self, job_id):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] != "on_hold":
                raise ConflictError("job is not on hold")
            target = job["hold_from"] or "intake"
            self.store.update("jobs", job_id, {
                "status": target, "hold_from": ""})
            return self.job_detail(job_id)

    def cancel_job(self, job_id, reason=""):
        with self.store.transaction():
            return self._cancel_job(self._get("jobs", job_id, "job"),
                                    reason)

    def _cancel_job(self, job, reason=""):
        if job["status"] not in ("intake", "design",
                                 "estimate_approved", "on_hold"):
            raise ConflictError(
                "a job can only be cancelled before cutting "
                f"starts; job is {job['status']}")
        if job["status"] == "on_hold" and job["hold_from"] not in (
                "intake", "design", "estimate_approved"):
            raise ConflictError(
                "a job held from production cannot be cancelled")
        if self._job_paid(job["id"]) > 0:
            raise ConflictError(
                "refund the collected money before cancelling")
        if self._live_standard_invoice(job["id"]):
            raise ConflictError(
                "void the live invoice before cancelling")
        self.store.update("jobs", job["id"], {
            "status": "cancelled",
            "cancelled_on": self.today().isoformat(),
            "notes": (job["notes"] + (
                f" Cancelled: {reason}" if reason else "")).strip()})
        artwork = self.store.get("artworks", job["artwork_id"])
        if artwork and artwork["status"] == "in_studio":
            self.store.update("artworks", artwork["id"],
                              {"status": "with_owner"})
        return self.job_detail(job["id"])

    def deliver_job(self, job_id, put_on_account=False):
        with self.store.transaction():
            return self._deliver_job(
                self._get("jobs", job_id, "job"), put_on_account)

    def _deliver_job(self, job, put_on_account=False):
        if job["status"] not in ("ready", "unclaimed"):
            raise ConflictError(
                f"a {job['status']} job cannot be delivered")
        # Storage fees settle up to the collection day.
        if job["ready_on"]:
            self._accrue_storage(job, self.today())
            job = self._get("jobs", job["id"], "job")
        balance = job["total_cents"] - self._job_paid(job["id"])
        if balance > 0:
            if not put_on_account:
                raise ConflictError(
                    f"balance of {balance} cents is still owed; "
                    "collect it or deliver on account")
            self._collect(job, balance, "account", "payment", 0,
                          "delivered on account", "", 0)
        self.store.update("jobs", job["id"], {
            "status": "delivered",
            "delivered_on": self.today().isoformat()})
        artwork = self.store.get("artworks", job["artwork_id"])
        if artwork and artwork["status"] == "in_studio":
            self.store.update("artworks", artwork["id"],
                              {"status": "with_owner"})
        return self.job_detail(job["id"])

    def complete_job(self, job_id, put_on_account=False):
        return self.deliver_job(job_id, put_on_account)

    # -- material cutting -------------------------------------------------------------
    def cut_materials(self, job_id, notes="", idempotency_key=""):
        """Cut the job's chosen materials from stock, exactly once.

        Moulding leaves stock by the required millimetres (kerf and
        waste included); sheet goods leave by the sheets the piece
        needs. Every cut is recorded with its waste and utilisation.
        All-or-nothing: short stock on any material cuts nothing.
        """
        with self.store.transaction():
            fingerprint = self._fingerprint("cut", job_id,
                                            notes or "")

            def create():
                job = self._get("jobs", job_id, "job")
                if job["status"] != "cutting":
                    raise ConflictError(
                        "materials are cut in the cutting stage; "
                        f"job is {job['status']}")
                if job["kind"] not in d.CUTTING_JOB_KINDS:
                    raise ConflictError(
                        f"a {job['kind']} job cuts no materials")
                chosen = [(job["moulding_item_id"], "moulding"),
                          (job["mat_item_id"], "mat_board"),
                          (job["glass_item_id"], "glass"),
                          (job["backing_item_id"], "backing")]
                chosen = [(i, k) for i, k in chosen if i]
                if not chosen:
                    raise ConflictError(
                        "no materials are chosen on this job")
                already = {r["material_kind"] for r in
                           self.list_cut_records(job_id)}
                overlap = already & {k for _, k in chosen}
                if overlap:
                    raise ConflictError(
                        "already cut: " + ", ".join(sorted(overlap)))
                artwork = self._get("artworks", job["artwork_id"],
                                    "artwork")
                geo = self._job_geometry(job, artwork)
                # Plan everything first so a short sheet cannot
                # leave the moulding already cut.
                plan = []
                for item_id, kind in chosen:
                    item = self._active("inventory_items", item_id,
                                        kind)
                    if item["category"] != kind:
                        raise ValidationError(
                            f"item {item['sku']} is "
                            f"{item['category']}, not {kind}")
                    if kind == "moulding":
                        required_mm = geo["moulding_required_mm"]
                        if item["quantity"] < required_mm:
                            raise ConflictError(
                                f"insufficient moulding: need "
                                f"{required_mm}mm of {item['sku']}, "
                                f"have {item['quantity']}mm")
                        plan.append((item, kind, {
                            "required_mm": required_mm,
                            "required_area_mm2": 0, "sheets": 0,
                            "waste_mm": geo["moulding_waste_mm"],
                            "waste_area_mm2": 0,
                            "utilization_bps":
                                geo["moulding_perimeter_mm"] * 10000
                                // required_mm,
                            "pieces": ",".join(
                                str(p) for p in
                                geo["moulding_pieces_mm"]),
                        }, required_mm))
                    else:
                        sizes = {
                            "mat_board": (
                                geo["mat_outer_width_mm"],
                                geo["mat_outer_height_mm"]),
                            "glass": (geo["glass_width_mm"],
                                      geo["glass_height_mm"]),
                            "backing": (geo["backing_width_mm"],
                                        geo["backing_height_mm"]),
                        }
                        pw, ph = sizes[kind]
                        sheet = d.sheets_needed(
                            pw, ph, item["sheet_width_mm"],
                            item["sheet_height_mm"])
                        if item["quantity"] < sheet["sheets"]:
                            raise ConflictError(
                                f"insufficient {kind}: need "
                                f"{sheet['sheets']} sheet(s) of "
                                f"{item['sku']}, have "
                                f"{item['quantity']}")
                        plan.append((item, kind, {
                            "required_mm": 0,
                            "required_area_mm2":
                                sheet["piece_area_mm2"],
                            "sheets": sheet["sheets"],
                            "waste_mm": 0,
                            "waste_area_mm2":
                                sheet["waste_area_mm2"],
                            "utilization_bps":
                                sheet["utilization_bps"],
                            "pieces": f"{pw}x{ph}",
                        }, sheet["sheets"]))
                first_cut_id = 0
                for item, kind, record, stock_delta in plan:
                    self._move_stock(item, -stock_delta, "cut",
                                     job_id=job_id, notes=notes)
                    cut_id = self.store.insert("cut_records", {
                        "job_id": job_id, "item_id": item["id"],
                        "material_kind": kind, **record,
                        "notes": d.optional_text(notes, "notes"),
                        "created_at": self._stamp()})
                    first_cut_id = first_cut_id or cut_id
                return first_cut_id

            self._idempotent(idempotency_key, "cut_materials",
                             fingerprint, create)
            return self.list_cut_records(job_id)

    def list_cut_records(self, job_id=0, item_id=0):
        rows = self.store.all("cut_records")
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        if item_id:
            rows = [r for r in rows if r["item_id"] == item_id]
        return rows

    def add_material_to_job(self, job_id, item_id, quantity,
                            notes="", idempotency_key=""):
        """Fit hardware/consumables to a job: stock down, job billed,
        exactly once under the idempotency key."""
        d.require_int(quantity, "quantity", 1, d.MAX_QUANTITY)
        with self.store.transaction():
            fingerprint = self._fingerprint(
                "fit_material", job_id, item_id, quantity,
                notes or "")

            def create():
                job = self._get("jobs", job_id, "job")
                if job["status"] not in ("intake", "design"):
                    # Fitting hardware after the estimate is
                    # approved would raise the total past what
                    # the customer approved and past the frozen
                    # deposit; it must be in the estimate (or a
                    # supplementary invoice) instead.
                    raise ConflictError(
                        "hardware can only be fitted before the "
                        "estimate is approved, so the approved "
                        "total and deposit always cover it; job "
                        f"is {job['status']}")
                self._block_total_change_if_invoiced(
                    job_id, "fit material")
                item = self._active("inventory_items", item_id,
                                    "inventory item")
                if item["category"] in ("moulding", "mat_board",
                                        "glass", "backing"):
                    raise ValidationError(
                        "cut materials go through cut_materials so "
                        "geometry and waste are recorded")
                unit_price = item["retail_price_cents"]
                self._move_stock(item, -quantity, "consume",
                                 job_id=job_id, notes=notes)
                line_id = self._insert_line(job_id, {
                    "service_id": 0, "service_code": "",
                    "category": "finishing",
                    "description": item["name"], "unit": "item",
                    "quantity": quantity,
                    "unit_price_cents": unit_price,
                    "line_total_cents": d.money_product(
                        quantity, unit_price),
                    "item_id": item_id,
                    "notes": d.optional_text(notes, "notes")})
                self._recompute_job(job_id)
                return line_id

            line_id = self._idempotent(idempotency_key,
                                       "add_material_to_job",
                                       fingerprint, create)
            return self._get("job_lines", line_id, "job line")

    # -- quality check ------------------------------------------------------------------
    def log_qc(self, job_id, diagonal_diff_mm, corners_ok=True,
               glass_clean=True, mat_aligned=True,
               backing_sealed=True, hardware_fitted=True,
               staff_id=0, notes=""):
        d.require_mm(diagonal_diff_mm, "diagonal_diff_mm", 0, 500)
        for value, field in ((corners_ok, "corners_ok"),
                             (glass_clean, "glass_clean"),
                             (mat_aligned, "mat_aligned"),
                             (backing_sealed, "backing_sealed"),
                             (hardware_fitted, "hardware_fitted")):
            d.require_bool(value, field)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] != "quality_check":
                raise ConflictError(
                    "quality checks are logged in the quality_check "
                    f"stage; job is {job['status']}")
            if staff_id:
                self._active("staff", staff_id, "staff")
            passed = diagonal_diff_mm <= self._setting_int(
                "qc_max_diagonal_diff_mm") and corners_ok \
                and glass_clean and mat_aligned and backing_sealed \
                and hardware_fitted
            qid = self.store.insert("qc_logs", {
                "job_id": job_id, "staff_id": staff_id or 0,
                "logged_on": self.today().isoformat(),
                "diagonal_diff_mm": diagonal_diff_mm,
                "corners_ok": int(corners_ok),
                "glass_clean": int(glass_clean),
                "mat_aligned": int(mat_aligned),
                "backing_sealed": int(backing_sealed),
                "hardware_fitted": int(hardware_fitted),
                "passed": int(passed),
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp(),
                "rework_count": job["rework_count"]})
            return self._get("qc_logs", qid, "qc log")

    def list_qc_logs(self, job_id=0):
        rows = self.store.all("qc_logs")
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    def qc_status(self, job_id):
        job = self.get_job(job_id)
        logs = self.list_qc_logs(job_id)
        latest = logs[-1] if logs else None
        # A pass is only fresh for the rework round it was logged
        # in: sending the job back to assembly invalidates it,
        # so a pre-rework pass can never release reworked work.
        fresh = bool(latest and latest["passed"]
                     and latest.get("rework_count", 0)
                     == job["rework_count"])
        return {
            "job_id": job_id, "kind": job["kind"],
            "required": job["kind"] in d.QC_JOB_KINDS,
            "checks": len(logs),
            "passed_checks": sum(1 for l in logs if l["passed"]),
            "latest_passed": fresh,
            "stale_pass": bool(latest and latest["passed"]
                               and not fresh),
            "max_diagonal_diff_mm": self._setting_int(
                "qc_max_diagonal_diff_mm"),
            "latest": latest,
        }

    def _check_qc_gate(self, job):
        if job["kind"] not in d.QC_JOB_KINDS:
            return
        status = self.qc_status(job["id"])
        if not status["latest_passed"]:
            raise ConflictError(
                "the latest quality check must pass (square within "
                f"{status['max_diagonal_diff_mm']}mm diagonal "
                "difference, corners, glass, mat, backing and "
                "hardware) before the job is ready")

    # -- unclaimed artwork / storage -------------------------------------------------------
    def _accrue_storage(self, job, as_of):
        """Accrue storage fees through as_of; idempotent per day."""
        if not job["ready_on"] or \
                job["kind"] not in d.PICKUP_JOB_KINDS:
            return 0
        ready = d.parse_date(job["ready_on"])
        free_until = ready + timedelta(
            days=self._setting_int("free_storage_days"))
        assessed = job["storage_assessed_through"]
        start = d.parse_date(assessed) if assessed else free_until
        if as_of <= start:
            return 0
        days = (as_of - start).days
        fee = days * self._setting_int("storage_fee_cents_per_day")
        if job["storage_fee_cents"] + fee > d.MAX_CENTS:
            raise ValidationError(
                "storage fees exceed the maximum supported "
                "amount")
        if fee:
            live = self._live_standard_invoice(job["id"])
            self.store.update("jobs", job["id"], {
                "storage_fee_cents": job["storage_fee_cents"] + fee,
                "storage_assessed_through": as_of.isoformat()})
            self._recompute_job(job["id"])
            if live:
                # The fee is real money owed; invoice it as an
                # internal supplementary tied to the exact fee
                # (total_delta 0: the total already moved).
                self._create_invoice(
                    "supplementary", job["id"], 0,
                    job["customer_id"], job["currency"], fee,
                    live["id"],
                    [("Storage fees", 1, fee, fee)],
                    "storage accrual", total_delta_cents=0)
                self._sync_invoice_status(job["id"])
        else:
            self.store.update("jobs", job["id"], {
                "storage_assessed_through": as_of.isoformat()})
        return fee

    def accrue_storage(self, job_id, as_of=None):
        day = self._as_of(as_of)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("ready", "unclaimed"):
                raise ConflictError(
                    "storage fees accrue on ready/unclaimed jobs")
            fee = self._accrue_storage(job, day)
            detail = self.job_detail(job_id)
            detail["accrued_cents"] = fee
            return detail

    def _check_unclaimed_eligible(self, job):
        if job["kind"] not in d.PICKUP_JOB_KINDS:
            raise ConflictError(
                "an installation job leaves nothing to collect")

    def mark_unclaimed(self, job_id, as_of=None):
        day = self._as_of(as_of)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] != "ready":
                raise ConflictError(
                    "only a ready job can become unclaimed")
            self._check_unclaimed_eligible(job)
            self._accrue_storage(job, day)
            self.store.update("jobs", job_id,
                              {"status": "unclaimed"})
            return self.job_detail(job_id)

    def record_warning(self, job_id, channel="phone", notes=""):
        d.require_enum(channel, "channel", d.WARNING_CHANNELS)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("ready", "unclaimed"):
                raise ConflictError(
                    "collection warnings are recorded on "
                    "ready/unclaimed jobs")
            wid = self.store.insert("warnings", {
                "job_id": job_id, "channel": channel,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            return self._get("warnings", wid, "warning")

    def list_warnings(self, job_id=0):
        rows = self.store.all("warnings")
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    def dispose_job(self, job_id):
        with self.store.transaction():
            return self._dispose_job(self._get("jobs", job_id,
                                               "job"))

    def _dispose_job(self, job):
        if job["status"] != "unclaimed":
            raise ConflictError(
                "only an unclaimed job can be disposed of")
        self._accrue_storage(job, self.today())
        job = self._get("jobs", job["id"], "job")
        ready = d.parse_date(job["ready_on"]) if job["ready_on"] \
            else self.today()
        disposal_day = ready + timedelta(
            days=self._setting_int("disposal_after_days"))
        if self.today() < disposal_day:
            raise ConflictError(
                "disposal is allowed from "
                f"{disposal_day.isoformat()} "
                f"({self._setting_int('disposal_after_days')} days "
                "after ready)")
        warnings = self.list_warnings(job["id"])
        minimum = self._setting_int("disposal_min_warnings")
        if len(warnings) < minimum:
            raise ConflictError(
                f"disposal needs at least {minimum} recorded "
                f"warnings; have {len(warnings)}")
        last_warning = max(
            d.parse_timestamp(w["created_at"]).date()
            for w in warnings)
        grace_end = last_warning + timedelta(
            days=d.DISPOSAL_FINAL_WARNING_DAYS)
        if self.today() < grace_end:
            raise ConflictError(
                "the final warning needs a "
                f"{d.DISPOSAL_FINAL_WARNING_DAYS}-day grace period; "
                f"disposal from {grace_end.isoformat()}")
        self.store.update("jobs", job["id"], {
            "status": "disposed",
            "disposed_on": self.today().isoformat()})
        artwork = self.store.get("artworks", job["artwork_id"])
        if artwork:
            self.store.update("artworks", artwork["id"],
                              {"status": "disposed"})
            self.store.retire_identifier("artwork_tag",
                                         artwork["tag_code"])
        return self.job_detail(job["id"])

    def unclaimed_jobs(self, as_of=None):
        day = self._as_of(as_of)
        rows = []
        for job in self.store.all("jobs"):
            if job["status"] in ("ready", "unclaimed") \
                    and job["ready_on"]:
                ready = d.parse_date(job["ready_on"])
                free_until = ready + timedelta(
                    days=self._setting_int("free_storage_days"))
                overdue_days = max(0, (day - free_until).days)
                rows.append({
                    **job,
                    "days_waiting": (day - ready).days,
                    "overdue_days": overdue_days,
                    "warnings": len(self.list_warnings(job["id"])),
                    "balance_cents": job["total_cents"]
                    - self._job_paid(job["id"]),
                })
        return rows

    # -- payments / refunds ---------------------------------------------------------------
    def _collect(self, job, amount, method, kind, staff_id,
                 reference, idempotency_key, gift_card_id):
        commission = self._commission_snapshot(staff_id)
        if method == "gift_card":
            if not gift_card_id:
                raise ValidationError(
                    "gift_card payment needs a gift_card_id")
            self._debit_gift_card(gift_card_id, amount,
                                  job["currency"], job_id=job["id"])
        elif method == "account":
            customer = self._active("customers", job["customer_id"],
                                    "customer")
            self._require_account_currency(job["currency"],
                                           customer)
            if customer["account_balance_cents"] + amount > \
                    customer["credit_limit_cents"]:
                raise ConflictError(
                    "charging this to account exceeds the customer "
                    "credit limit")
            self._set_account_balance(
                customer,
                customer["account_balance_cents"] + amount,
                job["currency"])
        pid = self.store.insert("payments", {
            "kind": kind, "job_id": job["id"], "retail_sale_id": 0,
            "customer_id": job["customer_id"],
            "gift_card_id": gift_card_id or 0,
            "amount_cents": amount, "method": method,
            "currency": job["currency"], "staff_id": staff_id or 0,
            "reference": d.optional_text(reference, "reference"),
            "idempotency_key": idempotency_key or "",
            "commission_bps": commission,
            "created_at": self._stamp()})
        self._sync_invoice_status(job["id"])
        return pid

    def add_payment(self, amount_cents, job_id=0, method="cash",
                    staff_id=0, reference="", gift_card_id=0,
                    idempotency_key=""):
        d.require_cents(amount_cents, "amount_cents", 1)
        d.require_enum(method, "method", d.PAYMENT_METHODS)
        if not job_id:
            raise ValidationError("add_payment needs a job_id")
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] in ("cancelled", "disposed"):
                raise ConflictError(
                    f"cannot pay a {job['status']} job")
            fingerprint = self._fingerprint(
                "payment", job_id, amount_cents, method, gift_card_id,
                staff_id or 0, reference or "")

            def create():
                fresh = self._get("jobs", job_id, "job")
                balance = fresh["total_cents"] \
                    - self._job_paid(job_id)
                if amount_cents > balance:
                    raise ValidationError(
                        f"payment exceeds the balance of {balance}")
                kind = "deposit" if fresh["status"] in (
                    "intake", "design", "estimate_approved") \
                    else "payment"
                return self._collect(fresh, amount_cents, method,
                                     kind, staff_id, reference,
                                     idempotency_key, gift_card_id)

            pid = self._idempotent(idempotency_key, "add_payment",
                                   fingerprint, create)
            return self._get("payments", pid, "payment")

    def collect_deposit(self, job_id, amount_cents=None,
                        method="cash", staff_id=0, reference="",
                        gift_card_id=0, idempotency_key=""):
        d.require_enum(method, "method", d.PAYMENT_METHODS)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in (
                    "intake", "design", "estimate_approved",
                    "cutting", "assembly", "quality_check"):
                raise ConflictError(
                    "deposits are collected before the job is "
                    "ready")
            # Before approval the due tracks the current total
            # (never the stale initial estimate); after approval
            # it is the frozen due, and collecting in production
            # is the top-up path after a deposit refund dropped
            # net paid below that due.
            due = job["deposit_due_cents"] \
                if job["estimate_approved"] else d.percent_of(
                    job["total_cents"], job["deposit_percent"])
            if amount_cents is None:
                amount_cents = due - self._job_paid(job_id)
                if amount_cents <= 0:
                    raise ConflictError(
                        "the required deposit is already collected")
            d.require_cents(amount_cents, "amount_cents", 1)
            fingerprint = self._fingerprint(
                "deposit", job_id, amount_cents, method, gift_card_id,
                staff_id or 0, reference or "")

            def create():
                fresh = self._get("jobs", job_id, "job")
                balance = fresh["total_cents"] \
                    - self._job_paid(job_id)
                if amount_cents > balance:
                    raise ValidationError(
                        f"deposit exceeds the balance of {balance}")
                return self._collect(fresh, amount_cents, method,
                                     "deposit", staff_id, reference,
                                     idempotency_key, gift_card_id)

            pid = self._idempotent(idempotency_key, "collect_deposit",
                                   fingerprint, create)
            return self._get("payments", pid, "payment")

    def list_payments(self, job_id=0, customer_id=0, staff_id=0):
        rows = self.store.all("payments")
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        if customer_id:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        if staff_id:
            rows = [r for r in rows if r["staff_id"] == staff_id]
        return rows

    def refund_payment(self, payment_id, amount_cents=None,
                       reason="", gift_card_id=0):
        with self.store.transaction():
            payment = self._get("payments", payment_id, "payment")
            if payment["kind"] in ("account_settlement",
                                   "gift_card_sale"):
                raise ConflictError(
                    f"a {payment['kind']} payment cannot be "
                    "refunded this way")
            if payment["retail_sale_id"]:
                raise ConflictError(
                    "a retail payment is refunded through the "
                    "return flow, so stock is restocked and any "
                    "invoice is credited; a direct refund would "
                    "strand both")
            already = sum(r["amount_cents"] for r in self.store.find(
                "refunds", payment_id=payment_id))
            refundable = payment["amount_cents"] - already
            if amount_cents is None:
                amount_cents = refundable
            d.require_cents(amount_cents, "amount_cents", 1)
            if amount_cents > refundable:
                raise ValidationError(
                    f"refund exceeds the refundable {refundable}")
            method = payment["method"]
            card_id = gift_card_id or payment["gift_card_id"]
            if method == "gift_card":
                if not card_id:
                    raise ValidationError(
                        "gift-card refunds go back onto a gift card")
                self._credit_gift_card(
                    card_id, amount_cents, "refund",
                    job_id=payment["job_id"],
                    retail_sale_id=payment["retail_sale_id"],
                    currency=payment["currency"])
            elif method == "account":
                customer = self._get("customers",
                                     payment["customer_id"],
                                     "customer")
                if customer["account_balance_cents"] < amount_cents:
                    raise ConflictError(
                        "account balance is lower than the refund; "
                        "the charge was already settled")
                self._set_account_balance(
                    customer,
                    customer["account_balance_cents"]
                    - amount_cents)
            rid = self.store.insert("refunds", {
                "job_id": payment["job_id"],
                "retail_sale_id": payment["retail_sale_id"],
                "payment_id": payment_id,
                "amount_cents": amount_cents, "method": method,
                "currency": payment["currency"],
                "reason": d.optional_text(reason, "reason"),
                "created_at": self._stamp()})
            if payment["job_id"]:
                self._sync_invoice_status(payment["job_id"])
            return self._get("refunds", rid, "refund")

    def list_refunds(self, job_id=0):
        rows = self.store.all("refunds")
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    # -- gift cards / store credit -----------------------------------------------------------
    def issue_gift_card(self, amount_cents, currency="", code="",
                        method="cash", staff_id=0, expires_on="",
                        notes="", idempotency_key=""):
        d.require_cents(amount_cents, "amount_cents", 1)
        d.require_enum(method, "method",
                       ("cash", "card", "bank_transfer", "other"))
        currency = d.validate_currency(
            currency or self.store.setting("currency", "USD"))
        if code:
            code = d.validate_code(code, "code")
        issued = self.today()
        if expires_on:
            expires = d.parse_date(expires_on, "expires_on")
            if expires <= issued:
                raise ValidationError(
                    "expires_on must be after the issue date")
        else:
            expires = issued + timedelta(
                days=self._setting_int("gift_card_expiry_days"))
        with self.store.transaction():
            fingerprint = self._fingerprint(
                "gift_issue", amount_cents, currency, code, method,
                staff_id or 0, expires.isoformat(), notes or "")

            def create():
                card_code = code
                if not card_code:
                    # Auto codes skip numbers already taken by a
                    # custom GC-shaped code or a retired one;
                    # only an explicitly requested code conflicts.
                    while True:
                        seq = self.store.next_sequence("gift_card")
                        card_code = f"GC-{seq:06d}"
                        if not self._find_by_code(
                                "gift_cards", "code", card_code) \
                                and not self.store.is_retired(
                                    "gift_card", card_code):
                            break
                elif self._find_by_code("gift_cards", "code",
                                        card_code) \
                        or self.store.is_retired("gift_card",
                                                 card_code):
                    raise ConflictError(
                        f"gift card code {card_code} already used")
                cid = self.store.insert("gift_cards", {
                    "code": card_code, "status": "active",
                    "currency": currency,
                    "initial_cents": amount_cents,
                    "balance_cents": amount_cents,
                    "issued_on": issued.isoformat(),
                    "expires_on": expires.isoformat(),
                    "notes": d.optional_text(notes, "notes"),
                    "created_at": self._stamp()})
                self.store.insert("gift_card_ledger", {
                    "gift_card_id": cid, "kind": "issue",
                    "delta_cents": amount_cents,
                    "balance_after_cents": amount_cents,
                    "job_id": 0, "retail_sale_id": 0, "notes": "",
                    "created_at": self._stamp()})
                self.store.insert("payments", {
                    "kind": "gift_card_sale", "job_id": 0,
                    "retail_sale_id": 0, "customer_id": 0,
                    "gift_card_id": cid,
                    "amount_cents": amount_cents, "method": method,
                    "currency": currency, "staff_id": staff_id or 0,
                    "reference": card_code,
                    "idempotency_key": idempotency_key or "",
                    "commission_bps":
                        self._commission_snapshot(staff_id),
                    "created_at": self._stamp()})
                return cid

            cid = self._idempotent(idempotency_key, "issue_gift_card",
                                   fingerprint, create)
            return self._get("gift_cards", cid, "gift card")

    def _debit_gift_card(self, card_id, amount, currency, job_id=0,
                         retail_sale_id=0):
        card = self._get("gift_cards", card_id, "gift card")
        if card["status"] != "active":
            raise ConflictError(
                f"gift card is {card['status']}, not active")
        if card["expires_on"] and \
                d.parse_date(card["expires_on"]) < self.today():
            raise ConflictError("gift card has expired")
        if card["currency"] != currency:
            raise ValidationError(
                "gift card currency does not match the charge; "
                "currencies are never converted")
        if amount > card["balance_cents"]:
            raise ValidationError(
                "gift card balance is insufficient")
        new_balance = card["balance_cents"] - amount
        self.store.update("gift_cards", card_id, {
            "balance_cents": new_balance,
            "status": "redeemed" if new_balance == 0 else "active"})
        self.store.insert("gift_card_ledger", {
            "gift_card_id": card_id, "kind": "redeem",
            "delta_cents": -amount,
            "balance_after_cents": new_balance,
            "job_id": job_id or 0,
            "retail_sale_id": retail_sale_id or 0, "notes": "",
            "created_at": self._stamp()})

    def _credit_gift_card(self, card_id, amount, kind, job_id=0,
                          retail_sale_id=0, currency=""):
        card = self._get("gift_cards", card_id, "gift card")
        if card["status"] in ("cancelled", "expired"):
            raise ConflictError(
                f"cannot credit a {card['status']} gift card")
        if currency and card["currency"] != currency:
            raise ValidationError(
                "gift card currency does not match the refund; "
                "currencies are never converted")
        if card["expires_on"] and \
                d.parse_date(card["expires_on"]) < self.today():
            raise ConflictError(
                "gift card has expired; refund to a live "
                "same-currency card instead")
        new_balance = card["balance_cents"] + amount
        if new_balance > d.MAX_CENTS:
            raise ValidationError(
                "gift card balance exceeds the maximum supported "
                "amount")
        self.store.update("gift_cards", card_id, {
            "balance_cents": new_balance, "status": "active"})
        self.store.insert("gift_card_ledger", {
            "gift_card_id": card_id, "kind": kind,
            "delta_cents": amount,
            "balance_after_cents": new_balance,
            "job_id": job_id or 0,
            "retail_sale_id": retail_sale_id or 0, "notes": "",
            "created_at": self._stamp()})

    def adjust_gift_card(self, card_id, delta_cents, reason=""):
        d.require_int(delta_cents, "delta_cents",
                      -d.MAX_CENTS, d.MAX_CENTS)
        if delta_cents == 0:
            raise ValidationError("delta_cents must not be zero")
        if not str(reason).strip():
            raise ValidationError("an adjustment needs a reason")
        with self.store.transaction():
            card = self._get("gift_cards", card_id, "gift card")
            if card["status"] in ("cancelled", "expired"):
                raise ConflictError(
                    f"cannot adjust a {card['status']} gift card")
            if card["expires_on"] and \
                    d.parse_date(card["expires_on"]) < self.today():
                raise ConflictError(
                    "cannot adjust a gift card past its expiry date")
            new_balance = card["balance_cents"] + delta_cents
            if new_balance < 0:
                raise ValidationError(
                    "adjustment would make the balance negative")
            if new_balance > d.MAX_CENTS:
                raise ValidationError(
                    "gift card balance exceeds the maximum "
                    "supported amount")
            self.store.update("gift_cards", card_id, {
                "balance_cents": new_balance,
                "status": "redeemed" if new_balance == 0
                else "active"})
            self.store.insert("gift_card_ledger", {
                "gift_card_id": card_id, "kind": "adjust",
                "delta_cents": delta_cents,
                "balance_after_cents": new_balance, "job_id": 0,
                "retail_sale_id": 0,
                "notes": d.require_text(reason, "reason"),
                "created_at": self._stamp()})
            return self._get("gift_cards", card_id, "gift card")

    def cancel_gift_card(self, card_id, method="cash"):
        d.require_enum(method, "method", d.PAYOUT_METHODS)
        with self.store.transaction():
            card = self._get("gift_cards", card_id, "gift card")
            if card["status"] in ("cancelled", "expired"):
                raise ConflictError(
                    f"gift card is already {card['status']}")
            if card["expires_on"] and \
                    d.parse_date(card["expires_on"]) < self.today():
                raise ConflictError(
                    "gift card has passed its expiry date; its "
                    "balance can no longer be paid out in cash")
            balance = card["balance_cents"]
            self.store.update("gift_cards", card_id, {
                "balance_cents": 0, "status": "cancelled"})
            self.store.insert("gift_card_ledger", {
                "gift_card_id": card_id, "kind": "cancel",
                "delta_cents": -balance, "balance_after_cents": 0,
                "job_id": 0, "retail_sale_id": 0, "notes": "",
                "created_at": self._stamp()})
            self.store.retire_identifier("gift_card", card["code"])
            if balance:
                self.store.insert("payouts", {
                    "kind": "gift_card_refund", "claim_id": 0,
                    "gift_card_id": card_id,
                    "amount_cents": balance, "method": method,
                    "currency": card["currency"], "reference": "",
                    "created_at": self._stamp()})
            return self._get("gift_cards", card_id, "gift card")

    def expire_gift_cards(self, as_of=None):
        day = self._as_of(as_of)
        expired = []
        with self.store.transaction():
            for card in self.store.all("gift_cards"):
                if card["status"] in ("active", "redeemed") and \
                        card["expires_on"] and \
                        d.parse_date(card["expires_on"]) < day:
                    balance = card["balance_cents"]
                    self.store.update("gift_cards", card["id"], {
                        "balance_cents": 0, "status": "expired"})
                    self.store.insert("gift_card_ledger", {
                        "gift_card_id": card["id"], "kind": "expire",
                        "delta_cents": -balance,
                        "balance_after_cents": 0, "job_id": 0,
                        "retail_sale_id": 0, "notes": "",
                        "created_at": self._stamp()})
                    self.store.retire_identifier("gift_card",
                                                 card["code"])
                    expired.append(card["id"])
        return {"expired_card_ids": expired, "count": len(expired)}

    def get_gift_card(self, card_id):
        return self._get("gift_cards", card_id, "gift card")

    def get_gift_card_by_code(self, code):
        row = self._find_by_code("gift_cards", "code", code)
        if row is None:
            raise NotFoundError(f"gift card {code} not found")
        return row

    def list_gift_cards(self, status=""):
        rows = self.store.all("gift_cards")
        if status:
            d.require_enum(status, "status", d.GIFT_CARD_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        return rows

    def gift_card_ledger(self, card_id):
        self.get_gift_card(card_id)
        return self.store.find("gift_card_ledger",
                               gift_card_id=card_id)

    # -- retail sales --------------------------------------------------------------------------
    def create_retail_sale(self, lines, customer_id=0, currency="",
                           discount_cents=0, discount_bps=0,
                           staff_id=0, method="cash",
                           gift_card_id=0, notes="",
                           idempotency_key=""):
        if not isinstance(lines, (list, tuple)) or not lines:
            raise ValidationError("a sale needs at least one line")
        if len(lines) > 200:
            raise ValidationError("a sale allows at most 200 lines")
        d.require_enum(method, "method", d.PAYMENT_METHODS)
        d.require_cents(discount_cents, "discount_cents")
        d.require_int(discount_bps, "discount_bps", 0,
                      d.MAX_DISCOUNT_BPS)
        if discount_cents and discount_bps:
            raise ValidationError(
                "give discount_cents or discount_bps, not both")
        currency = d.validate_currency(
            currency or self._shop_currency())
        with self.store.transaction():
            fingerprint = self._fingerprint(
                "retail", lines, customer_id or 0, currency,
                discount_cents, discount_bps, staff_id or 0, method,
                gift_card_id or 0, notes or "")

            def create():
                if customer_id:
                    self._active("customers", customer_id,
                                 "customer")
                resolved = []
                seen_artworks = set()
                for line in lines:
                    if not isinstance(line, dict):
                        raise ValidationError(
                            "each sale line must be an object")
                    d.check_no_unknown(
                        line, {"item_id", "artwork_id", "quantity",
                               "unit_price_cents", "description"},
                        "sale line fields")
                    quantity = d.require_int(
                        line.get("quantity", 1), "quantity", 1,
                        d.MAX_QUANTITY)
                    item_id = line.get("item_id") or 0
                    artwork_id = line.get("artwork_id") or 0
                    if bool(item_id) == bool(artwork_id):
                        raise ValidationError(
                            "a sale line needs exactly one of "
                            "item_id or artwork_id")
                    if artwork_id:
                        if quantity != 1:
                            raise ValidationError(
                                "a framed artwork sells as one piece")
                        if artwork_id in seen_artworks:
                            raise ValidationError(
                                "artwork appears twice in the sale")
                        seen_artworks.add(artwork_id)
                        artwork = self._active(
                            "artworks", artwork_id, "artwork")
                        if artwork["status"] != "for_sale":
                            raise ConflictError(
                                "only for-sale studio artwork can "
                                "be sold")
                        if any(j["status"]
                               in d.ACTIVE_JOB_STATUSES
                               for j in self.store.find(
                                   "jobs", artwork_id=artwork_id)):
                            raise ConflictError(
                                "artwork has an open framing job "
                                "and cannot be sold until it "
                                "closes")
                        if "unit_price_cents" not in line and \
                                artwork["currency"] != currency:
                            raise ValidationError(
                                "the artwork's declared value is "
                                f"in {artwork['currency']} but the "
                                f"sale is in {currency}; give an "
                                "explicit unit_price_cents in the "
                                "sale currency (currencies are "
                                "never converted)")
                        unit_price = line.get(
                            "unit_price_cents",
                            artwork["declared_value_cents"])
                        description = line.get("description") or \
                            artwork["title"]
                    else:
                        item = self._active("inventory_items",
                                            item_id,
                                            "inventory item")
                        if item["quantity"] < quantity:
                            raise ConflictError(
                                f"insufficient stock of "
                                f"{item['sku']}")
                        if "unit_price_cents" in line:
                            unit_price = line["unit_price_cents"]
                            line_total = d.money_product(
                                quantity, d.require_cents(
                                    unit_price,
                                    "unit_price_cents"))
                        elif item["price_basis"] == "per_meter":
                            # Quantity is millimetres of moulding.
                            line_total = d.price_material(
                                quantity,
                                item["retail_price_cents"],
                                "per_meter")
                            unit_price = item["retail_price_cents"]
                        elif item["price_basis"] == "per_sqm":
                            raise ValidationError(
                                "per-square-metre stock sells by "
                                "the sheet; give unit_price_cents")
                        else:
                            unit_price = item["retail_price_cents"]
                            line_total = d.money_product(
                                quantity, unit_price)
                        description = line.get("description") or \
                            item["name"]
                        resolved.append({
                            "item_id": item_id, "artwork_id": 0,
                            "description": d.require_text(
                                description, "description",
                                max_len=300),
                            "quantity": quantity,
                            "unit_price_cents": d.require_cents(
                                unit_price, "unit_price_cents"),
                            "line_total_cents": line_total})
                        continue
                    unit_price = d.require_cents(
                        unit_price, "unit_price_cents")
                    resolved.append({
                        "item_id": 0, "artwork_id": artwork_id,
                        "description": d.require_text(
                            description, "description", max_len=300),
                        "quantity": 1,
                        "unit_price_cents": unit_price,
                        "line_total_cents": unit_price})
                subtotal = sum(r["line_total_cents"]
                               for r in resolved)
                if subtotal > d.MAX_CENTS:
                    raise ValidationError(
                        "sale total exceeds the maximum "
                        "supported amount")
                discount = discount_cents or d.bps_of(
                    subtotal, discount_bps)
                if discount > subtotal or (
                        subtotal and discount * 10000
                        > subtotal * d.MAX_DISCOUNT_BPS):
                    raise ValidationError(
                        "discount exceeds the maximum allowed share")
                total = subtotal - discount
                if method == "account":
                    if not customer_id:
                        raise ValidationError(
                            "an account sale needs a customer")
                    customer = self._active("customers",
                                            customer_id,
                                            "customer")
                    self._require_account_currency(currency,
                                                   customer)
                    if customer["account_balance_cents"] + total > \
                            customer["credit_limit_cents"]:
                        raise ConflictError(
                            "sale exceeds the customer credit limit")
                sale_id = self.store.insert("retail_sales", {
                    "customer_id": customer_id or 0,
                    "status": "completed", "currency": currency,
                    "subtotal_cents": subtotal,
                    "discount_cents": discount,
                    "discount_bps": discount_bps,
                    "total_cents": total, "staff_id": staff_id or 0,
                    "notes": d.optional_text(notes, "notes"),
                    "created_at": self._stamp(),
                    "supplementary_cents": 0})
                for row in resolved:
                    self.store.insert("retail_sale_lines", {
                        "sale_id": sale_id, **row,
                        "returned_quantity": 0, "refunded_cents": 0})
                    if row["item_id"]:
                        item = self._get("inventory_items",
                                         row["item_id"],
                                         "inventory item")
                        self._move_stock(
                            item, -row["quantity"], "retail_sale",
                            retail_sale_id=sale_id)
                    if row["artwork_id"]:
                        self.store.update(
                            "artworks", row["artwork_id"],
                            {"status": "sold",
                             "customer_id": customer_id or 0})
                if total > 0:
                    if method == "gift_card":
                        if not gift_card_id:
                            raise ValidationError(
                                "gift_card payment needs a "
                                "gift_card_id")
                        self._debit_gift_card(
                            gift_card_id, total, currency,
                            retail_sale_id=sale_id)
                    elif method == "account":
                        customer = self._get("customers",
                                             customer_id,
                                             "customer")
                        self._set_account_balance(
                            customer,
                            customer["account_balance_cents"]
                            + total, currency)
                    self.store.insert("payments", {
                        "kind": "retail", "job_id": 0,
                        "retail_sale_id": sale_id,
                        "customer_id": customer_id or 0,
                        "gift_card_id": gift_card_id or 0,
                        "amount_cents": total, "method": method,
                        "currency": currency,
                        "staff_id": staff_id or 0, "reference": "",
                        "idempotency_key": idempotency_key or "",
                        "commission_bps":
                            self._commission_snapshot(staff_id),
                        "created_at": self._stamp()})
                return sale_id

            sale_id = self._idempotent(idempotency_key,
                                       "create_retail_sale",
                                       fingerprint, create)
            return self.retail_sale_detail(sale_id)

    def retail_sale_detail(self, sale_id):
        sale = self._get("retail_sales", sale_id, "retail sale")
        detail = dict(sale)
        detail["lines"] = self.store.find("retail_sale_lines",
                                          sale_id=sale_id)
        detail["refunded_cents"] = sum(
            r["amount_cents"] for r in self.store.find(
                "refunds", retail_sale_id=sale_id))
        return detail

    def list_retail_sales(self, customer_id=0, status=""):
        rows = self.store.all("retail_sales")
        if status:
            d.require_enum(status, "status", d.RETAIL_SALE_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if customer_id:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        return rows

    def _live_retail_standard_invoice(self, sale_id):
        for invoice in self.store.find("invoices",
                                       retail_sale_id=sale_id):
            if invoice["kind"] == "standard" and \
                    invoice["status"] != "void":
                return invoice
        return None

    def _auto_credit_retail_return(self, sale, refund_total):
        """Credit a return against a live invoice in the same
        transaction, so the tax document never stays at full
        gross for goods that came back. The sale total already
        stands (the refund is the money movement), so the
        credit carries total_delta 0 like a storage
        supplementary. If earlier manual credits already ate
        the invoiced amount, the return is blocked instead of
        inventing a negative invoice."""
        parent = self._live_retail_standard_invoice(sale["id"])
        if not parent:
            return None
        live = [i for i in self.store.find(
            "invoices", retail_sale_id=sale["id"])
            if i["status"] != "void"]
        net_invoiced = sum(i["gross_cents"] for i in live)
        if refund_total > net_invoiced:
            raise ConflictError(
                "the return refund exceeds the net invoiced "
                f"amount of {net_invoiced}; void the earlier "
                "credit invoice before returning")
        return self._create_invoice(
            "credit", 0, sale["id"], sale["customer_id"],
            sale["currency"], -refund_total, parent["id"],
            [("Retail return", 1, -refund_total, -refund_total)],
            "retail return", total_delta_cents=0)

    def return_retail_items(self, sale_id, returns, restock=True,
                            gift_card_id=0, refund_method=""):
        """Return sale lines, refunding each line's exact discounted
        share so partial returns always sum to the amount paid.

        Goods are always returnable: the refund goes back by
        the original tender where that tender can still take
        it, and is otherwise rerouted and recorded. A sale
        paid by a gift card that has since expired or been
        cancelled refunds onto ``gift_card_id`` (a live
        same-currency card, mirroring refund_payment) when
        one is given, else by ``refund_method`` (default
        cash). An on-account sale whose charge was already
        settled refunds the still-open account part to the
        account and the remainder by ``refund_method``, or
        by the tender of the customer's most recent account
        settlement, or cash. Each leg is its own refund row,
        so the money is always routed somewhere recorded. An
        explicit card that is dead or in another currency
        fails the whole return closed.
        """
        if not isinstance(returns, (list, tuple)) or not returns:
            raise ValidationError("give at least one return")
        d.require_bool(restock, "restock")
        if gift_card_id:
            d.require_int(gift_card_id, "gift_card_id", 1)
        if refund_method:
            d.require_enum(
                refund_method, "refund_method",
                ("cash", "card", "bank_transfer", "other"))
        with self.store.transaction():
            sale = self._get("retail_sales", sale_id, "retail sale")
            if sale["status"] == "returned":
                raise ConflictError("sale is already fully returned")
            lines = self.store.find("retail_sale_lines",
                                    sale_id=sale_id)
            by_id = {l["id"]: l for l in lines}
            # Discounted share of every line, exact to the cent.
            shares = _exact_shares(
                [l["line_total_cents"] for l in lines],
                sale["subtotal_cents"] - sale["discount_cents"])
            share_by_id = {l["id"]: s
                           for l, s in zip(lines, shares)}
            wanted = {}
            for entry in returns:
                if not isinstance(entry, dict):
                    raise ValidationError(
                        "each return must be an object")
                d.check_no_unknown(entry, {"line_id", "quantity"},
                                   "return fields")
                line_id = entry.get("line_id")
                quantity = d.require_int(
                    entry.get("quantity", 1), "quantity", 1,
                    d.MAX_QUANTITY)
                if line_id not in by_id:
                    raise ValidationError(
                        "return line does not belong to this sale")
                wanted[line_id] = wanted.get(line_id, 0) + quantity
            refund_total = 0
            for line_id, quantity in wanted.items():
                line = by_id[line_id]
                remaining = line["quantity"] \
                    - line["returned_quantity"]
                if quantity > remaining:
                    raise ValidationError(
                        "return quantity exceeds what was sold")
                # Refund the share of the returned units: the full
                # share when the line is fully returned, otherwise
                # the proportional share of the units, with the
                # last unit taking the rounding remainder.
                new_returned = line["returned_quantity"] + quantity
                share = share_by_id[line_id]
                if new_returned == line["quantity"]:
                    refund = share - line["refunded_cents"]
                else:
                    refund = share * new_returned \
                        // line["quantity"] \
                        - line["refunded_cents"]
                refund_total += refund
                self.store.update("retail_sale_lines", line_id, {
                    "returned_quantity": new_returned,
                    "refunded_cents":
                        line["refunded_cents"] + refund})
                if restock and line["item_id"]:
                    item = self._get("inventory_items",
                                     line["item_id"],
                                     "inventory item")
                    self._move_stock(item, quantity,
                                     "retail_return",
                                     retail_sale_id=sale_id)
                if line["artwork_id"]:
                    if any(j["status"] in d.ACTIVE_JOB_STATUSES
                           for j in self.store.find(
                               "jobs",
                               artwork_id=line["artwork_id"])):
                        raise ConflictError(
                            "artwork has an open framing job and "
                            "cannot be returned to for-sale until "
                            "it closes")
                    self.store.update("artworks",
                                      line["artwork_id"],
                                      {"status": "for_sale",
                                       "customer_id": 0})
            payments = self.store.find("payments",
                                       retail_sale_id=sale_id)
            payment = payments[0] if payments else None
            refund_routes = []
            if refund_total > 0:
                if payment is None:
                    raise ConflictError(
                        "sale has no payment to refund against")
                already = sum(r["amount_cents"] for r in
                              self.store.find(
                                  "refunds",
                                  retail_sale_id=sale_id))
                if already + refund_total > \
                        payment["amount_cents"] + \
                        sale.get("supplementary_cents", 0):
                    raise ConflictError(
                        "returns would refund more than was paid")
                if gift_card_id and \
                        payment["method"] != "gift_card":
                    raise ValidationError(
                        "gift_card_id only reroutes a return "
                        "paid by gift card")
                # Route the refund: original tender first, a
                # recorded fallback for whatever it cannot
                # take (dead gift card, settled account), so
                # a return is never stranded. Everything runs
                # in this transaction, so a dead or
                # wrong-currency explicit card rolls the
                # whole return back.
                if payment["method"] == "gift_card":
                    if gift_card_id:
                        # Explicit live same-currency card;
                        # _credit_gift_card fails closed on a
                        # dead or wrong-currency card.
                        refund_routes.append(
                            ("gift_card", refund_total,
                             gift_card_id, "retail return"))
                    else:
                        card = self.store.get(
                            "gift_cards", payment["gift_card_id"])
                        live = card is not None and card[
                            "status"] in ("active", "redeemed") \
                            and card["currency"] == \
                            sale["currency"] and not (
                                card["expires_on"] and
                                d.parse_date(card["expires_on"])
                                < self.today())
                        if live:
                            refund_routes.append(
                                ("gift_card", refund_total,
                                 card["id"], "retail return"))
                        else:
                            fallback = refund_method or "cash"
                            refund_routes.append((
                                fallback, refund_total, 0,
                                "retail return; original gift "
                                "card expired/cancelled, "
                                f"refunded by {fallback}"))
                elif payment["method"] == "account":
                    customer = self._get("customers",
                                         sale["customer_id"],
                                         "customer")
                    on_account = min(
                        customer["account_balance_cents"],
                        refund_total)
                    if on_account:
                        refund_routes.append(
                            ("account", on_account, 0,
                             "retail return"))
                        self._set_account_balance(
                            customer,
                            customer["account_balance_cents"]
                            - on_account)
                    remainder = refund_total - on_account
                    if remainder:
                        fallback = refund_method
                        if not fallback:
                            settlements = [
                                p for p in self.store.find(
                                    "payments",
                                    customer_id=sale[
                                        "customer_id"])
                                if p["kind"] ==
                                "account_settlement"]
                            fallback = settlements[-1]["method"] \
                                if settlements else "cash"
                        refund_routes.append((
                            fallback, remainder, 0,
                            "retail return; account charge "
                            "already settled, refunded by "
                            f"{fallback}"))
                else:
                    refund_routes.append(
                        (payment["method"], refund_total, 0,
                         "retail return"))
                for method, amount, card_id, reason in \
                        refund_routes:
                    if method == "gift_card":
                        self._credit_gift_card(
                            card_id, amount, "refund",
                            retail_sale_id=sale_id,
                            currency=sale["currency"])
                    self.store.insert("refunds", {
                        "job_id": 0, "retail_sale_id": sale_id,
                        "payment_id": payment["id"],
                        "amount_cents": amount,
                        "method": method,
                        "currency": sale["currency"],
                        "reason": reason,
                        "created_at": self._stamp()})
            if refund_total > 0:
                self._auto_credit_retail_return(sale, refund_total)
            fresh_lines = self.store.find("retail_sale_lines",
                                          sale_id=sale_id)
            if all(l["returned_quantity"] == l["quantity"]
                   for l in fresh_lines):
                status = "returned"
            else:
                status = "partially_returned"
            self.store.update("retail_sales", sale_id,
                              {"status": status})
            detail = self.retail_sale_detail(sale_id)
            detail["refund_cents"] = refund_total
            detail["refund_routes"] = [
                {"method": method, "amount_cents": amount,
                 "gift_card_id": card_id}
                for method, amount, card_id, _reason
                in refund_routes]
            return detail

    # -- invoices ------------------------------------------------------------------------------
    def issue_invoice(self, job_id=0, retail_sale_id=0, notes=""):
        if bool(job_id) == bool(retail_sale_id):
            raise ValidationError(
                "give exactly one of job_id or retail_sale_id")
        with self.store.transaction():
            if job_id:
                job = self._get("jobs", job_id, "job")
                if job["status"] in ("cancelled", "disposed"):
                    raise ConflictError(
                        f"cannot invoice a {job['status']} job")
                if self._live_standard_invoice(job_id):
                    raise ConflictError(
                        "job already has a live standard invoice")
                gross = job["total_cents"]
                customer_id, currency = job["customer_id"], \
                    job["currency"]
                lines = [(l["description"], l["quantity"],
                          l["unit_price_cents"],
                          l["line_total_cents"])
                         for l in self._job_lines(job_id)]
                if job["materials_cents"]:
                    lines.append(("Cut materials", 1,
                                  job["materials_cents"],
                                  job["materials_cents"]))
                if job["discount_cents"]:
                    lines.append(("Discount", 1,
                                  -job["discount_cents"],
                                  -job["discount_cents"]))
                if job["storage_fee_cents"]:
                    lines.append(("Storage fees", 1,
                                  job["storage_fee_cents"],
                                  job["storage_fee_cents"]))
                if job.get("supplementary_cents"):
                    lines.append(("Supplementary charges", 1,
                                  job["supplementary_cents"],
                                  job["supplementary_cents"]))
            else:
                sale = self._get("retail_sales", retail_sale_id,
                                 "retail sale")
                if sale["status"] == "returned":
                    raise ConflictError(
                        "cannot invoice a fully returned sale")
                for invoice in self.store.find(
                        "invoices", retail_sale_id=retail_sale_id):
                    if invoice["kind"] == "standard" and \
                            invoice["status"] != "void":
                        raise ConflictError(
                            "sale already has a live standard "
                            "invoice")
                gross = sale["total_cents"]
                customer_id, currency = sale["customer_id"], \
                    sale["currency"]
                lines = [(l["description"], l["quantity"],
                          l["unit_price_cents"],
                          l["line_total_cents"]) for l in
                         self.store.find("retail_sale_lines",
                                         sale_id=retail_sale_id)]
                if sale["discount_cents"]:
                    lines.append(("Discount", 1,
                                  -sale["discount_cents"],
                                  -sale["discount_cents"]))
                if sale.get("supplementary_cents"):
                    lines.append(("Supplementary charges", 1,
                                  sale["supplementary_cents"],
                                  sale["supplementary_cents"]))
                refunded = sum(r["amount_cents"] for r in
                               self.store.find(
                                   "refunds",
                                   retail_sale_id=retail_sale_id))
                if refunded:
                    gross -= refunded
                    lines.append(("Returns", 1, -refunded,
                                  -refunded))
            invoice_id = self._create_invoice(
                "standard", job_id, retail_sale_id, customer_id,
                currency, gross, 0, lines, notes)
            if job_id:
                self._sync_invoice_status(job_id)
            return self.invoice_detail(invoice_id)

    def _create_invoice(self, kind, job_id, retail_sale_id,
                        customer_id, currency, gross, parent_id,
                        lines, notes, total_delta_cents=0):
        vat_bps = self._setting_int("vat_bps")
        # Gross is VAT-inclusive; net rounds half up, VAT is the
        # remainder so net + VAT always equals gross exactly.
        if vat_bps:
            magnitude = (abs(gross) * 10000 * 2 + (10000 + vat_bps)) \
                // (2 * (10000 + vat_bps))
            net = magnitude if gross >= 0 else -magnitude
        else:
            net = gross
        seq = self.store.next_sequence("invoice")
        number = f"INV-{seq:06d}"
        invoice_id = self.store.insert("invoices", {
            "number": number, "kind": kind, "job_id": job_id or 0,
            "retail_sale_id": retail_sale_id or 0,
            "customer_id": customer_id or 0,
            "parent_invoice_id": parent_id or 0,
            "status": "open", "currency": currency,
            "vat_bps": vat_bps, "net_cents": net,
            "vat_cents": gross - net, "gross_cents": gross,
            "issued_on": self.today().isoformat(),
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp(),
            "total_delta_cents": total_delta_cents})
        for description, quantity, unit_price, total in lines:
            self.store.insert("invoice_lines", {
                "invoice_id": invoice_id,
                "description": description, "quantity": quantity,
                "unit_price_cents": unit_price,
                "line_total_cents": total})
        return invoice_id

    def _check_invoice_target_live(self, parent):
        if parent["job_id"]:
            job = self._get("jobs", parent["job_id"], "job")
            if job["status"] in ("cancelled", "disposed"):
                raise ConflictError(
                    f"cannot adjust invoices on a "
                    f"{job['status']} job")
        if parent["retail_sale_id"]:
            sale = self._get("retail_sales",
                             parent["retail_sale_id"], "retail sale")
            if sale["status"] == "returned":
                raise ConflictError(
                    "cannot adjust invoices on a fully returned "
                    "sale")

    def _apply_invoice_delta(self, parent, delta):
        if not delta:
            return
        if parent["job_id"]:
            job = self._get("jobs", parent["job_id"], "job")
            self.store.update("jobs", job["id"], {
                "supplementary_cents":
                    job.get("supplementary_cents", 0) + delta})
            self._recompute_job(job["id"])
        elif parent["retail_sale_id"]:
            sale = self._get("retail_sales",
                             parent["retail_sale_id"], "retail sale")
            self.store.update("retail_sales", sale["id"], {
                "supplementary_cents":
                    sale.get("supplementary_cents", 0) + delta,
                "total_cents": sale["total_cents"] + delta})

    def supplementary_invoice(self, parent_invoice_id, amount_cents,
                              description="Supplementary charge",
                              notes=""):
        d.require_cents(amount_cents, "amount_cents", 1)
        with self.store.transaction():
            parent = self._get("invoices", parent_invoice_id,
                               "invoice")
            if parent["kind"] != "standard" \
                    or parent["status"] == "void":
                raise ConflictError(
                    "supplementary invoices attach to a live "
                    "standard invoice")
            self._check_invoice_target_live(parent)
            manual = sum(i["gross_cents"] for i in self.store.find(
                "invoices", parent_invoice_id=parent_invoice_id)
                if i["kind"] == "supplementary"
                and i["status"] != "void"
                and i.get("total_delta_cents"))
            if manual + amount_cents > parent["gross_cents"]:
                raise ValidationError(
                    "supplementary charges exceed the parent "
                    "invoice gross")
            if parent["job_id"]:
                job = self._get("jobs", parent["job_id"], "job")
                if job["total_cents"] + amount_cents \
                        > d.MAX_CENTS:
                    raise ValidationError(
                        "job total exceeds the maximum supported "
                        "amount")
            elif parent["retail_sale_id"]:
                sale = self._get("retail_sales",
                                 parent["retail_sale_id"],
                                 "retail sale")
                if sale["total_cents"] + amount_cents \
                        > d.MAX_CENTS:
                    raise ValidationError(
                        "sale total exceeds the maximum "
                        "supported amount")
            invoice_id = self._create_invoice(
                "supplementary", parent["job_id"],
                parent["retail_sale_id"], parent["customer_id"],
                parent["currency"], amount_cents, parent_invoice_id,
                [(d.require_text(description, "description",
                                 max_len=300), 1, amount_cents,
                  amount_cents)], notes,
                total_delta_cents=amount_cents)
            self._apply_invoice_delta(parent, amount_cents)
            if parent["job_id"]:
                self._sync_invoice_status(parent["job_id"])
            return self.invoice_detail(invoice_id)

    def credit_invoice(self, parent_invoice_id, amount_cents,
                       description="Credit", notes=""):
        d.require_cents(amount_cents, "amount_cents", 1)
        with self.store.transaction():
            parent = self._get("invoices", parent_invoice_id,
                               "invoice")
            if parent["kind"] != "standard" \
                    or parent["status"] == "void":
                raise ConflictError(
                    "credit invoices attach to a live standard "
                    "invoice")
            self._check_invoice_target_live(parent)
            children = [i for i in self.store.find(
                "invoices", parent_invoice_id=parent_invoice_id)
                if i["status"] != "void"]
            credited = sum(-i["gross_cents"] for i in children
                           if i["kind"] == "credit")
            supplementary = sum(i["gross_cents"] for i in children
                                if i["kind"] == "supplementary")
            if credited + amount_cents > \
                    parent["gross_cents"] + supplementary:
                raise ValidationError(
                    "credits exceed the net invoiced amount")
            # Credit floor: a credit may never push what is owed
            # below what was actually paid net of refunds.
            # Below that, the honest movement is a refund, not a
            # credit that leaves a negative balance receivable
            # and still lets the payment be refunded in cash.
            if parent["job_id"]:
                job = self._get("jobs", parent["job_id"], "job")
                floor_room = job["total_cents"] \
                    - self._job_paid(job["id"])
            else:
                sale = self._get("retail_sales",
                                 parent["retail_sale_id"],
                                 "retail sale")
                refunded = sum(
                    r["amount_cents"] for r in self.store.find(
                        "refunds", retail_sale_id=sale["id"]))
                net_paid = sum(
                    pay["amount_cents"] for pay in self.store.find(
                        "payments", retail_sale_id=sale["id"])) \
                    - refunded
                floor_room = sale["total_cents"] - refunded \
                    - net_paid
            if amount_cents > floor_room:
                raise ValidationError(
                    "credit would push the amount owed below "
                    "what was paid net of refunds; refund the "
                    "payment instead")
            invoice_id = self._create_invoice(
                "credit", parent["job_id"],
                parent["retail_sale_id"], parent["customer_id"],
                parent["currency"], -amount_cents,
                parent_invoice_id,
                [(d.require_text(description, "description",
                                 max_len=300), 1, -amount_cents,
                  -amount_cents)], notes,
                total_delta_cents=-amount_cents)
            self._apply_invoice_delta(parent, -amount_cents)
            if parent["job_id"]:
                self._sync_invoice_status(parent["job_id"])
            return self.invoice_detail(invoice_id)

    def void_invoice(self, invoice_id, reason=""):
        with self.store.transaction():
            invoice = self._get("invoices", invoice_id, "invoice")
            if invoice["status"] == "void":
                raise ConflictError("invoice is already void")
            children = [i for i in self.store.find(
                "invoices", parent_invoice_id=invoice_id)
                if i["status"] != "void"]
            if children:
                raise ConflictError(
                    "void the supplementary/credit invoices first")
            if invoice["kind"] in ("supplementary", "credit") \
                    and not invoice.get("total_delta_cents"):
                # Storage supplementaries and retail-return
                # credits mirror a total that already moved;
                # voiding one would silently diverge the live
                # invoice gross from the job/sale total.
                raise ConflictError(
                    "this invoice mirrors a storage fee or a "
                    "retail return that already moved the total "
                    "and cannot be voided; issue a credit "
                    "invoice instead")
            if invoice.get("total_delta_cents", 0) > 0:
                # Voiding a supplementary lowers the total; it
                # may not drop below net paid either.
                if invoice["job_id"]:
                    job = self._get("jobs", invoice["job_id"],
                                    "job")
                    if job["total_cents"] \
                            - invoice["total_delta_cents"] \
                            < self._job_paid(job["id"]):
                        raise ConflictError(
                            "voiding would push the job total "
                            "below what was paid net of refunds; "
                            "refund first")
                elif invoice["retail_sale_id"]:
                    sale = self._get(
                        "retail_sales", invoice["retail_sale_id"],
                        "retail sale")
                    refunded = sum(
                        r["amount_cents"] for r in self.store.find(
                            "refunds",
                            retail_sale_id=sale["id"]))
                    net_paid = sum(
                        pay["amount_cents"]
                        for pay in self.store.find(
                            "payments",
                            retail_sale_id=sale["id"])) - refunded
                    if sale["total_cents"] \
                            - invoice["total_delta_cents"] \
                            - refunded < net_paid:
                        raise ConflictError(
                            "voiding would push the sale total "
                            "below what was paid net of refunds; "
                            "refund first")
            self.store.update("invoices", invoice_id, {
                "status": "void",
                "notes": (invoice["notes"] +
                          (f" Void: {reason}" if reason else "")
                          ).strip()})
            self.store.retire_identifier("invoice",
                                         invoice["number"])
            if invoice.get("total_delta_cents"):
                self._apply_invoice_delta(
                    invoice, -invoice["total_delta_cents"])
            if invoice["job_id"]:
                self._sync_invoice_status(invoice["job_id"])
            return self.invoice_detail(invoice_id)

    def _sync_invoice_status(self, job_id):
        invoice = self._live_standard_invoice(job_id)
        if not invoice:
            return
        live = [i for i in self.store.find("invoices",
                                           job_id=job_id)
                if i["status"] != "void"]
        net_invoiced = sum(i["gross_cents"] for i in live)
        paid = self._job_paid(job_id)
        status = "paid" if paid >= net_invoiced else "open"
        for row in live:
            if status != row["status"]:
                self.store.update("invoices", row["id"],
                                  {"status": status})

    def invoice_detail(self, invoice_id):
        invoice = self._get("invoices", invoice_id, "invoice")
        detail = dict(invoice)
        detail["lines"] = self.store.find("invoice_lines",
                                          invoice_id=invoice_id)
        detail["children"] = self.store.find(
            "invoices", parent_invoice_id=invoice_id)
        return detail

    def get_invoice_by_number(self, number):
        row = self._find_by_code("invoices", "number", number)
        if row is None:
            raise NotFoundError(f"invoice {number} not found")
        return self.invoice_detail(row["id"])

    def list_invoices(self, status="", customer_id=0, job_id=0):
        rows = self.store.all("invoices")
        if status:
            d.require_enum(status, "status", d.INVOICE_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if customer_id:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    # -- damage claims --------------------------------------------------------------------------------
    @staticmethod
    def _compute_claim_cap(declared, basis_cents, multiplier):
        """Cap from frozen inputs only: the smaller of the
        same-currency declared value and basis x multiplier,
        where a zero input means that constraint is absent.
        Both zero is a real zero cap."""
        by_basis = basis_cents * multiplier
        if declared:
            return min(declared, by_basis) if by_basis else declared
        return by_basis

    def claim_cap(self, job):
        # The stored cap is the frozen cap, including a stored
        # zero: it is never recomputed from live settings or the
        # current total.
        return job["claim_cap_cents"]

    def add_claim(self, job_id, claimed_cents, kind="damage",
                  description=""):
        d.require_cents(claimed_cents, "claimed_cents", 1)
        d.require_enum(kind, "kind", d.CLAIM_KINDS)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] in ("cancelled", "disposed"):
                raise ConflictError(
                    f"cannot claim on a {job['status']} job")
            cap = self.claim_cap(job)
            cid = self.store.insert("claims", {
                "job_id": job_id, "artwork_id": job["artwork_id"],
                "kind": kind, "status": "open",
                "currency": job["currency"],
                "claimed_cents": claimed_cents, "approved_cents": 0,
                "paid_cents": 0, "cap_cents": cap,
                "frozen_declared_cents":
                    job["declared_value_cents"],
                "description": d.optional_text(description,
                                               "description"),
                "created_at": self._stamp(), "resolved_at": ""})
            return self.get_claim(cid)

    def _aggregate_approved(self, job_id, exclude_id=0):
        return sum(c["approved_cents"] for c in
                   self.store.find("claims", job_id=job_id)
                   if c["id"] != exclude_id
                   and c["status"] in ("approved", "paid"))

    def set_claim_status(self, claim_id, status, approved_cents=None):
        d.require_enum(status, "status",
                       ("investigating", "approved", "rejected"))
        with self.store.transaction():
            claim = self._get("claims", claim_id, "claim")
            if claim["status"] in ("paid", "rejected"):
                raise ConflictError(
                    f"a {claim['status']} claim is closed")
            if claim["paid_cents"] and status in (
                    "investigating", "rejected"):
                raise ConflictError(
                    "a claim with money already paid cannot go "
                    "back to investigating or be rejected; the "
                    "paid amount stands")
            updates = {"status": status}
            if status == "investigating":
                updates["approved_cents"] = 0
                updates["resolved_at"] = ""
            if status == "approved":
                if approved_cents is None:
                    approved_cents = claim["claimed_cents"]
                d.require_cents(approved_cents, "approved_cents", 1)
                if approved_cents > claim["claimed_cents"]:
                    raise ValidationError(
                        "approved amount exceeds the claimed amount")
                if approved_cents < claim["paid_cents"]:
                    raise ValidationError(
                        "approved amount cannot drop below what "
                        "was already paid")
                others = self._aggregate_approved(
                    claim["job_id"], exclude_id=claim_id)
                if others + approved_cents > claim["cap_cents"]:
                    raise ValidationError(
                        "aggregate approved claims would exceed "
                        f"the liability cap of {claim['cap_cents']}")
                updates["approved_cents"] = approved_cents
                updates["resolved_at"] = self._stamp()
            if status == "rejected":
                updates["approved_cents"] = 0
                updates["resolved_at"] = self._stamp()
            self.store.update("claims", claim_id, updates)
            return self.get_claim(claim_id)

    def approve_claim(self, claim_id, approved_cents=None):
        return self.set_claim_status(claim_id, "approved",
                                     approved_cents)

    def reject_claim(self, claim_id):
        return self.set_claim_status(claim_id, "rejected")

    def investigate_claim(self, claim_id):
        return self.set_claim_status(claim_id, "investigating")

    def pay_claim(self, claim_id, amount_cents=None, method="cash",
                  reference=""):
        d.require_enum(method, "method", d.PAYOUT_METHODS)
        with self.store.transaction():
            claim = self._get("claims", claim_id, "claim")
            if claim["status"] not in ("approved", "paid"):
                raise ConflictError(
                    "only an approved claim can be paid")
            remaining = claim["approved_cents"] \
                - claim["paid_cents"]
            if amount_cents is None:
                amount_cents = remaining
            d.require_cents(amount_cents, "amount_cents", 1)
            if amount_cents > remaining:
                raise ValidationError(
                    f"payment exceeds the approved remainder of "
                    f"{remaining}")
            new_paid = claim["paid_cents"] + amount_cents
            self.store.update("claims", claim_id, {
                "paid_cents": new_paid,
                "status": "paid" if new_paid
                >= claim["approved_cents"] else "approved"})
            self.store.insert("payouts", {
                "kind": "claim", "claim_id": claim_id,
                "gift_card_id": 0, "amount_cents": amount_cents,
                "method": method, "currency": claim["currency"],
                "reference": d.optional_text(reference,
                                             "reference"),
                "created_at": self._stamp()})
            return self.get_claim(claim_id)

    def get_claim(self, claim_id):
        return self._get("claims", claim_id, "claim")

    def list_claims(self, status="", job_id=0):
        rows = self.store.all("claims")
        if status:
            d.require_enum(status, "status", d.CLAIM_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    def list_payouts(self):
        return self.store.all("payouts")

    # -- expenses ----------------------------------------------------------------------------------------
    def add_expense(self, category, description, amount_cents,
                    currency="", spent_on="", notes=""):
        d.require_enum(category, "category", d.EXPENSE_CATEGORIES)
        description = d.require_text(description, "description",
                                     max_len=300)
        d.require_cents(amount_cents, "amount_cents", 1)
        currency = d.validate_currency(
            currency or self._shop_currency())
        if currency != self._shop_currency():
            # Expenses (like shifts) are shop-currency money:
            # the shop currency freezes once expenses exist,
            # so a foreign-currency expense could never be
            # reconciled or converted.
            raise ValidationError(
                "expenses are recorded in the shop currency "
                f"({self._shop_currency()}); currencies are "
                "never converted")
        spent = d.parse_date(spent_on, "spent_on") \
            if spent_on else self.today()
        self._require_not_future(spent, "spent_on")
        with self.store.transaction():
            eid = self.store.insert("expenses", {
                "category": category, "description": description,
                "amount_cents": amount_cents, "currency": currency,
                "spent_on": spent.isoformat(),
                "notes": d.optional_text(notes, "notes"),
                "deleted_at": "", "created_at": self._stamp()})
            return self._get("expenses", eid, "expense")

    def list_expenses(self, category=""):
        rows = [r for r in self.store.all("expenses")
                if not r["deleted_at"]]
        if category:
            d.require_enum(category, "category",
                           d.EXPENSE_CATEGORIES)
            rows = [r for r in rows if r["category"] == category]
        return rows

    def delete_expense(self, expense_id):
        with self.store.transaction():
            expense = self._get("expenses", expense_id, "expense")
            if expense["deleted_at"]:
                raise ConflictError("expense is already deleted")
            self.store.update("expenses", expense_id,
                              {"deleted_at": self._stamp()})
            return self._get("expenses", expense_id, "expense")

    # -- bench assignments / shifts / payroll -------------------------------------------------------------
    def assign_job(self, job_id, staff_id, stage="other", notes="",
                   rework=False):
        d.require_enum(stage, "stage", d.ASSIGNMENT_STAGES)
        d.require_bool(rework, "rework")
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] in d.TERMINAL_JOB_STATUSES:
                raise ConflictError(
                    f"cannot assign a {job['status']} job")
            staff = self._active("staff", staff_id, "staff")
            if not rework and any(
                    a["stage"] == stage and not a["rework"]
                    and a["status"] != "cancelled"
                    for a in self.store.find(
                        "assignments", job_id=job_id)):
                raise ConflictError(
                    "this job already has a paid-piece "
                    f"{stage} assignment; a second one would pay "
                    "the piece twice. Record extra work as "
                    "rework (no piece pay) or cancel the first.")
            aid = self.store.insert("assignments", {
                "job_id": job_id, "staff_id": staff_id,
                "stage": stage, "status": "assigned",
                "piece_rate_bps": staff["piece_rate_bps"],
                "started_at": "", "finished_at": "", "minutes": 0,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp(), "piece_cents": 0,
                "rework": int(rework)})
            return self._get("assignments", aid, "assignment")

    def start_assignment(self, assignment_id, at=""):
        with self.store.transaction():
            assignment = self._get("assignments", assignment_id,
                                   "assignment")
            if assignment["status"] != "assigned":
                raise ConflictError(
                    "only an assigned bench task can start")
            job = self._get("jobs", assignment["job_id"], "job")
            if job["status"] in ("cancelled", "disposed"):
                raise ConflictError(
                    f"cannot work on a {job['status']} job")
            started = d.parse_timestamp(at, tz=self.shop_tz()) \
                if at else self.now()
            if started.astimezone(self.shop_tz()).date() \
                    > self.today():
                raise ValidationError(
                    "assignment start cannot be in the future")
            self.store.update("assignments", assignment_id, {
                "status": "in_progress",
                "started_at": started.isoformat()})
            return self._get("assignments", assignment_id,
                             "assignment")

    def finish_assignment(self, assignment_id, at=""):
        with self.store.transaction():
            assignment = self._get("assignments", assignment_id,
                                   "assignment")
            if assignment["status"] != "in_progress":
                raise ConflictError(
                    "only an in-progress bench task can finish")
            finished = d.parse_timestamp(at, tz=self.shop_tz()) \
                if at else self.now()
            if finished.astimezone(self.shop_tz()).date() \
                    > self.today():
                raise ValidationError(
                    "assignment finish cannot be in the future")
            started = d.parse_timestamp(assignment["started_at"])
            minutes = int((finished - started).total_seconds()
                          // 60)
            if minutes < 0:
                raise ValidationError(
                    "finish time is before the start time")
            job = self._get("jobs", assignment["job_id"], "job")
            if job["status"] in ("cancelled", "disposed"):
                raise ConflictError(
                    f"a {job['status']} job pays no piece rate")
            # Piece pay snapshots the job total at finish time, so
            # later total changes never rewrite payroll history.
            piece = d.bps_of(job["total_cents"],
                             assignment["piece_rate_bps"]) \
                if not assignment["rework"] else 0
            self.store.update("assignments", assignment_id, {
                "status": "done",
                "finished_at": finished.isoformat(),
                "minutes": minutes, "piece_cents": piece})
            return self._get("assignments", assignment_id,
                             "assignment")

    def cancel_assignment(self, assignment_id):
        with self.store.transaction():
            assignment = self._get("assignments", assignment_id,
                                   "assignment")
            if assignment["status"] in ("done", "cancelled"):
                raise ConflictError(
                    f"assignment is already {assignment['status']}")
            self.store.update("assignments", assignment_id,
                              {"status": "cancelled"})
            return self._get("assignments", assignment_id,
                             "assignment")

    def list_assignments(self, job_id=0, staff_id=0, status=""):
        rows = self.store.all("assignments")
        if status:
            d.require_enum(status, "status",
                           d.ASSIGNMENT_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        if staff_id:
            rows = [r for r in rows if r["staff_id"] == staff_id]
        return rows

    def bench_board(self):
        board = {}
        for assignment in self.list_assignments():
            if assignment["status"] in ("assigned", "in_progress"):
                board.setdefault(assignment["staff_id"],
                                 []).append(assignment)
        return board

    def add_shift(self, staff_id, starts_at, ends_at, notes=""):
        tz = self.shop_tz()
        starts = d.parse_timestamp(starts_at, "starts_at", tz=tz)
        ends = d.parse_timestamp(ends_at, "ends_at", tz=tz)
        if ends <= starts:
            raise ValidationError("a shift must end after it starts")
        if starts.astimezone(tz).date() > self.today() or \
                ends.astimezone(tz).date() > self.today():
            raise ValidationError(
                "a shift cannot be recorded in the future")
        minutes = int((ends - starts).total_seconds() // 60)
        if minutes > 24 * 60:
            raise ValidationError("a shift cannot exceed 24 hours")
        with self.store.transaction():
            staff = self._active("staff", staff_id, "staff")
            for shift in self.store.find("shifts",
                                         staff_id=staff_id):
                if shift["deleted_at"]:
                    continue
                other_start = d.parse_timestamp(shift["starts_at"])
                other_end = d.parse_timestamp(shift["ends_at"])
                if starts < other_end and other_start < ends:
                    raise ConflictError(
                        "shift overlaps an existing shift for this "
                        "staff member")
            sid = self.store.insert("shifts", {
                "staff_id": staff_id,
                "starts_at": starts.isoformat(),
                "ends_at": ends.isoformat(), "minutes": minutes,
                "hourly_rate_cents": staff["hourly_rate_cents"],
                "currency": self._shop_currency(),
                "notes": d.optional_text(notes, "notes"),
                "deleted_at": "", "created_at": self._stamp()})
            return self._get("shifts", sid, "shift")

    def list_shifts(self, staff_id=0):
        rows = [r for r in self.store.all("shifts")
                if not r["deleted_at"]]
        if staff_id:
            rows = [r for r in rows if r["staff_id"] == staff_id]
        return rows

    def delete_shift(self, shift_id):
        with self.store.transaction():
            shift = self._get("shifts", shift_id, "shift")
            if shift["deleted_at"]:
                raise ConflictError("shift is already deleted")
            self.store.update("shifts", shift_id,
                              {"deleted_at": self._stamp()})
            return self._get("shifts", shift_id, "shift")

    def payroll(self, staff_id, date_from="", date_to=""):
        """Hourly + piece + commission, grouped by currency.

        Rates were snapshotted when each shift/assignment/payment
        was recorded, so this never rewrites history.
        """
        staff = self.get_staff(staff_id)
        start = d.parse_date(date_from) if date_from else None
        end = d.parse_date(date_to) if date_to else None

        def in_range(day):
            return (start is None or day >= start) and \
                (end is None or day <= end)

        by_currency = {}

        def bucket(currency):
            return by_currency.setdefault(currency, {
                "shift_minutes": 0, "hourly_cents": 0,
                "piece_cents": 0, "commission_cents": 0,
                "total_cents": 0})

        for shift in self.list_shifts(staff_id):
            if d.parse_timestamp(shift["ends_at"]).astimezone(
                    self.shop_tz()).date() > self.today():
                continue
            day = d.parse_timestamp(
                shift["starts_at"]).astimezone(
                    self.shop_tz()).date()
            if not in_range(day):
                continue
            entry = bucket(shift["currency"])
            entry["shift_minutes"] += shift["minutes"]
            entry["hourly_cents"] += d.ceil_div(
                shift["minutes"] * shift["hourly_rate_cents"], 60)
        for assignment in self.list_assignments(staff_id=staff_id,
                                                status="done"):
            job = self.store.get("jobs", assignment["job_id"])
            if not job or not assignment["finished_at"]:
                continue
            if job["status"] in ("cancelled", "disposed"):
                continue
            if d.parse_timestamp(
                    assignment["finished_at"]).astimezone(
                        self.shop_tz()).date() > self.today():
                continue
            day = d.parse_timestamp(
                assignment["finished_at"]).astimezone(
                    self.shop_tz()).date()
            if not in_range(day):
                continue
            bucket(job["currency"])["piece_cents"] += \
                assignment["piece_cents"]
        for payment in self.list_payments(staff_id=staff_id):
            if payment["method"] in ("gift_card", "account"):
                continue
            day = d.parse_timestamp(
                payment["created_at"]).astimezone(
                    self.shop_tz()).date()
            if not in_range(day):
                continue
            # Commission is earned on money kept: refunds
            # against the payment claw it back cent for cent.
            refunded = sum(
                r["amount_cents"] for r in self.store.find(
                    "refunds", payment_id=payment["id"]))
            bucket(payment["currency"])["commission_cents"] += \
                d.bps_of(payment["amount_cents"] - refunded,
                         payment["commission_bps"])
        for entry in by_currency.values():
            entry["total_cents"] = entry["hourly_cents"] \
                + entry["piece_cents"] + entry["commission_cents"]
        return {"staff": staff, "by_currency": by_currency}

    # -- demo seed -------------------------------------------------------------------------------------------
    def seed_demo(self, data):
        """Load fictional demo data; refuses a non-empty database."""
        if not isinstance(data, dict):
            raise ValidationError("demo data must be an object")
        d.check_no_unknown(
            data, {"settings", "customers", "staff", "services",
                   "inventory", "artworks", "jobs", "gift_cards",
                   "expenses"}, "demo data fields")
        with self.store.transaction():
            from .store import TABLES
            if any(self.store.count(table) for table in TABLES
                   if table != "settings"):
                raise ConflictError(
                    "demo seed needs an empty database")
            if data.get("settings"):
                self.update_settings(**data["settings"])
            customers = [self.add_customer(**row)
                         for row in data.get("customers", [])]
            staff = [self.add_staff(**row)
                     for row in data.get("staff", [])]
            for row in data.get("services", []):
                self.add_service(**row)
            items = {}
            for row in data.get("inventory", []):
                item = self.add_inventory_item(**row)
                items[item["sku"]] = item
            artworks = []
            for row in data.get("artworks", []):
                row = dict(row)
                index = row.pop("customer_index", None)
                if index is not None:
                    row["customer_id"] = customers[index]["id"]
                artworks.append(self.add_artwork(**row))
            jobs = []
            for row in data.get("jobs", []):
                row = dict(row)
                customer = customers[row.pop("customer_index")]
                artwork = artworks[row.pop("artwork_index")]
                for field in ("moulding_sku", "mat_sku",
                              "glass_sku", "backing_sku"):
                    sku = row.pop(field, None)
                    if sku:
                        row[field.replace("_sku", "_item_id")] = \
                            items[sku]["id"]
                if row.get("assigned_staff_index") is not None:
                    row["assigned_staff_id"] = staff[
                        row.pop("assigned_staff_index")]["id"]
                else:
                    row.pop("assigned_staff_index", None)
                jobs.append(self.create_job(
                    customer["id"], artwork["id"], **row))
            for row in data.get("gift_cards", []):
                self.issue_gift_card(**row)
            for row in data.get("expenses", []):
                self.add_expense(**row)
            return {"customers": len(customers),
                    "staff": len(staff),
                    "artworks": len(artworks),
                    "jobs": len(jobs),
                    "inventory": len(items)}


def _exact_shares(weights, total):
    """Split total across weights proportionally, exact to the cent
    (largest remainder)."""
    weight_sum = sum(weights)
    if weight_sum <= 0 or total == 0:
        return [0] * len(weights)
    shares = [total * w // weight_sum for w in weights]
    remainder = total - sum(shares)
    order = sorted(range(len(weights)),
                   key=lambda i: (-(total * weights[i]
                                    % weight_sum), i))
    for index in order[:remainder]:
        shares[index] += 1
    return shares


def _validate_setting(key, value):
    if key in d.STRING_SETTINGS:
        if key == "currency":
            return d.validate_currency(value)
        if key == "timezone":
            return d.validate_timezone(value)
        return d.require_text(value, key, max_len=120)
    if key in d.SETTING_INT_BOUNDS:
        if isinstance(value, str) and value.strip().lstrip(
                "-").isdigit():
            value = int(value)
        low, high = d.SETTING_INT_BOUNDS[key]
        return str(d.require_int(value, key, low, high))
    raise ValidationError(f"unknown setting {key!r}")
