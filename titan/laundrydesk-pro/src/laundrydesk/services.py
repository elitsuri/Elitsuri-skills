"""Business logic for LaundryDesk Pro.

Every public mutation runs inside one store transaction: either the
whole change is written atomically or nothing is. Money is integer
cents, weight integer grams, percentages basis points. Guarded state
machines (order pipeline, claims, deliveries, loads, packages,
invoices) reject skipped or illegal transitions with ConflictError;
bad input raises ValidationError; missing records NotFoundError.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import domain as d
from .errors import ConflictError, NotFoundError, ValidationError
from .io_csv import validate_backup_payload
from .store import Store


class LaundryService:
    def __init__(self, db_path="laundrydesk.json", clock=None):
        self.store = Store(db_path)
        # A structurally valid but semantically impossible database
        # (truncated records, negative balances, dangling references)
        # is refused up front with a clear error instead of crashing
        # later inside a report.
        try:
            validate_backup_payload(self.store.data)
        except ValidationError as exc:
            raise ValidationError(
                f"database file is semantically invalid: {exc}",
                "DB") from None
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def close(self):
        self.store.close()

    # -- time -----------------------------------------------------------
    def now(self):
        value = self._clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def _tz(self):
        name = self.store.settings().get("timezone", "")
        if not name:
            return datetime.now().astimezone().tzinfo
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)

    def today(self):
        return self.now().astimezone(self._tz()).date()

    def _timestamp(self, value, field="timestamp"):
        return d.parse_timestamp(value, field, tz=self._tz())

    def _stamp(self):
        return self.now().isoformat()

    # -- settings -------------------------------------------------------
    def settings(self):
        return self.store.settings()

    def update_settings(self, **values):
        cleaned = d.validate_settings(values)
        with self.store.transaction():
            for key, value in cleaned.items():
                self.store.set_setting(key, value)
        return self.settings()

    def _setting_int(self, key):
        return int(self.store.settings()[key])

    # -- generic helpers --------------------------------------------------
    def _require(self, collection, row_id, label):
        d.require_int(row_id, f"{label}_id", 1)
        row = self.store.get(collection, row_id)
        if row is None:
            raise NotFoundError(f"{label} {row_id} does not exist")
        return row

    def get_customer(self, customer_id):
        return self._require("customers", customer_id, "customer")

    def get_price_item(self, price_item_id):
        return self._require("price_items", price_item_id, "price item")

    def get_machine(self, machine_id):
        return self._require("machines", machine_id, "machine")

    def get_staff(self, staff_id):
        return self._require("staff", staff_id, "staff")

    def get_garment(self, garment_id):
        return self._require("garments", garment_id, "garment")

    def get_load(self, load_id):
        return self._require("loads", load_id, "load")

    def get_package(self, package_id):
        return self._require("packages", package_id, "package")

    def get_claim(self, claim_id):
        return self._require("claims", claim_id, "claim")

    def get_delivery(self, delivery_id):
        return self._require("deliveries", delivery_id, "delivery")

    def get_invoice(self, invoice_id):
        return self._require("invoices", invoice_id, "invoice")

    def get_inventory_item(self, item_id):
        return self._require("inventory", item_id, "inventory item")

    @staticmethod
    def _check_changes(changes, allowed, label):
        unknown = set(changes) - set(allowed)
        if unknown:
            raise ValidationError(
                f"unknown {label} fields: {', '.join(sorted(unknown))}",
                "FIELD")
        if not changes:
            raise ValidationError(f"no {label} changes given", "REQUIRED")

    # -- customers --------------------------------------------------------
    def add_customer(self, name, phone="", email="", address="",
                     zone="", starch="none", fragrance="scented",
                     allergy_notes="", preferences="", credit_limit_cents=0,
                     notes=""):
        name = d.require_text(name, "name", 200)
        phone = d.optional_phone(phone)
        email = d.optional_email(email)
        if not phone and not email:
            raise ValidationError(
                "customer needs a phone number or an email address",
                "REQUIRED")
        values = {
            "name": name, "phone": phone, "email": email,
            "address": d.optional_text(address, "address", 500),
            "zone": d.require_choice(zone, "zone", d.ZONES),
            "starch": d.require_choice(starch, "starch", d.STARCH_LEVELS),
            "fragrance": d.require_choice(fragrance, "fragrance",
                                          d.FRAGRANCE_PREFS),
            "allergy_notes": d.optional_text(allergy_notes,
                                             "allergy_notes"),
            "preferences": d.optional_text(preferences, "preferences"),
            "credit_limit_cents": d.require_money(
                credit_limit_cents, "credit_limit_cents"),
            "account_balance_cents": 0,
            "loyalty_points": 0,
            "notes": d.optional_text(notes, "notes"),
            "active": True, "created_at": self._stamp(),
        }
        with self.store.transaction():
            self._check_customer_unique(email, phone)
            return self.store.insert("customers", values)

    def _check_customer_unique(self, email, phone, exclude_id=None):
        for other in self.store.all("customers"):
            if not other.get("active", True) or other["id"] == exclude_id:
                continue
            if email and other.get("email", "").lower() == email.lower():
                raise ConflictError(
                    f"another active customer already uses email {email}",
                    "DUPLICATE")
            if phone and d.normalize_phone(other.get("phone", "")) \
                    == d.normalize_phone(phone):
                raise ConflictError(
                    f"another active customer already uses phone {phone}",
                    "DUPLICATE")

    def update_customer(self, customer_id, **changes):
        allowed = ("name", "phone", "email", "address", "zone", "starch",
                   "fragrance", "allergy_notes", "preferences",
                   "credit_limit_cents", "notes")
        self._check_changes(changes, allowed, "customer")
        with self.store.transaction():
            customer = self.get_customer(customer_id)
            cleaned = {}
            for key, value in changes.items():
                if key == "name":
                    cleaned[key] = d.require_text(value, "name", 200)
                elif key == "phone":
                    cleaned[key] = d.optional_phone(value)
                elif key == "email":
                    cleaned[key] = d.optional_email(value)
                elif key == "zone":
                    cleaned[key] = d.require_choice(value, "zone", d.ZONES)
                elif key == "starch":
                    cleaned[key] = d.require_choice(value, "starch",
                                                    d.STARCH_LEVELS)
                elif key == "fragrance":
                    cleaned[key] = d.require_choice(
                        value, "fragrance", d.FRAGRANCE_PREFS)
                elif key == "credit_limit_cents":
                    cleaned[key] = d.require_money(value, key)
                    if cleaned[key] < customer["account_balance_cents"]:
                        raise ConflictError(
                            "credit limit cannot be below the current "
                            "account balance", "CREDIT")
                else:
                    cleaned[key] = d.optional_text(value, key, 500)
            merged = {**customer, **cleaned}
            if not merged["phone"] and not merged["email"]:
                raise ValidationError(
                    "customer needs a phone number or an email address",
                    "REQUIRED")
            self._check_customer_unique(merged["email"], merged["phone"],
                                        exclude_id=customer_id)
            return self.store.update("customers", customer_id, cleaned)

    def deactivate_customer(self, customer_id):
        with self.store.transaction():
            customer = self.get_customer(customer_id)
            if customer["account_balance_cents"] > 0:
                raise ConflictError(
                    "customer still owes an account balance", "BALANCE")
            open_orders = [o for o in self.store.all("orders")
                           if o["customer_id"] == customer_id
                           and o["status"] in d.ACTIVE_ORDER_STATUSES]
            if open_orders:
                raise ConflictError(
                    "customer has orders still in the shop", "OPEN")
            return self.store.update("customers", customer_id,
                                     {"active": False})

    def list_customers(self, include_inactive=False, search=""):
        rows = self.store.all("customers")
        if not include_inactive:
            rows = [r for r in rows if r.get("active", True)]
        if search:
            needle = str(search).lower()
            rows = [r for r in rows
                    if needle in r["name"].lower()
                    or needle in r.get("phone", "")
                    or needle in r.get("email", "").lower()]
        return rows

    def adjust_loyalty(self, customer_id, points_delta, reason=""):
        """Manual loyalty adjustment; balance can never go negative."""
        d.require_int(points_delta, "points_delta", -1000000, 1000000)
        if points_delta == 0:
            raise ValidationError("points_delta must not be zero",
                                  "RANGE")
        with self.store.transaction():
            customer = self.get_customer(customer_id)
            new_balance = customer["loyalty_points"] + points_delta
            if new_balance < 0:
                raise ConflictError(
                    "loyalty balance cannot go negative", "LOYALTY")
            self.store.update("customers", customer_id,
                              {"loyalty_points": new_balance})
            self.store.insert("loyalty_ledger", {
                "customer_id": customer_id, "order_id": None,
                "points_delta": points_delta,
                "balance_after": new_balance, "kind": "adjustment",
                "reason": d.optional_text(reason, "reason"),
                "created_at": self._stamp()})
            return self.get_customer(customer_id)

    # -- price list ---------------------------------------------------------
    def add_price_item(self, code, name, service_type, price_cents,
                       garment_type="", unit="item",
                       min_charge_cents=0, turnaround_hours=48,
                       notes=""):
        code = d.validate_code(code)
        if garment_type:
            d.require_choice(garment_type, "garment_type",
                             d.GARMENT_TYPES)
        values = {
            "code": code,
            "name": d.require_text(name, "name", 200),
            "service_type": d.require_choice(service_type, "service_type",
                                             d.SERVICE_TYPES),
            "garment_type": garment_type or "",
            "unit": d.require_choice(unit, "unit", d.PRICE_UNITS),
            "price_cents": d.require_money(price_cents, "price_cents", 1),
            "min_charge_cents": d.require_money(min_charge_cents,
                                                "min_charge_cents"),
            "turnaround_hours": d.require_int(turnaround_hours,
                                              "turnaround_hours", 1, 720),
            "notes": d.optional_text(notes, "notes"),
            "active": True, "created_at": self._stamp(),
        }
        if values["unit"] == "item" and values["min_charge_cents"]:
            raise ValidationError(
                "min_charge_cents only applies to per-kg pricing",
                "PRICE")
        with self.store.transaction():
            for other in self.store.all("price_items"):
                if other["code"].lower() == code.lower():
                    raise ConflictError(
                        f"price code {code} already exists", "DUPLICATE")
            return self.store.insert("price_items", values)

    def update_price_item(self, price_item_id, **changes):
        allowed = ("name", "price_cents", "min_charge_cents",
                   "turnaround_hours", "notes", "active")
        self._check_changes(changes, allowed, "price item")
        with self.store.transaction():
            item = self.get_price_item(price_item_id)
            cleaned = {}
            for key, value in changes.items():
                if key == "name":
                    cleaned[key] = d.require_text(value, "name", 200)
                elif key in ("price_cents", "min_charge_cents"):
                    cleaned[key] = d.require_money(
                        value, key, 1 if key == "price_cents" else 0)
                elif key == "turnaround_hours":
                    cleaned[key] = d.require_int(value, key, 1, 720)
                elif key == "active":
                    cleaned[key] = d.require_bool(value, key)
                else:
                    cleaned[key] = d.optional_text(value, key)
            merged = {**item, **cleaned}
            if merged["unit"] == "item" and merged["min_charge_cents"]:
                raise ValidationError(
                    "min_charge_cents only applies to per-kg pricing",
                    "PRICE")
            return self.store.update("price_items", price_item_id, cleaned)

    def list_price_items(self, service_type=None, include_inactive=False):
        rows = self.store.all("price_items")
        if service_type:
            d.require_choice(service_type, "service_type", d.SERVICE_TYPES)
            rows = [r for r in rows if r["service_type"] == service_type]
        if not include_inactive:
            rows = [r for r in rows if r.get("active", True)]
        return rows

    def find_price(self, service_type, garment_type=""):
        """Best active price: exact garment match beats generic."""
        candidates = [p for p in self.list_price_items(service_type)
                      if p["garment_type"] in ("", garment_type)]
        if not candidates:
            return None
        candidates.sort(key=lambda p: (p["garment_type"] == "",
                                       p["id"]))
        return candidates[0]

    # -- orders & garments ------------------------------------------------
    def _price_garment_line(self, spec):
        """Validate one intake line and price it. Returns garment dict
        (without id/order_id) plus the price item used, if any."""
        if not isinstance(spec, dict):
            raise ValidationError("each garment line must be an object",
                                  "TYPE")
        allowed = {"garment_type", "service_type", "quantity",
                   "weight_grams", "color_group", "fabric", "color",
                   "care_instructions", "damage_notes", "stain_notes",
                   "delicate", "delicate_ack", "tag_code",
                   "price_item_id", "unit_price_cents"}
        unknown = set(spec) - allowed
        if unknown:
            raise ValidationError(
                f"unknown garment fields: {', '.join(sorted(unknown))}",
                "FIELD")
        garment_type = d.require_choice(
            spec.get("garment_type", "other"), "garment_type",
            d.GARMENT_TYPES)
        service_type = d.require_choice(
            spec.get("service_type", "wash"), "service_type",
            d.SERVICE_TYPES)
        quantity = d.require_int(spec.get("quantity", 1), "quantity",
                                 1, 1000)
        weight = d.require_int(spec.get("weight_grams", 0),
                               "weight_grams", 0, d.MAX_WEIGHT_GRAMS)
        fabric = d.require_choice(spec.get("fabric", "other"), "fabric",
                                  d.FABRICS)
        # Delicate is derived from fabric/service and can only be
        # added to, never overridden off: silk with delicate=False
        # still needs the signed acknowledgment.
        derived_delicate = (fabric in d.DELICATE_FABRICS
                            or service_type == "leather-special")
        delicate = spec.get("delicate", derived_delicate)
        d.require_bool(delicate, "delicate")
        delicate = delicate or derived_delicate
        delicate_ack = spec.get("delicate_ack", False)
        d.require_bool(delicate_ack, "delicate_ack")
        damage_notes = d.optional_text(spec.get("damage_notes", ""),
                                       "damage_notes")
        if delicate and not delicate_ack:
            raise ValidationError(
                "delicate items need the customer's signed "
                "acknowledgment (delicate_ack) before intake",
                "ACK_REQUIRED")
        price_item = None
        if spec.get("price_item_id") is not None:
            price_item = self.get_price_item(spec["price_item_id"])
            if not price_item.get("active", True):
                raise ConflictError("price item is inactive", "INACTIVE")
            if price_item["service_type"] != service_type:
                raise ValidationError(
                    "price item service does not match the garment "
                    "service", "PRICE")
            if (price_item["garment_type"]
                    and price_item["garment_type"] != garment_type):
                raise ValidationError(
                    "price item is for a different garment type",
                    "PRICE")
        elif spec.get("unit_price_cents") is None:
            price_item = self.find_price(service_type, garment_type)
            if price_item is None:
                raise ValidationError(
                    f"no active price for {service_type}/{garment_type}; "
                    f"add a price item or pass unit_price_cents",
                    "PRICE")
        if price_item is not None:
            unit_price = price_item["price_cents"]
            if price_item["unit"] == "kg":
                if weight < 1:
                    raise ValidationError(
                        "per-kg service needs weight_grams", "WEIGHT")
                line_total = d.weight_charge_cents(
                    weight, unit_price, price_item["min_charge_cents"])
            else:
                line_total = unit_price * quantity
        else:
            unit_price = d.require_money(spec["unit_price_cents"],
                                         "unit_price_cents", 1)
            line_total = unit_price * quantity
        if line_total > d.MAX_MONEY_CENTS:
            raise ValidationError(
                "garment line total exceeds the maximum amount",
                "RANGE")
        tag_code = spec.get("tag_code") or ""
        if tag_code:
            tag_code = d.validate_tag_code(tag_code)
        return {
            "tag_code": tag_code,
            "garment_type": garment_type, "service_type": service_type,
            "quantity": quantity, "weight_grams": weight,
            "color_group": d.require_choice(
                spec.get("color_group", "mixed"), "color_group",
                d.COLOR_GROUPS),
            "fabric": fabric,
            "color": d.optional_text(spec.get("color", ""), "color", 100),
            "care_instructions": d.optional_text(
                spec.get("care_instructions", ""), "care_instructions"),
            "damage_notes": damage_notes,
            "stain_notes": d.optional_text(spec.get("stain_notes", ""),
                                           "stain_notes"),
            "delicate": delicate, "delicate_ack": delicate_ack,
            "price_item_id": price_item["id"] if price_item else None,
            "unit_price_cents": unit_price,
            "line_total_cents": line_total,
            "status": "received", "load_id": None,
            "picked_up_at": "", "rewash_count": 0,
        }

    def create_order(self, customer_id, garments, rush="standard",
                     promised_at=None, discount_bps=0, discount_cents=0,
                     delivery_requested=False, pickup_requested=False,
                     notes=""):
        d.require_choice(rush, "rush", d.RUSH_LEVELS)
        d.require_int(discount_bps, "discount_bps", 0, 10000)
        d.require_money(discount_cents, "discount_cents")
        d.require_bool(delivery_requested, "delivery_requested")
        d.require_bool(pickup_requested, "pickup_requested")
        if not isinstance(garments, (list, tuple)) or not garments:
            raise ValidationError(
                "an order needs at least one garment line", "REQUIRED")
        if len(garments) > 500:
            raise ValidationError("too many garment lines (max 500)",
                                  "RANGE")
        with self.store.transaction():
            customer = self.get_customer(customer_id)
            if not customer.get("active", True):
                raise ConflictError("customer is inactive", "INACTIVE")
            lines = [self._price_garment_line(spec) for spec in garments]
            # Tag uniqueness: within the order and against every tag
            # ever issued (tags are never reused, even after disposal).
            existing_tags = {g["tag_code"].lower()
                             for g in self.store.all("garments")}
            seen = set()
            for line in lines:
                tag = line["tag_code"]
                if tag:
                    if tag.lower() in existing_tags or tag.lower() in seen:
                        raise ConflictError(
                            f"tag {tag} is already in use", "DUPLICATE")
                    seen.add(tag.lower())
            subtotal = sum(line["line_total_cents"] for line in lines)
            surcharge = d.bps_of(subtotal, d.RUSH_SURCHARGE_BPS[rush])
            discount = discount_cents + d.bps_of(subtotal + surcharge,
                                                 discount_bps)
            if discount > subtotal + surcharge:
                raise ValidationError(
                    "discount cannot exceed the order amount", "DISCOUNT")
            delivery_fee = 0
            if delivery_requested:
                if not customer["address"]:
                    raise ValidationError(
                        "delivery requested but the customer has no "
                        "delivery address", "ADDRESS")
                if subtotal < self._setting_int(
                        "delivery_free_threshold_cents"):
                    delivery_fee = self._setting_int("delivery_fee_cents")
            total = subtotal + surcharge - discount + delivery_fee
            if subtotal > d.MAX_MONEY_CENTS \
                    or total > d.MAX_MONEY_CENTS:
                raise ValidationError(
                    "order total exceeds the maximum amount", "RANGE")
            intake = self.now()
            if promised_at is not None:
                promised = self._timestamp(promised_at, "promised_at")
                if promised < intake:
                    raise ValidationError(
                        "promised_at cannot be before intake", "DATE")
            else:
                hours = d.RUSH_TURNAROUND_HOURS[rush]
                for line in lines:
                    if line["price_item_id"]:
                        item = self.get_price_item(line["price_item_id"])
                        if rush == "standard":
                            hours = max(hours, item["turnaround_hours"])
                promised = intake + timedelta(hours=hours)
            ticket = self.store.next_counter("ticket")
            order = self.store.insert("orders", {
                "ticket_number": f"T-{ticket:06d}",
                "customer_id": customer_id, "status": "intake",
                "rush": rush, "intake_at": intake.isoformat(),
                "promised_at": promised.isoformat(), "ready_at": "",
                "completed_at": "", "cancelled_at": "",
                "subtotal_cents": subtotal,
                "surcharge_cents": surcharge,
                "discount_cents": discount,
                "delivery_fee_cents": delivery_fee,
                "storage_fee_cents": 0, "total_cents": total,
                "delivery_requested": delivery_requested,
                "pickup_requested": pickup_requested,
                "rewash_count": 0, "qc_passed": False,
                "loyalty_earned": 0, "loyalty_redeemed_cents": 0,
                "package_applied_cents": 0,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp(),
            })
            for line in lines:
                if not line["tag_code"]:
                    # Auto tags are checked against every existing
                    # tag, exactly like explicit ones.
                    while True:
                        seq = self.store.next_counter("tag")
                        candidate = f"LD-{seq:06d}"
                        if candidate.lower() not in existing_tags \
                                and candidate.lower() not in seen:
                            break
                    line["tag_code"] = candidate
                    seen.add(candidate.lower())
                line["order_id"] = order["id"]
                self.store.insert("garments", line)
            return self.get_order(order["id"])

    def order_garments(self, order_id):
        return [g for g in self.store.all("garments")
                if g["order_id"] == order_id]

    def order_paid_cents(self, order_id):
        return sum(p["amount_cents"] for p in self.store.all("payments")
                   if p.get("order_id") == order_id
                   and p["kind"] in ("order", "deposit"))

    def order_refunded_cents(self, order_id):
        return sum(r["amount_cents"] for r in self.store.all("refunds")
                   if r.get("order_id") == order_id)

    def order_balance_due(self, order):
        """What the customer still owes on this order (never < 0 by
        construction: payments/package/loyalty are capped at due).

        On a completed (picked-up/delivered) order a refund is money
        handed back, not a re-bill: it does not reopen a balance on
        a terminal order whose garments have already left.
        """
        refunded = self.order_refunded_cents(order["id"])
        if order["status"] in ("picked-up", "delivered"):
            refunded = 0
        settled = (self.order_paid_cents(order["id"])
                   - refunded
                   + order.get("package_applied_cents", 0)
                   + order.get("loyalty_redeemed_cents", 0))
        return (order["total_cents"] + order.get("storage_fee_cents", 0)
                - settled)

    def get_order(self, order_id):
        order = self._require("orders", order_id, "order")
        order["garments"] = self.order_garments(order_id)
        order["paid_cents"] = self.order_paid_cents(order_id)
        order["refunded_cents"] = self.order_refunded_cents(order_id)
        order["balance_due_cents"] = self.order_balance_due(order)
        order["is_overdue"] = self._order_overdue(order, self.now())
        order["outstanding_garment_ids"] = [
            g["id"] for g in order["garments"]
            if g["status"] in ("ready", "received", "in-process",
                               "damaged")]
        return order

    def _order_overdue(self, order, at):
        if order["status"] in d.TERMINAL_ORDER_STATUSES:
            return False
        if order["status"] == "ready":
            return False
        return at > d.parse_timestamp(order["promised_at"])

    def list_orders(self, status=None, customer_id=None,
                    overdue_only=False):
        rows = self.store.all("orders")
        if status:
            d.require_choice(status, "status", d.ORDER_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if customer_id is not None:
            d.require_int(customer_id, "customer_id", 1)
            rows = [r for r in rows if r["customer_id"] == customer_id]
        now = self.now()
        for row in rows:
            row["balance_due_cents"] = self.order_balance_due(row)
            row["is_overdue"] = self._order_overdue(row, now)
            row["garment_count"] = sum(
                g["quantity"] for g in self.order_garments(row["id"]))
        if overdue_only:
            rows = [r for r in rows if r["is_overdue"]]
        return rows

    def find_by_tag(self, tag_code):
        tag_code = d.validate_tag_code(tag_code)
        for garment in self.store.all("garments"):
            if garment["tag_code"].lower() == tag_code.lower():
                garment["order"] = self.get_order(garment["order_id"])
                return garment
        raise NotFoundError(f"tag {tag_code} does not exist")

    def list_garments(self, order_id=None, status=None):
        rows = self.store.all("garments")
        if order_id is not None:
            d.require_int(order_id, "order_id", 1)
            rows = [r for r in rows if r["order_id"] == order_id]
        if status:
            d.require_choice(status, "status", d.GARMENT_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        return rows

    def advance_order(self, order_id, to_status=None):
        """Move one step along the pipeline (no skipping).

        quality-check -> ready requires a recorded QC pass for the
        current cycle; ready -> picked-up/delivered goes through
        pickup_order/deliver_order so garments are accounted for.
        """
        with self.store.transaction():
            order = self._require("orders", order_id, "order")
            current = order["status"]
            allowed = d.ORDER_TRANSITIONS[current]
            if to_status is None:
                forward = [s for s in allowed
                           if s not in ("cancelled", "disposed",
                                         "picked-up", "delivered")
                           and not (current == "quality-check"
                                    and s == "cleaning")]
                if not forward:
                    raise ConflictError(
                        f"order in status {current} cannot advance; "
                        f"use pickup/deliver/cancel explicitly",
                        "STATE")
                to_status = forward[0]
            d.require_choice(to_status, "to_status", d.ORDER_STATUSES)
            if to_status not in allowed:
                raise ConflictError(
                    f"order cannot move from {current} to {to_status}; "
                    f"allowed: {', '.join(allowed) or 'none'}", "STATE")
            if to_status in ("picked-up", "delivered"):
                raise ConflictError(
                    "use pickup_order / deliver_order so every garment "
                    "is accounted for", "STATE")
            if to_status == "cancelled":
                return self._cancel_order(order)
            if to_status == "disposed":
                raise ConflictError(
                    "use dispose_unclaimed for the unclaimed-items "
                    "policy checks", "STATE")
            if current == "quality-check" and to_status == "cleaning":
                raise ConflictError(
                    "rewash must be recorded through record_qc(fail)",
                    "STATE")
            if current == "quality-check" and to_status == "ready" \
                    and not order["qc_passed"]:
                raise ConflictError(
                    "quality check has not passed; record QC first",
                    "QC")
            if to_status == "cleaning":
                # Entering cleaning from sorting starts a fresh QC cycle.
                self.store.update("orders", order_id,
                                  {"qc_passed": False})
            if to_status == "ready":
                return self._mark_ready(order)
            self.store.update("orders", order_id, {"status": to_status})
            for garment in self.order_garments(order_id):
                if garment["status"] in ("received", "in-process"):
                    self.store.update("garments", garment["id"],
                                      {"status": "in-process"})
            return self.get_order(order_id)

    def _mark_ready(self, order):
        now = self.now()
        self.store.update("orders", order["id"], {
            "status": "ready", "ready_at": now.isoformat(),
            "qc_passed": True})
        for garment in self.order_garments(order["id"]):
            if garment["status"] in ("received", "in-process"):
                self.store.update("garments", garment["id"],
                                  {"status": "ready"})
        return self.get_order(order["id"])

    def _record_payout(self, customer_id, kind, reference_id,
                       amount_cents, method, reason=""):
        """Record money leaving the till that is not an order refund
        (package refunds, claim compensation) so end-of-day cash
        reconciliation sees every cash-out."""
        return self.store.insert("payouts", {
            "customer_id": customer_id, "kind": kind,
            "reference_id": reference_id,
            "amount_cents": amount_cents, "method": method,
            "reason": d.optional_text(reason, "reason"),
            "created_at": self._stamp()})

    def list_payouts(self, customer_id=None, kind=None):
        rows = self.store.all("payouts")
        if customer_id is not None:
            rows = [r for r in rows if r["customer_id"] == customer_id]
        if kind:
            d.require_choice(kind, "kind", d.PAYOUT_KINDS)
            rows = [r for r in rows if r["kind"] == kind]
        return rows

    def _reverse_package_credit(self, order, amount_cents=None,
                                method="cash"):
        """Give package credit spent on an order back to the pack
        (or pay it out pro-rata if the pack is cancelled/expired).
        Returns the credit reversed."""
        order = self._require("orders", order["id"], "order")
        remaining = (order["package_applied_cents"]
                     if amount_cents is None else amount_cents)
        if remaining <= 0:
            return 0
        spent = {}
        reversed_already = {}
        for entry in self.store.all("package_ledger"):
            if entry.get("order_id") != order["id"]:
                continue
            if entry["kind"] == "spend":
                spent[entry["package_id"]] = (
                    spent.get(entry["package_id"], 0)
                    - entry["delta_cents"])
            elif entry["kind"] == "spend-reversal":
                reversed_already[entry["package_id"]] = (
                    reversed_already.get(entry["package_id"], 0)
                    + entry["delta_cents"])
        total_reversed = 0
        for package_id in sorted(spent, reverse=True):
            if remaining <= 0:
                break
            net = spent[package_id] - reversed_already.get(
                package_id, 0)
            give_back = min(net, remaining)
            if give_back <= 0:
                continue
            package = self.get_package(package_id)
            if package["status"] in ("active", "exhausted") \
                    and not self._package_expired(package):
                new_balance = package["balance_cents"] + give_back
                self.store.update("packages", package_id, {
                    "balance_cents": new_balance, "status": "active"})
                balance_after = new_balance
            else:
                # Pack is gone; pay the credit out pro-rata to what
                # was actually paid for it, as a recorded payout.
                # Ledger: reversal in, then payout out, so the
                # running balance stays truthful.
                balance_after = package["balance_cents"] + give_back
                payout = d.div_round_half_up(
                    package["price_paid_cents"] * give_back,
                    package["face_value_cents"])
                if payout > 0:
                    self._record_payout(
                        order["customer_id"], "package-refund",
                        package_id, payout, method,
                        reason="package credit returned on order "
                               "cancellation")
            self.store.insert("package_ledger", {
                "package_id": package_id, "order_id": order["id"],
                "delta_cents": give_back,
                "balance_after_cents": balance_after,
                "kind": "spend-reversal", "idempotency_key": "",
                "created_at": self._stamp()})
            if package["status"] not in ("active", "exhausted") \
                    or self._package_expired(package):
                self.store.insert("package_ledger", {
                    "package_id": package_id, "order_id": order["id"],
                    "delta_cents": -give_back,
                    "balance_after_cents": package["balance_cents"],
                    "kind": "cancel", "idempotency_key": "",
                    "created_at": self._stamp()})
            remaining -= give_back
            total_reversed += give_back
        if total_reversed:
            fresh = self._require("orders", order["id"], "order")
            self.store.update("orders", order["id"], {
                "package_applied_cents":
                    fresh["package_applied_cents"] - total_reversed})
        return total_reversed

    def _reverse_loyalty_redemption(self, order, amount_cents=None):
        """Return loyalty points redeemed on an order. Returns the
        redeemed cents reversed."""
        order = self._require("orders", order["id"], "order")
        if order["loyalty_redeemed_cents"] <= 0:
            return 0
        net_points = 0
        for entry in self.store.all("loyalty_ledger"):
            if entry.get("order_id") != order["id"]:
                continue
            if entry["kind"] == "redeem":
                net_points -= entry["points_delta"]
            elif entry["kind"] == "redeem-reversal":
                net_points -= entry["points_delta"]
        if net_points <= 0:
            return 0
        value = self._setting_int("loyalty_point_value_cents")
        if amount_cents is None:
            points = net_points
            cents = order["loyalty_redeemed_cents"]
        else:
            if value <= 0:
                return 0
            points = min(net_points, -(-amount_cents // value))
            cents = min(amount_cents, points * value,
                        order["loyalty_redeemed_cents"])
        customer = self.get_customer(order["customer_id"])
        balance = customer["loyalty_points"] + points
        self.store.update("customers", customer["id"],
                          {"loyalty_points": balance})
        self.store.insert("loyalty_ledger", {
            "customer_id": customer["id"], "order_id": order["id"],
            "points_delta": points, "balance_after": balance,
            "kind": "redeem-reversal",
            "reason": "redemption returned",
            "created_at": self._stamp()})
        fresh = self._require("orders", order["id"], "order")
        self.store.update("orders", order["id"], {
            "loyalty_redeemed_cents":
                fresh["loyalty_redeemed_cents"] - cents})
        return cents

    def _credit_excess(self, order_id, method="cash"):
        """After a charge is removed (e.g. a cancelled delivery
        fee), hand back any over-settlement so the balance due
        never goes negative: package credit first, then loyalty,
        then account-charge reversal, then a cash refund."""
        order = self._require("orders", order_id, "order")
        excess = -self.order_balance_due(order)
        if excess <= 0:
            return
        excess -= self._reverse_package_credit(
            order, amount_cents=excess, method=method)
        if excess > 0:
            excess -= self._reverse_loyalty_redemption(
                order, amount_cents=excess)
        if excess > 0:
            account_paid = sum(
                p["amount_cents"] for p in self.store.all("payments")
                if p.get("order_id") == order_id
                and p["kind"] in ("order", "deposit")
                and p["method"] == "account")
            account_refunded = sum(
                r["amount_cents"] for r in self.store.all("refunds")
                if r.get("order_id") == order_id
                and r["method"] == "account")
            give = min(excess, account_paid - account_refunded)
            if give > 0:
                customer = self.get_customer(order["customer_id"])
                self.store.update("customers", customer["id"], {
                    "account_balance_cents": max(
                        0, customer["account_balance_cents"] - give)})
                self.store.insert("refunds", {
                    "order_id": order_id,
                    "customer_id": order["customer_id"],
                    "amount_cents": give, "method": "account",
                    "reason": "charge removed",
                    "created_at": self._stamp()})
                excess -= give
        if excess > 0:
            collected = sum(
                p["amount_cents"] for p in self.store.all("payments")
                if p.get("order_id") == order_id
                and p["kind"] in ("order", "deposit")
                and p["method"] != "account")
            refunded = sum(
                r["amount_cents"] for r in self.store.all("refunds")
                if r.get("order_id") == order_id
                and r["method"] != "account")
            give = min(excess, collected - refunded)
            if give > 0:
                self.store.insert("refunds", {
                    "order_id": order_id,
                    "customer_id": order["customer_id"],
                    "amount_cents": give, "method": method,
                    "reason": "charge removed",
                    "created_at": self._stamp()})
                excess -= give
        if excess > 0:
            raise ConflictError(
                "removing this charge would leave the order "
                "over-settled; refund the customer first", "BALANCE")

    def _cancel_order(self, order):
        if order["status"] not in ("intake", "sorting"):
            raise ConflictError(
                "only intake/sorting orders can be cancelled; "
                "cleaning has already started", "STATE")
        # Prepaid credit and loyalty points spent on a cancelled
        # order go back to the customer; a cash deposit stays
        # refundable through add_refund.
        self._reverse_package_credit(order)
        self._reverse_loyalty_redemption(order)
        # Scheduled stops are cancelled and their fees removed.
        fee_reversed = 0
        for stop in self.store.all("deliveries"):
            if stop["order_id"] == order["id"] and stop["status"] in (
                    "scheduled", "en-route", "failed"):
                self.store.update("deliveries", stop["id"],
                                  {"status": "cancelled"})
                fee_reversed += stop["fee_cents"]
        if fee_reversed:
            fresh = self._require("orders", order["id"], "order")
            self.store.update("orders", order["id"], {
                "delivery_fee_cents": max(
                    0, fresh["delivery_fee_cents"] - fee_reversed),
                "total_cents": fresh["total_cents"] - fee_reversed})
            self._credit_excess(order["id"])
        # An open invoice for a cancelled order is voided.
        for invoice in self.store.all("invoices"):
            if invoice["order_id"] == order["id"] \
                    and invoice["status"] == "open":
                self.store.update("invoices", invoice["id"],
                                  {"status": "void"})
        self.store.update("orders", order["id"], {
            "status": "cancelled",
            "cancelled_at": self.now().isoformat()})
        for garment in self.order_garments(order["id"]):
            if garment["status"] in ("received", "in-process"):
                self.store.update("garments", garment["id"],
                                  {"status": "returned"})
        # Free any planned loads holding these garments; a running
        # load must finish (or be cancelled) first.
        for load in self.store.all("loads"):
            if load["status"] in ("planned", "running"):
                ids = [g for g in load["garment_ids"]
                       if self.get_garment(g)["order_id"] != order["id"]]
                if len(ids) != len(load["garment_ids"]):
                    if load["status"] == "running":
                        raise ConflictError(
                            "order has garments in a running load; "
                            "complete or cancel the load first",
                            "STATE")
                    self.store.update("loads", load["id"],
                                      {"garment_ids": ids})
        for garment in self.order_garments(order["id"]):
            if garment.get("load_id") is not None:
                self.store.update("garments", garment["id"],
                                  {"load_id": None})
        return self.get_order(order["id"])

    def cancel_order(self, order_id):
        with self.store.transaction():
            order = self._require("orders", order_id, "order")
            return self._cancel_order(order)

    def record_qc(self, order_id, result, garment_ids=None, notes="",
                  staff_id=None):
        """Quality check. Pass -> ready. Fail -> free rewash loop back
        to cleaning (no extra charge, rewash counters incremented)."""
        d.require_choice(result, "result", d.QC_RESULTS)
        with self.store.transaction():
            order = self._require("orders", order_id, "order")
            if order["status"] != "quality-check":
                raise ConflictError(
                    f"QC can only be recorded in quality-check, order "
                    f"is {order['status']}", "STATE")
            if staff_id is not None:
                self.get_staff(staff_id)
            garments = self.order_garments(order_id)
            checkable = [g for g in garments
                         if g["status"] in ("received", "in-process")]
            if garment_ids:
                if not isinstance(garment_ids, (list, tuple)):
                    raise ValidationError(
                        "garment_ids must be a list", "TYPE")
                if len(set(garment_ids)) != len(garment_ids):
                    raise ValidationError("duplicate garment_ids",
                                          "DUPLICATE")
                known = {g["id"] for g in garments}
                for gid in garment_ids:
                    d.require_int(gid, "garment_id", 1)
                    if gid not in known:
                        raise ValidationError(
                            f"garment {gid} is not on this order",
                            "REFERENCE")
                checked = [g for g in garments if g["id"] in garment_ids]
                for garment in checked:
                    if garment["status"] not in ("received",
                                                 "in-process"):
                        raise ConflictError(
                            f"garment {garment['id']} is "
                            f"{garment['status']} and cannot be "
                            f"quality-checked", "QC")
                # A pass readies the whole order, so it must cover
                # every garment still in the pipeline; unchecked
                # garments must never become ready by omission.
                if result == "pass" and {g["id"] for g in checked} \
                        != {g["id"] for g in checkable}:
                    raise ConflictError(
                        "QC pass must cover every garment on the "
                        "order; a subset pass cannot ready unchecked "
                        "garments", "QC")
            else:
                checked = checkable
            if not checked:
                raise ConflictError("no garments left to check", "QC")
            record = self.store.insert("qc_records", {
                "order_id": order_id, "result": result,
                "garment_ids": [g["id"] for g in checked],
                "staff_id": staff_id,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            if result == "pass":
                self.store.update("orders", order_id,
                                  {"qc_passed": True})
                ready = self._mark_ready(
                    self._require("orders", order_id, "order"))
                ready["qc_record"] = record
                return ready
            # Fail: free rewash.
            self.store.update("orders", order_id, {
                "status": "cleaning", "qc_passed": False,
                "rewash_count": order["rewash_count"] + 1})
            for garment in checked:
                self.store.update("garments", garment["id"], {
                    "status": "in-process",
                    "rewash_count": garment["rewash_count"] + 1})
            failed = self.get_order(order_id)
            failed["qc_record"] = record
            return failed

    def list_qc_records(self, order_id=None):
        rows = self.store.all("qc_records")
        if order_id is not None:
            rows = [r for r in rows if r["order_id"] == order_id]
        return rows

    def _finish_order_if_all_out(self, order, via):
        garments = self.order_garments(order["id"])
        # A damaged garment is still in the shop and outstanding
        # until the customer takes it back; lost/disposed/returned
        # garments are out.
        outstanding = [g for g in garments
                       if g["status"] in ("ready", "received",
                                          "in-process", "damaged")]
        if outstanding:
            return False
        self.store.update("orders", order["id"], {
            "status": via, "completed_at": self.now().isoformat()})
        self._earn_loyalty(order)
        return True

    def _maybe_finish_ready_order(self, order_id):
        """Complete a ready order whose remaining garments just
        left the shop (e.g. the last one was marked lost after a
        partial pickup), instead of stranding it in ready."""
        order = self._require("orders", order_id, "order")
        if order["status"] != "ready":
            return False
        garments = self.order_garments(order_id)
        handed_over = [g for g in garments
                       if g["status"] in ("picked-up", "delivered")]
        if not handed_over:
            return False
        via = ("delivered"
               if any(g["status"] == "delivered" for g in handed_over)
               and not any(g["status"] == "picked-up"
                           for g in handed_over)
               else "picked-up")
        return self._finish_order_if_all_out(order, via)

    def _loyalty_points_for(self, amount_cents):
        per_unit = self._setting_int("loyalty_points_per_unit")
        # Zero-decimal currencies (JPY) earn per whole unit, which
        # is the stored amount itself, not amount // 100.
        divisor = (1 if self.settings()["currency"]
                   in d.ZERO_DECIMAL_CURRENCIES else 100)
        return (max(0, amount_cents) // divisor) * per_unit

    def _earn_loyalty(self, order):
        if order.get("loyalty_earned"):
            return
        settled = (self.order_paid_cents(order["id"])
                   - self.order_refunded_cents(order["id"])
                   + order.get("package_applied_cents", 0)
                   + order.get("loyalty_redeemed_cents", 0))
        points = self._loyalty_points_for(
            min(order["total_cents"], settled))
        if points <= 0:
            return
        customer = self.get_customer(order["customer_id"])
        balance = customer["loyalty_points"] + points
        self.store.update("customers", customer["id"],
                          {"loyalty_points": balance})
        self.store.update("orders", order["id"],
                          {"loyalty_earned": points})
        self.store.insert("loyalty_ledger", {
            "customer_id": customer["id"], "order_id": order["id"],
            "points_delta": points, "balance_after": balance,
            "kind": "earn", "reason": "order completed",
            "created_at": self._stamp()})

    def pickup_order(self, order_id, garment_ids=None,
                     allow_balance=False):
        """Pick up ready garments (all, or a partial list).

        Nothing leaves before the order is ready. Partial pickup
        leaves the order in ready until the last garment is out.
        An unpaid balance blocks pickup unless allow_balance puts it
        on the customer's account within their credit limit.
        """
        d.require_bool(allow_balance, "allow_balance")
        with self.store.transaction():
            order = self._require("orders", order_id, "order")
            if order["status"] != "ready":
                raise ConflictError(
                    f"order is {order['status']}, not ready for pickup",
                    "STATE")
            garments = self.order_garments(order_id)
            ready = [g for g in garments if g["status"] == "ready"]
            if garment_ids:
                if not isinstance(garment_ids, (list, tuple)):
                    raise ValidationError(
                        "garment_ids must be a list", "TYPE")
                chosen = []
                for gid in garment_ids:
                    d.require_int(gid, "garment_id", 1)
                    match = [g for g in garments if g["id"] == gid]
                    if not match:
                        raise ValidationError(
                            f"garment {gid} is not on this order",
                            "REFERENCE")
                    # A damaged garment may be handed back to the
                    # customer explicitly; anything else must be
                    # ready.
                    if match[0]["status"] not in ("ready", "damaged"):
                        raise ConflictError(
                            f"garment {gid} is {match[0]['status']}, "
                            f"not ready", "STATE")
                    chosen.append(match[0])
                if len({g["id"] for g in chosen}) != len(chosen):
                    raise ValidationError("duplicate garment_ids",
                                          "DUPLICATE")
            else:
                chosen = ready
            if not chosen:
                raise ConflictError("no ready garments to pick up",
                                    "STATE")
            # The balance gate applies to every handover, partial
            # or not: unpaid garments never leave, so the shop's
            # leverage is never just the cheapest remaining line.
            balance = self.order_balance_due(order)
            if balance > 0:
                if not allow_balance:
                    raise ConflictError(
                        f"balance of {balance} cents is still due; "
                        f"collect payment or allow_balance", "BALANCE")
                customer = self.get_customer(order["customer_id"])
                if (customer["account_balance_cents"] + balance
                        > customer["credit_limit_cents"]):
                    raise ConflictError(
                        "putting the balance on account would exceed "
                        "the customer's credit limit", "CREDIT")
                self._record_payment_row(
                    customer_id=customer["id"], order_id=order_id,
                    kind="order", amount_cents=balance,
                    method="account", staff_id=None,
                    notes="balance put on account at pickup")
                self.store.update("customers", customer["id"], {
                    "account_balance_cents":
                        customer["account_balance_cents"] + balance})
            now = self.now().isoformat()
            for garment in chosen:
                self.store.update("garments", garment["id"], {
                    "status": "picked-up", "picked_up_at": now})
            self._finish_order_if_all_out(order, "picked-up")
            return self.get_order(order_id)

    def deliver_order(self, order_id, allow_balance=False):
        """Hand a ready order to the customer at their address."""
        d.require_bool(allow_balance, "allow_balance")
        with self.store.transaction():
            order = self._require("orders", order_id, "order")
            if order["status"] != "ready":
                raise ConflictError(
                    f"order is {order['status']}, not ready for "
                    f"delivery", "STATE")
            if any(g["status"] == "picked-up"
                   for g in self.order_garments(order_id)):
                raise ConflictError(
                    "part of this order was already picked up; "
                    "hand over the rest by pickup so the order is "
                    "not labelled both picked-up and delivered",
                    "STATE")
            balance = self.order_balance_due(order)
            if balance > 0:
                if not allow_balance:
                    raise ConflictError(
                        f"balance of {balance} cents is still due",
                        "BALANCE")
                customer = self.get_customer(order["customer_id"])
                if (customer["account_balance_cents"] + balance
                        > customer["credit_limit_cents"]):
                    raise ConflictError(
                        "putting the balance on account would exceed "
                        "the customer's credit limit", "CREDIT")
                self._record_payment_row(
                    customer_id=customer["id"], order_id=order_id,
                    kind="order", amount_cents=balance,
                    method="account", staff_id=None,
                    notes="balance put on account at delivery")
                self.store.update("customers", customer["id"], {
                    "account_balance_cents":
                        customer["account_balance_cents"] + balance})
            now = self.now().isoformat()
            for garment in self.order_garments(order_id):
                # Damaged garments are handed back with the rest.
                if garment["status"] in ("ready", "damaged"):
                    self.store.update("garments", garment["id"], {
                        "status": "delivered", "picked_up_at": now})
            self._finish_order_if_all_out(order, "delivered")
            return self.get_order(order_id)

    def _free_planned_load(self, garment):
        for load in self.store.all("loads"):
            if load["status"] == "planned" \
                    and garment["id"] in load["garment_ids"]:
                self.store.update("loads", load["id"], {
                    "garment_ids": [g for g in load["garment_ids"]
                                    if g != garment["id"]]})
        if garment.get("load_id") is not None:
            load = self.store.get("loads", garment["load_id"])
            if load is not None and load["status"] == "planned":
                self.store.update("garments", garment["id"],
                                  {"load_id": None})

    def mark_garment_lost(self, garment_id, notes=""):
        with self.store.transaction():
            garment = self.get_garment(garment_id)
            if garment["status"] in ("picked-up", "delivered",
                                     "disposed", "lost", "returned"):
                raise ConflictError(
                    f"garment is already {garment['status']}", "STATE")
            self._free_planned_load(garment)
            updated = self.store.update("garments", garment_id, {
                "status": "lost",
                "damage_notes": (garment["damage_notes"] + " "
                                 + d.optional_text(notes, "notes")
                                 ).strip()})
            # If everything else already left, the order completes
            # instead of stranding in ready with nothing to pick up.
            self._maybe_finish_ready_order(garment["order_id"])
            return updated

    def mark_garment_damaged(self, garment_id, notes=""):
        with self.store.transaction():
            garment = self.get_garment(garment_id)
            if garment["status"] in ("picked-up", "delivered",
                                     "disposed", "lost", "returned"):
                raise ConflictError(
                    f"garment is already {garment['status']}", "STATE")
            self._free_planned_load(garment)
            return self.store.update("garments", garment_id, {
                "status": "damaged",
                "damage_notes": (garment["damage_notes"] + " "
                                 + d.optional_text(notes, "notes")
                                 ).strip()})

    # -- unclaimed items ----------------------------------------------------
    def unclaimed_orders(self, as_of=None):
        """Ready orders past the free-storage window, with fees due."""
        at = self._timestamp(as_of, "as_of") if as_of else self.now()
        free_days = self._setting_int("storage_free_days")
        fee_per_day = self._setting_int("storage_fee_cents_per_day")
        disposal_days = self._setting_int("disposal_after_days")
        rows = []
        for order in self.store.all("orders"):
            if order["status"] != "ready" or not order["ready_at"]:
                continue
            ready_at = d.parse_timestamp(order["ready_at"])
            days = (at.date() - ready_at.date()).days
            if days <= free_days:
                continue
            billable = days - free_days
            rows.append({
                **order,
                "days_unclaimed": days,
                "billable_days": billable,
                "storage_fee_due_cents": billable * fee_per_day,
                "disposal_eligible": days >= disposal_days,
                "warnings_sent": len([
                    w for w in self.store.all("warnings")
                    if w["order_id"] == order["id"]]),
                "balance_due_cents": self.order_balance_due(order),
            })
        rows.sort(key=lambda r: -r["days_unclaimed"])
        return rows

    def accrue_storage_fees(self, as_of=None):
        """Charge storage fees up to ``as_of``. Idempotent: the fee is
        recomputed from ready_at, so re-running never double-charges,
        and it never decreases."""
        at = self._timestamp(as_of, "as_of") if as_of else self.now()
        if at > self.now():
            # Accruing into the future would charge fees for days
            # that have not happened and can never decrease.
            raise ValidationError(
                "storage fees cannot be accrued as of a future "
                "date", "DATE")
        updated = []
        with self.store.transaction():
            for row in self.unclaimed_orders(at.isoformat()):
                order = self._require("orders", row["id"], "order")
                fee = max(order["storage_fee_cents"],
                          row["storage_fee_due_cents"])
                fee = min(fee, d.MAX_MONEY_CENTS
                          - order["total_cents"])
                if fee != order["storage_fee_cents"]:
                    self.store.update("orders", order["id"],
                                      {"storage_fee_cents": fee})
                    # An open invoice must reflect the new total.
                    self._sync_open_invoice(order["id"])
                    updated.append({"order_id": order["id"],
                                    "storage_fee_cents": fee,
                                    "days_unclaimed":
                                        row["days_unclaimed"]})
        return updated

    def record_unclaimed_warning(self, order_id, method="phone",
                                 notes=""):
        d.require_choice(method, "method",
                         ("phone", "email", "sms", "letter", "in-person"))
        with self.store.transaction():
            order = self._require("orders", order_id, "order")
            if order["status"] != "ready" or not order["ready_at"]:
                raise ConflictError(
                    "warnings only apply to ready, unclaimed orders",
                    "STATE")
            ready_at = d.parse_timestamp(order["ready_at"])
            days = (self.today() - ready_at.date()).days
            if days <= self._setting_int("storage_free_days"):
                # A warning on day 0 must not pre-satisfy the
                # disposal warning count.
                raise ConflictError(
                    "unclaimed warnings start after the free-storage "
                    "window", "POLICY")
            return self.store.insert("warnings", {
                "order_id": order_id, "method": method,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})

    def dispose_unclaimed(self, order_id):
        """Dispose of an unclaimed order per policy: past the disposal
        period AND at least the configured number of warnings."""
        with self.store.transaction():
            order = self._require("orders", order_id, "order")
            if order["status"] != "ready" or not order["ready_at"]:
                raise ConflictError(
                    "only ready, unclaimed orders can be disposed of",
                    "STATE")
            ready_at = d.parse_timestamp(order["ready_at"])
            days = (self.today() - ready_at.date()).days
            disposal_days = self._setting_int("disposal_after_days")
            if days < disposal_days:
                raise ConflictError(
                    f"disposal allowed after {disposal_days} days; "
                    f"only {days} days unclaimed", "POLICY")
            warnings = [w for w in self.store.all("warnings")
                        if w["order_id"] == order_id]
            minimum = self._setting_int("disposal_min_warnings")
            if len(warnings) < minimum:
                raise ConflictError(
                    f"disposal needs at least {minimum} recorded "
                    f"warnings; only {len(warnings)} sent", "POLICY")
            self.accrue_storage_fees()
            self.store.update("orders", order_id, {
                "status": "disposed",
                "completed_at": self.now().isoformat()})
            for garment in self.order_garments(order_id):
                if garment["status"] == "ready":
                    self.store.update("garments", garment["id"],
                                      {"status": "disposed"})
            return self.get_order(order_id)

    # -- machines -----------------------------------------------------------
    def machine_next_maintenance(self, machine):
        last = d.parse_date(machine["last_maintenance_on"],
                            "last_maintenance_on", required=False)
        if last is None:
            return None
        return last + timedelta(days=machine["maintenance_interval_days"])

    def machine_block_reason(self, machine, on=None):
        """Why this machine cannot run a load today, or '' if it can."""
        if machine["status"] != "active":
            return f"machine is {machine['status']}"
        due = self.machine_next_maintenance(machine)
        if due is not None and due < (on or self.today()):
            return (f"maintenance overdue since {due.isoformat()}; "
                    f"record maintenance before running loads")
        return ""

    def add_machine(self, name, kind, capacity_grams,
                    maintenance_interval_days=90,
                    last_maintenance_on=None, notes=""):
        name = d.require_text(name, "name", 200)
        values = {
            "name": name,
            "kind": d.require_choice(kind, "kind", d.MACHINE_KINDS),
            "capacity_grams": d.require_int(capacity_grams,
                                            "capacity_grams", 1,
                                            d.MAX_WEIGHT_GRAMS),
            "status": "active",
            "maintenance_interval_days": d.require_int(
                maintenance_interval_days, "maintenance_interval_days",
                1, 3650),
            "last_maintenance_on": (
                d.date_str(last_maintenance_on, "last_maintenance_on",
                           required=False)
                or self.today().isoformat()),
            "cycles": 0, "total_load_grams": 0,
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp(),
        }
        with self.store.transaction():
            for other in self.store.all("machines"):
                if other["name"].lower() == name.lower():
                    raise ConflictError(
                        f"machine {name} already exists", "DUPLICATE")
            return self.store.insert("machines", values)

    def update_machine(self, machine_id, **changes):
        allowed = ("capacity_grams", "maintenance_interval_days",
                   "notes", "status")
        self._check_changes(changes, allowed, "machine")
        with self.store.transaction():
            machine = self.get_machine(machine_id)
            cleaned = {}
            for key, value in changes.items():
                if key == "capacity_grams":
                    cleaned[key] = d.require_int(value, key, 1,
                                                 d.MAX_WEIGHT_GRAMS)
                elif key == "maintenance_interval_days":
                    cleaned[key] = d.require_int(value, key, 1, 3650)
                elif key == "status":
                    cleaned[key] = d.require_choice(
                        value, "status", d.MACHINE_STATUSES)
                    if cleaned[key] != "active":
                        running = [l for l in self.store.all("loads")
                                   if l["machine_id"] == machine_id
                                   and l["status"] == "running"]
                        if running:
                            raise ConflictError(
                                "machine has a running load", "STATE")
                else:
                    cleaned[key] = d.optional_text(value, key)
            return self.store.update("machines", machine_id, cleaned)

    def set_machine_out_of_service(self, machine_id, out=True):
        d.require_bool(out, "out")
        return self.update_machine(
            machine_id, status="out-of-service" if out else "active")

    def record_maintenance(self, machine_id, on=None, notes=""):
        with self.store.transaction():
            machine = self.get_machine(machine_id)
            when = d.parse_date(on, "on", required=False) or self.today()
            if when > self.today():
                raise ValidationError(
                    "maintenance date cannot be in the future", "DATE")
            return self.store.update("machines", machine_id, {
                "last_maintenance_on": when.isoformat(),
                "status": "active" if machine["status"] == "maintenance"
                else machine["status"],
                "notes": (machine["notes"] + " "
                          + d.optional_text(notes, "notes")).strip()})

    def list_machines(self, kind=None):
        rows = self.store.all("machines")
        if kind:
            d.require_choice(kind, "kind", d.MACHINE_KINDS)
            rows = [r for r in rows if r["kind"] == kind]
        for row in rows:
            due = self.machine_next_maintenance(row)
            row["next_maintenance_on"] = due.isoformat() if due else ""
            row["block_reason"] = self.machine_block_reason(row)
        return rows

    # -- loads ---------------------------------------------------------------
    def garment_load_weight(self, garment):
        if garment["weight_grams"] > 0:
            return garment["weight_grams"]
        return (d.GARMENT_WEIGHT_GRAMS.get(garment["garment_type"], 400)
                * garment["quantity"])

    def _validate_load_garments(self, machine, garment_ids,
                                exclude_load_id=None):
        if not isinstance(garment_ids, (list, tuple)) or not garment_ids:
            raise ValidationError("a load needs at least one garment",
                                  "REQUIRED")
        if len(set(garment_ids)) != len(garment_ids):
            raise ValidationError("duplicate garment_ids", "DUPLICATE")
        garments = []
        for gid in garment_ids:
            d.require_int(gid, "garment_id", 1)
            garment = self.get_garment(gid)
            order = self._require("orders", garment["order_id"], "order")
            if order["status"] not in d.LOADABLE_ORDER_STATUSES:
                raise ConflictError(
                    f"garment {gid} belongs to an order in "
                    f"{order['status']}; loads need sorting/cleaning/"
                    f"pressing", "STATE")
            if garment["status"] not in ("received", "in-process"):
                raise ConflictError(
                    f"garment {gid} is {garment['status']}", "STATE")
            kinds = d.SERVICE_MACHINE_KINDS.get(garment["service_type"])
            if kinds is None:
                raise ConflictError(
                    f"{garment['service_type']} is bench work and "
                    f"cannot go in a machine load", "SERVICE")
            if machine["kind"] not in kinds:
                raise ConflictError(
                    f"{garment['service_type']} garments cannot run "
                    f"in a {machine['kind']}", "SERVICE")
            garments.append(garment)
        # A garment may sit in only one live load.
        for load in self.store.all("loads"):
            if load["status"] in ("planned", "running") \
                    and load["id"] != exclude_load_id:
                clash = set(load["garment_ids"]) & set(garment_ids)
                if clash:
                    raise ConflictError(
                        f"garments {sorted(clash)} are already in "
                        f"load {load['id']}", "CONFLICT")
        ok, reason = d.loads_compatible(garments)
        if not ok:
            raise ConflictError(f"load separation rule: {reason}",
                                "SEPARATION")
        total_weight = sum(self.garment_load_weight(g) for g in garments)
        if total_weight > machine["capacity_grams"]:
            raise ConflictError(
                f"load weighs {total_weight}g, machine capacity is "
                f"{machine['capacity_grams']}g", "CAPACITY")
        return garments, total_weight

    def create_load(self, machine_id, garment_ids, scheduled_at=None,
                    notes=""):
        with self.store.transaction():
            machine = self.get_machine(machine_id)
            reason = self.machine_block_reason(machine)
            if reason:
                raise ConflictError(reason, "MACHINE")
            garments, total_weight = self._validate_load_garments(
                machine, garment_ids)
            load = self.store.insert("loads", {
                "machine_id": machine_id,
                "garment_ids": list(garment_ids),
                "total_weight_grams": total_weight,
                "status": "planned",
                "scheduled_at": (self._timestamp(
                    scheduled_at, "scheduled_at").isoformat()
                    if scheduled_at else ""),
                "started_at": "", "completed_at": "",
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp(),
            })
            for garment in garments:
                self.store.update("garments", garment["id"],
                                  {"load_id": load["id"]})
            return load

    def plan_loads(self, machine_id):
        """Suggest separation-safe batches of waiting garments that
        fit this machine, without creating anything."""
        machine = self.get_machine(machine_id)
        reason = self.machine_block_reason(machine)
        if reason:
            raise ConflictError(reason, "MACHINE")
        busy = {gid for load in self.store.all("loads")
                if load["status"] in ("planned", "running")
                for gid in load["garment_ids"]}
        waiting = []
        for garment in self.store.all("garments"):
            if garment["id"] in busy:
                continue
            if garment["status"] not in ("received", "in-process"):
                continue
            order = self._require("orders", garment["order_id"],
                                  "order")
            if order["status"] not in d.LOADABLE_ORDER_STATUSES:
                continue
            kinds = d.SERVICE_MACHINE_KINDS.get(garment["service_type"])
            if kinds is None or machine["kind"] not in kinds:
                continue
            waiting.append(garment)
        # Group by (colour group, delicate fabric) so batches are
        # separation-safe by construction, then pack by capacity.
        groups = {}
        for garment in waiting:
            fabric_key = (garment["fabric"]
                          if garment["fabric"] in d.DELICATE_FABRICS
                          else "")
            if garment["color_group"] == "mixed":
                # A mixed bag may not join any sorted load, not
                # even another mixed bag: plan it alone.
                key = ("mixed", garment["id"])
            else:
                key = (garment["color_group"], fabric_key)
            groups.setdefault(key, []).append(garment)
        # Whites may share with lights; merge those groups.
        if ("whites", "") in groups and ("lights", "") in groups:
            groups[("lights", "")].extend(groups.pop(("whites", "")))
        plan = []
        for (color_group, fabric_key), garments in sorted(
                groups.items(), key=lambda item: (item[0][0],
                                                  str(item[0][1]))):
            batch, weight = [], 0
            for garment in garments:
                g_weight = self.garment_load_weight(garment)
                if g_weight > machine["capacity_grams"]:
                    plan.append({
                        "garment_ids": [garment["id"]],
                        "total_weight_grams": g_weight,
                        "color_group": color_group,
                        "oversized": True})
                    continue
                if weight + g_weight > machine["capacity_grams"]:
                    plan.append({
                        "garment_ids": [g["id"] for g in batch],
                        "total_weight_grams": weight,
                        "color_group": color_group,
                        "oversized": False})
                    batch, weight = [], 0
                batch.append(garment)
                weight += g_weight
            if batch:
                plan.append({
                    "garment_ids": [g["id"] for g in batch],
                    "total_weight_grams": weight,
                    "color_group": color_group, "oversized": False})
        return plan

    def start_load(self, load_id):
        with self.store.transaction():
            load = self.get_load(load_id)
            if load["status"] != "planned":
                raise ConflictError(
                    f"load is {load['status']}, not planned", "STATE")
            machine = self.get_machine(load["machine_id"])
            reason = self.machine_block_reason(machine)
            if reason:
                raise ConflictError(reason, "MACHINE")
            running = [l for l in self.store.all("loads")
                       if l["machine_id"] == machine["id"]
                       and l["status"] == "running"]
            if running:
                raise ConflictError(
                    "machine already has a running load", "STATE")
            if not load["garment_ids"]:
                raise ConflictError("load has no garments", "STATE")
            # Revalidate at start: garments may have been picked
            # up, lost or re-routed since the load was planned, and
            # the machine capacity may have shrunk below the load.
            _garments, total_weight = self._validate_load_garments(
                machine, load["garment_ids"], exclude_load_id=load_id)
            return self.store.update("loads", load_id, {
                "status": "running",
                "total_weight_grams": total_weight,
                "started_at": self.now().isoformat()})

    def complete_load(self, load_id):
        with self.store.transaction():
            load = self.get_load(load_id)
            if load["status"] != "running":
                raise ConflictError(
                    f"load is {load['status']}, not running", "STATE")
            machine = self.get_machine(load["machine_id"])
            # Never resurrect a garment that has left the pipeline
            # (picked up / lost / damaged) while the load ran.
            for gid in load["garment_ids"]:
                garment = self.get_garment(gid)
                order = self._require("orders", garment["order_id"],
                                      "order")
                if garment["status"] not in ("received",
                                             "in-process") \
                        or order["status"] not in \
                        d.LOADABLE_ORDER_STATUSES:
                    raise ConflictError(
                        f"garment {gid} is {garment['status']} on a "
                        f"{order['status']} order; the load cannot "
                        f"complete over it (cancel the load instead)",
                        "STATE")
            self.store.update("machines", machine["id"], {
                "cycles": machine["cycles"] + 1,
                "total_load_grams": (machine["total_load_grams"]
                                     + load["total_weight_grams"])})
            for gid in load["garment_ids"]:
                garment = self.get_garment(gid)
                if garment["load_id"] == load_id:
                    self.store.update("garments", gid, {
                        "load_id": None, "status": "in-process"})
            return self.store.update("loads", load_id, {
                "status": "completed",
                "completed_at": self.now().isoformat()})

    def cancel_load(self, load_id):
        with self.store.transaction():
            load = self.get_load(load_id)
            if load["status"] == "running":
                # A running load can only be cancelled when it can
                # no longer complete (a garment left the pipeline),
                # so the machine is not blocked forever.
                machine = self.get_machine(load["machine_id"])
                try:
                    self._validate_load_garments(
                        machine, load["garment_ids"],
                        exclude_load_id=load_id)
                except ConflictError:
                    pass
                else:
                    raise ConflictError(
                        "only a planned load can be cancelled (load "
                        "is running)", "STATE")
            elif load["status"] != "planned":
                raise ConflictError(
                    f"only a planned load can be cancelled (load is "
                    f"{load['status']})", "STATE")
            for gid in load["garment_ids"]:
                garment = self.get_garment(gid)
                if garment["load_id"] == load_id:
                    self.store.update("garments", gid, {"load_id": None})
            return self.store.update("loads", load_id,
                                     {"status": "cancelled"})

    def list_loads(self, machine_id=None, status=None):
        rows = self.store.all("loads")
        if machine_id is not None:
            rows = [r for r in rows if r["machine_id"] == machine_id]
        if status:
            d.require_choice(status, "status", d.LOAD_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        return rows

    # -- inventory ------------------------------------------------------------
    def add_inventory_item(self, sku, name, category="chemical",
                           unit="ml", quantity=0, reorder_point=0,
                           unit_cost_cents=0, notes=""):
        sku = d.validate_code(sku, "sku")
        values = {
            "sku": sku, "name": d.require_text(name, "name", 200),
            "category": d.require_choice(category, "category",
                                         d.INVENTORY_CATEGORIES),
            "unit": d.require_choice(unit, "unit", d.INVENTORY_UNITS),
            "quantity": d.require_int(quantity, "quantity", 0, 10 ** 9),
            "reorder_point": d.require_int(reorder_point,
                                           "reorder_point", 0, 10 ** 9),
            "unit_cost_cents": d.require_money(unit_cost_cents,
                                               "unit_cost_cents"),
            "notes": d.optional_text(notes, "notes"),
            "active": True, "created_at": self._stamp(),
        }
        with self.store.transaction():
            for other in self.store.all("inventory"):
                if other["sku"].lower() == sku.lower():
                    raise ConflictError(
                        f"inventory sku {sku} already exists",
                        "DUPLICATE")
            return self.store.insert("inventory", values)

    def adjust_stock(self, item_id, delta, reason=""):
        """Receive (positive) or consume (negative) stock. The level
        can never go below zero; every move is logged."""
        d.require_int(delta, "delta", -10 ** 9, 10 ** 9)
        if delta == 0:
            raise ValidationError("delta must not be zero", "RANGE")
        with self.store.transaction():
            item = self.get_inventory_item(item_id)
            new_quantity = item["quantity"] + delta
            if new_quantity < 0:
                raise ConflictError(
                    f"only {item['quantity']} {item['unit']} in stock; "
                    f"cannot consume {-delta}", "STOCK")
            self.store.update("inventory", item_id,
                              {"quantity": new_quantity})
            self.store.insert("stock_moves", {
                "item_id": item_id, "delta": delta,
                "quantity_after": new_quantity,
                "reason": d.optional_text(reason, "reason"),
                "created_at": self._stamp()})
            return self.get_inventory_item(item_id)

    def list_inventory(self, low_stock_only=False,
                       include_inactive=False):
        rows = self.store.all("inventory")
        if not include_inactive:
            rows = [r for r in rows if r.get("active", True)]
        for row in rows:
            row["low_stock"] = row["quantity"] <= row["reorder_point"]
        if low_stock_only:
            rows = [r for r in rows if r["low_stock"]]
        return rows

    def update_inventory_item(self, item_id, **changes):
        allowed = ("name", "reorder_point", "unit_cost_cents", "notes",
                   "active")
        self._check_changes(changes, allowed, "inventory item")
        with self.store.transaction():
            self.get_inventory_item(item_id)
            cleaned = {}
            for key, value in changes.items():
                if key == "name":
                    cleaned[key] = d.require_text(value, "name", 200)
                elif key == "reorder_point":
                    cleaned[key] = d.require_int(value, key, 0, 10 ** 9)
                elif key == "unit_cost_cents":
                    cleaned[key] = d.require_money(value, key)
                elif key == "active":
                    cleaned[key] = d.require_bool(value, key)
                else:
                    cleaned[key] = d.optional_text(value, key)
            return self.store.update("inventory", item_id, cleaned)

    # -- staff, shifts, piece work, payroll -----------------------------------
    def add_staff(self, name, role="counter", email="", phone="",
                  hourly_rate_cents=0, piece_rate_cents=0,
                  commission_bps=0, notes=""):
        values = {
            "name": d.require_text(name, "name", 200),
            "role": d.require_choice(role, "role", d.STAFF_ROLES),
            "email": d.optional_email(email),
            "phone": d.optional_phone(phone),
            "hourly_rate_cents": d.require_money(hourly_rate_cents,
                                                 "hourly_rate_cents"),
            "piece_rate_cents": d.require_money(piece_rate_cents,
                                                "piece_rate_cents"),
            "commission_bps": d.require_int(commission_bps,
                                            "commission_bps", 0, 10000),
            "notes": d.optional_text(notes, "notes"),
            "active": True, "created_at": self._stamp(),
        }
        with self.store.transaction():
            return self.store.insert("staff", values)

    def update_staff(self, staff_id, **changes):
        allowed = ("name", "role", "email", "phone",
                   "hourly_rate_cents", "piece_rate_cents",
                   "commission_bps", "notes", "active")
        self._check_changes(changes, allowed, "staff")
        with self.store.transaction():
            self.get_staff(staff_id)
            cleaned = {}
            for key, value in changes.items():
                if key == "name":
                    cleaned[key] = d.require_text(value, "name", 200)
                elif key == "role":
                    cleaned[key] = d.require_choice(value, "role",
                                                    d.STAFF_ROLES)
                elif key == "email":
                    cleaned[key] = d.optional_email(value)
                elif key == "phone":
                    cleaned[key] = d.optional_phone(value)
                elif key in ("hourly_rate_cents", "piece_rate_cents"):
                    cleaned[key] = d.require_money(value, key)
                elif key == "commission_bps":
                    cleaned[key] = d.require_int(value, key, 0, 10000)
                elif key == "active":
                    cleaned[key] = d.require_bool(value, key)
                else:
                    cleaned[key] = d.optional_text(value, key)
            return self.store.update("staff", staff_id, cleaned)

    def list_staff(self, include_inactive=False):
        rows = self.store.all("staff")
        if not include_inactive:
            rows = [r for r in rows if r.get("active", True)]
        return rows

    def add_shift(self, staff_id, starts_at, ends_at, notes=""):
        with self.store.transaction():
            staff = self.get_staff(staff_id)
            if not staff.get("active", True):
                raise ConflictError("staff member is inactive",
                                    "INACTIVE")
            starts = self._timestamp(starts_at, "starts_at")
            ends = self._timestamp(ends_at, "ends_at")
            if ends <= starts:
                raise ValidationError(
                    "shift must end after it starts", "DATE")
            if ends - starts > timedelta(hours=24):
                raise ValidationError(
                    "a shift cannot be longer than 24 hours", "DATE")
            for other in self.store.all("shifts"):
                if other["staff_id"] != staff_id:
                    continue
                o_start = d.parse_timestamp(other["starts_at"])
                o_end = d.parse_timestamp(other["ends_at"])
                if starts < o_end and o_start < ends:
                    raise ConflictError(
                        "shift overlaps an existing shift for this "
                        "staff member", "CONFLICT")
            # Any started minute is a paid minute: a 59-second
            # shift records 1 minute, not 0.
            seconds = int((ends - starts).total_seconds())
            minutes = -(-seconds // 60)
            return self.store.insert("shifts", {
                "staff_id": staff_id, "starts_at": starts.isoformat(),
                "ends_at": ends.isoformat(), "minutes": minutes,
                "hourly_rate_cents": staff["hourly_rate_cents"],
                "pay_cents": d.div_round_half_up(
                    staff["hourly_rate_cents"] * minutes, 60),
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})

    def list_shifts(self, staff_id=None):
        rows = self.store.all("shifts")
        if staff_id is not None:
            rows = [r for r in rows if r["staff_id"] == staff_id]
        return rows

    def record_piece_work(self, staff_id, garment_ids,
                          kind="pressing", notes=""):
        """Ironing/finishing piece-rate work. Each garment can be
        paid once per work kind — double-logging is rejected."""
        d.require_choice(kind, "kind", d.PIECE_WORK_KINDS)
        if not isinstance(garment_ids, (list, tuple)) or not garment_ids:
            raise ValidationError("piece work needs garment_ids",
                                  "REQUIRED")
        if len(set(garment_ids)) != len(garment_ids):
            raise ValidationError("duplicate garment_ids", "DUPLICATE")
        with self.store.transaction():
            staff = self.get_staff(staff_id)
            if not staff.get("active", True):
                raise ConflictError("staff member is inactive",
                                    "INACTIVE")
            if staff["piece_rate_cents"] <= 0:
                raise ConflictError(
                    "staff member has no piece rate set", "RATE")
            pieces = 0
            for gid in garment_ids:
                d.require_int(gid, "garment_id", 1)
                garment = self.get_garment(gid)
                order = self._require("orders", garment["order_id"],
                                      "order")
                if order["status"] in ("cancelled", "disposed"):
                    raise ConflictError(
                        "cannot log piece work on a cancelled/disposed "
                        "order", "STATE")
                if garment["status"] in ("lost", "damaged",
                                         "disposed", "returned"):
                    raise ConflictError(
                        f"cannot log piece work on a "
                        f"{garment['status']} garment", "STATE")
                if kind in ("pressing", "finishing", "folding") \
                        and order["status"] in ("intake", "sorting",
                                                "cleaning"):
                    raise ConflictError(
                        f"{kind} piece work cannot be logged before "
                        f"the order reaches pressing (order is "
                        f"{order['status']})", "STATE")
                pieces += garment["quantity"]
            for existing in self.store.all("piece_work"):
                if existing["kind"] != kind:
                    continue
                clash = set(existing["garment_ids"]) & set(garment_ids)
                if clash:
                    raise ConflictError(
                        f"garments {sorted(clash)} already have "
                        f"{kind} piece work logged", "DUPLICATE")
            return self.store.insert("piece_work", {
                "staff_id": staff_id, "kind": kind,
                "garment_ids": list(garment_ids), "pieces": pieces,
                "piece_rate_cents": staff["piece_rate_cents"],
                "pay_cents": pieces * staff["piece_rate_cents"],
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})

    def payroll(self, staff_id=None, since=None, until=None):
        """Hourly shift pay + piece pay + commission on payments the
        staff member collected, in the given date window."""
        since_date = d.parse_date(since, "since", required=False)
        until_date = d.parse_date(until, "until", required=False)
        if since_date and until_date and until_date < since_date:
            raise ValidationError("until is before since", "DATE")

        def in_window(iso):
            day = d.parse_timestamp(iso).date()
            if since_date and day < since_date:
                return False
            if until_date and day > until_date:
                return False
            return True

        rows = []
        for staff in self.store.all("staff"):
            if staff_id is not None and staff["id"] != staff_id:
                continue
            shifts = [s for s in self.store.all("shifts")
                      if s["staff_id"] == staff["id"]
                      and in_window(s["starts_at"])]
            pieces = [p for p in self.store.all("piece_work")
                      if p["staff_id"] == staff["id"]
                      and in_window(p["created_at"])]
            collected = self._net_collected_by_staff(
                staff["id"], in_window)
            hourly = sum(s["pay_cents"] for s in shifts)
            piece_pay = sum(p["pay_cents"] for p in pieces)
            commission = d.bps_of(collected, staff["commission_bps"])
            rows.append({
                "staff_id": staff["id"], "name": staff["name"],
                "role": staff["role"],
                "shift_minutes": sum(s["minutes"] for s in shifts),
                "hourly_pay_cents": hourly,
                "pieces": sum(p["pieces"] for p in pieces),
                "piece_pay_cents": piece_pay,
                "collected_cents": collected,
                "commission_cents": commission,
                "total_pay_cents": hourly + piece_pay + commission,
            })
        return rows

    def _net_collected_by_staff(self, staff_id, in_window):
        """Money a staff member collected in the window, net of
        refunds on those orders (allocated pro-rata when several
        staff collected on one order), so commission is never paid
        on money that was handed back."""
        payments = [p for p in self.store.all("payments")
                    if p.get("staff_id") == staff_id
                    and p["method"] in ("cash", "card",
                                        "bank-transfer")
                    and in_window(p["created_at"])]
        collected = sum(p["amount_cents"] for p in payments)
        order_ids = {p["order_id"] for p in payments
                     if p.get("order_id") is not None}
        for order_id in order_ids:
            staff_on_order = sum(
                p["amount_cents"] for p in payments
                if p.get("order_id") == order_id)
            all_on_order = sum(
                p["amount_cents"] for p in self.store.all("payments")
                if p.get("order_id") == order_id
                and p["method"] in ("cash", "card", "bank-transfer"))
            refunded = sum(
                r["amount_cents"] for r in self.store.all("refunds")
                if r.get("order_id") == order_id
                and r["method"] != "account")
            if refunded and all_on_order:
                collected -= min(
                    staff_on_order,
                    refunded * staff_on_order // all_on_order
                    if refunded < all_on_order else staff_on_order)
        return max(0, collected)

    # -- money: payments, refunds, packages, loyalty, invoices -------------
    def _record_payment_row(self, customer_id, order_id, kind,
                            amount_cents, method, staff_id, notes="",
                            package_id=None):
        return self.store.insert("payments", {
            "customer_id": customer_id, "order_id": order_id,
            "package_id": package_id, "kind": kind,
            "amount_cents": amount_cents, "method": method,
            "staff_id": staff_id,
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp()})

    def add_payment(self, amount_cents, order_id=None, customer_id=None,
                    kind="order", method="cash", staff_id=None,
                    notes=""):
        """Collect money. Order/deposit payments never exceed the
        balance due; paying 'on account' is capped by the customer's
        credit limit; account settlements never exceed what is owed
        on account."""
        d.require_money(amount_cents, "amount_cents", 1)
        d.require_choice(kind, "kind", d.PAYMENT_KINDS)
        d.require_choice(method, "method", d.PAYMENT_METHODS)
        with self.store.transaction():
            if staff_id is not None:
                self.get_staff(staff_id)
            if kind in ("order", "deposit"):
                if order_id is None:
                    raise ValidationError(
                        f"{kind} payment needs an order_id", "REQUIRED")
                order = self._require("orders", order_id, "order")
                if order["status"] in ("cancelled", "disposed"):
                    raise ConflictError(
                        f"cannot take payment on a {order['status']} "
                        f"order", "STATE")
                customer_id = order["customer_id"]
                due = self.order_balance_due(order)
                if amount_cents > due:
                    raise ConflictError(
                        f"payment {amount_cents} exceeds balance due "
                        f"{due}", "OVERPAY")
            elif kind == "account-settlement":
                if customer_id is None:
                    raise ValidationError(
                        "account settlement needs a customer_id",
                        "REQUIRED")
                if method == "account":
                    raise ValidationError(
                        "an account settlement cannot itself be paid "
                        "on account", "METHOD")
                customer = self.get_customer(customer_id)
                if amount_cents > customer["account_balance_cents"]:
                    raise ConflictError(
                        "settlement exceeds the account balance owed",
                        "OVERPAY")
                order_id = None
            else:  # package payments are created by sell_package
                raise ValidationError(
                    "package payments are recorded by sell_package",
                    "KIND")
            customer = self.get_customer(customer_id)
            if method == "account":
                if (customer["account_balance_cents"] + amount_cents
                        > customer["credit_limit_cents"]):
                    raise ConflictError(
                        "charging to account would exceed the "
                        "customer's credit limit", "CREDIT")
                self.store.update("customers", customer_id, {
                    "account_balance_cents":
                        customer["account_balance_cents"] + amount_cents})
            if kind == "account-settlement":
                self.store.update("customers", customer_id, {
                    "account_balance_cents":
                        customer["account_balance_cents"] - amount_cents})
            return self._record_payment_row(
                customer_id=customer_id, order_id=order_id, kind=kind,
                amount_cents=amount_cents, method=method,
                staff_id=staff_id, notes=notes)

    def list_payments(self, order_id=None, customer_id=None, kind=None):
        rows = self.store.all("payments")
        if order_id is not None:
            rows = [r for r in rows if r.get("order_id") == order_id]
        if customer_id is not None:
            rows = [r for r in rows if r["customer_id"] == customer_id]
        if kind:
            d.require_choice(kind, "kind", d.PAYMENT_KINDS)
            rows = [r for r in rows if r["kind"] == kind]
        return rows

    def add_refund(self, order_id, amount_cents, reason="",
                   method="cash"):
        """Refund money actually collected on an order, by the route
        it arrived. Cash/card/bank refunds are capped at money
        collected by those routes; an on-account charge can only be
        reversed with method="account", which reduces the account
        balance instead of paying out cash that was never taken."""
        d.require_money(amount_cents, "amount_cents", 1)
        d.require_choice(method, "method", d.REFUND_METHODS)
        with self.store.transaction():
            order = self._require("orders", order_id, "order")
            on_account = method == "account"
            paid = sum(
                pay["amount_cents"]
                for pay in self.store.all("payments")
                if pay.get("order_id") == order_id
                and pay["kind"] in ("order", "deposit")
                and (pay["method"] == "account") == on_account)
            refunded = sum(
                r["amount_cents"] for r in self.store.all("refunds")
                if r.get("order_id") == order_id
                and (r["method"] == "account") == on_account)
            if amount_cents > paid - refunded:
                route = ("charged on account" if on_account
                         else "actually collected")
                raise ConflictError(
                    f"refund {amount_cents} exceeds net money "
                    f"{route} {paid - refunded}", "REFUND")
            record = self.store.insert("refunds", {
                "order_id": order_id,
                "customer_id": order["customer_id"],
                "amount_cents": amount_cents, "method": method,
                "reason": d.optional_text(reason, "reason"),
                "created_at": self._stamp()})
            if on_account:
                customer = self.get_customer(order["customer_id"])
                self.store.update("customers", customer["id"], {
                    "account_balance_cents": max(
                        0, customer["account_balance_cents"]
                        - amount_cents)})
            self._clawback_loyalty(order_id)
            return record

    def _clawback_loyalty(self, order_id):
        """Points earned on money that was refunded are taken back
        (never below a zero balance)."""
        order = self._require("orders", order_id, "order")
        earned = order.get("loyalty_earned", 0)
        if not earned:
            return
        desired = self._loyalty_points_for(
            order["total_cents"]
            - self.order_refunded_cents(order_id))
        if desired >= earned:
            return
        customer = self.get_customer(order["customer_id"])
        claw = min(earned - desired, customer["loyalty_points"])
        balance = customer["loyalty_points"] - claw
        self.store.update("customers", customer["id"],
                          {"loyalty_points": balance})
        self.store.update("orders", order_id,
                          {"loyalty_earned": desired})
        if claw:
            self.store.insert("loyalty_ledger", {
                "customer_id": customer["id"], "order_id": order_id,
                "points_delta": -claw, "balance_after": balance,
                "kind": "clawback",
                "reason": "points on refunded money taken back",
                "created_at": self._stamp()})

    def list_refunds(self, order_id=None):
        rows = self.store.all("refunds")
        if order_id is not None:
            rows = [r for r in rows if r["order_id"] == order_id]
        return rows

    # Prepaid credit packs -------------------------------------------------
    def sell_package(self, customer_id, face_value_cents,
                     price_paid_cents=None, name="Credit pack",
                     expires_on=None, method="cash", staff_id=None):
        """Sell a prepaid pack: pay ``price_paid_cents``, spend up to
        ``face_value_cents`` of cleaning credit."""
        d.require_money(face_value_cents, "face_value_cents", 1)
        if price_paid_cents is None:
            price_paid_cents = face_value_cents
        d.require_money(price_paid_cents, "price_paid_cents", 1)
        d.require_choice(method, "method",
                         ("cash", "card", "bank-transfer", "other"))
        expires = d.parse_date(expires_on, "expires_on", required=False)
        if expires and expires < self.today():
            raise ValidationError("package expiry is in the past",
                                  "DATE")
        with self.store.transaction():
            customer = self.get_customer(customer_id)
            if not customer.get("active", True):
                raise ConflictError("customer is inactive", "INACTIVE")
            if staff_id is not None:
                self.get_staff(staff_id)
            package = self.store.insert("packages", {
                "customer_id": customer_id,
                "name": d.require_text(name, "name", 200),
                "face_value_cents": face_value_cents,
                "price_paid_cents": price_paid_cents,
                "balance_cents": face_value_cents,
                "status": "active",
                "expires_on": expires.isoformat() if expires else "",
                "created_at": self._stamp()})
            self._record_payment_row(
                customer_id=customer_id, order_id=None, kind="package",
                amount_cents=price_paid_cents, method=method,
                staff_id=staff_id, notes=f"package {package['id']}",
                package_id=package["id"])
            self.store.insert("package_ledger", {
                "package_id": package["id"], "order_id": None,
                "delta_cents": face_value_cents,
                "balance_after_cents": face_value_cents,
                "kind": "purchase", "idempotency_key": "",
                "created_at": self._stamp()})
            return package

    def _package_expired(self, package, on=None):
        if not package["expires_on"]:
            return False
        return d.parse_date(package["expires_on"]) < (on or self.today())

    def apply_package(self, package_id, order_id, amount_cents=None,
                      idempotency_key=""):
        """Spend pack credit on an order, exactly once per
        idempotency key: replaying the same key returns the original
        ledger entry without debiting again."""
        idempotency_key = d.optional_text(idempotency_key,
                                          "idempotency_key", 200)
        # Mark expiry durably before the transaction below raises
        # (a rollback would otherwise undo the status change).
        existing = self.get_package(package_id)
        if existing["status"] == "active" \
                and self._package_expired(existing):
            self.store.update("packages", package_id,
                              {"status": "expired"})
        with self.store.transaction():
            package = self.get_package(package_id)
            order = self._require("orders", order_id, "order")
            if idempotency_key:
                for entry in self.store.all("package_ledger"):
                    if entry["idempotency_key"] == idempotency_key:
                        if (entry["package_id"] != package_id
                                or entry["order_id"] != order_id):
                            raise ConflictError(
                                "idempotency key already used for a "
                                "different package/order", "IDEMPOTENT")
                        if amount_cents is not None \
                                and amount_cents != -entry["delta_cents"]:
                            raise ConflictError(
                                "idempotency key already used for a "
                                f"different amount "
                                f"({-entry['delta_cents']})",
                                "IDEMPOTENT")
                        return {"package": package, "order":
                                self.get_order(order_id),
                                "ledger_entry": entry,
                                "already_applied": True}
            if package["status"] != "active":
                raise ConflictError(
                    f"package is {package['status']}", "STATE")
            if self._package_expired(package):
                self.store.update("packages", package_id,
                                  {"status": "expired"})
                raise ConflictError("package has expired", "EXPIRED")
            if package["customer_id"] != order["customer_id"]:
                raise ConflictError(
                    "package belongs to a different customer", "OWNER")
            if order["status"] in ("cancelled", "disposed"):
                raise ConflictError(
                    f"cannot apply credit to a {order['status']} order",
                    "STATE")
            due = self.order_balance_due(order)
            if amount_cents is None:
                amount_cents = min(package["balance_cents"], due)
            d.require_money(amount_cents, "amount_cents", 1)
            if amount_cents > package["balance_cents"]:
                raise ConflictError(
                    "amount exceeds the package balance", "BALANCE")
            if amount_cents > due:
                raise ConflictError(
                    "amount exceeds the order balance due", "OVERPAY")
            new_balance = package["balance_cents"] - amount_cents
            self.store.update("packages", package_id, {
                "balance_cents": new_balance,
                "status": "exhausted" if new_balance == 0 else "active"})
            self.store.update("orders", order_id, {
                "package_applied_cents":
                    order["package_applied_cents"] + amount_cents})
            entry = self.store.insert("package_ledger", {
                "package_id": package_id, "order_id": order_id,
                "delta_cents": -amount_cents,
                "balance_after_cents": new_balance, "kind": "spend",
                "idempotency_key": idempotency_key,
                "created_at": self._stamp()})
            return {"package": self.get_package(package_id),
                    "order": self.get_order(order_id),
                    "ledger_entry": entry, "already_applied": False}

    def cancel_package(self, package_id, refund_unused=False,
                       method="cash"):
        """Cancel a pack. With refund_unused, the unused credit is
        refunded pro-rata to what was actually paid, recorded as a
        payout so end-of-day cash stays correct."""
        d.require_bool(refund_unused, "refund_unused")
        d.require_choice(method, "method", d.PAYOUT_METHODS)
        with self.store.transaction():
            package = self.get_package(package_id)
            if package["status"] not in ("active", "exhausted"):
                raise ConflictError(
                    f"package is already {package['status']}", "STATE")
            refund_cents = 0
            if refund_unused and package["balance_cents"] > 0:
                refund_cents = d.div_round_half_up(
                    package["price_paid_cents"]
                    * package["balance_cents"],
                    package["face_value_cents"])
            self.store.update("packages", package_id, {
                "status": "cancelled", "balance_cents": 0})
            if package["balance_cents"]:
                self.store.insert("package_ledger", {
                    "package_id": package_id, "order_id": None,
                    "delta_cents": -package["balance_cents"],
                    "balance_after_cents": 0, "kind": "cancel",
                    "idempotency_key": "", "created_at": self._stamp()})
            if refund_cents > 0:
                self._record_payout(
                    package["customer_id"], "package-refund",
                    package_id, refund_cents, method,
                    reason="unused package credit refunded")
            result = self.get_package(package_id)
            result["refund_cents"] = refund_cents
            return result

    def expire_packages(self, on=None):
        on = d.parse_date(on, "on", required=False) or self.today()
        expired = []
        with self.store.transaction():
            for package in self.store.all("packages"):
                if package["status"] == "active" and \
                        self._package_expired(package, on):
                    self.store.update("packages", package["id"],
                                      {"status": "expired"})
                    expired.append(package["id"])
        return expired

    def list_packages(self, customer_id=None, status=None):
        rows = self.store.all("packages")
        if customer_id is not None:
            rows = [r for r in rows if r["customer_id"] == customer_id]
        if status:
            d.require_choice(status, "status", d.PACKAGE_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        return rows

    def package_ledger(self, package_id=None):
        rows = self.store.all("package_ledger")
        if package_id is not None:
            rows = [r for r in rows if r["package_id"] == package_id]
        return rows

    def redeem_loyalty(self, order_id, points):
        """Redeem loyalty points against an order balance."""
        d.require_int(points, "points", 1, 1000000)
        with self.store.transaction():
            order = self._require("orders", order_id, "order")
            if order["status"] in ("cancelled", "disposed"):
                raise ConflictError(
                    f"cannot redeem on a {order['status']} order",
                    "STATE")
            customer = self.get_customer(order["customer_id"])
            if points > customer["loyalty_points"]:
                raise ConflictError(
                    f"customer has only {customer['loyalty_points']} "
                    f"points", "LOYALTY")
            value = points * self._setting_int(
                "loyalty_point_value_cents")
            if value <= 0:
                raise ConflictError(
                    "loyalty points currently have no redemption value",
                    "LOYALTY")
            due = self.order_balance_due(order)
            if value > due:
                raise ConflictError(
                    "redemption value exceeds the balance due",
                    "OVERPAY")
            balance = customer["loyalty_points"] - points
            self.store.update("customers", customer["id"],
                              {"loyalty_points": balance})
            self.store.update("orders", order_id, {
                "loyalty_redeemed_cents":
                    order["loyalty_redeemed_cents"] + value})
            self.store.insert("loyalty_ledger", {
                "customer_id": customer["id"], "order_id": order_id,
                "points_delta": -points, "balance_after": balance,
                "kind": "redeem", "reason": "order redemption",
                "created_at": self._stamp()})
            return self.get_order(order_id)

    # Invoices ---------------------------------------------------------------
    def _invoice_lines(self, order):
        lines = []
        for garment in self.order_garments(order["id"]):
            lines.append({
                "description": (
                    f"{garment['garment_type']} "
                    f"({garment['service_type']}) "
                    f"tag {garment['tag_code']}"),
                "quantity": garment["quantity"],
                "amount_cents": garment["line_total_cents"]})
        if order["surcharge_cents"]:
            lines.append({"description": f"{order['rush']} surcharge",
                          "quantity": 1,
                          "amount_cents": order["surcharge_cents"]})
        if order["discount_cents"]:
            lines.append({"description": "Discount", "quantity": 1,
                          "amount_cents": -order["discount_cents"]})
        if order["delivery_fee_cents"]:
            lines.append({"description": "Delivery/pickup fees",
                          "quantity": 1,
                          "amount_cents":
                              order["delivery_fee_cents"]})
        if order["storage_fee_cents"]:
            lines.append({"description": "Storage fees",
                          "quantity": 1,
                          "amount_cents": order["storage_fee_cents"]})
        return lines

    def _sync_open_invoice(self, order_id):
        """Keep an open invoice equal to the order's current total
        (storage fees and delivery fees charged after invoicing),
        instead of letting it go stale."""
        order = self._require("orders", order_id, "order")
        invoices = [i for i in self.store.all("invoices")
                    if i["order_id"] == order_id]
        open_invoice = next(
            (i for i in invoices if i["status"] == "open"), None)
        if open_invoice is None:
            return None
        paid_total = sum(i["total_cents"] for i in invoices
                         if i["status"] == "paid")
        gross = (order["total_cents"] + order["storage_fee_cents"]
                 - paid_total)
        if gross <= 0 or gross == open_invoice["total_cents"]:
            return open_invoice
        net, vat = d.vat_split(gross, open_invoice["vat_bps"])
        lines = (self._invoice_lines(order) if not paid_total else
                 [{"description": "Additional charges",
                   "quantity": 1, "amount_cents": gross}])
        return self.store.update("invoices", open_invoice["id"], {
            "subtotal_cents": net, "vat_cents": vat,
            "total_cents": gross, "lines": lines})

    def create_invoice(self, order_id, issued_on=None):
        """Sequential VAT invoice for an order. Prices are
        VAT-inclusive; the invoice splits net/VAT. One open invoice
        per order; numbers are never reused, even after voiding.
        Charges that arise after an invoice was paid (storage,
        delivery fees) get a supplementary invoice for the
        additional amount."""
        with self.store.transaction():
            order = self._require("orders", order_id, "order")
            if order["status"] == "cancelled":
                raise ConflictError(
                    "cannot invoice a cancelled order", "STATE")
            live = [i for i in self.store.all("invoices")
                    if i["order_id"] == order_id
                    and i["status"] != "void"]
            for existing in live:
                if existing["status"] == "open":
                    raise ConflictError(
                        f"order already has invoice "
                        f"{existing['number']}", "DUPLICATE")
            paid_total = sum(i["total_cents"] for i in live)
            gross = (order["total_cents"]
                     + order["storage_fee_cents"] - paid_total)
            if gross <= 0:
                if live:
                    raise ConflictError(
                        f"order already has invoice "
                        f"{live[-1]['number']} covering the full "
                        f"amount", "DUPLICATE")
                raise ConflictError(
                    "invoice total must be more than zero", "TOTAL")
            if gross > d.MAX_MONEY_CENTS:
                raise ValidationError(
                    "invoice total exceeds the maximum amount",
                    "RANGE")
            issued = d.parse_date(issued_on, "issued_on",
                                  required=False) or self.today()
            vat_bps = self._setting_int("vat_bps")
            net, vat = d.vat_split(gross, vat_bps)
            seq = self.store.next_counter("invoice")
            lines = (self._invoice_lines(order) if not paid_total else
                     [{"description": "Additional charges",
                       "quantity": 1, "amount_cents": gross}])
            return self.store.insert("invoices", {
                "number": f"INV-{seq:04d}", "order_id": order_id,
                "customer_id": order["customer_id"],
                "issued_on": issued.isoformat(),
                "due_on": (issued + timedelta(
                    days=self._setting_int("invoice_due_days"))
                ).isoformat(),
                "status": "open",
                "currency": self.settings()["currency"],
                "subtotal_cents": net, "vat_bps": vat_bps,
                "vat_cents": vat, "total_cents": gross,
                "lines": lines, "created_at": self._stamp()})

    def list_invoices(self, order_id=None, status=None):
        rows = self.store.all("invoices")
        if order_id is not None:
            rows = [r for r in rows if r["order_id"] == order_id]
        if status:
            d.require_choice(status, "status", d.INVOICE_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        return rows

    def set_invoice_status(self, invoice_id, status, method="cash",
                           record_payment=True):
        """open -> paid (records the outstanding payment unless told
        not to) or open -> void. A paid invoice cannot reopen. The
        recorded payment never exceeds the invoice total; charges
        beyond it belong on a supplementary invoice."""
        d.require_choice(status, "status", d.INVOICE_STATUSES)
        d.require_bool(record_payment, "record_payment")
        if status == "paid":
            # Validated even when nothing is due and no payment
            # will be recorded.
            d.require_choice(method, "method", d.PAYMENT_METHODS)
        with self.store.transaction():
            invoice = self.get_invoice(invoice_id)
            current = invoice["status"]
            if current == status:
                return invoice
            if current == "paid":
                raise ConflictError(
                    "a paid invoice cannot change status; issue a "
                    "refund instead", "STATE")
            if current == "void":
                raise ConflictError("a void invoice is final", "STATE")
            if status == "open":
                raise ConflictError("invoice is already open", "STATE")
            if status == "paid" and record_payment:
                order = self._require("orders", invoice["order_id"],
                                      "order")
                due = self.order_balance_due(order)
                amount = min(due, invoice["total_cents"])
                if amount > 0:
                    self.add_payment(amount, order_id=order["id"],
                                     kind="order", method=method,
                                     notes=f"invoice "
                                           f"{invoice['number']}")
            return self.store.update("invoices", invoice_id,
                                     {"status": status})

    # -- claims -----------------------------------------------------------------
    def add_claim(self, order_id, kind, description, claimed_cents,
                  garment_id=None):
        d.require_choice(kind, "kind", d.CLAIM_KINDS)
        d.require_money(claimed_cents, "claimed_cents", 1)
        description = d.require_text(description, "description")
        with self.store.transaction():
            order = self._require("orders", order_id, "order")
            if order["status"] in ("cancelled", "disposed"):
                raise ConflictError(
                    f"cannot open a claim on a {order['status']} "
                    f"order", "STATE")
            cleaning_charge = order["subtotal_cents"]
            if garment_id is not None:
                garment = self.get_garment(garment_id)
                if garment["order_id"] != order_id:
                    raise ValidationError(
                        "garment is not on this order", "REFERENCE")
                cleaning_charge = garment["line_total_cents"]
            multiple = self._setting_int("claim_cap_multiple")
            cap = min(d.MAX_MONEY_CENTS, cleaning_charge * multiple)
            return self.store.insert("claims", {
                "order_id": order_id,
                "customer_id": order["customer_id"],
                "garment_id": garment_id, "kind": kind,
                "description": description,
                "claimed_cents": claimed_cents,
                "cleaning_charge_cents": cleaning_charge,
                # Recorded so backup validation can verify the cap
                # even if the setting changes later.
                "cap_multiple": multiple,
                "cap_cents": cap, "approved_cents": 0,
                "paid_cents": 0, "status": "open",
                "created_at": self._stamp(), "resolved_at": ""})

    def set_claim_status(self, claim_id, status, approved_cents=None):
        """open -> investigating -> approved/rejected; approved ->
        paid happens through pay_claim. Compensation is capped at
        the liability cap and at the amount claimed."""
        d.require_choice(status, "status", d.CLAIM_STATUSES)
        with self.store.transaction():
            claim = self.get_claim(claim_id)
            current = claim["status"]
            allowed = {"open": ("investigating", "approved",
                                "rejected"),
                       "investigating": ("approved", "rejected"),
                       "approved": (),
                       "rejected": (),
                       "paid": ()}
            if status not in allowed[current]:
                raise ConflictError(
                    f"claim cannot move from {current} to {status}",
                    "STATE")
            changes = {"status": status}
            if status == "approved":
                if approved_cents is None:
                    approved_cents = min(claim["claimed_cents"],
                                         claim["cap_cents"])
                d.require_money(approved_cents, "approved_cents", 1)
                if approved_cents > claim["cap_cents"]:
                    raise ConflictError(
                        f"compensation {approved_cents} exceeds the "
                        f"liability cap {claim['cap_cents']} "
                        f"({self._setting_int('claim_cap_multiple')}x "
                        f"the cleaning charge)", "CAP")
                if approved_cents > claim["claimed_cents"]:
                    raise ConflictError(
                        "compensation cannot exceed the amount claimed",
                        "CAP")
                # The liability cap is aggregate: splitting one
                # loss into several claims cannot multiply it.
                order = self._require("orders", claim["order_id"],
                                      "order")
                multiple = self._setting_int("claim_cap_multiple")
                order_cap = min(d.MAX_MONEY_CENTS,
                                order["subtotal_cents"] * multiple)
                others = [c for c in self.store.all("claims")
                          if c["order_id"] == claim["order_id"]
                          and c["id"] != claim_id
                          and c["status"] in ("approved", "paid")]
                approved_others = sum(
                    max(c["approved_cents"], c["paid_cents"])
                    for c in others)
                if approved_others + approved_cents > order_cap:
                    raise ConflictError(
                        f"aggregate compensation on this order "
                        f"would exceed the liability cap "
                        f"{order_cap}", "CAP")
                if claim["garment_id"] is not None:
                    garment = self.get_garment(claim["garment_id"])
                    garment_cap = min(
                        d.MAX_MONEY_CENTS,
                        garment["line_total_cents"] * multiple)
                    garment_others = sum(
                        max(c["approved_cents"], c["paid_cents"])
                        for c in others
                        if c["garment_id"] == claim["garment_id"])
                    if garment_others + approved_cents > garment_cap:
                        raise ConflictError(
                            f"aggregate compensation on this garment "
                            f"would exceed the liability cap "
                            f"{garment_cap}", "CAP")
                changes["approved_cents"] = approved_cents
            if status in ("approved", "rejected"):
                changes["resolved_at"] = self.now().isoformat()
            return self.store.update("claims", claim_id, changes)

    def pay_claim(self, claim_id, amount_cents=None, method="cash"):
        d.require_choice(method, "method",
                         ("cash", "card", "bank-transfer", "other"))
        with self.store.transaction():
            claim = self.get_claim(claim_id)
            if claim["status"] != "approved":
                raise ConflictError(
                    f"only an approved claim can be paid (claim is "
                    f"{claim['status']})", "STATE")
            remaining = claim["approved_cents"] - claim["paid_cents"]
            if amount_cents is None:
                amount_cents = remaining
            d.require_money(amount_cents, "amount_cents", 1)
            if amount_cents > remaining:
                raise ConflictError(
                    "claim payment exceeds the approved compensation",
                    "CAP")
            paid = claim["paid_cents"] + amount_cents
            # Record the cash-out so end-of-day cash is correct.
            self._record_payout(
                claim["customer_id"], "claim", claim_id,
                amount_cents, method,
                reason=f"claim {claim_id} compensation")
            return self.store.update("claims", claim_id, {
                "paid_cents": paid,
                "status": "paid" if paid == claim["approved_cents"]
                else "approved",
                "resolved_at": self.now().isoformat()})

    def list_claims(self, status=None, order_id=None):
        rows = self.store.all("claims")
        if status:
            d.require_choice(status, "status", d.CLAIM_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if order_id is not None:
            rows = [r for r in rows if r["order_id"] == order_id]
        return rows

    # -- deliveries & routes ------------------------------------------------------
    def schedule_delivery(self, order_id, kind, scheduled_at,
                          address=None, zone=None, fee_cents=None,
                          notes=""):
        d.require_choice(kind, "kind", d.DELIVERY_KINDS)
        with self.store.transaction():
            order = self._require("orders", order_id, "order")
            if order["status"] in ("cancelled", "disposed",
                                   "picked-up", "delivered"):
                raise ConflictError(
                    f"cannot schedule {kind} for a {order['status']} "
                    f"order", "STATE")
            customer = self.get_customer(order["customer_id"])
            when = self._timestamp(scheduled_at, "scheduled_at")
            if when < self.now() - timedelta(hours=1):
                raise ValidationError(
                    "scheduled_at is in the past", "DATE")
            address = (d.optional_text(address, "address", 500)
                       if address is not None else customer["address"])
            if not address:
                raise ValidationError(
                    "delivery/pickup needs an address", "ADDRESS")
            zone_value = (d.require_choice(zone, "zone", d.ZONES)
                          if zone is not None else customer["zone"])
            if fee_cents is None:
                if kind == "delivery" and order["delivery_requested"] \
                        and order["delivery_fee_cents"]:
                    fee_cents = 0  # already charged at intake
                elif order["subtotal_cents"] >= self._setting_int(
                        "delivery_free_threshold_cents"):
                    fee_cents = 0
                else:
                    fee_cents = self._setting_int("delivery_fee_cents")
            d.require_money(fee_cents, "fee_cents")
            for stop in self.store.all("deliveries"):
                if stop["order_id"] == order_id \
                        and stop["kind"] == kind \
                        and stop["status"] in ("scheduled",
                                               "en-route"):
                    raise ConflictError(
                        f"a {kind} stop is already scheduled for "
                        f"this order; reschedule or cancel it first",
                        "DUPLICATE")
            if fee_cents:
                # The fee is charged to the order when the stop is
                # scheduled, so it is in the balance due (and any
                # open invoice) before handover, and completing the
                # stop can never waive it. Cancelling the stop
                # removes the charge again.
                if order["total_cents"] + fee_cents \
                        > d.MAX_MONEY_CENTS:
                    raise ValidationError(
                        "order total exceeds the maximum amount",
                        "RANGE")
                self.store.update("orders", order_id, {
                    "delivery_fee_cents":
                        order["delivery_fee_cents"] + fee_cents,
                    "total_cents": order["total_cents"] + fee_cents})
                self._sync_open_invoice(order_id)
            return self.store.insert("deliveries", {
                "order_id": order_id,
                "customer_id": order["customer_id"], "kind": kind,
                "scheduled_at": when.isoformat(), "address": address,
                "zone": zone_value, "fee_cents": fee_cents,
                "status": "scheduled", "route_id": None,
                "driver_id": None,
                "notes": d.optional_text(notes, "notes"),
                "completed_at": "", "created_at": self._stamp()})

    def create_route(self, on_date, zone, delivery_ids, driver_id=None):
        """Group same-day, same-zone stops into one driver route."""
        day = d.parse_date(on_date, "on_date")
        d.require_choice(zone, "zone", d.ZONES)
        if not isinstance(delivery_ids, (list, tuple)) \
                or not delivery_ids:
            raise ValidationError("a route needs delivery_ids",
                                  "REQUIRED")
        if len(set(delivery_ids)) != len(delivery_ids):
            raise ValidationError("duplicate delivery_ids", "DUPLICATE")
        if len(delivery_ids) > self._setting_int("max_route_stops"):
            raise ConflictError(
                f"route exceeds max_route_stops "
                f"({self._setting_int('max_route_stops')})", "CAPACITY")
        with self.store.transaction():
            if driver_id is not None:
                driver = self.get_staff(driver_id)
                if driver["role"] not in ("driver", "manager"):
                    raise ConflictError(
                        "route driver must have the driver role",
                        "ROLE")
            stops = []
            for did in delivery_ids:
                d.require_int(did, "delivery_id", 1)
                stop = self.get_delivery(did)
                if stop["status"] != "scheduled":
                    raise ConflictError(
                        f"delivery {did} is {stop['status']}", "STATE")
                if stop["route_id"] is not None:
                    raise ConflictError(
                        f"delivery {did} is already on a route",
                        "CONFLICT")
                stop_day = d.parse_timestamp(
                    stop["scheduled_at"]).astimezone(self._tz()).date()
                if stop_day != day:
                    raise ConflictError(
                        f"delivery {did} is scheduled on "
                        f"{stop_day.isoformat()}, not {day.isoformat()}",
                        "DATE")
                if stop["zone"] != zone:
                    raise ConflictError(
                        f"delivery {did} is in zone "
                        f"{stop['zone'] or '(none)'}, not {zone}",
                        "ZONE")
                stops.append(stop)
            route = self.store.insert("routes", {
                "on_date": day.isoformat(), "zone": zone,
                "driver_id": driver_id,
                "delivery_ids": list(delivery_ids),
                "status": "planned", "created_at": self._stamp()})
            for stop in stops:
                self.store.update("deliveries", stop["id"], {
                    "route_id": route["id"], "driver_id": driver_id})
            return route

    def set_delivery_status(self, delivery_id, status,
                            allow_balance=False, method="cash"):
        """scheduled -> en-route -> completed/failed; scheduled ->
        cancelled. Completing a delivery hands over a ready order;
        completing a pickup stop just records the collection."""
        d.require_choice(status, "status", d.DELIVERY_STATUSES)
        d.require_bool(allow_balance, "allow_balance")
        with self.store.transaction():
            stop = self.get_delivery(delivery_id)
            d.require_choice(method, "method", d.PAYOUT_METHODS)
            allowed = {"scheduled": ("en-route", "completed",
                                     "cancelled", "failed"),
                       "en-route": ("completed", "failed"),
                       "completed": (),
                       "failed": ("scheduled", "cancelled"),
                       "cancelled": ()}
            if status not in allowed[stop["status"]]:
                raise ConflictError(
                    f"delivery cannot move from {stop['status']} to "
                    f"{status}", "STATE")
            if status == "completed" and stop["kind"] == "delivery":
                # Raises unless the order is ready / balance settled
                # (the stop fee is already in the balance due).
                self.deliver_order(stop["order_id"],
                                   allow_balance=allow_balance)
            if status == "cancelled" and stop["fee_cents"]:
                order = self._require("orders", stop["order_id"],
                                      "order")
                self.store.update("orders", order["id"], {
                    "delivery_fee_cents": max(
                        0, order["delivery_fee_cents"]
                        - stop["fee_cents"]),
                    "total_cents": order["total_cents"]
                    - stop["fee_cents"]})
                self._sync_open_invoice(order["id"])
                self._credit_excess(order["id"], method=method)
            changes = {"status": status}
            if status == "completed":
                changes["completed_at"] = self.now().isoformat()
            return self.store.update("deliveries", delivery_id, changes)

    def list_deliveries(self, status=None, kind=None, on_date=None,
                        zone=None):
        rows = self.store.all("deliveries")
        if status:
            d.require_choice(status, "status", d.DELIVERY_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if kind:
            d.require_choice(kind, "kind", d.DELIVERY_KINDS)
            rows = [r for r in rows if r["kind"] == kind]
        if on_date:
            day = d.parse_date(on_date, "on_date")
            rows = [r for r in rows
                    if d.parse_timestamp(r["scheduled_at"])
                    .astimezone(self._tz()).date() == day]
        if zone is not None:
            rows = [r for r in rows if r["zone"] == zone]
        rows.sort(key=lambda r: r["scheduled_at"])
        return rows

    def list_routes(self, on_date=None):
        rows = self.store.all("routes")
        if on_date:
            day = d.date_str(on_date, "on_date")
            rows = [r for r in rows if r["on_date"] == day]
        return rows

    def customer_statement(self, customer_id):
        customer = self.get_customer(customer_id)
        orders = [o for o in self.store.all("orders")
                  if o["customer_id"] == customer_id]
        return {
            "customer": customer,
            "orders": [{
                "id": o["id"], "ticket_number": o["ticket_number"],
                "status": o["status"], "intake_at": o["intake_at"],
                "total_cents": o["total_cents"]
                + o["storage_fee_cents"],
                "balance_due_cents": self.order_balance_due(o),
            } for o in orders],
            "payments": self.list_payments(customer_id=customer_id),
            "packages": self.list_packages(customer_id=customer_id),
            "account_balance_cents": customer["account_balance_cents"],
            "loyalty_points": customer["loyalty_points"],
            "open_balance_cents": sum(
                self.order_balance_due(o) for o in orders
                if o["status"] not in ("cancelled", "disposed")),
        }
