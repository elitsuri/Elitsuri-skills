"""Business logic for ShoeDesk Pro.

Every mutation runs inside one store transaction, so a rejected
operation never leaves half-written records. Money is integer cents
everywhere; a job total is always
``subtotal + rush - discount + storage fees`` and is recomputed
from its lines, never trusted from the caller.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import domain as d
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


class ShoeService:
    def __init__(self, db_path="shoedesk.db", clock=None):
        self.store = Store(db_path)
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def close(self):
        self.store.close()

    def now(self):
        moment = self._clock()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc)

    def _tz(self):
        name = self.store.settings().get("timezone", "")
        if name:
            try:
                from zoneinfo import ZoneInfo
                return ZoneInfo(name)
            except Exception:
                pass
        return datetime.now().astimezone().tzinfo

    def today(self):
        return self.now().astimezone(self._tz()).date()

    def _stamp(self):
        return d.format_timestamp(self.now())

    # --- settings ------------------------------------------------------
    def settings(self):
        return self.store.settings()

    def update_settings(self, **values):
        if not values:
            raise ValidationError("no settings given", "SETTING")
        current = self.store.settings()
        cleaned = d.validate_settings(values, current)
        with self.store.transaction():
            if "currency" in cleaned \
                    and cleaned["currency"] != current["currency"]:
                # Account balances and headline reports are
                # denominated in the shop currency; changing it
                # after money has been recorded would silently
                # redenominate balances and orphan history.
                money_tables = ("jobs", "payments", "refunds",
                                "payouts", "invoices",
                                "retail_sales", "gift_cards",
                                "claims", "expenses")
                has_money = any(self.store.all(table)
                                for table in money_tables) or any(
                    c["account_balance_cents"]
                    for c in self.store.all("customers"))
                if has_money:
                    raise ConflictError(
                        "shop currency cannot change once money "
                        "has been recorded; existing balances and "
                        "history are denominated in "
                        f"{current['currency']}", "CURRENCY")
            storage_keys = ("storage_fee_cents_per_day",
                            "storage_free_days")
            if any(key in cleaned
                   and cleaned[key] != current[key]
                   for key in storage_keys):
                # Assess everything due at the rate/window in
                # force until today, so a rate rise (including
                # from a zero rate) or a shorter free window
                # never applies retroactively to days already
                # lived through. Stamping every ready job
                # through today also covers jobs that were not
                # yet chargeable under the old window: the new
                # policy prices only days after the change.
                if int(current["storage_fee_cents_per_day"]) > 0:
                    self.accrue_storage_fees()
                today = self.today().isoformat()
                for job in self.store.all("jobs"):
                    if job["status"] in ("ready", "unclaimed") \
                            and job["ready_on"] \
                            and job["storage_assessed_through"] \
                            < today:
                        self.store.update("jobs", job["id"], {
                            "storage_assessed_through": today})
            for key, value in cleaned.items():
                self.store.set_setting(key, value)
        return self.store.settings()

    def _setting_int(self, key):
        return int(self.store.settings()[key])

    # --- generic helpers -------------------------------------------------
    def _require(self, table, row_id, label):
        row_id = d.require_int(row_id, f"{label}_id", 1)
        row = self.store.get(table, row_id)
        if row is None:
            raise NotFoundError(f"{label} {row_id} not found")
        return row

    def get_customer(self, customer_id):
        return self._require("customers", customer_id, "customer")

    def get_staff(self, staff_id):
        return self._require("staff", staff_id, "staff")

    def get_service(self, service_id):
        return self._require("service_catalog", service_id, "service")

    def get_item(self, item_id):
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
        return self._require("assignments", assignment_id, "assignment")

    @staticmethod
    def _check_changes(changes, allowed, label):
        unknown = set(changes) - set(allowed)
        if unknown:
            raise ValidationError(
                f"cannot update {label} fields: "
                f"{', '.join(sorted(unknown))}", "FIELD")
        if not changes:
            raise ValidationError(f"no {label} changes given", "FIELD")

    # --- customers ---------------------------------------------------------
    def add_customer(self, name, phone="", email="", address="",
                     source="walk_in", credit_limit_cents=0,
                     notes=""):
        name = d.require_text(name, "name", 120)
        phone = d.validate_phone(phone)
        email = d.validate_email(email)
        if not phone and not email:
            raise ValidationError(
                "a customer needs a phone or an email", "REQUIRED")
        address = d.optional_text(address, "address", 300)
        source = d.require_choice(source, d.CUSTOMER_SOURCES, "source")
        credit_limit_cents = d.require_money(
            credit_limit_cents, "credit_limit_cents", allow_zero=True)
        notes = d.optional_text(notes, "notes")
        with self.store.transaction():
            self._check_customer_unique(email, phone)
            row_id = self.store.insert("customers", {
                "name": name, "phone": phone, "email": email,
                "address": address, "source": source,
                "credit_limit_cents": credit_limit_cents,
                "notes": notes, "active": 1,
                "created_at": self._stamp()})
            return self.get_customer(row_id)

    def _check_customer_unique(self, email, phone, exclude_id=None):
        for other in self.store.all(
                "customers", "active = 1"):
            if exclude_id is not None and other["id"] == exclude_id:
                continue
            if email and other["email"] == email:
                raise ConflictError(
                    f"email {email} already belongs to customer "
                    f"{other['id']}", "DUPLICATE")
            if phone and d.normalize_phone(other["phone"]) == \
                    d.normalize_phone(phone):
                raise ConflictError(
                    f"phone {phone} already belongs to customer "
                    f"{other['id']}", "DUPLICATE")

    def update_customer(self, customer_id, **changes):
        allowed = ("name", "phone", "email", "address", "source",
                   "credit_limit_cents", "notes", "active")
        self._check_changes(changes, allowed, "customer")
        with self.store.transaction():
            customer = self.get_customer(customer_id)
            cleaned = {}
            if "name" in changes:
                cleaned["name"] = d.require_text(
                    changes["name"], "name", 120)
            if "phone" in changes:
                cleaned["phone"] = d.validate_phone(changes["phone"])
            if "email" in changes:
                cleaned["email"] = d.validate_email(changes["email"])
            if "address" in changes:
                cleaned["address"] = d.optional_text(
                    changes["address"], "address", 300)
            if "source" in changes:
                cleaned["source"] = d.require_choice(
                    changes["source"], d.CUSTOMER_SOURCES, "source")
            if "credit_limit_cents" in changes:
                limit = d.require_money(
                    changes["credit_limit_cents"],
                    "credit_limit_cents", allow_zero=True)
                if limit < customer["account_balance_cents"]:
                    raise ConflictError(
                        "credit limit cannot drop below the current "
                        "account balance", "CREDIT")
                cleaned["credit_limit_cents"] = limit
            if "notes" in changes:
                cleaned["notes"] = d.optional_text(
                    changes["notes"], "notes")
            if "active" in changes:
                want_active = d.require_bool(changes["active"],
                                             "active")
                if want_active == bool(customer["active"]):
                    raise ConflictError(
                        "customer is already "
                        + ("active" if want_active else "inactive"),
                        "STATE")
                if not want_active:
                    # Deactivation keeps its guards; apply the
                    # other changes first, then deactivate.
                    if cleaned:
                        self.store.update("customers", customer_id,
                                          cleaned)
                    return self.deactivate_customer(customer_id)
                cleaned["active"] = 1
            phone = cleaned.get("phone", customer["phone"])
            email = cleaned.get("email", customer["email"])
            will_be_active = cleaned.get(
                "active", customer["active"])
            if will_be_active and not phone and not email:
                raise ValidationError(
                    "a customer needs a phone or an email", "REQUIRED")
            if will_be_active:
                self._check_customer_unique(
                    email, phone, exclude_id=customer_id)
            return self.store.update("customers", customer_id, cleaned)

    def deactivate_customer(self, customer_id):
        with self.store.transaction():
            customer = self.get_customer(customer_id)
            if not customer["active"]:
                raise ConflictError("customer is already inactive",
                                    "STATE")
            open_jobs = [j for j in self.store.all(
                "jobs", "customer_id = ?", (customer_id,))
                if j["status"] in d.ACTIVE_JOB_STATUSES]
            if open_jobs:
                raise ConflictError(
                    f"customer has {len(open_jobs)} open job(s); "
                    "finish them before deactivating", "STATE")
            if customer["account_balance_cents"] > 0:
                raise ConflictError(
                    "customer still owes on account; settle first",
                    "STATE")
            owing = [j for j in self.store.all(
                "jobs", "customer_id = ?", (customer_id,))
                if j["status"] != "cancelled"
                and self.job_balance_cents(j) != 0]
            if owing:
                raise ConflictError(
                    "customer still has a balance on "
                    f"{len(owing)} finished job(s); settle or "
                    "refund it before deactivating", "STATE")
            return self.store.update(
                "customers", customer_id, {"active": 0})

    def list_customers(self, include_inactive=False, search=""):
        rows = self.store.all("customers", order="name, id")
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        if search:
            needle = str(search).lower()
            digits = d.normalize_phone(search)
            rows = [r for r in rows
                    if needle in r["name"].lower()
                    or needle in r["email"].lower()
                    or (digits and digits in
                        d.normalize_phone(r["phone"]))]
        return rows

    # --- service catalog ---------------------------------------------------
    def add_service(self, code, name, category="other", unit="pair",
                    price_cents=0, turnaround_days=5, notes=""):
        code = d.validate_code(code, "code")
        name = d.require_text(name, "name", 160)
        category = d.require_choice(
            category, d.SERVICE_CATEGORIES, "category")
        unit = d.require_choice(unit, d.PRICE_UNITS, "unit")
        price_cents = d.require_money(
            price_cents, "price_cents", allow_zero=True)
        turnaround_days = d.require_int(
            turnaround_days, "turnaround_days", 0, 365)
        notes = d.optional_text(notes, "notes")
        with self.store.transaction():
            if self.store.find("service_catalog", "code", code):
                raise ConflictError(
                    f"service code {code} already exists", "DUPLICATE")
            row_id = self.store.insert("service_catalog", {
                "code": code, "name": name, "category": category,
                "unit": unit, "price_cents": price_cents,
                "turnaround_days": turnaround_days, "notes": notes,
                "active": 1, "created_at": self._stamp()})
            return self.get_service(row_id)

    def update_service(self, service_id, **changes):
        allowed = ("name", "category", "unit", "price_cents",
                   "turnaround_days", "notes", "active")
        self._check_changes(changes, allowed, "service")
        with self.store.transaction():
            self.get_service(service_id)
            cleaned = {}
            if "name" in changes:
                cleaned["name"] = d.require_text(
                    changes["name"], "name", 160)
            if "category" in changes:
                cleaned["category"] = d.require_choice(
                    changes["category"], d.SERVICE_CATEGORIES,
                    "category")
            if "unit" in changes:
                cleaned["unit"] = d.require_choice(
                    changes["unit"], d.PRICE_UNITS, "unit")
            if "price_cents" in changes:
                cleaned["price_cents"] = d.require_money(
                    changes["price_cents"], "price_cents",
                    allow_zero=True)
            if "turnaround_days" in changes:
                cleaned["turnaround_days"] = d.require_int(
                    changes["turnaround_days"], "turnaround_days",
                    0, 365)
            if "notes" in changes:
                cleaned["notes"] = d.optional_text(
                    changes["notes"], "notes")
            if "active" in changes:
                cleaned["active"] = 1 if d.require_bool(
                    changes["active"], "active") else 0
            return self.store.update(
                "service_catalog", service_id, cleaned)

    def deactivate_service(self, service_id):
        return self.update_service(service_id, active=False)

    def list_services(self, category=None, include_inactive=False):
        rows = self.store.all("service_catalog", order="code, id")
        if category is not None:
            d.require_choice(category, d.SERVICE_CATEGORIES,
                             "category")
            rows = [r for r in rows if r["category"] == category]
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        return rows

    def find_service(self, code):
        code = d.validate_code(code, "code")
        row = self.store.find("service_catalog", "code", code)
        if row is None:
            raise NotFoundError(f"service code {code} not found")
        return row

    # --- staff -------------------------------------------------------------
    def add_staff(self, name, role="cobbler", email="", phone="",
                  hourly_rate_cents=0, piece_rate_bps=0,
                  commission_bps=0, notes=""):
        name = d.require_text(name, "name", 120)
        role = d.require_choice(role, d.STAFF_ROLES, "role")
        email = d.validate_email(email)
        phone = d.validate_phone(phone)
        hourly_rate_cents = d.require_money(
            hourly_rate_cents, "hourly_rate_cents", allow_zero=True)
        piece_rate_bps = d.require_bps(piece_rate_bps,
                                       "piece_rate_bps")
        commission_bps = d.require_bps(commission_bps,
                                       "commission_bps")
        notes = d.optional_text(notes, "notes")
        with self.store.transaction():
            row_id = self.store.insert("staff", {
                "name": name, "role": role, "email": email,
                "phone": phone,
                "hourly_rate_cents": hourly_rate_cents,
                "piece_rate_bps": piece_rate_bps,
                "commission_bps": commission_bps, "notes": notes,
                "active": 1, "created_at": self._stamp()})
            return self.get_staff(row_id)

    def update_staff(self, staff_id, **changes):
        allowed = ("name", "role", "email", "phone",
                   "hourly_rate_cents", "piece_rate_bps",
                   "commission_bps", "notes", "active")
        self._check_changes(changes, allowed, "staff")
        with self.store.transaction():
            self.get_staff(staff_id)
            cleaned = {}
            if "name" in changes:
                cleaned["name"] = d.require_text(
                    changes["name"], "name", 120)
            if "role" in changes:
                cleaned["role"] = d.require_choice(
                    changes["role"], d.STAFF_ROLES, "role")
            if "email" in changes:
                cleaned["email"] = d.validate_email(changes["email"])
            if "phone" in changes:
                cleaned["phone"] = d.validate_phone(changes["phone"])
            if "hourly_rate_cents" in changes:
                cleaned["hourly_rate_cents"] = d.require_money(
                    changes["hourly_rate_cents"],
                    "hourly_rate_cents", allow_zero=True)
            if "piece_rate_bps" in changes:
                cleaned["piece_rate_bps"] = d.require_bps(
                    changes["piece_rate_bps"], "piece_rate_bps")
            if "commission_bps" in changes:
                cleaned["commission_bps"] = d.require_bps(
                    changes["commission_bps"], "commission_bps")
            if "notes" in changes:
                cleaned["notes"] = d.optional_text(
                    changes["notes"], "notes")
            if "active" in changes:
                cleaned["active"] = 1 if d.require_bool(
                    changes["active"], "active") else 0
            return self.store.update("staff", staff_id, cleaned)

    def deactivate_staff(self, staff_id):
        with self.store.transaction():
            staff = self.get_staff(staff_id)
            if not staff["active"]:
                raise ConflictError("staff member is already inactive",
                                    "STATE")
            open_assignments = [a for a in self.store.all(
                "assignments", "staff_id = ?", (staff_id,))
                if a["status"] in ("assigned", "in_progress")]
            if open_assignments:
                raise ConflictError(
                    "staff member has open bench assignments",
                    "STATE")
            return self.store.update("staff", staff_id, {"active": 0})

    def list_staff(self, include_inactive=False, role=None):
        rows = self.store.all("staff", order="name, id")
        if role is not None:
            d.require_choice(role, d.STAFF_ROLES, "role")
            rows = [r for r in rows if r["role"] == role]
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        return rows

    # --- shifts --------------------------------------------------------------
    def add_shift(self, staff_id, starts_at, ends_at, notes=""):
        with self.store.transaction():
            staff = self.get_staff(staff_id)
            if not staff["active"]:
                raise ConflictError("staff member is inactive",
                                    "STATE")
            start = d.parse_timestamp(starts_at, "starts_at",
                                      tz=self._tz())
            end = d.parse_timestamp(ends_at, "ends_at", tz=self._tz())
            if end <= start:
                raise ValidationError(
                    "shift must end after it starts", "RANGE")
            minutes = int((end - start).total_seconds()) // 60
            if minutes < 1:
                raise ValidationError(
                    "shift must be at least one minute", "RANGE")
            if minutes > 24 * 60:
                raise ValidationError(
                    "a shift cannot exceed 24 hours", "RANGE")
            for other in self.store.all(
                    "shifts", "staff_id = ?", (staff_id,)):
                if other.get("deleted_at"):
                    continue
                other_start = d.parse_timestamp(other["starts_at"])
                other_end = d.parse_timestamp(other["ends_at"])
                if start < other_end and other_start < end:
                    raise ConflictError(
                        f"shift overlaps shift {other['id']}",
                        "OVERLAP")
            row_id = self.store.insert("shifts", {
                "staff_id": staff_id,
                "starts_at": d.format_timestamp(start),
                "ends_at": d.format_timestamp(end),
                "minutes": minutes,
                "hourly_rate_cents": staff["hourly_rate_cents"],
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            return self.store.get("shifts", row_id)

    def list_shifts(self, staff_id=None, since=None, until=None):
        rows = [r for r in self.store.all(
            "shifts", order="starts_at, id")
            if not r.get("deleted_at")]
        if staff_id is not None:
            self.get_staff(staff_id)
            rows = [r for r in rows if r["staff_id"] == staff_id]
        if since is not None:
            since_day = d.parse_date(since, "since")
            rows = [r for r in rows
                    if r["starts_at"][:10] >= since_day.isoformat()]
        if until is not None:
            until_day = d.parse_date(until, "until")
            rows = [r for r in rows
                    if r["starts_at"][:10] <= until_day.isoformat()]
        return rows

    def delete_shift(self, shift_id):
        """Soft-delete: the row stays as an audit trail."""
        with self.store.transaction():
            shift = self._require("shifts", shift_id, "shift")
            if shift.get("deleted_at"):
                raise NotFoundError(
                    f"shift {shift_id} not found")
            self.store.update("shifts", shift_id,
                              {"deleted_at": self._stamp()})
            return {"deleted_shift": shift_id}

    # --- jobs (intake tickets) ----------------------------------------------
    def _clean_item_spec(self, spec):
        if not isinstance(spec, dict):
            raise ValidationError("each item must be an object", "TYPE")
        allowed = {"kind", "shoe_type", "brand", "size_label", "color",
                   "material", "condition", "condition_notes",
                   "photo_note", "declared_value_cents",
                   "acknowledged", "tag_code", "notes", "lines"}
        unknown = set(spec) - allowed
        if unknown:
            raise ValidationError(
                f"unknown item fields: {', '.join(sorted(unknown))}",
                "FIELD")
        kind = d.require_choice(spec.get("kind", "pair"),
                                d.ITEM_KINDS, "kind")
        shoe_type = d.require_choice(spec.get("shoe_type", "other"),
                                     d.SHOE_TYPES, "shoe_type")
        material = d.require_choice(spec.get("material", "other"),
                                    d.MATERIALS, "material")
        condition = d.require_choice(spec.get("condition", "good"),
                                     d.ITEM_CONDITIONS, "condition")
        acknowledged = spec.get("acknowledged", False)
        if not isinstance(acknowledged, bool):
            raise ValidationError("acknowledged must be true or false",
                                  "TYPE")
        needs_ack = condition in d.ACK_CONDITIONS \
            or material in d.ACK_MATERIALS
        if needs_ack and not acknowledged:
            raise ValidationError(
                "fragile/damaged or delicate-material items need the "
                "customer's recorded acknowledgment at intake",
                "ACK_REQUIRED")
        tag_code = spec.get("tag_code") or ""
        if tag_code:
            tag_code = d.validate_tag(tag_code, "tag_code")
        return {
            "kind": kind, "shoe_type": shoe_type,
            "brand": d.optional_text(spec.get("brand", ""), "brand",
                                     80),
            "size_label": d.validate_size(spec.get("size_label", "")),
            "color": d.optional_text(spec.get("color", ""), "color",
                                     60),
            "material": material, "condition": condition,
            "condition_notes": d.optional_text(
                spec.get("condition_notes", ""), "condition_notes"),
            "photo_note": d.optional_text(
                spec.get("photo_note", ""), "photo_note", 500),
            "declared_value_cents": d.require_money(
                spec.get("declared_value_cents", 0),
                "declared_value_cents", allow_zero=True),
            "acknowledged": 1 if acknowledged else 0,
            "tag_code": tag_code,
            "notes": d.optional_text(spec.get("notes", ""), "notes"),
            "lines": spec.get("lines") or [],
        }

    def _clean_line_spec(self, spec, item_kind):
        if not isinstance(spec, dict):
            raise ValidationError("each line must be an object", "TYPE")
        allowed = {"service_code", "service_id", "description",
                   "category", "quantity", "unit_cents", "notes"}
        unknown = set(spec) - allowed
        if unknown:
            raise ValidationError(
                f"unknown line fields: {', '.join(sorted(unknown))}",
                "FIELD")
        quantity = d.require_int(spec.get("quantity", 1), "quantity",
                                 1, d.MAX_QUANTITY)
        service = None
        if spec.get("service_code"):
            service = self.find_service(spec["service_code"])
        elif spec.get("service_id"):
            service = self.get_service(spec["service_id"])
        if service is not None:
            if not service["active"]:
                raise ConflictError(
                    f"service {service['code']} is inactive", "STATE")
            if item_kind not in d.UNIT_ITEM_KINDS[service["unit"]]:
                raise ValidationError(
                    f"service {service['code']} is priced per "
                    f"{service['unit']} and cannot be charged on a "
                    f"{item_kind} item", "UNIT")
            if "unit_cents" in spec and spec["unit_cents"] \
                    != service["price_cents"]:
                raise ValidationError(
                    f"service {service['code']} is priced from "
                    "the catalog; a coded line cannot override "
                    "its price (price one-off work without a "
                    "code, or change the catalog price)", "PRICE")
            unit_cents = service["price_cents"]
            description = spec.get("description") or service["name"]
            category = service["category"]
            code = service["code"]
            service_id = service["id"]
        else:
            if "unit_cents" not in spec:
                raise ValidationError(
                    "a line needs a service_code or an explicit "
                    "unit_cents price", "REQUIRED")
            unit_cents = spec["unit_cents"]
            description = d.require_text(
                spec.get("description", ""), "description", 200)
            category = d.require_choice(
                spec.get("category", "other"),
                d.SERVICE_CATEGORIES, "category")
            code = ""
            service_id = None
        unit_cents = d.require_money(unit_cents, "unit_cents",
                                     allow_zero=True)
        total = unit_cents * quantity
        if total > d.MAX_MONEY_CENTS:
            raise ValidationError("line total is unreasonably large",
                                  "RANGE")
        return {
            "service_id": service_id, "service_code": code,
            "category": category,
            "description": d.optional_text(description,
                                           "description", 200),
            "quantity": quantity, "unit_cents": unit_cents,
            "line_total_cents": total,
            "notes": d.optional_text(spec.get("notes", ""), "notes"),
        }

    def _recompute_job(self, job_id):
        """Recompute totals from lines; returns the fresh job row."""
        job = self.get_job(job_id)
        lines = self.store.all("job_lines", "job_id = ?", (job_id,))
        subtotal = sum(line["line_total_cents"] for line in lines)
        rush = d.percent_of(subtotal,
                            d.RUSH_SURCHARGE_BPS[job["rush_level"]])
        discount = job["discount_cents"] + d.percent_of(
            subtotal + rush, job["discount_bps"])
        if discount > subtotal + rush:
            raise ConflictError(
                "discount exceeds the job subtotal plus rush fee",
                "DISCOUNT")
        total = subtotal + rush - discount + job["storage_fee_cents"]
        # The total may never shrink below money already
        # collected (net of refunds) or already invoiced:
        # otherwise the customer silently overpays and a paid
        # invoice stands against less money than it states.
        net_collected = self.job_paid_cents(job_id) \
            - self.job_refunded_cents(job_id)
        invoiced = sum(
            i["total_cents"] for i in self.store.all(
                "invoices", "job_id = ?", (job_id,))
            if i["status"] != "void")
        floor = max(net_collected, invoiced)
        if total < floor:
            raise ConflictError(
                f"job total cannot drop to {total} cents: "
                f"{net_collected} cents are collected and "
                f"{invoiced} cents are invoiced; refund or void "
                "the invoice first", "TOTAL")
        deposit_due = (total * job["deposit_percent"] + 99) // 100 \
            if job["deposit_percent"] else 0
        return self.store.update("jobs", job_id, {
            "subtotal_cents": subtotal, "rush_cents": rush,
            "total_cents": total, "deposit_due_cents": deposit_due})

    def create_job(self, customer_id, items, rush_level="standard",
                   promised_on=None, intake_on=None, currency=None,
                   discount_cents=0, discount_bps=0,
                   deposit_percent=None, notes=""):
        if not isinstance(items, (list, tuple)) or not items:
            raise ValidationError(
                "a job needs at least one item", "REQUIRED")
        if len(items) > 100:
            raise ValidationError("a job holds at most 100 items",
                                  "RANGE")
        rush_level = d.require_choice(rush_level, d.RUSH_LEVELS,
                                      "rush_level")
        discount_cents = d.require_money(
            discount_cents, "discount_cents", allow_zero=True)
        discount_bps = d.require_bps(discount_bps, "discount_bps")
        if deposit_percent is None:
            deposit_percent = self._setting_int("deposit_percent")
        deposit_percent = d.require_int(
            deposit_percent, "deposit_percent", 0, 100)
        currency = d.validate_currency(
            currency or self.store.settings()["currency"])
        intake_day = d.parse_date(intake_on, "intake_on",
                                  allow_empty=True) or self.today()
        if intake_day > self.today():
            raise ValidationError("intake_on cannot be in the future",
                                  "RANGE")
        with self.store.transaction():
            customer = self.get_customer(customer_id)
            if not customer["active"]:
                raise ConflictError("customer is inactive", "STATE")
            cleaned_items = [self._clean_item_spec(spec)
                             for spec in items]
            cleaned_lines = []
            max_turnaround = 0
            for spec in cleaned_items:
                lines = [self._clean_line_spec(line, spec["kind"])
                         for line in spec["lines"]]
                if not lines:
                    raise ValidationError(
                        "every item needs at least one service line",
                        "REQUIRED")
                for line in lines:
                    if line["service_id"]:
                        service = self.get_service(line["service_id"])
                        max_turnaround = max(
                            max_turnaround, service["turnaround_days"])
                cleaned_lines.append(lines)
            if promised_on:
                promised_day = d.parse_date(promised_on, "promised_on")
                if promised_day < intake_day:
                    raise ValidationError(
                        "promised_on cannot precede intake_on", "RANGE")
            else:
                days = max(d.RUSH_TURNAROUND_DAYS[rush_level],
                           max_turnaround) \
                    if rush_level == "standard" else \
                    d.RUSH_TURNAROUND_DAYS[rush_level]
                promised_day = intake_day + timedelta(days=days)
            ticket = f"T-{self.store.next_counter('ticket'):06d}"
            if self.store.find("jobs", "ticket_number", ticket) \
                    or self.store.is_retired("ticket", ticket):
                raise ConflictError(
                    f"ticket {ticket} was already issued", "DUPLICATE")
            job_id = self.store.insert("jobs", {
                "ticket_number": ticket, "customer_id": customer_id,
                "status": "received", "rush_level": rush_level,
                "currency": currency,
                "discount_cents": discount_cents,
                "discount_bps": discount_bps,
                "deposit_percent": deposit_percent,
                "intake_on": intake_day.isoformat(),
                "promised_on": promised_day.isoformat(),
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            seen_tags = set()
            for spec, lines in zip(cleaned_items, cleaned_lines):
                tag = spec.pop("tag_code")
                spec.pop("lines")
                if not tag:
                    tag = f"SD-{self.store.next_counter('tag'):06d}"
                if tag in seen_tags \
                        or self.store.find("job_items", "tag_code", tag) \
                        or self.store.is_retired("tag", tag):
                    raise ConflictError(
                        f"tag {tag} was already issued; tags are "
                        "never reused", "DUPLICATE")
                seen_tags.add(tag)
                item_id = self.store.insert("job_items", {
                    "job_id": job_id, "tag_code": tag,
                    "status": "received",
                    "created_at": self._stamp(), **spec})
                for line in lines:
                    self.store.insert("job_lines", {
                        "job_id": job_id, "item_id": item_id,
                        "created_at": self._stamp(), **line})
            job = self._recompute_job(job_id)
            return self.job_detail(job["id"])

    def job_items(self, job_id):
        self.get_job(job_id)
        return self.store.all("job_items", "job_id = ?", (job_id,))

    def job_lines(self, job_id):
        self.get_job(job_id)
        return self.store.all("job_lines", "job_id = ?", (job_id,))

    def job_paid_cents(self, job_id):
        return sum(p["amount_cents"] for p in self.store.all(
            "payments", "job_id = ?", (job_id,)))

    def job_refunded_cents(self, job_id):
        return sum(r["amount_cents"] for r in self.store.all(
            "refunds", "job_id = ?", (job_id,)))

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
        return job["status"] in ("received", "assessed",
                                 "in_progress", "quality_check") \
            and bool(job["promised_on"]) \
            and job["promised_on"] < on_day.isoformat()

    def list_jobs(self, status=None, customer_id=None, overdue=False,
                  ready=False, search=""):
        rows = self.store.all("jobs", order="id DESC")
        if status is not None:
            d.require_choice(status, d.JOB_STATUSES, "status")
            rows = [r for r in rows if r["status"] == status]
        if customer_id is not None:
            self.get_customer(customer_id)
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        if overdue:
            rows = [r for r in rows
                    if self._job_overdue(r, self.today())]
        if ready:
            rows = [r for r in rows
                    if r["status"] in ("ready", "unclaimed")]
        if search:
            needle = str(search).upper()
            tag_jobs = {i["job_id"] for i in
                        self.store.all("job_items")
                        if needle in i["tag_code"]}
            rows = [r for r in rows
                    if needle in r["ticket_number"]
                    or r["id"] in tag_jobs]
        return [dict(r, balance_cents=self.job_balance_cents(r),
                     overdue=self._job_overdue(r, self.today()))
                for r in rows]

    def find_by_tag(self, tag_code):
        tag = d.validate_tag(tag_code, "tag_code")
        item = self.store.find("job_items", "tag_code", tag)
        if item is None:
            raise NotFoundError(f"tag {tag} not found")
        return {"item": item, "job": self.job_detail(item["job_id"])}

    def find_by_ticket(self, ticket_number):
        ticket = d.require_text(ticket_number, "ticket_number", 40) \
            .upper()
        job = self.store.find("jobs", "ticket_number", ticket)
        if job is None:
            raise NotFoundError(f"ticket {ticket} not found")
        return self.job_detail(job["id"])

    def add_job_line(self, job_id, item_id, line):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in d.LINE_EDITABLE_STATUSES:
                raise ConflictError(
                    "service lines can only be added before bench "
                    f"work starts (job is {job['status']})", "STATE")
            item = self._require("job_items", item_id, "item")
            if item["job_id"] != job_id:
                raise ValidationError(
                    "item does not belong to this job", "REFERENCE")
            cleaned = self._clean_line_spec(line, item["kind"])
            line_id = self.store.insert("job_lines", {
                "job_id": job_id, "item_id": item_id,
                "created_at": self._stamp(), **cleaned})
            self._recompute_job(job_id)
            return self.store.get("job_lines", line_id)

    def remove_job_line(self, job_id, line_id):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in d.LINE_EDITABLE_STATUSES:
                raise ConflictError(
                    "service lines can only be removed before bench "
                    "work starts", "STATE")
            line = self._require("job_lines", line_id, "line")
            if line["job_id"] != job_id:
                raise ValidationError(
                    "line does not belong to this job", "REFERENCE")
            siblings = [l for l in self.job_lines(job_id)
                        if l["item_id"] == line["item_id"]]
            if len(siblings) <= 1:
                raise ConflictError(
                    "an item must keep at least one service line; "
                    "cancel the job instead", "STATE")
            self.store.delete("job_lines", line_id)
            self._recompute_job(job_id)
            return self.job_detail(job_id)

    def set_job_discount(self, job_id, discount_cents=None,
                         discount_bps=None):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] in d.TERMINAL_JOB_STATUSES:
                raise ConflictError("job is finished", "STATE")
            changes = {}
            if discount_cents is not None:
                changes["discount_cents"] = d.require_money(
                    discount_cents, "discount_cents", allow_zero=True)
            if discount_bps is not None:
                changes["discount_bps"] = d.require_bps(
                    discount_bps, "discount_bps")
            if not changes:
                raise ValidationError("no discount given", "REQUIRED")
            self.store.update("jobs", job_id, changes)
            self._recompute_job(job_id)
            fresh = self.get_job(job_id)
            if self.job_balance_cents(fresh) < 0:
                raise ConflictError(
                    "discount would make the customer overpaid; "
                    "refund first", "DISCOUNT")
            return self.job_detail(job_id)

    def set_job_rush(self, job_id, rush_level):
        rush_level = d.require_choice(rush_level, d.RUSH_LEVELS,
                                      "rush_level")
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in d.LINE_EDITABLE_STATUSES:
                raise ConflictError(
                    "rush level is locked once bench work starts",
                    "STATE")
            self.store.update("jobs", job_id,
                              {"rush_level": rush_level})
            self._recompute_job(job_id)
            return self.job_detail(job_id)

    def set_job_promised(self, job_id, promised_on):
        promised = d.parse_date(promised_on, "promised_on")
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] in d.TERMINAL_JOB_STATUSES:
                raise ConflictError("job is finished", "STATE")
            if job["ready_on"] or job["status"] in (
                    "ready", "unclaimed"):
                raise ConflictError(
                    "promised date is locked once the job is "
                    "ready; on-time history cannot be rewritten",
                    "STATE")
            if promised.isoformat() < job["intake_on"]:
                raise ValidationError(
                    "promised_on cannot precede intake_on", "RANGE")
            return self.store.update(
                "jobs", job_id,
                {"promised_on": promised.isoformat()})

    def update_job_notes(self, job_id, notes):
        with self.store.transaction():
            self.get_job(job_id)
            return self.store.update(
                "jobs", job_id,
                {"notes": d.optional_text(notes, "notes")})

    # --- pipeline -------------------------------------------------------------
    def advance_job(self, job_id, to_status=None):
        with self.store.transaction():
            job = self.get_job(job_id)
            allowed = d.JOB_TRANSITIONS[job["status"]]
            if to_status is None:
                blocked = {"cancelled", "disposed", "unclaimed"}
                if job["status"] == "quality_check":
                    blocked.add("in_progress")
                forward = [s for s in allowed
                           if s not in blocked]
                if len(forward) != 1:
                    raise ConflictError(
                        f"job is {job['status']}; say where it goes "
                        f"next ({', '.join(allowed) or 'terminal'})",
                        "STATE")
                to_status = forward[0]
            d.require_choice(to_status, d.JOB_STATUSES, "to_status")
            if to_status not in allowed:
                raise ConflictError(
                    f"job cannot go from {job['status']} to "
                    f"{to_status}", "STATE")
            if to_status == "cancelled":
                return self._cancel_job(job)
            if to_status == "ready":
                raise ConflictError(
                    "ready is reached through a QC pass "
                    "(record_qc), not a bare advance", "STATE")
            if to_status == "in_progress" \
                    and job["status"] == "quality_check":
                raise ConflictError(
                    "rework is recorded through record_qc(fail)",
                    "STATE")
            if to_status == "picked_up":
                return self.pickup_job(job_id)
            if to_status == "unclaimed":
                return self.mark_unclaimed(job_id)
            if to_status == "disposed":
                return self.dispose_unclaimed(job_id)
            changes = {"status": to_status}
            if to_status == "assessed":
                changes["assessed_on"] = self.today().isoformat()
            job = self.store.update("jobs", job_id, changes)
            if to_status == "in_progress":
                for item in self.job_items(job_id):
                    if item["status"] == "received":
                        self.store.update(
                            "job_items", item["id"],
                            {"status": "in_progress"})
            return self.job_detail(job_id)

    def record_qc(self, job_id, result, staff_id=None, notes=""):
        result = d.require_choice(result, d.QC_RESULTS, "result")
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] != "quality_check":
                raise ConflictError(
                    "QC can only be recorded in quality_check "
                    f"(job is {job['status']})", "STATE")
            if staff_id is not None:
                staff = self.get_staff(staff_id)
                if not staff["active"]:
                    raise ConflictError("staff member is inactive",
                                        "STATE")
            record_id = self.store.insert("qc_records", {
                "job_id": job_id, "staff_id": staff_id,
                "result": result,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            if result == "pass":
                self.store.update("jobs", job_id, {
                    "status": "ready", "qc_passed": 1,
                    "ready_on": self.today().isoformat()})
                for item in self.job_items(job_id):
                    if item["status"] in ("received", "in_progress"):
                        self.store.update(
                            "job_items", item["id"],
                            {"status": "ready"})
            else:
                self.store.update("jobs", job_id, {
                    "status": "in_progress", "qc_passed": 0,
                    "rework_count": job["rework_count"] + 1})
                for item in self.job_items(job_id):
                    if item["status"] == "ready":
                        self.store.update(
                            "job_items", item["id"],
                            {"status": "in_progress"})
            detail = self.job_detail(job_id)
            detail["qc_record"] = self.store.get("qc_records",
                                                 record_id)
            return detail

    def list_qc_records(self, job_id=None):
        rows = self.store.all("qc_records", order="id DESC")
        if job_id is not None:
            self.get_job(job_id)
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    def _cancel_job(self, job):
        if job["status"] not in ("received", "assessed"):
            raise ConflictError(
                "a job can only be cancelled before bench work "
                "starts", "STATE")
        paid = self.job_paid_cents(job["id"])
        refunded = self.job_refunded_cents(job["id"])
        if paid - refunded > 0:
            raise ConflictError(
                "refund the customer's money before cancelling "
                f"(net paid {paid - refunded} cents)", "STATE")
        for assignment in self.store.all(
                "assignments", "job_id = ?", (job["id"],)):
            if assignment["status"] in ("assigned", "in_progress"):
                self.store.update("assignments", assignment["id"],
                                  {"status": "cancelled"})
        # Materials consumed before cancellation go back on the
        # shelf, as logged moves, so stock stays truthful.
        consumed = {}
        for move in self.store.all(
                "stock_moves", "job_id = ?", (job["id"],)):
            if move["reason"] == "consume":
                consumed[move["item_id"]] = consumed.get(
                    move["item_id"], 0) - move["delta"]
            elif move["reason"] == "job_return":
                consumed[move["item_id"]] = consumed.get(
                    move["item_id"], 0) - move["delta"]
        for item_id, quantity in consumed.items():
            if quantity > 0:
                self._move_stock(
                    self.get_item(item_id), quantity, "job_return",
                    job_id=job["id"],
                    notes="materials returned on cancellation")
        self.store.update("jobs", job["id"], {
            "status": "cancelled",
            "cancelled_on": self.today().isoformat()})
        for item in self.job_items(job["id"]):
            if item["status"] not in ("lost", "damaged"):
                self.store.update("job_items", item["id"],
                                  {"status": "returned"})
        return self.job_detail(job["id"])

    def cancel_job(self, job_id):
        with self.store.transaction():
            return self._cancel_job(self.get_job(job_id))

    def pickup_job(self, job_id, item_ids=None, allow_account=False):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in ("ready", "unclaimed"):
                raise ConflictError(
                    "only a ready job can be picked up "
                    f"(job is {job['status']})", "STATE")
            items = self.job_items(job_id)
            ready_items = [i for i in items
                           if i["status"] == "ready"]
            if item_ids is None:
                chosen = ready_items
            else:
                if not isinstance(item_ids, (list, tuple)) \
                        or not item_ids:
                    raise ValidationError(
                        "item_ids must be a non-empty list", "TYPE")
                if len(set(item_ids)) != len(item_ids):
                    raise ValidationError(
                        "item_ids contains duplicates", "DUPLICATE")
                by_id = {i["id"]: i for i in items}
                chosen = []
                for item_id in item_ids:
                    item = by_id.get(item_id)
                    if item is None:
                        raise ValidationError(
                            f"item {item_id} does not belong to "
                            "this job", "REFERENCE")
                    if item["status"] != "ready":
                        raise ConflictError(
                            f"item {item['tag_code']} is "
                            f"{item['status']}, not ready", "STATE")
                    chosen.append(item)
            # Lost/damaged items are unresolved liabilities: the
            # job only closes once each has a resolved (paid or
            # rejected) claim. Ready items may still be handed
            # over in the meantime; the job stays open.
            unresolved = []
            for item in items:
                if item["status"] in ("lost", "damaged"):
                    resolved = any(
                        c["item_id"] == item["id"]
                        and c["status"] in ("paid", "rejected")
                        for c in self.store.all(
                            "claims", "job_id = ?", (job_id,)))
                    if not resolved:
                        unresolved.append(item)
            if not chosen and unresolved:
                raise ConflictError(
                    "item(s) "
                    + ", ".join(i["tag_code"] for i in unresolved)
                    + " are lost/damaged with no resolved claim; "
                    "the job cannot close yet", "STATE")
            remaining = [i for i in ready_items
                         if i["id"] not in {c["id"] for c in chosen}]
            balance = self.job_balance_cents(job)
            if balance > 0 and not remaining:
                if allow_account:
                    self._charge_account(job, balance)
                else:
                    raise ConflictError(
                        f"balance of {balance} cents is still due; "
                        "collect payment or put it on account",
                        "BALANCE")
            elif balance > 0 and remaining:
                raise ConflictError(
                    "partial pickup with an unpaid balance is not "
                    "allowed; collect payment first", "BALANCE")
            for item in chosen:
                self.store.update("job_items", item["id"],
                                  {"status": "picked_up"})
            if not remaining and not unresolved:
                self.store.update("jobs", job_id, {
                    "status": "picked_up",
                    "picked_up_on": self.today().isoformat()})
            return self.job_detail(job_id)

    def _charge_account(self, job, amount_cents, staff_id=None,
                        idempotency_key=None):
        """Move a job balance onto the customer's account."""
        if job["currency"] != self.store.settings()["currency"]:
            raise ConflictError(
                "on-account charging is only available in the shop "
                "currency", "CURRENCY")
        customer = self.get_customer(job["customer_id"])
        new_balance = customer["account_balance_cents"] + amount_cents
        if new_balance > customer["credit_limit_cents"]:
            raise ConflictError(
                "account charge would exceed the customer's credit "
                f"limit ({customer['credit_limit_cents']} cents)",
                "CREDIT")
        self.store.update("customers", customer["id"],
                          {"account_balance_cents": new_balance})
        self.store.insert("payments", {
            "customer_id": customer["id"], "job_id": job["id"],
            "kind": "payment", "method": "account",
            "amount_cents": amount_cents,
            "currency": job["currency"], "staff_id": staff_id,
            "paid_on": self.today().isoformat(),
            "commission_bps": self._commission_snapshot(staff_id),
            "idempotency_key": idempotency_key,
            "notes": "charged to account at pickup",
            "created_at": self._stamp()})

    def mark_item_lost(self, item_id, notes=""):
        return self._mark_item(item_id, "lost", notes)

    def mark_item_damaged(self, item_id, notes=""):
        return self._mark_item(item_id, "damaged", notes)

    def _mark_item(self, item_id, status, notes):
        with self.store.transaction():
            item = self._require("job_items", item_id, "item")
            if item["status"] in ("picked_up", "disposed",
                                  "returned", "lost", "damaged"):
                raise ConflictError(
                    f"item is already {item['status']}", "STATE")
            return self.store.update("job_items", item_id, {
                "status": status,
                "condition_notes": (item["condition_notes"]
                                    + (" " if item["condition_notes"]
                                       and notes else "")
                                    + d.optional_text(notes,
                                                      "notes"))
                .strip()})

    # --- unclaimed / storage --------------------------------------------------
    def _storage_days_due(self, job, as_of):
        if not job["ready_on"]:
            return 0
        ready = d.parse_date(job["ready_on"])
        free = self._setting_int("storage_free_days")
        chargeable_from = ready + timedelta(days=free)
        if as_of <= chargeable_from:
            return 0
        through = job["storage_assessed_through"]
        start = max(chargeable_from,
                    d.parse_date(through) if through
                    else chargeable_from)
        return max(0, (as_of - start).days)

    def accrue_storage_fees(self, as_of=None):
        as_of_day = d.parse_date(as_of, "as_of", allow_empty=True) \
            or self.today()
        if as_of_day > self.today():
            raise ValidationError(
                "storage fees cannot accrue into the future", "RANGE")
        per_day = self._setting_int("storage_fee_cents_per_day")
        if per_day <= 0:
            # A zero rate charges nothing. It also does not
            # stamp days here: update_settings stamps ready
            # jobs through the change date when a fee is set,
            # so zero-rate days are never charged later at the
            # new rate.
            return {"as_of": as_of_day.isoformat(), "accrued": [],
                    "total_fee_cents": 0}
        results = []
        with self.store.transaction():
            for job in self.store.all("jobs"):
                if job["status"] not in ("ready", "unclaimed"):
                    continue
                days = self._storage_days_due(job, as_of_day)
                if days <= 0:
                    continue
                fee = days * per_day
                self.store.update("jobs", job["id"], {
                    "storage_fee_cents":
                        job["storage_fee_cents"] + fee,
                    "storage_assessed_through":
                        as_of_day.isoformat()})
                self._recompute_job(job["id"])
                results.append({"job_id": job["id"],
                                "ticket_number":
                                    job["ticket_number"],
                                "days": days, "fee_cents": fee})
        return {"as_of": as_of_day.isoformat(), "accrued": results,
                "total_fee_cents": sum(r["fee_cents"]
                                       for r in results)}

    def unclaimed_jobs(self, as_of=None):
        as_of_day = d.parse_date(as_of, "as_of", allow_empty=True) \
            or self.today()
        free = self._setting_int("storage_free_days")
        rows = []
        for job in self.store.all("jobs"):
            if job["status"] not in ("ready", "unclaimed") \
                    or not job["ready_on"]:
                continue
            ready = d.parse_date(job["ready_on"])
            days_ready = (as_of_day - ready).days
            if days_ready <= free and job["status"] == "ready":
                continue
            rows.append(dict(
                job, days_ready=days_ready,
                balance_cents=self.job_balance_cents(job),
                warnings=len(self.store.all(
                    "warnings", "job_id = ?", (job["id"],)))))
        return rows

    def mark_unclaimed(self, job_id):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] != "ready":
                raise ConflictError(
                    "only a ready job can become unclaimed", "STATE")
            ready = d.parse_date(job["ready_on"])
            free = self._setting_int("storage_free_days")
            if (self.today() - ready).days <= free:
                raise ConflictError(
                    "job is still inside the free storage window",
                    "STATE")
            self.store.update("jobs", job_id, {"status": "unclaimed"})
            return self.job_detail(job_id)

    def record_warning(self, job_id, method="phone", notes="",
                       warned_on=None):
        method = d.require_choice(method, d.WARNING_METHODS, "method")
        warned_day = d.parse_date(warned_on, "warned_on",
                                  allow_empty=True) or self.today()
        if warned_day > self.today():
            raise ValidationError("warned_on cannot be in the future",
                                  "RANGE")
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in ("ready", "unclaimed"):
                raise ConflictError(
                    "warnings apply to ready/unclaimed jobs only",
                    "STATE")
            if job["ready_on"] and warned_day.isoformat() \
                    < job["ready_on"]:
                raise ValidationError(
                    "a warning cannot predate the ready date",
                    "RANGE")
            row_id = self.store.insert("warnings", {
                "job_id": job_id, "method": method,
                "notes": d.optional_text(notes, "notes"),
                "warned_on": warned_day.isoformat(),
                "created_at": self._stamp()})
            return self.store.get("warnings", row_id)

    def list_warnings(self, job_id=None):
        rows = self.store.all("warnings", order="id DESC")
        if job_id is not None:
            self.get_job(job_id)
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    def dispose_unclaimed(self, job_id):
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] != "unclaimed":
                raise ConflictError(
                    "only an unclaimed job can be disposed; mark "
                    "it unclaimed first (ready -> unclaimed -> "
                    "disposed)", "STATE")
            ready = d.parse_date(job["ready_on"])
            days = (self.today() - ready).days
            after = self._setting_int("disposal_after_days")
            if days < after:
                raise ConflictError(
                    f"disposal is allowed after {after} days ready "
                    f"(currently {days})", "STATE")
            warnings = self.store.all("warnings", "job_id = ?",
                                      (job_id,))
            minimum = self._setting_int("disposal_min_warnings")
            # A warning counts from the later of the day it
            # was given and the day it was recorded here, so
            # backdating two warnings in one sitting cannot
            # fabricate a spaced-out paper trail.
            warning_days = sorted({
                max(w["warned_on"],
                    d.parse_timestamp(w["created_at"])
                    .astimezone(self._tz()).date().isoformat()
                    if w["created_at"] else w["warned_on"])
                for w in warnings})
            if len(warning_days) < minimum:
                raise ConflictError(
                    f"disposal needs warnings on at least "
                    f"{minimum} distinct day(s), found "
                    f"{len(warning_days)}", "STATE")
            if minimum >= 1 and warning_days:
                # The paper trail must show real attempts over
                # time, not warnings created minutes before
                # disposal: the latest warning must be at least
                # 7 days old, and multiple warnings must span
                # at least 7 days.
                latest = d.parse_date(warning_days[-1])
                if (self.today() - latest).days < 7:
                    raise ConflictError(
                        "the latest warning must be at least 7 "
                        "days before disposal", "STATE")
                if minimum >= 2:
                    span = (latest
                            - d.parse_date(warning_days[0])).days
                    if span < 7:
                        raise ConflictError(
                            "warnings must span at least 7 days "
                            "before disposal", "STATE")
            self.accrue_storage_fees()
            self.store.update("jobs", job_id, {
                "status": "disposed",
                "disposed_on": self.today().isoformat()})
            for item in self.job_items(job_id):
                if item["status"] == "ready":
                    self.store.update("job_items", item["id"],
                                      {"status": "disposed"})
            return self.job_detail(job_id)

    # --- bench assignments ----------------------------------------------------
    def assign_staff(self, job_id, staff_id, stage="other", notes=""):
        stage = d.require_choice(stage, d.ASSIGNMENT_STAGES, "stage")
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in ("received",) \
                    + d.BENCH_JOB_STATUSES:
                raise ConflictError(
                    "bench assignments need a live job before "
                    f"ready (job is {job['status']})", "STATE")
            staff = self.get_staff(staff_id)
            if not staff["active"]:
                raise ConflictError("staff member is inactive",
                                    "STATE")
            for other in self.store.all(
                    "assignments", "job_id = ?", (job_id,)):
                if other["staff_id"] == staff_id \
                        and other["stage"] == stage \
                        and other["status"] in ("assigned",
                                                "in_progress"):
                    raise ConflictError(
                        "this staff member already has an open "
                        f"{stage} assignment on the job", "DUPLICATE")
            row_id = self.store.insert("assignments", {
                "job_id": job_id, "staff_id": staff_id,
                "stage": stage, "status": "assigned",
                "hourly_rate_cents": staff["hourly_rate_cents"],
                "piece_rate_bps": staff["piece_rate_bps"],
                "piece_base_cents": job["subtotal_cents"],
                "currency": job["currency"],
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            return self.get_assignment(row_id)

    def start_assignment(self, assignment_id, at=None):
        with self.store.transaction():
            assignment = self.get_assignment(assignment_id)
            if assignment["status"] != "assigned":
                raise ConflictError(
                    f"assignment is {assignment['status']}", "STATE")
            job = self.get_job(assignment["job_id"])
            if job["status"] not in d.BENCH_JOB_STATUSES \
                    and job["status"] != "received":
                raise ConflictError(
                    f"bench work cannot start while the job is "
                    f"{job['status']}", "STATE")
            moment = d.parse_timestamp(at, "at", tz=self._tz()) \
                if at else self.now()
            if moment > self.now():
                raise ValidationError(
                    "assignment cannot start in the future",
                    "RANGE")
            if job["intake_on"] and moment.astimezone(
                    self._tz()).date().isoformat() \
                    < job["intake_on"]:
                raise ValidationError(
                    "assignment cannot start before the job "
                    "was taken in", "RANGE")
            return self.store.update("assignments", assignment_id, {
                "status": "in_progress",
                "started_at": d.format_timestamp(moment)})

    def finish_assignment(self, assignment_id, at=None, minutes=None):
        with self.store.transaction():
            assignment = self.get_assignment(assignment_id)
            if assignment["status"] != "in_progress":
                raise ConflictError(
                    "only a started assignment can be finished "
                    f"(assignment is {assignment['status']}); "
                    "start it first so minutes are real", "STATE")
            job = self.get_job(assignment["job_id"])
            if job["status"] in d.TERMINAL_JOB_STATUSES:
                raise ConflictError(
                    f"job is {job['status']}; bench work cannot "
                    "be finished on a closed job", "STATE")
            moment = d.parse_timestamp(at, "at", tz=self._tz()) \
                if at else self.now()
            if moment > self.now():
                raise ValidationError(
                    "assignment cannot finish in the future",
                    "RANGE")
            started = d.parse_timestamp(assignment["started_at"])
            if moment < started:
                raise ValidationError(
                    "finish time precedes the start time", "RANGE")
            elapsed = int((moment - started).total_seconds()) // 60
            if elapsed > 24 * 60:
                raise ValidationError(
                    "an assignment cannot exceed 24 hours",
                    "RANGE")
            if minutes is not None:
                minutes = d.require_int(minutes, "minutes", 0,
                                        24 * 60)
                if minutes != elapsed:
                    raise ValidationError(
                        f"minutes ({minutes}) do not match the "
                        f"start/finish times ({elapsed} minutes)",
                        "RANGE")
            else:
                minutes = elapsed
            return self.store.update("assignments", assignment_id, {
                "status": "done",
                "finished_at": d.format_timestamp(moment),
                "minutes": minutes,
                "piece_base_cents": job["subtotal_cents"]})

    def cancel_assignment(self, assignment_id):
        with self.store.transaction():
            assignment = self.get_assignment(assignment_id)
            if assignment["status"] in ("done", "cancelled"):
                raise ConflictError(
                    f"assignment is {assignment['status']}", "STATE")
            return self.store.update(
                "assignments", assignment_id,
                {"status": "cancelled"})

    def list_assignments(self, job_id=None, staff_id=None,
                         status=None):
        rows = self.store.all("assignments", order="id DESC")
        if job_id is not None:
            self.get_job(job_id)
            rows = [r for r in rows if r["job_id"] == job_id]
        if staff_id is not None:
            self.get_staff(staff_id)
            rows = [r for r in rows if r["staff_id"] == staff_id]
        if status is not None:
            d.require_choice(status, d.ASSIGNMENT_STATUSES, "status")
            rows = [r for r in rows if r["status"] == status]
        return rows

    # --- inventory --------------------------------------------------------------
    def add_inventory_item(self, sku, name, category="other",
                           unit="piece", quantity=0, reorder_level=0,
                           cost_cents=0, retail_price_cents=0,
                           supplier="", notes=""):
        sku = d.validate_code(sku, "sku")
        name = d.require_text(name, "name", 160)
        category = d.require_choice(category,
                                    d.INVENTORY_CATEGORIES,
                                    "category")
        unit = d.require_choice(unit, d.INVENTORY_UNITS, "unit")
        quantity = d.require_int(quantity, "quantity", 0,
                                 d.MAX_QUANTITY)
        reorder_level = d.require_int(reorder_level, "reorder_level",
                                      0, d.MAX_QUANTITY)
        cost_cents = d.require_money(cost_cents, "cost_cents",
                                     allow_zero=True)
        retail_price_cents = d.require_money(
            retail_price_cents, "retail_price_cents", allow_zero=True)
        with self.store.transaction():
            if self.store.find("inventory_items", "sku", sku):
                raise ConflictError(f"SKU {sku} already exists",
                                    "DUPLICATE")
            row_id = self.store.insert("inventory_items", {
                "sku": sku, "name": name, "category": category,
                "unit": unit, "quantity": quantity,
                "reorder_level": reorder_level,
                "cost_cents": cost_cents,
                "retail_price_cents": retail_price_cents,
                "supplier": d.optional_text(supplier, "supplier", 120),
                "notes": d.optional_text(notes, "notes"),
                "active": 1, "created_at": self._stamp()})
            if quantity:
                self.store.insert("stock_moves", {
                    "item_id": row_id, "delta": quantity,
                    "balance_after": quantity, "reason": "receive",
                    "notes": "opening stock",
                    "created_at": self._stamp()})
            return self.get_item(row_id)

    def update_inventory_item(self, item_id, **changes):
        allowed = ("name", "category", "unit", "reorder_level",
                   "cost_cents", "retail_price_cents", "supplier",
                   "notes", "active")
        self._check_changes(changes, allowed, "item")
        with self.store.transaction():
            self.get_item(item_id)
            cleaned = {}
            if "name" in changes:
                cleaned["name"] = d.require_text(
                    changes["name"], "name", 160)
            if "category" in changes:
                cleaned["category"] = d.require_choice(
                    changes["category"], d.INVENTORY_CATEGORIES,
                    "category")
            if "unit" in changes:
                cleaned["unit"] = d.require_choice(
                    changes["unit"], d.INVENTORY_UNITS, "unit")
            if "reorder_level" in changes:
                cleaned["reorder_level"] = d.require_int(
                    changes["reorder_level"], "reorder_level", 0,
                    d.MAX_QUANTITY)
            if "cost_cents" in changes:
                cleaned["cost_cents"] = d.require_money(
                    changes["cost_cents"], "cost_cents",
                    allow_zero=True)
            if "retail_price_cents" in changes:
                cleaned["retail_price_cents"] = d.require_money(
                    changes["retail_price_cents"],
                    "retail_price_cents", allow_zero=True)
            if "supplier" in changes:
                cleaned["supplier"] = d.optional_text(
                    changes["supplier"], "supplier", 120)
            if "notes" in changes:
                cleaned["notes"] = d.optional_text(
                    changes["notes"], "notes")
            if "active" in changes:
                cleaned["active"] = 1 if d.require_bool(
                    changes["active"], "active") else 0
            return self.store.update("inventory_items", item_id,
                                     cleaned)

    def _move_stock(self, item, delta, reason, job_id=None,
                    retail_sale_id=None, notes=""):
        new_quantity = item["quantity"] + delta
        if new_quantity < 0:
            raise ConflictError(
                f"not enough stock of {item['sku']}: have "
                f"{item['quantity']}, need {-delta}", "STOCK")
        if new_quantity > d.MAX_QUANTITY:
            raise ValidationError("stock quantity is unreasonably "
                                  "large", "RANGE")
        self.store.update("inventory_items", item["id"],
                          {"quantity": new_quantity})
        move_id = self.store.insert("stock_moves", {
            "item_id": item["id"], "delta": delta,
            "balance_after": new_quantity, "reason": reason,
            "job_id": job_id, "retail_sale_id": retail_sale_id,
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp()})
        return self.store.get("stock_moves", move_id)

    def adjust_stock(self, item_id, delta, reason="adjust", notes=""):
        delta = d.require_int(delta, "delta",
                              -d.MAX_QUANTITY, d.MAX_QUANTITY)
        if delta == 0:
            raise ValidationError("delta cannot be zero", "RANGE")
        reason = d.require_choice(reason, d.STOCK_REASONS, "reason")
        if reason in ("retail_sale", "retail_return", "consume",
                      "job_return"):
            raise ValidationError(
                f"{reason} moves are recorded by the operation "
                "itself, not by hand", "REASON")
        with self.store.transaction():
            item = self.get_item(item_id)
            if not item["active"] and delta < 0:
                raise ConflictError("item is inactive", "STATE")
            move = self._move_stock(item, delta, reason, notes=notes)
            return {"item": self.get_item(item_id), "move": move}

    def receive_stock(self, item_id, quantity, notes=""):
        quantity = d.require_int(quantity, "quantity", 1,
                                 d.MAX_QUANTITY)
        return self.adjust_stock(item_id, quantity, "receive", notes)

    def consume_material(self, job_id, item_id, quantity, notes=""):
        quantity = d.require_int(quantity, "quantity", 1,
                                 d.MAX_QUANTITY)
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] not in d.BENCH_JOB_STATUSES:
                raise ConflictError(
                    "materials are consumed during bench work "
                    f"(job is {job['status']})", "STATE")
            item = self.get_item(item_id)
            if not item["active"]:
                raise ConflictError("item is inactive", "STATE")
            move = self._move_stock(item, -quantity, "consume",
                                    job_id=job_id, notes=notes)
            return {"item": self.get_item(item_id), "move": move}

    def list_inventory(self, low_stock_only=False, category=None,
                       include_inactive=False):
        rows = self.store.all("inventory_items", order="sku, id")
        if category is not None:
            d.require_choice(category, d.INVENTORY_CATEGORIES,
                             "category")
            rows = [r for r in rows if r["category"] == category]
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        rows = [dict(r, low_stock=bool(
            r["reorder_level"] and
            r["quantity"] <= r["reorder_level"])) for r in rows]
        if low_stock_only:
            rows = [r for r in rows if r["low_stock"]]
        return rows

    def low_stock_items(self):
        return self.list_inventory(low_stock_only=True)

    def list_stock_moves(self, item_id=None, job_id=None):
        rows = self.store.all("stock_moves", order="id DESC")
        if item_id is not None:
            self.get_item(item_id)
            rows = [r for r in rows if r["item_id"] == item_id]
        if job_id is not None:
            self.get_job(job_id)
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    # --- payments / refunds -------------------------------------------------------
    def _commission_snapshot(self, staff_id):
        """Commission rate in force now, frozen on the money row
        so a later raise never rewrites past payroll."""
        if staff_id is None:
            return 0
        staff = self.store.get("staff", staff_id)
        return staff["commission_bps"] if staff else 0

    def _check_staff_active(self, staff_id):
        if staff_id is not None:
            staff = self.get_staff(staff_id)
            if not staff["active"]:
                raise ConflictError("staff member is inactive",
                                    "STATE")
            return staff
        return None

    def _payment_by_key(self, key):
        if not key:
            return None
        return self.store.find("payments", "idempotency_key", key)

    def add_payment(self, amount_cents, job_id=None, customer_id=None,
                    kind="payment", method="cash", paid_on=None,
                    staff_id=None, idempotency_key=None, notes="",
                    gift_card_code=None):
        amount_cents = d.require_money(amount_cents, "amount_cents")
        kind = d.require_choice(kind, d.PAYMENT_KINDS, "kind")
        if kind in ("retail", "gift_card_sale"):
            raise ValidationError(
                f"{kind} money enters through its own flow "
                "(retail sale / gift-card issue), not as a job "
                "payment", "KIND")
        method = d.require_choice(method, d.PAYMENT_METHODS, "method")
        paid_day = d.parse_date(paid_on, "paid_on", allow_empty=True) \
            or self.today()
        if paid_day > self.today():
            raise ValidationError("paid_on cannot be in the future",
                                  "RANGE")
        key = d.optional_text(idempotency_key, "idempotency_key", 120) \
            or None
        with self.store.transaction():
            existing = self._payment_by_key(key)
            if existing is not None:
                # A key identifies one exact operation: amount,
                # job, kind, customer, method/tender, staff and
                # (when given) date must all match, otherwise
                # the reuse is an error, never a fake success
                # for a different customer or tender.
                gift_card_id = None
                if gift_card_code:
                    card = self.store.find(
                        "gift_cards", "code",
                        d.validate_code(gift_card_code,
                                        "gift_card_code"))
                    gift_card_id = card["id"] if card else -1
                resolved_customer = customer_id
                if resolved_customer is None and job_id is not None:
                    job_row = self.store.get("jobs", job_id)
                    resolved_customer = job_row["customer_id"] \
                        if job_row else None
                mismatch = (
                    existing["amount_cents"] != amount_cents
                    or existing["job_id"] != job_id
                    or existing["kind"] != kind
                    or existing["method"] != method
                    or existing["customer_id"] != resolved_customer
                    or existing["staff_id"] != staff_id
                    or existing["gift_card_id"] != gift_card_id
                    or (paid_on is not None
                        and existing["paid_on"]
                        != paid_day.isoformat()))
                if mismatch:
                    raise ConflictError(
                        "idempotency key was already used for a "
                        "different payment", "IDEMPOTENCY")
                return existing
            self._check_staff_active(staff_id)
            gift_card = None
            if method == "gift_card":
                if not gift_card_code:
                    raise ValidationError(
                        "gift_card_code is required for gift-card "
                        "payments", "REQUIRED")
                gift_card = self._gift_card_by_code(gift_card_code)
            elif gift_card_code:
                raise ValidationError(
                    "gift_card_code only applies to gift-card "
                    "payments", "FIELD")
            if kind == "account_settlement":
                if job_id is not None:
                    raise ValidationError(
                        "account settlements are not tied to a job",
                        "FIELD")
                if customer_id is None:
                    raise ValidationError(
                        "customer_id is required", "REQUIRED")
                if method in ("account", "gift_card"):
                    raise ValidationError(
                        "an account cannot be settled by account "
                        "charge or gift card", "METHOD")
                customer = self.get_customer(customer_id)
                charges = [p for p in self.store.all(
                    "payments", "customer_id = ?", (customer_id,))
                    if p["method"] == "account"]
                if charges and paid_day.isoformat() < min(
                        p["paid_on"] for p in charges):
                    raise ValidationError(
                        "paid_on precedes the account charge it "
                        "settles", "RANGE")
                if amount_cents > customer["account_balance_cents"]:
                    raise ConflictError(
                        "settlement exceeds the account balance "
                        f"({customer['account_balance_cents']} cents)",
                        "BALANCE")
                self.store.update("customers", customer_id, {
                    "account_balance_cents":
                        customer["account_balance_cents"]
                        - amount_cents})
                currency = self.store.settings()["currency"]
                return self._insert_payment(
                    customer_id, None, None, None, staff_id, kind,
                    method, amount_cents, currency, paid_day, key,
                    notes)
            if job_id is None:
                raise ValidationError(
                    "job_id is required for job payments", "REQUIRED")
            job = self.get_job(job_id)
            if job["status"] == "cancelled":
                raise ConflictError(
                    "cannot take payment for a cancelled job", "STATE")
            if customer_id is not None \
                    and customer_id != job["customer_id"]:
                raise ValidationError(
                    "customer does not match the job", "REFERENCE")
            customer_id = job["customer_id"]
            if job["intake_on"] and paid_day.isoformat() \
                    < job["intake_on"]:
                raise ValidationError(
                    "paid_on cannot precede the job intake date",
                    "RANGE")
            balance = self.job_balance_cents(job)
            if amount_cents > balance:
                raise ConflictError(
                    f"payment exceeds the balance due "
                    f"({balance} cents)", "BALANCE")
            if kind == "deposit":
                outstanding = max(
                    0, job["deposit_due_cents"]
                    - self.job_paid_cents(job_id)
                    + self.job_refunded_cents(job_id))
                if outstanding <= 0:
                    raise ConflictError(
                        "the deposit is already fully collected",
                        "DEPOSIT")
                if amount_cents > outstanding:
                    raise ConflictError(
                        f"deposit payment exceeds the deposit still "
                        f"due ({outstanding} cents); record the rest "
                        "as a regular payment", "DEPOSIT")
            if method == "account":
                self._charge_account(job, amount_cents,
                                     staff_id=staff_id,
                                     idempotency_key=key)
                return self.store.all(
                    "payments", "job_id = ?", (job_id,),
                    order="id DESC")[0]
            if gift_card is not None:
                self._redeem_gift_card(
                    gift_card, amount_cents, job["currency"],
                    job_id=job_id, idempotency_key=key)
            return self._insert_payment(
                customer_id, job_id, None,
                gift_card["id"] if gift_card else None, staff_id,
                kind, method, amount_cents, job["currency"], paid_day,
                key, notes)

    def _insert_payment(self, customer_id, job_id, sale_id,
                        gift_card_id, staff_id, kind, method,
                        amount_cents, currency, paid_day, key, notes):
        row_id = self.store.insert("payments", {
            "customer_id": customer_id, "job_id": job_id,
            "retail_sale_id": sale_id, "gift_card_id": gift_card_id,
            "staff_id": staff_id, "kind": kind, "method": method,
            "amount_cents": amount_cents, "currency": currency,
            "paid_on": paid_day.isoformat(),
            "commission_bps": self._commission_snapshot(staff_id),
            "idempotency_key": key,
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp()})
        return self.store.get("payments", row_id)

    def collect_deposit(self, job_id, amount_cents=None,
                        method="cash", staff_id=None,
                        idempotency_key=None, gift_card_code=None):
        job = self.get_job(job_id)
        if idempotency_key:
            existing = self._payment_by_key(
                d.optional_text(idempotency_key,
                                "idempotency_key", 120) or None)
            if existing is not None:
                # Retried deposit click: return/validate the
                # original instead of computing a now-zero
                # outstanding amount and failing.
                return self.add_payment(
                    amount_cents if amount_cents is not None
                    else existing["amount_cents"],
                    job_id=job_id, kind="deposit", method=method,
                    staff_id=staff_id,
                    idempotency_key=idempotency_key,
                    gift_card_code=gift_card_code)
        if amount_cents is None:
            amount_cents = max(
                0, job["deposit_due_cents"]
                - self.job_paid_cents(job_id)
                + self.job_refunded_cents(job_id))
            if amount_cents <= 0:
                raise ConflictError(
                    "the deposit is already fully collected",
                    "DEPOSIT")
        return self.add_payment(
            amount_cents, job_id=job_id, kind="deposit",
            method=method, staff_id=staff_id,
            idempotency_key=idempotency_key,
            gift_card_code=gift_card_code)

    def list_payments(self, job_id=None, customer_id=None, kind=None):
        rows = self.store.all("payments", order="id DESC")
        if job_id is not None:
            self.get_job(job_id)
            rows = [r for r in rows if r["job_id"] == job_id]
        if customer_id is not None:
            self.get_customer(customer_id)
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        if kind is not None:
            d.require_choice(kind, d.PAYMENT_KINDS, "kind")
            rows = [r for r in rows if r["kind"] == kind]
        return rows

    def _settled_by_method(self, job):
        """Account settlements allocated FIFO to this job's
        account charges, by settlement method. Settling an
        account charge turns it into cash/card in the till, so
        that portion becomes refundable by the settlement
        method instead of back to the account."""
        customer_id = job["customer_id"]
        charges = []
        for other in self.store.all(
                "jobs", "customer_id = ?", (customer_id,),
                order="id"):
            charged = sum(
                p["amount_cents"] for p in self.store.all(
                    "payments", "job_id = ?", (other["id"],))
                if p["method"] == "account")
            account_refunded = sum(
                r["amount_cents"] for r in self.store.all(
                    "refunds", "job_id = ?", (other["id"],))
                if r["method"] == "account")
            charges.append([other["id"],
                            max(0, charged - account_refunded)])
        settled = {}
        settlements = [p for p in self.store.all(
            "payments", "customer_id = ?", (customer_id,),
            order="id") if p["kind"] == "account_settlement"]
        for settlement in settlements:
            remaining = settlement["amount_cents"]
            for charge in charges:
                if remaining <= 0:
                    break
                take = min(remaining, charge[1])
                if take <= 0:
                    continue
                charge[1] -= take
                remaining -= take
                if charge[0] == job["id"]:
                    settled[settlement["method"]] = settled.get(
                        settlement["method"], 0) + take
        return settled

    def _refundable_by_method(self, job_id):
        paid = {}
        for payment in self.store.all("payments", "job_id = ?",
                                      (job_id,)):
            paid[payment["method"]] = paid.get(
                payment["method"], 0) + payment["amount_cents"]
        job = self.get_job(job_id)
        for method, amount in self._settled_by_method(
                job).items():
            paid["account"] = paid.get("account", 0) - amount
            paid[method] = paid.get(method, 0) + amount
        for refund in self.store.all("refunds", "job_id = ?",
                                     (job_id,)):
            paid[refund["method"]] = paid.get(
                refund["method"], 0) - refund["amount_cents"]
        return paid

    def add_refund(self, job_id, amount_cents, method="cash",
                   reason="", staff_id=None, refunded_on=None,
                   gift_card_code=None):
        amount_cents = d.require_money(amount_cents, "amount_cents")
        method = d.require_choice(method, d.REFUND_METHODS, "method")
        refunded_day = d.parse_date(refunded_on, "refunded_on",
                                    allow_empty=True) or self.today()
        if refunded_day > self.today():
            raise ValidationError(
                "refunded_on cannot be in the future", "RANGE")
        with self.store.transaction():
            job = self.get_job(job_id)
            self._check_staff_active(staff_id)
            if job["intake_on"] and refunded_day.isoformat() \
                    < job["intake_on"]:
                raise ValidationError(
                    "refunded_on cannot precede the job intake "
                    "date", "RANGE")
            refundable = self._refundable_by_method(job_id)
            available = refundable.get(method, 0)
            if amount_cents > available:
                raise ConflictError(
                    f"only {available} cents were collected by "
                    f"{method} and not yet refunded; refunds return "
                    "by the route the money arrived", "REFUND")
            gift_card = None
            if method == "gift_card":
                if gift_card_code:
                    gift_card = self._gift_card_by_code(
                        gift_card_code, allow_exhausted=True)
                    if gift_card["currency"] != job["currency"]:
                        raise ConflictError(
                            "gift card currency does not match the "
                            "job", "CURRENCY")
                    if gift_card["customer_id"] is not None \
                            and gift_card["customer_id"] \
                            != job["customer_id"]:
                        raise ConflictError(
                            "gift card belongs to another "
                            "customer; refunds return to the "
                            "customer who paid", "REFERENCE")
                else:
                    # Store credit: issue a fresh card for the refund.
                    gift_card = self._issue_gift_card_row(
                        amount_cents, job["currency"],
                        customer_id=job["customer_id"],
                        notes="store credit from refund")
                    self._gift_ledger(gift_card, "issue",
                                      amount_cents, job_id=job_id)
                    gift_card = self.get_gift_card(gift_card["id"])
                    # The issue above already credits the balance;
                    # do not credit twice below.
                    row_id = self.store.insert("refunds", {
                        "customer_id": job["customer_id"],
                        "job_id": job_id,
                        "gift_card_id": gift_card["id"],
                        "staff_id": staff_id, "method": method,
                        "amount_cents": amount_cents,
                        "currency": job["currency"],
                        "reason": d.optional_text(reason, "reason"),
                        "commission_bps":
                            self._commission_snapshot(staff_id),
                        "refunded_on": refunded_day.isoformat(),
                        "created_at": self._stamp()})
                    refund = self.store.get("refunds", row_id)
                    refund["gift_card"] = gift_card
                    return refund
                self._credit_gift_card(gift_card, amount_cents,
                                       job_id=job_id)
            if method == "account":
                customer = self.get_customer(job["customer_id"])
                if amount_cents > customer["account_balance_cents"]:
                    raise ConflictError(
                        "account refund exceeds the account balance",
                        "REFUND")
                self.store.update("customers", customer["id"], {
                    "account_balance_cents":
                        customer["account_balance_cents"]
                        - amount_cents})
            row_id = self.store.insert("refunds", {
                "customer_id": job["customer_id"], "job_id": job_id,
                "gift_card_id": gift_card["id"] if gift_card else None,
                "staff_id": staff_id, "method": method,
                "amount_cents": amount_cents,
                "currency": job["currency"],
                "reason": d.optional_text(reason, "reason"),
                "commission_bps":
                    self._commission_snapshot(staff_id),
                "refunded_on": refunded_day.isoformat(),
                "created_at": self._stamp()})
            refund = self.store.get("refunds", row_id)
            if gift_card:
                refund["gift_card"] = self.get_gift_card(
                    gift_card["id"])
            return refund

    def list_refunds(self, job_id=None):
        rows = self.store.all("refunds", order="id DESC")
        if job_id is not None:
            self.get_job(job_id)
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    def list_payouts(self, kind=None):
        rows = self.store.all("payouts", order="id DESC")
        if kind is not None:
            d.require_choice(kind, d.PAYOUT_KINDS, "kind")
            rows = [r for r in rows if r["kind"] == kind]
        return rows

    # --- gift cards / store credit ---------------------------------------------
    def _gift_card_by_code(self, code, allow_exhausted=False,
                           allow_terminal=False):
        code = d.validate_code(code, "gift_card_code")
        card = self.store.find("gift_cards", "code", code)
        if card is None:
            raise NotFoundError(f"gift card {code} not found")
        if allow_terminal:
            return card
        if card["status"] == "cancelled":
            raise ConflictError("gift card is cancelled", "STATE")
        if card["status"] == "expired" or (
                card["expires_on"]
                and card["expires_on"] < self.today().isoformat()):
            raise ConflictError("gift card has expired", "STATE")
        if card["status"] == "exhausted" and not allow_exhausted:
            raise ConflictError("gift card is exhausted", "STATE")
        return card

    def _issue_gift_card_row(self, amount_cents, currency,
                             customer_id=None, code=None, notes="",
                             expires_on=None):
        if code:
            code = d.validate_code(code, "code")
            if self.store.find("gift_cards", "code", code) \
                    or self.store.is_retired("gift_card", code):
                raise ConflictError(
                    f"gift card code {code} was already issued",
                    "DUPLICATE")
        else:
            code = f"GC-{self.store.next_counter('gift_card'):06d}"
            if self.store.find("gift_cards", "code", code) \
                    or self.store.is_retired("gift_card", code):
                raise ConflictError(
                    f"gift card code {code} was already issued",
                    "DUPLICATE")
        if expires_on is None:
            days = self._setting_int("gift_card_expiry_days")
            expires = (self.today() + timedelta(days=days)) \
                .isoformat() if days else ""
        else:
            expires = d.parse_date(expires_on, "expires_on",
                                   allow_empty=True)
            expires = expires.isoformat() if expires else ""
            if expires and expires < self.today().isoformat():
                raise ValidationError(
                    "expires_on cannot be in the past", "RANGE")
        row_id = self.store.insert("gift_cards", {
            "code": code, "customer_id": customer_id,
            "currency": currency, "initial_cents": amount_cents,
            "balance_cents": amount_cents, "status": "active",
            "issued_on": self.today().isoformat(),
            "expires_on": expires,
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp()})
        return self.get_gift_card(row_id)

    def _gift_ledger(self, card, kind, delta_cents, job_id=None,
                     retail_sale_id=None, idempotency_key=None,
                     notes=""):
        fresh = self.get_gift_card(card["id"])
        row_id = self.store.insert("gift_card_ledger", {
            "gift_card_id": card["id"], "kind": kind,
            "delta_cents": delta_cents,
            "balance_after_cents": fresh["balance_cents"],
            "job_id": job_id, "retail_sale_id": retail_sale_id,
            "idempotency_key": idempotency_key,
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp()})
        return self.store.get("gift_card_ledger", row_id)

    def _sync_gift_status(self, card_id):
        card = self.get_gift_card(card_id)
        if card["status"] in ("cancelled", "expired"):
            return card
        status = "active" if card["balance_cents"] > 0 \
            else "exhausted"
        if status != card["status"]:
            card = self.store.update("gift_cards", card_id,
                                     {"status": status})
        return card

    def issue_gift_card(self, amount_cents, customer_id=None,
                        currency=None, code=None, method="cash",
                        staff_id=None, notes="", expires_on=None):
        amount_cents = d.require_money(amount_cents, "amount_cents")
        method = d.require_choice(method, d.PAYMENT_METHODS, "method")
        if method in ("gift_card", "account"):
            raise ValidationError(
                "a gift card cannot be bought with a gift card or "
                "on account", "METHOD")
        currency = d.validate_currency(
            currency or self.store.settings()["currency"])
        with self.store.transaction():
            if customer_id is not None:
                customer = self.get_customer(customer_id)
                if not customer["active"]:
                    raise ConflictError("customer is inactive",
                                        "STATE")
            self._check_staff_active(staff_id)
            card = self._issue_gift_card_row(
                amount_cents, currency, customer_id=customer_id,
                code=code, notes=notes, expires_on=expires_on)
            self._gift_ledger(card, "issue", amount_cents)
            self._insert_payment(
                customer_id, None, None, card["id"], staff_id,
                "gift_card_sale", method, amount_cents, currency,
                self.today(), None, "gift card sale")
            return self.get_gift_card(card["id"])

    def _redeem_gift_card(self, card, amount_cents, currency,
                          job_id=None, retail_sale_id=None,
                          idempotency_key=None):
        if card["currency"] != currency:
            raise ConflictError(
                "gift card currency does not match", "CURRENCY")
        if amount_cents > card["balance_cents"]:
            raise ConflictError(
                f"gift card balance is {card['balance_cents']} "
                "cents", "BALANCE")
        self.store.update("gift_cards", card["id"], {
            "balance_cents": card["balance_cents"] - amount_cents})
        self._sync_gift_status(card["id"])
        return self._gift_ledger(
            card, "redeem", -amount_cents, job_id=job_id,
            retail_sale_id=retail_sale_id,
            idempotency_key=idempotency_key)

    def _credit_gift_card(self, card, amount_cents, job_id=None,
                          retail_sale_id=None):
        new_balance = card["balance_cents"] + amount_cents
        if new_balance > d.MAX_MONEY_CENTS:
            raise ValidationError("gift card balance too large",
                                  "RANGE")
        self.store.update("gift_cards", card["id"],
                          {"balance_cents": new_balance})
        self._sync_gift_status(card["id"])
        return self._gift_ledger(
            card, "refund", amount_cents, job_id=job_id,
            retail_sale_id=retail_sale_id)

    def gift_card_balance(self, code):
        card = self._gift_card_by_code(code, allow_exhausted=True,
                                       allow_terminal=True)
        return {"code": card["code"],
                "balance_cents": card["balance_cents"],
                "currency": card["currency"],
                "status": card["status"],
                "expires_on": card["expires_on"]}

    def list_gift_cards(self, status=None, customer_id=None):
        rows = self.store.all("gift_cards", order="id DESC")
        if status is not None:
            d.require_choice(status, d.GIFT_CARD_STATUSES, "status")
            rows = [r for r in rows if r["status"] == status]
        if customer_id is not None:
            self.get_customer(customer_id)
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        return rows

    def gift_card_ledger(self, gift_card_id=None, code=None):
        rows = self.store.all("gift_card_ledger", order="id DESC")
        if code is not None:
            card = self._gift_card_by_code(code,
                                           allow_exhausted=True,
                                           allow_terminal=True)
            gift_card_id = card["id"]
        if gift_card_id is not None:
            self.get_gift_card(gift_card_id)
            rows = [r for r in rows
                    if r["gift_card_id"] == gift_card_id]
        return rows

    def cancel_gift_card(self, gift_card_id, refund_unused=False,
                         method="cash"):
        method = d.require_choice(method, d.PAYOUT_METHODS, "method")
        with self.store.transaction():
            card = self.get_gift_card(gift_card_id)
            if card["status"] == "cancelled":
                raise ConflictError("gift card is cancelled",
                                    "STATE")
            # An expired card holding a balance can still be
            # paid out here: expiry blocks redemption, it does
            # not strand the customer's money.
            balance = card["balance_cents"]
            if balance > 0 and not refund_unused:
                raise ConflictError(
                    "card still holds a balance; pass "
                    "refund_unused to pay it out", "STATE")
            if balance > 0:
                self.store.insert("payouts", {
                    "customer_id": card["customer_id"],
                    "kind": "gift_card_refund",
                    "reference_id": card["id"], "method": method,
                    "amount_cents": balance,
                    "currency": card["currency"],
                    "paid_on": self.today().isoformat(),
                    "notes": "unused gift card balance refunded",
                    "created_at": self._stamp()})
            self.store.update("gift_cards", gift_card_id, {
                "balance_cents": 0, "status": "cancelled"})
            self._gift_ledger(card, "cancel", -balance)
            return self.get_gift_card(gift_card_id)

    def expire_gift_cards(self, as_of=None):
        as_of_day = d.parse_date(as_of, "as_of", allow_empty=True) \
            or self.today()
        if as_of_day > self.today():
            raise ValidationError(
                "gift cards cannot be expired into the future",
                "RANGE")
        expired = []
        with self.store.transaction():
            for card in self.store.all("gift_cards"):
                if card["status"] in ("active", "exhausted") \
                        and card["expires_on"] \
                        and card["expires_on"] \
                        < as_of_day.isoformat():
                    self.store.update("gift_cards", card["id"],
                                      {"status": "expired"})
                    # Ledger trail for the expiry itself; the
                    # balance stays payable via cancel/refund
                    # and stays in the liability report.
                    self._gift_ledger(
                        card, "expire", 0,
                        notes=f"expired as of "
                              f"{as_of_day.isoformat()}")
                    expired.append(card["code"])
        return {"as_of": as_of_day.isoformat(), "expired": expired}

    # --- invoices -----------------------------------------------------------------
    def _invoice_lines_for_job(self, job):
        lines = []
        for line in self.job_lines(job["id"]):
            lines.append({
                "description": line["description"]
                or line["service_code"],
                "quantity": line["quantity"],
                "unit_cents": line["unit_cents"],
                "line_total_cents": line["line_total_cents"]})
        if job["rush_cents"]:
            lines.append({"description":
                          f"Rush fee ({job['rush_level']})",
                          "quantity": 1,
                          "unit_cents": job["rush_cents"],
                          "line_total_cents": job["rush_cents"]})
        discount = job["discount_cents"] + d.percent_of(
            job["subtotal_cents"] + job["rush_cents"],
            job["discount_bps"])
        if discount:
            lines.append({"description": "Discount", "quantity": 1,
                          "unit_cents": -discount,
                          "line_total_cents": -discount})
        if job["storage_fee_cents"]:
            lines.append({"description": "Storage fees",
                          "quantity": 1,
                          "unit_cents": job["storage_fee_cents"],
                          "line_total_cents":
                              job["storage_fee_cents"]})
        return lines

    def create_invoice(self, job_id=None, retail_sale_id=None,
                       issued_on=None):
        if (job_id is None) == (retail_sale_id is None):
            raise ValidationError(
                "give exactly one of job_id / retail_sale_id",
                "REQUIRED")
        issued_day = d.parse_date(issued_on, "issued_on",
                                  allow_empty=True) or self.today()
        if issued_day > self.today():
            raise ValidationError(
                "issued_on cannot be in the future", "RANGE")
        with self.store.transaction():
            if job_id is not None:
                job = self.get_job(job_id)
                if job["status"] == "cancelled":
                    raise ConflictError(
                        "cannot invoice a cancelled job", "STATE")
                total = job["total_cents"]
                currency = job["currency"]
                customer_id = job["customer_id"]
                existing = [i for i in self.store.all(
                    "invoices", "job_id = ?", (job_id,))
                    if i["status"] != "void"]
                invoiced = sum(i["total_cents"] for i in existing)
                if existing and invoiced >= total:
                    raise ConflictError(
                        "job is already fully invoiced "
                        f"({invoiced} of {total} cents); void the "
                        "invoice to reissue", "INVOICE")
                amount = total - invoiced
                kind = "supplementary" if existing else "standard"
                if existing:
                    lines = [{"description":
                              "Additional charges since previous "
                              "invoice", "quantity": 1,
                              "unit_cents": amount,
                              "line_total_cents": amount}]
                else:
                    lines = self._invoice_lines_for_job(job)
            else:
                sale = self.get_sale(retail_sale_id)
                total = sale["total_cents"] - sale["refunded_cents"]
                currency = sale["currency"]
                customer_id = sale["customer_id"]
                existing = [i for i in self.store.all(
                    "invoices", "retail_sale_id = ?",
                    (retail_sale_id,)) if i["status"] != "void"]
                if existing:
                    raise ConflictError(
                        "sale is already invoiced; void the invoice "
                        "to reissue", "INVOICE")
                amount = total
                kind = "retail"
                lines = [{
                    "description": line["description"],
                    "quantity": line["quantity"]
                    - line["returned_quantity"],
                    "unit_cents": line["unit_cents"],
                    "line_total_cents": line["line_total_cents"]
                    - line["returned_quantity"]
                    * line["unit_cents"]}
                    for line in self.store.all(
                        "retail_sale_lines", "sale_id = ?",
                        (retail_sale_id,))]
                if sale["discount_cents"]:
                    lines.append({
                        "description": "Discount", "quantity": 1,
                        "unit_cents": -sale["discount_cents"],
                        "line_total_cents":
                            -sale["discount_cents"]})
                # Returned-goods discount shares can make the raw
                # line sum differ from the amount actually charged;
                # reconcile with one explicit adjustment line.
                line_sum = sum(l["line_total_cents"] for l in lines)
                if line_sum != amount:
                    lines.append({
                        "description": "Return adjustment",
                        "quantity": 1,
                        "unit_cents": amount - line_sum,
                        "line_total_cents": amount - line_sum})
            if amount <= 0:
                raise ConflictError(
                    "nothing to invoice (total is zero)", "INVOICE")
            number = f"INV-{self.store.next_counter('invoice'):06d}"
            if self.store.find("invoices", "number", number) \
                    or self.store.is_retired("invoice", number):
                raise ConflictError(
                    f"invoice {number} was already issued",
                    "DUPLICATE")
            vat_bps = self._setting_int("vat_bps")
            net, vat = d.vat_split(amount, vat_bps)
            due_days = self._setting_int("invoice_due_days")
            invoice_id = self.store.insert("invoices", {
                "number": number, "kind": kind, "job_id": job_id,
                "retail_sale_id": retail_sale_id,
                "customer_id": customer_id,
                "issued_on": issued_day.isoformat(),
                "due_on": (issued_day
                           + timedelta(days=due_days)).isoformat(),
                "status": "open", "currency": currency,
                "subtotal_cents": net, "vat_bps": vat_bps,
                "vat_cents": vat, "total_cents": amount,
                "created_at": self._stamp()})
            for line in lines:
                self.store.insert("invoice_lines", {
                    "invoice_id": invoice_id,
                    "created_at": self._stamp(), **line})
            return self.invoice_detail(invoice_id)

    def invoice_detail(self, invoice_id):
        invoice = dict(self.get_invoice(invoice_id))
        invoice["lines"] = self.store.all(
            "invoice_lines", "invoice_id = ?", (invoice_id,))
        return invoice

    def list_invoices(self, job_id=None, status=None,
                      customer_id=None):
        rows = self.store.all("invoices", order="id DESC")
        if job_id is not None:
            self.get_job(job_id)
            rows = [r for r in rows if r["job_id"] == job_id]
        if status is not None:
            d.require_choice(status, d.INVOICE_STATUSES, "status")
            rows = [r for r in rows if r["status"] == status]
        if customer_id is not None:
            self.get_customer(customer_id)
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        return rows

    def set_invoice_status(self, invoice_id, status):
        status = d.require_choice(status, d.INVOICE_STATUSES,
                                  "status")
        with self.store.transaction():
            invoice = self.get_invoice(invoice_id)
            if invoice["status"] == "void":
                raise ConflictError(
                    "a void invoice cannot change status; its "
                    "number is retired forever", "STATE")
            if status == invoice["status"]:
                raise ConflictError(
                    f"invoice is already {status}", "STATE")
            if status == "paid":
                if invoice["job_id"] is not None:
                    job = self.get_job(invoice["job_id"])
                    if self.job_balance_cents(job) > 0:
                        raise ConflictError(
                            "job still has a balance due; collect "
                            "payment before marking the invoice "
                            "paid", "BALANCE")
                elif invoice["retail_sale_id"] is not None:
                    pass  # retail sales are paid at the till
            return self.store.update("invoices", invoice_id,
                                     {"status": status})

    def void_invoice(self, invoice_id):
        return self.set_invoice_status(invoice_id, "void")

    # --- retail sales ---------------------------------------------------------------
    def create_retail_sale(self, lines, customer_id=None,
                           staff_id=None, discount_cents=0,
                           method="cash", gift_card_code=None,
                           currency=None, sold_on=None, notes=""):
        if not isinstance(lines, (list, tuple)) or not lines:
            raise ValidationError(
                "a sale needs at least one line", "REQUIRED")
        discount_cents = d.require_money(
            discount_cents, "discount_cents", allow_zero=True)
        method = d.require_choice(method, d.PAYMENT_METHODS, "method")
        if method == "account":
            raise ValidationError(
                "retail sales cannot be charged to account", "METHOD")
        currency = d.validate_currency(
            currency or self.store.settings()["currency"])
        sold_day = d.parse_date(sold_on, "sold_on", allow_empty=True) \
            or self.today()
        if sold_day > self.today():
            raise ValidationError("sold_on cannot be in the future",
                                  "RANGE")
        with self.store.transaction():
            if customer_id is not None:
                customer = self.get_customer(customer_id)
                if not customer["active"]:
                    raise ConflictError("customer is inactive",
                                        "STATE")
            self._check_staff_active(staff_id)
            cleaned = []
            seen = set()
            for spec in lines:
                if not isinstance(spec, dict):
                    raise ValidationError(
                        "each sale line must be an object", "TYPE")
                unknown = set(spec) - {"item_id", "sku", "quantity",
                                       "unit_cents"}
                if unknown:
                    raise ValidationError(
                        "unknown sale line fields: "
                        f"{', '.join(sorted(unknown))}", "FIELD")
                if spec.get("sku"):
                    item = self.store.find(
                        "inventory_items", "sku",
                        d.validate_code(spec["sku"], "sku"))
                    if item is None:
                        raise NotFoundError(
                            f"SKU {spec['sku']} not found")
                elif spec.get("item_id"):
                    item = self.get_item(spec["item_id"])
                else:
                    raise ValidationError(
                        "a sale line needs item_id or sku", "REQUIRED")
                if item["id"] in seen:
                    raise ValidationError(
                        "combine duplicate items into one line",
                        "DUPLICATE")
                seen.add(item["id"])
                if not item["active"]:
                    raise ConflictError(
                        f"item {item['sku']} is inactive", "STATE")
                quantity = d.require_int(spec.get("quantity", 1),
                                         "quantity", 1,
                                         d.MAX_QUANTITY)
                unit_cents = d.require_money(
                    spec.get("unit_cents",
                             item["retail_price_cents"]),
                    "unit_cents", allow_zero=True)
                if quantity > item["quantity"]:
                    raise ConflictError(
                        f"not enough stock of {item['sku']}: have "
                        f"{item['quantity']}, need {quantity}",
                        "STOCK")
                cleaned.append((item, quantity, unit_cents))
            subtotal = sum(q * u for _, q, u in cleaned)
            if discount_cents > subtotal:
                raise ConflictError(
                    "discount exceeds the sale subtotal", "DISCOUNT")
            total = subtotal - discount_cents
            gift_card = None
            if method == "gift_card":
                if not gift_card_code:
                    raise ValidationError(
                        "gift_card_code is required", "REQUIRED")
                gift_card = self._gift_card_by_code(gift_card_code)
                if gift_card["currency"] != currency:
                    raise ConflictError(
                        "gift card currency does not match",
                        "CURRENCY")
                if total > gift_card["balance_cents"]:
                    raise ConflictError(
                        "gift card balance is insufficient",
                        "BALANCE")
            elif gift_card_code:
                raise ValidationError(
                    "gift_card_code only applies to gift-card "
                    "payments", "FIELD")
            sale_id = self.store.insert("retail_sales", {
                "customer_id": customer_id, "staff_id": staff_id,
                "status": "completed", "currency": currency,
                "subtotal_cents": subtotal,
                "discount_cents": discount_cents,
                "total_cents": total,
                "sold_on": sold_day.isoformat(),
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            for item, quantity, unit_cents in cleaned:
                self.store.insert("retail_sale_lines", {
                    "sale_id": sale_id, "item_id": item["id"],
                    "sku": item["sku"], "description": item["name"],
                    "quantity": quantity, "unit_cents": unit_cents,
                    "line_total_cents": quantity * unit_cents,
                    "created_at": self._stamp()})
                self._move_stock(item, -quantity, "retail_sale",
                                 retail_sale_id=sale_id)
            if gift_card is not None and total > 0:
                self._redeem_gift_card(gift_card, total, currency,
                                       retail_sale_id=sale_id)
            if total > 0:
                self._insert_payment(
                    customer_id, None, sale_id,
                    gift_card["id"] if gift_card else None, staff_id,
                    "retail", method, total, currency, sold_day,
                    None, "retail sale")
            return self.sale_detail(sale_id)

    def sale_detail(self, sale_id):
        sale = dict(self.get_sale(sale_id))
        sale["lines"] = self.store.all(
            "retail_sale_lines", "sale_id = ?", (sale_id,))
        return sale

    def list_retail_sales(self, customer_id=None, status=None):
        rows = self.store.all("retail_sales", order="id DESC")
        if customer_id is not None:
            self.get_customer(customer_id)
            rows = [r for r in rows
                    if r["customer_id"] == customer_id]
        if status is not None:
            d.require_choice(status, d.RETAIL_SALE_STATUSES,
                             "status")
            rows = [r for r in rows if r["status"] == status]
        return rows

    def return_retail_items(self, sale_id, returns, method="cash",
                            reason="", restock=True):
        """Return items from a sale; refunds the discounted share."""
        if not isinstance(returns, (list, tuple)) or not returns:
            raise ValidationError(
                "returns must be a non-empty list", "REQUIRED")
        method = d.require_choice(method, d.REFUND_METHODS, "method")
        if method == "account":
            raise ValidationError(
                "retail returns cannot refund to account", "METHOD")
        restock = d.require_bool(restock, "restock")
        with self.store.transaction():
            sale = self.get_sale(sale_id)
            if sale["status"] == "returned":
                raise ConflictError(
                    "sale is already fully returned", "STATE")
            invoiced = [i for i in self.store.all(
                "invoices", "retail_sale_id = ?", (sale_id,))
                if i["status"] != "void"]
            if invoiced:
                raise ConflictError(
                    f"sale is invoiced ({invoiced[0]['number']}); "
                    "void the invoice before returning items so "
                    "the invoice never stands above what was "
                    "actually charged, then re-invoice the net",
                    "INVOICE")
            lines = {l["id"]: l for l in self.store.all(
                "retail_sale_lines", "sale_id = ?", (sale_id,))}
            by_item = {l["item_id"]: l for l in lines.values()}
            planned = []
            gross = 0
            for spec in returns:
                if not isinstance(spec, dict):
                    raise ValidationError(
                        "each return must be an object", "TYPE")
                line = None
                if spec.get("line_id"):
                    line = lines.get(spec["line_id"])
                elif spec.get("item_id"):
                    line = by_item.get(spec["item_id"])
                elif spec.get("sku"):
                    for candidate in lines.values():
                        if candidate["sku"] == d.validate_code(
                                spec["sku"], "sku"):
                            line = candidate
                if line is None:
                    raise ValidationError(
                        "returned item is not on this sale",
                        "REFERENCE")
                quantity = d.require_int(spec.get("quantity", 1),
                                         "quantity", 1,
                                         d.MAX_QUANTITY)
                returnable = line["quantity"] \
                    - line["returned_quantity"]
                if quantity > returnable:
                    raise ConflictError(
                        f"only {returnable} of {line['sku']} can "
                        "still be returned", "RETURN")
                if any(p[0]["id"] == line["id"] for p in planned):
                    raise ValidationError(
                        "combine duplicate return lines", "DUPLICATE")
                planned.append((line, quantity))
                gross += quantity * line["unit_cents"]
            # Refund the share actually paid, cumulatively:
            # the target for everything returned so far is
            # floor(returned_gross x total / subtotal), and
            # this return pays the difference from what was
            # already refunded. Sequential partial returns
            # therefore true-up to the exact total paid when
            # the last item comes back (no stranded cents).
            already = sale["refunded_cents"]
            returned_gross_before = sum(
                l["returned_quantity"] * l["unit_cents"]
                for l in lines.values())
            if sale["subtotal_cents"] > 0:
                target = (returned_gross_before + gross) \
                    * sale["total_cents"] \
                    // sale["subtotal_cents"]
            else:
                target = 0
            refund = target - already
            refund = max(0, min(
                refund, sale["total_cents"] - already))
            if method != "gift_card" and refund > 0:
                collected = sum(
                    p["amount_cents"] for p in self.store.all(
                        "payments", "retail_sale_id = ?", (sale_id,))
                    if p["method"] == method)
                returned = sum(
                    r["amount_cents"] for r in self.store.all(
                        "refunds", "retail_sale_id = ?", (sale_id,))
                    if r["method"] == method)
                if refund > collected - returned:
                    raise ConflictError(
                        f"only {collected - returned} cents were "
                        f"collected by {method}; refunds return by "
                        "the route the money arrived (or as store "
                        "credit)", "REFUND")
            gift_card = None
            if method == "gift_card" and refund > 0:
                gift_card = self._issue_gift_card_row(
                    refund, sale["currency"],
                    customer_id=sale["customer_id"],
                    notes="store credit from retail return")
                self._gift_ledger(gift_card, "issue", refund,
                                  retail_sale_id=sale_id)
            for line, quantity in planned:
                self.store.update("retail_sale_lines", line["id"], {
                    "returned_quantity":
                        line["returned_quantity"] + quantity})
                if restock:
                    item = self.get_item(line["item_id"])
                    self._move_stock(item, quantity,
                                     "retail_return",
                                     retail_sale_id=sale_id)
            fresh_lines = self.store.all(
                "retail_sale_lines", "sale_id = ?", (sale_id,))
            all_returned = all(
                l["returned_quantity"] >= l["quantity"]
                for l in fresh_lines)
            self.store.update("retail_sales", sale_id, {
                "refunded_cents": already + refund,
                "status": "returned" if all_returned
                else "partially_returned"})
            refund_row = None
            if refund > 0:
                refund_id = self.store.insert("refunds", {
                    "customer_id": sale["customer_id"],
                    "retail_sale_id": sale_id,
                    "gift_card_id": gift_card["id"]
                    if gift_card else None,
                    "method": method, "amount_cents": refund,
                    "currency": sale["currency"],
                    "commission_bps": 0,
                    "reason": d.optional_text(reason, "reason"),
                    "refunded_on": self.today().isoformat(),
                    "created_at": self._stamp()})
                refund_row = self.store.get("refunds", refund_id)
            detail = self.sale_detail(sale_id)
            detail["refund"] = refund_row
            detail["refund_cents"] = refund
            if gift_card:
                detail["gift_card"] = self.get_gift_card(
                    gift_card["id"])
            return detail

    # --- claims ---------------------------------------------------------------------
    def claim_cap_cents(self, job):
        multiple = self._setting_int("claim_cap_multiple")
        base = max(job["total_cents"],
                   sum(i["declared_value_cents"]
                       for i in self.job_items(job["id"])))
        return base * multiple

    def add_claim(self, job_id, kind, description, claimed_cents,
                  item_id=None, notes=""):
        kind = d.require_choice(kind, d.CLAIM_KINDS, "kind")
        description = d.require_text(description, "description", 500)
        claimed_cents = d.require_money(claimed_cents,
                                        "claimed_cents")
        with self.store.transaction():
            job = self.get_job(job_id)
            if job["status"] == "cancelled":
                raise ConflictError(
                    "claims cannot be opened on a cancelled job; "
                    "no work was done and nothing is held",
                    "STATE")
            if item_id is not None:
                item = self._require("job_items", item_id, "item")
                if item["job_id"] != job_id:
                    raise ValidationError(
                        "item does not belong to this job",
                        "REFERENCE")
            row_id = self.store.insert("claims", {
                "job_id": job_id, "item_id": item_id,
                "customer_id": job["customer_id"], "kind": kind,
                "description": description,
                "claimed_cents": claimed_cents,
                "cap_cents": self.claim_cap_cents(job),
                "currency": job["currency"], "status": "open",
                "opened_on": self.today().isoformat(),
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            return self.get_claim(row_id)

    def set_claim_status(self, claim_id, status,
                         approved_cents=None):
        status = d.require_choice(status, d.CLAIM_STATUSES, "status")
        transitions = {
            "open": ("investigating", "approved", "rejected"),
            "investigating": ("approved", "rejected"),
            "approved": (),
            "rejected": (),
            "paid": (),
        }
        with self.store.transaction():
            claim = self.get_claim(claim_id)
            if status not in transitions[claim["status"]]:
                raise ConflictError(
                    f"claim cannot go from {claim['status']} to "
                    f"{status}", "STATE")
            changes = {"status": status}
            if status == "approved":
                if approved_cents is None:
                    approved_cents = claim["claimed_cents"]
                approved_cents = d.require_money(
                    approved_cents, "approved_cents",
                    allow_zero=True)
                if approved_cents > claim["claimed_cents"]:
                    raise ConflictError(
                        "approval cannot exceed the amount claimed",
                        "CLAIM")
                # The cap is aggregate per job: splitting one loss
                # into several claims cannot multiply it.
                job = self.get_job(claim["job_id"])
                cap = self.claim_cap_cents(job)
                others = sum(
                    c["approved_cents"] for c in self.store.all(
                        "claims", "job_id = ?", (claim["job_id"],))
                    if c["id"] != claim_id
                    and c["status"] in ("approved", "paid"))
                if others + approved_cents > cap:
                    raise ConflictError(
                        f"aggregate approved claims would exceed "
                        f"the liability cap ({cap} cents)", "CLAIM")
                changes["approved_cents"] = approved_cents
                changes["cap_cents"] = cap
                if approved_cents == 0:
                    # Approved at zero is a terminal outcome,
                    # not an unpayable open claim.
                    changes["status"] = "paid"
                    changes["resolved_on"] = \
                        self.today().isoformat()
            if status == "rejected":
                changes["resolved_on"] = self.today().isoformat()
            return self.store.update("claims", claim_id, changes)

    def pay_claim(self, claim_id, amount_cents=None, method="cash"):
        method = d.require_choice(method, d.PAYOUT_METHODS, "method")
        with self.store.transaction():
            claim = self.get_claim(claim_id)
            if claim["status"] not in ("approved",):
                raise ConflictError(
                    "only an approved claim can be paid "
                    f"(claim is {claim['status']})", "STATE")
            remaining = claim["approved_cents"] \
                - claim["paid_cents"]
            if remaining == 0:
                # Legacy approved-at-zero claim: close it.
                return self.store.update("claims", claim_id, {
                    "status": "paid",
                    "resolved_on": self.today().isoformat()})
            if amount_cents is None:
                amount_cents = remaining
            amount_cents = d.require_money(amount_cents,
                                           "amount_cents")
            if amount_cents > remaining:
                raise ConflictError(
                    f"payment exceeds the approved remainder "
                    f"({remaining} cents)", "CLAIM")
            payout_id = self.store.insert("payouts", {
                "customer_id": claim["customer_id"], "kind": "claim",
                "reference_id": claim_id, "method": method,
                "amount_cents": amount_cents,
                "currency": claim["currency"],
                "paid_on": self.today().isoformat(),
                "notes": f"claim {claim_id} compensation",
                "created_at": self._stamp()})
            paid = claim["paid_cents"] + amount_cents
            changes = {"paid_cents": paid}
            if paid >= claim["approved_cents"]:
                changes["status"] = "paid"
                changes["resolved_on"] = self.today().isoformat()
            updated = self.store.update("claims", claim_id, changes)
            updated["payout"] = self.store.get("payouts", payout_id)
            return updated

    def list_claims(self, status=None, job_id=None):
        rows = self.store.all("claims", order="id DESC")
        if status is not None:
            d.require_choice(status, d.CLAIM_STATUSES, "status")
            rows = [r for r in rows if r["status"] == status]
        if job_id is not None:
            self.get_job(job_id)
            rows = [r for r in rows if r["job_id"] == job_id]
        return rows

    # --- expenses ---------------------------------------------------------------------
    def add_expense(self, category, amount_cents, description="",
                    vendor="", currency=None, method="cash",
                    spent_on=None, notes=""):
        category = d.require_choice(category, d.EXPENSE_CATEGORIES,
                                    "category")
        amount_cents = d.require_money(amount_cents, "amount_cents")
        method = d.require_choice(method, d.PAYOUT_METHODS, "method")
        currency = d.validate_currency(
            currency or self.store.settings()["currency"])
        spent_day = d.parse_date(spent_on, "spent_on",
                                 allow_empty=True) or self.today()
        if spent_day > self.today():
            raise ValidationError("spent_on cannot be in the future",
                                  "RANGE")
        with self.store.transaction():
            row_id = self.store.insert("expenses", {
                "category": category,
                "description": d.optional_text(description,
                                               "description", 300),
                "vendor": d.optional_text(vendor, "vendor", 120),
                "amount_cents": amount_cents, "currency": currency,
                "method": method,
                "spent_on": spent_day.isoformat(),
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            return self.store.get("expenses", row_id)

    def list_expenses(self, category=None, since=None, until=None):
        rows = [r for r in self.store.all(
            "expenses", order="spent_on DESC, id DESC")
            if not r.get("deleted_at")]
        if category is not None:
            d.require_choice(category, d.EXPENSE_CATEGORIES,
                             "category")
            rows = [r for r in rows if r["category"] == category]
        if since is not None:
            since_day = d.parse_date(since, "since")
            rows = [r for r in rows
                    if r["spent_on"] >= since_day.isoformat()]
        if until is not None:
            until_day = d.parse_date(until, "until")
            rows = [r for r in rows
                    if r["spent_on"] <= until_day.isoformat()]
        return rows

    def delete_expense(self, expense_id):
        """Soft-delete: the row stays as an audit trail."""
        with self.store.transaction():
            expense = self._require("expenses", expense_id,
                                    "expense")
            if expense.get("deleted_at"):
                raise NotFoundError(
                    f"expense {expense_id} not found")
            self.store.update("expenses", expense_id,
                              {"deleted_at": self._stamp()})
            return {"deleted_expense": expense_id}

    # --- payroll ------------------------------------------------------------------------
    def payroll(self, staff_id=None, since=None, until=None):
        """Hourly + piece + commission, shop currency only.

        Commission uses the rate snapshotted on each payment /
        refund row (legacy rows without a snapshot fall back to
        the member's current rate), so a raise never rewrites
        past payroll. Foreign-currency collections and piece
        bases are never mixed into shop-currency totals; they
        are reported separately per currency. Future-dated
        shifts/assignments/payments do not count until their
        date arrives, and soft-deleted shifts never count.
        """
        since_day = d.parse_date(since, "since", allow_empty=True)
        until_day = d.parse_date(until, "until", allow_empty=True)
        if since_day and until_day and until_day < since_day:
            raise ValidationError("until precedes since", "RANGE")
        shop_currency = self.store.settings()["currency"]
        effective_until = min(
            until_day or self.today(), self.today())

        def in_window(day_text):
            if not day_text:
                return False
            day = day_text[:10]
            if since_day and day < since_day.isoformat():
                return False
            if day > effective_until.isoformat():
                return False
            return True

        members = self.list_staff(include_inactive=True)
        if staff_id is not None:
            members = [self.get_staff(staff_id)]
        result = []
        for member in members:
            shifts = [s for s in self.store.all(
                "shifts", "staff_id = ?", (member["id"],))
                if not s.get("deleted_at")
                and in_window(s["starts_at"])]
            shift_minutes = sum(s["minutes"] for s in shifts)
            hourly_cents = sum(
                s["minutes"] * s["hourly_rate_cents"] // 60
                for s in shifts)
            done = [a for a in self.store.all(
                "assignments", "staff_id = ?", (member["id"],))
                if a["status"] == "done"
                and in_window(a["finished_at"])]
            bench_minutes = sum(a["minutes"] for a in done)
            piece_cents = 0
            foreign = {}

            def foreign_entry(currency):
                return foreign.setdefault(currency, {
                    "currency": currency,
                    "net_collected_cents": 0,
                    "commission_cents": 0,
                    "piece_cents": 0})

            for assignment in done:
                currency = assignment.get("currency") or ""
                if not currency:
                    job = self.store.get(
                        "jobs", assignment["job_id"])
                    currency = job["currency"] if job \
                        else shop_currency
                piece = d.percent_of(
                    assignment["piece_base_cents"],
                    assignment["piece_rate_bps"])
                if currency == shop_currency:
                    piece_cents += piece
                else:
                    foreign_entry(currency)["piece_cents"] += piece
            # Net collected grouped by (currency, snapshotted
            # commission rate); commission is computed per
            # group so each amount earns its own era's rate.
            groups = {}
            for payment in self.store.all(
                    "payments", "staff_id = ?", (member["id"],)):
                if payment["method"] in ("account", "gift_card") \
                        or payment["kind"] == "gift_card_sale" \
                        or not in_window(payment["paid_on"]):
                    continue
                bps = payment.get("commission_bps", -1)
                if bps is None or bps < 0:
                    bps = member["commission_bps"]
                key = (payment["currency"], bps)
                groups[key] = groups.get(key, 0) \
                    + payment["amount_cents"]
            for refund in self.store.all(
                    "refunds", "staff_id = ?", (member["id"],)):
                if refund["method"] in ("account", "gift_card") \
                        or not in_window(refund["refunded_on"]):
                    continue
                bps = refund.get("commission_bps", -1)
                if bps is None or bps < 0:
                    bps = member["commission_bps"]
                key = (refund["currency"], bps)
                groups[key] = groups.get(key, 0) \
                    - refund["amount_cents"]
            net_collected = 0
            commission_cents = 0
            for (currency, bps), net in groups.items():
                commission = d.percent_of(max(0, net), bps)
                if currency == shop_currency:
                    net_collected += net
                    commission_cents += commission
                else:
                    entry = foreign_entry(currency)
                    entry["net_collected_cents"] += net
                    entry["commission_cents"] += commission
            net_collected = max(0, net_collected)
            result.append({
                "staff_id": member["id"], "name": member["name"],
                "role": member["role"],
                "shifts": len(shifts),
                "shift_minutes": shift_minutes,
                "hourly_cents": hourly_cents,
                "assignments_done": len(done),
                "bench_minutes": bench_minutes,
                "piece_cents": piece_cents,
                "net_collected_cents": net_collected,
                "commission_cents": commission_cents,
                "foreign_currency": [foreign[key]
                                     for key in sorted(foreign)],
                "total_cents": hourly_cents + piece_cents
                + commission_cents,
            })
        return {"since": since_day.isoformat() if since_day else "",
                "until": until_day.isoformat() if until_day else "",
                "currency": shop_currency,
                "staff": result,
                "total_cents": sum(r["total_cents"] for r in result)}

    # --- customer statement ---------------------------------------------------------------
    def customer_statement(self, customer_id):
        customer = self.get_customer(customer_id)
        jobs = [self.job_detail(j["id"]) for j in self.store.all(
            "jobs", "customer_id = ?", (customer_id,),
            order="id DESC")]
        by_currency = {}
        for job in jobs:
            if job["status"] == "cancelled":
                continue
            entry = by_currency.setdefault(job["currency"], {
                "currency": job["currency"], "jobs": 0,
                "total_cents": 0, "paid_cents": 0,
                "refunded_cents": 0, "balance_cents": 0})
            entry["jobs"] += 1
            entry["total_cents"] += job["total_cents"]
            entry["paid_cents"] += job["paid_cents"]
            entry["refunded_cents"] += job["refunded_cents"]
            entry["balance_cents"] += job["balance_cents"]
        return {
            "customer": customer,
            "jobs": jobs,
            "payments": self.list_payments(customer_id=customer_id),
            "refunds": [r for r in self.store.all("refunds")
                        if r["customer_id"] == customer_id],
            "invoices": self.list_invoices(customer_id=customer_id),
            "gift_cards": self.list_gift_cards(
                customer_id=customer_id),
            "by_currency": by_currency,
            "account_balance_cents":
                customer["account_balance_cents"],
            "credit_limit_cents": customer["credit_limit_cents"],
        }
