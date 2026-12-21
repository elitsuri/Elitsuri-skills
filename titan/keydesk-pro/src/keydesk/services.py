"""Business logic for KeyDesk Pro.

Every mutation runs in one BEGIN IMMEDIATE transaction on the shared
Store, so concurrent payments are serialized and a rejected
operation rolls back completely. Money is integer cents; currencies
are never mixed or converted — every job, sale, card and invoice
carries its own currency and reports group by it.

Locksmith rules enforced here (not just in the CLI): ID verification
before entry on a callout, authorization notes for code-cut/decoded
keys and destructive safe opening, restricted blanks only against a
master-key system or recorded authorization, VIN required for
automotive programming, restricted code values revealed only to
master locksmiths / managers with an access log, and key-registry
tags that are never reused.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import domain as d
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


class KeyService:
    def __init__(self, db_path="keydesk.db", clock=None):
        self.store = Store(db_path)
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def close(self):
        self.store.close()

    # -- time / settings ------------------------------------------------
    def now(self):
        moment = self._clock()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc)

    def today(self):
        return self.now().date()

    def _stamp(self):
        return d.iso_z(self.now())

    def shop_tz(self):
        try:
            return ZoneInfo(self.store.setting("timezone", "UTC"))
        except (ZoneInfoNotFoundError, ValueError):
            return timezone.utc

    def settings(self):
        rows = {r["key"]: r["value"] for r in self.store.all("settings")}
        rows.pop("app", None)
        return rows

    def _setting_int(self, key):
        try:
            return int(self.store.setting(
                key, d.DEFAULT_SETTINGS.get(key, "0")))
        except ValueError:
            return int(d.DEFAULT_SETTINGS.get(key, "0"))

    def update_settings(self, **values):
        allowed = set(d.DEFAULT_SETTINGS)
        with self.store.transaction():
            normalized = {}
            for key, value in values.items():
                if key not in allowed:
                    raise ValidationError(f"unknown setting {key}")
                normalized[key] = _validate_setting(key, value)
            # A shop-currency change must never redenominate money
            # already recorded (account balances, payroll, gift
            # cards...). It is only free before any money exists.
            if "currency" in normalized and normalized["currency"] \
                    != self.store.setting("currency", "USD"):
                money_tables = ("jobs", "payments", "refunds",
                                "payouts", "invoices",
                                "retail_sales", "gift_cards",
                                "claims", "expenses")
                if any(self.store.count(t) for t in money_tables) \
                        or any(c["account_balance_cents"]
                               for c in self.store.all(
                                   "customers")):
                    raise ConflictError(
                        "shop currency cannot change once money "
                        "has been recorded; existing balances "
                        "would be redenominated")
            # Storage policy changes price only future days: first
            # assess everything due under the old policy and stamp
            # ready jobs assessed through today, so a rate rise or
            # a shorter free window never reprices days already
            # lived through.
            storage_keys = {"storage_fee_cents_per_day",
                            "free_storage_days"}
            if storage_keys & set(normalized) and any(
                    normalized[k] != self.store.setting(k)
                    for k in storage_keys & set(normalized)):
                for job in self.store.all("jobs"):
                    if job["status"] in ("ready", "unclaimed") \
                            and job["kind"] in d.PICKUP_JOB_KINDS \
                            and job["ready_on"]:
                        self.accrue_storage(job["id"])
                        fresh = self.get_job(job["id"])
                        if fresh["storage_assessed_through"] < \
                                self.today().isoformat():
                            self.store.update("jobs", job["id"], {
                                "storage_assessed_through":
                                    self.today().isoformat()})
            for key, value in normalized.items():
                self.store.set_setting(key, value)
        return self.settings()

    # -- generic helpers --------------------------------------------------
    def _get(self, table, row_id, label):
        row_id = d.require_int(row_id, f"{label}_id", 1)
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
        """Exactly-once by key, scoped to the full operation.

        The same key with the same operation+fingerprint returns the
        original result id; the same key reused for anything else is
        a conflict, never a silent second charge.
        """
        if not key:
            return create(), False
        key = d.require_text(key, "idempotency_key", 200)
        digest = hashlib.sha256(json.dumps(
            [operation, fingerprint], sort_keys=True,
            default=str).encode()).hexdigest()
        existing = self.store.find_one("idempotency_keys", key=key)
        if existing:
            if existing["operation"] != operation or \
                    existing["fingerprint"] != digest:
                raise ConflictError(
                    "idempotency key already used for a different "
                    "operation")
            return existing["result_id"], True
        result_id = create()
        self.store.insert("idempotency_keys", {
            "key": key, "operation": operation, "fingerprint": digest,
            "result_id": result_id, "created_at": self._stamp()})
        return result_id, False

    # -- customers --------------------------------------------------------
    def add_customer(self, name, phone="", email="", address="",
                     source="walk_in", credit_limit_cents=0,
                     notes=""):
        name = d.require_text(name, "name", 200)
        phone = d.validate_phone(phone)
        email = d.validate_email(email)
        if not phone and not email:
            raise ValidationError(
                "customer needs a phone number or an email address")
        source = d.require_enum(source, "source", d.CUSTOMER_SOURCES)
        credit = d.require_money(credit_limit_cents,
                                 "credit_limit_cents")
        with self.store.transaction():
            self._check_contact_unique(phone, email)
            cid = self.store.insert("customers", {
                "name": name, "phone": phone, "email": email,
                "address": d.optional_text(address, "address"),
                "source": source, "credit_limit_cents": credit,
                "account_balance_cents": 0,
                "notes": d.optional_text(notes, "notes"), "active": 1,
                "created_at": self._stamp()})
            return self._get("customers", cid, "customer")

    def _check_contact_unique(self, phone, email, exclude_id=0):
        for other in self.store.find("customers", active=1):
            if other["id"] == exclude_id:
                continue
            if phone and d.normalize_phone(other["phone"]) == \
                    d.normalize_phone(phone):
                raise ConflictError(
                    "phone number already belongs to another customer")
            if email and other["email"].lower() == email.lower():
                raise ConflictError(
                    "email already belongs to another customer")

    def update_customer(self, customer_id, **fields):
        allowed = {"name", "phone", "email", "address", "source",
                   "credit_limit_cents", "notes"}
        with self.store.transaction():
            customer = self._get("customers", customer_id, "customer")
            updates = {}
            for key, value in fields.items():
                if key not in allowed:
                    raise ValidationError(f"cannot update {key}")
                if key == "name":
                    value = d.require_text(value, "name", 200)
                elif key == "phone":
                    value = d.validate_phone(value)
                elif key == "email":
                    value = d.validate_email(value)
                elif key == "source":
                    value = d.require_enum(value, "source",
                                           d.CUSTOMER_SOURCES)
                elif key == "credit_limit_cents":
                    value = d.require_money(value, key)
                    if value < customer["account_balance_cents"]:
                        raise ConflictError(
                            "credit limit cannot drop below the "
                            "current account balance")
                else:
                    value = d.optional_text(value, key)
                updates[key] = value
            phone = updates.get("phone", customer["phone"])
            email = updates.get("email", customer["email"])
            if not phone and not email:
                raise ValidationError(
                    "customer needs a phone number or an email")
            self._check_contact_unique(phone, email, customer_id)
            self.store.update("customers", customer_id, updates)
            return self._get("customers", customer_id, "customer")

    def deactivate_customer(self, customer_id):
        with self.store.transaction():
            customer = self._get("customers", customer_id, "customer")
            if customer["account_balance_cents"] > 0:
                raise ConflictError(
                    "customer still owes money on account")
            open_jobs = [j for j in self.store.find(
                "jobs", customer_id=customer_id)
                if j["status"] in d.ACTIVE_JOB_STATUSES]
            if open_jobs:
                raise ConflictError(
                    "customer has open jobs; finish them first")
            self.store.update("customers", customer_id, {"active": 0})
            return self._get("customers", customer_id, "customer")

    def get_customer(self, customer_id):
        return self._get("customers", customer_id, "customer")

    def list_customers(self, active_only=True, search=""):
        rows = self.store.all("customers")
        if active_only:
            rows = [r for r in rows if r["active"]]
        if search:
            needle = search.lower()
            rows = [r for r in rows if needle in r["name"].lower()
                    or needle in r["phone"].lower()
                    or needle in r["email"].lower()]
        return rows

    def customer_statement(self, customer_id):
        customer = self.get_customer(customer_id)
        jobs = [self.job_detail(j["id"]) for j in self.store.find(
            "jobs", customer_id=customer_id)]
        payments = self.store.find("payments",
                                   customer_id=customer_id)
        return {"customer": customer, "jobs": jobs,
                "payments": payments,
                "account_balance_cents":
                    customer["account_balance_cents"],
                "open_balance_by_currency": _group_sum(
                    [j for j in jobs
                     if j["status"] in d.ACTIVE_JOB_STATUSES],
                    "currency", "balance_cents")}

    def settle_account(self, customer_id, amount_cents, method="cash",
                       staff_id=0, idempotency_key="",
                       reference=""):
        amount = d.require_money(amount_cents, "amount_cents",
                                 allow_zero=False)
        method = d.require_enum(method, "method",
                                ("cash", "card", "bank_transfer",
                                 "other"))
        reference = d.optional_text(reference, "reference")
        with self.store.transaction():
            customer = self._get("customers", customer_id, "customer")
            if staff_id:
                self._active("staff", staff_id, "staff")

            def create():
                fresh = self._get("customers", customer_id,
                                  "customer")
                if amount > fresh["account_balance_cents"]:
                    raise ConflictError(
                        "settlement exceeds the account balance")
                # The settlement is denominated in the currency of
                # the oldest unsettled account charge (FIFO), not
                # whatever the shop currency happens to be now.
                buckets = self._account_buckets(customer_id)
                currency = next(
                    (cur for cur, owed in buckets.items() if owed),
                    self.store.setting("currency", "USD"))
                if amount > buckets.get(currency, 0):
                    raise ConflictError(
                        "settlement exceeds the "
                        f"{currency} account balance "
                        f"({buckets.get(currency, 0)} cents); "
                        "settle each currency separately")
                self.store.update("customers", customer_id, {
                    "account_balance_cents":
                        fresh["account_balance_cents"] - amount})
                return self.store.insert("payments", {
                    "kind": "account_settlement", "job_id": 0,
                    "retail_sale_id": 0, "customer_id": customer_id,
                    "gift_card_id": 0, "amount_cents": amount,
                    "method": method, "currency": currency,
                    "staff_id": staff_id or 0,
                    "reference": reference,
                    "idempotency_key": idempotency_key or "",
                    "commission_bps": self._commission_snapshot(
                        staff_id),
                    "created_at": self._stamp()})

            # Idempotency lookup happens inside _idempotent before
            # create() runs, so a retried settlement returns the
            # original payment instead of failing the balance
            # pre-check.
            pid, _ = self._idempotent(
                idempotency_key, "account_settlement",
                [customer_id, amount, method, staff_id or 0,
                 reference], create)
            return self._get("payments", pid, "payment")

    # -- on-account FIFO allocation ----------------------------------
    def _account_charges(self, customer_id):
        """Account charges with settled/refunded allocation.

        Settlements and account-method refunds are allocated to the
        customer's account charges oldest-first (FIFO). Each charge
        dict gains ``settled_cents`` (paid off by a settlement),
        ``account_refunded_cents`` and ``unsettled_cents``.
        """
        charges = [dict(p) for p in self.store.find(
            "payments", customer_id=customer_id)
            if p["method"] == "account"
            and p["kind"] in ("deposit", "payment", "retail")]
        settlements = sum(
            p["amount_cents"] for p in self.store.find(
                "payments", customer_id=customer_id)
            if p["kind"] == "account_settlement")
        account_refunds = {}
        for refund in self.store.all("refunds"):
            if refund["method"] == "account":
                account_refunds[refund["payment_id"]] = \
                    account_refunds.get(refund["payment_id"], 0) \
                    + refund["amount_cents"]
        remaining = settlements
        for charge in charges:
            refunded = account_refunds.get(charge["id"], 0)
            charge["account_refunded_cents"] = refunded
            capacity = charge["amount_cents"] - refunded
            settled = max(min(capacity, remaining), 0)
            charge["settled_cents"] = settled
            remaining -= settled
            charge["unsettled_cents"] = capacity - settled
        return charges

    def _account_buckets(self, customer_id):
        """Unsettled account balance grouped by charge currency."""
        buckets = {}
        for charge in self._account_charges(customer_id):
            if charge["unsettled_cents"]:
                buckets[charge["currency"]] = buckets.get(
                    charge["currency"], 0) \
                    + charge["unsettled_cents"]
        return buckets

    def _commission_snapshot(self, staff_id):
        if not staff_id:
            return 0
        member = self.store.get("staff", staff_id)
        return member["commission_bps"] if member else 0

    # -- staff --------------------------------------------------------------
    def add_staff(self, name, role="locksmith", email="", phone="",
                  hourly_rate_cents=0, piece_rate_bps=0,
                  commission_bps=0, licence_number="",
                  licence_expires_on="", insurance_expires_on="",
                  notes=""):
        name = d.require_text(name, "name", 200)
        role = d.require_enum(role, "role", d.STAFF_ROLES)
        licence_expires_on = _optional_date(licence_expires_on,
                                            "licence_expires_on")
        insurance_expires_on = _optional_date(
            insurance_expires_on, "insurance_expires_on")
        with self.store.transaction():
            sid = self.store.insert("staff", {
                "name": name, "role": role,
                "email": d.validate_email(email),
                "phone": d.validate_phone(phone),
                "hourly_rate_cents": d.require_money(
                    hourly_rate_cents, "hourly_rate_cents"),
                "piece_rate_bps": d.require_bps(piece_rate_bps,
                                                "piece_rate_bps"),
                "commission_bps": d.require_bps(commission_bps,
                                                "commission_bps"),
                "licence_number": d.optional_text(licence_number,
                                                  "licence_number",
                                                  100),
                "licence_expires_on": licence_expires_on,
                "insurance_expires_on": insurance_expires_on,
                "notes": d.optional_text(notes, "notes"), "active": 1,
                "created_at": self._stamp()})
            return self._get("staff", sid, "staff")

    def update_staff(self, staff_id, **fields):
        allowed = {"name", "role", "email", "phone",
                   "hourly_rate_cents", "piece_rate_bps",
                   "commission_bps", "licence_number",
                   "licence_expires_on", "insurance_expires_on",
                   "notes"}
        with self.store.transaction():
            self._get("staff", staff_id, "staff")
            updates = {}
            for key, value in fields.items():
                if key not in allowed:
                    raise ValidationError(f"cannot update {key}")
                if key == "name":
                    value = d.require_text(value, "name", 200)
                elif key == "role":
                    value = d.require_enum(value, "role",
                                           d.STAFF_ROLES)
                elif key == "email":
                    value = d.validate_email(value)
                elif key == "phone":
                    value = d.validate_phone(value)
                elif key == "hourly_rate_cents":
                    value = d.require_money(value, key)
                elif key in ("piece_rate_bps", "commission_bps"):
                    value = d.require_bps(value, key)
                elif key in ("licence_expires_on",
                             "insurance_expires_on"):
                    value = _optional_date(value, key)
                else:
                    value = d.optional_text(value, key)
                updates[key] = value
            self.store.update("staff", staff_id, updates)
            return self._get("staff", staff_id, "staff")

    def deactivate_staff(self, staff_id):
        with self.store.transaction():
            self._get("staff", staff_id, "staff")
            open_assignments = [a for a in self.store.find(
                "assignments", staff_id=staff_id)
                if a["status"] in ("assigned", "in_progress")]
            if open_assignments:
                raise ConflictError(
                    "staff member has open assignments")
            self.store.update("staff", staff_id, {"active": 0})
            return self._get("staff", staff_id, "staff")

    def get_staff(self, staff_id):
        return self._get("staff", staff_id, "staff")

    def list_staff(self, active_only=True):
        rows = self.store.all("staff")
        return [r for r in rows if r["active"]] if active_only else rows

    def staff_expiry_warnings(self, as_of=None):
        """Licence/insurance expired or expiring within the window."""
        day = d.parse_date(as_of) if as_of else self.today()
        warn_days = self._setting_int("licence_warn_days")
        warnings = []
        for member in self.list_staff():
            for field, label in (("licence_expires_on", "licence"),
                                 ("insurance_expires_on",
                                  "insurance")):
                if not member[field]:
                    warnings.append({
                        "staff_id": member["id"],
                        "name": member["name"], "kind": label,
                        "expires_on": "", "state": "missing"})
                    continue
                expires = d.parse_date(member[field])
                if expires < day:
                    state = "expired"
                elif (expires - day).days <= warn_days:
                    state = "expiring"
                else:
                    continue
                warnings.append({
                    "staff_id": member["id"], "name": member["name"],
                    "kind": label, "expires_on": member[field],
                    "state": state,
                    "days_left": (expires - day).days})
        return warnings

    # -- service catalog ----------------------------------------------------
    def add_service(self, code, name, category="other", unit="item",
                    price_cents=0, turnaround_days=1, notes=""):
        code = d.validate_code(code, "code").upper()
        name = d.require_text(name, "name", 200)
        category = d.require_enum(category, "category",
                                  d.SERVICE_CATEGORIES)
        unit = d.require_enum(unit, "unit", d.PRICE_UNITS)
        price = d.require_money(price_cents, "price_cents")
        turnaround = d.require_int(turnaround_days,
                                   "turnaround_days", 0, 365)
        with self.store.transaction():
            if self.store.find_one("service_catalog", code=code):
                raise ConflictError(f"service code {code} exists")
            if self.store.is_retired("service_code", code):
                raise ConflictError(
                    f"service code {code} was retired and cannot be "
                    "reused")
            sid = self.store.insert("service_catalog", {
                "code": code, "name": name, "category": category,
                "unit": unit, "price_cents": price,
                "turnaround_days": turnaround,
                "notes": d.optional_text(notes, "notes"), "active": 1,
                "created_at": self._stamp()})
            return self._get("service_catalog", sid, "service")

    def update_service(self, service_id, **fields):
        allowed = {"name", "category", "unit", "price_cents",
                   "turnaround_days", "notes"}
        with self.store.transaction():
            self._get("service_catalog", service_id, "service")
            updates = {}
            for key, value in fields.items():
                if key not in allowed:
                    raise ValidationError(f"cannot update {key}")
                if key == "name":
                    value = d.require_text(value, "name", 200)
                elif key == "category":
                    value = d.require_enum(value, "category",
                                           d.SERVICE_CATEGORIES)
                elif key == "unit":
                    value = d.require_enum(value, "unit",
                                           d.PRICE_UNITS)
                elif key == "price_cents":
                    value = d.require_money(value, key)
                elif key == "turnaround_days":
                    value = d.require_int(value, key, 0, 365)
                else:
                    value = d.optional_text(value, key)
                updates[key] = value
            self.store.update("service_catalog", service_id, updates)
            return self._get("service_catalog", service_id, "service")

    def deactivate_service(self, service_id):
        with self.store.transaction():
            service = self._get("service_catalog", service_id,
                                "service")
            self.store.update("service_catalog", service_id,
                              {"active": 0})
            self.store.retire_identifier("service_code",
                                         service["code"])
            return self._get("service_catalog", service_id, "service")

    def get_service(self, service_id):
        return self._get("service_catalog", service_id, "service")

    def get_service_by_code(self, code):
        service = self.store.find_one(
            "service_catalog", code=str(code).upper())
        if service is None:
            raise NotFoundError(f"service code {code} not found")
        return service

    def list_services(self, active_only=True):
        rows = self.store.all("service_catalog")
        return [r for r in rows if r["active"]] if active_only else rows

    # -- inventory ------------------------------------------------------------
    def add_inventory_item(self, sku, name, category="other",
                           unit="piece", quantity=0, reorder_level=0,
                           cost_cents=0, retail_price_cents=0,
                           supplier="", keyway_profile="",
                           restricted=False, notes=""):
        sku = d.validate_code(sku, "sku").upper()
        name = d.require_text(name, "name", 200)
        category = d.require_enum(category, "category",
                                  d.INVENTORY_CATEGORIES)
        unit = d.require_enum(unit, "unit", d.INVENTORY_UNITS)
        quantity = d.require_int(quantity, "quantity", 0, 10 ** 9)
        if keyway_profile:
            keyway_profile = d.require_enum(keyway_profile,
                                            "keyway_profile",
                                            d.KEYWAY_PROFILES)
        if category == "key_blank" and not keyway_profile:
            raise ValidationError(
                "key blanks need a keyway profile")
        restricted = d.require_bool(restricted, "restricted")
        with self.store.transaction():
            if self.store.find_one("inventory_items", sku=sku):
                raise ConflictError(f"SKU {sku} exists")
            if self.store.is_retired("sku", sku):
                raise ConflictError(
                    f"SKU {sku} was retired and cannot be reused")
            iid = self.store.insert("inventory_items", {
                "sku": sku, "name": name, "category": category,
                "unit": unit, "keyway_profile": keyway_profile,
                "restricted": 1 if restricted else 0,
                "quantity": quantity,
                "reorder_level": d.require_int(reorder_level,
                                               "reorder_level", 0),
                "cost_cents": d.require_money(cost_cents,
                                              "cost_cents"),
                "retail_price_cents": d.require_money(
                    retail_price_cents, "retail_price_cents"),
                "supplier": d.optional_text(supplier, "supplier"),
                "notes": d.optional_text(notes, "notes"), "active": 1,
                "created_at": self._stamp()})
            if quantity:
                self.store.insert("stock_moves", {
                    "item_id": iid, "delta": quantity,
                    "balance_after": quantity, "reason": "receive",
                    "job_id": 0, "retail_sale_id": 0,
                    "notes": "opening stock",
                    "created_at": self._stamp()})
            return self._get("inventory_items", iid, "inventory item")

    def update_inventory_item(self, item_id, **fields):
        allowed = {"name", "category", "unit", "reorder_level",
                   "cost_cents", "retail_price_cents", "supplier",
                   "keyway_profile", "notes"}
        with self.store.transaction():
            self._get("inventory_items", item_id, "inventory item")
            updates = {}
            for key, value in fields.items():
                if key not in allowed:
                    raise ValidationError(f"cannot update {key}")
                if key == "name":
                    value = d.require_text(value, "name", 200)
                elif key == "category":
                    value = d.require_enum(value, "category",
                                           d.INVENTORY_CATEGORIES)
                elif key == "unit":
                    value = d.require_enum(value, "unit",
                                           d.INVENTORY_UNITS)
                elif key == "keyway_profile":
                    value = d.require_enum(value, key,
                                           d.KEYWAY_PROFILES) \
                        if value else ""
                elif key == "reorder_level":
                    value = d.require_int(value, key, 0)
                elif key in ("cost_cents", "retail_price_cents"):
                    value = d.require_money(value, key)
                else:
                    value = d.optional_text(value, key)
                updates[key] = value
            self.store.update("inventory_items", item_id, updates)
            return self._get("inventory_items", item_id,
                             "inventory item")

    def deactivate_inventory_item(self, item_id):
        with self.store.transaction():
            item = self._get("inventory_items", item_id,
                             "inventory item")
            if item["quantity"] > 0:
                raise ConflictError(
                    "item still has stock; adjust it to zero first")
            self.store.update("inventory_items", item_id,
                              {"active": 0})
            self.store.retire_identifier("sku", item["sku"])
            return self._get("inventory_items", item_id,
                             "inventory item")

    def get_inventory_item(self, item_id):
        return self._get("inventory_items", item_id, "inventory item")

    def get_inventory_by_sku(self, sku):
        item = self.store.find_one("inventory_items",
                                   sku=str(sku).upper())
        if item is None:
            raise NotFoundError(f"SKU {sku} not found")
        return item

    def list_inventory(self, active_only=True, low_only=False,
                       category=""):
        rows = self.store.all("inventory_items")
        if active_only:
            rows = [r for r in rows if r["active"]]
        if category:
            rows = [r for r in rows if r["category"] == category]
        if low_only:
            rows = [r for r in rows
                    if r["quantity"] <= r["reorder_level"]]
        return rows

    def adjust_stock(self, item_id, delta, reason="adjust", job_id=0,
                     retail_sale_id=0, notes="",
                     authorization_note=""):
        delta = d.require_int(delta, "delta", -10 ** 9, 10 ** 9)
        if delta == 0:
            raise ValidationError("delta must not be zero")
        reason = d.require_enum(reason, "reason", d.STOCK_REASONS)
        with self.store.transaction():
            item = self._active("inventory_items", item_id,
                                "inventory item")
            job = None
            if job_id:
                job = self._get("jobs", job_id, "job")
                if reason == "consume" and job["status"] not in \
                        d.WORK_JOB_STATUSES + ("ready",):
                    raise ConflictError(
                        "stock can only be consumed on a job being "
                        "worked")
            if item["restricted"] and delta < 0:
                # Restricted blanks leave the shelf only against a
                # master-key system job or recorded authorization,
                # whatever the move reason: adjust / damage /
                # count / job_return are not a side door. Retail
                # sale is additionally blocked at the sale layer.
                authorized = bool(
                    d.optional_text(authorization_note,
                                    "authorization_note")) or (
                    job is not None and job["master_system_id"])
                if not authorized:
                    raise ConflictError(
                        "restricted blank needs a master-key system "
                        "job or an authorization note")
            new_quantity = item["quantity"] + delta
            if new_quantity < 0:
                raise ConflictError(
                    "stock can never go negative "
                    f"({item['quantity']} on hand)")
            self.store.update("inventory_items", item_id,
                              {"quantity": new_quantity})
            move_id = self.store.insert("stock_moves", {
                "item_id": item_id, "delta": delta,
                "balance_after": new_quantity, "reason": reason,
                "job_id": job_id or 0,
                "retail_sale_id": retail_sale_id or 0,
                "notes": d.optional_text(
                    notes or authorization_note, "notes"),
                "created_at": self._stamp()})
            return self._get("stock_moves", move_id, "stock move")

    def receive_stock(self, item_id, quantity, notes=""):
        quantity = d.require_int(quantity, "quantity", 1, 10 ** 9)
        return self.adjust_stock(item_id, quantity, "receive",
                                 notes=notes)

    def consume_stock(self, item_id, quantity, job_id,
                      authorization_note="", notes=""):
        quantity = d.require_int(quantity, "quantity", 1, 10 ** 9)
        return self.adjust_stock(
            item_id, -quantity, "consume", job_id=job_id,
            notes=notes, authorization_note=authorization_note)

    def list_stock_moves(self, item_id=0, job_id=0):
        rows = self.store.all("stock_moves")
        if item_id:
            rows = [r for r in rows if r["item_id"] == item_id]
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    def low_stock(self):
        return self.list_inventory(low_only=True)

    # -- master-key systems and key registry --------------------------------
    def add_master_system(self, code, name, customer_id=0,
                          site_address="", levels=3,
                          restricted_blanks=False, notes=""):
        code = d.validate_code(code, "code").upper()
        name = d.require_text(name, "name", 200)
        levels = d.require_int(levels, "levels", 1,
                               len(d.MASTER_LEVELS))
        restricted_blanks = d.require_bool(restricted_blanks,
                                           "restricted_blanks")
        with self.store.transaction():
            if customer_id:
                self._active("customers", customer_id, "customer")
            if self.store.find_one("master_systems", code=code):
                raise ConflictError(f"master system {code} exists")
            if self.store.is_retired("master_system_code", code):
                raise ConflictError(
                    f"master system code {code} was retired")
            sid = self.store.insert("master_systems", {
                "code": code, "name": name,
                "customer_id": customer_id or 0,
                "site_address": d.optional_text(site_address,
                                                "site_address"),
                "levels": levels,
                "restricted_blanks": 1 if restricted_blanks else 0,
                "notes": d.optional_text(notes, "notes"), "active": 1,
                "created_at": self._stamp()})
            return self._get("master_systems", sid, "master system")

    def update_master_system(self, system_id, **fields):
        allowed = {"name", "site_address", "levels", "notes"}
        with self.store.transaction():
            system = self._get("master_systems", system_id,
                               "master system")
            updates = {}
            for key, value in fields.items():
                if key not in allowed:
                    raise ValidationError(f"cannot update {key}")
                if key == "name":
                    value = d.require_text(value, "name", 200)
                elif key == "levels":
                    value = d.require_int(value, key, 1,
                                          len(d.MASTER_LEVELS))
                    # Only keys still out (issued or lost) block a
                    # shrink; long-returned/destroyed history does
                    # not freeze the hierarchy forever.
                    issued = {r["level"] for r in self.store.find(
                        "key_registry", system_id=system_id)
                        if r["status"] in ("issued", "lost")}
                    allowed_levels = set(
                        d.MASTER_LEVELS[-value:]) \
                        if value < len(d.MASTER_LEVELS) else \
                        set(d.MASTER_LEVELS)
                    if issued - allowed_levels:
                        raise ConflictError(
                            "keys already issued at levels this "
                            "hierarchy would remove")
                else:
                    value = d.optional_text(value, key)
                updates[key] = value
            self.store.update("master_systems", system_id, updates)
            return self._get("master_systems", system_id,
                             "master system")

    def deactivate_master_system(self, system_id):
        with self.store.transaction():
            system = self._get("master_systems", system_id,
                               "master system")
            outstanding = [r for r in self.store.find(
                "key_registry", system_id=system_id)
                if r["status"] == "issued"]
            if outstanding:
                raise ConflictError(
                    "keys are still issued under this system")
            self.store.update("master_systems", system_id,
                              {"active": 0})
            self.store.retire_identifier("master_system_code",
                                         system["code"])
            return self._get("master_systems", system_id,
                             "master system")

    def get_master_system(self, system_id):
        return self._get("master_systems", system_id, "master system")

    def list_master_systems(self, active_only=True,
                            customer_id=0):
        rows = self.store.all("master_systems")
        if active_only:
            rows = [r for r in rows if r["active"]]
        if customer_id:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        return rows

    def _system_levels(self, system):
        # levels=1 -> change only; 2 -> master+change; etc.
        return d.MASTER_LEVELS[len(d.MASTER_LEVELS)
                               - system["levels"]:]

    def issue_key(self, system_id, level, holder_name, holder_ref="",
                  key_code_ref="", notes=""):
        level = d.require_enum(level, "level", d.MASTER_LEVELS)
        holder_name = d.require_text(holder_name, "holder_name", 200)
        with self.store.transaction():
            system = self._active("master_systems", system_id,
                                  "master system")
            if level not in self._system_levels(system):
                raise ValidationError(
                    f"system {system['code']} has no {level} level")
            key_code_ref = d.optional_text(key_code_ref,
                                           "key_code_ref", 100)
            lost_reissue = False
            if key_code_ref:
                normalized = d.normalize_key_code(key_code_ref)
                entries = [r for r in self.store.find(
                    "key_registry", system_id=system_id)
                    if d.normalize_key_code(r["key_code_ref"])
                    == normalized]
                clash = [r for r in entries
                         if r["status"] == "issued"]
                if clash:
                    raise ConflictError(
                        "that key code is already issued in this "
                        "system (codes compare case- and "
                        "whitespace-insensitively)")
                lost_reissue = any(r["status"] == "lost"
                                   for r in entries)
            tag = f"KEY-{self.store.next_sequence('key_tag'):06d}"
            kid = self.store.insert("key_registry", {
                "tag_code": tag, "system_id": system_id,
                "level": level,
                "key_code_ref": key_code_ref,
                "holder_name": holder_name,
                "holder_ref": d.optional_text(holder_ref,
                                              "holder_ref", 100),
                "status": "issued",
                "issued_on": self.today().isoformat(),
                "returned_on": "",
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            entry = self._get("key_registry", kid,
                              "key registry entry")
            if lost_reissue:
                # Reissuing a code whose previous key is lost is
                # allowed but never silent: the lost key still
                # opens the lock.
                entry["warning"] = (
                    "this key code was previously reported lost; "
                    "the lost key may still operate the lock - "
                    "consider rekeying")
            return entry

    def _key_transition(self, key_id, status):
        with self.store.transaction():
            entry = self._get("key_registry", key_id,
                              "key registry entry")
            if entry["status"] != "issued":
                raise ConflictError(
                    f"key is already {entry['status']}")
            self.store.update("key_registry", key_id, {
                "status": status,
                "returned_on": self.today().isoformat()
                if status in ("returned", "destroyed") else ""})
            self.store.retire_identifier("key_tag",
                                         entry["tag_code"])
            return self._get("key_registry", key_id,
                             "key registry entry")

    def return_key(self, key_id):
        return self._key_transition(key_id, "returned")

    def report_key_lost(self, key_id):
        return self._key_transition(key_id, "lost")

    def destroy_key(self, key_id):
        return self._key_transition(key_id, "destroyed")

    def list_key_registry(self, system_id=0, status="",
                          holder=""):
        rows = self.store.all("key_registry")
        if system_id:
            rows = [r for r in rows if r["system_id"] == system_id]
        if status:
            d.require_enum(status, "status",
                           d.KEY_REGISTRY_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if holder:
            rows = [r for r in rows
                    if holder.lower() in r["holder_name"].lower()]
        return rows

    def outstanding_keys(self, system_id=0):
        return self.list_key_registry(system_id=system_id,
                                      status="issued")

    # -- jobs ---------------------------------------------------------------
    def create_job(self, customer_id, kind, lines, rush_level="standard",
                   currency="", discount_cents=0, discount_bps=0,
                   deposit_percent=None, promised_on="",
                   site_address="", key_type="", key_origin="",
                   blank_sku="", lock_type="", cylinders_count=0,
                   master_system_id=0, vin="", vehicle="",
                   immobilizer_notes="", safe_type="",
                   safe_opening_method="", callout_reason="",
                   travel_fee_cents=None, after_hours=False,
                   id_verified=False, id_type="", id_last4="",
                   authorization_note="", assigned_staff_id=0,
                   declared_value_cents=0, notes=""):
        kind = d.require_enum(kind, "kind", d.JOB_KINDS)
        rush_level = d.require_enum(rush_level, "rush_level",
                                    d.RUSH_LEVELS)
        currency = d.validate_currency(
            currency or self.store.setting("currency", "USD"))
        if not isinstance(lines, list) or not lines:
            raise ValidationError("a job needs at least one line")
        if key_type:
            key_type = d.require_enum(key_type, "key_type",
                                      d.KEY_TYPES)
        if key_origin:
            key_origin = d.require_enum(key_origin, "key_origin",
                                        d.KEY_ORIGINS)
        if lock_type:
            lock_type = d.require_enum(lock_type, "lock_type",
                                       d.LOCK_TYPES)
        if safe_opening_method:
            safe_opening_method = d.require_enum(
                safe_opening_method, "safe_opening_method",
                d.SAFE_OPENING_METHODS)
        if callout_reason:
            callout_reason = d.require_enum(callout_reason,
                                            "callout_reason",
                                            d.CALLOUT_REASONS)
        if id_type:
            id_type = d.require_enum(id_type, "id_type", d.ID_TYPES)
        vin = d.validate_vin(vin)
        authorization_note = d.optional_text(authorization_note,
                                             "authorization_note")
        after_hours = d.require_bool(after_hours, "after_hours")
        id_verified = d.require_bool(id_verified, "id_verified")
        # Domain guards that must hold before work is even booked.
        if kind == "automotive" and not vin:
            raise ValidationError(
                "automotive key programming needs the vehicle VIN")
        if kind == "master_key" and not master_system_id:
            raise ValidationError(
                "master-key work needs a master-key system")
        if kind == "callout" and not site_address:
            raise ValidationError(
                "a callout needs the site address to attend")
        if kind == "key_cutting" and not (key_type and key_origin):
            raise ValidationError(
                "key-cutting jobs need key_type and key_origin, "
                "so the authorization gates cannot be skipped by "
                "leaving them blank")
        if kind == "safe" and not safe_opening_method:
            raise ValidationError(
                "safe jobs need a safe_opening_method, so the "
                "destructive-opening gate cannot be skipped by "
                "leaving it blank")
        if key_origin in d.AUTHORIZATION_ORIGINS and \
                not authorization_note:
            raise ValidationError(
                "cutting a key by code / decoding needs a recorded "
                "authorization note (ownership or authority)")
        if safe_opening_method in d.DESTRUCTIVE_SAFE_METHODS and \
                not authorization_note:
            raise ValidationError(
                "destructive safe opening needs a recorded "
                "authorization note")
        if id_verified:
            if not id_type:
                raise ValidationError(
                    "record which ID was checked (id_type)")
            id_last4 = d.validate_id_last4(id_last4)
        if travel_fee_cents is None:
            travel_fee_cents = self._setting_int("travel_fee_cents") \
                if kind == "callout" else 0
        travel_fee_cents = d.require_money(travel_fee_cents,
                                           "travel_fee_cents")
        if deposit_percent is None:
            deposit_percent = self._setting_int("deposit_percent")
        deposit_percent = d.require_int(deposit_percent,
                                        "deposit_percent", 0, 100)
        cylinders_count = d.require_int(cylinders_count,
                                        "cylinders_count", 0, 10000)
        declared = d.require_money(declared_value_cents,
                                   "declared_value_cents")
        promised = _optional_date(promised_on, "promised_on")
        with self.store.transaction():
            self._active("customers", customer_id, "customer")
            if master_system_id:
                self._active("master_systems", master_system_id,
                             "master system")
            if assigned_staff_id:
                self._active("staff", assigned_staff_id, "staff")
            resolved = [self._resolve_line(kind, line)
                        for line in lines]
            if not promised:
                turnaround = max(
                    [r["turnaround_days"] for r in resolved] + [0])
                days = min(turnaround,
                           d.RUSH_TURNAROUND_DAYS[rush_level]) \
                    if rush_level != "standard" else turnaround
                promised = (self.today()
                            + timedelta(days=days)).isoformat()
            ticket = f"J-{self.store.next_sequence('ticket'):06d}"
            job_id = self.store.insert("jobs", {
                "ticket_number": ticket, "customer_id": customer_id,
                "kind": kind, "status": "received",
                "rush_level": rush_level, "currency": currency,
                "subtotal_cents": 0, "surcharge_cents": 0,
                "travel_fee_cents": travel_fee_cents,
                "after_hours": 1 if after_hours else 0,
                "after_hours_cents": 0,
                "after_hours_bps": self._setting_int(
                    "after_hours_bps") if after_hours else 0,
                "discount_cents": d.require_money(discount_cents,
                                                  "discount_cents"),
                "discount_bps": d.require_bps(discount_bps,
                                              "discount_bps"),
                "storage_fee_cents": 0, "total_cents": 0,
                "deposit_percent": deposit_percent,
                "deposit_due_cents": 0,
                "intake_on": self.today().isoformat(),
                "promised_on": promised, "ready_on": "",
                "completed_on": "", "cancelled_on": "",
                "disposed_on": "", "storage_assessed_through": "",
                "rework_count": 0, "qc_passed": 0,
                "site_address": d.optional_text(site_address,
                                                "site_address"),
                "key_type": key_type, "key_origin": key_origin,
                "blank_sku": d.optional_text(blank_sku, "blank_sku",
                                             64).upper(),
                "lock_type": lock_type,
                "cylinders_count": cylinders_count,
                "master_system_id": master_system_id or 0,
                "vin": vin,
                "vehicle": d.optional_text(vehicle, "vehicle", 200),
                "immobilizer_notes": d.optional_text(
                    immobilizer_notes, "immobilizer_notes"),
                "safe_type": d.optional_text(safe_type, "safe_type",
                                             200),
                "safe_opening_method": safe_opening_method,
                "callout_reason": callout_reason,
                "id_verified": 1 if id_verified else 0,
                "id_type": id_type,
                "id_last4": id_last4 if id_verified else
                d.optional_text(id_last4, "id_last4", 4),
                "authorization_note": authorization_note,
                "assigned_staff_id": assigned_staff_id or 0,
                "declared_value_cents": declared,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            for line in resolved:
                self._insert_line(job_id, line)
            self._recompute_job(job_id)
            return self.job_detail(job_id)

    def _resolve_line(self, kind, line):
        if not isinstance(line, dict):
            raise ValidationError("each job line must be an object")
        quantity = d.require_int(line.get("quantity", 1),
                                 "quantity", 1, 100000)
        code = str(line.get("service_code") or "").upper()
        if code:
            service = self.get_service_by_code(code)
            if not service["active"]:
                raise ConflictError(
                    f"service {code} is inactive")
            if kind not in d.UNIT_JOB_KINDS[service["unit"]]:
                raise ValidationError(
                    f"a per-{service['unit']} price cannot be "
                    f"charged on a {kind} job")
            return {"service_id": service["id"],
                    "service_code": code,
                    "category": service["category"],
                    "description": d.optional_text(
                        line.get("description") or service["name"],
                        "description", 300),
                    "unit": service["unit"], "quantity": quantity,
                    "unit_price_cents": service["price_cents"],
                    "turnaround_days": service["turnaround_days"],
                    "notes": d.optional_text(line.get("notes"),
                                             "notes")}
        description = d.require_text(line.get("description"),
                                     "description", 300)
        price = d.require_money(line.get("unit_price_cents", 0),
                                "unit_price_cents")
        category = d.require_enum(line.get("category", "other"),
                                  "category", d.SERVICE_CATEGORIES)
        unit = d.require_enum(line.get("unit", "item"), "unit",
                              d.PRICE_UNITS)
        return {"service_id": 0, "service_code": "",
                "category": category, "description": description,
                "unit": unit, "quantity": quantity,
                "unit_price_cents": price, "turnaround_days": 1,
                "notes": d.optional_text(line.get("notes"), "notes")}

    def _insert_line(self, job_id, line):
        return self.store.insert("job_lines", {
            "job_id": job_id, "service_id": line["service_id"],
            "service_code": line["service_code"],
            "category": line["category"],
            "description": line["description"], "unit": line["unit"],
            "quantity": line["quantity"],
            "unit_price_cents": line["unit_price_cents"],
            "line_total_cents":
                line["quantity"] * line["unit_price_cents"],
            "notes": line["notes"], "created_at": self._stamp()})

    def _job_lines(self, job_id):
        return self.store.find("job_lines", job_id=job_id)

    def _recompute_job(self, job_id):
        job = self._get("jobs", job_id, "job")
        subtotal = sum(l["line_total_cents"]
                       for l in self._job_lines(job_id))
        surcharge = d.bps_of(subtotal,
                             d.RUSH_SURCHARGE_BPS[job["rush_level"]])
        # Snapshotted at booking: changing the after-hours setting
        # never reprices an existing job.
        after_hours = d.bps_of(subtotal, job["after_hours_bps"]) \
            if job["after_hours"] else 0
        chargeable = (subtotal + surcharge + job["travel_fee_cents"]
                      + after_hours)
        discount = job["discount_cents"] + d.bps_of(
            chargeable, job["discount_bps"])
        if discount > chargeable:
            raise ValidationError(
                "discount exceeds the chargeable amount; rejected, "
                "not capped")
        if chargeable and discount * 10000 > \
                chargeable * d.MAX_DISCOUNT_BPS:
            raise ValidationError(
                "discount is over-large (more than "
                f"{d.MAX_DISCOUNT_BPS // 100}%); rejected, not "
                "capped")
        total = chargeable - discount + job["storage_fee_cents"]
        # Floor: the total may never shrink below money already
        # collected (net of refunds) or below a live invoice.
        # Refund or void/credit first; the whole mutation rolls
        # back, leaving the job unchanged.
        collected = sum(p["amount_cents"] for p in self.store.find(
            "payments", job_id=job_id)) - sum(
            r["amount_cents"] for r in self.store.find(
                "refunds", job_id=job_id))
        invoiced = max([i["gross_cents"] for i in self.store.find(
            "invoices", job_id=job_id)
            if i["kind"] == "standard" and i["status"] != "void"]
            + [0])
        floor = max(collected, invoiced)
        if total < floor:
            raise ConflictError(
                f"job total cannot shrink to {total} cents: "
                f"{floor} cents is already collected/invoiced; "
                "refund or void/credit the invoice first")
        deposit_due = -(-total * job["deposit_percent"] // 100)
        self.store.update("jobs", job_id, {
            "subtotal_cents": subtotal, "surcharge_cents": surcharge,
            "after_hours_cents": after_hours, "total_cents": total,
            "deposit_due_cents": deposit_due})
        return self._get("jobs", job_id, "job")

    def get_job(self, job_id):
        return self._get("jobs", job_id, "job")

    def job_detail(self, job_id):
        job = self.get_job(job_id)
        payments = self.store.find("payments", job_id=job_id)
        refunds = self.store.find("refunds", job_id=job_id)
        paid = sum(p["amount_cents"] for p in payments) - sum(
            r["amount_cents"] for r in refunds)
        deposit_paid = sum(p["amount_cents"] for p in payments
                           if p["kind"] == "deposit") - sum(
            r["amount_cents"] for r in refunds
            if any(p["id"] == r["payment_id"]
                   and p["kind"] == "deposit" for p in payments))
        detail = dict(job)
        detail["lines"] = self._job_lines(job_id)
        detail["payments"] = payments
        detail["refunds"] = refunds
        detail["paid_cents"] = paid
        detail["balance_cents"] = job["total_cents"] - paid
        detail["deposit_paid_cents"] = max(deposit_paid, 0)
        detail["deposit_remaining_cents"] = max(
            job["deposit_due_cents"] - detail["deposit_paid_cents"],
            0)
        detail["overdue"] = bool(
            job["status"] in d.ACTIVE_JOB_STATUSES
            and job["promised_on"]
            and job["promised_on"] < self.today().isoformat())
        return detail

    def list_jobs(self, status="", kind="", customer_id=0,
                  overdue_only=False, assigned_staff_id=0):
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
        if assigned_staff_id:
            rows = [r for r in rows
                    if r["assigned_staff_id"] == assigned_staff_id]
        if overdue_only:
            today = self.today().isoformat()
            rows = [r for r in rows
                    if r["status"] in d.ACTIVE_JOB_STATUSES
                    and r["promised_on"] and r["promised_on"] < today]
        return rows

    def _live_standard_invoice(self, job_id):
        live = [i for i in self.store.find("invoices", job_id=job_id)
                if i["kind"] == "standard"
                and i["status"] != "void"]
        return live[0] if live else None

    def _block_total_growth_if_invoiced(self, job_id, action):
        # Once a standard invoice is issued it is the tax record
        # for the job total: growing the total afterwards would
        # leave the invoice understating the charge. Extra work
        # is billed on a supplementary invoice instead, or the
        # (unpaid) invoice is voided, the job edited, and a fresh
        # standard invoice issued.
        invoice = self._live_standard_invoice(job_id)
        if invoice is not None:
            raise ConflictError(
                f"cannot {action} after standard invoice "
                f"{invoice['number']} was issued for this job; "
                "issue a supplementary invoice for the extra "
                "amount, or void the invoice first (if unpaid), "
                "make the change, and re-issue it")

    def add_job_line(self, job_id, line):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in d.LINE_EDITABLE_STATUSES:
                raise ConflictError(
                    "lines can only be added before work starts")
            self._block_total_growth_if_invoiced(
                job_id, "add a job line")
            resolved = self._resolve_line(job["kind"], line)
            line_id = self._insert_line(job_id, resolved)
            self._recompute_job(job_id)
            return self._get("job_lines", line_id, "job line")

    def remove_job_line(self, job_id, line_id):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in d.LINE_EDITABLE_STATUSES:
                raise ConflictError(
                    "lines can only be removed before work starts")
            line = self._get("job_lines", line_id, "job line")
            if line["job_id"] != job_id:
                raise ValidationError("line belongs to another job")
            if len(self._job_lines(job_id)) <= 1:
                raise ConflictError(
                    "a job must keep at least one line")
            self.store.delete("job_lines", line_id)
            self._recompute_job(job_id)
            return self.job_detail(job_id)

    def set_job_discount(self, job_id, discount_cents=0,
                         discount_bps=0):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] in d.TERMINAL_JOB_STATUSES:
                raise ConflictError("job is finished")
            discount_cents = d.require_money(discount_cents,
                                             "discount_cents")
            discount_bps = d.require_bps(discount_bps,
                                         "discount_bps")
            # Reducing the effective discount grows the total,
            # which a live standard invoice forbids (see
            # _block_total_growth_if_invoiced). Keeping or
            # increasing the discount stays allowed, subject to
            # the collected/invoiced floor in _recompute_job.
            # There is no post-booking surcharge edit (rush,
            # after-hours and travel fee are snapshotted at
            # booking), so discount reduction is the only other
            # total-growing edit.
            chargeable = (job["subtotal_cents"]
                          + job["surcharge_cents"]
                          + job["travel_fee_cents"]
                          + job["after_hours_cents"])
            old_discount = job["discount_cents"] + d.bps_of(
                chargeable, job["discount_bps"])
            new_discount = discount_cents + d.bps_of(
                chargeable, discount_bps)
            if new_discount < old_discount:
                self._block_total_growth_if_invoiced(
                    job_id, "reduce the discount")
            self.store.update("jobs", job_id, {
                "discount_cents": discount_cents,
                "discount_bps": discount_bps})
            self._recompute_job(job_id)
            return self.job_detail(job_id)

    def update_job(self, job_id, **fields):
        allowed = {"promised_on", "site_address", "notes",
                   "assigned_staff_id", "declared_value_cents",
                   "authorization_note", "immobilizer_notes",
                   "vehicle", "blank_sku", "cylinders_count"}
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] in d.TERMINAL_JOB_STATUSES:
                raise ConflictError(
                    "a finished job's record is frozen")
            updates = {}
            for key, value in fields.items():
                if key not in allowed:
                    raise ValidationError(f"cannot update {key}")
                if key == "authorization_note":
                    value = d.optional_text(value, key)
                    if not value and (
                            job["key_origin"]
                            in d.AUTHORIZATION_ORIGINS
                            or job["safe_opening_method"]
                            in d.DESTRUCTIVE_SAFE_METHODS):
                        raise ConflictError(
                            "the authorization note cannot be "
                            "blanked on a code-cut/decode or "
                            "destructive safe job")
                if key == "declared_value_cents" and (
                        job["status"] != "received"
                        or self.store.find("payments",
                                           job_id=job_id)
                        or self.store.find("claims",
                                           job_id=job_id)):
                    # The declared value sets the claim liability
                    # cap, so it may only be corrected at intake:
                    # while the job is still in its initial
                    # "received" stage, before any payment or
                    # deposit is collected and before any claim
                    # exists. Whichever happens first freezes it,
                    # so the cap cannot be inflated after the
                    # shop has taken the item or the money.
                    raise ConflictError(
                        "declared value is frozen once the job "
                        "leaves intake (received), any payment or "
                        "deposit is collected, or a claim exists; "
                        "it sets the liability cap and can only "
                        "be corrected at intake before money is "
                        "collected")
                if key == "promised_on" and job["ready_on"]:
                    raise ConflictError(
                        "promised date is locked once the job is "
                        "ready; on-time history cannot be "
                        "rewritten")
                if key == "promised_on":
                    value = _optional_date(value, key)
                elif key == "assigned_staff_id":
                    value = d.require_int(value, key, 0)
                    if value:
                        self._active("staff", value, "staff")
                elif key == "declared_value_cents":
                    value = d.require_money(value, key)
                elif key == "cylinders_count":
                    value = d.require_int(value, key, 0, 10000)
                elif key == "blank_sku":
                    value = d.optional_text(value, key, 64).upper()
                else:
                    value = d.optional_text(value, key)
                updates[key] = value
            self.store.update("jobs", job_id, updates)
            return self.job_detail(job_id)

    # -- pipeline -------------------------------------------------------------
    def advance_job(self, job_id, target):
        target = d.require_enum(target, "status", d.JOB_STATUSES)
        with self.store.transaction():
            job = self.get_job(job_id)
            allowed = d.JOB_TRANSITIONS[job["kind"]].get(
                job["status"], ())
            if target not in allowed:
                raise ConflictError(
                    f"a {job['kind']} job cannot go from "
                    f"{job['status']} to {target}")
            if target == "cancelled":
                return self._cancel_job(job)
            if target == "completed":
                return self._complete_job(job, put_on_account=False)
            if target == "disposed":
                return self._dispose_job(job)
            if target == "ready":
                raise ConflictError(
                    "ready is reached by passing quality check "
                    "(record_qc)")
            if job["kind"] == "callout" and target == "in_progress" \
                    and not (job["id_verified"] and job["id_type"]
                             and len(job["id_last4"]) == 4):
                raise ConflictError(
                    "ID must be verified and recorded (type + "
                    "last 4) before entry on a callout")
            if target == "in_progress" and \
                    job["safe_opening_method"] in \
                    d.DESTRUCTIVE_SAFE_METHODS and \
                    not job["authorization_note"]:
                raise ConflictError(
                    "destructive safe opening needs recorded "
                    "authorization")
            if target == "in_progress" and \
                    job["key_origin"] in d.AUTHORIZATION_ORIGINS \
                    and not job["authorization_note"]:
                raise ConflictError(
                    "cutting by code / decoding needs recorded "
                    "authorization before work starts")
            self.store.update("jobs", job_id, {"status": target})
            return self.job_detail(job_id)

    def verify_callout_id(self, job_id, id_type, id_last4="",
                          notes=""):
        id_type = d.require_enum(id_type, "id_type", d.ID_TYPES)
        id_last4 = d.validate_id_last4(id_last4)
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["kind"] != "callout":
                raise ValidationError(
                    "ID verification applies to callouts")
            if job["status"] in d.TERMINAL_JOB_STATUSES:
                raise ConflictError("job is finished")
            self.store.update("jobs", job_id, {
                "id_verified": 1, "id_type": id_type,
                "id_last4": id_last4,
                "notes": (job["notes"] + " " + d.optional_text(
                    notes, "notes")).strip()})
            return self.job_detail(job_id)

    def dispatch_callout(self, job_id, staff_id=0):
        with self.store.transaction():
            if staff_id:
                self._active("staff", staff_id, "staff")
                self.store.update("jobs", job_id,
                                  {"assigned_staff_id": staff_id})
            return self.advance_job(job_id, "dispatched")

    def arrive_callout(self, job_id):
        return self.advance_job(job_id, "on_site")

    def record_qc(self, job_id, result, staff_id=0, notes=""):
        result = d.require_enum(result, "result", d.QC_RESULTS)
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] != "quality_check":
                raise ConflictError(
                    "quality check only runs from quality_check")
            if staff_id:
                self._active("staff", staff_id, "staff")
            self.store.insert("qc_records", {
                "job_id": job_id, "result": result,
                "staff_id": staff_id or 0,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            if result == "pass":
                self.store.update("jobs", job_id, {
                    "status": "ready", "qc_passed": 1,
                    "ready_on": self.today().isoformat()})
            else:
                self.store.update("jobs", job_id, {
                    "status": "in_progress", "qc_passed": 0,
                    "rework_count": job["rework_count"] + 1})
            return self.job_detail(job_id)

    def list_qc_records(self, job_id=0):
        rows = self.store.all("qc_records")
        return [r for r in rows if r["job_id"] == job_id] \
            if job_id else rows

    def cancel_job(self, job_id, reason=""):
        with self.store.transaction():
            return self._cancel_job(self.get_job(job_id), reason)

    def _cancel_job(self, job, reason=""):
        allowed = d.JOB_TRANSITIONS[job["kind"]].get(job["status"],
                                                     ())
        if "cancelled" not in allowed:
            raise ConflictError(
                f"a {job['status']} job can no longer be cancelled")
        detail = self.job_detail(job["id"])
        if detail["paid_cents"] != 0:
            raise ConflictError(
                "refund money held before cancelling the job")
        # Return net consumed materials to stock as logged
        # job_return moves, so cancellation never leaks inventory.
        net = {}
        for move in self.store.find("stock_moves", job_id=job["id"]):
            if move["reason"] in ("consume", "key_issued",
                                  "job_return"):
                net[move["item_id"]] = net.get(move["item_id"], 0) \
                    + move["delta"]
        for item_id, delta in net.items():
            if delta < 0:
                item = self._get("inventory_items", item_id,
                                 "inventory item")
                self.store.update("inventory_items", item_id, {
                    "quantity": item["quantity"] - delta})
                self.store.insert("stock_moves", {
                    "item_id": item_id, "delta": -delta,
                    "balance_after": item["quantity"] - delta,
                    "reason": "job_return", "job_id": job["id"],
                    "retail_sale_id": 0,
                    "notes": "returned on job cancellation",
                    "created_at": self._stamp()})
        self.store.update("jobs", job["id"], {
            "status": "cancelled",
            "cancelled_on": self.today().isoformat(),
            "notes": (job["notes"] + " " + d.optional_text(
                reason, "reason")).strip()})
        self.store.retire_identifier("ticket", job["ticket_number"])
        return self.job_detail(job["id"])

    def complete_job(self, job_id, put_on_account=False):
        put_on_account = d.require_bool(put_on_account,
                                        "put_on_account")
        with self.store.transaction():
            return self._complete_job(self.get_job(job_id),
                                      put_on_account)

    def _complete_job(self, job, put_on_account):
        if job["status"] not in ("ready", "unclaimed"):
            raise ConflictError(
                "only a ready job can be completed / handed over")
        detail = self.job_detail(job["id"])
        if detail["balance_cents"] > 0:
            if not put_on_account:
                raise ConflictError(
                    "balance is still due; collect it or put it on "
                    "the customer's account")
            self._collect(job, detail["balance_cents"], "account",
                          "payment", staff_id=0, gift_card_id=0,
                          reference="on account at handover",
                          idempotency_key="")
        self.store.update("jobs", job["id"], {
            "status": "completed",
            "completed_on": self.today().isoformat()})
        self._sync_invoice_status(job["id"])
        return self.job_detail(job["id"])

    # -- unclaimed items / storage -------------------------------------------
    def accrue_storage(self, job_id, as_of=None):
        day = d.parse_date(as_of) if as_of else self.today()
        if day > self.today():
            raise ValidationError(
                "storage cannot be assessed into the future")
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["kind"] not in d.PICKUP_JOB_KINDS:
                raise ValidationError(
                    "callouts finish on site; no storage fees")
            if job["status"] not in ("ready", "unclaimed"):
                raise ConflictError(
                    "storage only accrues on ready, uncollected jobs")
            ready_on = d.parse_date(job["ready_on"])
            free_until = ready_on + timedelta(
                days=self._setting_int("free_storage_days"))
            assessed_through = job["storage_assessed_through"]
            start = max(free_until,
                        d.parse_date(assessed_through)
                        if assessed_through else free_until)
            billable_days = max((day - start).days, 0) \
                if day > free_until else 0
            fee = billable_days * self._setting_int(
                "storage_fee_cents_per_day")
            new_status = "unclaimed" if day > free_until \
                else job["status"]
            self.store.update("jobs", job_id, {
                "storage_fee_cents": job["storage_fee_cents"] + fee,
                "storage_assessed_through": max(
                    assessed_through, day.isoformat()),
                "status": new_status})
            self._recompute_job(job_id)
            detail = self.job_detail(job_id)
            detail["storage_fee_added_cents"] = fee
            return detail

    def record_warning(self, job_id, channel="phone", notes=""):
        channel = d.require_enum(channel, "channel",
                                 d.WARNING_CHANNELS)
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in ("ready", "unclaimed"):
                raise ConflictError(
                    "warnings apply to ready, uncollected jobs")
            wid = self.store.insert("warnings", {
                "job_id": job_id, "channel": channel,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            return self._get("warnings", wid, "warning")

    def list_warnings(self, job_id=0):
        rows = self.store.all("warnings")
        return [r for r in rows if r["job_id"] == job_id] \
            if job_id else rows

    def dispose_job(self, job_id):
        with self.store.transaction():
            return self._dispose_job(self.get_job(job_id))

    def _dispose_job(self, job):
        if job["status"] != "unclaimed":
            raise ConflictError(
                "only unclaimed jobs can be disposed of")
        ready_on = d.parse_date(job["ready_on"])
        earliest = ready_on + timedelta(
            days=self._setting_int("disposal_after_days"))
        if self.today() < earliest:
            raise ConflictError(
                f"disposal policy period runs until "
                f"{earliest.isoformat()}")
        minimum = self._setting_int("disposal_min_warnings")
        # Warnings must be a real trail: at least the minimum
        # count, on distinct days, after the free-storage window,
        # spanning at least 7 days, with the latest at least 7
        # days before disposal. Three warnings in one minute do
        # not count.
        free_until = ready_on + timedelta(
            days=self._setting_int("free_storage_days"))
        warning_days = sorted({
            d.parse_timestamp(w["created_at"]).date()
            for w in self.store.find("warnings", job_id=job["id"])
            if d.parse_timestamp(w["created_at"]).date()
            > free_until})
        if len(warning_days) < minimum or (
                warning_days
                and (warning_days[-1] - warning_days[0]).days < 7) \
                or (warning_days and (
                    self.today() - warning_days[-1]).days < 7):
            raise ConflictError(
                f"disposal needs at least {minimum} warnings on "
                "distinct days after the free-storage window, "
                "spanning at least 7 days with the latest at "
                f"least 7 days ago ({len(warning_days)} qualifying "
                "warning days so far)")
        # Money held/owed must be settled first: disposal never
        # silently writes off a balance or keeps a deposit.
        detail = self.job_detail(job["id"])
        if detail["balance_cents"] != 0:
            raise ConflictError(
                "settle the job balance before disposal "
                f"({detail['balance_cents']} cents outstanding; "
                "collect, put on account, or refund first)")
        self.store.update("jobs", job["id"], {
            "status": "disposed",
            "disposed_on": self.today().isoformat()})
        self.store.retire_identifier("ticket", job["ticket_number"])
        return self.job_detail(job["id"])

    # -- restricted code records ------------------------------------------------
    def add_code_record(self, job_id, code_ref, code_value,
                        key_type="", restricted=True, notes=""):
        code_ref = d.require_text(code_ref, "code_ref", 100)
        code_value = d.require_text(code_value, "code_value", 200)
        if key_type:
            key_type = d.require_enum(key_type, "key_type",
                                      d.KEY_TYPES)
        restricted = d.require_bool(restricted, "restricted")
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] in d.TERMINAL_JOB_STATUSES:
                raise ConflictError(
                    "code records cannot be added to a finished "
                    "job")
            cid = self.store.insert("code_records", {
                "job_id": job_id, "key_type": key_type,
                "code_ref": code_ref, "code_value": code_value,
                "restricted": 1 if restricted else 0,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            record = self._get("code_records", cid, "code record")
            return _mask_code(record)

    def list_code_records(self, job_id=0):
        rows = self.store.all("code_records")
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        return [_mask_code(r) for r in rows]

    def reveal_code_record(self, code_record_id, staff_id):
        """Restricted codes: master locksmith / manager only, logged.

        Blocked attempts are audit events too: the log row is
        committed in its own transaction before the rejection, so
        it survives the error.
        """
        record = self._get("code_records", code_record_id,
                           "code record")
        member = self._active("staff", staff_id, "staff")
        if record["restricted"] and member["role"] not in \
                d.CODE_ACCESS_ROLES:
            with self.store.transaction():
                self.store.insert("code_access_log", {
                    "code_record_id": code_record_id,
                    "staff_id": staff_id,
                    "action": "reveal_blocked",
                    "created_at": self._stamp()})
            raise ConflictError(
                "restricted key codes can only be revealed to a "
                "master locksmith or manager")
        with self.store.transaction():
            self.store.insert("code_access_log", {
                "code_record_id": code_record_id, "staff_id": staff_id,
                "action": "reveal", "created_at": self._stamp()})
            return record

    def list_code_access_log(self, code_record_id=0):
        rows = self.store.all("code_access_log")
        if code_record_id:
            rows = [r for r in rows
                    if r["code_record_id"] == code_record_id]
        return rows

    # -- payments / deposits / refunds -----------------------------------------
    def _collect(self, job, amount, method, kind, staff_id,
                 gift_card_id, reference, idempotency_key):
        """Insert a payment against a job (inside a transaction)."""
        detail = self.job_detail(job["id"])
        if amount > detail["balance_cents"]:
            raise ConflictError(
                "payment exceeds the balance due "
                f"({detail['balance_cents']} cents)")
        if method == "gift_card":
            if not gift_card_id:
                raise ValidationError(
                    "gift_card payments need a gift_card_id")
            self._debit_gift_card(gift_card_id, amount,
                                  job["currency"], job_id=job["id"])
        elif method == "account":
            customer = self._get("customers", job["customer_id"],
                                 "customer")
            buckets = self._account_buckets(job["customer_id"])
            foreign = [cur for cur, owed in buckets.items()
                       if owed and cur != job["currency"]]
            if foreign:
                raise ConflictError(
                    "customer already owes "
                    f"{foreign[0]} on account; settle that "
                    "currency before charging "
                    f"{job['currency']} to the account "
                    "(balances are never mixed or converted)")
            new_balance = (customer["account_balance_cents"]
                           + amount)
            if new_balance > customer["credit_limit_cents"]:
                raise ConflictError(
                    "on-account charge would exceed the customer's "
                    "credit limit")
            self.store.update("customers", customer["id"], {
                "account_balance_cents": new_balance})
        payment_id = self.store.insert("payments", {
            "kind": kind, "job_id": job["id"], "retail_sale_id": 0,
            "customer_id": job["customer_id"],
            "gift_card_id": gift_card_id or 0,
            "amount_cents": amount, "method": method,
            "currency": job["currency"], "staff_id": staff_id or 0,
            "reference": d.optional_text(reference, "reference"),
            "idempotency_key": idempotency_key or "",
            "commission_bps": self._commission_snapshot(staff_id),
            "created_at": self._stamp()})
        self._sync_invoice_status(job["id"])
        return payment_id

    def add_payment(self, amount_cents, job_id=0, method="cash",
                    kind="payment", staff_id=0, gift_card_id=0,
                    reference="", idempotency_key=""):
        amount = d.require_money(amount_cents, "amount_cents",
                                 allow_zero=False)
        method = d.require_enum(method, "method", d.PAYMENT_METHODS)
        kind = d.require_enum(kind, "kind",
                              ("deposit", "payment"))
        if not job_id:
            raise ValidationError("job payments need a job_id")
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] in ("cancelled", "disposed"):
                raise ConflictError("job is finished")
            if staff_id:
                self._active("staff", staff_id, "staff")

            def create():
                if kind == "deposit":
                    remaining = self.job_detail(
                        job_id)["deposit_remaining_cents"]
                    if amount > remaining:
                        raise ConflictError(
                            "deposit payment exceeds the deposit "
                            f"still due ({remaining} cents); "
                            "deposits are never re-collected")
                return self._collect(job, amount, method, kind,
                                     staff_id, gift_card_id,
                                     reference, idempotency_key)

            pid, _ = self._idempotent(
                idempotency_key, "job_payment",
                [job_id, amount, method, kind, gift_card_id,
                 staff_id or 0,
                 d.optional_text(reference, "reference")], create)
            return self._get("payments", pid, "payment")

    def collect_deposit(self, job_id, amount_cents=None,
                        method="cash", staff_id=0, gift_card_id=0,
                        reference="", idempotency_key=""):
        method = d.require_enum(method, "method", d.PAYMENT_METHODS)
        if amount_cents is not None:
            amount_cents = d.require_money(
                amount_cents, "amount_cents", allow_zero=False)
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] in ("cancelled", "disposed"):
                raise ConflictError("job is finished")
            if staff_id:
                self._active("staff", staff_id, "staff")

            def create():
                # Balance checks live inside create() so an
                # idempotent replay returns the original payment
                # instead of failing "already covered".
                detail = self.job_detail(job_id)
                remaining = detail["deposit_remaining_cents"]
                if remaining <= 0:
                    raise ConflictError(
                        "deposit is already covered; it is never "
                        "re-collected")
                amount = remaining if amount_cents is None else \
                    amount_cents
                if amount > remaining:
                    raise ConflictError(
                        "deposit collection exceeds the deposit "
                        "still due")
                return self._collect(job, amount, method, "deposit",
                                     staff_id, gift_card_id,
                                     reference, idempotency_key)

            pid, _ = self._idempotent(
                idempotency_key, "deposit",
                [job_id, amount_cents, method, gift_card_id,
                 staff_id or 0,
                 d.optional_text(reference, "reference")], create)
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
                       reason=""):
        """Refund by the original route, capped at what remains.

        On-account charges: settlements are allocated FIFO, so the
        settled portion of a charge refunds by the settlement
        tender (the customer actually paid that money) and the
        unsettled portion reverses back to the account. A refund
        therefore never silently absorbs a settled balance and
        never lets the same job be collected twice. Gift-card
        tenders refund onto the card (extending an elapsed expiry,
        or onto a replacement card if the original is cancelled/
        expired) - never stranded, never cash. Refunding a
        completed job reopens it to ready, visibly, with its
        balance due again.
        """
        with self.store.transaction():
            payment = self._get("payments", payment_id, "payment")
            if payment["kind"] in ("gift_card_sale",
                                   "account_settlement"):
                raise ConflictError(
                    "this payment kind is reversed through its own "
                    "flow, not refunded")
            already = sum(r["amount_cents"] for r in self.store.find(
                "refunds", payment_id=payment_id))
            remaining = payment["amount_cents"] - already
            if remaining <= 0:
                raise ConflictError("payment is already refunded")
            amount = remaining if amount_cents is None else \
                d.require_money(amount_cents, "amount_cents",
                                allow_zero=False)
            if amount > remaining:
                raise ConflictError(
                    "refund exceeds the unrefunded part of the "
                    "payment")
            reason = d.optional_text(reason, "reason")
            # Split into (method, amount) routes.
            if payment["method"] == "account":
                routes = self._account_refund_routes(payment, amount)
            else:
                routes = [(payment["method"], amount)]
            refund_ids = []
            replacement = None
            for method, part in routes:
                if part <= 0:
                    continue
                if method == "gift_card":
                    credited = self._credit_gift_card(
                        payment["gift_card_id"], part, "refund",
                        job_id=payment["job_id"],
                        retail_sale_id=payment["retail_sale_id"])
                    if credited != payment["gift_card_id"]:
                        replacement = self._get(
                            "gift_cards", credited, "gift card")
                elif method == "account":
                    customer = self._get(
                        "customers", payment["customer_id"],
                        "customer")
                    new_balance = (customer["account_balance_cents"]
                                   - part)
                    if new_balance < 0:
                        raise ConflictError(
                            "account refund exceeds the account "
                            "balance")
                    self.store.update("customers", customer["id"], {
                        "account_balance_cents": new_balance})
                refund_ids.append(self.store.insert("refunds", {
                    "job_id": payment["job_id"],
                    "retail_sale_id": payment["retail_sale_id"],
                    "payment_id": payment_id, "amount_cents": part,
                    "method": method,
                    "currency": payment["currency"],
                    "reason": reason, "created_at": self._stamp()}))
            if payment["job_id"]:
                job = self.get_job(payment["job_id"])
                if job["status"] == "completed":
                    # Visible reopening, not a completed job with
                    # a hidden balance.
                    self.store.update("jobs", job["id"], {
                        "status": "ready", "completed_on": ""})
                self._sync_invoice_status(payment["job_id"])
            refund = self._get("refunds", refund_ids[0], "refund")
            if len(refund_ids) > 1:
                refund["refund_ids"] = refund_ids
                refund["routes"] = [
                    {"method": m, "amount_cents": a}
                    for m, a in routes if a > 0]
            if replacement is not None:
                refund["replacement_gift_card"] = {
                    "id": replacement["id"],
                    "code": replacement["code"],
                    "balance_cents": replacement["balance_cents"]}
            return refund

    def _account_refund_routes(self, payment, amount):
        """Split an account-charge refund settled vs unsettled.

        FIFO: prior refunds of this charge consume its settled
        portion first (they were paid out by settlement tender),
        then its unsettled portion.
        """
        charge = next(
            (c for c in self._account_charges(
                payment["customer_id"])
             if c["id"] == payment["id"]), None)
        if charge is None:
            raise ConflictError("account charge not found")
        prior = sum(r["amount_cents"] for r in self.store.find(
            "refunds", payment_id=payment["id"]))
        settled_left = max(charge["settled_cents"] - prior, 0)
        # Tender of the settlements that paid this charge: use the
        # customer's settlement tenders oldest-first; the refund
        # route is the tender that settled this charge's portion.
        tender = "cash"
        settlements = [p for p in self.store.find(
            "payments", customer_id=payment["customer_id"])
            if p["kind"] == "account_settlement"]
        # Walk charges in FIFO order tracking settlement tenders.
        charges = self._account_charges(payment["customer_id"])
        pool = [[p["method"], p["amount_cents"]]
                for p in settlements]
        for other in charges:
            need = other["settled_cents"]
            last_tender = tender
            while need > 0 and pool:
                take = min(pool[0][1], need)
                last_tender = pool[0][0]
                pool[0][1] -= take
                need -= take
                if pool[0][1] == 0:
                    pool.pop(0)
            if other["id"] == payment["id"]:
                tender = last_tender
                break
        settled_part = min(amount, settled_left)
        account_part = amount - settled_part
        routes = []
        if settled_part:
            routes.append((tender, settled_part))
        if account_part:
            routes.append(("account", account_part))
        return routes

    def list_refunds(self, job_id=0):
        rows = self.store.all("refunds")
        return [r for r in rows if r["job_id"] == job_id] \
            if job_id else rows

    # -- gift cards / store credit ---------------------------------------------
    def issue_gift_card(self, amount_cents, currency="", code="",
                        method="cash", staff_id=0, customer_id=0,
                        idempotency_key="", notes=""):
        amount = d.require_money(amount_cents, "amount_cents",
                                 allow_zero=False)
        currency = d.validate_currency(
            currency or self.store.setting("currency", "USD"))
        method = d.require_enum(method, "method",
                                ("cash", "card", "bank_transfer",
                                 "other"))
        code = d.validate_code(code, "code").upper() if code else ""
        with self.store.transaction():
            if staff_id:
                self._active("staff", staff_id, "staff")
            if customer_id:
                self._active("customers", customer_id, "customer")

            def create():
                card_code = code or "GC-%06d" % self.store \
                    .next_sequence("gift_card")
                if self.store.find_one("gift_cards", code=card_code):
                    raise ConflictError(
                        f"gift card code {card_code} exists")
                if self.store.is_retired("gift_card_code",
                                         card_code):
                    raise ConflictError(
                        "gift card code was retired and cannot be "
                        "reused")
                expires = self.today() + timedelta(
                    days=self._setting_int("gift_card_expiry_days"))
                card_id = self.store.insert("gift_cards", {
                    "code": card_code, "status": "active",
                    "currency": currency, "initial_cents": amount,
                    "balance_cents": amount,
                    "issued_on": self.today().isoformat(),
                    "expires_on": expires.isoformat(),
                    "notes": d.optional_text(notes, "notes"),
                    "created_at": self._stamp()})
                self.store.insert("gift_card_ledger", {
                    "gift_card_id": card_id, "kind": "issue",
                    "delta_cents": amount,
                    "balance_after_cents": amount, "job_id": 0,
                    "retail_sale_id": 0, "notes": "",
                    "created_at": self._stamp()})
                self.store.insert("payments", {
                    "kind": "gift_card_sale", "job_id": 0,
                    "retail_sale_id": 0,
                    "customer_id": customer_id or 0,
                    "gift_card_id": card_id, "amount_cents": amount,
                    "method": method, "currency": currency,
                    "staff_id": staff_id or 0, "reference": card_code,
                    "idempotency_key": idempotency_key or "",
                    "commission_bps": self._commission_snapshot(
                        staff_id),
                    "created_at": self._stamp()})
                return card_id

            card_id, _ = self._idempotent(
                idempotency_key, "gift_card_issue",
                [amount, currency, code, method, customer_id or 0,
                 staff_id or 0,
                 d.optional_text(notes, "notes")], create)
            return self._get("gift_cards", card_id, "gift card")

    def _debit_gift_card(self, card_id, amount, currency, job_id=0,
                         retail_sale_id=0):
        card = self._get("gift_cards", card_id, "gift card")
        if card["status"] != "active":
            raise ConflictError(f"gift card is {card['status']}")
        if card["expires_on"] < self.today().isoformat():
            raise ConflictError("gift card has expired")
        if card["currency"] != currency:
            raise ConflictError(
                "gift card currency does not match the charge; "
                "currencies are never converted")
        if amount > card["balance_cents"]:
            raise ConflictError(
                "gift card balance is too low "
                f"({card['balance_cents']} cents)")
        new_balance = card["balance_cents"] - amount
        self.store.update("gift_cards", card_id, {
            "balance_cents": new_balance,
            "status": "redeemed" if new_balance == 0 else "active"})
        self.store.insert("gift_card_ledger", {
            "gift_card_id": card_id, "kind": "redeem",
            "delta_cents": -amount,
            "balance_after_cents": new_balance, "job_id": job_id,
            "retail_sale_id": retail_sale_id, "notes": "",
            "created_at": self._stamp()})

    def _credit_gift_card(self, card_id, amount, kind, job_id=0,
                          retail_sale_id=0):
        """Credit a card; returns the id actually credited.

        A cancelled/expired card cannot take money, so the refund
        lands on a fresh replacement card (store credit, never
        cash, never stranded). A card past its expiry date but
        still active gets its expiry extended by the refund, so
        the credited balance is spendable store credit rather
        than a dead balance only convertible by cancellation.
        """
        card = self._get("gift_cards", card_id, "gift card")
        if card["status"] in ("cancelled", "expired"):
            code = "GC-%06d" % self.store.next_sequence("gift_card")
            expires = self.today() + timedelta(
                days=self._setting_int("gift_card_expiry_days"))
            new_id = self.store.insert("gift_cards", {
                "code": code, "status": "active",
                "currency": card["currency"],
                "initial_cents": amount, "balance_cents": amount,
                "issued_on": self.today().isoformat(),
                "expires_on": expires.isoformat(),
                "notes": f"replacement for {card['code']}",
                "created_at": self._stamp()})
            self.store.insert("gift_card_ledger", {
                "gift_card_id": new_id, "kind": kind,
                "delta_cents": amount,
                "balance_after_cents": amount, "job_id": job_id,
                "retail_sale_id": retail_sale_id,
                "notes": f"replacement for {card['code']}",
                "created_at": self._stamp()})
            return new_id
        new_balance = card["balance_cents"] + amount
        updates = {"balance_cents": new_balance, "status": "active"}
        if card["expires_on"] < self.today().isoformat():
            updates["expires_on"] = (
                self.today() + timedelta(days=self._setting_int(
                    "gift_card_expiry_days"))).isoformat()
        self.store.update("gift_cards", card_id, updates)
        self.store.insert("gift_card_ledger", {
            "gift_card_id": card_id, "kind": kind,
            "delta_cents": amount,
            "balance_after_cents": new_balance, "job_id": job_id,
            "retail_sale_id": retail_sale_id, "notes": "",
            "created_at": self._stamp()})
        return card_id

    def cancel_gift_card(self, card_id, method="cash"):
        method = d.require_enum(method, "method", d.PAYOUT_METHODS)
        with self.store.transaction():
            card = self._get("gift_cards", card_id, "gift card")
            if card["status"] not in ("active", "redeemed"):
                raise ConflictError(
                    f"gift card is already {card['status']}")
            payout = card["balance_cents"]
            if payout:
                self.store.insert("gift_card_ledger", {
                    "gift_card_id": card_id, "kind": "cancel",
                    "delta_cents": -payout, "balance_after_cents": 0,
                    "job_id": 0, "retail_sale_id": 0, "notes": "",
                    "created_at": self._stamp()})
                self.store.insert("payouts", {
                    "kind": "gift_card_refund", "claim_id": 0,
                    "gift_card_id": card_id, "amount_cents": payout,
                    "method": method, "currency": card["currency"],
                    "reference": card["code"],
                    "created_at": self._stamp()})
            self.store.update("gift_cards", card_id, {
                "status": "cancelled", "balance_cents": 0})
            self.store.retire_identifier("gift_card_code",
                                         card["code"])
            return self._get("gift_cards", card_id, "gift card")

    def expire_gift_cards(self, as_of=None):
        day = d.parse_date(as_of) if as_of else self.today()
        if day > self.today():
            raise ValidationError(
                "gift cards cannot be expired into the future")
        expired = []
        with self.store.transaction():
            for card in self.store.find("gift_cards",
                                        status="active"):
                if card["expires_on"] < day.isoformat():
                    if card["balance_cents"]:
                        self.store.insert("gift_card_ledger", {
                            "gift_card_id": card["id"],
                            "kind": "expire",
                            "delta_cents": -card["balance_cents"],
                            "balance_after_cents": 0, "job_id": 0,
                            "retail_sale_id": 0, "notes": "",
                            "created_at": self._stamp()})
                    self.store.update("gift_cards", card["id"], {
                        "status": "expired", "balance_cents": 0})
                    self.store.retire_identifier("gift_card_code",
                                                 card["code"])
                    expired.append(card["id"])
        return {"expired_card_ids": expired, "count": len(expired)}

    def get_gift_card(self, card_id):
        return self._get("gift_cards", card_id, "gift card")

    def get_gift_card_by_code(self, code):
        card = self.store.find_one("gift_cards",
                                   code=str(code).upper())
        if card is None:
            raise NotFoundError(f"gift card {code} not found")
        return card

    def list_gift_cards(self, status=""):
        rows = self.store.all("gift_cards")
        if status:
            d.require_enum(status, "status", d.GIFT_CARD_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        return rows

    def gift_card_ledger(self, card_id):
        self._get("gift_cards", card_id, "gift card")
        return self.store.find("gift_card_ledger",
                               gift_card_id=card_id)

    # -- retail sales ------------------------------------------------------------
    def create_retail_sale(self, lines, customer_id=0, currency="",
                           discount_cents=0, discount_bps=0,
                           staff_id=0, payments=None, notes="",
                           idempotency_key=""):
        if not isinstance(lines, list) or not lines:
            raise ValidationError("a sale needs at least one line")
        currency = d.validate_currency(
            currency or self.store.setting("currency", "USD"))
        discount_cents = d.require_money(discount_cents,
                                         "discount_cents")
        discount_bps = d.require_bps(discount_bps, "discount_bps")
        payments = payments or []
        with self.store.transaction():
            if customer_id:
                self._active("customers", customer_id, "customer")
            if staff_id:
                self._active("staff", staff_id, "staff")
            resolved = []
            seen_items = {}
            for line in lines:
                if not isinstance(line, dict):
                    raise ValidationError(
                        "each sale line must be an object")
                item = self._active(
                    "inventory_items",
                    d.require_int(line.get("item_id"), "item_id", 1),
                    "inventory item")
                if item["restricted"]:
                    raise ConflictError(
                        "restricted blanks are never sold over the "
                        "counter")
                quantity = d.require_int(line.get("quantity", 1),
                                         "quantity", 1, 100000)
                price = line.get("unit_price_cents",
                                 item["retail_price_cents"])
                price = d.require_money(price, "unit_price_cents")
                if quantity > item["quantity"]:
                    raise ConflictError(
                        f"only {item['quantity']} of {item['sku']} "
                        "in stock")
                if item["id"] in seen_items:
                    idx = seen_items[item["id"]]
                    prev_item, prev_qty, prev_price = resolved[idx]
                    if prev_price != price:
                        raise ValidationError(
                            "duplicate sale lines for one item "
                            "must share a unit price")
                    if prev_qty + quantity > item["quantity"]:
                        raise ConflictError(
                            f"only {item['quantity']} of "
                            f"{item['sku']} in stock")
                    resolved[idx] = (prev_item,
                                     prev_qty + quantity, price)
                else:
                    seen_items[item["id"]] = len(resolved)
                    resolved.append((item, quantity, price))
            subtotal = sum(q * p for _, q, p in resolved)
            discount = discount_cents + d.bps_of(subtotal,
                                                 discount_bps)
            if discount > subtotal or (subtotal and
                    discount * 10000 > subtotal
                    * d.MAX_DISCOUNT_BPS):
                raise ValidationError(
                    "discount is over-large; rejected, not capped")
            total = subtotal - discount
            tendered = sum(d.require_money(p.get("amount_cents", 0),
                                           "amount_cents",
                                           allow_zero=False)
                           for p in payments)
            if tendered > total:
                raise ConflictError(
                    "payments exceed the sale total")
            if tendered < total:
                raise ConflictError(
                    "retail sales are paid in full at the till "
                    f"({tendered} of {total} cents tendered); "
                    "use on-account tender for credit sales")

            def create():
                sale_id = self.store.insert("retail_sales", {
                    "customer_id": customer_id or 0,
                    "status": "completed", "currency": currency,
                    "subtotal_cents": subtotal,
                    "discount_cents": discount,
                    "discount_bps": discount_bps,
                    "total_cents": total, "staff_id": staff_id or 0,
                    "notes": d.optional_text(notes, "notes"),
                    "created_at": self._stamp()})
                shares = _exact_shares(
                    [q * pr for _, q, pr in resolved], total)
                for (item, quantity, price), share in zip(
                        resolved, shares):
                    # Discounted share actually paid for this
                    # line; shares sum exactly to the total.
                    self.store.insert("retail_sale_lines", {
                        "sale_id": sale_id, "item_id": item["id"],
                        "description": item["name"],
                        "quantity": quantity,
                        "unit_price_cents": price,
                        "line_total_cents": share,
                        "returned_quantity": 0, "refunded_cents": 0})
                    self.adjust_stock(item["id"], -quantity,
                                      "retail_sale",
                                      retail_sale_id=sale_id)
                for tender in payments:
                    method = d.require_enum(
                        tender.get("method", "cash"), "method",
                        d.PAYMENT_METHODS)
                    amount = tender["amount_cents"]
                    gift_card_id = tender.get("gift_card_id", 0)
                    if method == "gift_card":
                        if not gift_card_id:
                            raise ValidationError(
                                "gift_card payments need a "
                                "gift_card_id")
                        self._debit_gift_card(
                            gift_card_id, amount, currency,
                            retail_sale_id=sale_id)
                    elif method == "account":
                        if not customer_id:
                            raise ValidationError(
                                "on-account sales need a customer")
                        customer = self._get("customers",
                                             customer_id,
                                             "customer")
                        buckets = self._account_buckets(customer_id)
                        foreign = [cur for cur, owed
                                   in buckets.items()
                                   if owed and cur != currency]
                        if foreign:
                            raise ConflictError(
                                "customer already owes "
                                f"{foreign[0]} on account; settle "
                                "that currency first")
                        new_balance = (
                            customer["account_balance_cents"] + amount)
                        if new_balance > \
                                customer["credit_limit_cents"]:
                            raise ConflictError(
                                "on-account charge would exceed "
                                "the credit limit")
                        self.store.update("customers", customer_id, {
                            "account_balance_cents": new_balance})
                    self.store.insert("payments", {
                        "kind": "retail", "job_id": 0,
                        "retail_sale_id": sale_id,
                        "customer_id": customer_id or 0,
                        "gift_card_id": gift_card_id or 0,
                        "amount_cents": amount, "method": method,
                        "currency": currency,
                        "staff_id": staff_id or 0, "reference": "",
                        "idempotency_key": "",
                        "commission_bps":
                            self._commission_snapshot(staff_id),
                        "created_at": self._stamp()})
                return sale_id

            sale_id, _ = self._idempotent(
                idempotency_key, "retail_sale",
                [customer_id or 0, currency, total, discount_cents,
                 discount_bps, staff_id or 0,
                 d.optional_text(notes, "notes"),
                 [[i["id"], q, p] for i, q, p in resolved],
                 [[t.get("method", "cash"), t["amount_cents"],
                   t.get("gift_card_id", 0) or 0]
                  for t in payments]],
                create)
            return self.retail_sale_detail(sale_id)

    def retail_sale_detail(self, sale_id):
        sale = self._get("retail_sales", sale_id, "retail sale")
        detail = dict(sale)
        detail["lines"] = self.store.find("retail_sale_lines",
                                          sale_id=sale_id)
        detail["payments"] = self.store.find(
            "payments", retail_sale_id=sale_id)
        detail["refunds"] = self.store.find(
            "refunds", retail_sale_id=sale_id)
        refunded = sum(r["amount_cents"]
                       for r in detail["refunds"])
        paid = sum(p["amount_cents"] for p in detail["payments"]) \
            - refunded
        detail["paid_cents"] = paid
        detail["refunded_cents"] = refunded
        # Balance still owed is measured against the effective
        # total after returns: the returned/refunded portion is
        # not owed, so a partially (or fully) returned sale that
        # was paid in full at the till reads balance 0, matching
        # the summary report's outstanding figure.
        detail["balance_cents"] = (
            sale["total_cents"] - refunded) - paid
        return detail

    def list_retail_sales(self, customer_id=0, status=""):
        rows = self.store.all("retail_sales")
        if customer_id:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        if status:
            d.require_enum(status, "status", d.RETAIL_SALE_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        return rows

    def return_retail_items(self, sale_id, returns, restock=True):
        """Return units; refund the discounted share actually paid."""
        restock = d.require_bool(restock, "restock")
        if not isinstance(returns, list) or not returns:
            raise ValidationError("returns must be a non-empty list")
        with self.store.transaction():
            sale = self._get("retail_sales", sale_id, "retail sale")
            lines = {l["id"]: l for l in self.store.find(
                "retail_sale_lines", sale_id=sale_id)}
            # Aggregate duplicate entries for one line first, so
            # records, stock and refunds cannot disagree.
            aggregated = {}
            for entry in returns:
                if not isinstance(entry, dict):
                    raise ValidationError(
                        "each return must be an object")
                qty = d.require_int(entry.get("quantity", 1),
                                    "quantity", 1, 100000)
                aggregated[entry.get("line_id")] = \
                    aggregated.get(entry.get("line_id"), 0) + qty
            returns = [{"line_id": lid, "quantity": qty}
                       for lid, qty in aggregated.items()]
            refund_total = 0
            for entry in returns:
                line = lines.get(entry.get("line_id"))
                if line is None:
                    raise ValidationError(
                        "return line does not belong to this sale")
                quantity = d.require_int(entry.get("quantity", 1),
                                         "quantity", 1, 100000)
                returnable = line["quantity"] \
                    - line["returned_quantity"]
                if quantity > returnable:
                    raise ConflictError(
                        "cannot return more than was sold")
                # Cumulative proportional refund: exact, no drift.
                new_returned = line["returned_quantity"] + quantity
                cumulative = line["line_total_cents"] \
                    * new_returned // line["quantity"]
                refund = cumulative - line["refunded_cents"]
                refund_total += refund
                self.store.update("retail_sale_lines", line["id"], {
                    "returned_quantity": new_returned,
                    "refunded_cents": cumulative})
                if restock:
                    self.adjust_stock(line["item_id"], quantity,
                                      "retail_return",
                                      retail_sale_id=sale_id)
            # Refund against the sale's payments, original routes,
            # oldest first, never more than each payment holds.
            remaining = refund_total
            for payment in self.store.find(
                    "payments", retail_sale_id=sale_id):
                if remaining <= 0:
                    break
                already = sum(r["amount_cents"] for r in
                              self.store.find(
                                  "refunds",
                                  payment_id=payment["id"]))
                available = payment["amount_cents"] - already
                take = min(available, remaining)
                if take > 0:
                    self.refund_payment(payment["id"], take,
                                        reason="retail return")
                    remaining -= take
            if remaining > 0:
                raise ConflictError(
                    "sale was not paid enough to refund this return")
            updated = self.store.find("retail_sale_lines",
                                      sale_id=sale_id)
            if all(l["returned_quantity"] == l["quantity"]
                   for l in updated):
                status = "returned"
            elif any(l["returned_quantity"] for l in updated):
                status = "partially_returned"
            else:
                status = "completed"
            self.store.update("retail_sales", sale_id,
                              {"status": status})
            # A live invoice is the tax record: the return is
            # credited against it automatically, so the invoiced
            # amount never stays at the pre-return gross and the
            # return is never blocked by a paid invoice.
            live = [i for i in self.store.find(
                "invoices", retail_sale_id=sale_id)
                if i["kind"] == "standard"
                and i["status"] != "void"]
            if live and refund_total > 0:
                self.supplementary_invoice(
                    live[0]["id"], refund_total,
                    "Retail return credit", kind="credit")
            detail = self.retail_sale_detail(sale_id)
            detail["refund_cents"] = refund_total
            return detail

    # -- invoices ----------------------------------------------------------------
    def issue_invoice(self, job_id=0, retail_sale_id=0, notes=""):
        if bool(job_id) == bool(retail_sale_id):
            raise ValidationError(
                "invoice needs exactly one of job_id / "
                "retail_sale_id")
        with self.store.transaction():
            existing = [i for i in self.store.all("invoices")
                        if i["kind"] == "standard"
                        and i["status"] != "void"
                        and ((job_id and i["job_id"] == job_id)
                             or (retail_sale_id and
                                 i["retail_sale_id"]
                                 == retail_sale_id))]
            if existing:
                raise ConflictError(
                    "a standard invoice already exists for this "
                    "charge; use a supplementary invoice")
            if job_id:
                job = self.get_job(job_id)
                if job["status"] in ("cancelled", "disposed"):
                    raise ConflictError(
                        "cannot invoice a cancelled/disposed job")
                gross, currency = job["total_cents"], job["currency"]
                customer_id = job["customer_id"]
                lines = [(l["description"], l["quantity"],
                          l["unit_price_cents"],
                          l["line_total_cents"])
                         for l in self._job_lines(job_id)]
                extras = [("Rush surcharge", job["surcharge_cents"]),
                          ("Travel fee", job["travel_fee_cents"]),
                          ("After-hours surcharge",
                           job["after_hours_cents"]),
                          ("Storage fee", job["storage_fee_cents"])]
                discount = job["discount_cents"] + d.bps_of(
                    job["subtotal_cents"] + job["surcharge_cents"]
                    + job["travel_fee_cents"]
                    + job["after_hours_cents"], job["discount_bps"])
                extras.append(("Discount", -discount))
                lines += [(name, 1, amount, amount)
                          for name, amount in extras if amount]
                paid = self.job_detail(job_id)["paid_cents"]
            else:
                sale = self.retail_sale_detail(retail_sale_id)
                refunded = sum(r["amount_cents"]
                               for r in sale["refunds"])
                gross = sale["total_cents"] - refunded
                if gross <= 0:
                    raise ConflictError(
                        "a fully returned sale has nothing to "
                        "invoice")
                currency = sale["currency"]
                customer_id = sale["customer_id"]
                # Net line composition reconciled to gross: each
                # line at its unrefunded share.
                lines = [(l["description"],
                          l["quantity"] - l["returned_quantity"],
                          l["unit_price_cents"],
                          l["line_total_cents"]
                          - l["refunded_cents"])
                         for l in sale["lines"]
                         if l["line_total_cents"]
                         - l["refunded_cents"] > 0]
                paid = sale["paid_cents"]
            return self._create_invoice(
                "standard", job_id, retail_sale_id, customer_id, 0,
                gross, currency, lines, paid, notes)

    def _create_invoice(self, kind, job_id, retail_sale_id,
                        customer_id, parent_id, gross, currency,
                        lines, paid, notes):
        vat_bps = self._setting_int("vat_bps")
        net, vat = d.vat_split(gross, vat_bps)
        number = f"INV-{self.store.next_sequence('invoice'):06d}"
        invoice_id = self.store.insert("invoices", {
            "number": number, "kind": kind, "job_id": job_id or 0,
            "retail_sale_id": retail_sale_id or 0,
            "customer_id": customer_id or 0,
            "parent_invoice_id": parent_id or 0,
            "status": "paid" if paid >= gross and gross >= 0
            else "open",
            "currency": currency, "vat_bps": vat_bps,
            "net_cents": net, "vat_cents": vat, "gross_cents": gross,
            "issued_on": self.today().isoformat(),
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp()})
        for description, quantity, unit_price, line_total in lines:
            self.store.insert("invoice_lines", {
                "invoice_id": invoice_id,
                "description": description, "quantity": quantity,
                "unit_price_cents": unit_price,
                "line_total_cents": line_total})
        return self.invoice_detail(invoice_id)

    def supplementary_invoice(self, parent_invoice_id, amount_cents,
                              description, kind="supplementary"):
        amount = d.require_money(amount_cents, "amount_cents",
                                 allow_zero=False)
        kind = d.require_enum(kind, "kind",
                              ("supplementary", "credit"))
        description = d.require_text(description, "description", 300)
        with self.store.transaction():
            parent = self._get("invoices", parent_invoice_id,
                               "invoice")
            if parent["status"] == "void":
                raise ConflictError(
                    "cannot supplement a void invoice")
            if parent["kind"] != "standard":
                raise ConflictError(
                    "supplementary/credit invoices attach to the "
                    "standard invoice, not to another "
                    "supplementary/credit invoice")
            siblings = [i for i in self.store.find(
                "invoices", parent_invoice_id=parent_invoice_id)
                if i["status"] != "void"]
            if kind == "credit":
                credited = -sum(i["gross_cents"] for i in siblings
                                if i["kind"] == "credit")
                if credited + amount > parent["gross_cents"]:
                    raise ConflictError(
                        "cumulative credit cannot exceed the "
                        f"parent invoice gross "
                        f"({parent['gross_cents']} cents)")
            else:
                supplemented = sum(
                    i["gross_cents"] for i in siblings
                    if i["kind"] == "supplementary")
                if supplemented + amount > parent["gross_cents"]:
                    raise ConflictError(
                        "cumulative supplementary invoices cannot "
                        "exceed the parent invoice gross "
                        f"({parent['gross_cents']} cents); issue "
                        "a new standard invoice for larger work")
            gross = amount if kind == "supplementary" else -amount
            return self._create_invoice(
                kind, parent["job_id"], parent["retail_sale_id"],
                parent["customer_id"], parent_invoice_id, gross,
                parent["currency"],
                [(description, 1, gross, gross)], 0, "")

    def void_invoice(self, invoice_id, reason=""):
        with self.store.transaction():
            invoice = self._get("invoices", invoice_id, "invoice")
            if invoice["status"] == "void":
                raise ConflictError("invoice is already void")
            if invoice["status"] == "paid":
                raise ConflictError(
                    "a paid invoice cannot be voided; issue a "
                    "credit invoice instead")
            self.store.update("invoices", invoice_id, {
                "status": "void",
                "notes": (invoice["notes"] + " " + d.optional_text(
                    reason, "reason")).strip()})
            self.store.retire_identifier("invoice_number",
                                         invoice["number"])
            return self.invoice_detail(invoice_id)

    def _sync_invoice_status(self, job_id):
        detail = self.job_detail(job_id)
        for invoice in self.store.find("invoices", job_id=job_id):
            if invoice["kind"] == "standard" and \
                    invoice["status"] != "void":
                status = "paid" if detail["balance_cents"] <= 0 \
                    else "open"
                if status != invoice["status"]:
                    self.store.update("invoices", invoice["id"],
                                      {"status": status})

    def invoice_detail(self, invoice_id):
        invoice = self._get("invoices", invoice_id, "invoice")
        detail = dict(invoice)
        detail["lines"] = self.store.find("invoice_lines",
                                          invoice_id=invoice_id)
        return detail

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

    # -- claims --------------------------------------------------------------------
    def claim_cap(self, job):
        multiplier = self._setting_int("claim_cap_multiplier")
        return max(multiplier * job["total_cents"],
                   job["declared_value_cents"])

    def add_claim(self, job_id, claimed_cents, kind="damage",
                  description=""):
        claimed = d.require_money(claimed_cents, "claimed_cents",
                                  allow_zero=False)
        kind = d.require_enum(kind, "kind", d.CLAIM_KINDS)
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] == "cancelled":
                raise ConflictError(
                    "claims cannot be added to a cancelled job")
            existing = self.store.find("claims", job_id=job_id)
            # The cap is frozen by the first claim on the job;
            # later declared-value/total edits cannot multiply it.
            cap = min(c["cap_cents"] for c in existing) \
                if existing else self.claim_cap(job)
            claim_id = self.store.insert("claims", {
                "job_id": job_id, "kind": kind, "status": "open",
                "currency": job["currency"],
                "claimed_cents": claimed, "approved_cents": 0,
                "paid_cents": 0, "cap_cents": cap,
                "description": d.optional_text(description,
                                               "description"),
                "created_at": self._stamp(), "resolved_at": ""})
            return self._get("claims", claim_id, "claim")

    def set_claim_status(self, claim_id, status,
                         approved_cents=None):
        status = d.require_enum(status, "status", d.CLAIM_STATUSES)
        with self.store.transaction():
            claim = self._get("claims", claim_id, "claim")
            transitions = {"open": ("investigating", "approved",
                                    "rejected"),
                           "investigating": ("approved", "rejected"),
                           "approved": (), "rejected": (),
                           "paid": ()}
            if status not in transitions[claim["status"]]:
                raise ConflictError(
                    f"claim cannot go from {claim['status']} to "
                    f"{status}")
            updates = {"status": status}
            if status == "approved":
                approved = claim["claimed_cents"] \
                    if approved_cents is None else d.require_money(
                        approved_cents, "approved_cents",
                        allow_zero=False)
                if approved > claim["claimed_cents"]:
                    raise ValidationError(
                        "approved amount cannot exceed the claimed "
                        "amount")
                # Aggregate cap per job: splitting one loss into
                # several claims cannot multiply the cap.
                siblings = self.store.find(
                    "claims", job_id=claim["job_id"])
                if self.get_job(claim["job_id"])["status"] == \
                        "cancelled":
                    raise ConflictError(
                        "claims on a cancelled job cannot be "
                        "approved")
                others = sum(c["approved_cents"] for c in siblings
                             if c["id"] != claim_id
                             and c["status"] in ("approved", "paid"))
                frozen_cap = min(c["cap_cents"] for c in siblings)
                if others + approved > frozen_cap:
                    raise ConflictError(
                        "aggregate approved claims would exceed "
                        "the liability cap for this job")
                updates["approved_cents"] = approved
            if status in ("approved", "rejected"):
                updates["resolved_at"] = self._stamp()
            self.store.update("claims", claim_id, updates)
            return self._get("claims", claim_id, "claim")

    def pay_claim(self, claim_id, amount_cents=None, method="cash",
                  reference=""):
        method = d.require_enum(method, "method", d.PAYOUT_METHODS)
        with self.store.transaction():
            claim = self._get("claims", claim_id, "claim")
            if claim["status"] != "approved":
                raise ConflictError(
                    "only approved claims can be paid")
            remaining = claim["approved_cents"] \
                - claim["paid_cents"]
            amount = remaining if amount_cents is None else \
                d.require_money(amount_cents, "amount_cents",
                                allow_zero=False)
            if amount > remaining:
                raise ConflictError(
                    "claim payment exceeds the approved amount")
            self.store.insert("payouts", {
                "kind": "claim", "claim_id": claim_id,
                "gift_card_id": 0, "amount_cents": amount,
                "method": method, "currency": claim["currency"],
                "reference": d.optional_text(reference, "reference"),
                "created_at": self._stamp()})
            paid = claim["paid_cents"] + amount
            self.store.update("claims", claim_id, {
                "paid_cents": paid,
                "status": "paid" if paid == claim["approved_cents"]
                else "approved"})
            return self._get("claims", claim_id, "claim")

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

    # -- expenses ------------------------------------------------------------------
    def add_expense(self, category, description, amount_cents,
                    currency="", spent_on="", notes=""):
        category = d.require_enum(category, "category",
                                  d.EXPENSE_CATEGORIES)
        description = d.require_text(description, "description", 300)
        amount = d.require_money(amount_cents, "amount_cents",
                                 allow_zero=False)
        currency = d.validate_currency(
            currency or self.store.setting("currency", "USD"))
        spent_on = _optional_date(spent_on, "spent_on") or \
            self.today().isoformat()
        with self.store.transaction():
            eid = self.store.insert("expenses", {
                "category": category, "description": description,
                "amount_cents": amount, "currency": currency,
                "spent_on": spent_on,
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
        """Soft delete: the row stays as an audit trail."""
        with self.store.transaction():
            expense = self._get("expenses", expense_id, "expense")
            if expense["deleted_at"]:
                raise ConflictError("expense is already deleted")
            self.store.update("expenses", expense_id,
                              {"deleted_at": self._stamp()})
            return self._get("expenses", expense_id, "expense")

    # -- assignments / shifts / payroll ---------------------------------------------
    def assign_job(self, job_id, staff_id, stage="other", notes=""):
        stage = d.require_enum(stage, "stage", d.ASSIGNMENT_STAGES)
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in (
                    "received", "assessed", "scheduled",
                    "dispatched", "on_site", "in_progress",
                    "quality_check"):
                raise ConflictError(
                    "assignments only attach to live, pre-ready "
                    "jobs")
            member = self._active("staff", staff_id, "staff")
            clash = [a for a in self.store.find(
                "assignments", job_id=job_id, staff_id=staff_id,
                stage=stage)
                if a["status"] in ("assigned", "in_progress")]
            if clash:
                raise ConflictError(
                    "that stage is already assigned to this person")
            aid = self.store.insert("assignments", {
                "job_id": job_id, "staff_id": staff_id,
                "stage": stage, "status": "assigned",
                "piece_rate_bps": member["piece_rate_bps"],
                "started_at": "", "finished_at": "", "minutes": 0,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            return self._get("assignments", aid, "assignment")

    def start_assignment(self, assignment_id, at=""):
        with self.store.transaction():
            assignment = self._get("assignments", assignment_id,
                                   "assignment")
            if assignment["status"] != "assigned":
                raise ConflictError(
                    f"assignment is {assignment['status']}")
            moment = d.parse_timestamp(at, "at", self.shop_tz()) \
                if at else self.now()
            if moment.date() > self.today():
                raise ValidationError(
                    "an assignment cannot start in the future")
            job = self.get_job(assignment["job_id"])
            if moment.date().isoformat() < job["intake_on"]:
                raise ValidationError(
                    "an assignment cannot start before the job "
                    "was taken in")
            self.store.update("assignments", assignment_id, {
                "status": "in_progress",
                "started_at": d.iso_z(moment)})
            return self._get("assignments", assignment_id,
                             "assignment")

    def finish_assignment(self, assignment_id, at=""):
        with self.store.transaction():
            assignment = self._get("assignments", assignment_id,
                                   "assignment")
            if assignment["status"] != "in_progress":
                raise ConflictError(
                    "only an in-progress assignment can finish")
            moment = d.parse_timestamp(at, "at", self.shop_tz()) \
                if at else self.now()
            if moment.date() > self.today():
                raise ValidationError(
                    "an assignment cannot finish in the future")
            if self.get_job(assignment["job_id"])["status"] in \
                    d.TERMINAL_JOB_STATUSES:
                raise ConflictError(
                    "the job is finished; its assignments are "
                    "frozen")
            started = d.parse_timestamp(assignment["started_at"])
            minutes = int((moment - started).total_seconds() // 60)
            if minutes < 0:
                raise ValidationError(
                    "finish time is before the start time")
            if minutes > 24 * 60:
                raise ValidationError(
                    "an assignment cannot span more than 24 hours "
                    "of recorded work")
            self.store.update("assignments", assignment_id, {
                "status": "done", "finished_at": d.iso_z(moment),
                "minutes": minutes})
            return self._get("assignments", assignment_id,
                             "assignment")

    def cancel_assignment(self, assignment_id):
        with self.store.transaction():
            assignment = self._get("assignments", assignment_id,
                                   "assignment")
            if assignment["status"] not in ("assigned",
                                            "in_progress"):
                raise ConflictError(
                    f"assignment is {assignment['status']}")
            self.store.update("assignments", assignment_id,
                              {"status": "cancelled"})
            return self._get("assignments", assignment_id,
                             "assignment")

    def list_assignments(self, job_id=0, staff_id=0, status=""):
        rows = self.store.all("assignments")
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        if staff_id:
            rows = [r for r in rows if r["staff_id"] == staff_id]
        if status:
            d.require_enum(status, "status", d.ASSIGNMENT_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        return rows

    def add_shift(self, staff_id, starts_at, ends_at, notes=""):
        start = d.parse_timestamp(starts_at, "starts_at",
                                  self.shop_tz())
        end = d.parse_timestamp(ends_at, "ends_at", self.shop_tz())
        minutes = int((end - start).total_seconds() // 60)
        if minutes <= 0:
            raise ValidationError("shift must end after it starts")
        if minutes > 24 * 60:
            raise ValidationError("a shift cannot exceed 24 hours")
        if start.date() > self.today():
            raise ValidationError(
                "a shift cannot be recorded in the future")
        with self.store.transaction():
            member = self._active("staff", staff_id, "staff")
            for other in self.store.find("shifts",
                                         staff_id=staff_id):
                if other["deleted_at"]:
                    continue
                other_start = d.parse_timestamp(other["starts_at"])
                other_end = d.parse_timestamp(other["ends_at"])
                if start < other_end and other_start < end:
                    raise ConflictError(
                        "shift overlaps an existing shift")
            sid = self.store.insert("shifts", {
                "staff_id": staff_id, "starts_at": d.iso_z(start),
                "ends_at": d.iso_z(end), "minutes": minutes,
                "hourly_rate_cents": member["hourly_rate_cents"],
                "currency": self.store.setting("currency", "USD"),
                "notes": d.optional_text(notes, "notes"),
                "deleted_at": "", "created_at": self._stamp()})
            return self._get("shifts", sid, "shift")

    def list_shifts(self, staff_id=0):
        rows = [r for r in self.store.all("shifts")
                if not r["deleted_at"]]
        return [r for r in rows if r["staff_id"] == staff_id] \
            if staff_id else rows

    def delete_shift(self, shift_id):
        """Soft delete: the row stays as an audit trail."""
        with self.store.transaction():
            shift = self._get("shifts", shift_id, "shift")
            if shift["deleted_at"]:
                raise ConflictError("shift is already deleted")
            self.store.update("shifts", shift_id,
                              {"deleted_at": self._stamp()})
            return self._get("shifts", shift_id, "shift")

    def payroll(self, staff_id, date_from="", date_to=""):
        """Hourly + piece + commission, grouped by currency.

        Every rate is snapshotted when the work/money happens:
        hourly rate and currency on the shift, piece rate on the
        assignment, commission rate on the payment. A raise never
        rewrites past payroll. Commission is on money this person
        collected net of refunds; gift-card sales are excluded
        (the money is a liability until redeemed, and redemption
        payments count), as are account settlements (the charge
        already counted). Future-dated and soft-deleted records
        never pay.
        """
        member = self._get("staff", staff_id, "staff")
        start = d.parse_date(date_from) if date_from else None
        end = d.parse_date(date_to) if date_to else None
        today = self.today()

        def in_range(day):
            return day <= today and \
                (start is None or day >= start) and \
                (end is None or day <= end)

        shop_currency = self.store.setting("currency", "USD")
        shifts = [s for s in self.store.find("shifts",
                                             staff_id=staff_id)
                  if not s["deleted_at"] and in_range(
                      d.parse_timestamp(s["starts_at"]).date())]
        hourly_by_currency = {}
        for shift in shifts:
            cur = shift["currency"] or shop_currency
            hourly_by_currency[cur] = hourly_by_currency.get(
                cur, 0) + shift["minutes"] \
                * shift["hourly_rate_cents"] // 60
        piece_by_currency = {}
        done = [a for a in self.store.find("assignments",
                                           staff_id=staff_id,
                                           status="done")
                if a["finished_at"] and in_range(
                    d.parse_timestamp(a["finished_at"]).date())]
        for assignment in done:
            job = self.get_job(assignment["job_id"])
            piece = d.bps_of(job["subtotal_cents"],
                             assignment["piece_rate_bps"])
            piece_by_currency[job["currency"]] = \
                piece_by_currency.get(job["currency"], 0) + piece
        collected_by_currency = {}
        commission_by_currency = {}
        for payment in self.store.find("payments",
                                       staff_id=staff_id):
            if payment["kind"] in ("account_settlement",
                                   "gift_card_sale"):
                continue
            if not in_range(d.parse_timestamp(
                    payment["created_at"]).date()):
                continue
            refunded = sum(r["amount_cents"] for r in
                           self.store.find(
                               "refunds", payment_id=payment["id"]))
            net = payment["amount_cents"] - refunded
            cur = payment["currency"]
            collected_by_currency[cur] = \
                collected_by_currency.get(cur, 0) + net
            rate = payment["commission_bps"]
            if rate < 0:  # legacy row, not snapshotted
                rate = member["commission_bps"]
            commission_by_currency[cur] = \
                commission_by_currency.get(cur, 0) + \
                d.bps_of(max(net, 0), rate)
        totals = {}
        for cur in set(piece_by_currency) | \
                set(commission_by_currency) | \
                set(hourly_by_currency) | {shop_currency}:
            totals[cur] = piece_by_currency.get(cur, 0) \
                + commission_by_currency.get(cur, 0) \
                + hourly_by_currency.get(cur, 0)
        return {"staff_id": staff_id, "name": member["name"],
                "shifts": len(shifts),
                "shift_minutes": sum(s["minutes"] for s in shifts),
                "hourly_cents": hourly_by_currency.get(
                    shop_currency, 0),
                "hourly_currency": shop_currency,
                "hourly_by_currency": hourly_by_currency,
                "assignments_done": len(done),
                "piece_by_currency": piece_by_currency,
                "collected_by_currency": collected_by_currency,
                "commission_by_currency": commission_by_currency,
                "total_by_currency": totals}

    # -- demo data ---------------------------------------------------------------------
    def seed_demo(self, data):
        """Seed the demo shop idempotently (natural keys)."""
        if not isinstance(data, dict):
            raise ValidationError("demo data must be an object")
        created = {"customers": 0, "staff": 0, "services": 0,
                   "inventory": 0, "master_systems": 0, "jobs": 0}
        with self.store.transaction():
            if data.get("settings"):
                self.update_settings(**data["settings"])
            customer_ids = {}
            for entry in data.get("customers", []):
                existing = [c for c in self.list_customers(
                    active_only=False)
                    if c["name"] == entry["name"]]
                if existing:
                    customer_ids[entry["name"]] = existing[0]["id"]
                    continue
                customer = self.add_customer(**entry)
                customer_ids[entry["name"]] = customer["id"]
                created["customers"] += 1
            for entry in data.get("staff", []):
                if any(s["name"] == entry["name"]
                       for s in self.list_staff(active_only=False)):
                    continue
                self.add_staff(**entry)
                created["staff"] += 1
            for entry in data.get("services", []):
                if self.store.find_one(
                        "service_catalog",
                        code=entry["code"].upper()):
                    continue
                self.add_service(**entry)
                created["services"] += 1
            for entry in data.get("inventory", []):
                if self.store.find_one(
                        "inventory_items",
                        sku=entry["sku"].upper()):
                    continue
                self.add_inventory_item(**entry)
                created["inventory"] += 1
            system_ids = {}
            for entry in data.get("master_systems", []):
                entry = dict(entry)
                customer_name = entry.pop("customer_name", "")
                existing = self.store.find_one(
                    "master_systems", code=entry["code"].upper())
                if existing:
                    system_ids[entry["code"]] = existing["id"]
                    continue
                if customer_name:
                    entry["customer_id"] = customer_ids[
                        customer_name]
                system = self.add_master_system(**entry)
                system_ids[entry["code"]] = system["id"]
                created["master_systems"] += 1
            for entry in data.get("jobs", []):
                entry = dict(entry)
                customer_name = entry.pop("customer_name")
                system_code = entry.pop("master_system_code", "")
                marker = entry.pop("demo_marker", "")
                if marker and any(
                        marker in j["notes"]
                        for j in self.store.all("jobs")):
                    continue
                if system_code:
                    entry["master_system_id"] = system_ids[
                        system_code]
                entry["notes"] = (entry.get("notes", "") + " "
                                  + marker).strip()
                self.create_job(customer_ids[customer_name],
                                **entry)
                created["jobs"] += 1
        return {"seeded": created,
                "already_present": not any(created.values())}


def _exact_shares(weights, total):
    """Split total proportionally to weights, largest remainder,
    so the shares sum exactly to total (no flooring loss)."""
    weight_sum = sum(weights)
    if not weight_sum or not total:
        return [0] * len(weights)
    shares = [w * total // weight_sum for w in weights]
    remainders = sorted(
        range(len(weights)),
        key=lambda i: (-(weights[i] * total % weight_sum), i))
    for i in remainders[:total - sum(shares)]:
        shares[i] += 1
    return shares


def _validate_setting(key, value):
    return d.validate_setting_value(key, value)


def _optional_date(value, field):
    if value in ("", None):
        return ""
    return d.parse_date(value, field).isoformat()


def _group_sum(rows, key_field, amount_field):
    grouped = {}
    for row in rows:
        grouped[row[key_field]] = grouped.get(row[key_field], 0) \
            + row[amount_field]
    return grouped


def _mask_code(record):
    # List/add output never shows a code value, restricted or not;
    # reveal_code_record (role-checked, logged) is the only route.
    masked = dict(record)
    masked["code_value"] = "********"
    return masked
