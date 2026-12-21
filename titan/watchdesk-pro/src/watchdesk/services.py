"""Business logic for WatchDesk Pro.

Every public mutation runs in one SQLite transaction and validates
before writing, so a rejected operation leaves no half-written
records. Money is integer minor units throughout. Prices, rates and
commission percentages are snapshotted onto tickets / assignments /
money rows at the moment they are used, so later catalog or pay
changes never rewrite history.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from . import domain as d
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


class WatchService:
    def __init__(self, db_path="watchdesk.db", clock=None):
        self.store = Store(db_path)
        self._clock = clock or (
            lambda: datetime.now(timezone.utc))

    def close(self):
        self.store.close()

    # -- time / settings ---------------------------------------------------
    def now(self):
        moment = self._clock()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc)

    def _tz(self):
        name = self.settings().get("timezone", "")
        if name:
            from zoneinfo import ZoneInfo
            return ZoneInfo(name)
        return datetime.now().astimezone().tzinfo

    def today(self):
        return self.now().astimezone(self._tz()).date()

    def _stamp(self):
        return d.format_timestamp(self.now())

    def settings(self):
        values = dict(d.DEFAULT_SETTINGS)
        for key, value in self.store.settings().items():
            if not key.startswith("_"):
                values[key] = value
        return values

    def _setting_int(self, key):
        return int(self.settings()[key])

    def update_settings(self, **values):
        with self.store.transaction():
            current = self.settings()
            cleaned = d.validate_settings(values, current)
            if "currency" in cleaned \
                    and cleaned["currency"] != current["currency"]:
                money_rows = sum(
                    len(self.store.rows(table))
                    for table in ("jobs", "payments", "refunds",
                                  "gift_cards", "retail_sales",
                                  "claims", "expenses", "invoices"))
                if money_rows:
                    raise ConflictError(
                        "shop currency cannot change after money "
                        "has been recorded", "CURRENCY_LOCKED")
            # Storage policy changes assess everything due under the
            # old policy first, so a rise never charges retroactively.
            if {"storage_fee_cents_per_day",
                    "storage_free_days"} & set(cleaned):
                self.accrue_storage_fees()
            for key, value in cleaned.items():
                self.store.set_setting(key, value)
            return self.settings()

    # -- helpers ------------------------------------------------------------
    def _require(self, table, row_id, label):
        row_id = d.require_int(row_id, f"{label}_id", 1)
        row = self.store.row(table, row_id)
        if row is None:
            raise NotFoundError(f"{label} {row_id} not found",
                                "NOT_FOUND")
        return row

    def get_customer(self, customer_id):
        return self._require("customers", customer_id, "customer")

    def get_staff(self, staff_id):
        return self._require("staff", staff_id, "staff")

    def get_service(self, service_id):
        return self._require("service_catalog", service_id, "service")

    def get_watch(self, watch_id):
        return self._require("watches", watch_id, "watch")

    def get_inventory_item(self, item_id):
        return self._require("inventory_items", item_id, "item")

    def get_job(self, job_id):
        return self._require("jobs", job_id, "job")

    def get_invoice(self, invoice_id):
        return self._require("invoices", invoice_id, "invoice")

    def get_gift_card(self, gift_card_id):
        return self._require("gift_cards", gift_card_id, "gift_card")

    def get_claim(self, claim_id):
        return self._require("claims", claim_id, "claim")

    def get_sale(self, sale_id):
        return self._require("retail_sales", sale_id, "sale")

    def get_assignment(self, assignment_id):
        return self._require("assignments", assignment_id,
                             "assignment")

    @staticmethod
    def _check_changes(changes, allowed, label):
        unknown = set(changes) - set(allowed)
        if unknown:
            raise ValidationError(
                f"unknown {label} field(s): "
                f"{', '.join(sorted(unknown))}", "FIELD")

    def _commission_snapshot(self, staff_id):
        if staff_id is None:
            return -1
        return self.get_staff(staff_id)["commission_bps"]

    def _require_account_currency(self, currency):
        """On-account balances are single-currency (shop) only.

        The account ledger has one balance and one credit limit per
        customer, so account tender in another currency would mix
        currencies in that scalar; refuse it instead."""
        if currency != self.settings()["currency"]:
            raise ValidationError(
                "on-account tender is only available in the shop "
                f"currency ({self.settings()['currency']}), not "
                f"{currency}", "CURRENCY")

    def _check_staff_active(self, staff_id):
        if staff_id is not None:
            staff = self.get_staff(staff_id)
            if not staff["active"]:
                raise ConflictError(
                    f"staff {staff_id} is inactive", "INACTIVE")

    # -- customers -----------------------------------------------------------
    def add_customer(self, name, phone="", email="", address="",
                     source="walk_in", credit_limit_cents=0,
                     notes=""):
        with self.store.transaction():
            name = d.require_text(name, "name", 200)
            phone = d.validate_phone(phone)
            email = d.validate_email(email)
            if not phone and not email:
                raise ValidationError(
                    "customer needs a phone or an email", "REQUIRED")
            source = d.require_choice(source, d.CUSTOMER_SOURCES,
                                      "source")
            credit = d.require_money(credit_limit_cents,
                                     "credit_limit_cents",
                                     allow_zero=True)
            self._check_customer_unique(email, phone)
            cid = self.store.insert("customers", {
                "name": name, "phone": phone, "email": email,
                "address": d.optional_text(address, "address", 500),
                "source": source, "credit_limit_cents": credit,
                "account_balance_cents": 0,
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp()})
            return self.get_customer(cid)

    def _check_customer_unique(self, email, phone, exclude_id=None):
        for other in self.store.rows("customers", "active=1"):
            if exclude_id and other["id"] == exclude_id:
                continue
            if email and other["email"] == email:
                raise ConflictError(
                    "an active customer already uses that email",
                    "DUPLICATE")
            if phone and d.normalize_phone(other["phone"]) == \
                    d.normalize_phone(phone):
                raise ConflictError(
                    "an active customer already uses that phone",
                    "DUPLICATE")

    def update_customer(self, customer_id, **changes):
        allowed = ("name", "phone", "email", "address", "source",
                   "credit_limit_cents", "notes", "reactivate")
        self._check_changes(changes, allowed, "customer")
        with self.store.transaction():
            customer = self.get_customer(customer_id)
            values = {}
            if "name" in changes:
                values["name"] = d.require_text(
                    changes["name"], "name", 200)
            if "phone" in changes:
                values["phone"] = d.validate_phone(changes["phone"])
            if "email" in changes:
                values["email"] = d.validate_email(changes["email"])
            if "address" in changes:
                values["address"] = d.optional_text(
                    changes["address"], "address", 500)
            if "source" in changes:
                values["source"] = d.require_choice(
                    changes["source"], d.CUSTOMER_SOURCES, "source")
            if "notes" in changes:
                values["notes"] = d.optional_text(changes["notes"],
                                                  "notes")
            if "credit_limit_cents" in changes:
                credit = d.require_money(
                    changes["credit_limit_cents"],
                    "credit_limit_cents", allow_zero=True)
                if credit < customer["account_balance_cents"]:
                    raise ValidationError(
                        "credit limit cannot drop below the current "
                        "account balance", "CREDIT_LIMIT")
                values["credit_limit_cents"] = credit
            if changes.get("reactivate"):
                values["active"] = 1
            merged = dict(customer, **values)
            if not merged["phone"] and not merged["email"]:
                raise ValidationError(
                    "customer needs a phone or an email", "REQUIRED")
            if merged["active"]:
                self._check_customer_unique(
                    merged["email"], merged["phone"],
                    exclude_id=customer_id)
            self.store.update("customers", customer_id, values)
            return self.get_customer(customer_id)

    def deactivate_customer(self, customer_id):
        with self.store.transaction():
            customer = self.get_customer(customer_id)
            if customer["account_balance_cents"] > 0:
                raise ConflictError(
                    "customer still owes money on account",
                    "BALANCE")
            for job in self.store.rows(
                    "jobs", "customer_id=?", (customer_id,)):
                if self.job_balance_cents(job) > 0 and \
                        job["status"] not in ("cancelled",
                                              "disposed"):
                    raise ConflictError(
                        f"job {job['claim_number']} still has a "
                        "balance", "BALANCE")
            self.store.update("customers", customer_id,
                              {"active": 0})
            return self.get_customer(customer_id)

    def list_customers(self, include_inactive=False, search=""):
        rows = self.store.rows("customers")
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        if search:
            needle = str(search).lower()
            rows = [r for r in rows if needle in r["name"].lower()
                    or needle in r["email"]
                    or needle in d.normalize_phone(r["phone"])]
        return rows

    # -- service catalog -----------------------------------------------------
    def add_service(self, code, name, category="other", unit="watch",
                    price_cents=0, turnaround_days=14,
                    warranty_days=None, notes=""):
        with self.store.transaction():
            code = d.validate_code(code)
            if self.store.one("service_catalog", "code=?", (code,)):
                raise ConflictError(
                    f"service code {code} already exists",
                    "DUPLICATE")
            if warranty_days is None:
                warranty_days = self._setting_int("warranty_days")
            sid = self.store.insert("service_catalog", {
                "code": code,
                "name": d.require_text(name, "name", 200),
                "category": d.require_choice(
                    category, d.SERVICE_CATEGORIES, "category"),
                "unit": d.require_choice(unit, d.PRICE_UNITS, "unit"),
                "price_cents": d.require_money(
                    price_cents, "price_cents", allow_zero=True),
                "turnaround_days": d.require_int(
                    turnaround_days, "turnaround_days", 0, 365),
                "warranty_days": d.require_int(
                    warranty_days, "warranty_days", 0, 3650),
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp()})
            return self.get_service(sid)

    def update_service(self, service_id, **changes):
        allowed = ("name", "category", "unit", "price_cents",
                   "turnaround_days", "warranty_days", "notes",
                   "reactivate")
        self._check_changes(changes, allowed, "service")
        with self.store.transaction():
            self.get_service(service_id)
            values = {}
            if "name" in changes:
                values["name"] = d.require_text(
                    changes["name"], "name", 200)
            if "category" in changes:
                values["category"] = d.require_choice(
                    changes["category"], d.SERVICE_CATEGORIES,
                    "category")
            if "unit" in changes:
                values["unit"] = d.require_choice(
                    changes["unit"], d.PRICE_UNITS, "unit")
            if "price_cents" in changes:
                values["price_cents"] = d.require_money(
                    changes["price_cents"], "price_cents",
                    allow_zero=True)
            if "turnaround_days" in changes:
                values["turnaround_days"] = d.require_int(
                    changes["turnaround_days"], "turnaround_days",
                    0, 365)
            if "warranty_days" in changes:
                values["warranty_days"] = d.require_int(
                    changes["warranty_days"], "warranty_days",
                    0, 3650)
            if "notes" in changes:
                values["notes"] = d.optional_text(changes["notes"],
                                                  "notes")
            if changes.get("reactivate"):
                values["active"] = 1
            self.store.update("service_catalog", service_id, values)
            return self.get_service(service_id)

    def deactivate_service(self, service_id):
        with self.store.transaction():
            self.get_service(service_id)
            self.store.update("service_catalog", service_id,
                              {"active": 0})
            return self.get_service(service_id)

    def list_services(self, category=None, include_inactive=False):
        rows = self.store.rows("service_catalog")
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        if category:
            d.require_choice(category, d.SERVICE_CATEGORIES,
                             "category")
            rows = [r for r in rows if r["category"] == category]
        return rows

    def find_service(self, code):
        code = d.validate_code(code)
        row = self.store.one("service_catalog", "code=?", (code,))
        if row is None:
            raise NotFoundError(f"service {code} not found",
                                "NOT_FOUND")
        return row

    # -- staff / shifts --------------------------------------------------------
    def add_staff(self, name, role="watchmaker", email="", phone="",
                  hourly_rate_cents=0, piece_rate_bps=0,
                  commission_bps=0, notes=""):
        with self.store.transaction():
            sid = self.store.insert("staff", {
                "name": d.require_text(name, "name", 200),
                "role": d.require_choice(role, d.STAFF_ROLES, "role"),
                "email": d.validate_email(email),
                "phone": d.validate_phone(phone),
                "hourly_rate_cents": d.require_money(
                    hourly_rate_cents, "hourly_rate_cents",
                    allow_zero=True),
                "piece_rate_bps": d.require_bps(piece_rate_bps,
                                                "piece_rate_bps"),
                "commission_bps": d.require_bps(commission_bps,
                                                "commission_bps"),
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp()})
            return self.get_staff(sid)

    def update_staff(self, staff_id, **changes):
        allowed = ("name", "role", "email", "phone",
                   "hourly_rate_cents", "piece_rate_bps",
                   "commission_bps", "notes", "reactivate")
        self._check_changes(changes, allowed, "staff")
        with self.store.transaction():
            self.get_staff(staff_id)
            values = {}
            if "name" in changes:
                values["name"] = d.require_text(
                    changes["name"], "name", 200)
            if "role" in changes:
                values["role"] = d.require_choice(
                    changes["role"], d.STAFF_ROLES, "role")
            if "email" in changes:
                values["email"] = d.validate_email(changes["email"])
            if "phone" in changes:
                values["phone"] = d.validate_phone(changes["phone"])
            if "hourly_rate_cents" in changes:
                values["hourly_rate_cents"] = d.require_money(
                    changes["hourly_rate_cents"],
                    "hourly_rate_cents", allow_zero=True)
            if "piece_rate_bps" in changes:
                values["piece_rate_bps"] = d.require_bps(
                    changes["piece_rate_bps"], "piece_rate_bps")
            if "commission_bps" in changes:
                values["commission_bps"] = d.require_bps(
                    changes["commission_bps"], "commission_bps")
            if "notes" in changes:
                values["notes"] = d.optional_text(changes["notes"],
                                                  "notes")
            if changes.get("reactivate"):
                values["active"] = 1
            self.store.update("staff", staff_id, values)
            return self.get_staff(staff_id)

    def deactivate_staff(self, staff_id):
        with self.store.transaction():
            self.get_staff(staff_id)
            open_assignments = self.store.rows(
                "assignments",
                "staff_id=? AND status IN ('assigned','in_progress')",
                (staff_id,))
            if open_assignments:
                raise ConflictError(
                    "staff member has open bench assignments",
                    "OPEN_WORK")
            self.store.update("staff", staff_id, {"active": 0})
            return self.get_staff(staff_id)

    def list_staff(self, include_inactive=False, role=None):
        rows = self.store.rows("staff")
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        if role:
            d.require_choice(role, d.STAFF_ROLES, "role")
            rows = [r for r in rows if r["role"] == role]
        return rows

    def add_shift(self, staff_id, starts_at, ends_at, notes=""):
        with self.store.transaction():
            staff = self.get_staff(staff_id)
            if not staff["active"]:
                raise ConflictError("staff member is inactive",
                                    "INACTIVE")
            start = d.parse_timestamp(starts_at, "starts_at",
                                      tz=self._tz())
            end = d.parse_timestamp(ends_at, "ends_at",
                                    tz=self._tz())
            if end <= start:
                raise ValidationError(
                    "shift must end after it starts", "RANGE")
            minutes = int((end - start).total_seconds() // 60)
            if minutes > 24 * 60:
                raise ValidationError(
                    "a shift cannot exceed 24 hours", "RANGE")
            for other in self.store.rows(
                    "shifts", "staff_id=? AND deleted_at=''",
                    (staff_id,)):
                o_start = d.parse_timestamp(other["starts_at"])
                o_end = d.parse_timestamp(other["ends_at"])
                if start < o_end and o_start < end:
                    raise ConflictError(
                        "shift overlaps an existing shift",
                        "OVERLAP")
            sid = self.store.insert("shifts", {
                "staff_id": staff_id,
                "starts_at": d.format_timestamp(start),
                "ends_at": d.format_timestamp(end),
                "minutes": minutes,
                "hourly_rate_cents": staff["hourly_rate_cents"],
                "deleted_at": "",
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            return self.store.row("shifts", sid)

    def list_shifts(self, staff_id=None, since=None, until=None):
        rows = [r for r in self.store.rows("shifts")
                if not r["deleted_at"]]
        if staff_id is not None:
            rows = [r for r in rows if r["staff_id"] == staff_id]
        if since:
            rows = [r for r in rows
                    if r["starts_at"][:10] >= str(since)]
        if until:
            rows = [r for r in rows
                    if r["starts_at"][:10] <= str(until)]
        return rows

    def delete_shift(self, shift_id):
        with self.store.transaction():
            shift = self._require("shifts", shift_id, "shift")
            if shift["deleted_at"]:
                raise ConflictError("shift already deleted",
                                    "DELETED")
            self.store.update("shifts", shift_id,
                              {"deleted_at": self._stamp()})
            return self.store.row("shifts", shift_id)

    # -- watch / clock registry ------------------------------------------------
    def _clean_watch_spec(self, spec):
        if not isinstance(spec, dict):
            raise ValidationError("watch spec must be an object",
                                  "TYPE")
        allowed = {"customer_id", "tag_code", "kind", "brand",
                   "model", "caliber", "movement_type", "serial",
                   "case_material", "strap_type", "condition",
                   "condition_notes", "photo_notes",
                   "insurance_value_cents", "fragile",
                   "acknowledged", "notes", "lines"}
        unknown = set(spec) - allowed
        if unknown:
            raise ValidationError(
                f"unknown watch field(s): "
                f"{', '.join(sorted(unknown))}", "FIELD")
        kind = d.require_choice(spec.get("kind", "wristwatch"),
                                d.ITEM_KINDS, "kind")
        condition = d.require_choice(
            spec.get("condition", "good"), d.ITEM_CONDITIONS,
            "condition")
        insurance = d.require_money(
            spec.get("insurance_value_cents", 0),
            "insurance_value_cents", allow_zero=True)
        fragile = spec.get("fragile", condition == "fragile")
        fragile = d.require_bool(fragile, "fragile")
        threshold = self._setting_int(
            "high_value_threshold_cents")
        high_value = bool(threshold and insurance >= threshold)
        acknowledged = d.require_bool(
            spec.get("acknowledged", False), "acknowledged")
        needs_ack = fragile or high_value or \
            condition in d.ACK_CONDITIONS
        if needs_ack and not acknowledged:
            reasons = []
            if fragile:
                reasons.append("fragile")
            if high_value:
                reasons.append("high-value")
            if condition in d.ACK_CONDITIONS:
                reasons.append(f"condition '{condition}'")
            raise ValidationError(
                "intake of a " + "/".join(reasons) + " piece needs "
                "the customer's recorded acknowledgment "
                "(acknowledged=true)", "ACK_REQUIRED")
        serial = d.validate_serial(spec.get("serial", ""))
        return {
            "kind": kind,
            "brand": d.optional_text(spec.get("brand", ""), "brand",
                                     120),
            "model": d.optional_text(spec.get("model", ""), "model",
                                     120),
            "caliber": d.optional_text(spec.get("caliber", ""),
                                       "caliber", 80),
            "movement_type": d.require_choice(
                spec.get("movement_type", "automatic"),
                d.MOVEMENT_TYPES, "movement_type"),
            "serial": serial,
            "case_material": d.require_choice(
                spec.get("case_material", "stainless_steel"),
                d.CASE_MATERIALS, "case_material"),
            "strap_type": d.optional_text(
                spec.get("strap_type", ""), "strap_type", 80),
            "condition": condition,
            "condition_notes": d.optional_text(
                spec.get("condition_notes", ""), "condition_notes"),
            "photo_notes": d.optional_text(
                spec.get("photo_notes", ""), "photo_notes"),
            "insurance_value_cents": insurance,
            "fragile": 1 if fragile else 0,
            "high_value": 1 if high_value else 0,
            "acknowledged": 1 if acknowledged else 0,
            "notes": d.optional_text(spec.get("notes", ""), "notes"),
        }

    def add_watch(self, customer_id=None, tag_code=None, **spec):
        with self.store.transaction():
            if customer_id is not None:
                customer = self.get_customer(customer_id)
                if not customer["active"]:
                    raise ConflictError("customer is inactive",
                                        "INACTIVE")
            spec.setdefault("customer_id", customer_id)
            cleaned = self._clean_watch_spec(spec)
            if cleaned["serial"]:
                clash = self.store.one(
                    "watches", "serial=? AND serial<>''",
                    (cleaned["serial"],))
                if clash:
                    raise ConflictError(
                        "a watch with that serial is already "
                        "registered", "DUPLICATE_SERIAL")
            if tag_code:
                tag = d.validate_tag(tag_code, "tag_code")
                if self.store.one("watches", "tag_code=?", (tag,)) \
                        or self.store.one(
                            "retired_identifiers",
                            "kind='tag' AND value=?", (tag,)):
                    raise ConflictError(
                        f"tag {tag} is already in use or retired",
                        "DUPLICATE")
            else:
                tag = f"WD-{self.store.next_counter('tag'):06d}"
                while self.store.one("watches", "tag_code=?",
                                     (tag,)):
                    tag = f"WD-{self.store.next_counter('tag'):06d}"
            wid = self.store.insert("watches", {
                "customer_id": customer_id, "tag_code": tag,
                "status": "registered",
                "created_at": self._stamp(), **cleaned})
            return self.get_watch(wid)

    def update_watch(self, watch_id, **changes):
        allowed = ("brand", "model", "caliber", "movement_type",
                   "serial", "case_material", "strap_type",
                   "condition", "condition_notes", "photo_notes",
                   "insurance_value_cents", "fragile",
                   "acknowledged", "notes", "customer_id")
        self._check_changes(changes, allowed, "watch")
        with self.store.transaction():
            watch = self.get_watch(watch_id)
            merged = dict(watch)
            for key, value in changes.items():
                merged[key] = value
            spec = {key: merged[key] for key in (
                "kind", "brand", "model", "caliber", "movement_type",
                "serial", "case_material", "strap_type", "condition",
                "condition_notes", "photo_notes",
                "insurance_value_cents", "notes")}
            spec["fragile"] = bool(merged["fragile"]) \
                if "fragile" not in changes else changes["fragile"]
            spec["acknowledged"] = bool(merged["acknowledged"]) \
                if "acknowledged" not in changes \
                else changes["acknowledged"]
            cleaned = self._clean_watch_spec(spec)
            # While the piece is on an active ticket (or a claim is
            # open on it), its owner, serial, insured value and
            # condition are frozen: rewriting them mid-job would
            # rewrite the claim cap and the ticket's ownership.
            sensitive = ("serial", "condition",
                         "insurance_value_cents", "fragile",
                         "acknowledged")
            changed_sensitive = [
                key for key in sensitive
                if cleaned[key] != watch[key]]
            owner_changed = "customer_id" in changes and \
                changes["customer_id"] != watch["customer_id"]
            if changed_sensitive or owner_changed:
                job_ids = [i["job_id"] for i in self.store.rows(
                    "job_items", "watch_id=?", (watch_id,))]
                locked = any(
                    self.get_job(jid)["status"]
                    in d.ACTIVE_JOB_STATUSES for jid in job_ids)
                if not locked and job_ids:
                    locked = any(
                        c["status"] in ("open", "investigating",
                                        "approved")
                        for c in self.store.rows("claims")
                        if c["job_id"] in job_ids)
                if locked:
                    raise ConflictError(
                        "owner, serial, insured value and "
                        "condition cannot change while the piece "
                        "is on an active job or an open claim",
                        "OPEN_JOB")
            if cleaned["serial"]:
                clash = self.store.one(
                    "watches",
                    "serial=? AND serial<>'' AND id<>?",
                    (cleaned["serial"], watch_id))
                if clash:
                    raise ConflictError(
                        "a watch with that serial is already "
                        "registered", "DUPLICATE_SERIAL")
            if "customer_id" in changes:
                if changes["customer_id"] is not None:
                    self.get_customer(changes["customer_id"])
                cleaned["customer_id"] = changes["customer_id"]
            self.store.update("watches", watch_id, cleaned)
            return self.get_watch(watch_id)

    def list_watches(self, customer_id=None, status=None, search=""):
        rows = self.store.rows("watches")
        if customer_id is not None:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        if status:
            d.require_choice(status, d.ITEM_STATUSES, "status")
            rows = [r for r in rows if r["status"] == status]
        if search:
            needle = str(search).lower()
            rows = [r for r in rows if needle in
                    " ".join(str(r[k]).lower() for k in (
                        "brand", "model", "caliber", "serial",
                        "tag_code"))]
        return rows

    def find_watch_by_serial(self, serial):
        serial = d.validate_serial(serial)
        if not serial:
            raise ValidationError("serial is required", "REQUIRED")
        row = self.store.one("watches", "serial=?", (serial,))
        if row is None:
            raise NotFoundError(
                f"no watch registered with serial {serial}",
                "NOT_FOUND")
        return row

    def find_watch_by_tag(self, tag_code):
        tag = d.validate_tag(tag_code, "tag_code")
        row = self.store.one("watches", "tag_code=?", (tag,))
        if row is None:
            raise NotFoundError(f"no watch with tag {tag}",
                                "NOT_FOUND")
        return row

    def watch_service_history(self, watch_id=None, serial=None):
        if serial is not None:
            watch = self.find_watch_by_serial(serial)
        else:
            watch = self.get_watch(watch_id)
        history = []
        for item in self.store.rows(
                "job_items", "watch_id=?", (watch["id"],)):
            job = self.get_job(item["job_id"])
            lines = self.store.rows(
                "job_lines", "item_id=?", (item["id"],))
            history.append({
                "job_id": job["id"],
                "claim_number": job["claim_number"],
                "status": job["status"],
                "intake_on": job["intake_on"],
                "ready_on": job["ready_on"],
                "picked_up_on": job["picked_up_on"],
                "warranty_until": job["warranty_until"],
                "is_warranty_rework": job["is_warranty_rework"],
                "lines": lines,
            })
        return {"watch": watch, "history": history,
                "job_count": len(history)}

    # -- jobs (intake tickets) -------------------------------------------------
    def _clean_line_spec(self, spec, item_kind):
        if not isinstance(spec, dict):
            raise ValidationError("line spec must be an object",
                                  "TYPE")
        allowed = {"service_code", "service_id", "description",
                   "category", "quantity", "unit_cents",
                   "warranty_days", "notes"}
        unknown = set(spec) - allowed
        if unknown:
            raise ValidationError(
                f"unknown line field(s): "
                f"{', '.join(sorted(unknown))}", "FIELD")
        quantity = d.require_int(spec.get("quantity", 1),
                                 "quantity", 1, d.MAX_QUANTITY)
        service = None
        if spec.get("service_code") or spec.get("service_id"):
            if spec.get("service_id"):
                service = self.get_service(spec["service_id"])
            else:
                service = self.find_service(spec["service_code"])
            if not service["active"]:
                raise ConflictError(
                    f"service {service['code']} is inactive",
                    "INACTIVE")
            if item_kind not in d.UNIT_ITEM_KINDS[service["unit"]]:
                raise ValidationError(
                    f"service {service['code']} is priced per "
                    f"{service['unit']} and cannot be charged on a "
                    f"{item_kind}", "UNIT_MISMATCH")
            if "unit_cents" in spec and \
                    spec["unit_cents"] != service["price_cents"]:
                raise ValidationError(
                    "a coded line always takes the catalog price; "
                    "use an uncoded line for one-off pricing",
                    "PRICE_SNAPSHOT")
            if quantity * service["price_cents"] > 10 ** 15:
                raise ValidationError(
                    "line total is unreasonably large", "RANGE")
            return {
                "service_id": service["id"],
                "service_code": service["code"],
                "category": service["category"],
                "description": d.optional_text(
                    spec.get("description", service["name"]),
                    "description", 300) or service["name"],
                "quantity": quantity,
                "unit_cents": service["price_cents"],
                "line_total_cents": quantity
                * service["price_cents"],
                "warranty_days": service["warranty_days"],
                "notes": d.optional_text(spec.get("notes", ""),
                                         "notes"),
            }
        description = d.require_text(spec.get("description", ""),
                                     "description", 300)
        if "unit_cents" not in spec:
            raise ValidationError(
                "an uncoded line needs unit_cents", "REQUIRED")
        unit = d.require_money(spec["unit_cents"], "unit_cents",
                               allow_zero=True)
        warranty = spec.get("warranty_days",
                            self._setting_int("warranty_days"))
        if quantity * unit > 10 ** 15:
            raise ValidationError(
                "line total is unreasonably large", "RANGE")
        return {
            "service_id": None, "service_code": "",
            "category": d.require_choice(
                spec.get("category", "other"),
                d.SERVICE_CATEGORIES, "category"),
            "description": description, "quantity": quantity,
            "unit_cents": unit,
            "line_total_cents": quantity * unit,
            "warranty_days": d.require_int(
                warranty, "warranty_days", 0, 3650),
            "notes": d.optional_text(spec.get("notes", ""), "notes"),
        }

    def _recompute_job(self, job_id):
        job = self.get_job(job_id)
        lines = self.store.rows("job_lines", "job_id=?", (job_id,))
        subtotal = sum(line["line_total_cents"] for line in lines)
        if subtotal > 10 ** 15:
            raise ValidationError(
                "job subtotal is unreasonably large", "RANGE")
        rush = d.percent_of(
            subtotal, d.RUSH_SURCHARGE_BPS[job["rush_level"]])
        base = subtotal + rush
        discount = d.percent_of(base, job["discount_bps"]) \
            + job["discount_fixed_cents"]
        cap = d.percent_of(base, self._setting_int(
            "max_discount_bps"))
        # A discount exactly at the cap is allowed; percent rounding
        # may put the bps part one cent over the rounded cap, so
        # compare against the unrounded bound too.
        if discount > cap and \
                discount * 10000 > base * self._setting_int(
                    "max_discount_bps") + 5000:
            raise ValidationError(
                "discount exceeds the maximum allowed "
                f"({self._setting_int('max_discount_bps')} bps of "
                "subtotal + rush)", "DISCOUNT_CAP")
        total = base - discount + job["storage_fee_cents"]
        deposit_due = (total * job["deposit_percent"] + 99) // 100 \
            if job["deposit_percent"] else 0
        warranty_days = max(
            [line["warranty_days"] for line in lines], default=0)
        self.store.update("jobs", job_id, {
            "subtotal_cents": subtotal, "rush_cents": rush,
            "discount_cents": discount, "total_cents": total,
            "deposit_due_cents": deposit_due,
            "warranty_days": warranty_days})
        return self.get_job(job_id)

    def _guard_total_not_below_collected(self, job_id):
        job = self.get_job(job_id)
        net_paid = self.job_paid_cents(job_id) \
            - self.job_refunded_cents(job_id)
        invoiced = sum(
            inv["total_cents"] for inv in self.store.rows(
                "invoices", "job_id=? AND status<>'void'", (job_id,)))
        floor = max(net_paid, invoiced)
        if job["total_cents"] < floor:
            raise ConflictError(
                "job total cannot drop below money already "
                "collected or invoiced; refund or void first",
                "TOTAL_FLOOR")

    def create_job(self, customer_id, items, rush_level="standard",
                   discount_bps=0, discount_fixed_cents=0,
                   deposit_percent=None, currency=None,
                   promised_on=None, intake_on=None, notes="",
                   is_warranty_rework=0, warranty_of_job_id=None):
        with self.store.transaction():
            customer = self.get_customer(customer_id)
            if not customer["active"]:
                raise ConflictError("customer is inactive",
                                    "INACTIVE")
            rush_level = d.require_choice(rush_level, d.RUSH_LEVELS,
                                          "rush_level")
            discount_bps = d.require_bps(discount_bps,
                                         "discount_bps")
            discount_fixed = d.require_money(
                discount_fixed_cents, "discount_fixed_cents",
                allow_zero=True)
            if deposit_percent is None:
                deposit_percent = self._setting_int(
                    "deposit_percent")
            deposit_percent = d.require_int(
                deposit_percent, "deposit_percent", 0, 100)
            currency = d.validate_currency(
                currency or self.settings()["currency"])
            intake = d.parse_date(intake_on, "intake_on",
                                  allow_empty=True) or self.today()
            if intake > self.today():
                raise ValidationError(
                    "intake date cannot be in the future", "RANGE")
            if not isinstance(items, (list, tuple)) or not items:
                raise ValidationError(
                    "a job needs at least one item", "REQUIRED")
            # Validate every item/line before writing anything.
            prepared = []
            turnaround = d.RUSH_TURNAROUND_DAYS[rush_level]
            seen_watch_ids = set()
            seen_serials = set()
            seen_tags = set()
            for spec in items:
                if not isinstance(spec, dict):
                    raise ValidationError(
                        "item spec must be an object", "TYPE")
                lines_spec = spec.get("lines") or []
                if not lines_spec:
                    raise ValidationError(
                        "each item needs at least one service line",
                        "REQUIRED")
                if spec.get("watch_id"):
                    if spec["watch_id"] in seen_watch_ids:
                        raise ValidationError(
                            "the same watch appears twice on one "
                            "ticket", "DUPLICATE")
                    seen_watch_ids.add(spec["watch_id"])
                    watch = self.get_watch(spec["watch_id"])
                    if watch["customer_id"] not in (None,
                                                    customer_id):
                        raise ConflictError(
                            "that watch is registered to another "
                            "customer", "OWNER")
                    active = [i for i in self.store.rows(
                        "job_items", "watch_id=?", (watch["id"],))
                        if self.get_job(i["job_id"])["status"]
                        in d.ACTIVE_JOB_STATUSES]
                    if active:
                        raise ConflictError(
                            "that watch is already on an open job",
                            "OPEN_JOB")
                    # Re-evaluate the acknowledgment gate against
                    # current settings on every intake: a piece
                    # registered before a threshold change still
                    # needs recorded acknowledgment now.
                    threshold = self._setting_int(
                        "high_value_threshold_cents")
                    high_value = bool(
                        threshold and watch["insurance_value_cents"]
                        >= threshold)
                    needs_ack = bool(watch["fragile"]) \
                        or high_value or watch["condition"] \
                        in d.ACK_CONDITIONS
                    acknowledged = bool(watch["acknowledged"]) \
                        or spec.get("acknowledged") is True
                    if needs_ack and not acknowledged:
                        raise ValidationError(
                            "intake of this piece needs the "
                            "customer's recorded acknowledgment "
                            "(acknowledged=true) under current "
                            "settings", "ACK_REQUIRED")
                    if watch["serial"]:
                        if watch["serial"].upper() in seen_serials:
                            raise ValidationError(
                                "duplicate serial on one ticket",
                                "DUPLICATE")
                        seen_serials.add(watch["serial"].upper())
                    if watch["tag_code"] in seen_tags:
                        raise ValidationError(
                            "duplicate tag on one ticket",
                            "DUPLICATE")
                    seen_tags.add(watch["tag_code"])
                    spec = dict(spec)
                    spec["_intake_acknowledged"] = acknowledged
                    spec["_intake_high_value"] = high_value
                    kind = watch["kind"]
                    watch_id = watch["id"]
                else:
                    cleaned = self._clean_watch_spec(spec)
                    if cleaned["serial"]:
                        if cleaned["serial"] in seen_serials:
                            raise ValidationError(
                                "duplicate serial on one ticket",
                                "DUPLICATE")
                        seen_serials.add(cleaned["serial"])
                    if spec.get("tag_code"):
                        tag = d.validate_tag(spec["tag_code"],
                                             "tag_code")
                        if tag in seen_tags:
                            raise ValidationError(
                                "duplicate tag on one ticket",
                                "DUPLICATE")
                        seen_tags.add(tag)
                    kind = cleaned["kind"]
                    watch_id = None
                lines = [self._clean_line_spec(line, kind)
                         for line in lines_spec]
                for line in lines:
                    if line["service_id"]:
                        svc = self.get_service(line["service_id"])
                        turnaround = max(
                            turnaround
                            if rush_level != "standard" else 0,
                            svc["turnaround_days"]) \
                            if rush_level == "standard" \
                            else turnaround
                prepared.append((spec, watch_id, lines))
            if promised_on:
                promised = d.parse_date(promised_on, "promised_on")
                if promised < intake:
                    raise ValidationError(
                        "promised date cannot precede intake",
                        "RANGE")
            else:
                promised = intake + timedelta(days=turnaround)
            claim = f"T-{self.store.next_counter('claim'):06d}"
            while self.store.one("jobs", "claim_number=?", (claim,)):
                claim = f"T-{self.store.next_counter('claim'):06d}"
            job_id = self.store.insert("jobs", {
                "claim_number": claim, "customer_id": customer_id,
                "status": "received", "rush_level": rush_level,
                "currency": currency, "subtotal_cents": 0,
                "rush_cents": 0, "discount_bps": discount_bps,
                "discount_fixed_cents": discount_fixed,
                "discount_cents": 0, "storage_fee_cents": 0,
                "total_cents": 0,
                "deposit_percent": deposit_percent,
                "deposit_due_cents": 0,
                "intake_on": intake.isoformat(),
                "promised_on": promised.isoformat(),
                "assessed_on": "", "estimate_approved_on": "",
                "estimate_approved_by": "", "ready_on": "",
                "picked_up_on": "", "cancelled_on": "",
                "disposed_on": "", "storage_assessed_through": "",
                "rework_count": 0, "qc_passed": 0,
                "warranty_days": 0, "warranty_until": "",
                "is_warranty_rework": 1 if is_warranty_rework else 0,
                "warranty_of_job_id": warranty_of_job_id,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            for spec, watch_id, lines in prepared:
                if watch_id is None:
                    watch = self.add_watch(
                        customer_id=customer_id,
                        tag_code=spec.get("tag_code"),
                        **{k: v for k, v in spec.items()
                           if k not in ("lines", "watch_id",
                                        "tag_code")
                           and not k.startswith("_intake_")})
                    watch_id = watch["id"]
                    tag = watch["tag_code"]
                else:
                    tag = self.get_watch(watch_id)["tag_code"]
                self.store.update("watches", watch_id, {
                    "status": "received",
                    "acknowledged": 1 if spec.get(
                        "_intake_acknowledged") else
                    self.get_watch(watch_id)["acknowledged"],
                    "high_value": (1 if spec["_intake_high_value"]
                                   else 0)
                    if "_intake_high_value" in spec else
                    self.get_watch(watch_id)["high_value"]})
                item_id = self.store.insert("job_items", {
                    "job_id": job_id, "watch_id": watch_id,
                    "tag_code": tag, "status": "received",
                    "picked_up_on": "", "notes": "",
                    "created_at": self._stamp()})
                for line in lines:
                    self.store.insert("job_lines", {
                        "job_id": job_id, "item_id": item_id,
                        "created_at": self._stamp(), **line})
            job = self._recompute_job(job_id)
            return self.job_detail(job_id)

    def job_items(self, job_id):
        self.get_job(job_id)
        items = self.store.rows("job_items", "job_id=?", (job_id,))
        for item in items:
            item["watch"] = self.get_watch(item["watch_id"])
        return items

    def job_lines(self, job_id):
        self.get_job(job_id)
        return self.store.rows("job_lines", "job_id=?", (job_id,))

    def job_paid_cents(self, job_id):
        return sum(p["amount_cents"] for p in self.store.rows(
            "payments", "job_id=?", (job_id,)))

    def job_refunded_cents(self, job_id):
        return sum(r["amount_cents"] for r in self.store.rows(
            "refunds", "job_id=?", (job_id,)))

    def job_balance_cents(self, job):
        return job["total_cents"] - self.job_paid_cents(job["id"]) \
            + self.job_refunded_cents(job["id"])

    def job_detail(self, job_id):
        job = dict(self.get_job(job_id))
        job["items"] = self.job_items(job_id)
        job["lines"] = self.job_lines(job_id)
        job["paid_cents"] = self.job_paid_cents(job_id)
        job["refunded_cents"] = self.job_refunded_cents(job_id)
        job["balance_cents"] = self.job_balance_cents(job)
        job["deposit_outstanding_cents"] = max(
            0, job["deposit_due_cents"] - job["paid_cents"]
            + job["refunded_cents"])
        job["overdue"] = self._job_overdue(job, self.today())
        return job

    def _job_overdue(self, job, on_day):
        return job["status"] in (
            "received", "assessed", "in_progress",
            "quality_check") and job["promised_on"] \
            and job["promised_on"] < on_day.isoformat()

    def list_jobs(self, status=None, customer_id=None, overdue=False,
                  search=""):
        rows = self.store.rows("jobs")
        if status:
            d.require_choice(status, d.JOB_STATUSES, "status")
            rows = [r for r in rows if r["status"] == status]
        if customer_id is not None:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        if overdue:
            rows = [r for r in rows
                    if self._job_overdue(r, self.today())]
        if search:
            needle = str(search).lower()
            rows = [r for r in rows
                    if needle in r["claim_number"].lower()]
        for row in rows:
            row["balance_cents"] = self.job_balance_cents(row)
            row["overdue"] = self._job_overdue(row, self.today())
        return rows

    def find_by_claim(self, claim_number):
        claim = d.require_text(claim_number, "claim_number", 40) \
            .upper()
        row = self.store.one("jobs", "claim_number=?", (claim,))
        if row is None:
            raise NotFoundError(f"no job with claim {claim}",
                                "NOT_FOUND")
        return self.job_detail(row["id"])

    def find_by_tag(self, tag_code):
        tag = d.validate_tag(tag_code, "tag_code")
        items = self.store.rows("job_items", "tag_code=?", (tag,))
        if not items:
            raise NotFoundError(f"no job item with tag {tag}",
                                "NOT_FOUND")
        item = items[-1]
        detail = self.job_detail(item["job_id"])
        detail["matched_item_id"] = item["id"]
        return detail

    def _reset_estimate_approval(self, job):
        if job["estimate_approved_on"]:
            self.store.update("jobs", job["id"], {
                "estimate_approved_on": "",
                "estimate_approved_by": ""})

    def add_job_line(self, job_id, item_id, line):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in d.LINE_EDITABLE_STATUSES:
                raise ConflictError(
                    "lines can only change before bench work "
                    "starts", "PIPELINE")
            item = self._require("job_items", item_id, "item")
            if item["job_id"] != job_id:
                raise ValidationError(
                    "item does not belong to this job", "OWNER")
            watch = self.get_watch(item["watch_id"])
            cleaned = self._clean_line_spec(line, watch["kind"])
            line_id = self.store.insert("job_lines", {
                "job_id": job_id, "item_id": item_id,
                "created_at": self._stamp(), **cleaned})
            self._recompute_job(job_id)
            self._reset_estimate_approval(self.get_job(job_id))
            return self.store.row("job_lines", line_id)

    def remove_job_line(self, job_id, line_id):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in d.LINE_EDITABLE_STATUSES:
                raise ConflictError(
                    "lines can only change before bench work "
                    "starts", "PIPELINE")
            line = self._require("job_lines", line_id, "line")
            if line["job_id"] != job_id:
                raise ValidationError(
                    "line does not belong to this job", "OWNER")
            if len(self.job_lines(job_id)) <= 1:
                raise ConflictError(
                    "a job must keep at least one service line",
                    "EMPTY_JOB")
            self.store.delete("job_lines", line_id)
            self._recompute_job(job_id)
            self._guard_total_not_below_collected(job_id)
            self._reset_estimate_approval(self.get_job(job_id))
            return self.job_detail(job_id)

    def set_job_discount(self, job_id, discount_bps=None,
                         discount_fixed_cents=None):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in d.LINE_EDITABLE_STATUSES:
                raise ConflictError(
                    "discount can only change before bench work",
                    "PIPELINE")
            values = {}
            if discount_bps is not None:
                values["discount_bps"] = d.require_bps(
                    discount_bps, "discount_bps")
            if discount_fixed_cents is not None:
                values["discount_fixed_cents"] = d.require_money(
                    discount_fixed_cents, "discount_fixed_cents",
                    allow_zero=True)
            if not values:
                raise ValidationError(
                    "give discount_bps and/or discount_fixed_cents",
                    "REQUIRED")
            self.store.update("jobs", job_id, values)
            self._recompute_job(job_id)
            self._guard_total_not_below_collected(job_id)
            self._reset_estimate_approval(self.get_job(job_id))
            return self.job_detail(job_id)

    def set_job_rush(self, job_id, rush_level):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in d.LINE_EDITABLE_STATUSES:
                raise ConflictError(
                    "rush level can only change before bench work",
                    "PIPELINE")
            rush_level = d.require_choice(rush_level, d.RUSH_LEVELS,
                                          "rush_level")
            self.store.update("jobs", job_id,
                              {"rush_level": rush_level})
            self._recompute_job(job_id)
            self._guard_total_not_below_collected(job_id)
            self._reset_estimate_approval(self.get_job(job_id))
            return self.job_detail(job_id)

    def set_job_promised(self, job_id, promised_on):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] in ("ready", "unclaimed", "picked_up",
                                 "cancelled", "disposed"):
                raise ConflictError(
                    "promised date is locked once the job is ready",
                    "PIPELINE")
            promised = d.parse_date(promised_on, "promised_on")
            if promised.isoformat() < job["intake_on"]:
                raise ValidationError(
                    "promised date cannot precede intake", "RANGE")
            self.store.update("jobs", job_id,
                              {"promised_on": promised.isoformat()})
            return self.job_detail(job_id)

    def update_job_notes(self, job_id, notes):
        with self.store.transaction():
            self.get_job(job_id)
            self.store.update("jobs", job_id, {
                "notes": d.optional_text(notes, "notes")})
            return self.job_detail(job_id)

    def approve_estimate(self, job_id, approved_by="customer",
                         on=None):
        """Record the customer's estimate approval (bench gate)."""
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in ("received", "assessed"):
                raise ConflictError(
                    "estimate approval is recorded before bench "
                    "work starts", "PIPELINE")
            if job["estimate_approved_on"]:
                raise ConflictError(
                    "estimate is already approved", "APPROVED")
            day = d.parse_date(on, "on", allow_empty=True) \
                or self.today()
            if day.isoformat() < job["intake_on"] \
                    or day > self.today():
                raise ValidationError(
                    "approval date must be between intake and "
                    "today", "RANGE")
            self.store.update("jobs", job_id, {
                "estimate_approved_on": day.isoformat(),
                "estimate_approved_by": d.require_text(
                    approved_by, "approved_by", 200)})
            return self.job_detail(job_id)

    def advance_job(self, job_id, to_status=None):
        with self.store.transaction():
            job = self.get_job(job_id)
            status = job["status"]
            if to_status is None:
                nxt = {"received": "assessed",
                       "assessed": "in_progress",
                       "in_progress": "quality_check"}
                if status not in nxt:
                    raise ConflictError(
                        f"job in '{status}' cannot simply advance; "
                        "use QC / pickup / cancel / dispose",
                        "PIPELINE")
                to_status = nxt[status]
            d.require_choice(to_status, d.JOB_STATUSES, "to_status")
            if to_status not in d.JOB_TRANSITIONS[status]:
                raise ConflictError(
                    f"cannot move a job from '{status}' to "
                    f"'{to_status}'", "PIPELINE")
            if status == "quality_check" \
                    and to_status == "in_progress":
                raise ConflictError(
                    "the QC-to-bench edge is taken only through "
                    "record_qc(fail), never a bare advance",
                    "PIPELINE")
            if to_status in ("picked_up", "disposed", "cancelled",
                             "unclaimed", "ready"):
                raise ConflictError(
                    f"use the dedicated command for '{to_status}'",
                    "PIPELINE")
            values = {"status": to_status}
            if to_status == "assessed":
                if not self.job_items(job_id) \
                        or not self.job_lines(job_id):
                    raise ConflictError(
                        "assessment needs items and service lines",
                        "EMPTY_JOB")
                values["assessed_on"] = self.today().isoformat()
            if to_status == "in_progress":
                if not job["estimate_approved_on"]:
                    raise ConflictError(
                        "bench work needs the customer's recorded "
                        "estimate approval first",
                        "ESTIMATE_NOT_APPROVED")
                for item in self.job_items(job_id):
                    if item["status"] == "received":
                        self.store.update(
                            "job_items", item["id"],
                            {"status": "in_progress"})
                        self.store.update(
                            "watches", item["watch_id"],
                            {"status": "in_progress"})
            self.store.update("jobs", job_id, values)
            return self.job_detail(job_id)

    def record_qc(self, job_id, result, staff_id=None, notes="",
                  rate_seconds_per_day=0, amplitude_deg=0,
                  beat_error_x10_ms=0, water_test="not_tested"):
        """Timing / water-resistance QC: pass -> ready, fail -> bench."""
        with self.store.transaction():
            job = self.get_job(job_id)
            result = d.require_choice(result, d.QC_RESULTS, "result")
            water_test = d.require_choice(
                water_test, d.WATER_TEST_RESULTS, "water_test")
            if job["status"] != "quality_check":
                raise ConflictError(
                    "QC is recorded from the quality_check stage",
                    "PIPELINE")
            self._check_staff_active(staff_id)
            rate = d.require_int(rate_seconds_per_day,
                                 "rate_seconds_per_day", -3600, 3600)
            amplitude = d.require_int(amplitude_deg,
                                      "amplitude_deg", 0, 360)
            beat = d.require_int(beat_error_x10_ms,
                                 "beat_error_x10_ms", 0, 1000)
            if result == "pass" and water_test == "fail":
                raise ValidationError(
                    "a failed water-resistance test cannot pass QC",
                    "QC")
            qc_id = self.store.insert("qc_records", {
                "job_id": job_id, "staff_id": staff_id,
                "result": result, "rate_seconds_per_day": rate,
                "amplitude_deg": amplitude,
                "beat_error_x10_ms": beat, "water_test": water_test,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            if result == "pass":
                self.store.update("jobs", job_id, {
                    "status": "ready", "qc_passed": 1,
                    "ready_on": self.today().isoformat()})
                for item in self.job_items(job_id):
                    if item["status"] in ("received",
                                          "in_progress"):
                        self.store.update(
                            "job_items", item["id"],
                            {"status": "ready"})
                        self.store.update(
                            "watches", item["watch_id"],
                            {"status": "ready"})
            else:
                self.store.update("jobs", job_id, {
                    "status": "in_progress", "qc_passed": 0,
                    "rework_count": job["rework_count"] + 1})
            record = self.store.row("qc_records", qc_id)
            record["job"] = self.job_detail(job_id)
            return record

    def list_qc_records(self, job_id=None):
        rows = self.store.rows("qc_records")
        if job_id is not None:
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    def cancel_job(self, job_id):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in ("received", "assessed"):
                raise ConflictError(
                    "only a job that has not reached the bench can "
                    "be cancelled", "PIPELINE")
            net = self.job_paid_cents(job_id) \
                - self.job_refunded_cents(job_id)
            if net > 0:
                raise ConflictError(
                    "refund money held before cancelling",
                    "BALANCE")
            for move in self.store.rows(
                    "stock_moves", "job_id=? AND reason='consume'",
                    (job_id,)):
                item = self.get_inventory_item(move["item_id"])
                self._move_stock(
                    item, -move["delta"], "job_return",
                    job_id=job_id, notes="job cancelled")
            self.store.update("jobs", job_id, {
                "status": "cancelled",
                "cancelled_on": self.today().isoformat()})
            for item in self.job_items(job_id):
                if item["status"] not in ("lost", "damaged"):
                    self.store.update("job_items", item["id"],
                                      {"status": "returned"})
                    self.store.update("watches", item["watch_id"],
                                      {"status": "returned"})
            return self.job_detail(job_id)

    def _claim_resolved(self, job_id, item_id):
        claims = [c for c in self.store.rows(
            "claims", "job_id=?", (job_id,))
            if c["item_id"] in (None, item_id)]
        return any(c["status"] in ("paid", "rejected")
                   or (c["status"] == "approved"
                       and c["approved_cents"] == 0)
                   for c in claims)

    def _warranty_until_for_pickup(self, job):
        """Warranty end stamped at pickup.

        A warranty rework never renews the warranty: its end is
        capped at the original job's warranty_until, so rework
        cannot spawn rework indefinitely."""
        if not job["warranty_days"]:
            return ""
        until = (self.today() + timedelta(
            days=job["warranty_days"])).isoformat()
        if job["is_warranty_rework"] \
                and job["warranty_of_job_id"]:
            original = self.store.row(
                "jobs", job["warranty_of_job_id"])
            if original is not None:
                if not original["warranty_until"]:
                    return ""
                until = min(until, original["warranty_until"])
        return until

    def pickup_job(self, job_id, item_ids=None, allow_account=False):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in ("ready", "unclaimed"):
                raise ConflictError(
                    "nothing leaves before the job is ready",
                    "PIPELINE")
            self.accrue_storage_fees()
            job = self.get_job(job_id)
            items = self.job_items(job_id)
            if item_ids:
                wanted = [d.require_int(i, "item_id", 1)
                          for i in item_ids]
                chosen = [i for i in items if i["id"] in wanted]
                if len(chosen) != len(set(wanted)):
                    raise ValidationError(
                        "every pickup item must belong to this job",
                        "OWNER")
            else:
                chosen = [i for i in items
                          if i["status"] == "ready"]
            if not chosen:
                # Everything handable already left and any
                # lost/damaged item now has a resolved claim:
                # this call closes the job.
                blockers = [i for i in items
                            if i["status"] in ("lost", "damaged")
                            and not self._claim_resolved(
                                job_id, i["id"])]
                # Closes when every item is picked up or
                # lost/damaged/disposed with its claim resolved --
                # including a single-item job whose only piece
                # was lost, which has nothing to hand over.
                settled_items = items and all(
                    i["status"] in ("picked_up", "lost", "damaged",
                                    "disposed") for i in items)
                if not blockers and settled_items \
                        and self.job_balance_cents(job) <= 0:
                    today = self.today().isoformat()
                    self.store.update("jobs", job_id, {
                        "status": "picked_up",
                        "picked_up_on": today,
                        "warranty_until":
                            self._warranty_until_for_pickup(job)})
                    return self.job_detail(job_id)
                raise ConflictError(
                    "no ready items to hand over", "PICKUP")
            for item in chosen:
                if item["status"] != "ready":
                    raise ConflictError(
                        f"item {item['tag_code']} is "
                        f"'{item['status']}', not ready", "PICKUP")
            balance = self.job_balance_cents(job)
            if balance > 0:
                if not allow_account:
                    raise ConflictError(
                        "unpaid balance blocks handover; collect "
                        "payment or explicitly put it on account",
                        "BALANCE")
                self._charge_account(job, balance)
                job = self.get_job(job_id)
            today = self.today().isoformat()
            for item in chosen:
                self.store.update("job_items", item["id"], {
                    "status": "picked_up", "picked_up_on": today})
                self.store.update("watches", item["watch_id"],
                                  {"status": "picked_up"})
            remaining = [i for i in self.job_items(job_id)
                         if i["status"] not in ("picked_up",)]
            blockers = [i for i in remaining
                        if i["status"] == "ready"
                        or (i["status"] in ("lost", "damaged")
                            and not self._claim_resolved(
                                job_id, i["id"]))]
            if not blockers:
                self.store.update("jobs", job_id, {
                    "status": "picked_up", "picked_up_on": today,
                    "warranty_until":
                        self._warranty_until_for_pickup(job)})
            return self.job_detail(job_id)

    def _charge_account(self, job, amount_cents, staff_id=None,
                        notes="put on account at pickup"):
        self._require_account_currency(job["currency"])
        customer = self.get_customer(job["customer_id"])
        if customer["account_balance_cents"] + amount_cents > \
                customer["credit_limit_cents"]:
            raise ConflictError(
                "on-account charge would exceed the customer's "
                "credit limit", "CREDIT_LIMIT")
        payment_id = self._insert_payment(
            customer_id=job["customer_id"], job_id=job["id"],
            sale_id=None, gift_card_id=None, staff_id=staff_id,
            kind="payment", method="account",
            amount_cents=amount_cents, currency=job["currency"],
            paid_on=self.today(), idempotency_key=None,
            notes=notes)
        self.store.update("customers", customer["id"], {
            "account_balance_cents":
                customer["account_balance_cents"] + amount_cents})
        return self.store.row("payments", payment_id)

    def mark_item_lost(self, item_id, notes=""):
        return self._mark_item(item_id, "lost", notes)

    def mark_item_damaged(self, item_id, notes=""):
        return self._mark_item(item_id, "damaged", notes)

    def _mark_item(self, item_id, status, notes):
        with self.store.transaction():
            item = self._require("job_items", item_id, "item")
            job = self.get_job(item["job_id"])
            if job["status"] in d.TERMINAL_JOB_STATUSES:
                raise ConflictError(
                    "job is closed", "PIPELINE")
            if item["status"] in ("picked_up", "lost", "damaged",
                                  "disposed"):
                raise ConflictError(
                    f"item is already '{item['status']}'", "ITEM")
            self.store.update("job_items", item_id, {
                "status": status,
                "notes": d.optional_text(notes, "notes")})
            self.store.update("watches", item["watch_id"],
                              {"status": status})
            return self.store.row("job_items", item_id)

    # -- warranty rework ---------------------------------------------------------
    def warranty_status(self, job_id, on=None):
        job = self.get_job(job_id)
        day = d.parse_date(on, "on", allow_empty=True) \
            or self.today()
        under = bool(job["warranty_until"]
                     and day.isoformat() <= job["warranty_until"]
                     and job["status"] == "picked_up")
        return {"job_id": job_id, "status": job["status"],
                "warranty_days": job["warranty_days"],
                "warranty_until": job["warranty_until"],
                "under_warranty": under,
                "days_remaining": (
                    (d.parse_date(job["warranty_until"]) - day).days
                    if job["warranty_until"] else 0)}

    def create_warranty_rework(self, job_id, notes=""):
        """Free rework ticket for a picked-up job inside warranty."""
        with self.store.transaction():
            job = self.get_job(job_id)
            status = self.warranty_status(job_id)
            if not status["under_warranty"]:
                raise ConflictError(
                    "job is not inside its warranty period",
                    "WARRANTY")
            # Only pieces actually handed back can be reworked:
            # lost/damaged/disposed items never enter a rework
            # ticket. Rework lines carry only the warranty time
            # remaining on the original job, never a fresh term.
            remaining = max(0, (d.parse_date(job["warranty_until"])
                                - self.today()).days)
            items = []
            for item in self.job_items(job_id):
                if item["status"] != "picked_up":
                    continue
                lines = [{
                    "description": "Warranty rework: "
                    + line["description"],
                    "category": line["category"], "quantity": 1,
                    "unit_cents": 0,
                    "warranty_days": min(
                        line["warranty_days"], remaining)}
                    for line in self.job_lines(job_id)
                    if line["item_id"] == item["id"]]
                if lines:
                    items.append({"watch_id": item["watch_id"],
                                  "lines": lines})
            if not items:
                raise ConflictError(
                    "original job has no picked-up items with "
                    "lines to rework", "WARRANTY")
            return self.create_job(
                job["customer_id"], items, deposit_percent=0,
                currency=job["currency"],
                notes=notes or f"Warranty rework of "
                f"{job['claim_number']}",
                is_warranty_rework=1, warranty_of_job_id=job_id)

    # -- unclaimed / storage -----------------------------------------------------
    def _storage_fee_due(self, job, as_of):
        """Fee due as of a date, accrued incrementally.

        Days already assessed (up to storage_assessed_through) keep
        the rate in force when they were assessed; only days after
        that point are priced at the current rate, so a policy rise
        never reprices past days. The assessed fee is a floor."""
        if not job["ready_on"]:
            return job["storage_fee_cents"]
        ready = d.parse_date(job["ready_on"])
        free = self._setting_int("storage_free_days")
        per_day = self._setting_int("storage_fee_cents_per_day")
        billable_from = ready + timedelta(days=free)
        assessed = job["storage_assessed_through"]
        if assessed:
            start = max(d.parse_date(assessed), billable_from)
            new_days = max(0, (as_of - start).days)
            return job["storage_fee_cents"] + new_days * per_day
        days = max(0, (as_of - billable_from).days)
        return max(job["storage_fee_cents"], days * per_day)

    def accrue_storage_fees(self, as_of=None):
        with self.store.transaction():
            day = d.parse_date(as_of, "as_of", allow_empty=True) \
                or self.today()
            if day > self.today():
                raise ValidationError(
                    "storage fees never accrue into the future",
                    "RANGE")
            changed = []
            for job in self.store.rows(
                    "jobs", "status IN ('ready','unclaimed')"):
                due = self._storage_fee_due(job, day)
                if job["status"] == "ready" and job["ready_on"] \
                        and (day - d.parse_date(
                            job["ready_on"])).days > \
                        self._setting_int("storage_free_days"):
                    self.store.update("jobs", job["id"],
                                      {"status": "unclaimed"})
                # Always advance the assessed-through marker (even
                # at a zero rate), so a later rate rise prices only
                # days after today, never days already assessed.
                assessed = job["storage_assessed_through"]
                if not assessed or day.isoformat() > assessed:
                    self.store.update("jobs", job["id"], {
                        "storage_assessed_through":
                            day.isoformat()})
                if due > job["storage_fee_cents"]:
                    self.store.update("jobs", job["id"], {
                        "storage_fee_cents": due,
                        "storage_assessed_through":
                            day.isoformat()})
                    self._recompute_job(job["id"])
                    changed.append(self.job_detail(job["id"]))
            return changed

    def unclaimed_jobs(self, as_of=None):
        day = d.parse_date(as_of, "as_of", allow_empty=True) \
            or self.today()
        result = []
        for job in self.store.rows(
                "jobs", "status IN ('ready','unclaimed')"):
            if not job["ready_on"]:
                continue
            days = (day - d.parse_date(job["ready_on"])).days
            if days > self._setting_int("storage_free_days"):
                detail = self.job_detail(job["id"])
                detail["days_since_ready"] = days
                detail["storage_fee_due_cents"] = \
                    self._storage_fee_due(job, day)
                result.append(detail)
        return result

    def mark_unclaimed(self, job_id):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] != "ready":
                raise ConflictError(
                    "only a ready job can become unclaimed",
                    "PIPELINE")
            days = (self.today()
                    - d.parse_date(job["ready_on"])).days
            if days <= self._setting_int("storage_free_days"):
                raise ConflictError(
                    "free storage window has not passed yet",
                    "STORAGE")
            self.accrue_storage_fees()
            self.store.update("jobs", job_id,
                              {"status": "unclaimed"})
            return self.job_detail(job_id)

    def record_warning(self, job_id, method="phone", notes="",
                       warned_on=None):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in ("ready", "unclaimed"):
                raise ConflictError(
                    "warnings apply to ready/unclaimed jobs",
                    "PIPELINE")
            method = d.require_choice(method, d.WARNING_METHODS,
                                      "method")
            day = d.parse_date(warned_on, "warned_on",
                               allow_empty=True) or self.today()
            if day > self.today() \
                    or day.isoformat() < job["ready_on"]:
                raise ValidationError(
                    "warning date must be between ready date and "
                    "today", "RANGE")
            wid = self.store.insert("warnings", {
                "job_id": job_id, "method": method,
                "notes": d.optional_text(notes, "notes"),
                "warned_on": day.isoformat(),
                "created_at": self._stamp()})
            return self.store.row("warnings", wid)

    def list_warnings(self, job_id=None):
        rows = self.store.rows("warnings")
        if job_id is not None:
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    def dispose_unclaimed(self, job_id):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] != "unclaimed":
                raise ConflictError(
                    "disposal is only from the unclaimed stage",
                    "PIPELINE")
            self.accrue_storage_fees()
            job = self.get_job(job_id)
            days = (self.today()
                    - d.parse_date(job["ready_on"])).days
            if days < self._setting_int("disposal_after_days"):
                raise ConflictError(
                    "disposal policy period has not passed",
                    "DISPOSAL")
            warnings = self.list_warnings(job_id)
            minimum = self._setting_int("disposal_min_warnings")
            if len(warnings) < minimum:
                raise ConflictError(
                    f"disposal needs at least {minimum} recorded "
                    "warnings", "DISPOSAL")
            if minimum >= 2:
                recorded = sorted(
                    w["created_at"][:10] for w in warnings)
                if len(set(recorded)) < 2:
                    raise ConflictError(
                        "warnings must fall on distinct days",
                        "DISPOSAL")
                span = (d.parse_date(recorded[-1])
                        - d.parse_date(recorded[0])).days
                if span < 7:
                    raise ConflictError(
                        "warnings must span at least a week",
                        "DISPOSAL")
                latest_age = (self.today()
                              - d.parse_date(recorded[-1])).days
                if latest_age < 7:
                    raise ConflictError(
                        "latest warning must be at least a week "
                        "before disposal", "DISPOSAL")
            self.store.update("jobs", job_id, {
                "status": "disposed",
                "disposed_on": self.today().isoformat()})
            for item in self.job_items(job_id):
                if item["status"] not in ("picked_up", "lost",
                                          "damaged"):
                    self.store.update("job_items", item["id"],
                                      {"status": "disposed"})
                    self.store.update("watches", item["watch_id"],
                                      {"status": "disposed"})
            return self.job_detail(job_id)

    # -- bench assignments -------------------------------------------------------
    def assign_staff(self, job_id, staff_id, stage="other",
                     notes=""):
        with self.store.transaction():
            job = self.get_job(job_id)
            staff = self.get_staff(staff_id)
            if not staff["active"]:
                raise ConflictError("staff member is inactive",
                                    "INACTIVE")
            if job["status"] not in (
                    "received", "assessed", "in_progress",
                    "quality_check"):
                raise ConflictError(
                    "assignments need a live pre-ready job",
                    "PIPELINE")
            stage = d.require_choice(stage, d.ASSIGNMENT_STAGES,
                                     "stage")
            aid = self.store.insert("assignments", {
                "job_id": job_id, "staff_id": staff_id,
                "stage": stage, "status": "assigned",
                "hourly_rate_cents": staff["hourly_rate_cents"],
                "piece_rate_bps": staff["piece_rate_bps"],
                "piece_base_cents": job["subtotal_cents"],
                "currency": job["currency"], "started_at": "",
                "finished_at": "", "minutes": 0,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            return self.get_assignment(aid)

    def start_assignment(self, assignment_id, at=None):
        with self.store.transaction():
            assignment = self.get_assignment(assignment_id)
            if assignment["status"] != "assigned":
                raise ConflictError(
                    "only an assigned task can start", "ASSIGNMENT")
            moment = d.parse_timestamp(at, "at", tz=self._tz()) \
                if at else self.now()
            if moment > self.now() + timedelta(minutes=5):
                raise ValidationError(
                    "start time cannot be in the future", "RANGE")
            self.store.update("assignments", assignment_id, {
                "status": "in_progress",
                "started_at": d.format_timestamp(moment)})
            return self.get_assignment(assignment_id)

    def finish_assignment(self, assignment_id, at=None, minutes=None):
        with self.store.transaction():
            assignment = self.get_assignment(assignment_id)
            if assignment["status"] != "in_progress":
                raise ConflictError(
                    "assignment must be started before it can "
                    "finish", "ASSIGNMENT")
            moment = d.parse_timestamp(at, "at", tz=self._tz()) \
                if at else self.now()
            start = d.parse_timestamp(assignment["started_at"])
            if moment < start:
                raise ValidationError(
                    "finish cannot precede start", "RANGE")
            elapsed = int((moment - start).total_seconds() // 60)
            if minutes is None:
                minutes = elapsed
            minutes = d.require_int(minutes, "minutes", 0,
                                    24 * 60 * 7)
            if at and abs(minutes - elapsed) > 1:
                raise ValidationError(
                    "minutes must match the start/finish times",
                    "MINUTES")
            if minutes > elapsed + 1:
                raise ValidationError(
                    "minutes cannot exceed the time since the "
                    "assignment started", "MINUTES")
            job = self.get_job(assignment["job_id"])
            self.store.update("assignments", assignment_id, {
                "status": "done",
                "finished_at": d.format_timestamp(moment),
                "minutes": minutes,
                "piece_base_cents": job["subtotal_cents"]})
            return self.get_assignment(assignment_id)

    def cancel_assignment(self, assignment_id):
        with self.store.transaction():
            assignment = self.get_assignment(assignment_id)
            if assignment["status"] in ("done", "cancelled"):
                raise ConflictError(
                    f"assignment is already "
                    f"'{assignment['status']}'", "ASSIGNMENT")
            self.store.update("assignments", assignment_id,
                              {"status": "cancelled"})
            return self.get_assignment(assignment_id)

    def list_assignments(self, job_id=None, staff_id=None,
                         status=None):
        rows = self.store.rows("assignments")
        if job_id is not None:
            rows = [r for r in rows if r["job_id"] == job_id]
        if staff_id is not None:
            rows = [r for r in rows if r["staff_id"] == staff_id]
        if status:
            d.require_choice(status, d.ASSIGNMENT_STATUSES,
                             "status")
            rows = [r for r in rows if r["status"] == status]
        return rows

    # -- inventory -----------------------------------------------------------------
    def add_inventory_item(self, sku, name, category="other",
                           unit="piece", quantity=0, reorder_level=0,
                           cost_cents=0, retail_price_cents=0,
                           supplier="", notes=""):
        with self.store.transaction():
            sku = d.validate_code(sku, "sku")
            if self.store.one("inventory_items", "sku=?", (sku,)):
                raise ConflictError(
                    f"SKU {sku} already exists", "DUPLICATE")
            quantity = d.require_int(quantity, "quantity", 0,
                                     d.MAX_QUANTITY)
            iid = self.store.insert("inventory_items", {
                "sku": sku,
                "name": d.require_text(name, "name", 200),
                "category": d.require_choice(
                    category, d.INVENTORY_CATEGORIES, "category"),
                "unit": d.require_choice(unit, d.INVENTORY_UNITS,
                                         "unit"),
                "quantity": 0,
                "reorder_level": d.require_int(
                    reorder_level, "reorder_level", 0,
                    d.MAX_QUANTITY),
                "cost_cents": d.require_money(
                    cost_cents, "cost_cents", allow_zero=True),
                "retail_price_cents": d.require_money(
                    retail_price_cents, "retail_price_cents",
                    allow_zero=True),
                "supplier": d.optional_text(supplier, "supplier",
                                            200),
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp()})
            if quantity:
                self._move_stock(self.get_inventory_item(iid),
                                 quantity, "receive",
                                 notes="opening stock")
            return self.get_inventory_item(iid)

    def update_inventory_item(self, item_id, **changes):
        allowed = ("name", "category", "unit", "reorder_level",
                   "cost_cents", "retail_price_cents", "supplier",
                   "notes", "reactivate")
        self._check_changes(changes, allowed, "inventory")
        with self.store.transaction():
            self.get_inventory_item(item_id)
            values = {}
            if "name" in changes:
                values["name"] = d.require_text(
                    changes["name"], "name", 200)
            if "category" in changes:
                values["category"] = d.require_choice(
                    changes["category"], d.INVENTORY_CATEGORIES,
                    "category")
            if "unit" in changes:
                values["unit"] = d.require_choice(
                    changes["unit"], d.INVENTORY_UNITS, "unit")
            if "reorder_level" in changes:
                values["reorder_level"] = d.require_int(
                    changes["reorder_level"], "reorder_level", 0,
                    d.MAX_QUANTITY)
            if "cost_cents" in changes:
                values["cost_cents"] = d.require_money(
                    changes["cost_cents"], "cost_cents",
                    allow_zero=True)
            if "retail_price_cents" in changes:
                values["retail_price_cents"] = d.require_money(
                    changes["retail_price_cents"],
                    "retail_price_cents", allow_zero=True)
            if "supplier" in changes:
                values["supplier"] = d.optional_text(
                    changes["supplier"], "supplier", 200)
            if "notes" in changes:
                values["notes"] = d.optional_text(changes["notes"],
                                                  "notes")
            if changes.get("reactivate"):
                values["active"] = 1
            self.store.update("inventory_items", item_id, values)
            return self.get_inventory_item(item_id)

    def deactivate_inventory_item(self, item_id):
        with self.store.transaction():
            self.get_inventory_item(item_id)
            self.store.update("inventory_items", item_id,
                              {"active": 0})
            return self.get_inventory_item(item_id)

    def find_inventory_by_sku(self, sku):
        sku = d.validate_code(sku, "sku")
        row = self.store.one("inventory_items", "sku=?", (sku,))
        if row is None:
            raise NotFoundError(f"no inventory item {sku}",
                                "NOT_FOUND")
        return row

    def _move_stock(self, item, delta, reason, job_id=None,
                    sale_id=None, notes=""):
        delta = d.require_int(delta, "delta",
                              -d.MAX_QUANTITY, d.MAX_QUANTITY)
        if delta == 0:
            raise ValidationError("stock move cannot be zero",
                                  "RANGE")
        reason = d.require_choice(reason, d.STOCK_REASONS,
                                  "reason")
        fresh = self.get_inventory_item(item["id"])
        balance = fresh["quantity"] + delta
        if balance > 100 * d.MAX_QUANTITY:
            raise ValidationError(
                "stock quantity is unreasonably large", "RANGE")
        if balance < 0:
            raise ConflictError(
                f"insufficient stock of {fresh['sku']}: have "
                f"{fresh['quantity']}", "STOCK")
        self.store.update("inventory_items", item["id"],
                          {"quantity": balance})
        move_id = self.store.insert("stock_moves", {
            "item_id": item["id"], "delta": delta,
            "balance_after": balance, "reason": reason,
            "job_id": job_id, "retail_sale_id": sale_id,
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp()})
        return self.store.row("stock_moves", move_id)

    def adjust_stock(self, item_id, delta, reason="adjust",
                     notes=""):
        with self.store.transaction():
            item = self.get_inventory_item(item_id)
            if reason in ("retail_sale", "retail_return",
                          "consume", "job_return"):
                raise ValidationError(
                    f"reason '{reason}' is recorded by its own "
                    "operation", "REASON")
            delta = d.require_int(delta, "delta",
                                  -d.MAX_QUANTITY, d.MAX_QUANTITY)
            if reason == "damage" and delta > 0:
                raise ValidationError(
                    "damage removes stock; delta must be negative",
                    "REASON")
            if reason == "receive" and delta < 0:
                raise ValidationError(
                    "receiving adds stock; delta must be positive",
                    "REASON")
            return self._move_stock(item, delta, reason,
                                    notes=notes)

    def receive_stock(self, item_id, quantity, notes=""):
        with self.store.transaction():
            quantity = d.require_int(quantity, "quantity", 1,
                                     d.MAX_QUANTITY)
            return self._move_stock(
                self.get_inventory_item(item_id), quantity,
                "receive", notes=notes)

    def consume_material(self, job_id, item_id, quantity, notes=""):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in d.BENCH_JOB_STATUSES:
                raise ConflictError(
                    "materials are consumed while the job is "
                    "assessed / on the bench / in QC", "PIPELINE")
            quantity = d.require_int(quantity, "quantity", 1,
                                     d.MAX_QUANTITY)
            item = self.get_inventory_item(item_id)
            if not item["active"]:
                raise ConflictError(
                    f"{item['sku']} is inactive", "INACTIVE")
            return self._move_stock(
                item, -quantity, "consume", job_id=job_id,
                notes=notes)

    def list_inventory(self, low_stock_only=False, category=None,
                       include_inactive=False):
        rows = self.store.rows("inventory_items")
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        if category:
            d.require_choice(category, d.INVENTORY_CATEGORIES,
                             "category")
            rows = [r for r in rows if r["category"] == category]
        if low_stock_only:
            rows = [r for r in rows
                    if r["quantity"] <= r["reorder_level"]]
        return rows

    def low_stock_items(self):
        return self.list_inventory(low_stock_only=True)

    def list_stock_moves(self, item_id=None, job_id=None):
        rows = self.store.rows("stock_moves")
        if item_id is not None:
            rows = [r for r in rows if r["item_id"] == item_id]
        if job_id is not None:
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    # -- payments / deposits / refunds ---------------------------------------------
    def _payment_by_key(self, key):
        if not key:
            return None
        return self.store.one(
            "payments", "idempotency_key=?", (key,))

    def _insert_payment(self, customer_id, job_id, sale_id,
                        gift_card_id, staff_id, kind, method,
                        amount_cents, currency, paid_on,
                        idempotency_key, notes):
        return self.store.insert("payments", {
            "customer_id": customer_id, "job_id": job_id,
            "retail_sale_id": sale_id, "gift_card_id": gift_card_id,
            "staff_id": staff_id, "kind": kind, "method": method,
            "amount_cents": amount_cents, "currency": currency,
            "paid_on": paid_on.isoformat()
            if isinstance(paid_on, date) else paid_on,
            "commission_bps": self._commission_snapshot(staff_id),
            "idempotency_key": idempotency_key or None,
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp()})

    def add_payment(self, amount_cents, job_id=None,
                    customer_id=None, kind="payment", method="cash",
                    gift_card_code=None, staff_id=None, paid_on=None,
                    idempotency_key=None, notes=""):
        with self.store.transaction():
            amount = d.require_money(amount_cents)
            kind = d.require_choice(
                kind, ("deposit", "payment", "account_settlement"),
                "kind")
            method = d.require_choice(method, d.PAYMENT_METHODS,
                                      "method")
            self._check_staff_active(staff_id)
            key = d.optional_text(idempotency_key,
                                  "idempotency_key", 200) or None
            existing = self._payment_by_key(key)
            if existing:
                gift_id = None
                if gift_card_code:
                    gift_id = self._gift_card_by_code(
                        gift_card_code, allow_exhausted=True,
                        allow_expired=True)["id"]
                same = (
                    existing["amount_cents"] == amount
                    and existing["job_id"] == job_id
                    and existing["kind"] == kind
                    and existing["method"] == method
                    and existing["staff_id"] == staff_id
                    and existing["gift_card_id"] == gift_id
                    and (customer_id is None
                         or existing["customer_id"] == customer_id)
                    and (paid_on is None
                         or existing["paid_on"]
                         == d.parse_date(paid_on, "paid_on")
                         .isoformat()))
                if not same:
                    raise ConflictError(
                        "idempotency key already used for a "
                        "different payment", "IDEMPOTENCY")
                return existing
            day = d.parse_date(paid_on, "paid_on",
                               allow_empty=True) or self.today()
            if day > self.today():
                raise ValidationError(
                    "payment date cannot be in the future", "RANGE")
            gift_card = None
            if method == "gift_card":
                if not gift_card_code:
                    raise ValidationError(
                        "gift_card_code is required for gift-card "
                        "tender", "REQUIRED")
                gift_card = self._gift_card_by_code(gift_card_code)
            elif gift_card_code:
                raise ValidationError(
                    "gift_card_code only applies to gift-card "
                    "tender", "FIELD")
            if kind == "account_settlement":
                if job_id is not None or customer_id is None:
                    raise ValidationError(
                        "account settlement needs a customer and "
                        "no job", "FIELD")
                if method in ("gift_card", "account"):
                    raise ValidationError(
                        "an account cannot be settled by gift card "
                        "or by itself", "METHOD")
                customer = self.get_customer(customer_id)
                if amount > customer["account_balance_cents"]:
                    raise ValidationError(
                        "settlement exceeds the account balance",
                        "OVERPAYMENT")
                pid = self._insert_payment(
                    customer_id, None, None, None, staff_id, kind,
                    method, amount, self.settings()["currency"], day,
                    key, notes)
                self.store.update("customers", customer_id, {
                    "account_balance_cents":
                        customer["account_balance_cents"] - amount})
                return self.store.row("payments", pid)
            if job_id is None:
                raise ValidationError(
                    "job_id is required for a job payment",
                    "REQUIRED")
            job = self.get_job(job_id)
            if customer_id is not None \
                    and customer_id != job["customer_id"]:
                raise ValidationError(
                    "customer does not match the job", "OWNER")
            if job["status"] in ("cancelled", "disposed"):
                raise ConflictError(
                    f"cannot take payment on a {job['status']} job",
                    "PIPELINE")
            if day.isoformat() < job["intake_on"]:
                raise ValidationError(
                    "payment cannot predate intake", "RANGE")
            balance = self.job_balance_cents(job)
            if amount > balance:
                raise ValidationError(
                    "payment exceeds the balance due",
                    "OVERPAYMENT")
            if kind == "deposit":
                outstanding = max(
                    0, job["deposit_due_cents"]
                    - self.job_paid_cents(job_id)
                    + self.job_refunded_cents(job_id))
                if outstanding == 0:
                    raise ConflictError(
                        "the deposit is already fully collected",
                        "DEPOSIT_COLLECTED")
                if amount > outstanding:
                    raise ValidationError(
                        "deposit payment exceeds the deposit still "
                        "due", "OVERPAYMENT")
            customer = self.get_customer(job["customer_id"])
            if method == "account":
                self._require_account_currency(job["currency"])
                if customer["account_balance_cents"] + amount > \
                        customer["credit_limit_cents"]:
                    raise ConflictError(
                        "on-account charge would exceed the "
                        "credit limit", "CREDIT_LIMIT")
            if gift_card is not None:
                self._redeem_gift_card(
                    gift_card, amount, job["currency"],
                    job_id=job_id,
                    idempotency_key=f"pay:{key}" if key else None)
            pid = self._insert_payment(
                job["customer_id"], job_id, None,
                gift_card["id"] if gift_card else None, staff_id,
                kind, method, amount, job["currency"], day, key,
                notes)
            if method == "account":
                self.store.update("customers", customer["id"], {
                    "account_balance_cents":
                        customer["account_balance_cents"] + amount})
            return self.store.row("payments", pid)

    def collect_deposit(self, job_id, amount_cents=None,
                        method="cash", gift_card_code=None,
                        staff_id=None, idempotency_key=None):
        with self.store.transaction():
            job = self.get_job(job_id)
            key = d.optional_text(idempotency_key,
                                  "idempotency_key", 200) or None
            existing = self._payment_by_key(key)
            if existing:
                gift_id = None
                if gift_card_code:
                    gift_id = self._gift_card_by_code(
                        gift_card_code, allow_exhausted=True,
                        allow_expired=True)["id"]
                if existing["job_id"] != job_id \
                        or existing["kind"] != "deposit" \
                        or existing["method"] != method \
                        or existing["staff_id"] != staff_id \
                        or existing["gift_card_id"] != gift_id \
                        or (amount_cents is not None
                            and existing["amount_cents"]
                            != d.require_money(amount_cents)):
                    raise ConflictError(
                        "idempotency key already used for a "
                        "different payment", "IDEMPOTENCY")
                return existing
            outstanding = max(
                0, job["deposit_due_cents"]
                - self.job_paid_cents(job_id)
                + self.job_refunded_cents(job_id))
            if outstanding == 0:
                raise ConflictError(
                    "the deposit is already fully collected",
                    "DEPOSIT_COLLECTED")
            amount = outstanding if amount_cents is None \
                else d.require_money(amount_cents)
            return self.add_payment(
                amount, job_id=job_id, kind="deposit",
                method=method, gift_card_code=gift_card_code,
                staff_id=staff_id, idempotency_key=key)

    def settle_account(self, customer_id, amount_cents=None,
                       method="cash", staff_id=None,
                       idempotency_key=None):
        with self.store.transaction():
            key = d.optional_text(idempotency_key,
                                  "idempotency_key", 200) or None
            existing = self._payment_by_key(key)
            if existing:
                if existing["kind"] != "account_settlement" \
                        or existing["customer_id"] != customer_id \
                        or existing["method"] != method \
                        or existing["staff_id"] != staff_id \
                        or (amount_cents is not None
                            and existing["amount_cents"]
                            != d.require_money(amount_cents)):
                    raise ConflictError(
                        "idempotency key already used for a "
                        "different payment", "IDEMPOTENCY")
                return existing
            customer = self.get_customer(customer_id)
            if amount_cents is None:
                amount_cents = customer["account_balance_cents"]
                if amount_cents == 0:
                    raise ConflictError(
                        "account balance is already zero",
                        "BALANCE")
            return self.add_payment(
                amount_cents, customer_id=customer_id,
                kind="account_settlement", method=method,
                staff_id=staff_id, idempotency_key=key)

    def list_payments(self, job_id=None, customer_id=None,
                      kind=None):
        rows = self.store.rows("payments")
        if job_id is not None:
            rows = [r for r in rows if r["job_id"] == job_id]
        if customer_id is not None:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        if kind:
            d.require_choice(kind, d.PAYMENT_KINDS, "kind")
            rows = [r for r in rows if r["kind"] == kind]
        return rows

    def _settled_shares(self, customer_id):
        """Settled share of each on-account charge, by tender.

        Settlements are allocated FIFO over charges NET of account
        refunds for the same job/sale (see
        domain.allocate_account_settlements), so money refunded to
        the account cannot later be "settled" and refunded a
        second time by the settlement tender. Returns
        ``{("job"|"sale", id): {method: cents}}``."""
        charges = []
        for payment in self.store.rows(
                "payments",
                "customer_id=? AND method='account'",
                (customer_id,)):
            if payment["job_id"] is not None:
                key = ("job", payment["job_id"])
            elif payment["retail_sale_id"] is not None:
                key = ("sale", payment["retail_sale_id"])
            else:
                key = ("payment", payment["id"])
            charges.append((key, payment["amount_cents"]))
        settlements = [(p["method"], p["amount_cents"])
                       for p in self.store.rows(
                           "payments",
                           "customer_id=? AND "
                           "kind='account_settlement'",
                           (customer_id,))]
        account_refunds = {}
        for refund in self.store.rows(
                "refunds",
                "customer_id=? AND method='account'",
                (customer_id,)):
            if refund["job_id"] is not None:
                key = ("job", refund["job_id"])
            elif refund["retail_sale_id"] is not None:
                key = ("sale", refund["retail_sale_id"])
            else:
                continue
            account_refunds[key] = account_refunds.get(key, 0) \
                + refund["amount_cents"]
        return d.allocate_account_settlements(
            charges, settlements, account_refunds)

    def _refundable_buckets(self, payments, refunds, settled):
        """Refundable amount per tender, never negative.

        Gross payments by method, with the settled share of account
        charges moved from the account bucket to the settlement
        tenders, minus refunds already made by each method."""
        refundable = {}
        for payment in payments:
            refundable[payment["method"]] = refundable.get(
                payment["method"], 0) + payment["amount_cents"]
        settled_total = sum(settled.values())
        if settled_total:
            refundable["account"] = refundable.get(
                "account", 0) - settled_total
            for method, amount in settled.items():
                refundable[method] = refundable.get(method, 0) \
                    + amount
        for refund in refunds:
            refundable[refund["method"]] = refundable.get(
                refund["method"], 0) - refund["amount_cents"]
        return {method: max(0, amount)
                for method, amount in refundable.items()}

    def _refundable_by_method(self, job):
        settled = self._settled_shares(
            job["customer_id"]).get(("job", job["id"]), {})
        return self._refundable_buckets(
            self.store.rows("payments", "job_id=?", (job["id"],)),
            self.store.rows("refunds", "job_id=?", (job["id"],)),
            settled)

    def _sale_refundable_by_method(self, sale):
        settled = {}
        if sale["customer_id"] is not None:
            settled = self._settled_shares(
                sale["customer_id"]).get(("sale", sale["id"]), {})
        return self._refundable_buckets(
            self.store.rows("payments", "retail_sale_id=?",
                            (sale["id"],)),
            self.store.rows("refunds", "retail_sale_id=?",
                            (sale["id"],)),
            settled)

    def add_refund(self, job_id, amount_cents, method="cash",
                   reason="", gift_card_code=None, staff_id=None,
                   refunded_on=None, idempotency_key=None):
        with self.store.transaction():
            amount = d.require_money(amount_cents)
            method = d.require_choice(method, d.REFUND_METHODS,
                                      "method")
            self._check_staff_active(staff_id)
            key = d.optional_text(idempotency_key,
                                  "idempotency_key", 200) or None
            if key:
                existing = self.store.one(
                    "refunds", "idempotency_key=?", (key,))
                if existing:
                    gift_id = None
                    if gift_card_code:
                        gift_id = self._gift_card_by_code(
                            gift_card_code, allow_exhausted=True,
                            allow_expired=True)["id"]
                    if existing["job_id"] != job_id \
                            or existing["amount_cents"] != amount \
                            or existing["method"] != method \
                            or existing["staff_id"] != staff_id \
                            or (gift_card_code
                                and existing["gift_card_id"]
                                != gift_id) \
                            or (refunded_on is not None
                                and existing["refunded_on"]
                                != d.parse_date(
                                    refunded_on, "refunded_on")
                                .isoformat()):
                        raise ConflictError(
                            "idempotency key already used for a "
                            "different refund", "IDEMPOTENCY")
                    return existing
            job = self.get_job(job_id)
            day = d.parse_date(refunded_on, "refunded_on",
                               allow_empty=True) or self.today()
            if day > self.today() \
                    or day.isoformat() < job["intake_on"]:
                raise ValidationError(
                    "refund date must be between intake and today",
                    "RANGE")
            refundable = self._refundable_by_method(job)
            if amount > refundable.get(method, 0):
                raise ValidationError(
                    f"refund by {method} exceeds what was paid "
                    f"by that route "
                    f"({refundable.get(method, 0)} refundable)",
                    "REFUND_ROUTE")
            gift_card = None
            if method == "gift_card":
                if gift_card_code:
                    gift_card = self._gift_card_by_code(
                        gift_card_code, allow_exhausted=True,
                        allow_expired=True)
                    if gift_card["customer_id"] not in (
                            None, job["customer_id"]):
                        raise ConflictError(
                            "gift-card refunds cannot go onto "
                            "another customer's card", "OWNER")
                else:
                    original = [p for p in self.store.rows(
                        "payments",
                        "job_id=? AND method='gift_card'", (job_id,))
                        if p["gift_card_id"]]
                    if not original:
                        raise ValidationError(
                            "no gift card on file for this refund",
                            "REQUIRED")
                    gift_card = self.get_gift_card(
                        original[-1]["gift_card_id"])
                self._credit_gift_card(
                    gift_card, amount, job["currency"],
                    job_id=job_id,
                    idempotency_key=f"refund:{key}" if key else None)
            elif gift_card_code:
                raise ValidationError(
                    "gift_card_code only applies to gift-card "
                    "refunds", "FIELD")
            rid = self.store.insert("refunds", {
                "customer_id": job["customer_id"], "job_id": job_id,
                "retail_sale_id": None,
                "gift_card_id": gift_card["id"] if gift_card
                else None,
                "staff_id": staff_id, "method": method,
                "amount_cents": amount, "currency": job["currency"],
                "reason": d.optional_text(reason, "reason"),
                "commission_bps":
                    self._commission_snapshot(staff_id),
                "idempotency_key": key,
                "refunded_on": day.isoformat(),
                "created_at": self._stamp()})
            if method == "account":
                customer = self.get_customer(job["customer_id"])
                if customer["account_balance_cents"] < amount:
                    raise ConflictError(
                        "account refund exceeds the account "
                        "balance", "BALANCE")
                self.store.update("customers", customer["id"], {
                    "account_balance_cents":
                        customer["account_balance_cents"] - amount})
            return self.store.row("refunds", rid)

    def list_refunds(self, job_id=None, sale_id=None):
        rows = self.store.rows("refunds")
        if job_id is not None:
            rows = [r for r in rows if r["job_id"] == job_id]
        if sale_id is not None:
            rows = [r for r in rows
                    if r["retail_sale_id"] == sale_id]
        return rows

    def list_payouts(self, kind=None):
        rows = self.store.rows("payouts")
        if kind:
            d.require_choice(kind, d.PAYOUT_KINDS, "kind")
            rows = [r for r in rows if r["kind"] == kind]
        return rows

    # -- gift cards / store credit ---------------------------------------------------
    def _gift_card_by_code(self, code, allow_exhausted=False,
                           allow_expired=False):
        code = d.validate_tag(code, "gift_card_code")
        card = self.store.one("gift_cards", "code=?", (code,))
        if card is None:
            raise NotFoundError(f"gift card {code} not found",
                                "NOT_FOUND")
        if card["status"] == "cancelled":
            raise ConflictError("gift card is cancelled",
                                "GIFT_CARD")
        if card["status"] == "expired" and not allow_expired:
            raise ConflictError("gift card is expired",
                                "GIFT_CARD")
        if card["expires_on"] and card["expires_on"] < \
                self.today().isoformat() and not allow_expired:
            raise ConflictError("gift card is expired",
                                "GIFT_CARD")
        if card["status"] == "exhausted" and not allow_exhausted:
            raise ConflictError("gift card is exhausted",
                                "GIFT_CARD")
        return card

    def _gift_ledger(self, card, kind, delta, job_id=None,
                     sale_id=None, idempotency_key=None, notes=""):
        if idempotency_key:
            existing = self.store.one(
                "gift_card_ledger", "idempotency_key=?",
                (idempotency_key,))
            if existing:
                if existing["gift_card_id"] != card["id"] \
                        or existing["delta_cents"] != delta \
                        or existing["kind"] != kind:
                    raise ConflictError(
                        "gift ledger key already used differently",
                        "IDEMPOTENCY")
                return existing
        fresh = self.get_gift_card(card["id"])
        balance = fresh["balance_cents"] + delta
        if balance < 0:
            raise ConflictError(
                "gift card balance is insufficient", "GIFT_CARD")
        lid = self.store.insert("gift_card_ledger", {
            "gift_card_id": card["id"], "kind": kind,
            "delta_cents": delta, "balance_after": balance,
            "job_id": job_id, "retail_sale_id": sale_id,
            "idempotency_key": idempotency_key or None,
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp()})
        status = fresh["status"]
        if status not in ("cancelled", "expired"):
            status = "exhausted" if balance == 0 else "active"
        self.store.update("gift_cards", card["id"], {
            "balance_cents": balance, "status": status})
        return self.store.row("gift_card_ledger", lid)

    def issue_gift_card(self, amount_cents, customer_id=None,
                        code=None, currency=None, method="cash",
                        staff_id=None, expires_on=None, notes="",
                        idempotency_key=None):
        with self.store.transaction():
            amount = d.require_money(amount_cents)
            method = d.require_choice(
                method, ("cash", "card", "bank_transfer", "other"),
                "method")
            self._check_staff_active(staff_id)
            if customer_id is not None:
                self.get_customer(customer_id)
            currency = d.validate_currency(
                currency or self.settings()["currency"])
            key = d.optional_text(idempotency_key,
                                  "idempotency_key", 200) or None
            existing_payment = self._payment_by_key(
                f"gift:{key}" if key else None)
            if existing_payment:
                card = self.get_gift_card(
                    existing_payment["gift_card_id"])
                if existing_payment["amount_cents"] != amount \
                        or existing_payment["customer_id"] \
                        != customer_id \
                        or existing_payment["method"] != method \
                        or existing_payment["staff_id"] != staff_id \
                        or existing_payment["currency"] != currency \
                        or (code and card["code"]
                            != d.validate_tag(code, "code")) \
                        or (expires_on and card["expires_on"]
                            != d.parse_date(expires_on,
                                            "expires_on")
                            .isoformat()):
                    raise ConflictError(
                        "idempotency key already used for a "
                        "different gift card", "IDEMPOTENCY")
                return card
            if code:
                code = d.validate_tag(code, "code")
                if self.store.one("gift_cards", "code=?", (code,)) \
                        or self.store.one(
                            "retired_identifiers",
                            "kind='gift_card' AND value=?", (code,)):
                    raise ConflictError(
                        f"gift card code {code} is already in use "
                        "or retired", "DUPLICATE")
            else:
                code = f"GC-{self.store.next_counter('gift'):06d}"
                while self.store.one("gift_cards", "code=?",
                                     (code,)):
                    code = \
                        f"GC-{self.store.next_counter('gift'):06d}"
            if expires_on:
                expiry = d.parse_date(expires_on, "expires_on")
                if expiry < self.today():
                    raise ValidationError(
                        "expiry cannot be in the past", "RANGE")
                expiry_text = expiry.isoformat()
            else:
                days = self._setting_int("gift_card_expiry_days")
                expiry_text = (self.today() + timedelta(
                    days=days)).isoformat() if days else ""
            gid = self.store.insert("gift_cards", {
                "code": code, "customer_id": customer_id,
                "currency": currency, "initial_cents": amount,
                "balance_cents": 0, "status": "active",
                "issued_on": self.today().isoformat(),
                "expires_on": expiry_text,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            card = self.get_gift_card(gid)
            self._gift_ledger(card, "issue", amount,
                              idempotency_key=f"issue:{gid}")
            self._insert_payment(
                customer_id, None, None, gid, staff_id,
                "gift_card_sale", method, amount, currency,
                self.today(),
                f"gift:{key}" if key else None, notes)
            return self.get_gift_card(gid)

    def _redeem_gift_card(self, card, amount, currency, job_id=None,
                          sale_id=None, idempotency_key=None):
        if card["currency"] != currency:
            raise ValidationError(
                "gift card currency does not match", "CURRENCY")
        if amount > card["balance_cents"]:
            raise ConflictError(
                "gift card balance is insufficient", "GIFT_CARD")
        return self._gift_ledger(
            card, "redeem", -amount, job_id=job_id,
            sale_id=sale_id, idempotency_key=idempotency_key)

    def _credit_gift_card(self, card, amount, currency,
                          job_id=None, sale_id=None,
                          idempotency_key=None):
        if card["currency"] != currency:
            raise ValidationError(
                "gift card currency does not match the refund "
                "currency", "CURRENCY")
        if card["status"] == "cancelled":
            raise ConflictError("gift card is cancelled",
                                "GIFT_CARD")
        entry = self._gift_ledger(
            card, "refund", amount, job_id=job_id,
            sale_id=sale_id, idempotency_key=idempotency_key)
        fresh = self.get_gift_card(card["id"])
        expired = fresh["status"] == "expired" or (
            fresh["expires_on"]
            and fresh["expires_on"] < self.today().isoformat())
        if expired:
            # A refund must not trap value on an expired card:
            # reactivate it with a fresh expiry window.
            days = self._setting_int("gift_card_expiry_days")
            self.store.update("gift_cards", card["id"], {
                "status": "active",
                "expires_on": (self.today() + timedelta(
                    days=days)).isoformat() if days else ""})
        return entry

    def gift_card_balance(self, code):
        card = self._gift_card_by_code(code, allow_exhausted=True,
                                       allow_expired=True)
        return {"code": card["code"],
                "balance_cents": card["balance_cents"],
                "currency": card["currency"],
                "status": card["status"],
                "expires_on": card["expires_on"]}

    def list_gift_cards(self, status=None, customer_id=None):
        rows = self.store.rows("gift_cards")
        if status:
            d.require_choice(status, d.GIFT_CARD_STATUSES,
                             "status")
            rows = [r for r in rows if r["status"] == status]
        if customer_id is not None:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        return rows

    def gift_card_ledger(self, gift_card_id=None, code=None):
        rows = self.store.rows("gift_card_ledger")
        if code:
            card = self._gift_card_by_code(
                code, allow_exhausted=True, allow_expired=True)
            gift_card_id = card["id"]
        if gift_card_id is not None:
            rows = [r for r in rows
                    if r["gift_card_id"] == gift_card_id]
        return rows

    def adjust_gift_card(self, gift_card_id, delta_cents,
                         notes=""):
        with self.store.transaction():
            card = self.get_gift_card(gift_card_id)
            if card["status"] in ("cancelled", "expired"):
                raise ConflictError(
                    f"cannot adjust a {card['status']} card",
                    "GIFT_CARD")
            delta = d.require_int(delta_cents, "delta_cents",
                                  -d.MAX_MONEY_CENTS,
                                  d.MAX_MONEY_CENTS)
            if delta == 0:
                raise ValidationError(
                    "adjustment cannot be zero", "RANGE")
            self._gift_ledger(card, "adjust", delta, notes=notes)
            return self.get_gift_card(gift_card_id)

    def cancel_gift_card(self, gift_card_id, refund_unused=False,
                         method="cash"):
        with self.store.transaction():
            card = self.get_gift_card(gift_card_id)
            if card["status"] == "cancelled":
                raise ConflictError("gift card already cancelled",
                                    "GIFT_CARD")
            method = d.require_choice(method, d.PAYOUT_METHODS,
                                      "method")
            balance = card["balance_cents"]
            if balance > 0 and not refund_unused:
                raise ConflictError(
                    "card still has a balance; pass "
                    "refund_unused to pay it out", "GIFT_CARD")
            if balance > 0:
                self._gift_ledger(card, "cancel", -balance)
                self.store.insert("payouts", {
                    "customer_id": card["customer_id"],
                    "kind": "gift_card_refund",
                    "reference_id": gift_card_id, "method": method,
                    "amount_cents": balance,
                    "currency": card["currency"],
                    "paid_on": self.today().isoformat(),
                    "notes": "unused gift card balance paid out",
                    "created_at": self._stamp()})
            self.store.update("gift_cards", gift_card_id,
                              {"status": "cancelled",
                               "balance_cents": 0})
            return self.get_gift_card(gift_card_id)

    def expire_gift_cards(self, as_of=None):
        with self.store.transaction():
            day = d.parse_date(as_of, "as_of", allow_empty=True) \
                or self.today()
            if day > self.today():
                raise ValidationError(
                    "expiry never runs into the future", "RANGE")
            expired = []
            for card in self.store.rows(
                    "gift_cards",
                    "status IN ('active','exhausted')"):
                if card["expires_on"] \
                        and card["expires_on"] < day.isoformat():
                    self._gift_ledger(card, "expire", 0)
                    self.store.update("gift_cards", card["id"],
                                      {"status": "expired"})
                    expired.append(self.get_gift_card(card["id"]))
            return expired

    # -- invoices ----------------------------------------------------------------------
    def _invoiced_cents(self, job_id=None, sale_id=None):
        if job_id is not None:
            rows = self.store.rows(
                "invoices", "job_id=? AND status<>'void'",
                (job_id,))
        else:
            rows = self.store.rows(
                "invoices",
                "retail_sale_id=? AND status<>'void'", (sale_id,))
        return sum(r["total_cents"] for r in rows), rows

    def create_invoice(self, job_id=None, retail_sale_id=None,
                       notes=""):
        with self.store.transaction():
            if bool(job_id) == bool(retail_sale_id):
                raise ValidationError(
                    "invoice exactly one of a job or a retail sale",
                    "FIELD")
            if job_id:
                job = self.get_job(job_id)
                if job["status"] == "cancelled":
                    raise ConflictError(
                        "cannot invoice a cancelled job",
                        "PIPELINE")
                already, existing = self._invoiced_cents(
                    job_id=job_id)
                amount = job["total_cents"] - already
                if amount <= 0:
                    raise ConflictError(
                        "job is already fully invoiced; later "
                        "charges get a supplementary invoice",
                        "INVOICED")
                kind = "supplementary" if existing else "standard"
                currency = job["currency"]
                customer_id = job["customer_id"]
                if kind == "standard":
                    lines = [{
                        "description": line["description"],
                        "quantity": line["quantity"],
                        "unit_cents": line["unit_cents"],
                        "line_total_cents":
                            line["line_total_cents"]}
                        for line in self.job_lines(job_id)]
                    extra = amount - sum(
                        line["line_total_cents"] for line in lines)
                    if extra:
                        lines.append({
                            "description": "Rush / discount / "
                            "storage adjustment", "quantity": 1,
                            "unit_cents": extra,
                            "line_total_cents": extra})
                else:
                    lines = [{
                        "description": "Supplementary charges "
                        f"for {job['claim_number']}",
                        "quantity": 1, "unit_cents": amount,
                        "line_total_cents": amount}]
            else:
                sale = self.get_sale(retail_sale_id)
                refunded = sum(
                    line["refunded_cents"] for line in
                    self.store.rows("retail_sale_lines",
                                    "sale_id=?", (retail_sale_id,)))
                net = sale["total_cents"] - refunded
                already, existing = self._invoiced_cents(
                    sale_id=retail_sale_id)
                amount = net - already
                if amount <= 0:
                    raise ConflictError(
                        "sale is already fully invoiced (void the "
                        "invoice before returns, then re-invoice "
                        "the net)", "INVOICED")
                kind = "supplementary" if existing else "retail"
                currency = sale["currency"]
                customer_id = sale["customer_id"]
                lines = [{
                    "description": f"Retail sale #{retail_sale_id}",
                    "quantity": 1, "unit_cents": amount,
                    "line_total_cents": amount}]
            vat_bps = self._setting_int("vat_bps")
            net_cents, vat_cents = d.vat_split(amount, vat_bps)
            number = f"INV-{self.store.next_counter('invoice'):06d}"
            while self.store.one("invoices", "number=?", (number,)):
                number = \
                    f"INV-{self.store.next_counter('invoice'):06d}"
            due = self.today() + timedelta(
                days=self._setting_int("invoice_due_days"))
            iid = self.store.insert("invoices", {
                "number": number, "kind": kind, "job_id": job_id,
                "retail_sale_id": retail_sale_id,
                "customer_id": customer_id, "currency": currency,
                "total_cents": amount, "net_cents": net_cents,
                "vat_cents": vat_cents, "vat_bps": vat_bps,
                "status": "open",
                "issued_on": self.today().isoformat(),
                "due_on": due.isoformat(),
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            for line in lines:
                self.store.insert("invoice_lines", {
                    "invoice_id": iid,
                    "created_at": self._stamp(), **line})
            return self.invoice_detail(iid)

    def invoice_detail(self, invoice_id):
        invoice = dict(self.get_invoice(invoice_id))
        invoice["lines"] = self.store.rows(
            "invoice_lines", "invoice_id=?", (invoice_id,))
        return invoice

    def list_invoices(self, job_id=None, status=None,
                      customer_id=None):
        rows = self.store.rows("invoices")
        if job_id is not None:
            rows = [r for r in rows if r["job_id"] == job_id]
        if status:
            d.require_choice(status, d.INVOICE_STATUSES, "status")
            rows = [r for r in rows if r["status"] == status]
        if customer_id is not None:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        return rows

    def set_invoice_status(self, invoice_id, status):
        with self.store.transaction():
            invoice = self.get_invoice(invoice_id)
            status = d.require_choice(status, d.INVOICE_STATUSES,
                                      "status")
            allowed = {"open": ("paid", "void"),
                       "paid": ("void",), "void": ()}
            if status not in allowed[invoice["status"]]:
                raise ConflictError(
                    f"invoice cannot go from "
                    f"'{invoice['status']}' to '{status}'",
                    "INVOICE")
            self.store.update("invoices", invoice_id,
                              {"status": status})
            return self.invoice_detail(invoice_id)

    def void_invoice(self, invoice_id):
        return self.set_invoice_status(invoice_id, "void")

    def pay_invoice(self, invoice_id):
        return self.set_invoice_status(invoice_id, "paid")

    # -- retail sales --------------------------------------------------------------------
    def create_retail_sale(self, lines, customer_id=None,
                           discount_bps=0, method="cash",
                           gift_card_code=None, staff_id=None,
                           currency=None, notes=""):
        with self.store.transaction():
            if not isinstance(lines, (list, tuple)) or not lines:
                raise ValidationError(
                    "a sale needs at least one line", "REQUIRED")
            method = d.require_choice(method, d.PAYMENT_METHODS,
                                      "method")
            discount_bps = d.require_bps(discount_bps,
                                         "discount_bps")
            if discount_bps > self._setting_int(
                    "max_discount_bps"):
                raise ValidationError(
                    "discount exceeds the maximum allowed",
                    "DISCOUNT_CAP")
            self._check_staff_active(staff_id)
            customer = None
            if customer_id is not None:
                customer = self.get_customer(customer_id)
            if method == "account" and customer is None:
                raise ValidationError(
                    "on-account sales need a customer", "REQUIRED")
            currency = d.validate_currency(
                currency or self.settings()["currency"])
            prepared = []
            seen = set()
            for spec in lines:
                if not isinstance(spec, dict):
                    raise ValidationError(
                        "sale line must be an object", "TYPE")
                unknown = set(spec) - {"item_id", "sku",
                                       "quantity"}
                if unknown:
                    raise ValidationError(
                        f"unknown sale line field(s): "
                        f"{', '.join(sorted(unknown))}", "FIELD")
                if spec.get("item_id"):
                    item = self.get_inventory_item(spec["item_id"])
                elif spec.get("sku"):
                    item = self.find_inventory_by_sku(spec["sku"])
                else:
                    raise ValidationError(
                        "sale line needs item_id or sku", "REQUIRED")
                if item["id"] in seen:
                    raise ValidationError(
                        "combine duplicate items into one line",
                        "DUPLICATE")
                seen.add(item["id"])
                if not item["active"]:
                    raise ConflictError(
                        f"{item['sku']} is inactive", "INACTIVE")
                if item["retail_price_cents"] <= 0:
                    raise ValidationError(
                        f"{item['sku']} has no retail price",
                        "PRICE")
                quantity = d.require_int(
                    spec.get("quantity", 1), "quantity", 1,
                    d.MAX_QUANTITY)
                if quantity > item["quantity"]:
                    raise ConflictError(
                        f"insufficient stock of {item['sku']}",
                        "STOCK")
                prepared.append((item, quantity))
            subtotal = sum(item["retail_price_cents"] * qty
                           for item, qty in prepared)
            if subtotal > 10 ** 15:
                raise ValidationError(
                    "sale subtotal is unreasonably large", "RANGE")
            discount = d.percent_of(subtotal, discount_bps)
            total = subtotal - discount
            gift_card = None
            if method == "gift_card":
                if not gift_card_code:
                    raise ValidationError(
                        "gift_card_code is required", "REQUIRED")
                gift_card = self._gift_card_by_code(gift_card_code)
                if gift_card["balance_cents"] < total:
                    raise ConflictError(
                        "gift card balance is insufficient",
                        "GIFT_CARD")
            elif gift_card_code:
                raise ValidationError(
                    "gift_card_code only applies to gift-card "
                    "tender", "FIELD")
            if method == "account":
                self._require_account_currency(currency)
            if method == "account" and \
                    customer["account_balance_cents"] + total > \
                    customer["credit_limit_cents"]:
                raise ConflictError(
                    "on-account sale would exceed the credit "
                    "limit", "CREDIT_LIMIT")
            sale_id = self.store.insert("retail_sales", {
                "customer_id": customer_id, "status": "completed",
                "currency": currency, "subtotal_cents": subtotal,
                "discount_bps": discount_bps,
                "discount_cents": discount, "total_cents": total,
                "sold_on": self.today().isoformat(),
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            for item, quantity in prepared:
                self.store.insert("retail_sale_lines", {
                    "sale_id": sale_id, "item_id": item["id"],
                    "sku": item["sku"], "name": item["name"],
                    "quantity": quantity,
                    "unit_cents": item["retail_price_cents"],
                    "line_total_cents":
                        quantity * item["retail_price_cents"],
                    "returned_quantity": 0, "refunded_cents": 0,
                    "created_at": self._stamp()})
                self._move_stock(item, -quantity, "retail_sale",
                                 sale_id=sale_id)
            if gift_card is not None and total > 0:
                self._redeem_gift_card(gift_card, total, currency,
                                       sale_id=sale_id)
            # A zero-total sale records no payment row (a
            # zero-amount payment would fail backup validation).
            if total > 0:
                self._insert_payment(
                    customer_id, None, sale_id,
                    gift_card["id"] if gift_card else None,
                    staff_id, "retail", method, total, currency,
                    self.today(), None, notes)
            if method == "account":
                self.store.update("customers", customer_id, {
                    "account_balance_cents":
                        customer["account_balance_cents"] + total})
            return self.sale_detail(sale_id)

    def sale_detail(self, sale_id):
        sale = dict(self.get_sale(sale_id))
        sale["lines"] = self.store.rows(
            "retail_sale_lines", "sale_id=?", (sale_id,))
        sale["refunded_cents"] = sum(
            line["refunded_cents"] for line in sale["lines"])
        return sale

    def list_retail_sales(self, customer_id=None, status=None):
        rows = self.store.rows("retail_sales")
        if customer_id is not None:
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        if status:
            d.require_choice(status, d.RETAIL_SALE_STATUSES,
                             "status")
            rows = [r for r in rows if r["status"] == status]
        return rows

    def return_retail_items(self, sale_id, returns, method=None,
                            restock=True, gift_card_code=None,
                            staff_id=None):
        """Refund exactly the discounted share actually paid.

        Sequential partial returns true up: each line's cumulative
        refund target is its discounted share for the cumulative
        returned quantity, and the return that completes the sale
        refunds the exact remainder, so no cents are stranded.
        Duplicate specs for one line (by line_id, sku, or both) are
        aggregated before the quantity check. The refund follows
        the money: the unsettled on-account share returns to the
        account, the settled share returns by the settlement
        tender (split into one refund row per tender when both
        apply); an explicit method must fit its refundable bucket.
        """
        with self.store.transaction():
            sale = self.get_sale(sale_id)
            if not isinstance(returns, (list, tuple)) \
                    or not returns:
                raise ValidationError(
                    "returns need at least one line", "REQUIRED")
            invoiced, _ = self._invoiced_cents(sale_id=sale_id)
            if invoiced > 0:
                raise ConflictError(
                    "void the sale invoice before returns, then "
                    "re-invoice the net amount", "INVOICED")
            if method is not None:
                method = d.require_choice(method, d.REFUND_METHODS,
                                          "method")
            self._check_staff_active(staff_id)
            lines = {line["id"]: line for line in self.store.rows(
                "retail_sale_lines", "sale_id=?", (sale_id,))}
            # Aggregate duplicate specs by line before checking
            # quantities, so [{6}, {6}] against 10 sold cannot
            # restock/refund 12.
            aggregated = {}
            for spec in returns:
                if not isinstance(spec, dict):
                    raise ValidationError(
                        "return line must be an object", "TYPE")
                line = None
                if spec.get("line_id") in lines:
                    line = lines[spec["line_id"]]
                elif spec.get("sku"):
                    for candidate in lines.values():
                        if candidate["sku"] == d.validate_code(
                                spec["sku"], "sku"):
                            line = candidate
                if line is None:
                    raise ValidationError(
                        "return line does not belong to this sale",
                        "OWNER")
                quantity = d.require_int(
                    spec.get("quantity", 1), "quantity", 1,
                    d.MAX_QUANTITY)
                aggregated[line["id"]] = aggregated.get(
                    line["id"], 0) + quantity
            prepared = []
            for line_id, quantity in aggregated.items():
                line = lines[line_id]
                if line["returned_quantity"] + quantity > \
                        line["quantity"]:
                    raise ValidationError(
                        "cannot return more than was sold",
                        "QUANTITY")
                prepared.append((line, quantity))
            subtotal = sale["subtotal_cents"]
            total = sale["total_cents"]
            already_refunded = sum(
                line["refunded_cents"] for line in lines.values())
            completing = all(
                line["returned_quantity"] + aggregated.get(
                    line["id"], 0) >= line["quantity"]
                for line in lines.values())
            refund_total = 0
            updates = []
            for line, quantity in prepared:
                cumulative = line["returned_quantity"] + quantity
                if subtotal:
                    target = (2 * line["line_total_cents"]
                              * cumulative * total
                              + line["quantity"] * subtotal) \
                        // (2 * line["quantity"] * subtotal)
                else:
                    target = 0
                amount = target - line["refunded_cents"]
                updates.append((line, quantity, amount))
                refund_total += amount
            if completing:
                refund_total = total - already_refunded
                line, quantity, amount = updates[-1]
                updates[-1] = (
                    line, quantity,
                    amount + (refund_total
                              - sum(u[2] for u in updates)))
            # Split the refund across refundable tenders.
            buckets = self._sale_refundable_by_method(sale)
            if refund_total > sum(buckets.values()):
                raise ValidationError(
                    "refund exceeds what was paid for this sale",
                    "REFUND_ROUTE")
            split = []
            if refund_total > 0:
                if method is not None:
                    if refund_total > buckets.get(method, 0):
                        raise ValidationError(
                            f"refund by {method} exceeds what "
                            f"was paid by that route "
                            f"({buckets.get(method, 0)} "
                            "refundable)", "REFUND_ROUTE")
                    split = [(method, refund_total)]
                else:
                    # Settlement tenders first, then the account,
                    # then any other original tender.
                    order = sorted(
                        buckets,
                        key=lambda m: (m == "account", m))
                    remaining = refund_total
                    for tender in order:
                        take = min(remaining, buckets[tender])
                        if take:
                            split.append((tender, take))
                            remaining -= take
                        if not remaining:
                            break
            payments = self.store.rows(
                "payments", "retail_sale_id=?", (sale_id,))
            gift_card = None
            gift_amount = sum(amount for tender, amount in split
                              if tender == "gift_card")
            if gift_amount > 0:
                if gift_card_code:
                    gift_card = self._gift_card_by_code(
                        gift_card_code, allow_exhausted=True,
                        allow_expired=True)
                    if gift_card["customer_id"] not in (
                            None, sale["customer_id"]):
                        raise ConflictError(
                            "refunds cannot go onto another "
                            "customer's card", "OWNER")
                elif payments and payments[0]["gift_card_id"]:
                    gift_card = self.get_gift_card(
                        payments[0]["gift_card_id"])
                else:
                    raise ValidationError(
                        "no gift card on file for this refund",
                        "REQUIRED")
                self._credit_gift_card(
                    gift_card, gift_amount, sale["currency"],
                    sale_id=sale_id)
            elif gift_card_code:
                raise ValidationError(
                    "gift_card_code only applies to gift-card "
                    "refunds", "FIELD")
            for line, quantity, amount in updates:
                fresh = self.store.row("retail_sale_lines",
                                       line["id"])
                self.store.update("retail_sale_lines", line["id"], {
                    "returned_quantity":
                        fresh["returned_quantity"] + quantity,
                    "refunded_cents":
                        fresh["refunded_cents"] + amount})
                if restock:
                    self._move_stock(
                        self.get_inventory_item(line["item_id"]),
                        quantity, "retail_return", sale_id=sale_id)
            for tender, amount in split:
                self.store.insert("refunds", {
                    "customer_id": sale["customer_id"],
                    "job_id": None, "retail_sale_id": sale_id,
                    "gift_card_id": gift_card["id"]
                    if tender == "gift_card" and gift_card
                    else None,
                    "staff_id": staff_id, "method": tender,
                    "amount_cents": amount,
                    "currency": sale["currency"],
                    "reason": "retail return",
                    "commission_bps":
                        self._commission_snapshot(staff_id),
                    "idempotency_key": None,
                    "refunded_on": self.today().isoformat(),
                    "created_at": self._stamp()})
                if tender == "account" \
                        and sale["customer_id"] is not None:
                    customer = self.get_customer(
                        sale["customer_id"])
                    if customer["account_balance_cents"] < amount:
                        raise ConflictError(
                            "account refund exceeds the account "
                            "balance", "BALANCE")
                    self.store.update("customers", customer["id"], {
                        "account_balance_cents":
                            customer["account_balance_cents"]
                            - amount})
            fresh_lines = self.store.rows(
                "retail_sale_lines", "sale_id=?", (sale_id,))
            if all(line["returned_quantity"] >= line["quantity"]
                   for line in fresh_lines):
                status = "returned"
            elif any(line["returned_quantity"] for line
                     in fresh_lines):
                status = "partially_returned"
            else:
                status = "completed"
            self.store.update("retail_sales", sale_id,
                              {"status": status})
            detail = self.sale_detail(sale_id)
            detail["refund_cents"] = refund_total
            detail["refund_method"] = split[0][0] \
                if len(split) == 1 else (
                    "mixed" if split else (method or "cash"))
            detail["refund_split"] = [
                {"method": tender, "amount_cents": amount}
                for tender, amount in split]
            return detail

    # -- claims ----------------------------------------------------------------------------
    def claim_cap_cents(self, job):
        multiple = self._setting_int("claim_cap_multiple")
        charge_cap = multiple * max(
            0, job["total_cents"] - job["storage_fee_cents"])
        insurance = 0
        for item in self.job_items(job["id"]):
            insurance = max(
                insurance,
                item["watch"]["insurance_value_cents"])
        return max(charge_cap, insurance)

    def _claims_reserved_cents(self, job_id, exclude_id=None):
        reserved = 0
        for claim in self.store.rows(
                "claims", "job_id=?", (job_id,)):
            if exclude_id and claim["id"] == exclude_id:
                continue
            if claim["status"] in ("open", "investigating"):
                reserved += claim["claimed_cents"]
            elif claim["status"] in ("approved", "paid"):
                reserved += max(claim["approved_cents"],
                                claim["paid_cents"])
        return reserved

    def add_claim(self, job_id, kind, description, claimed_cents,
                  item_id=None, notes=""):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] == "cancelled":
                raise ConflictError(
                    "claims cannot open on a cancelled job",
                    "PIPELINE")
            kind = d.require_choice(kind, d.CLAIM_KINDS, "kind")
            claimed = d.require_money(claimed_cents,
                                      "claimed_cents")
            if item_id is not None:
                item = self._require("job_items", item_id, "item")
                if item["job_id"] != job_id:
                    raise ValidationError(
                        "item does not belong to this job", "OWNER")
            cap = self.claim_cap_cents(job)
            if self._claims_reserved_cents(job_id) + claimed > cap:
                raise ValidationError(
                    "claim exceeds the aggregate liability cap "
                    f"for this job ({cap})", "CLAIM_CAP")
            cid = self.store.insert("claims", {
                "job_id": job_id, "item_id": item_id,
                "customer_id": job["customer_id"], "kind": kind,
                "description": d.require_text(
                    description, "description", 1000),
                "claimed_cents": claimed, "approved_cents": 0,
                "paid_cents": 0, "status": "open",
                "currency": job["currency"],
                "opened_on": self.today().isoformat(),
                "resolved_on": "",
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            return self.get_claim(cid)

    def set_claim_status(self, claim_id, status,
                         approved_cents=None):
        with self.store.transaction():
            claim = self.get_claim(claim_id)
            status = d.require_choice(status, d.CLAIM_STATUSES,
                                      "status")
            allowed = {"open": ("investigating", "approved",
                                "rejected"),
                       "investigating": ("approved", "rejected"),
                       "approved": (), "rejected": (), "paid": ()}
            if status not in allowed[claim["status"]]:
                raise ConflictError(
                    f"claim cannot go from '{claim['status']}' to "
                    f"'{status}' (pay an approved claim instead)",
                    "CLAIM")
            values = {"status": status}
            if status == "approved":
                approved = claim["claimed_cents"] \
                    if approved_cents is None else d.require_money(
                        approved_cents, "approved_cents",
                        allow_zero=True)
                if approved > claim["claimed_cents"]:
                    raise ValidationError(
                        "approved amount cannot exceed the claim",
                        "CLAIM_CAP")
                job = self.get_job(claim["job_id"])
                others = self._claims_reserved_cents(
                    claim["job_id"], exclude_id=claim_id)
                if others + approved > self.claim_cap_cents(job):
                    raise ValidationError(
                        "approval exceeds the aggregate liability "
                        "cap", "CLAIM_CAP")
                values["approved_cents"] = approved
                if approved == 0:
                    values["resolved_on"] = \
                        self.today().isoformat()
            if status == "rejected":
                values["resolved_on"] = self.today().isoformat()
            self.store.update("claims", claim_id, values)
            return self.get_claim(claim_id)

    def pay_claim(self, claim_id, amount_cents=None, method="cash"):
        with self.store.transaction():
            claim = self.get_claim(claim_id)
            if claim["status"] != "approved":
                raise ConflictError(
                    "only an approved claim can be paid", "CLAIM")
            method = d.require_choice(method, d.PAYOUT_METHODS,
                                      "method")
            remaining = claim["approved_cents"] \
                - claim["paid_cents"]
            if remaining <= 0:
                raise ConflictError(
                    "claim is already paid in full", "CLAIM")
            amount = remaining if amount_cents is None \
                else d.require_money(amount_cents)
            if amount > remaining:
                raise ValidationError(
                    "payment exceeds the approved remainder",
                    "OVERPAYMENT")
            paid = claim["paid_cents"] + amount
            values = {"paid_cents": paid}
            if paid >= claim["approved_cents"]:
                values["status"] = "paid"
                values["resolved_on"] = self.today().isoformat()
            self.store.update("claims", claim_id, values)
            self.store.insert("payouts", {
                "customer_id": claim["customer_id"],
                "kind": "claim", "reference_id": claim_id,
                "method": method, "amount_cents": amount,
                "currency": claim["currency"],
                "paid_on": self.today().isoformat(),
                "notes": f"claim #{claim_id}",
                "created_at": self._stamp()})
            return self.get_claim(claim_id)

    def list_claims(self, status=None, job_id=None):
        rows = self.store.rows("claims")
        if status:
            d.require_choice(status, d.CLAIM_STATUSES, "status")
            rows = [r for r in rows if r["status"] == status]
        if job_id is not None:
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    # -- expenses ----------------------------------------------------------------------------
    def add_expense(self, category, amount_cents, description="",
                    spent_on=None, currency=None):
        with self.store.transaction():
            day = d.parse_date(spent_on, "spent_on",
                               allow_empty=True) or self.today()
            if day > self.today():
                raise ValidationError(
                    "expense date cannot be in the future", "RANGE")
            eid = self.store.insert("expenses", {
                "category": d.require_choice(
                    category, d.EXPENSE_CATEGORIES, "category"),
                "amount_cents": d.require_money(amount_cents),
                "currency": d.validate_currency(
                    currency or self.settings()["currency"]),
                "description": d.optional_text(description,
                                               "description", 500),
                "spent_on": day.isoformat(), "deleted_at": "",
                "created_at": self._stamp()})
            return self.store.row("expenses", eid)

    def list_expenses(self, category=None, since=None, until=None):
        rows = [r for r in self.store.rows("expenses")
                if not r["deleted_at"]]
        if category:
            d.require_choice(category, d.EXPENSE_CATEGORIES,
                             "category")
            rows = [r for r in rows if r["category"] == category]
        if since:
            rows = [r for r in rows if r["spent_on"] >= str(since)]
        if until:
            rows = [r for r in rows if r["spent_on"] <= str(until)]
        return rows

    def delete_expense(self, expense_id):
        with self.store.transaction():
            expense = self._require("expenses", expense_id,
                                    "expense")
            if expense["deleted_at"]:
                raise ConflictError("expense already deleted",
                                    "DELETED")
            self.store.update("expenses", expense_id,
                              {"deleted_at": self._stamp()})
            return self.store.row("expenses", expense_id)

    # -- payroll / statement -------------------------------------------------------------------
    def _refund_original_payment(self, refund):
        """Payment whose commission a refund claws back."""
        candidates = []
        if refund["gift_card_id"]:
            candidates = [p for p in self.store.rows(
                "payments", "gift_card_id=?",
                (refund["gift_card_id"],))
                if p["kind"] == "gift_card_sale"]
        if not candidates and refund["job_id"] is not None:
            candidates = self.store.rows(
                "payments", "job_id=?", (refund["job_id"],))
        if not candidates and refund["retail_sale_id"] is not None:
            candidates = self.store.rows(
                "payments", "retail_sale_id=?",
                (refund["retail_sale_id"],))
        candidates = [p for p in candidates
                      if p["staff_id"] is not None
                      and p["commission_bps"] >= 0
                      and p["method"] not in ("account",
                                              "gift_card")]
        if not candidates:
            # Settled-account refund: the charge named the staff
            # member even though commission was earned at
            # settlement; fall back to any staffed payment.
            if refund["job_id"] is not None:
                pool = self.store.rows(
                    "payments", "job_id=?", (refund["job_id"],))
            elif refund["retail_sale_id"] is not None:
                pool = self.store.rows(
                    "payments", "retail_sale_id=?",
                    (refund["retail_sale_id"],))
            else:
                pool = []
            candidates = [p for p in pool
                          if p["staff_id"] is not None
                          and p["commission_bps"] >= 0]
        same_method = [p for p in candidates
                       if p["method"] == refund["method"]]
        chosen = same_method or candidates
        return chosen[-1] if chosen else None

    def payroll(self, staff_id=None, since=None, until=None):
        shop_currency = self.settings()["currency"]
        since_day = d.parse_date(since, "since", allow_empty=True)
        until_day = d.parse_date(until, "until", allow_empty=True)

        def in_window(day_text):
            if not day_text:
                return False
            day = day_text[:10]
            if since_day and day < since_day.isoformat():
                return False
            if until_day and day > until_day.isoformat():
                return False
            return True

        people = self.list_staff(include_inactive=True)
        if staff_id is not None:
            people = [self.get_staff(staff_id)]
        result = []
        for person in people:
            by_currency = {}

            def entry(currency):
                return by_currency.setdefault(currency, {
                    "currency": currency, "hourly_cents": 0,
                    "piece_cents": 0, "commission_cents": 0,
                    "shift_minutes": 0, "assignments_done": 0,
                    "total_cents": 0})

            for shift in self.store.rows(
                    "shifts", "staff_id=? AND deleted_at=''",
                    (person["id"],)):
                if shift["starts_at"][:10] > \
                        self.today().isoformat():
                    continue
                if not in_window(shift["starts_at"]):
                    continue
                bucket = entry(shop_currency)
                bucket["shift_minutes"] += shift["minutes"]
                bucket["hourly_cents"] += (
                    shift["minutes"] * shift["hourly_rate_cents"]
                    + 30) // 60
            for assignment in self.store.rows(
                    "assignments",
                    "staff_id=? AND status='done'", (person["id"],)):
                if not in_window(assignment["finished_at"]):
                    continue
                bucket = entry(assignment["currency"]
                               or shop_currency)
                bucket["assignments_done"] += 1
                bucket["piece_cents"] += d.percent_of(
                    assignment["piece_base_cents"],
                    assignment["piece_rate_bps"])
            for payment in self.store.rows(
                    "payments", "staff_id=?", (person["id"],)):
                if payment["commission_bps"] < 0:
                    continue
                # Commission attaches to cash actually collected,
                # once: an account charge earns nothing until its
                # settlement, and a gift card earns at sale, not
                # again at redemption.
                if payment["method"] in ("account", "gift_card"):
                    continue
                if not in_window(payment["paid_on"]):
                    continue
                bucket = entry(payment["currency"])
                bucket["commission_cents"] += d.percent_of(
                    payment["amount_cents"],
                    payment["commission_bps"])
            for refund in self.store.rows("refunds"):
                # Refunds to the account or a gift card claw back
                # nothing: no commission was earned on that money
                # (account charge / gift redemption), and the cash
                # is still held as liability.
                if refund["method"] in ("account", "gift_card"):
                    continue
                if not in_window(refund["refunded_on"]):
                    continue
                staff_id = refund["staff_id"]
                bps = refund["commission_bps"]
                if staff_id is None or bps < 0:
                    # Attribute the clawback to whoever collected
                    # the original money when the refund itself
                    # names no staff member.
                    original = self._refund_original_payment(refund)
                    if original is not None:
                        if staff_id is None:
                            staff_id = original["staff_id"]
                        if bps < 0:
                            bps = original["commission_bps"]
                if staff_id != person["id"] or bps < 0:
                    continue
                bucket = entry(refund["currency"])
                bucket["commission_cents"] -= d.percent_of(
                    refund["amount_cents"], bps)
            for bucket in by_currency.values():
                bucket["total_cents"] = (
                    bucket["hourly_cents"] + bucket["piece_cents"]
                    + bucket["commission_cents"])
            result.append({
                "staff_id": person["id"], "name": person["name"],
                "role": person["role"],
                "by_currency": [by_currency[key] for key in
                                sorted(by_currency)]})
        return result

    def customer_statement(self, customer_id):
        customer = self.get_customer(customer_id)
        jobs = [self.job_detail(job["id"]) for job in
                self.store.rows("jobs", "customer_id=?",
                                (customer_id,))]
        return {
            "customer": customer,
            "jobs": jobs,
            "payments": self.list_payments(
                customer_id=customer_id),
            "refunds": [r for r in self.store.rows("refunds")
                        if r["customer_id"] == customer_id],
            "invoices": self.list_invoices(
                customer_id=customer_id),
            "gift_cards": self.list_gift_cards(
                customer_id=customer_id),
            "watches": self.list_watches(
                customer_id=customer_id),
            "account_balance_cents":
                customer["account_balance_cents"],
            "credit_limit_cents": customer["credit_limit_cents"],
            "open_job_balance_by_currency": _sum_by_currency(
                (job["currency"], job["balance_cents"])
                for job in jobs
                if job["status"] not in ("cancelled",)),
        }


def _sum_by_currency(pairs):
    totals = {}
    for currency, amount in pairs:
        totals[currency] = totals.get(currency, 0) + amount
    return [{"currency": key, "amount_cents": totals[key]}
            for key in sorted(totals)]
