"""JewelDesk Pro service layer: every business operation.

All mutations run in one BEGIN IMMEDIATE transaction on the store,
so a rejected operation leaves no half-written records. Money is
integer cents everywhere; currencies are never mixed or converted.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from . import domain as d
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


class JewelService:
    def __init__(self, db_path="jeweldesk.db", clock=None):
        self.store = Store(db_path)
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def close(self):
        self.store.close()

    def now(self):
        moment = self._clock()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc)

    def today(self):
        return self.now().astimezone(self.shop_tz()).date()

    def _stamp(self):
        return self.now().isoformat()

    def shop_tz(self):
        return d.shop_timezone(self.store.setting("timezone", "UTC"))

    # -- settings -----------------------------------------------------
    def settings(self):
        out = {}
        for row in self.store.all("settings"):
            if row["key"] not in ("app", "schema_version"):
                out[row["key"]] = row["value"]
        return out

    def _setting_int(self, key):
        try:
            return int(self.store.setting(key, d.DEFAULT_SETTINGS[key]))
        except ValueError:
            raise ValidationError(f"setting {key} is not a number")

    def update_settings(self, **values):
        d.check_no_unknown(values, set(d.DEFAULT_SETTINGS), "settings")
        cleaned = {}
        for key, value in values.items():
            cleaned[key] = _validate_setting(key, value)
        with self.store.transaction():
            if "currency" in cleaned and cleaned["currency"] != \
                    self.store.setting("currency", "USD"):
                # On-account balances are denominated in the shop
                # currency; changing it under an outstanding
                # balance would silently redenominate the debt.
                if any(c["account_balance_cents"] for c in
                       self.store.all("customers")):
                    raise ConflictError(
                        "cannot change the shop currency while "
                        "customers have on-account balances")
            for key, value in cleaned.items():
                self.store.set_setting(key, value)
        return self.settings()

    # -- helpers --------------------------------------------------------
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

    def _release_refunded_idempotency(self, key, operation):
        """Free an idempotency key whose payment was refunded
        in full, so a refunded deposit can be collected again
        with the same key instead of replaying money that is
        no longer held."""
        if not key:
            return
        existing = self.store.find_one("idempotency_keys",
                                       key=key)
        if not existing or existing["operation"] != operation:
            return
        payment = self.store.get("payments",
                                 existing["result_id"])
        if not payment:
            return
        refunded = sum(r["amount_cents"] for r in self.store.find(
            "refunds", payment_id=payment["id"]))
        if refunded >= payment["amount_cents"]:
            self.store.delete("idempotency_keys", existing["id"])

    def _idempotent(self, key, operation, fingerprint, create):
        """Run create() once per key; replay returns the first result.

        Must be called inside a transaction. A key reused with a
        different fingerprint is a conflict, never a second charge.
        """
        if not key:
            return create()
        key = d.require_text(key, "idempotency_key", max_len=128)
        existing = self.store.find_one("idempotency_keys", key=key)
        if existing:
            if existing["operation"] != operation or \
                    existing["fingerprint"] != fingerprint:
                raise ConflictError(
                    "idempotency_key already used for a different "
                    "operation")
            return existing["result_id"]
        result_id = create()
        self.store.insert("idempotency_keys", {
            "key": key, "operation": operation,
            "fingerprint": fingerprint, "result_id": result_id,
            "created_at": self._stamp()})
        return result_id

    def _idempotent_replay(self, key, operation, fingerprint):
        """Result id of an already-recorded idempotent call, or
        None. A replay must return the original result even
        when the world has since moved on (job advanced,
        stock already returned), so callers check this before
        state guards that only apply to a fresh call. A key
        reused with a different fingerprint is a conflict."""
        if not key:
            return None
        key = d.require_text(key, "idempotency_key", max_len=128)
        existing = self.store.find_one("idempotency_keys",
                                       key=key)
        if existing is None:
            return None
        if existing["operation"] != operation or \
                existing["fingerprint"] != fingerprint:
            raise ConflictError(
                "idempotency_key already used for a different "
                "operation")
        return existing["result_id"]

    @staticmethod
    def _fingerprint(*parts):
        raw = json.dumps(parts, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()

    def _shop_currency(self):
        return self.store.setting("currency", "USD")

    def _require_account_currency(self, currency):
        """On-account balances are a single scalar denominated in
        the shop currency, so a foreign-currency job/sale can
        never be charged to account (no silent 1:1 conversion)."""
        if currency != self._shop_currency():
            raise ConflictError(
                f"on-account charges are only available in the "
                f"shop currency ({self._shop_currency()}); this "
                f"charge is in {currency}")

    def _check_marks_unique(self, identifying_marks, exclude_id=0):
        wanted = d.normalize_marks(identifying_marks)
        if not wanted:
            return
        for row in self.store.all("pieces"):
            if row["id"] == exclude_id or not row["active"]:
                continue
            if d.normalize_marks(row["identifying_marks"]) == wanted:
                raise ConflictError(
                    "another active piece carries these identifying "
                    "marking")

    def _open_jobs_for_piece(self, piece_id):
        return [j for j in self.store.find("jobs", piece_id=piece_id)
                if j["status"] in d.ACTIVE_JOB_STATUSES]

    def _net_deposits(self, job_id):
        """Deposits actually held: deposit payments minus refunds
        of those payments. A refunded deposit opens no gate and
        can be collected again."""
        deposit_ids = {p["id"] for p in self.store.find(
            "payments", job_id=job_id) if p["kind"] == "deposit"}
        gross = sum(p["amount_cents"] for p in self.store.find(
            "payments", job_id=job_id) if p["kind"] == "deposit")
        refunded = sum(r["amount_cents"] for r in self.store.find(
            "refunds", job_id=job_id)
            if r["payment_id"] in deposit_ids)
        return gross - refunded

    # -- customers ------------------------------------------------------
    def add_customer(self, name, phone="", email="", address="",
                     source="walk_in", credit_limit_cents=0,
                     notes=""):
        name = d.require_text(name, "name", max_len=200)
        phone = d.validate_phone(phone)
        email = d.validate_email(email)
        if not phone and not email:
            raise ValidationError(
                "customer needs a phone number or an email address")
        d.require_enum(source, "source", d.CUSTOMER_SOURCES)
        d.require_cents(credit_limit_cents, "credit_limit_cents")
        with self.store.transaction():
            self._check_contact_unique(phone, email)
            cid = self.store.insert("customers", {
                "name": name, "phone": phone, "email": email,
                "address": d.optional_text(address, "address"),
                "source": source,
                "credit_limit_cents": credit_limit_cents,
                "account_balance_cents": 0,
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp()})
            return self._get("customers", cid, "customer")

    def _check_contact_unique(self, phone, email, exclude_id=0):
        for row in self.store.all("customers"):
            if row["id"] == exclude_id or not row["active"]:
                continue
            if email and row["email"].lower() == email.lower():
                raise ConflictError(
                    "another active customer uses this email")
            if phone and d.phones_match(row["phone"], phone):
                raise ConflictError(
                    "another active customer uses this phone")

    def update_customer(self, customer_id, **fields):
        allowed = {"name", "phone", "email", "address", "source",
                   "credit_limit_cents", "notes"}
        d.check_no_unknown(fields, allowed, "customer fields")
        with self.store.transaction():
            row = self._get("customers", customer_id, "customer")
            out = {}
            if "name" in fields:
                out["name"] = d.require_text(fields["name"], "name",
                                             max_len=200)
            if "phone" in fields:
                out["phone"] = d.validate_phone(fields["phone"])
            if "email" in fields:
                out["email"] = d.validate_email(fields["email"])
            if "address" in fields:
                out["address"] = d.optional_text(fields["address"],
                                                 "address")
            if "source" in fields:
                out["source"] = d.require_enum(
                    fields["source"], "source", d.CUSTOMER_SOURCES)
            if "credit_limit_cents" in fields:
                out["credit_limit_cents"] = d.require_cents(
                    fields["credit_limit_cents"], "credit_limit_cents")
                if out["credit_limit_cents"] < \
                        row["account_balance_cents"]:
                    raise ConflictError(
                        "credit limit cannot drop below the current "
                        "account balance")
            if "notes" in fields:
                out["notes"] = d.optional_text(fields["notes"], "notes")
            phone = out.get("phone", row["phone"])
            email = out.get("email", row["email"])
            if not phone and not email:
                raise ValidationError(
                    "customer needs a phone number or an email address")
            self._check_contact_unique(phone, email,
                                       exclude_id=customer_id)
            self.store.update("customers", customer_id, out)
            return self._get("customers", customer_id, "customer")

    def deactivate_customer(self, customer_id):
        with self.store.transaction():
            row = self._get("customers", customer_id, "customer")
            if row["account_balance_cents"] > 0:
                raise ConflictError(
                    "customer has an outstanding account balance")
            open_jobs = [j for j in self.store.find(
                "jobs", customer_id=customer_id)
                if j["status"] in d.ACTIVE_JOB_STATUSES]
            if open_jobs:
                raise ConflictError(
                    "customer has open repair jobs")
            self.store.update("customers", customer_id, {"active": 0})
            return self._get("customers", customer_id, "customer")

    def reactivate_customer(self, customer_id):
        with self.store.transaction():
            row = self._get("customers", customer_id, "customer")
            self._check_contact_unique(row["phone"], row["email"],
                                       exclude_id=customer_id)
            self.store.update("customers", customer_id, {"active": 1})
            return self._get("customers", customer_id, "customer")

    def get_customer(self, customer_id):
        return self._get("customers", customer_id, "customer")

    def list_customers(self, active_only=True, search=""):
        rows = self.store.all("customers")
        if active_only:
            rows = [r for r in rows if r["active"]]
        if search:
            needle = str(search).lower()
            rows = [r for r in rows if needle in r["name"].lower()
                    or needle in r["email"].lower()
                    or needle in r["phone"]]
        return rows

    def customer_statement(self, customer_id):
        customer = self.get_customer(customer_id)
        jobs = [self.job_detail(j["id"]) for j in self.store.find(
            "jobs", customer_id=customer_id)]
        sales = [self.retail_sale_detail(s["id"]) for s in
                 self.store.find("retail_sales",
                                 customer_id=customer_id)]
        pieces = self.list_pieces(customer_id=customer_id,
                                  active_only=False)
        return {"customer": customer, "jobs": jobs,
                "retail_sales": sales, "pieces": pieces,
                "account_balance_cents":
                    customer["account_balance_cents"],
                "credit_available_cents": max(
                    0, customer["credit_limit_cents"]
                    - customer["account_balance_cents"])}

    def settle_account(self, customer_id, amount_cents, method="cash",
                       staff_id=0, reference="",
                       idempotency_key=""):
        d.require_cents(amount_cents, "amount_cents", 1)
        d.require_enum(method, "method",
                       ("cash", "card", "bank_transfer", "other"))
        with self.store.transaction():
            customer = self._active("customers", customer_id,
                                    "customer")
            fingerprint = self._fingerprint(
                "settle", customer_id, amount_cents, method,
                staff_id or 0, reference or "")
            def create():
                if amount_cents > customer["account_balance_cents"]:
                    raise ValidationError(
                        "settlement exceeds the account balance")
                commission = self._commission_snapshot(staff_id)
                pid = self.store.insert("payments", {
                    "kind": "account_settlement", "job_id": 0,
                    "retail_sale_id": 0, "customer_id": customer_id,
                    "gift_card_id": 0, "amount_cents": amount_cents,
                    "method": method,
                    "currency": self.store.setting("currency", "USD"),
                    "staff_id": staff_id or 0,
                    "reference": d.optional_text(reference,
                                                 "reference"),
                    "idempotency_key": idempotency_key or "",
                    "commission_bps": commission,
                    "created_at": self._stamp()})
                self.store.update("customers", customer_id, {
                    "account_balance_cents":
                        customer["account_balance_cents"]
                        - amount_cents})
                return pid
            pid = self._idempotent(idempotency_key, "settle_account",
                                   fingerprint, create)
            return self._get("payments", pid, "payment")

    def _commission_snapshot(self, staff_id):
        if not staff_id:
            return 0
        staff = self._active("staff", staff_id, "staff")
        return staff["commission_bps"]

    # -- staff ------------------------------------------------------------
    def add_staff(self, name, role="jeweller", email="", phone="",
                  hourly_rate_cents=0, piece_rate_bps=0,
                  commission_bps=0, certification="",
                  certification_expires_on="",
                  insurance_expires_on="", notes=""):
        name = d.require_text(name, "name", max_len=200)
        d.require_enum(role, "role", d.STAFF_ROLES)
        d.require_cents(hourly_rate_cents, "hourly_rate_cents")
        d.require_int(piece_rate_bps, "piece_rate_bps", 0, 10000)
        d.require_int(commission_bps, "commission_bps", 0, 10000)
        with self.store.transaction():
            sid = self.store.insert("staff", {
                "name": name, "role": role,
                "email": d.validate_email(email),
                "phone": d.validate_phone(phone),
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
            return self._get("staff", sid, "staff")

    def update_staff(self, staff_id, **fields):
        allowed = {"name", "role", "email", "phone",
                   "hourly_rate_cents", "piece_rate_bps",
                   "commission_bps", "certification",
                   "certification_expires_on",
                   "insurance_expires_on", "notes"}
        d.check_no_unknown(fields, allowed, "staff fields")
        with self.store.transaction():
            self._get("staff", staff_id, "staff")
            out = {}
            for key, value in fields.items():
                if key == "name":
                    out[key] = d.require_text(value, key, max_len=200)
                elif key == "role":
                    out[key] = d.require_enum(value, key, d.STAFF_ROLES)
                elif key == "email":
                    out[key] = d.validate_email(value)
                elif key == "phone":
                    out[key] = d.validate_phone(value)
                elif key == "hourly_rate_cents":
                    out[key] = d.require_cents(value, key)
                elif key in ("piece_rate_bps", "commission_bps"):
                    out[key] = d.require_int(value, key, 0, 10000)
                elif key.endswith("_on"):
                    out[key] = d.optional_date(value, key)
                else:
                    out[key] = d.optional_text(value, key)
            self.store.update("staff", staff_id, out)
            return self._get("staff", staff_id, "staff")

    def deactivate_staff(self, staff_id):
        with self.store.transaction():
            self._get("staff", staff_id, "staff")
            open_assignments = [a for a in self.store.find(
                "assignments", staff_id=staff_id)
                if a["status"] in ("assigned", "in_progress")]
            if open_assignments:
                raise ConflictError(
                    "staff member has open bench assignments")
            self.store.update("staff", staff_id, {"active": 0})
            return self._get("staff", staff_id, "staff")

    def get_staff(self, staff_id):
        return self._get("staff", staff_id, "staff")

    def list_staff(self, active_only=True):
        rows = self.store.all("staff")
        return [r for r in rows if r["active"]] if active_only else rows

    def staff_expiry_warnings(self, as_of=None):
        day = d.parse_date(as_of) if as_of else self.today()
        horizon = self._setting_int("insurance_warn_days")
        warnings = []
        for member in self.list_staff(active_only=True):
            for field, label in (
                    ("certification_expires_on", "certification"),
                    ("insurance_expires_on", "insurance")):
                if member[field]:
                    expires = d.parse_date(member[field])
                    days = (expires - day).days
                    if days <= horizon:
                        warnings.append({
                            "staff_id": member["id"],
                            "staff_name": member["name"],
                            "kind": label,
                            "expires_on": member[field],
                            "days_remaining": days,
                            "expired": days < 0})
        return sorted(warnings, key=lambda w: w["days_remaining"])

    # -- service catalog ----------------------------------------------------
    def add_service(self, code, name, category="other", unit="job",
                    price_cents=0, turnaround_days=0, notes=""):
        code = d.validate_code(code)
        name = d.require_text(name, "name", max_len=200)
        d.require_enum(category, "category", d.SERVICE_CATEGORIES)
        d.require_enum(unit, "unit", d.PRICE_UNITS)
        d.require_cents(price_cents, "price_cents")
        d.require_int(turnaround_days, "turnaround_days", 0, 3650)
        with self.store.transaction():
            if self.store.find_one("service_catalog", code=code):
                raise ConflictError(f"service code {code} already exists")
            sid = self.store.insert("service_catalog", {
                "code": code, "name": name, "category": category,
                "unit": unit, "price_cents": price_cents,
                "turnaround_days": turnaround_days,
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp()})
            return self._get("service_catalog", sid, "service")

    def update_service(self, service_id, **fields):
        allowed = {"name", "category", "unit", "price_cents",
                   "turnaround_days", "notes"}
        d.check_no_unknown(fields, allowed, "service fields")
        with self.store.transaction():
            self._get("service_catalog", service_id, "service")
            out = {}
            for key, value in fields.items():
                if key == "name":
                    out[key] = d.require_text(value, key, max_len=200)
                elif key == "category":
                    out[key] = d.require_enum(value, key,
                                              d.SERVICE_CATEGORIES)
                elif key == "unit":
                    out[key] = d.require_enum(value, key, d.PRICE_UNITS)
                elif key == "price_cents":
                    out[key] = d.require_cents(value, key)
                elif key == "turnaround_days":
                    out[key] = d.require_int(value, key, 0, 3650)
                else:
                    out[key] = d.optional_text(value, key)
            self.store.update("service_catalog", service_id, out)
            return self._get("service_catalog", service_id, "service")

    def deactivate_service(self, service_id):
        with self.store.transaction():
            self._get("service_catalog", service_id, "service")
            self.store.update("service_catalog", service_id,
                              {"active": 0})
            return self._get("service_catalog", service_id, "service")

    def get_service(self, service_id):
        return self._get("service_catalog", service_id, "service")

    def get_service_by_code(self, code):
        row = self.store.find_one("service_catalog", code=code)
        if row is None:
            raise NotFoundError(f"service {code} not found")
        return row

    def list_services(self, active_only=True):
        rows = self.store.all("service_catalog")
        return [r for r in rows if r["active"]] if active_only else rows

    # -- materials inventory ------------------------------------------------------
    def add_inventory_item(self, sku, name, category="other",
                           unit="piece", quantity=0, reorder_level=0,
                           cost_cents=0, retail_price_cents=0,
                           supplier="", notes="", metal_type="",
                           purity="", stone_type="",
                           carat_hundredths=0):
        sku = d.validate_code(sku, "sku")
        name = d.require_text(name, "name", max_len=200)
        d.require_enum(category, "category", d.INVENTORY_CATEGORIES)
        d.require_enum(unit, "unit", d.INVENTORY_UNITS)
        d.require_int(quantity, "quantity", 0, d.MAX_QUANTITY)
        d.require_int(reorder_level, "reorder_level", 0, d.MAX_QUANTITY)
        d.require_cents(cost_cents, "cost_cents")
        d.require_cents(retail_price_cents, "retail_price_cents")
        if metal_type:
            d.require_enum(metal_type, "metal_type", d.METAL_TYPES)
            purity = d.validate_purity(metal_type, purity)
        elif purity:
            raise ValidationError(
                "purity requires a metal_type")
        if stone_type:
            d.require_enum(stone_type, "stone_type", d.STONE_TYPES)
        d.require_int(carat_hundredths, "carat_hundredths", 0,
                      d.MAX_CARAT_HUNDREDTHS)
        with self.store.transaction():
            if self.store.find_one("inventory_items", sku=sku):
                raise ConflictError(f"sku {sku} already exists")
            iid = self.store.insert("inventory_items", {
                "sku": sku, "name": name, "category": category,
                "unit": unit, "quantity": quantity,
                "reorder_level": reorder_level,
                "cost_cents": cost_cents,
                "retail_price_cents": retail_price_cents,
                "supplier": d.optional_text(supplier, "supplier"),
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp(),
                "metal_type": metal_type, "purity": purity,
                "stone_type": stone_type,
                "carat_hundredths": carat_hundredths})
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
                   "notes", "metal_type", "purity", "stone_type",
                   "carat_hundredths"}
        d.check_no_unknown(fields, allowed, "inventory fields")
        with self.store.transaction():
            current = self._get("inventory_items", item_id,
                                "inventory item")
            out = {}
            for key, value in fields.items():
                if key == "metal_type":
                    out[key] = d.require_enum(
                        value, key, d.METAL_TYPES) if value else ""
                elif key == "stone_type":
                    out[key] = d.require_enum(
                        value, key, d.STONE_TYPES) if value else ""
                elif key == "carat_hundredths":
                    out[key] = d.require_int(
                        value, key, 0, d.MAX_CARAT_HUNDREDTHS)
                elif key == "name":
                    out[key] = d.require_text(value, key, max_len=200)
                elif key == "category":
                    out[key] = d.require_enum(value, key,
                                              d.INVENTORY_CATEGORIES)
                elif key == "unit":
                    out[key] = d.require_enum(value, key,
                                              d.INVENTORY_UNITS)
                elif key == "reorder_level":
                    out[key] = d.require_int(value, key, 0,
                                             d.MAX_QUANTITY)
                elif key in ("cost_cents", "retail_price_cents"):
                    out[key] = d.require_cents(value, key)
                else:
                    out[key] = d.optional_text(value, key)
            metal = out.get("metal_type", current["metal_type"])
            purity = out.get("purity", current["purity"])
            if metal:
                out["purity"] = d.validate_purity(metal, purity)
            elif purity:
                raise ValidationError(
                    "purity requires a metal_type")
            self.store.update("inventory_items", item_id, out)
            return self._get("inventory_items", item_id,
                             "inventory item")

    def deactivate_inventory_item(self, item_id):
        with self.store.transaction():
            item = self._get("inventory_items", item_id,
                             "inventory item")
            if item["quantity"] > 0:
                raise ConflictError(
                    "cannot deactivate an item with stock on hand")
            self.store.update("inventory_items", item_id,
                              {"active": 0})
            return self._get("inventory_items", item_id,
                             "inventory item")

    def get_inventory_item(self, item_id):
        return self._get("inventory_items", item_id, "inventory item")

    def get_inventory_by_sku(self, sku):
        row = self.store.find_one("inventory_items", sku=sku)
        if row is None:
            raise NotFoundError(f"inventory item {sku} not found")
        return row

    def list_inventory(self, active_only=True, low_only=False,
                       category=""):
        rows = self.store.all("inventory_items")
        if active_only:
            rows = [r for r in rows if r["active"]]
        if category:
            d.require_enum(category, "category",
                           d.INVENTORY_CATEGORIES)
            rows = [r for r in rows if r["category"] == category]
        if low_only:
            rows = [r for r in rows
                    if r["quantity"] <= r["reorder_level"]]
        return rows

    def _move_stock(self, item, delta, reason, job_id=0,
                    retail_sale_id=0, notes=""):
        new_quantity = item["quantity"] + delta
        if new_quantity < 0:
            raise ConflictError(
                f"insufficient stock of {item['sku']}: "
                f"{item['quantity']} on hand")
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
            item = self._active("inventory_items", item_id,
                                "inventory item")
            if job_id:
                job = self._get("jobs", job_id, "job")
                # Consuming/wasting stock against a job is
                # bench work: it cannot bypass the materials
                # gate by going through a generic adjustment
                # before approval/deposit. (An idempotent
                # replay of a recorded move is exempt: it
                # changes nothing.)
                fingerprint = self._fingerprint(
                    "stock", item_id, delta, reason, job_id,
                    notes or "")
                if delta < 0 and reason in ("consume", "waste") \
                        and job["status"] not in \
                        d.WORK_JOB_STATUSES and \
                        self._idempotent_replay(
                            idempotency_key, "adjust_stock",
                            fingerprint) is None:
                    raise ConflictError(
                        "materials can only be consumed while "
                        "the job is in bench work or quality "
                        "check")
            fingerprint = self._fingerprint(
                "stock", item_id, delta, reason, job_id, notes or "")
            def create():
                fresh = self._get("inventory_items", item_id,
                                  "inventory item")
                return self._move_stock(fresh, delta, reason,
                                        job_id=job_id, notes=notes)
            move_id = self._idempotent(idempotency_key, "adjust_stock",
                                       fingerprint, create)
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
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            fingerprint = self._fingerprint(
                "stock", item_id, -quantity, "consume", job_id,
                notes or "")
            replay = self._idempotent_replay(
                idempotency_key, "adjust_stock", fingerprint)
            if replay is not None:
                return self._get("stock_moves", replay,
                                 "stock move")
            if job["status"] not in d.WORK_JOB_STATUSES:
                raise ConflictError(
                    "materials can only be consumed while the "
                    "job is in bench work or quality check; "
                    "work cannot start before the estimate is "
                    "approved and the deposit collected")
        return self.adjust_stock(item_id, -quantity, "consume",
                                 job_id=job_id, notes=notes,
                                 idempotency_key=idempotency_key)

    def return_stock_to_shelf(self, item_id, quantity, job_id,
                              notes="", idempotency_key=""):
        d.require_int(quantity, "quantity", 1, d.MAX_QUANTITY)
        with self.store.transaction():
            # Idempotent replay first: the original return
            # already reduced the returnable balance, so
            # re-checking quantity first would turn a safe
            # retry into an error. Replay returns the
            # original move and changes nothing.
            fingerprint = self._fingerprint(
                "stock", item_id, quantity, "job_return",
                job_id, notes or "")
            replay = self._idempotent_replay(
                idempotency_key, "adjust_stock", fingerprint)
            if replay is not None:
                return self._get("stock_moves", replay,
                                 "stock move")
            consumed = sum(-m["delta"] for m in self.store.find(
                "stock_moves", item_id=item_id, job_id=job_id)
                if m["delta"] < 0)
            returned = sum(m["delta"] for m in self.store.find(
                "stock_moves", item_id=item_id, job_id=job_id)
                if m["reason"] == "job_return")
            if quantity > consumed - returned:
                raise ValidationError(
                    "cannot return more material than the job "
                    "consumed")
            return self.adjust_stock(
                item_id, quantity, "job_return", job_id=job_id,
                notes=notes, idempotency_key=idempotency_key)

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
                return {"item_id": item_id, "delta": 0,
                        "quantity": counted_quantity}
            move = self.adjust_stock(item_id, delta, "count",
                                     notes=notes)
            return {"item_id": item_id, "delta": delta,
                    "quantity": counted_quantity, "move": move}

    # -- pieces registry ----------------------------------------------------
    def add_piece(self, customer_id=0, piece_type="ring",
                  brand="", hallmark_year=0, metal_type="gold",
                  identifying_marks="", provenance_notes="",
                  declared_value_cents=0, currency="",
                  condition_grade="unknown", condition_report="",
                  photo_refs="", status="in_studio",
                  insurance_expires_on="", notes="", purity=None,
                  weight_mg=0, ring_size_us_x2=0, hallmark=""):
        d.require_enum(piece_type, "piece_type", d.PIECE_TYPES)
        d.require_enum(metal_type, "metal_type",
                       d.METAL_TYPES)
        d.require_enum(condition_grade, "condition_grade",
                       d.CONDITION_GRADES)
        d.require_enum(status, "status", d.PIECE_STATUSES)
        if purity is None:
            purity = {"gold": "18k", "silver": "925",
                      "platinum": "950",
                      "palladium": "950"}.get(metal_type, "")
        purity = d.validate_purity(metal_type, purity)
        d.require_int(weight_mg, "weight_mg", 0, d.MAX_WEIGHT_MG)
        d.require_int(ring_size_us_x2, "ring_size_us_x2", 0, 100)
        if ring_size_us_x2:
            d.ring_size(ring_size_us_x2)
            if piece_type != "ring":
                raise ValidationError(
                    "ring size only applies to rings")
        d.require_int(hallmark_year, "hallmark_year", 0, 2100)
        if hallmark_year and hallmark_year < 1200:
            raise ValidationError(
                "hallmark_year must be 0 (unknown) or at least 1200")
        d.require_cents(declared_value_cents, "declared_value_cents")
        currency = d.validate_currency(
            currency or self.store.setting("currency", "USD"))
        with self.store.transaction():
            if customer_id:
                self._active("customers", customer_id, "customer")
                if status == "for_sale":
                    raise ValidationError(
                        "a customer-owned piece cannot be for_sale; "
                        "transfer ownership to the studio first")
            elif status not in ("in_studio", "for_sale"):
                raise ValidationError(
                    "a studio-owned piece (no customer) must be "
                    "in_studio or for_sale")
            self._check_marks_unique(identifying_marks)
            seq = self.store.next_sequence("piece_tag")
            tag = f"JWL-{seq:06d}"
            cid = self.store.insert("pieces", {
                "tag_code": tag, "customer_id": customer_id or 0,
                "piece_type": piece_type,
                "brand": d.optional_text(brand, "brand", 200),
                "hallmark_year": hallmark_year,
                "metal_type": metal_type,
                "identifying_marks": d.optional_text(
                    identifying_marks, "identifying_marks"),
                "provenance_notes": d.optional_text(
                    provenance_notes, "provenance_notes"),
                "declared_value_cents": declared_value_cents,
                "currency": currency,
                "condition_grade": condition_grade,
                "condition_report": d.optional_text(
                    condition_report, "condition_report"),
                "photo_refs": d.validate_photo_refs(photo_refs),
                "status": status,
                "insurance_expires_on": d.optional_date(
                    insurance_expires_on, "insurance_expires_on"),
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp(),
                "purity": purity, "weight_mg": weight_mg,
                "ring_size_us_x2": ring_size_us_x2,
                "hallmark": d.optional_text(hallmark, "hallmark",
                                             100)})
            return self._get("pieces", cid, "piece")

    def update_piece(self, piece_id, **fields):
        allowed = {"piece_type", "brand", "hallmark_year",
                   "metal_type", "identifying_marks",
                   "provenance_notes", "declared_value_cents",
                   "condition_grade", "condition_report",
                   "photo_refs", "status", "insurance_expires_on",
                   "notes", "customer_id", "purity", "weight_mg",
                   "ring_size_us_x2", "hallmark"}
        d.check_no_unknown(fields, allowed, "piece fields")
        with self.store.transaction():
            piece = self._get("pieces", piece_id, "piece")
            if piece["status"] in ("sold", "disposed", "lost") \
                    and set(fields) - {"notes"}:
                raise ConflictError(
                    f"a {piece['status']} piece record is frozen")
            out = {}
            for key, value in fields.items():
                if key == "piece_type":
                    out[key] = d.require_enum(value, key,
                                              d.PIECE_TYPES)
                elif key == "metal_type":
                    out[key] = d.require_enum(value, key,
                                              d.METAL_TYPES)
                elif key == "condition_grade":
                    out[key] = d.require_enum(value, key,
                                              d.CONDITION_GRADES)
                elif key == "status":
                    out[key] = d.require_enum(value, key,
                                              d.PIECE_STATUSES)
                    if out[key] in ("sold", "disposed"):
                        raise ValidationError(
                            "sold/disposed status is set by a sale "
                            "or disposal, not directly")
                    if out[key] != piece["status"] and \
                            self._open_jobs_for_piece(piece_id):
                        raise ConflictError(
                            "cannot change the status of a piece "
                            "with an open repair job")
                    owner = fields.get("customer_id",
                                       piece["customer_id"])
                    if out[key] == "for_sale" and owner:
                        raise ConflictError(
                            "a customer-owned piece cannot be "
                            "for_sale; transfer ownership to the "
                            "studio first")
                elif key == "hallmark_year":
                    out[key] = d.require_int(value, key, 0, 2100)
                    if out[key] and out[key] < 1200:
                        raise ValidationError(
                            "hallmark_year must be 0 or at least 1200")
                elif key == "weight_mg":
                    out[key] = d.require_int(value, key, 0,
                                             d.MAX_WEIGHT_MG)
                elif key == "ring_size_us_x2":
                    out[key] = d.require_int(value, key, 0, 100)
                    if out[key]:
                        d.ring_size(out[key])
                elif key == "declared_value_cents":
                    out[key] = d.require_cents(value, key)
                elif key == "photo_refs":
                    out[key] = d.validate_photo_refs(value)
                elif key == "insurance_expires_on":
                    out[key] = d.optional_date(value, key)
                elif key == "customer_id":
                    if value:
                        self._active("customers", value, "customer")
                    open_jobs = [j for j in self.store.find(
                        "jobs", piece_id=piece_id)
                        if j["status"] in d.ACTIVE_JOB_STATUSES]
                    if open_jobs:
                        raise ConflictError(
                            "cannot transfer a piece with open jobs")
                    if value and fields.get(
                            "status", piece["status"]) == "for_sale":
                        raise ConflictError(
                            "a customer-owned piece cannot be "
                            "for_sale")
                    out[key] = value or 0
                else:
                    out[key] = d.optional_text(value, key)
            metal = out.get("metal_type", piece["metal_type"])
            purity = out.get("purity", piece["purity"])
            out["purity"] = d.validate_purity(metal, purity)
            # Weight/metal/purity are frozen while a job is
            # open: intake froze them onto the job and QC
            # compares against that snapshot, so the piece
            # record must not diverge from it mid-job (the
            # symmetric rule to stone removal/addition).
            if self._open_jobs_for_piece(piece_id) and any(
                    out.get(field, piece[field]) != piece[field]
                    for field in ("weight_mg", "metal_type",
                                  "purity")):
                raise ConflictError(
                    "cannot change the weight, metal or purity "
                    "of a piece with an open job; the intake "
                    "snapshot is frozen on the job")
            if out.get("ring_size_us_x2",
                       piece["ring_size_us_x2"]) and \
                    out.get("piece_type",
                            piece["piece_type"]) != "ring":
                raise ValidationError(
                    "ring size only applies to rings")
            if "identifying_marks" in out:
                self._check_marks_unique(out["identifying_marks"],
                                          exclude_id=piece_id)
            self.store.update("pieces", piece_id, out)
            return self._get("pieces", piece_id, "piece")

    def deactivate_piece(self, piece_id):
        with self.store.transaction():
            self._get("pieces", piece_id, "piece")
            open_jobs = [j for j in self.store.find(
                "jobs", piece_id=piece_id)
                if j["status"] in d.ACTIVE_JOB_STATUSES]
            if open_jobs:
                raise ConflictError("piece has open repair jobs")
            self.store.update("pieces", piece_id, {"active": 0})
            return self._get("pieces", piece_id, "piece")

    def get_piece(self, piece_id):
        return self._get("pieces", piece_id, "piece")

    def get_piece_by_tag(self, tag_code):
        row = self.store.find_one("pieces", tag_code=tag_code)
        if row is None:
            raise NotFoundError(f"piece {tag_code} not found")
        return row

    def list_pieces(self, customer_id=0, status="", piece_type="",
                    active_only=True, search=""):
        rows = self.store.all("pieces")
        if active_only:
            rows = [r for r in rows if r["active"]]
        if customer_id:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        if status:
            d.require_enum(status, "status", d.PIECE_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if piece_type:
            d.require_enum(piece_type, "piece_type", d.PIECE_TYPES)
            rows = [r for r in rows if r["piece_type"] == piece_type]
        if search:
            needle = str(search).lower()
            rows = [r for r in rows
                    if needle in r["brand"].lower()
                    or needle in r["identifying_marks"].lower()
                    or needle in r["tag_code"].lower()]
        return rows

    def piece_history(self, piece_id):
        piece = self.get_piece(piece_id)
        jobs = [self.job_detail(j["id"]) for j in self.store.find(
            "jobs", piece_id=piece_id)]
        appraisals = self.list_appraisals(piece_id=piece_id)
        claims = [c for c in self.store.all("claims")
                  if c["piece_id"] == piece_id]
        return {"piece": piece, "jobs": jobs,
                "appraisals": appraisals, "claims": claims,
                "stones": self.list_stones(piece_id),
                "job_count": len(jobs)}

    def piece_insurance_warnings(self, as_of=None):
        day = d.parse_date(as_of) if as_of else self.today()
        horizon = self._setting_int("insurance_warn_days")
        out = []
        for piece in self.list_pieces(active_only=True):
            if piece["insurance_expires_on"] and \
                    piece["status"] not in ("sold", "disposed"):
                days = (d.parse_date(piece["insurance_expires_on"])
                        - day).days
                if days <= horizon:
                    out.append({"piece_id": piece["id"],
                                "tag_code": piece["tag_code"],
                                "expires_on":
                                    piece["insurance_expires_on"],
                                "days_remaining": days,
                                "expired": days < 0})
        return sorted(out, key=lambda w: w["days_remaining"])


    # -- stones set in a piece ---------------------------------------------
    def add_stone(self, piece_id, stone_type, carat_hundredths=0,
                  count=1, setting="prong", colour="",
                  clarity="", notes=""):
        d.require_enum(stone_type, "stone_type", d.STONE_TYPES)
        d.require_enum(setting, "setting", d.STONE_SETTINGS)
        d.require_int(carat_hundredths, "carat_hundredths", 0,
                      d.MAX_CARAT_HUNDREDTHS)
        d.require_int(count, "count", 1, d.MAX_QUANTITY)
        with self.store.transaction():
            piece = self._active("pieces", piece_id, "piece")
            if piece["status"] in ("sold", "disposed", "lost"):
                raise ConflictError(
                    f"a {piece['status']} piece record is frozen")
            if self._open_jobs_for_piece(piece_id):
                raise ConflictError(
                    "cannot add stones while a job is open; "
                    "the intake stone count is frozen on the "
                    "job (record new stones once it closes)")
            sid = self.store.insert("stones", {
                "piece_id": piece_id, "stone_type": stone_type,
                "carat_hundredths": carat_hundredths,
                "count": count, "setting": setting,
                "colour": d.optional_text(colour, "colour", 100),
                "clarity": d.optional_text(clarity, "clarity",
                                            100),
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp()})
            return self._get("stones", sid, "stone")

    def list_stones(self, piece_id=0, active_only=True):
        rows = self.store.all("stones")
        if piece_id:
            rows = [r for r in rows if r["piece_id"] == piece_id]
        if active_only:
            rows = [r for r in rows if r["active"]]
        return rows

    def remove_stone(self, stone_id):
        with self.store.transaction():
            stone = self._get("stones", stone_id, "stone")
            piece = self._get("pieces", stone["piece_id"],
                              "piece")
            if self._open_jobs_for_piece(piece["id"]):
                raise ConflictError(
                    "cannot remove stones while a job is open; "
                    "the intake stone count is frozen on the job")
            self.store.update("stones", stone_id, {"active": 0})
            return self._get("stones", stone_id, "stone")

    def piece_stone_count(self, piece_id):
        return sum(s["count"] for s in self.list_stones(piece_id))

    # -- jewellery pricing helpers (pure integer math) -----------------------
    def metal_quote(self, weight_mg, metal_type, purity,
                    spot_cents_per_gram):
        return {
            "weight_mg": weight_mg, "metal_type": metal_type,
            "purity": d.validate_purity(metal_type, purity),
            "permille": d.purity_permille(metal_type, purity),
            "pure_mg": d.pure_metal_mg(weight_mg, metal_type,
                                       purity),
            "spot_cents_per_gram": spot_cents_per_gram,
            "alloy_cents_per_gram":
                d.alloy_price_cents_per_gram(
                    metal_type, purity, spot_cents_per_gram),
            "value_cents": d.metal_value_cents(
                weight_mg, metal_type, purity,
                spot_cents_per_gram)}

    def piece_metal_value(self, piece_id, spot_cents_per_gram):
        piece = self.get_piece(piece_id)
        quote = self.metal_quote(piece["weight_mg"],
                                 piece["metal_type"],
                                 piece["purity"],
                                 spot_cents_per_gram)
        quote["piece_id"] = piece_id
        quote["tag_code"] = piece["tag_code"]
        quote["currency"] = piece["currency"]
        return quote

    def stone_quote(self, carat_hundredths, count,
                    price_cents_per_carat):
        return {"carat_hundredths": carat_hundredths,
                "count": count,
                "price_cents_per_carat": price_cents_per_carat,
                "value_cents": d.stone_price_cents(
                    carat_hundredths, count,
                    price_cents_per_carat)}

    def ring_size_convert(self, us_x2=0, uk="", eu=0,
                          circumference_tenths_mm=0):
        given = [bool(us_x2), bool(uk), bool(eu),
                 bool(circumference_tenths_mm)]
        if sum(given) != 1:
            raise ValidationError(
                "give exactly one of us_x2, uk, eu or "
                "circumference_tenths_mm")
        if us_x2:
            return d.ring_size(us_x2)
        if uk:
            return d.ring_size_from_uk(uk)
        if eu:
            return d.ring_size_from_eu(eu)
        return d.ring_size_from_circumference(
            circumference_tenths_mm)

    # -- appraisals (valuations) ----------------------------------------------
    def add_appraisal(self, piece_id, appraised_value_cents,
                      purpose="insurance", currency="", appraiser="",
                      appraised_on="", expires_on="",
                      basis_notes="", job_id=0,
                      update_declared=False):
        d.require_cents(appraised_value_cents,
                        "appraised_value_cents", 1)
        d.require_enum(purpose, "purpose", d.APPRAISAL_PURPOSES)
        d.require_bool(update_declared, "update_declared")
        appraised = d.parse_date(appraised_on) if appraised_on \
            else self.today()
        if appraised > self.today():
            raise ValidationError("appraised_on cannot be in the future")
        expires = ""
        if expires_on:
            expires = d.parse_date(expires_on, "expires_on")
            if expires <= appraised:
                raise ValidationError(
                    "expires_on must be after appraised_on")
            expires = expires.isoformat()
        with self.store.transaction():
            piece = self._active("pieces", piece_id, "piece")
            if job_id:
                job = self._get("jobs", job_id, "job")
                if job["piece_id"] != piece_id:
                    raise ValidationError(
                        "job does not belong to this piece")
            currency = d.validate_currency(
                currency or piece["currency"])
            aid = self.store.insert("appraisals", {
                "piece_id": piece_id,
                "customer_id": piece["customer_id"],
                "purpose": purpose,
                "appraised_value_cents": appraised_value_cents,
                "currency": currency,
                "appraiser": d.optional_text(appraiser, "appraiser",
                                             200),
                "appraised_on": appraised.isoformat(),
                "expires_on": expires,
                "basis_notes": d.optional_text(basis_notes,
                                               "basis_notes"),
                "job_id": job_id or 0,
                "created_at": self._stamp()})
            if update_declared:
                # Re-denominating the declared value under an
                # open job would detach it from the currency
                # frozen on that job at intake.
                for open_job in self._open_jobs_for_piece(piece_id):
                    if open_job["currency"] != currency:
                        raise ConflictError(
                            "cannot update the declared value to "
                            f"{currency} while an open job is "
                            f"denominated in "
                            f"{open_job['currency']}")
                self.store.update("pieces", piece_id, {
                    "declared_value_cents": appraised_value_cents,
                    "currency": currency})
            return self._get("appraisals", aid, "valuation")

    def list_appraisals(self, piece_id=0, customer_id=0):
        rows = self.store.all("appraisals")
        if piece_id:
            rows = [r for r in rows if r["piece_id"] == piece_id]
        if customer_id:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        return rows

    def latest_appraisal(self, piece_id):
        rows = self.list_appraisals(piece_id=piece_id)
        if not rows:
            return None
        return sorted(rows, key=lambda r: (r["appraised_on"],
                                           r["id"]))[-1]

    def appraisal_expiry_warnings(self, as_of=None):
        day = d.parse_date(as_of) if as_of else self.today()
        horizon = self._setting_int("appraisal_warn_days")
        out = []
        seen = set()
        for appraisal in sorted(self.store.all("appraisals"),
                                key=lambda r: r["id"], reverse=True):
            if appraisal["piece_id"] in seen:
                continue
            seen.add(appraisal["piece_id"])
            if appraisal["expires_on"]:
                days = (d.parse_date(appraisal["expires_on"])
                        - day).days
                if days <= horizon:
                    out.append({"appraisal_id": appraisal["id"],
                                "piece_id": appraisal["piece_id"],
                                "expires_on": appraisal["expires_on"],
                                "days_remaining": days,
                                "expired": days < 0})
        return sorted(out, key=lambda w: w["days_remaining"])

    def valuation_history(self, piece_id):
        self.get_piece(piece_id)
        rows = sorted(self.list_appraisals(piece_id=piece_id),
                      key=lambda r: (r["appraised_on"], r["id"]))
        by_currency = {}
        for row in rows:
            by_currency.setdefault(row["currency"], []).append({
                "appraised_on": row["appraised_on"],
                "value_cents": row["appraised_value_cents"],
                "purpose": row["purpose"]})
        return {"piece_id": piece_id, "by_currency": by_currency,
                "count": len(rows)}

    # -- repair jobs -------------------------------------------------------
    def create_job(self, customer_id, piece_id, kind, lines,
                   currency="", discount_cents=0, discount_bps=0,
                   promised_on="", site_address="",
                   assigned_staff_id=0, notes="",
                   deposit_percent=None):
        d.require_enum(kind, "kind", d.JOB_KINDS)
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
        with self.store.transaction():
            customer = self._active("customers", customer_id,
                                    "customer")
            piece = self._active("pieces", piece_id, "piece")
            if piece["customer_id"] and \
                    piece["customer_id"] != customer_id:
                raise ValidationError(
                    "piece belongs to a different customer")
            if piece["status"] in ("sold", "disposed", "lost"):
                raise ConflictError(
                    f"cannot open a job on a {piece['status']} piece")
            open_jobs = [j for j in self.store.find(
                "jobs", piece_id=piece_id)
                if j["status"] in d.ACTIVE_JOB_STATUSES]
            if open_jobs:
                raise ConflictError(
                    "piece already has an open repair job")
            if assigned_staff_id:
                self._active("staff", assigned_staff_id, "staff")
            currency = d.validate_currency(
                currency or self.store.setting("currency", "USD"))
            if piece["declared_value_cents"] and \
                    piece["currency"] != currency:
                # The declared value freezes onto the job and
                # caps claims in the job currency; carrying an
                # amount across currencies at 1:1 would invent
                # money. Fail closed.
                raise ConflictError(
                    "the piece's declared value is in "
                    f"{piece['currency']} but the job is in "
                    f"{currency}; currencies are never converted "
                    "-- open the job in the declared-value "
                    "currency or clear/revalue the declared "
                    "value first")
            resolved = [self._resolve_line(line) for line in lines]
            subtotal = sum(r["line_total_cents"] for r in resolved)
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
            # Freeze the liability cap at intake from the piece's
            # declared value and the initial job total. Later
            # declared-value edits, added lines or setting changes
            # can never move it.
            claim_cap_basis = subtotal - discount
            claim_cap_multiplier = self._setting_int(
                "claim_cap_multiplier")
            claim_cap = self._compute_claim_cap(
                piece["declared_value_cents"], claim_cap_basis,
                claim_cap_multiplier)
            seq = self.store.next_sequence("ticket")
            jid = self.store.insert("jobs", {
                "ticket_number": f"JOB-{seq:06d}",
                "customer_id": customer_id, "piece_id": piece_id,
                "kind": kind, "status": "intake", "hold_from": "",
                "currency": currency, "subtotal_cents": subtotal,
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
                "collected_on": "", "cancelled_on": "",
                "disposed_on": "", "storage_assessed_through": "",
                "rework_count": 0,
                "site_address": d.optional_text(site_address,
                                                "site_address"),
                "assigned_staff_id": assigned_staff_id or 0,
                "declared_value_cents":
                    piece["declared_value_cents"],
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp(),
                "supplementary_cents": 0,
                "claim_cap_cents": claim_cap,
                "qc_started_on": "",
                "declared_currency": piece["currency"],
                "claim_cap_basis_cents": claim_cap_basis,
                "claim_cap_multiplier": claim_cap_multiplier,
                "write_off_cents": 0,
                "frozen_qc_checks": -1,
                "frozen_weight_tolerance_mg": 0,
                "frozen_max_stone_variance": 0,
                "frozen_min_finish_score": 0,
                "frozen_disposal_after_days": -1,
                "frozen_free_storage_days": -1,
                "frozen_disposal_min_warnings": -1,
                "qc_epoch": 0,
                "intake_weight_mg": piece["weight_mg"],
                "intake_stone_count":
                    self.piece_stone_count(piece_id)})
            for line in resolved:
                self._insert_line(jid, line)
            self.store.update("pieces", piece_id,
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
                "line_total_cents": quantity * unit_price,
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
        subtotal = sum(l["line_total_cents"]
                       for l in self._job_lines(job_id))
        if job["discount_bps"]:
            discount = d.bps_of(subtotal, job["discount_bps"])
        else:
            discount = min(job["discount_cents"], subtotal)
        total = subtotal - discount + job["storage_fee_cents"] \
            + job.get("supplementary_cents", 0)
        updates = {"subtotal_cents": subtotal,
                   "discount_cents": discount,
                   "total_cents": total}
        if job["estimate_approved"]:
            # Lines/materials added after approval raise the
            # deposit due in step, so approval can never be
            # bypassed by fitting expensive materials afterwards
            # against the original small deposit.
            basis = max(job["approved_estimate_cents"],
                        subtotal - discount)
            updates["deposit_due_cents"] = d.percent_of(
                basis, job["deposit_percent"])
        self.store.update("jobs", job_id, updates)
        return self._get("jobs", job_id, "job")

    def get_job(self, job_id):
        return self._get("jobs", job_id, "job")

    def get_job_by_ticket(self, ticket_number):
        row = self.store.find_one("jobs",
                                  ticket_number=ticket_number)
        if row is None:
            raise NotFoundError(f"job {ticket_number} not found")
        return row

    def _job_paid(self, job_id):
        paid = sum(p["amount_cents"] for p in self.store.find(
            "payments", job_id=job_id))
        refunded = sum(r["amount_cents"] for r in self.store.find(
            "refunds", job_id=job_id))
        return paid - refunded

    def job_detail(self, job_id):
        job = self.get_job(job_id)
        paid = self._job_paid(job_id)
        deposits = self._net_deposits(job_id)
        detail = dict(job)
        detail["lines"] = self._job_lines(job_id)
        detail["paid_cents"] = paid
        detail["deposits_cents"] = deposits
        detail["balance_cents"] = job["total_cents"] - paid
        detail["piece"] = self.store.get("pieces", job["piece_id"])
        detail["customer"] = self.store.get(
            "customers", job["customer_id"])
        detail["qc"] = self.qc_status(job_id)
        return detail

    def list_jobs(self, status="", kind="", customer_id=0,
                  piece_id=0, staff_id=0):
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
        if piece_id:
            rows = [r for r in rows if r["piece_id"] == piece_id]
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

    def _block_total_growth_if_invoiced(self, job_id, action):
        # Any change to the job total (growth or shrinkage) would
        # detach it from the live invoice; supplementary/credit
        # invoices are the only route once invoiced.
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
                    f"lines cannot change while job is "
                    f"{job['status']}")
            self._block_total_growth_if_invoiced(job_id, "add lines")
            resolved = self._resolve_line(line)
            line_id = self._insert_line(job_id, resolved)
            self._recompute_job(job_id)
            return self._get("job_lines", line_id, "job line")

    def remove_job_line(self, job_id, line_id):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in d.LINE_EDITABLE_STATUSES:
                raise ConflictError(
                    f"lines cannot change while job is "
                    f"{job['status']}")
            self._block_total_growth_if_invoiced(
                job_id, "remove lines")
            line = self._get("job_lines", line_id, "job line")
            if line["job_id"] != job_id:
                raise ValidationError("line does not belong to job")
            if line["item_id"]:
                raise ConflictError(
                    "a consumed-materials line cannot be removed; "
                    "return the material to stock instead")
            if len(self._job_lines(job_id)) <= 1:
                raise ConflictError(
                    "a job must keep at least one line")
            if self._job_paid(job_id) > \
                    job["total_cents"] - line["line_total_cents"]:
                raise ConflictError(
                    "removing this line would overpay the job; "
                    "refund first")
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
                    f"discount cannot change while job is "
                    f"{job['status']}")
            self._block_total_growth_if_invoiced(
                job_id, "change the discount")
            discount = discount_cents or d.bps_of(
                job["subtotal_cents"], discount_bps)
            if discount > job["subtotal_cents"]:
                raise ValidationError("discount exceeds the subtotal")
            if job["subtotal_cents"] and discount * 10000 > \
                    job["subtotal_cents"] * d.MAX_DISCOUNT_BPS:
                raise ValidationError(
                    "discount exceeds the maximum allowed share")
            if self._job_paid(job_id) > \
                    job["subtotal_cents"] - discount \
                    + job["storage_fee_cents"]:
                raise ConflictError(
                    "discount would overpay the job; refund first")
            self.store.update("jobs", job_id, {
                "discount_cents": discount,
                "discount_bps": discount_bps})
            self._recompute_job(job_id)
            return self.job_detail(job_id)

    def update_job(self, job_id, **fields):
        allowed = {"promised_on", "site_address",
                   "assigned_staff_id", "notes", "estimate_cents"}
        d.check_no_unknown(fields, allowed, "job fields")
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] in d.TERMINAL_JOB_STATUSES:
                raise ConflictError("a finished job cannot change")
            out = {}
            if "promised_on" in fields:
                out["promised_on"] = d.optional_date(
                    fields["promised_on"], "promised_on")
            if "site_address" in fields:
                out["site_address"] = d.optional_text(
                    fields["site_address"], "site_address")
            if "assigned_staff_id" in fields:
                if fields["assigned_staff_id"]:
                    self._active("staff",
                                 fields["assigned_staff_id"], "staff")
                out["assigned_staff_id"] = \
                    fields["assigned_staff_id"] or 0
            if "notes" in fields:
                out["notes"] = d.optional_text(fields["notes"],
                                               "notes")
            if "estimate_cents" in fields:
                if job["estimate_approved"]:
                    raise ConflictError(
                        "the estimate is already approved")
                out["estimate_cents"] = d.require_cents(
                    fields["estimate_cents"], "estimate_cents", 1)
                # The estimate is the deposit basis: it must
                # never undercut what the job lines actually
                # total, or a nominal estimate would shrink
                # the deposit gate to nothing.
                floor = job["subtotal_cents"] \
                    - job["discount_cents"]
                if out["estimate_cents"] < floor:
                    raise ValidationError(
                        "estimate_cents cannot undercut the job "
                        f"total of {floor}; remove lines or "
                        "raise the discount first")
            self.store.update("jobs", job_id, out)
            return self.job_detail(job_id)

    def approve_estimate(self, job_id, approved_cents=None,
                         approved_by=""):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] != "assessment":
                raise ConflictError(
                    "an estimate can only be approved from "
                    f"assessment (job is {job['status']})")
            amount = job["estimate_cents"] if approved_cents is None \
                else d.require_cents(approved_cents,
                                     "approved_cents", 1)
            # The approved amount is the deposit basis and
            # must not undercut the job total: approving a
            # nominal amount on a full-price job would shrink
            # the deposit due to a token and let bench work
            # start effectively undeposited. The deposit due
            # is computed on the same floored basis backup
            # validation recomputes, so the state always
            # reconciles with its own backup.
            floor = job["subtotal_cents"] - job["discount_cents"]
            if amount < floor:
                raise ValidationError(
                    "approved estimate cannot undercut the job "
                    f"total of {floor}; remove lines or raise "
                    "the discount first")
            deposit_due = d.percent_of(
                max(amount, floor), job["deposit_percent"])
            notes = job["notes"]
            if approved_by:
                note = f"Estimate approved by {approved_by}."
                notes = f"{notes} {note}".strip()
            self.store.update("jobs", job_id, {
                "status": "estimate_approved",
                "approved_estimate_cents": amount,
                "estimate_approved": 1,
                "deposit_due_cents": deposit_due,
                "notes": notes})
            return self.job_detail(job_id)

    def reject_estimate(self, job_id, reason=""):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] != "assessment":
                raise ConflictError(
                    "only an assessed job can have its estimate "
                    "rejected")
            return self._cancel_job(job, reason or
                                    "estimate rejected")

    def advance_job(self, job_id, target):
        d.require_enum(target, "target", d.JOB_STATUSES)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if target == "cancelled":
                return self._cancel_job(job)
            if target == "collected":
                return self._collect_job(job)
            if target == "disposed":
                return self._dispose_job(job)
            if target == "estimate_approved":
                raise ConflictError(
                    "use approve_estimate so the approved amount "
                    "and deposit are recorded")
            allowed = d.JOB_TRANSITIONS[job["status"]]
            if target not in allowed:
                raise ConflictError(
                    f"job cannot move from {job['status']} to "
                    f"{target}")
            updates = {"status": target}
            if target == "quality_check":
                updates["qc_started_on"] = \
                    self.today().isoformat()
            if target == "on_hold":
                updates["hold_from"] = job["status"]
            if target in ("bench_work", "quality_check", "ready"):
                if not job["estimate_approved"]:
                    raise ConflictError(
                        "work cannot start before the estimate is "
                        "approved")
                held = self._job_paid(job_id)
                if held < job["deposit_due_cents"]:
                    raise ConflictError(
                        "deposit required before bench work: "
                        f"{job['deposit_due_cents']} due, "
                        f"{held} held (collect the top-up first)")
            if target == "bench_work" and \
                    job["status"] == "quality_check":
                # Rework invalidates any earlier QC pass, even
                # one logged the same day: the epoch moves on
                # and only checks from the new epoch can pass.
                updates["rework_count"] = job["rework_count"] + 1
                updates["qc_epoch"] = job.get("qc_epoch", 0) + 1
            if target == "ready":
                self._check_qc_gate(job)
                updates["ready_on"] = self.today().isoformat()
                # Freeze the thresholds the gate was passed
                # under, so later setting changes never
                # rewrite a ready job's history.
                # -2 records an explicit zero-day quality_check
                # requirement: distinct from -1 (not frozen
                # yet) and from a tampered 0, which backup
                # validation rejects on a ready-or-later job.
                updates["frozen_qc_checks"] = \
                    self._setting_int(
                        "qc_min_checks") or -2
                updates["frozen_weight_tolerance_mg"] = \
                    self._setting_int(
                        "qc_weight_tolerance_mg")
                updates["frozen_max_stone_variance"] = \
                    self._setting_int(
                        "qc_max_stone_variance")
                updates["frozen_min_finish_score"] = \
                    self._setting_int(
                        "qc_min_finish_score")
            if target == "unclaimed":
                if not job["ready_on"] or self.today() <= \
                        d.parse_date(job["ready_on"]) + timedelta(
                            days=self._setting_int(
                                "free_storage_days")):
                    raise ConflictError(
                        "free storage period has not ended yet")
                updates["status"] = "unclaimed"
            self.store.update("jobs", job_id, updates)
            return self.job_detail(job_id)

    def hold_job(self, job_id, reason=""):
        detail = self.advance_job(job_id, "on_hold")
        if reason:
            with self.store.transaction():
                job = self._get("jobs", job_id, "job")
                self.store.update("jobs", job_id, {
                    "notes": (job["notes"] +
                              f" On hold: {reason}").strip()})
            detail = self.job_detail(job_id)
        return detail

    def resume_job(self, job_id):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] != "on_hold":
                raise ConflictError("job is not on hold")
            target = job["hold_from"] or "intake"
            if target not in d.HOLDABLE_STATUSES:
                target = "intake"
            if target in ("bench_work", "quality_check"):
                # Resuming bench work re-checks the deposit
                # gate, exactly like entering it.
                held = self._job_paid(job_id)
                if held < job["deposit_due_cents"]:
                    raise ConflictError(
                        "deposit required before bench work: "
                        f"{job['deposit_due_cents']} due, "
                        f"{held} held (collect the top-up "
                        "first)")
            self.store.update("jobs", job_id,
                              {"status": target, "hold_from": ""})
            return self.job_detail(job_id)

    def cancel_job(self, job_id, reason=""):
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            return self._cancel_job(job, reason)

    def _cancel_job(self, job, reason=""):
        if job["status"] not in ("intake", "assessment",
                                 "estimate_approved", "on_hold"):
            raise ConflictError(
                f"a job in {job['status']} cannot be cancelled; "
                "bench work has started")
        if job["status"] == "on_hold" and job["hold_from"] in \
                ("bench_work", "quality_check"):
            raise ConflictError(
                "a held job with bench work cannot be cancelled")
        paid = self._job_paid(job["id"])
        if paid > 0:
            raise ConflictError(
                "refund collected money before cancelling")
        if any(i["status"] != "void" for i in self.store.find(
                "invoices", job_id=job["id"])):
            raise ConflictError(
                "void the live invoice (credit/supplementary "
                "children first) before cancelling; a cancelled "
                "job must not keep a live invoice")
        if any(c["status"] in ("open", "investigating", "approved")
               for c in self.store.find("claims", job_id=job["id"])):
            raise ConflictError(
                "resolve open claims before cancelling")
        self.store.update("jobs", job["id"], {
            "status": "cancelled",
            "cancelled_on": self.today().isoformat(),
            "notes": (job["notes"] +
                      (f" Cancelled: {reason}" if reason else "")
                      ).strip()})
        piece = self.store.get("pieces", job["piece_id"])
        if piece and piece["customer_id"]:
            self.store.update("pieces", piece["id"],
                              {"status": "with_owner"})
        return self.job_detail(job["id"])

    def collect_job(self, job_id, put_on_account=False):
        d.require_bool(put_on_account, "put_on_account")
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            return self._collect_job(job, put_on_account)

    def _collect_job(self, job, put_on_account=False):
        if job["status"] not in ("ready", "unclaimed"):
            raise ConflictError(
                f"only a ready job can be collected (job is "
                f"{job['status']})")
        if job["status"] == "unclaimed":
            self.accrue_storage(job["id"])
            job = self._get("jobs", job["id"], "job")
        balance = job["total_cents"] - self._job_paid(job["id"])
        if balance > 0:
            if not put_on_account:
                raise ConflictError(
                    f"balance of {balance} must be paid or put on "
                    "account before collection")
            customer = self._active("customers",
                                    job["customer_id"], "customer")
            if customer["account_balance_cents"] + balance > \
                    customer["credit_limit_cents"]:
                raise ConflictError(
                    "putting the balance on account exceeds the "
                    "customer credit limit")
            self._collect(job, balance, "account", "payment", 0, "",
                          "", 0)
        self.store.update("jobs", job["id"], {
            "status": "collected",
            "collected_on": self.today().isoformat()})
        piece = self.store.get("pieces", job["piece_id"])
        if piece and piece["customer_id"]:
            self.store.update("pieces", piece["id"],
                              {"status": "with_owner"})
        return self.job_detail(job["id"])

    def complete_job(self, job_id, put_on_account=False):
        """Alias for collect_job (Desk-series naming)."""
        return self.collect_job(job_id, put_on_account)

    # -- quality control ------------------------------------------------------
    def _qc_thresholds(self, job):
        if job.get("frozen_qc_checks", -1) >= 0 or \
                job.get("frozen_qc_checks", -1) == -2:
            return (max(0, job["frozen_qc_checks"]),
                    job["frozen_weight_tolerance_mg"],
                    job["frozen_max_stone_variance"],
                    job["frozen_min_finish_score"])
        return (self._setting_int("qc_min_checks"),
                self._setting_int("qc_weight_tolerance_mg"),
                self._setting_int("qc_max_stone_variance"),
                self._setting_int("qc_min_finish_score"))

    def _qc_passes(self, row, thresholds):
        _, weight_tol, max_stone, min_finish = thresholds
        return (row["weight_variance_mg"] <= weight_tol
                and abs(row["stone_variance"]) <= max_stone
                and row["finish_score"] >= min_finish
                and bool(row["sizing_ok"]))

    def log_qc(self, job_id, weight_variance_mg, finish_score,
               stone_variance, sizing_ok=True, staff_id=0,
               logged_on="", notes=""):
        """Log one QC check: weight vs intake (mg), finish score
        0-100, stone-count variance vs intake, sizing verified.
        The pass/fail verdict is computed and frozen on the row.
        """
        d.require_int(weight_variance_mg, "weight_variance_mg",
                      0, 100000)
        d.require_int(finish_score, "finish_score", 0, 100)
        d.require_int(stone_variance, "stone_variance",
                      -1000, 1000)
        d.require_bool(sizing_ok, "sizing_ok")
        day = d.parse_date(logged_on, "logged_on") if logged_on \
            else self.today()
        if day > self.today():
            raise ValidationError(
                "a QC check cannot be dated in the future")
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] != "quality_check":
                raise ConflictError(
                    "QC checks are logged in the quality check "
                    "stage, after bench work")
            earliest = d.parse_date(job["intake_on"])
            if job.get("qc_started_on"):
                earliest = max(
                    earliest, d.parse_date(job["qc_started_on"]))
            if day < earliest:
                raise ValidationError(
                    "a QC check cannot predate intake or the "
                    "start of quality check "
                    f"(earliest {earliest.isoformat()})")
            if staff_id:
                self._active("staff", staff_id, "staff")
            thresholds = self._qc_thresholds(job)
            row = {"job_id": job_id, "staff_id": staff_id or 0,
                   "logged_on": day.isoformat(),
                   "weight_variance_mg": weight_variance_mg,
                   "finish_score": finish_score,
                   "stone_variance": stone_variance,
                   "notes": d.optional_text(notes, "notes"),
                   "created_at": self._stamp(),
                   "epoch": job.get("qc_epoch", 0),
                   "sizing_ok": 1 if sizing_ok else 0,
                   "passed": 0,
                   # The thresholds in force for this check
                   # are frozen onto the row with the verdict,
                   # so later setting changes can neither
                   # retro-pass a failed check nor retro-fail
                   # a passing one.
                   "threshold_weight_tolerance_mg":
                       thresholds[1],
                   "threshold_max_stone_variance":
                       thresholds[2],
                   "threshold_min_finish_score":
                       thresholds[3]}
            row["passed"] = 1 if self._qc_passes(
                row, thresholds) else 0
            rid = self.store.insert("qc_logs", row)
            return self._get("qc_logs", rid, "QC log")

    def list_qc_logs(self, job_id=0):
        rows = self.store.all("qc_logs")
        if job_id:
            rows = [r for r in rows if r["job_id"] == job_id]
        return sorted(rows, key=lambda r: (r["logged_on"], r["id"]))

    def qc_status(self, job_id):
        job = self._get("jobs", job_id, "job")
        logs = self.list_qc_logs(job_id)
        min_checks, weight_tol, max_stone, min_finish = \
            self._qc_thresholds(job)
        thresholds = (min_checks, weight_tol, max_stone,
                      min_finish)
        required = job["kind"] in d.QC_JOB_KINDS
        epoch = job.get("qc_epoch", 0)
        current = [r for r in logs if r.get("epoch", 0) == epoch]
        # Latest checks in the current epoch decide: a passing
        # run of min_checks consecutive checks ending at the
        # most recent check. A fail at the end breaks the run,
        # and checks from before a rework (older epoch) never
        # count, however recent their date. Each check's
        # verdict is the one frozen on its row under the
        # thresholds in force when it was logged; current
        # settings never rewrite it.
        qualifying = 0
        for row in reversed(current):
            if row["passed"]:
                qualifying += 1
                if qualifying >= max(1, min_checks):
                    break
            else:
                break
        passed = (not required) or min_checks == 0 or \
            qualifying >= min_checks
        latest = current[-1] if current else None
        return {"required": required, "passed": passed,
                "checks": len(current),
                "qualifying_checks": qualifying,
                "qualifying_days": qualifying,
                "min_checks": min_checks,
                "min_test_days": min_checks,
                "weight_tolerance_mg": weight_tol,
                "max_stone_variance": max_stone,
                "min_finish_score": min_finish,
                "epoch": epoch, "rework_count": job["rework_count"],
                "intake_weight_mg": job.get("intake_weight_mg", 0),
                "intake_stone_count":
                    job.get("intake_stone_count", 0),
                "latest": latest}

    def _check_qc_gate(self, job):
        status = self.qc_status(job["id"])
        if status["required"] and not status["passed"]:
            raise ConflictError(
                "QC gate: the latest QC check in the current "
                "epoch must pass (weight variance "
                f"≤{status['weight_tolerance_mg']}mg, stone "
                f"variance ≤{status['max_stone_variance']}, "
                f"finish ≥{status['min_finish_score']}, sizing "
                f"verified); {status['qualifying_checks']} of "
                f"{status['min_checks']} qualifying check(s) "
                "so far")

    def consume_materials(self, job_id, lines,
                          idempotency_key=""):
        """Consume several materials for a job, all-or-nothing.

        Each line is {"item_id": .., "quantity": ..} in the
        item's own unit (mg for metal, pieces for stones and
        findings). Stock is checked for every line before any
        line is decremented, inside one transaction; an
        idempotency key makes a retry consume exactly once.
        """
        if not isinstance(lines, (list, tuple)) or not lines:
            raise ValidationError("lines must be a non-empty list")
        parsed = []
        seen = set()
        for line in lines:
            if not isinstance(line, dict):
                raise ValidationError("each line must be an object")
            d.check_no_unknown(line, {"item_id", "quantity"},
                               "material line fields")
            item_id = d.require_int(line.get("item_id"), "item_id",
                                    1)
            quantity = d.require_int(line.get("quantity"),
                                     "quantity", 1,
                                     d.MAX_QUANTITY)
            if item_id in seen:
                raise ValidationError(
                    "duplicate item_id in material lines; combine "
                    "the quantities")
            seen.add(item_id)
            parsed.append((item_id, quantity))
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            fingerprint = self._fingerprint(
                "consume_materials", job_id, tuple(parsed))
            # Replay of a recorded consumption returns the
            # original result even after the job has moved
            # past bench work; only a fresh consumption is
            # gated on the job state.
            if self._idempotent_replay(
                    idempotency_key, "consume_materials",
                    fingerprint) is None and \
                    job["status"] not in d.WORK_JOB_STATUSES:
                raise ConflictError(
                    "materials can only be consumed while the "
                    "job is in bench work or quality check; "
                    "work cannot start before the estimate is "
                    "approved and the deposit collected")

            def create():
                items = []
                for item_id, quantity in parsed:
                    item = self._active("inventory_items", item_id,
                                        "inventory item")
                    if item["quantity"] < quantity:
                        raise ConflictError(
                            f"insufficient stock of {item['sku']}: "
                            f"{item['quantity']} on hand, "
                            f"{quantity} requested; nothing was "
                            "consumed")
                    items.append((item, quantity))
                move_ids = []
                for item, quantity in items:
                    move_ids.append(self._move_stock(
                        item, -quantity, "consume", job_id=job_id,
                        notes="materials consumed for job"))
                return move_ids[0]

            first_move = self._idempotent(
                idempotency_key, "consume_materials", fingerprint,
                create)
            moves = [m for m in self.store.find(
                "stock_moves", job_id=job_id)
                if m["reason"] == "consume"]
            return {"job_id": job_id, "first_move_id": first_move,
                    "lines": [{"item_id": i, "quantity": q}
                              for i, q in parsed],
                    "moves": moves}

    def add_material_to_job(self, job_id, item_id, quantity,
                        unit_price_cents=None, notes="",
                        idempotency_key=""):
        """Consume materials and bill them on the job, exactly once."""
        d.require_int(quantity, "quantity", 1, d.MAX_QUANTITY)
        if unit_price_cents is not None:
            d.require_cents(unit_price_cents, "unit_price_cents")
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            item = self._active("inventory_items", item_id,
                                "inventory item")
            price = item["retail_price_cents"] \
                if unit_price_cents is None else unit_price_cents
            fingerprint = self._fingerprint(
                "job_part", job_id, item_id, quantity, price,
                notes or "")
            # Replay first (see consume_materials): a retry
            # after the job moved on returns the original
            # line; only fresh fitting is state-gated.
            if self._idempotent_replay(
                    idempotency_key, "add_material_to_job",
                    fingerprint) is None:
                if job["status"] not in d.WORK_JOB_STATUSES:
                    raise ConflictError(
                        "materials can only be fitted while "
                        "the job is in bench work or quality "
                        "check; work cannot start before the "
                        "estimate is approved and the deposit "
                        "collected")
                self._block_total_growth_if_invoiced(
                    job_id, "add materials")
            def create():
                fresh_item = self._get("inventory_items", item_id,
                                       "inventory item")
                self._move_stock(fresh_item, -quantity, "consume",
                                 job_id=job_id, notes=notes)
                line_id = self._insert_line(job_id, {
                    "service_id": 0, "service_code": "",
                    "category": "materials",
                    "description": f"{item['name']} ({item['sku']})",
                    "unit": item["unit"], "quantity": quantity,
                    "unit_price_cents": price,
                    "line_total_cents": quantity * price,
                    "item_id": item_id,
                    "notes": d.optional_text(notes, "notes")})
                self._recompute_job(job_id)
                return line_id
            line_id = self._idempotent(idempotency_key,
                                       "add_material_to_job",
                                       fingerprint, create)
            return self._get("job_lines", line_id, "job line")

    # -- unclaimed pieces / storage ----------------------------------------------
    def accrue_storage(self, job_id, as_of=None):
        day = d.parse_date(as_of) if as_of else self.today()
        if day > self.today():
            raise ValidationError(
                "storage cannot be accrued into the future")
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("ready", "unclaimed"):
                raise ConflictError(
                    "storage fees accrue only on ready/unclaimed "
                    "jobs")
            if job["kind"] not in d.PICKUP_JOB_KINDS:
                raise ConflictError(
                    "house-call jobs do not accrue storage fees")
            if not job["ready_on"]:
                return self.job_detail(job_id)
            ready = d.parse_date(job["ready_on"])
            free_until = ready + timedelta(
                days=self._setting_int("free_storage_days"))
            assessed_through = d.parse_date(
                job["storage_assessed_through"]) \
                if job["storage_assessed_through"] else free_until
            start = max(assessed_through, free_until)
            if day <= start:
                if job["status"] == "ready" and day > free_until:
                    self.store.update("jobs", job_id,
                                      {"status": "unclaimed"})
                return self.job_detail(job_id)
            billable_days = (day - start).days
            fee = billable_days * self._setting_int(
                "storage_fee_cents_per_day")
            self.store.update("jobs", job_id, {
                "status": "unclaimed",
                "storage_fee_cents": job["storage_fee_cents"] + fee,
                "storage_assessed_through": day.isoformat()})
            self._recompute_job(job_id)
            # Keep a live invoice attached to the job total: the
            # newly accrued fee gets its own supplementary invoice
            # (total_delta 0 — storage already raised the total)
            # and the parent reopens until the fee is paid.
            parent = self._live_standard_invoice(job_id)
            if parent and fee > 0:
                self._create_invoice(
                    "supplementary", job_id, 0,
                    job["customer_id"], job["currency"], fee,
                    parent["id"],
                    [("Storage fees", 1, fee, fee)],
                    "storage accrual", total_delta_cents=0)
                self._sync_invoice_status(job_id)
            return self.job_detail(job_id)

    def mark_unclaimed(self, job_id, as_of=None):
        day = d.parse_date(as_of) if as_of else self.today()
        if day > self.today():
            raise ValidationError(
                "a job cannot be marked unclaimed as of a future "
                "date")
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] != "ready":
                raise ConflictError("only a ready job can become "
                                    "unclaimed")
            free_until = d.parse_date(job["ready_on"]) + timedelta(
                days=self._setting_int("free_storage_days"))
            if day <= free_until:
                raise ConflictError(
                    "free storage period has not ended yet")
            self.store.update("jobs", job_id,
                              {"status": "unclaimed"})
            return self.accrue_storage(job_id, as_of=day.isoformat())

    def record_warning(self, job_id, channel="phone", notes=""):
        d.require_enum(channel, "channel", d.WARNING_CHANNELS)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("ready", "unclaimed"):
                raise ConflictError(
                    "collection warnings apply to ready/unclaimed "
                    "jobs")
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

    def _qualifying_warnings(self, job):
        """Warnings that count toward disposal.

        Only warnings recorded after the free-storage period
        ended (when the piece actually became unclaimed)
        count; a courtesy call on the ready day is not a
        disposal warning.
        """
        if not job["ready_on"]:
            return []
        free_until = d.parse_date(job["ready_on"]) + timedelta(
            days=self._setting_int("free_storage_days"))
        rows = []
        for warning in self.store.find("warnings",
                                       job_id=job["id"]):
            day = d.parse_timestamp(
                warning["created_at"]).astimezone(
                    self.shop_tz()).date()
            if day > free_until:
                rows.append(warning)
        return rows

    def dispose_job(self, job_id, write_off_balance=False,
                    write_off_reason=""):
        d.require_bool(write_off_balance, "write_off_balance")
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            return self._dispose_job(job, write_off_balance,
                                     write_off_reason)

    def _dispose_job(self, job, write_off_balance=False,
                     write_off_reason=""):
        if job["status"] != "unclaimed":
            raise ConflictError(
                "only an unclaimed job can be disposed of")
        self.accrue_storage(job["id"])
        job = self._get("jobs", job["id"], "job")
        warning_rows = self._qualifying_warnings(job)
        warnings = len(warning_rows)
        min_warnings = self._setting_int("disposal_min_warnings")
        if warnings < min_warnings:
            raise ConflictError(
                f"disposal needs at least {min_warnings} "
                "warnings recorded after the free-storage "
                f"period ended; {warnings} qualifying on file")
        if any(c["status"] in ("open", "investigating", "approved")
               for c in self.store.find("claims", job_id=job["id"])):
            raise ConflictError(
                "resolve open claims before disposal")
        # Final-notice grace: the most recent warning must
        # actually precede disposal, so warnings recorded all on
        # one day cannot be followed by immediate disposal.
        last_warning = max(
            d.parse_timestamp(w["created_at"]).astimezone(
                self.shop_tz()).date() for w in warning_rows)
        earliest_disposal = last_warning + timedelta(
            days=d.DISPOSAL_FINAL_WARNING_DAYS)
        if self.today() < earliest_disposal:
            raise ConflictError(
                "disposal is not allowed until "
                f"{earliest_disposal.isoformat()} "
                f"({d.DISPOSAL_FINAL_WARNING_DAYS} days after the "
                "final warning)")
        ready = d.parse_date(job["ready_on"])
        earliest = ready + timedelta(
            days=self._setting_int("disposal_after_days"))
        if self.today() < earliest:
            raise ConflictError(
                f"disposal is not allowed before "
                f"{earliest.isoformat()}")
        balance = job["total_cents"] - self._job_paid(job["id"]) \
            - job.get("write_off_cents", 0)
        if balance > 0 and not write_off_balance:
            raise ConflictError(
                f"disposal would strand an open balance of "
                f"{balance}; collect it or dispose with "
                "write_off_balance=True to record the write-off "
                "explicitly")
        write_off = max(0, balance) if write_off_balance else 0
        notes = job["notes"]
        if write_off:
            note = (f"Balance of {write_off} written off on "
                    "disposal"
                    + (f": {write_off_reason}"
                       if write_off_reason else "") + ".")
            notes = f"{notes} {note}".strip()
        self.store.update("jobs", job["id"], {
            "status": "disposed",
            "disposed_on": self.today().isoformat(),
            # Freeze the disposal parameters this disposal
            # was judged under, so later setting changes can
            # never rewrite (or invalidate) its history.
            "frozen_disposal_after_days":
                self._setting_int("disposal_after_days"),
            "frozen_free_storage_days":
                self._setting_int("free_storage_days"),
            "frozen_disposal_min_warnings": min_warnings,
            "write_off_cents":
                job.get("write_off_cents", 0) + write_off,
            "notes": notes})
        if write_off:
            # Keep a live invoice attached to what was
            # actually collected: the written-off part gets a
            # credit child (total_delta 0 -- the job total
            # itself does not move).
            parent = self._live_standard_invoice(job["id"])
            if parent:
                self._create_invoice(
                    "credit", job["id"], 0, job["customer_id"],
                    job["currency"], -write_off, parent["id"],
                    [("Disposal write-off", 1, -write_off,
                      -write_off)],
                    "disposal write-off", total_delta_cents=0)
                self._sync_invoice_status(job["id"])
        self.store.retire_identifier("ticket", job["ticket_number"])
        piece = self.store.get("pieces", job["piece_id"])
        if piece:
            self.store.update("pieces", piece["id"],
                              {"status": "disposed"})
            self.store.retire_identifier("piece_tag",
                                         piece["tag_code"])
        return self.job_detail(job["id"])

    def unclaimed_jobs(self, as_of=None):
        day = d.parse_date(as_of) if as_of else self.today()
        out = []
        for job in self.store.all("jobs"):
            if job["status"] in ("ready", "unclaimed") \
                    and job["ready_on"]:
                days_waiting = (day
                                - d.parse_date(job["ready_on"])).days
                if job["status"] == "unclaimed" or days_waiting > \
                        self._setting_int("free_storage_days"):
                    entry = dict(job)
                    entry["days_waiting"] = days_waiting
                    entry["warnings"] = len(
                        self._qualifying_warnings(job))
                    entry["balance_cents"] = \
                        job["total_cents"] - self._job_paid(job["id"])
                    out.append(entry)
        return sorted(out, key=lambda r: -r["days_waiting"])

    # -- money: payments & refunds ------------------------------------------------
    def _collect(self, job, amount, method, kind, staff_id,
                 reference, idempotency_key, gift_card_id):
        """Insert a job payment; caller holds the transaction and
        has already capped amount at the balance."""
        commission = self._commission_snapshot(staff_id)
        if method == "gift_card":
            if not gift_card_id:
                raise ValidationError(
                    "gift_card payment needs a gift_card_id")
            self._debit_gift_card(gift_card_id, amount,
                                  job["currency"], job_id=job["id"])
        elif method == "account":
            self._require_account_currency(job["currency"])
            customer = self._active("customers", job["customer_id"],
                                    "customer")
            if customer["account_balance_cents"] + amount > \
                    customer["credit_limit_cents"]:
                raise ConflictError(
                    "charging this to account exceeds the customer "
                    "credit limit")
            self.store.update("customers", customer["id"], {
                "account_balance_cents":
                    customer["account_balance_cents"] + amount})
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
                    "intake", "assessment", "estimate_approved") \
                    else "payment"
                return self._collect(fresh, amount_cents, method,
                                     kind, staff_id, reference,
                                     idempotency_key, gift_card_id)
            self._release_refunded_idempotency(
                idempotency_key, "add_payment")
            pid = self._idempotent(idempotency_key, "add_payment",
                                   fingerprint, create)
            return self._get("payments", pid, "payment")

    def collect_deposit(self, job_id, amount_cents=None,
                        method="cash", staff_id=0, reference="",
                        gift_card_id=0, idempotency_key=""):
        d.require_enum(method, "method", d.PAYMENT_METHODS)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] not in ("intake", "assessment",
                                     "estimate_approved"):
                raise ConflictError(
                    "deposits are collected before bench work "
                    "starts")
            deposits = self._net_deposits(job_id)
            # Pre-approval the basis is floored at the job
            # total too, so a lowered estimate can never
            # shrink the deposit collected.
            due = job["deposit_due_cents"] or d.percent_of(
                max(job["estimate_cents"],
                    job["subtotal_cents"]
                    - job["discount_cents"]),
                job["deposit_percent"])
            if amount_cents is None:
                amount_cents = due - deposits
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
            self._release_refunded_idempotency(
                idempotency_key, "collect_deposit")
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
            if payment["job_id"]:
                job = self._get("jobs", payment["job_id"], "job")
                if job["status"] == "disposed":
                    # Disposal is final: refunding afterwards
                    # would reopen a written-off balance and
                    # detach the accounting. Fail closed.
                    raise ConflictError(
                        "a disposed job is final; its payments "
                        "cannot be refunded")
            already = sum(r["amount_cents"] for r in self.store.find(
                "refunds", payment_id=payment_id))
            refundable = payment["amount_cents"] - already
            if amount_cents is None:
                amount_cents = refundable
            d.require_cents(amount_cents, "amount_cents", 1)
            if amount_cents > refundable:
                raise ValidationError(
                    f"refund exceeds the refundable {refundable}")
            if payment["job_id"]:
                job = self._get("jobs", payment["job_id"], "job")
                # The deposit floor follows the work-started
                # state, not the current label: a job held
                # from bench work / quality check has still
                # started work, so holding it cannot unlock a
                # refund below the deposit due.
                work_started = job["status"] in (
                    "bench_work", "quality_check", "ready",
                    "unclaimed") or (
                        job["status"] == "on_hold" and
                        job["hold_from"] in ("bench_work",
                                             "quality_check"))
                if work_started and \
                        self._job_paid(job["id"]) - amount_cents \
                        < job["deposit_due_cents"]:
                    raise ConflictError(
                        "bench work has started; a refund cannot "
                        "drop held money below the deposit due of "
                        f"{job['deposit_due_cents']}")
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
                self.store.update("customers", customer["id"], {
                    "account_balance_cents":
                        customer["account_balance_cents"]
                        - amount_cents})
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

    # -- gift cards / store credit --------------------------------------------------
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
                    seq = self.store.next_sequence("gift_card")
                    card_code = f"GC-{seq:06d}"
                if self.store.find_one("gift_cards", code=card_code) \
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
                    "cannot adjust a gift card past its expiry "
                    "date")
            new_balance = card["balance_cents"] + delta_cents
            if new_balance < 0:
                raise ValidationError(
                    "adjustment would make the balance negative")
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
        day = d.parse_date(as_of) if as_of else self.today()
        if day > self.today():
            raise ValidationError(
                "gift cards cannot be expired as of a future "
                "date")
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
        row = self.store.find_one("gift_cards", code=code)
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

    # -- retail sales ---------------------------------------------------------------
    def create_retail_sale(self, lines, customer_id=0, currency="",
                           discount_cents=0, discount_bps=0,
                           staff_id=0, method="cash",
                           gift_card_id=0, notes="",
                           idempotency_key=""):
        if not isinstance(lines, (list, tuple)) or not lines:
            raise ValidationError("a sale needs at least one line")
        d.require_enum(method, "method", d.PAYMENT_METHODS)
        d.require_cents(discount_cents, "discount_cents")
        d.require_int(discount_bps, "discount_bps", 0,
                      d.MAX_DISCOUNT_BPS)
        if discount_cents and discount_bps:
            raise ValidationError(
                "give discount_cents or discount_bps, not both")
        currency = d.validate_currency(
            currency or self.store.setting("currency", "USD"))
        with self.store.transaction():
            if customer_id:
                self._active("customers", customer_id, "customer")
            if method == "account" and not customer_id:
                raise ValidationError(
                    "an on-account sale needs a customer")
            fingerprint = self._fingerprint(
                "retail", customer_id, currency, method,
                json.dumps(lines, sort_keys=True, default=str),
                discount_cents, discount_bps, gift_card_id or 0,
                staff_id or 0, notes or "")
            def create():
                resolved = []
                seen_pieces = set()
                for line in lines:
                    if not isinstance(line, dict):
                        raise ValidationError(
                            "each sale line must be an object")
                    d.check_no_unknown(
                        line, {"item_id", "sku", "piece_id",
                               "description", "quantity",
                               "unit_price_cents"},
                        "sale line fields")
                    quantity = d.require_int(
                        line.get("quantity", 1), "quantity", 1,
                        d.MAX_QUANTITY)
                    item_id = piece_id = 0
                    if line.get("piece_id"):
                        piece_id = line["piece_id"]
                        if piece_id in seen_pieces:
                            raise ValidationError(
                                "the same piece cannot be sold twice "
                                "in one sale")
                        seen_pieces.add(piece_id)
                        if quantity != 1:
                            raise ValidationError(
                                "a restored piece is sold as one unit")
                        piece = self._active("pieces", piece_id,
                                             "piece")
                        if piece["status"] != "for_sale":
                            raise ConflictError(
                                "only a for_sale piece can be sold")
                        if piece["customer_id"]:
                            raise ConflictError(
                                "a customer-owned piece cannot be "
                                "sold")
                        if self._open_jobs_for_piece(piece_id):
                            raise ConflictError(
                                "a piece with an open repair "
                                "job cannot be sold")
                        description = line.get("description") or \
                            f"{piece['brand'] or 'Restored'} " \
                            f"{piece['piece_type']} piece " \
                            f"({piece['tag_code']})"
                        if "unit_price_cents" not in line and \
                                not piece["declared_value_cents"]:
                            # A declared value of 0 is not a
                            # price: selling by default would
                            # give the piece away for nothing.
                            raise ValidationError(
                                "this for_sale piece has a "
                                "declared value of 0, so the sale "
                                "line needs an explicit "
                                "unit_price_cents greater than 0")
                        if "unit_price_cents" not in line and \
                                piece["declared_value_cents"] and \
                                piece["currency"] != currency:
                            raise ConflictError(
                                "the piece's declared value is "
                                f"in {piece['currency']} but the "
                                f"sale is in {currency}; give an "
                                "explicit unit_price_cents in "
                                "the sale currency")
                        price = line.get(
                            "unit_price_cents",
                            piece["declared_value_cents"])
                    elif line.get("item_id") or line.get("sku"):
                        item = self._active(
                            "inventory_items", line["item_id"],
                            "inventory item") if line.get("item_id") \
                            else self.get_inventory_by_sku(line["sku"])
                        if not item["active"]:
                            raise ConflictError(
                                f"item {item['sku']} is inactive")
                        item_id = item["id"]
                        description = line.get("description") or \
                            item["name"]
                        price = line.get("unit_price_cents",
                                         item["retail_price_cents"])
                    else:
                        description = line.get("description", "")
                        if "unit_price_cents" not in line:
                            raise ValidationError(
                                "a free-form line needs "
                                "unit_price_cents")
                        price = line["unit_price_cents"]
                    price = d.require_cents(price,
                                            "unit_price_cents")
                    if piece_id and price == 0:
                        raise ValidationError(
                            "a restored piece cannot be sold "
                            "for 0; give an explicit "
                            "unit_price_cents greater than 0")
                    resolved.append({
                        "item_id": item_id, "piece_id": piece_id,
                        "description": d.require_text(
                            description, "description", max_len=300),
                        "quantity": quantity,
                        "unit_price_cents": price,
                        "line_total_cents": quantity * price})
                subtotal = sum(r["line_total_cents"] for r in resolved)
                discount = discount_cents or d.bps_of(subtotal,
                                                      discount_bps)
                if discount > subtotal:
                    raise ValidationError(
                        "discount exceeds the subtotal")
                if subtotal and discount * 10000 > \
                        subtotal * d.MAX_DISCOUNT_BPS:
                    raise ValidationError(
                        "discount exceeds the maximum allowed share")
                total = subtotal - discount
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
                for line in resolved:
                    self.store.insert("retail_sale_lines", {
                        "sale_id": sale_id, **line,
                        "returned_quantity": 0, "refunded_cents": 0})
                    if line["item_id"]:
                        item = self._get("inventory_items",
                                         line["item_id"],
                                         "inventory item")
                        self._move_stock(item, -line["quantity"],
                                         "retail_sale",
                                         retail_sale_id=sale_id)
                    if line["piece_id"]:
                        self.store.update("pieces", line["piece_id"],
                                          {"status": "sold"})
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
                        self._require_account_currency(currency)
                        customer = self._active(
                            "customers", customer_id, "customer")
                        if customer["account_balance_cents"] + total \
                                > customer["credit_limit_cents"]:
                            raise ConflictError(
                                "sale exceeds the customer credit "
                                "limit")
                        self.store.update("customers", customer_id, {
                            "account_balance_cents":
                                customer["account_balance_cents"]
                                + total})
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
        paid = sum(p["amount_cents"] for p in self.store.find(
            "payments", retail_sale_id=sale_id))
        refunded = sum(r["amount_cents"] for r in self.store.find(
            "refunds", retail_sale_id=sale_id))
        detail["paid_cents"] = paid - refunded
        detail["refunded_cents"] = refunded
        return detail

    def list_retail_sales(self, customer_id=0, status=""):
        rows = self.store.all("retail_sales")
        if customer_id:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        if status:
            d.require_enum(status, "status",
                           d.RETAIL_SALE_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        return rows

    def return_retail_items(self, sale_id, returns, restock=True,
                            gift_card_id=0, refund_method=""):
        """Return items; refund is each line's discounted share.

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
        so the money is always routed somewhere recorded.
        """
        d.require_bool(restock, "restock")
        if refund_method:
            d.require_enum(
                refund_method, "refund_method",
                ("cash", "card", "bank_transfer", "other"))
        if not isinstance(returns, (list, tuple)) or not returns:
            raise ValidationError("returns must be a non-empty list")
        with self.store.transaction():
            sale = self._get("retail_sales", sale_id, "retail sale")
            if sale["status"] == "returned":
                raise ConflictError("sale is already fully returned")
            lines = {l["id"]: l for l in self.store.find(
                "retail_sale_lines", sale_id=sale_id)}
            # Exact discounted shares: allocate total over lines by
            # line_total weights, largest remainder, so shares sum
            # to the sale total to the cent.
            shares = _exact_shares(
                [lines[k]["line_total_cents"]
                 for k in sorted(lines)], sale["total_cents"])
            share_by_line = dict(zip(sorted(lines), shares))
            total_refund = 0
            plan = []
            seen = set()
            for entry in returns:
                if not isinstance(entry, dict):
                    raise ValidationError(
                        "each return must be an object")
                d.check_no_unknown(entry, {"line_id", "quantity"},
                                   "return fields")
                line_id = entry.get("line_id")
                if line_id in seen:
                    raise ValidationError(
                        "duplicate line in returns")
                seen.add(line_id)
                line = lines.get(line_id)
                if line is None:
                    raise ValidationError(
                        "return line does not belong to this sale")
                quantity = d.require_int(entry.get("quantity", 1),
                                         "quantity", 1,
                                         d.MAX_QUANTITY)
                remaining = line["quantity"] \
                    - line["returned_quantity"]
                if quantity > remaining:
                    raise ValidationError(
                        "return quantity exceeds what was sold")
                # Refund for the cumulative returned quantity minus
                # what was already refunded on this line.
                cumulative = share_by_line[line_id] * (
                    line["returned_quantity"] + quantity) \
                    // line["quantity"] \
                    if line["returned_quantity"] + quantity \
                    < line["quantity"] else share_by_line[line_id]
                refund = cumulative - line["refunded_cents"]
                total_refund += refund
                plan.append((line, quantity, refund))
            payment = None
            for candidate in self.store.find(
                    "payments", retail_sale_id=sale_id):
                payment = candidate
            if total_refund > 0 and payment is None:
                raise ConflictError(
                    "no payment on file to refund against")
            for line, quantity, refund in plan:
                self.store.update("retail_sale_lines", line["id"], {
                    "returned_quantity":
                        line["returned_quantity"] + quantity,
                    "refunded_cents":
                        line["refunded_cents"] + refund})
                if restock and line["item_id"]:
                    item = self._get("inventory_items",
                                     line["item_id"],
                                     "inventory item")
                    self._move_stock(item, quantity, "retail_return",
                                     retail_sale_id=sale_id)
                if line["piece_id"]:
                    self.store.update("pieces", line["piece_id"],
                                      {"status": "for_sale"})
            refund_routes = []
            if total_refund > 0:
                already = sum(r["amount_cents"] for r in
                              self.store.find(
                                  "refunds", payment_id=payment["id"]))
                if already + total_refund > payment["amount_cents"]:
                    raise ConflictError(
                        "returns would refund more than was paid")
                # Route the refund: original tender first, a
                # recorded fallback for whatever it cannot
                # take (dead gift card, settled account), so
                # a return is never stranded.
                if payment["method"] == "gift_card":
                    if gift_card_id:
                        # Explicit live same-currency card;
                        # _credit_gift_card fails closed on a
                        # dead or wrong-currency card.
                        refund_routes.append(
                            ("gift_card", total_refund,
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
                                ("gift_card", total_refund,
                                 card["id"], "retail return"))
                        else:
                            fallback = refund_method or "cash"
                            refund_routes.append((
                                fallback, total_refund, 0,
                                "retail return; original gift "
                                "card expired/cancelled, "
                                f"refunded by {fallback}"))
                elif payment["method"] == "account":
                    customer = self._get("customers",
                                         sale["customer_id"],
                                         "customer")
                    on_account = min(
                        customer["account_balance_cents"],
                        total_refund)
                    if on_account:
                        refund_routes.append(
                            ("account", on_account, 0,
                             "retail return"))
                        self.store.update("customers",
                                          customer["id"], {
                            "account_balance_cents":
                                customer["account_balance_cents"]
                                - on_account})
                    remainder = total_refund - on_account
                    if remainder:
                        fallback = refund_method
                        if not fallback:
                            settlements = [
                                p for p in self.store.find(
                                    "payments",
                                    customer_id=sale["customer_id"])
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
                        (payment["method"], total_refund, 0,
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
            refreshed = self.store.find("retail_sale_lines",
                                        sale_id=sale_id)
            if all(l["returned_quantity"] == l["quantity"]
                   for l in refreshed):
                status = "returned"
            elif any(l["returned_quantity"] for l in refreshed):
                status = "partially_returned"
            else:
                status = "completed"
            self.store.update("retail_sales", sale_id,
                              {"status": status})
            if total_refund > 0:
                # A return after invoicing must move the net
                # invoiced amount with it: credit child for
                # exactly the refund (total_delta 0 -- the
                # sale total stays gross, refunds are tracked
                # separately), so net invoiced always equals
                # what the customer kept.
                parent = None
                for invoice in self.store.find(
                        "invoices", retail_sale_id=sale_id):
                    if invoice["kind"] == "standard" and \
                            invoice["status"] != "void":
                        parent = invoice
                if parent:
                    self._create_invoice(
                        "credit", 0, sale_id, sale["customer_id"],
                        sale["currency"], -total_refund,
                        parent["id"],
                        [("Retail return", 1, -total_refund,
                          -total_refund)],
                        "retail return", total_delta_cents=0)
                self._sync_retail_invoice_status(sale_id)
            detail = self.retail_sale_detail(sale_id)
            detail["refund_cents"] = total_refund
            detail["refund_routes"] = [
                {"method": method, "amount_cents": amount,
                 "gift_card_id": card_id}
                for method, amount, card_id, _reason
                in refund_routes]
            return detail

    # -- invoices ---------------------------------------------------------------------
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
                    # Invoice only what the customer kept.
                    gross -= refunded
                    lines.append(("Returns", 1, -refunded,
                                  -refunded))
            invoice_id = self._create_invoice(
                "standard", job_id, retail_sale_id, customer_id,
                currency, gross, 0, lines, notes)
            if job_id:
                self._sync_invoice_status(job_id)
            else:
                self._sync_retail_invoice_status(retail_sale_id)
            return self.invoice_detail(invoice_id)

    def _create_invoice(self, kind, job_id, retail_sale_id,
                        customer_id, currency, gross, parent_id,
                        lines, notes, total_delta_cents=0):
        vat_bps = self._setting_int("vat_bps")
        # Gross is VAT-inclusive; net rounds half up, VAT is the
        # remainder so net + VAT always equals gross exactly.
        if gross >= 0:
            net = (gross * 10000 * 2 + (10000 + vat_bps)) \
                // (2 * (10000 + vat_bps)) if vat_bps else gross
        else:
            net = -(((-gross) * 10000 * 2 + (10000 + vat_bps))
                    // (2 * (10000 + vat_bps))) if vat_bps else gross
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
        """Move the job/sale total by a supplementary (+amount)
        or credit (-amount) invoice so the amount owed always
        equals the net invoiced amount."""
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
            if parent["retail_sale_id"]:
                # A retail sale is paid in full at the till
                # and has no payment path afterwards, so a
                # supplementary charge would be uncollectable.
                raise ConflictError(
                    "supplementary invoices are not available "
                    "on retail sales; ring up a new sale for "
                    "additional charges")
            # Bounded: cumulative manual supplementary charges
            # may not exceed the parent gross, and each one raises
            # the job/sale total so the balance tracks the net
            # invoiced amount. (Storage-accrual supplementary
            # invoices are created internally, tied to the exact
            # fee, and carry total_delta_cents=0.)
            manual = sum(i["gross_cents"] for i in self.store.find(
                "invoices", parent_invoice_id=parent_invoice_id)
                if i["kind"] == "supplementary"
                and i["status"] != "void"
                and i.get("total_delta_cents"))
            if manual + amount_cents > parent["gross_cents"]:
                raise ValidationError(
                    "supplementary charges exceed the parent "
                    "invoice gross")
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
            if parent["retail_sale_id"]:
                raise ConflictError(
                    "manual credit invoices are not available "
                    "on retail sales; return the items and the "
                    "credit invoice is issued automatically")
            children = [i for i in self.store.find(
                "invoices", parent_invoice_id=parent_invoice_id)
                if i["status"] != "void"]
            credited = sum(-i["gross_cents"] for i in children
                           if i["kind"] == "credit")
            supplementary = sum(i["gross_cents"] for i in children
                                if i["kind"] == "supplementary")
            # Net invoiced (parent + supplementary - credits)
            # can never go below zero.
            if credited + amount_cents > \
                    parent["gross_cents"] + supplementary:
                raise ValidationError(
                    "credits exceed the net invoiced amount")
            job = self._get("jobs", parent["job_id"], "job")
            if job["total_cents"] - amount_cents < \
                    self._job_paid(job["id"]):
                raise ConflictError(
                    "this credit would take the job total "
                    "below the amount already paid, stranding a "
                    "refund owed; refund the customer first, "
                    "then credit")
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
            if invoice["job_id"]:
                job = self._get("jobs", invoice["job_id"], "job")
                if job["status"] == "disposed":
                    # Disposal is final: voiding a standard,
                    # supplementary or credit invoice afterwards
                    # would detach net invoiced from the amount
                    # collected/written off. Fail closed.
                    raise ConflictError(
                        "a disposed job is final; its invoices "
                        "cannot be voided")
            children = [i for i in self.store.find(
                "invoices", parent_invoice_id=invoice_id)
                if i["status"] != "void"]
            if children:
                raise ConflictError(
                    "void the supplementary/credit invoices first")
            if invoice["kind"] in ("supplementary", "credit") \
                    and not invoice.get("total_delta_cents"):
                # Storage/return/write-off children carry no
                # total delta; voiding one would detach the
                # net invoiced amount from the amount owed.
                raise ConflictError(
                    "this invoice records storage, a return or "
                    "a write-off and cannot be voided")
            if invoice["job_id"] and \
                    invoice.get("total_delta_cents", 0) > 0:
                job = self._get("jobs", invoice["job_id"], "job")
                if job["total_cents"] \
                        - invoice["total_delta_cents"] < \
                        self._job_paid(job["id"]):
                    raise ConflictError(
                        "voiding this supplementary invoice "
                        "would take the job total below the "
                        "amount already paid; refund first")
            self.store.update("invoices", invoice_id, {
                "status": "void",
                "notes": (invoice["notes"] +
                          (f" Void: {reason}" if reason else "")
                          ).strip()})
            self.store.retire_identifier("invoice",
                                         invoice["number"])
            # Voiding a supplementary/credit invoice reverses
            # its effect on the job/sale total.
            if invoice.get("total_delta_cents"):
                self._apply_invoice_delta(
                    invoice, -invoice["total_delta_cents"])
            if invoice["job_id"]:
                self._sync_invoice_status(invoice["job_id"])
            elif invoice["retail_sale_id"]:
                self._sync_retail_invoice_status(
                    invoice["retail_sale_id"])
            return self.invoice_detail(invoice_id)

    def _sync_invoice_status(self, job_id):
        invoice = self._live_standard_invoice(job_id)
        if not invoice:
            return
        # Paid means the net invoiced amount (standard +
        # supplementary - credits, storage included) is covered,
        # so a storage accrual or supplementary charge reopens a
        # previously paid invoice.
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

    def _sync_retail_invoice_status(self, sale_id):
        live = [i for i in self.store.find(
            "invoices", retail_sale_id=sale_id)
            if i["status"] != "void"]
        if not live:
            return
        net_invoiced = sum(i["gross_cents"] for i in live)
        paid = sum(p["amount_cents"] for p in self.store.find(
            "payments", retail_sale_id=sale_id)) - sum(
                r["amount_cents"] for r in self.store.find(
                    "refunds", retail_sale_id=sale_id))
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
        row = self.store.find_one("invoices", number=number)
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

    # -- claims -----------------------------------------------------------------------
    def _compute_claim_cap(self, declared, total_cents,
                           multiplier=None):
        if multiplier is None:
            multiplier = self._setting_int("claim_cap_multiplier")
        by_total = total_cents * multiplier
        # Zero multiplier (or zero basis) is a zero cap --
        # the explicit way to ask for no liability -- never
        # a fallback to the full declared value.
        if declared:
            return min(declared, by_total)
        return by_total

    def claim_cap(self, job):
        # Frozen at job intake (claim_cap_cents); the recomputed
        # form is only a fallback for rows predating the column.
        if "claim_cap_cents" in job and \
                job["claim_cap_cents"] is not None:
            return job["claim_cap_cents"]
        return self._compute_claim_cap(
            job["declared_value_cents"], job["total_cents"])

    def add_claim(self, job_id, claimed_cents, kind="damage",
                  description=""):
        d.require_cents(claimed_cents, "claimed_cents", 1)
        d.require_enum(kind, "kind", d.CLAIM_KINDS)
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] in ("cancelled", "disposed"):
                raise ConflictError(
                    f"cannot claim against a {job['status']} job")
            # Frozen at intake: the job's snapshot, never the
            # piece's current declared value or current total.
            declared_currency = job.get("declared_currency") or ""
            if job["declared_value_cents"] and \
                    declared_currency and \
                    declared_currency != job["currency"]:
                raise ConflictError(
                    "the frozen declared value is in "
                    f"{declared_currency} but the job is in "
                    f"{job['currency']}; currencies are never "
                    "converted")
            frozen = job["declared_value_cents"]
            cap = self.claim_cap(job)
            cid = self.store.insert("claims", {
                "job_id": job_id, "piece_id": job["piece_id"],
                "kind": kind, "status": "open",
                "currency": job["currency"],
                "claimed_cents": claimed_cents,
                "approved_cents": 0, "paid_cents": 0,
                "cap_cents": cap, "frozen_declared_cents": frozen,
                "description": d.optional_text(description,
                                               "description"),
                "created_at": self._stamp(), "resolved_at": ""})
            return self._get("claims", cid, "claim")

    def _aggregate_approved(self, job_id, exclude_id=0):
        return sum(c["approved_cents"] for c in self.store.find(
            "claims", job_id=job_id)
            if c["id"] != exclude_id
            and c["status"] in ("approved", "paid"))

    def set_claim_status(self, claim_id, status, approved_cents=None):
        d.require_enum(status, "status", d.CLAIM_STATUSES)
        with self.store.transaction():
            claim = self._get("claims", claim_id, "claim")
            if status == "approved":
                job = self._get("jobs", claim["job_id"], "job")
                if job["status"] in ("cancelled", "disposed"):
                    raise ConflictError(
                        f"cannot approve a claim on a "
                        f"{job['status']} job")
            transitions = {
                "open": ("investigating", "approved", "rejected"),
                "investigating": ("approved", "rejected"),
                "approved": (),
                "rejected": (),
                "paid": (),
            }
            if status not in transitions[claim["status"]]:
                raise ConflictError(
                    f"claim cannot move from {claim['status']} to "
                    f"{status}")
            updates = {"status": status}
            if status == "approved":
                amount = claim["claimed_cents"] \
                    if approved_cents is None else d.require_cents(
                        approved_cents, "approved_cents", 1)
                if amount > claim["claimed_cents"]:
                    raise ValidationError(
                        "approved amount exceeds the claimed amount")
                aggregate = self._aggregate_approved(
                    claim["job_id"], exclude_id=claim_id)
                cap = self.claim_cap(job)
                if aggregate + amount > cap:
                    raise ValidationError(
                        "aggregate approved claims would exceed "
                        f"the liability cap of {cap}")
                updates["approved_cents"] = amount
            if status == "rejected":
                updates["resolved_at"] = self._stamp()
            self.store.update("claims", claim_id, updates)
            return self._get("claims", claim_id, "claim")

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
            if claim["status"] != "approved":
                raise ConflictError(
                    "only an approved claim can be paid")
            job = self._get("jobs", claim["job_id"], "job")
            if job["status"] in ("cancelled", "disposed"):
                raise ConflictError(
                    f"cannot pay a claim on a {job['status']} job")
            remaining = claim["approved_cents"] \
                - claim["paid_cents"]
            if amount_cents is None:
                amount_cents = remaining
            d.require_cents(amount_cents, "amount_cents", 1)
            if amount_cents > remaining:
                raise ValidationError(
                    "claim payment exceeds the approved remainder")
            paid = claim["paid_cents"] + amount_cents
            self.store.insert("payouts", {
                "kind": "claim", "claim_id": claim_id,
                "gift_card_id": 0, "amount_cents": amount_cents,
                "method": method, "currency": claim["currency"],
                "reference": d.optional_text(reference, "reference"),
                "created_at": self._stamp()})
            self.store.update("claims", claim_id, {
                "paid_cents": paid,
                "status": "paid" if paid == claim["approved_cents"]
                else "approved",
                "resolved_at": self._stamp()
                if paid == claim["approved_cents"] else ""})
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

    # -- expenses -----------------------------------------------------------------------
    def add_expense(self, category, description, amount_cents,
                    currency="", spent_on="", notes=""):
        d.require_enum(category, "category", d.EXPENSE_CATEGORIES)
        d.require_cents(amount_cents, "amount_cents", 1)
        currency = d.validate_currency(
            currency or self.store.setting("currency", "USD"))
        spent = d.parse_date(spent_on, "spent_on") if spent_on \
            else self.today()
        if spent > self.today():
            raise ValidationError("spent_on cannot be in the future")
        with self.store.transaction():
            eid = self.store.insert("expenses", {
                "category": category,
                "description": d.require_text(description,
                                              "description",
                                              max_len=300),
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

    # -- bench assignments, shifts, payroll ----------------------------------------------
    def assign_job(self, job_id, staff_id, stage="other", notes="",
                   rework=False):
        d.require_enum(stage, "stage", d.ASSIGNMENT_STAGES)
        d.require_bool(rework, "rework")
        with self.store.transaction():
            job = self._get("jobs", job_id, "job")
            if job["status"] in d.TERMINAL_JOB_STATUSES:
                raise ConflictError(
                    "cannot assign a finished job")
            staff = self._active("staff", staff_id, "staff")
            duplicate = [a for a in self.store.find(
                "assignments", job_id=job_id, staff_id=staff_id)
                if a["stage"] == stage
                and a["status"] in ("assigned", "in_progress")]
            if duplicate:
                raise ConflictError(
                    "this staff member already has an open "
                    "assignment at this stage")
            # Piece rate is paid once per stage per job, so a
            # second open assignment for the same stage (to
            # anyone) is blocked unless declared as rework --
            # otherwise both could finish and be paid.
            open_stage = [a for a in self.store.find(
                "assignments", job_id=job_id)
                if a["stage"] == stage
                and a["status"] in ("assigned", "in_progress")]
            if open_stage and not rework:
                raise ConflictError(
                    "this stage already has an open assignment "
                    "on this job; finish or cancel it first, or "
                    "assign as rework")
            done_stage = [a for a in self.store.find(
                "assignments", job_id=job_id)
                if a["stage"] == stage and a["status"] == "done"]
            if done_stage and not rework:
                raise ConflictError(
                    "this stage is already done on this job; "
                    "assign it as rework to pay piece rate again")
            aid = self.store.insert("assignments", {
                "job_id": job_id, "staff_id": staff_id,
                "stage": stage, "status": "assigned",
                "piece_rate_bps": staff["piece_rate_bps"],
                "started_at": "", "finished_at": "", "minutes": 0,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp(),
                "piece_cents": 0, "rework": 1 if rework else 0})
            return self._get("assignments", aid, "assignment")

    def _require_assignment_start(self, job):
        """Bench assignments earn piece pay, so one may start
        only while the job is actually at the bench: bench
        work or quality check (both imply estimate approval
        and deposit), or on hold from one of those stages.
        Starting in a later stage (ready, collected,
        unclaimed, disposed) is refused, so piece pay can
        never be created entirely after bench work is over;
        assigning in a later stage is harmless only because
        the assignment can never be started there."""
        if job["status"] in d.WORK_JOB_STATUSES:
            return
        if job["status"] == "on_hold" and job["hold_from"] in \
                d.WORK_JOB_STATUSES:
            return
        raise ConflictError(
            "cannot start an assignment while the job is "
            f"{job['status']}; an assignment can start only "
            "in bench work or quality check (or on hold from "
            "one of those), so piece pay is earned only on "
            "bench-stage work after estimate approval and "
            "deposit")

    def _require_assignment_finish(self, job):
        """Finishing is late recording of work that was
        started at the bench (starting is gated to bench
        work / quality check), so it stays allowed in the
        later stages -- ready, collected, unclaimed,
        disposed -- and on hold from bench work / quality
        check. Intake/assessment/estimate-approved, a job
        held before bench work, and a cancelled job can
        never earn piece pay."""
        if job["status"] in d.WORK_JOB_STATUSES + (
                "ready", "unclaimed", "collected", "disposed"):
            return
        if job["status"] == "on_hold" and job["hold_from"] in \
                d.WORK_JOB_STATUSES:
            return
        raise ConflictError(
            "cannot finish an assignment while the job is "
            f"{job['status']}; piece pay is earned only on "
            "bench-stage work after estimate approval and "
            "deposit")

    def start_assignment(self, assignment_id, at=""):
        with self.store.transaction():
            assignment = self._get("assignments", assignment_id,
                                   "assignment")
            if assignment["status"] != "assigned":
                raise ConflictError(
                    "only an assigned assignment can start")
            moment = d.parse_timestamp(at, "at", self.shop_tz()) \
                if at else self.now()
            if moment > self.now():
                raise ValidationError(
                    "an assignment cannot start in the future")
            job = self._get("jobs", assignment["job_id"], "job")
            self._require_assignment_start(job)
            self.store.update("assignments", assignment_id, {
                "status": "in_progress",
                "started_at": moment.isoformat()})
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
            if moment > self.now():
                raise ValidationError(
                    "an assignment cannot finish in the future; "
                    "piece pay is earned when the work is done")
            started = d.parse_timestamp(assignment["started_at"])
            minutes = int((moment - started).total_seconds() // 60)
            if minutes < 0:
                raise ValidationError(
                    "finish time is before the start time")
            job = self._get("jobs", assignment["job_id"], "job")
            self._require_assignment_finish(job)
            if not assignment.get("rework") and any(
                    a["id"] != assignment_id
                    and a["stage"] == assignment["stage"]
                    and a["status"] == "done"
                    and not a.get("rework")
                    for a in self.store.find(
                        "assignments",
                        job_id=assignment["job_id"])):
                raise ConflictError(
                    "this stage was already finished and paid "
                    "piece rate on this job; a second finish "
                    "must be assigned as rework")
            # Snapshot the piece amount at finish: later job-total
            # changes never rewrite earned piece pay.
            job = self._get("jobs", assignment["job_id"], "job")
            piece_cents = d.bps_of(job["total_cents"],
                                   assignment["piece_rate_bps"])
            self.store.update("assignments", assignment_id, {
                "status": "done", "finished_at": moment.isoformat(),
                "minutes": minutes, "piece_cents": piece_cents})
            return self._get("assignments", assignment_id,
                             "assignment")

    def cancel_assignment(self, assignment_id):
        with self.store.transaction():
            assignment = self._get("assignments", assignment_id,
                                   "assignment")
            if assignment["status"] == "done":
                raise ConflictError(
                    "a finished assignment cannot be cancelled")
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

    def bench_board(self):
        board = {}
        for assignment in self.list_assignments():
            if assignment["status"] in ("assigned", "in_progress"):
                board.setdefault(assignment["staff_id"],
                                 []).append(assignment)
        return board

    def add_shift(self, staff_id, starts_at, ends_at, notes=""):
        start = d.parse_timestamp(starts_at, "starts_at",
                                  self.shop_tz())
        end = d.parse_timestamp(ends_at, "ends_at", self.shop_tz())
        if end <= start:
            raise ValidationError("shift must end after it starts")
        minutes = int((end - start).total_seconds() // 60)
        if minutes > 24 * 60:
            raise ValidationError("a shift cannot exceed 24 hours")
        with self.store.transaction():
            staff = self._active("staff", staff_id, "staff")
            for shift in self.store.find("shifts", staff_id=staff_id):
                if shift["deleted_at"]:
                    continue
                other_start = d.parse_timestamp(shift["starts_at"])
                other_end = d.parse_timestamp(shift["ends_at"])
                if start < other_end and other_start < end:
                    raise ConflictError(
                        "shift overlaps an existing shift")
            sid = self.store.insert("shifts", {
                "staff_id": staff_id,
                "starts_at": start.isoformat(),
                "ends_at": end.isoformat(), "minutes": minutes,
                "hourly_rate_cents": staff["hourly_rate_cents"],
                "currency": self.store.setting("currency", "USD"),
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

        Rates are the snapshots taken when each shift, assignment
        and payment was recorded, so later rate changes never
        rewrite history.
        """
        staff = self._get("staff", staff_id, "staff")
        start = d.parse_date(date_from, "date_from") if date_from \
            else None
        end = d.parse_date(date_to, "date_to") if date_to else None
        if start and end and end < start:
            raise ValidationError("date_to is before date_from")

        def in_range(day):
            return (start is None or day >= start) and \
                (end is None or day <= end)

        by_currency = {}

        def bucket(currency):
            return by_currency.setdefault(currency, {
                "hourly_cents": 0, "piece_cents": 0,
                "commission_cents": 0, "total_cents": 0,
                "shift_minutes": 0, "assignments_done": 0})

        for shift in self.list_shifts(staff_id=staff_id):
            day = d.parse_timestamp(shift["starts_at"]).astimezone(
                self.shop_tz()).date()
            # A future shift is scheduling, not work done:
            # it earns nothing until its day arrives, even
            # when the requested range extends into the
            # future.
            if day > self.today() or not in_range(day):
                continue
            entry = bucket(shift["currency"]
                           or self.store.setting("currency", "USD"))
            entry["hourly_cents"] += \
                shift["minutes"] * shift["hourly_rate_cents"] // 60
            entry["shift_minutes"] += shift["minutes"]
        for assignment in self.list_assignments(staff_id=staff_id,
                                                status="done"):
            day = d.parse_timestamp(
                assignment["finished_at"]).astimezone(
                    self.shop_tz()).date()
            if not in_range(day):
                continue
            job = self.store.get("jobs", assignment["job_id"])
            if not job or job["status"] == "cancelled":
                # No piece pay for a cancelled job, however
                # the done assignment got there.
                continue
            entry = bucket(job["currency"])
            entry["piece_cents"] += assignment.get(
                "piece_cents", 0)
            entry["assignments_done"] += 1
        payments_by_id = {p["id"]: p
                          for p in self.store.all("payments")}
        for payment in self.list_payments(staff_id=staff_id):
            # Commission is earned on money actually received:
            # gift-card redemption and on-account charges are not
            # receipts (the card sale / account settlement is).
            if payment["method"] in ("gift_card", "account"):
                continue
            day = d.parse_timestamp(payment["created_at"]).astimezone(
                self.shop_tz()).date()
            if not in_range(day):
                continue
            entry = bucket(payment["currency"])
            entry["commission_cents"] += d.bps_of(
                payment["amount_cents"], payment["commission_bps"])
        # Refunded money earns no commission: subtract the
        # commission share of each refund in the period it was
        # refunded, at the original payment's snapshot rate.
        for refund in self.store.all("refunds"):
            payment = payments_by_id.get(refund["payment_id"])
            if not payment or payment["staff_id"] != staff_id:
                continue
            if payment["method"] in ("gift_card", "account"):
                continue
            day = d.parse_timestamp(refund["created_at"]).astimezone(
                self.shop_tz()).date()
            if not in_range(day):
                continue
            entry = bucket(refund["currency"])
            entry["commission_cents"] -= d.bps_of(
                refund["amount_cents"], payment["commission_bps"])
        # Cancelling a gift card pays its remaining balance
        # back out, so the sale commission on that balance is
        # reversed in the period of the payout (at the sale's
        # snapshot rate, capped at the amount the commission
        # was earned on). The redeemed share keeps its
        # commission; an expired balance is kept by the shop
        # and is not reversed.
        for payout in self.store.all("payouts"):
            if payout["kind"] != "gift_card_refund":
                continue
            sale = next(
                (p for p in payments_by_id.values()
                 if p["kind"] == "gift_card_sale"
                 and p["gift_card_id"] == payout["gift_card_id"]),
                None)
            if not sale or sale["staff_id"] != staff_id:
                continue
            day = d.parse_timestamp(payout["created_at"]) \
                .astimezone(self.shop_tz()).date()
            if not in_range(day):
                continue
            entry = bucket(payout["currency"])
            entry["commission_cents"] -= d.bps_of(
                min(payout["amount_cents"],
                    sale["amount_cents"]),
                sale["commission_bps"])
        for entry in by_currency.values():
            entry["total_cents"] = entry["hourly_cents"] \
                + entry["piece_cents"] + entry["commission_cents"]
        return {"staff_id": staff_id, "staff_name": staff["name"],
                "date_from": date_from, "date_to": date_to,
                "by_currency": by_currency}

    # -- demo seed ------------------------------------------------------------------------
    def seed_demo(self, data):
        if not isinstance(data, dict):
            raise ValidationError("demo data must be an object")
        d.check_no_unknown(data, {"settings", "customers", "staff",
                                  "services", "inventory", "pieces",
                                  "stones", "jobs", "gift_cards",
                                  "expenses"},
                           "demo sections")
        counts = {}
        with self.store.transaction():
            # Idempotent: a complete demo already on file is a
            # no-op, not a uniqueness conflict.
            demo_emails = {e.get("email", "").lower() for e in
                           data.get("customers", []) if e.get("email")}
            demo_codes = {e.get("code") for e in
                          data.get("services", []) if e.get("code")}
            if demo_emails and demo_codes and demo_emails <= {
                    c["email"].lower() for c in
                    self.store.all("customers")} and demo_codes <= {
                    s["code"] for s in
                    self.store.all("service_catalog")}:
                return {"already_seeded": True,
                        "customers": len(data.get("customers", [])),
                        "staff": len(data.get("staff", [])),
                        "services": len(data.get("services", [])),
                        "inventory": len(data.get("inventory", [])),
                        "pieces": len(data.get("pieces", [])),
                        "jobs": len(data.get("jobs", [])),
                        "gift_cards": len(data.get("gift_cards", [])),
                        "expenses": len(data.get("expenses", []))}
            existing = sum(len(self.store.all(table)) for table in
                           ("customers", "staff", "service_catalog",
                            "inventory_items", "pieces", "jobs"))
            if existing:
                raise ConflictError(
                    "demo seed needs an empty database; this one "
                    "already holds studio records")
            if data.get("settings"):
                self.update_settings(**data["settings"])
            customer_ids = []
            for entry in data.get("customers", []):
                customer_ids.append(
                    self.add_customer(**entry)["id"])
            counts["customers"] = len(customer_ids)
            staff_ids = [self.add_staff(**e)["id"]
                         for e in data.get("staff", [])]
            counts["staff"] = len(staff_ids)
            for entry in data.get("services", []):
                self.add_service(**entry)
            counts["services"] = len(data.get("services", []))
            for entry in data.get("inventory", []):
                self.add_inventory_item(**entry)
            counts["inventory"] = len(data.get("inventory", []))
            piece_ids = []
            for entry in data.get("pieces", []):
                entry = dict(entry)
                index = entry.pop("customer_index", None)
                if index is not None:
                    entry["customer_id"] = customer_ids[index]
                piece_ids.append(self.add_piece(**entry)["id"])
            counts["pieces"] = len(piece_ids)
            for entry in data.get("stones", []):
                entry = dict(entry)
                entry["piece_id"] = piece_ids[
                    entry.pop("piece_index")]
                self.add_stone(**entry)
            counts["stones"] = len(data.get("stones", []))
            job_ids = []
            for entry in data.get("jobs", []):
                entry = dict(entry)
                entry["customer_id"] = customer_ids[
                    entry.pop("customer_index")]
                entry["piece_id"] = piece_ids[
                    entry.pop("piece_index")]
                if "staff_index" in entry:
                    entry["assigned_staff_id"] = staff_ids[
                        entry.pop("staff_index")]
                job_ids.append(self.create_job(**entry)["id"])
            counts["jobs"] = len(job_ids)
            for entry in data.get("gift_cards", []):
                self.issue_gift_card(**entry)
            counts["gift_cards"] = len(data.get("gift_cards", []))
            for entry in data.get("expenses", []):
                self.add_expense(**entry)
            counts["expenses"] = len(data.get("expenses", []))
        return counts


def _exact_shares(weights, total):
    """Split total across weights exactly (largest remainder)."""
    weight_sum = sum(weights)
    if weight_sum == 0:
        shares = [0] * len(weights)
        if shares:
            shares[0] = total
        return shares
    shares, remainders = [], []
    for index, weight in enumerate(weights):
        exact = total * weight
        shares.append(exact // weight_sum)
        remainders.append((exact % weight_sum, index))
    leftover = total - sum(shares)
    for _, index in sorted(remainders, reverse=True)[:leftover]:
        shares[index] += 1
    return shares


def _validate_setting(key, value):
    if key in d.SETTING_INT_BOUNDS:
        if isinstance(value, str) and value.strip().lstrip("-") \
                .isdigit():
            value = int(value)
        low, high = d.SETTING_INT_BOUNDS[key]
        return str(d.require_int(value, key, low, high))
    if key == "currency":
        return d.validate_currency(value)
    if key == "timezone":
        return d.validate_timezone(value)
    if key == "shop_name":
        return d.require_text(value, key, max_len=200)
    raise ValidationError(f"unknown setting {key}")
