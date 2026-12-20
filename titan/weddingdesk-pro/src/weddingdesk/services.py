"""Business rules for WeddingDesk Pro.

Every mutation validates input, checks referential integrity and
conflicts, and runs in a transaction. Money is integer cents.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import domain as d
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


class WeddingService:
    def __init__(self, db_path="weddingdesk.db", clock=None):
        self.store = Store(db_path)
        # Default clock is studio-local time, so "today" (overdue
        # flags, refund tiers) flips at local midnight, not UTC (M14).
        self._clock = clock or (lambda: datetime.now().astimezone())

    def close(self):
        self.store.close()

    def now(self):
        value = self._clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def _tz(self):
        name = self.settings().get("timezone", "")
        if name:
            from zoneinfo import ZoneInfo
            return ZoneInfo(name)
        return datetime.now().astimezone().tzinfo

    def today(self):
        name = self.settings().get("timezone", "")
        if name:
            from zoneinfo import ZoneInfo
            return self.now().astimezone(ZoneInfo(name)).date()
        value = self._clock()
        # An injected clock's own timezone is the studio timezone.
        return value.date()

    def _timestamp(self, value, field="timestamp"):
        return d.parse_timestamp(value, field, tz=self._tz())

    def _stamp(self):
        return self.now().isoformat()

    # -- settings -----------------------------------------------------
    def settings(self):
        return self.store.settings()

    def update_settings(self, **values):
        cleaned = d.validate_settings(values)
        with self.store.transaction():
            for key, value in cleaned.items():
                self.store.set_setting(key, value)
        return self.settings()

    def _setting_int(self, key):
        return int(self.settings()[key])

    # -- generic helpers ----------------------------------------------
    def _require(self, table, row_id, label):
        d.require_int(row_id, f"{label}_id", 1)
        row = self.store.get(table, row_id)
        if row is None:
            raise NotFoundError(f"{label} {row_id} not found", "NOT_FOUND")
        return row

    def get_wedding(self, wedding_id):
        return self._require("weddings", wedding_id, "wedding")

    def get_vendor(self, vendor_id):
        return self._require("vendors", vendor_id, "vendor")

    def get_guest(self, guest_id):
        return self._require("guests", guest_id, "guest")

    def get_staff(self, staff_id):
        return self._require("staff", staff_id, "staff")

    def get_item(self, item_id):
        return self._require("inventory_items", item_id, "item")

    # New work is refused on finished weddings (C4/M9): a cancelled
    # or completed wedding accepts corrections and refunds-by-
    # override, not new bookings/guests/payments/invoices/tasks.
    def _require_live(self, wedding, action):
        if wedding["status"] in ("cancelled", "completed"):
            raise ConflictError(
                f"cannot {action} on a {wedding['status']} wedding",
                "STATE")
        return wedding

    def _confirmed_heads(self, wedding_id, exclude_guest=None):
        heads = 0
        for guest in self.store.all(
                "guests", "wedding_id = ?", (wedding_id,)):
            if guest["rsvp_status"] != "confirmed":
                continue
            if exclude_guest is not None \
                    and guest["id"] == exclude_guest:
                continue
            heads += 1 + (1 if guest["plus_one"] else 0)
        return heads

    def _check_confirmed_capacity(self, wedding, resulting_heads):
        capacity = wedding["venue_capacity"]
        if capacity is not None and resulting_heads > capacity:
            raise ConflictError(
                f"confirmed guests ({resulting_heads} heads) exceed "
                f"venue capacity {capacity}", "CAPACITY")

    def _validate_wedding_conflicts(self, wedding):
        """Re-check vendor/inventory/staff conflicts for a wedding.

        Used when the wedding date moves and when a cancelled
        wedding is revived, so neither can smuggle in a double
        booking that the original checks would have refused (C4).
        Caller must hold a transaction.
        """
        wedding_id = wedding["id"]
        if wedding["wedding_date"]:
            for booking in self.store.all(
                    "vendor_bookings", "wedding_id = ?", (wedding_id,)):
                if booking["contract_status"] not in \
                        d.BLOCKING_CONTRACT_STATUSES:
                    continue
                clash = self._vendor_clash(
                    booking["vendor_id"], wedding["wedding_date"],
                    exclude_wedding=wedding_id)
                if clash:
                    vendor = self.store.get("vendors",
                                            booking["vendor_id"])
                    raise ConflictError(
                        f"vendor {vendor['name'] if vendor else ''} "
                        f"is already booked for wedding {clash['id']} "
                        f"on {wedding['wedding_date']}",
                        "DOUBLE_BOOKED")
        for res in self.store.all(
                "reservations", "wedding_id = ?", (wedding_id,)):
            if res["status"] not in ("reserved", "partially-returned"):
                continue
            item = self.store.get("inventory_items", res["item_id"])
            if item is None:
                continue
            when = res["reserved_on"] or wedding["wedding_date"]
            taken = self._stock_taken(res["item_id"], when,
                                      exclude_wedding=wedding_id)
            outstanding = res["quantity"] - res["returned_qty"] \
                - res["damaged_qty"] - res["lost_qty"]
            if taken + outstanding > item["quantity"]:
                raise ConflictError(
                    f"only {item['quantity'] - taken} of "
                    f"{item['name']} left on {when or 'any date'}",
                    "STOCK")
        for assignment in self.store.all(
                "assignments", "wedding_id = ?", (wedding_id,)):
            if not assignment["shift_starts_at"] \
                    or not assignment["shift_ends_at"]:
                continue
            start = d.parse_timestamp(assignment["shift_starts_at"])
            end = d.parse_timestamp(assignment["shift_ends_at"])
            for other in self.store.all(
                    "assignments", "staff_id = ?",
                    (assignment["staff_id"],)):
                if other["id"] == assignment["id"] \
                        or other["wedding_id"] == wedding_id:
                    continue
                if not other["shift_starts_at"] \
                        or not other["shift_ends_at"]:
                    continue
                other_wedding = self.store.get(
                    "weddings", other["wedding_id"])
                if other_wedding and \
                        other_wedding["status"] == "cancelled":
                    continue
                o_start = d.parse_timestamp(other["shift_starts_at"])
                o_end = d.parse_timestamp(other["shift_ends_at"])
                if start < o_end and o_start < end:
                    raise ConflictError(
                        "staff member already has an overlapping "
                        "shift", "DOUBLE_BOOKED")

    # -- weddings / couples -------------------------------------------
    def add_wedding(self, partner1_name, partner2_name="", email="",
                    phone="", wedding_date="", venue_name="",
                    venue_capacity=None, guest_estimate=0,
                    package_tier="full", package_price_cents=0,
                    currency=None, status="lead", source="other",
                    contingency_percent=None, notes=""):
        values = {
            "partner1_name": d.require_text(partner1_name, "partner1_name",
                                            200),
            "partner2_name": d.optional_text(partner2_name,
                                             "partner2_name", 200),
            "email": d.optional_email(email),
            "phone": d.optional_phone(phone),
            "wedding_date": d.date_str(wedding_date, "wedding_date",
                                       required=False),
            "venue_name": d.optional_text(venue_name, "venue_name", 300),
            "venue_capacity": d.optional_int(venue_capacity,
                                             "venue_capacity", 1, 100000),
            "guest_estimate": d.require_int(guest_estimate,
                                            "guest_estimate", 0, 100000),
            "package_tier": d.require_choice(package_tier, "package_tier",
                                             d.PACKAGE_TIERS),
            "package_price_cents": d.require_money(package_price_cents,
                                                   "package_price_cents"),
            "currency": d.validate_currency(
                currency or self.settings()["currency"]),
            "status": d.require_choice(status, "status",
                                       d.WEDDING_STATUSES),
            "source": d.require_choice(source, "source", d.LEAD_SOURCES),
            "contingency_percent": (
                self._setting_int("contingency_percent")
                if contingency_percent is None else d.require_int(
                    contingency_percent, "contingency_percent", 0, 100)),
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp(),
        }
        # Creation is not a pipeline bypass (M1): a wedding cannot be
        # born completed/cancelled, and booked-or-later needs a date.
        if values["status"] in ("completed", "cancelled"):
            raise ValidationError(
                f"a new wedding cannot start as {values['status']}; "
                f"create it as a lead and move it through the "
                f"pipeline", "STATUS")
        if values["status"] in ("booked", "planning", "final-week") \
                and not values["wedding_date"]:
            raise ValidationError(
                "a wedding date is required before booking", "REQUIRED")
        self._check_capacity(values["guest_estimate"],
                             values["venue_capacity"])
        with self.store.transaction():
            row_id = self.store.insert("weddings", values)
        wedding = self.get_wedding(row_id)
        warnings = []
        if wedding["wedding_date"] and wedding["status"] in \
                d.ACTIVE_WEDDING_STATUSES and d.parse_date(
                    wedding["wedding_date"]) < self.today():
            warnings.append(
                "wedding date is in the past for an active wedding")
        wedding["warnings"] = warnings
        return wedding

    @staticmethod
    def _check_capacity(guests, capacity):
        if capacity is not None and guests > capacity:
            raise ConflictError(
                f"guest count {guests} exceeds venue capacity {capacity}",
                "CAPACITY")

    _WEDDING_FIELDS = {
        "partner1_name", "partner2_name", "email", "phone", "wedding_date",
        "venue_name", "venue_capacity", "guest_estimate", "package_tier",
        "package_price_cents", "currency", "source",
        "contingency_percent", "notes"}

    def update_wedding(self, wedding_id, **changes):
        wedding = self.get_wedding(wedding_id)
        unknown = set(changes) - self._WEDDING_FIELDS
        if unknown:
            raise ValidationError(
                f"cannot update wedding fields: "
                f"{', '.join(sorted(unknown))}", "FIELD")
        cleaned = {}
        for key, value in changes.items():
            if key == "partner1_name":
                cleaned[key] = d.require_text(value, key, 200)
            elif key in ("partner2_name", "venue_name"):
                cleaned[key] = d.optional_text(value, key, 300)
            elif key == "email":
                cleaned[key] = d.optional_email(value)
            elif key == "phone":
                cleaned[key] = d.optional_phone(value)
            elif key == "wedding_date":
                cleaned[key] = d.date_str(value, key, required=False)
            elif key == "venue_capacity":
                cleaned[key] = d.optional_int(value, key, 1, 100000)
            elif key == "guest_estimate":
                cleaned[key] = d.require_int(value, key, 0, 100000)
            elif key == "package_tier":
                cleaned[key] = d.require_choice(value, key,
                                                d.PACKAGE_TIERS)
            elif key == "package_price_cents":
                cleaned[key] = d.require_money(value, key)
            elif key == "currency":
                cleaned[key] = d.validate_currency(value)
            elif key == "source":
                cleaned[key] = d.require_choice(value, key, d.LEAD_SOURCES)
            elif key == "contingency_percent":
                cleaned[key] = d.require_int(value, key, 0, 100)
            else:
                cleaned[key] = d.optional_text(value, key)
        with self.store.transaction():
            # Re-read inside the transaction: every state-dependent
            # check below must see committed state (M10).
            wedding = self.get_wedding(wedding_id)
            merged = {**wedding, **cleaned}
            self._check_capacity(merged["guest_estimate"],
                                 merged["venue_capacity"])
            # Lowering capacity below confirmed heads is refused,
            # not silently accepted (M3).
            self._check_confirmed_capacity(
                merged, self._confirmed_heads(wedding_id))
            if "currency" in cleaned and \
                    cleaned["currency"] != wedding["currency"]:
                # Normalized comparison: 'usd' over 'USD' is a no-op,
                # not a lock violation. Invoices/refunds lock too,
                # not just payments (M4).
                for table in ("payments", "invoices", "refunds"):
                    if self.store.all(table, "wedding_id = ?",
                                      (wedding_id,)):
                        raise ConflictError(
                            "currency is locked once payments, "
                            "invoices or refunds exist",
                            "CURRENCY_LOCKED")
            if "wedding_date" in cleaned and not cleaned["wedding_date"] \
                    and wedding["status"] in (
                        "booked", "planning", "final-week",
                        "completed"):
                raise ValidationError(
                    "a booked wedding must keep its wedding date",
                    "REQUIRED")
            date_changed = "wedding_date" in cleaned and \
                cleaned["wedding_date"] != wedding["wedding_date"]
            self.store.update("weddings", wedding_id, cleaned)
            if date_changed:
                # Reservations pinned to the old wedding date follow
                # the wedding; custom-dated ones stay put.
                if wedding["wedding_date"]:
                    for res in self.store.all(
                            "reservations", "wedding_id = ?",
                            (wedding_id,)):
                        if res["status"] in ("reserved",
                                             "partially-returned") \
                                and res["reserved_on"] == \
                                wedding["wedding_date"]:
                            self.store.update(
                                "reservations", res["id"],
                                {"reserved_on":
                                 cleaned["wedding_date"]})
                # Checklist due dates re-anchor to the new date (M15).
                self._reanchor_checklist(
                    wedding_id, cleaned["wedding_date"])
                if wedding["status"] != "cancelled":
                    # A date move must not smuggle in a vendor,
                    # stock or staff clash (C4).
                    self._validate_wedding_conflicts(
                        self.get_wedding(wedding_id))
        return self.get_wedding(wedding_id)

    def _reanchor_checklist(self, wedding_id, wedding_date):
        """Move open template tasks to match the (new) wedding date."""
        if not wedding_date:
            return 0
        wedding_day = d.parse_date(wedding_date)
        moved = 0
        for task in self.store.all("tasks", "wedding_id = ?",
                                   (wedding_id,)):
            key = task["template_key"]
            if not key or task["status"] not in ("open",
                                                 "in-progress"):
                continue
            try:
                months = int(key.split(":", 1)[0])
            except ValueError:
                continue
            due = d.months_before(wedding_day, months).isoformat()
            if due != task["due_on"]:
                self.store.update("tasks", task["id"],
                                  {"due_on": due})
                moved += 1
        return moved

    def set_wedding_status(self, wedding_id, status):
        d.require_choice(status, "status", d.WEDDING_STATUSES)
        with self.store.transaction():
            wedding = self.get_wedding(wedding_id)
            if status == wedding["status"]:
                return wedding
            allowed = d.STATUS_TRANSITIONS[wedding["status"]]
            if status not in allowed:
                raise ConflictError(
                    f"cannot move wedding from {wedding['status']} "
                    f"to {status}", "STATUS")
            if status in ("booked", "planning", "final-week",
                          "completed") \
                    and not wedding["wedding_date"]:
                raise ValidationError(
                    "a wedding date is required before booking",
                    "REQUIRED")
            self.store.update("weddings", wedding_id,
                              {"status": status})
            if wedding["status"] == "cancelled":
                # Reviving a cancelled wedding re-validates every
                # vendor/stock/staff commitment it still holds, so
                # it cannot resurrect into a double booking (C4).
                self._validate_wedding_conflicts(
                    self.get_wedding(wedding_id))
        return self.get_wedding(wedding_id)

    def delete_wedding(self, wedding_id):
        """Delete a wedding and everything attached to it."""
        self.get_wedding(wedding_id)
        with self.store.transaction():
            invoice_ids = [r["id"] for r in self.store.all(
                "invoices", "wedding_id = ?", (wedding_id,))]
            for invoice_id in invoice_ids:
                self.store.execute(
                    "DELETE FROM invoice_lines WHERE invoice_id = ?",
                    (invoice_id,))
            for table in ("payments", "refunds", "timeline_events",
                          "tasks", "guests", "seating_tables",
                          "budget_lines", "vendor_bookings",
                          "assignments", "reservations", "invoices"):
                self.store.execute(
                    f"DELETE FROM {table} WHERE wedding_id = ?",
                    (wedding_id,))
            self.store.delete("weddings", wedding_id)
        return {"deleted_wedding_id": wedding_id}

    def list_weddings(self, status=None, include_inactive=False):
        rows = self.store.all("weddings", order="wedding_date, id")
        if status:
            d.require_choice(status, "status", d.WEDDING_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        return rows

    def upcoming_weddings(self, days=90, today=None):
        d.require_int(days, "days", 0, 3650)
        start = today or self.today()
        end = start + timedelta(days=days)
        result = []
        for row in self.list_weddings():
            if row["status"] in d.ACTIVE_WEDDING_STATUSES \
                    and row["wedding_date"]:
                when = d.parse_date(row["wedding_date"])
                if start <= when <= end:
                    result.append({**row,
                                   "days_until": (when - start).days})
        return sorted(result, key=lambda r: r["wedding_date"])

    # -- vendors --------------------------------------------------------
    def add_vendor(self, name, category="other", contact_name="",
                   email="", phone="", rating=0, insurance_expires_on="",
                   license_expires_on="", notes=""):
        values = {
            "name": d.require_text(name, "name", 300),
            "category": d.require_choice(category, "category",
                                         d.VENDOR_CATEGORIES),
            "contact_name": d.optional_text(contact_name, "contact_name",
                                            200),
            "email": d.optional_email(email),
            "phone": d.optional_phone(phone),
            "rating": d.require_int(rating, "rating", 0, 5),
            "insurance_expires_on": d.date_str(
                insurance_expires_on, "insurance_expires_on",
                required=False),
            "license_expires_on": d.date_str(
                license_expires_on, "license_expires_on", required=False),
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp(),
        }
        with self.store.transaction():
            row_id = self.store.insert("vendors", values)
        return self.get_vendor(row_id)

    def update_vendor(self, vendor_id, **changes):
        self.get_vendor(vendor_id)
        allowed = {"name", "category", "contact_name", "email", "phone",
                   "rating", "insurance_expires_on", "license_expires_on",
                   "notes", "active"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update vendor fields: "
                f"{', '.join(sorted(unknown))}", "FIELD")
        cleaned = {}
        for key, value in changes.items():
            if key == "name":
                cleaned[key] = d.require_text(value, key, 300)
            elif key == "category":
                cleaned[key] = d.require_choice(value, key,
                                                d.VENDOR_CATEGORIES)
            elif key == "email":
                cleaned[key] = d.optional_email(value)
            elif key == "phone":
                cleaned[key] = d.optional_phone(value)
            elif key == "rating":
                cleaned[key] = d.require_int(value, key, 0, 5)
            elif key in ("insurance_expires_on", "license_expires_on"):
                cleaned[key] = d.date_str(value, key, required=False)
            elif key == "active":
                cleaned[key] = 1 if value else 0
            else:
                cleaned[key] = d.optional_text(value, key)
        with self.store.transaction():
            self.store.update("vendors", vendor_id, cleaned)
        return self.get_vendor(vendor_id)

    def list_vendors(self, category=None, include_inactive=False):
        rows = self.store.all("vendors", order="name, id")
        if category:
            d.require_choice(category, "category", d.VENDOR_CATEGORIES)
            rows = [r for r in rows if r["category"] == category]
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        return rows

    def delete_vendor(self, vendor_id):
        self.get_vendor(vendor_id)
        if self.store.all("vendor_bookings", "vendor_id = ?",
                          (vendor_id,)):
            raise ConflictError(
                "vendor has bookings; deactivate instead of "
                "deleting", "STATE")
        with self.store.transaction():
            self.store.delete("vendors", vendor_id)
        return {"deleted_vendor_id": vendor_id}

    def vendor_warnings(self, today=None, warn_days=None):
        """Expired / expiring insurance and licenses."""
        today = today or self.today()
        warn = (self._setting_int("insurance_warn_days")
                if warn_days is None else d.require_int(
                    warn_days, "warn_days", 0, 365))
        warnings = []
        for vendor in self.list_vendors():
            for field, label in (("insurance_expires_on", "insurance"),
                                 ("license_expires_on", "license")):
                if vendor[field]:
                    expires = d.parse_date(vendor[field])
                    days = (expires - today).days
                    if days < 0:
                        warnings.append({
                            "vendor_id": vendor["id"],
                            "vendor": vendor["name"], "kind": label,
                            "expires_on": vendor[field],
                            "days_left": days, "level": "expired"})
                    elif days <= warn:
                        warnings.append({
                            "vendor_id": vendor["id"],
                            "vendor": vendor["name"], "kind": label,
                            "expires_on": vendor[field],
                            "days_left": days, "level": "expiring"})
        return sorted(warnings, key=lambda w: w["days_left"])

    # -- vendor bookings --------------------------------------------------
    def book_vendor(self, wedding_id, vendor_id, contract_status="inquiry",
                    total_cents=0, deposit_cents=0, deposit_due_on="",
                    balance_due_on="", arrival_time="", notes="",
                    allow_double_book=False):
        d.require_choice(contract_status, "contract_status",
                         d.CONTRACT_STATUSES)
        total = d.require_money(total_cents, "total_cents")
        deposit = d.require_money(deposit_cents, "deposit_cents")
        if deposit > total:
            raise ValidationError("deposit cannot exceed total", "RANGE")
        if arrival_time:
            d.parse_time_of_day(arrival_time, "arrival_time")
        deposit_due = d.date_str(deposit_due_on, "deposit_due_on",
                                 required=False)
        balance_due = d.date_str(balance_due_on, "balance_due_on",
                                 required=False)
        if deposit_due and balance_due and deposit_due > balance_due:
            raise ValidationError(
                "deposit due date cannot be after balance due date",
                "RANGE")
        with self.store.transaction():
            wedding = self._require_live(
                self.get_wedding(wedding_id), "book a vendor")
            vendor = self.get_vendor(vendor_id)
            if not vendor["active"]:
                raise ConflictError("vendor is inactive", "INACTIVE")
            # Only contracted / paid-in-full bookings reserve the
            # date; an inquiry or quote neither blocks nor is
            # blocked (minor 1). Check inside the transaction (M10).
            if contract_status in d.BLOCKING_CONTRACT_STATUSES \
                    and wedding["wedding_date"] \
                    and not allow_double_book:
                clash = self._vendor_clash(
                    vendor_id, wedding["wedding_date"],
                    exclude_wedding=wedding_id)
                if clash:
                    raise ConflictError(
                        f"vendor {vendor['name']} is already booked "
                        f"for wedding {clash['id']} on "
                        f"{wedding['wedding_date']}", "DOUBLE_BOOKED")
            values = {
                "wedding_id": wedding_id, "vendor_id": vendor_id,
                "contract_status": contract_status,
                "total_cents": total, "deposit_cents": deposit,
                "deposit_due_on": deposit_due,
                "balance_due_on": balance_due,
                "arrival_time": arrival_time or "",
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp(),
            }
            row_id = self.store.insert("vendor_bookings", values)
            self._sync_vendor_payments(
                self._require("vendor_bookings", row_id,
                              "vendor booking"))
        return self._require("vendor_bookings", row_id, "vendor booking")

    def _sync_vendor_payments(self, booking):
        """Reconcile unpaid vendor payments with the booking (C3).

        Paid rows are history and never touched. Inquiry/quoted/
        cancelled bookings carry no unpaid schedule; contracted
        bookings carry deposit + balance rows matching the current
        total/deposit/due dates. Caller holds a transaction.
        """
        payments = self.store.all(
            "payments", "vendor_booking_id = ?", (booking["id"],))
        paid = [p for p in payments if p["paid_on"]]
        unpaid = [p for p in payments if not p["paid_on"]]
        if booking["contract_status"] not in \
                d.BLOCKING_CONTRACT_STATUSES:
            for payment in unpaid:
                self.store.delete("payments", payment["id"])
            return
        paid_total = sum(p["amount_cents"] for p in paid)
        if paid_total > booking["total_cents"]:
            raise ValidationError(
                "booking total cannot be less than the amount "
                "already paid to this vendor", "RANGE")
        paid_deposit = sum(p["amount_cents"] for p in paid
                           if p["label"] == "deposit")
        other_unpaid = [p for p in unpaid
                        if p["label"] not in ("deposit", "balance")]
        other_unpaid_total = sum(p["amount_cents"]
                                 for p in other_unpaid)
        needed = booking["total_cents"] - paid_total \
            - other_unpaid_total
        if needed < 0:
            raise ValidationError(
                "unpaid vendor payments already exceed the booking "
                "total; delete or adjust them first", "RANGE")
        deposit_due_amount = min(
            max(booking["deposit_cents"] - paid_deposit, 0), needed)
        targets = (("deposit", deposit_due_amount,
                    booking["deposit_due_on"]),
                   ("balance", needed - deposit_due_amount,
                    booking["balance_due_on"]))
        for label, amount, due_on in targets:
            rows = [p for p in unpaid if p["label"] == label]
            if amount <= 0:
                for row in rows:
                    self.store.delete("payments", row["id"])
                continue
            if rows:
                keep, extras = rows[0], rows[1:]
                self.store.update("payments", keep["id"], {
                    "amount_cents": amount, "due_on": due_on or ""})
                for row in extras:
                    self.store.delete("payments", row["id"])
            else:
                self._insert_payment(
                    booking["wedding_id"], booking["id"], "vendor",
                    label, amount, due_on or "")

    def _vendor_clash(self, vendor_id, wedding_date,
                      exclude_wedding=None):
        placeholders = ", ".join("?" for _ in
                                 d.BLOCKING_CONTRACT_STATUSES)
        rows = self.store.query(
            "SELECT w.* FROM vendor_bookings b JOIN weddings w "
            "ON w.id = b.wedding_id WHERE b.vendor_id = ? "
            f"AND b.contract_status IN ({placeholders}) "
            "AND w.status != 'cancelled' AND w.wedding_date = ?",
            (vendor_id, *d.BLOCKING_CONTRACT_STATUSES, wedding_date))
        for row in rows:
            if exclude_wedding is None or row["id"] != exclude_wedding:
                return row
        return None

    def update_vendor_booking(self, booking_id, **changes):
        booking = self._require("vendor_bookings", booking_id,
                                "vendor booking")
        allowed = {"contract_status", "total_cents", "deposit_cents",
                   "deposit_due_on", "balance_due_on", "arrival_time",
                   "notes"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update booking fields: "
                f"{', '.join(sorted(unknown))}", "FIELD")
        cleaned = {}
        for key, value in changes.items():
            if key == "contract_status":
                cleaned[key] = d.require_choice(value, key,
                                                d.CONTRACT_STATUSES)
            elif key in ("total_cents", "deposit_cents"):
                cleaned[key] = d.require_money(value, key)
            elif key in ("deposit_due_on", "balance_due_on"):
                cleaned[key] = d.date_str(value, key, required=False)
            elif key == "arrival_time":
                if value:
                    d.parse_time_of_day(value, key)
                cleaned[key] = value or ""
            else:
                cleaned[key] = d.optional_text(value, key)
        with self.store.transaction():
            booking = self._require("vendor_bookings", booking_id,
                                    "vendor booking")
            merged = {**booking, **cleaned}
            if merged["deposit_cents"] > merged["total_cents"]:
                raise ValidationError("deposit cannot exceed total",
                                      "RANGE")
            if merged["deposit_due_on"] and merged["balance_due_on"] \
                    and merged["deposit_due_on"] > \
                    merged["balance_due_on"]:
                raise ValidationError(
                    "deposit due date cannot be after balance due "
                    "date", "RANGE")
            wedding = self.get_wedding(booking["wedding_id"])
            if merged["contract_status"] != "cancelled" \
                    and wedding["status"] in ("cancelled",
                                              "completed"):
                raise ConflictError(
                    f"cannot keep a live vendor booking on a "
                    f"{wedding['status']} wedding", "STATE")
            if merged["contract_status"] in \
                    d.BLOCKING_CONTRACT_STATUSES \
                    and wedding["wedding_date"] \
                    and self._vendor_clash(
                        booking["vendor_id"], wedding["wedding_date"],
                        exclude_wedding=wedding["id"]):
                raise ConflictError("vendor is double-booked that date",
                                    "DOUBLE_BOOKED")
            self.store.update("vendor_bookings", booking_id, cleaned)
            # Renegotiated totals/dates and cancellation sync the
            # unpaid payment schedule in the same transaction (C3).
            self._sync_vendor_payments(
                self._require("vendor_bookings", booking_id,
                              "vendor booking"))
        return self._require("vendor_bookings", booking_id,
                             "vendor booking")

    def delete_vendor_booking(self, booking_id):
        booking = self._require("vendor_bookings", booking_id,
                                "vendor booking")
        with self.store.transaction():
            payments = self.store.all(
                "payments", "vendor_booking_id = ?", (booking_id,))
            if any(p["paid_on"] for p in payments):
                raise ConflictError(
                    "booking has paid vendor payments; cancel it "
                    "instead of deleting", "STATE")
            for payment in payments:
                self.store.delete("payments", payment["id"])
            self.store.execute(
                "UPDATE budget_lines SET vendor_booking_id = NULL "
                "WHERE vendor_booking_id = ?", (booking_id,))
            self.store.execute(
                "UPDATE timeline_events SET vendor_booking_id = NULL "
                "WHERE vendor_booking_id = ?", (booking_id,))
            self.store.delete("vendor_bookings", booking_id)
        return {"deleted_vendor_booking_id": booking_id}

    def list_vendor_bookings(self, wedding_id=None, vendor_id=None):
        rows = self.store.all("vendor_bookings", order="id")
        if wedding_id is not None:
            rows = [r for r in rows if r["wedding_id"] == wedding_id]
        if vendor_id is not None:
            rows = [r for r in rows if r["vendor_id"] == vendor_id]
        for row in rows:
            vendor = self.store.get("vendors", row["vendor_id"])
            row["vendor_name"] = vendor["name"] if vendor else ""
            row["category"] = vendor["category"] if vendor else ""
            paid = sum(p["amount_cents"] for p in self.store.all(
                "payments", "vendor_booking_id = ? AND paid_on != ''",
                (row["id"],)))
            row["paid_cents"] = paid
            row["unpaid_cents"] = sum(
                p["amount_cents"] for p in self.store.all(
                    "payments",
                    "vendor_booking_id = ? AND paid_on = ''",
                    (row["id"],)))
            row["due_cents"] = (0 if row["contract_status"]
                                == "cancelled"
                                else row["total_cents"] - paid)
        return rows

    # -- budget ---------------------------------------------------------
    def add_budget_line(self, wedding_id, category="misc", description="",
                        planned_cents=0, actual_cents=0, vat_bps=None,
                        vendor_booking_id=None, notes=""):
        self._require_live(self.get_wedding(wedding_id),
                           "add a budget line")
        if vendor_booking_id is not None:
            booking = self._require("vendor_bookings", vendor_booking_id,
                                    "vendor booking")
            if booking["wedding_id"] != wedding_id:
                raise ValidationError(
                    "vendor booking belongs to another wedding",
                    "REFERENCE")
        values = {
            "wedding_id": wedding_id,
            "category": d.require_choice(category, "category",
                                         d.BUDGET_CATEGORIES),
            "description": d.optional_text(description, "description", 300),
            "planned_cents": d.require_money(planned_cents,
                                             "planned_cents"),
            "actual_cents": d.require_money(actual_cents, "actual_cents"),
            "vat_bps": (self._setting_int("vat_bps") if vat_bps is None
                        else d.require_int(vat_bps, "vat_bps", 0, 10000)),
            "vendor_booking_id": vendor_booking_id,
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp(),
        }
        with self.store.transaction():
            row_id = self.store.insert("budget_lines", values)
        return self._require("budget_lines", row_id, "budget line")

    def update_budget_line(self, line_id, **changes):
        self._require("budget_lines", line_id, "budget line")
        allowed = {"category", "description", "planned_cents",
                   "actual_cents", "vat_bps", "notes"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update budget fields: "
                f"{', '.join(sorted(unknown))}", "FIELD")
        cleaned = {}
        for key, value in changes.items():
            if key == "category":
                cleaned[key] = d.require_choice(value, key,
                                                d.BUDGET_CATEGORIES)
            elif key in ("planned_cents", "actual_cents"):
                cleaned[key] = d.require_money(value, key)
            elif key == "vat_bps":
                cleaned[key] = d.require_int(value, key, 0, 10000)
            else:
                cleaned[key] = d.optional_text(value, key, 300)
        with self.store.transaction():
            self.store.update("budget_lines", line_id, cleaned)
        return self._require("budget_lines", line_id, "budget line")

    def delete_budget_line(self, line_id):
        self._require("budget_lines", line_id, "budget line")
        with self.store.transaction():
            self.store.delete("budget_lines", line_id)
        return {"deleted_budget_line_id": line_id}

    def list_budget_lines(self, wedding_id):
        self.get_wedding(wedding_id)
        return self.store.all("budget_lines", "wedding_id = ?",
                              (wedding_id,), order="category, id")

    def budget_summary(self, wedding_id):
        wedding = self.get_wedding(wedding_id)
        lines = self.list_budget_lines(wedding_id)
        by_category = {}
        planned = actual = vat = 0
        for line in lines:
            bucket = by_category.setdefault(
                line["category"],
                {"planned_cents": 0, "actual_cents": 0, "lines": 0})
            bucket["planned_cents"] += line["planned_cents"]
            bucket["actual_cents"] += line["actual_cents"]
            bucket["lines"] += 1
            planned += line["planned_cents"]
            actual += line["actual_cents"]
            vat += d.vat_split(line["actual_cents"], line["vat_bps"])[1]
        contingency = d.percent_of(planned, wedding["contingency_percent"])
        guests = self.confirmed_guest_count(wedding_id) \
            or wedding["guest_estimate"]
        over = [name for name, b in sorted(by_category.items())
                if b["actual_cents"] > b["planned_cents"]]
        return {
            "wedding_id": wedding_id, "currency": wedding["currency"],
            "planned_cents": planned, "actual_cents": actual,
            "remaining_cents": planned - actual,
            "contingency_percent": wedding["contingency_percent"],
            "contingency_cents": contingency,
            "planned_with_contingency_cents": planned + contingency,
            "vat_in_actual_cents": vat,
            "guest_basis": guests,
            "per_guest_actual_cents": (
                d.div_round_half_up(actual, guests) if guests
                else None),
            "per_guest_planned_cents": (
                d.div_round_half_up(planned, guests) if guests
                else None),
            "over_budget_categories": over,
            "over_budget": actual > planned + contingency,
            "by_category": by_category,
        }

    # -- guests, RSVP, seating -------------------------------------------
    def add_table(self, wedding_id, name, capacity=10, notes=""):
        self._require_live(self.get_wedding(wedding_id),
                           "add a seating table")
        values = {"wedding_id": wedding_id,
                  "name": d.require_text(name, "name", 100),
                  "capacity": d.require_int(capacity, "capacity", 1, 100),
                  "notes": d.optional_text(notes, "notes"),
                  "created_at": self._stamp()}
        with self.store.transaction():
            row_id = self.store.insert("seating_tables", values)
        return self._require("seating_tables", row_id, "table")

    def update_table(self, table_id, **changes):
        table = self._require("seating_tables", table_id, "table")
        allowed = {"name", "capacity", "notes"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update table fields: "
                f"{', '.join(sorted(unknown))}", "FIELD")
        cleaned = {}
        for key, value in changes.items():
            if key == "name":
                cleaned[key] = d.require_text(value, key, 100)
            elif key == "capacity":
                cleaned[key] = d.require_int(value, key, 1, 100)
            else:
                cleaned[key] = d.optional_text(value, key)
        with self.store.transaction():
            if "capacity" in cleaned and \
                    self._table_load(table_id) > cleaned["capacity"]:
                raise ConflictError(
                    "table already seats more than the new capacity",
                    "CAPACITY")
            self.store.update("seating_tables", table_id, cleaned)
        return self._require("seating_tables", table_id, "table")

    def delete_table(self, table_id):
        self._require("seating_tables", table_id, "table")
        with self.store.transaction():
            self.store.execute(
                "UPDATE guests SET table_id = NULL "
                "WHERE table_id = ?", (table_id,))
            self.store.delete("seating_tables", table_id)
        return {"deleted_table_id": table_id}

    def list_tables(self, wedding_id):
        self.get_wedding(wedding_id)
        rows = self.store.all("seating_tables", "wedding_id = ?",
                              (wedding_id,), order="name, id")
        for row in rows:
            row["seated"] = self._table_load(row["id"])
            row["seats_left"] = row["capacity"] - row["seated"]
        return rows

    def _table_load(self, table_id, exclude_guest=None):
        load = 0
        for guest in self.store.all("guests", "table_id = ?", (table_id,)):
            if exclude_guest is not None and guest["id"] == exclude_guest:
                continue
            if guest["rsvp_status"] == "declined":
                continue
            load += 1 + (1 if guest["plus_one"] else 0)
        return load

    def add_guest(self, wedding_id, name, household="", email="",
                  phone="", side="both", rsvp_status="invited",
                  plus_one=False, plus_one_name="", meal="",
                  dietary="", allergies="", table_id=None, notes=""):
        plus_one_name = d.optional_text(plus_one_name, "plus_one_name",
                                        200)
        values = {
            "wedding_id": wedding_id,
            "name": d.require_text(name, "name", 200),
            "household": d.optional_text(household, "household", 200),
            "email": d.optional_email(email),
            "phone": d.optional_phone(phone),
            "side": d.require_choice(side, "side", d.GUEST_SIDES),
            "rsvp_status": d.require_choice(rsvp_status, "rsvp_status",
                                            d.RSVP_STATUSES),
            # A named plus-one is a plus-one, flag or not.
            "plus_one": 1 if (plus_one or plus_one_name) else 0,
            "plus_one_name": plus_one_name,
            "meal": d.require_choice(meal, "meal", d.MEAL_CHOICES),
            "dietary": d.optional_text(dietary, "dietary", 300),
            "allergies": d.optional_text(allergies, "allergies", 300),
            "table_id": None,
            "notes": d.optional_text(notes, "notes"),
            "created_at": self._stamp(),
        }
        with self.store.transaction():
            wedding = self._require_live(
                self.get_wedding(wedding_id), "add a guest")
            if values["rsvp_status"] == "confirmed":
                self._check_confirmed_capacity(
                    wedding,
                    self._confirmed_heads(wedding_id)
                    + 1 + values["plus_one"])
            row_id = self.store.insert("guests", values)
            if table_id is not None:
                self._seat(row_id, table_id)
        return self.get_guest(row_id)

    def _seat(self, guest_id, table_id):
        guest = self.get_guest(guest_id)
        table = self._require("seating_tables", table_id, "table")
        if table["wedding_id"] != guest["wedding_id"]:
            raise ValidationError("table belongs to another wedding",
                                  "REFERENCE")
        if guest["rsvp_status"] == "declined":
            raise ConflictError("a declined guest cannot be seated",
                                "RSVP")
        needed = 1 + (1 if guest["plus_one"] else 0)
        if self._table_load(table_id, exclude_guest=guest_id) + needed \
                > table["capacity"]:
            raise ConflictError(
                f"table {table['name']} seats {table['capacity']}; "
                f"no room for {needed} more", "CAPACITY")
        self.store.update("guests", guest_id, {"table_id": table_id})

    def seat_guest(self, guest_id, table_id):
        with self.store.transaction():
            if table_id is None:
                self.get_guest(guest_id)
                self.store.update("guests", guest_id, {"table_id": None})
            else:
                self._seat(guest_id, table_id)
        return self.get_guest(guest_id)

    def update_guest(self, guest_id, **changes):
        guest = self.get_guest(guest_id)
        allowed = {"name", "household", "email", "phone", "side",
                   "rsvp_status", "plus_one", "plus_one_name", "meal",
                   "dietary", "allergies", "notes"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update guest fields: "
                f"{', '.join(sorted(unknown))}", "FIELD")
        cleaned = {}
        for key, value in changes.items():
            if key == "name":
                cleaned[key] = d.require_text(value, key, 200)
            elif key == "email":
                cleaned[key] = d.optional_email(value)
            elif key == "phone":
                cleaned[key] = d.optional_phone(value)
            elif key == "side":
                cleaned[key] = d.require_choice(value, key, d.GUEST_SIDES)
            elif key == "rsvp_status":
                cleaned[key] = d.require_choice(value, key, d.RSVP_STATUSES)
            elif key == "meal":
                cleaned[key] = d.require_choice(value, key, d.MEAL_CHOICES)
            elif key == "plus_one":
                cleaned[key] = 1 if value else 0
            else:
                cleaned[key] = d.optional_text(value, key, 300)
        if cleaned.get("plus_one_name") and "plus_one" not in cleaned:
            cleaned["plus_one"] = 1
        merged = {**guest, **cleaned}
        with self.store.transaction():
            guest = self.get_guest(guest_id)
            merged = {**guest, **cleaned}
            if merged["rsvp_status"] == "confirmed":
                wedding = self.get_wedding(guest["wedding_id"])
                self._check_confirmed_capacity(
                    wedding,
                    self._confirmed_heads(guest["wedding_id"],
                                          exclude_guest=guest_id)
                    + 1 + (1 if merged["plus_one"] else 0))
            if merged["rsvp_status"] == "declined" and guest["table_id"]:
                cleaned["table_id"] = None  # free the seat
            if merged["rsvp_status"] != "confirmed" \
                    and guest["checked_in"]:
                # No stale check-ins for guests who un-confirm.
                cleaned["checked_in"] = 0
            self.store.update("guests", guest_id, cleaned)
            # Growing a seated party must still fit the table.
            if guest["table_id"] and merged["rsvp_status"] != "declined":
                table = self._require("seating_tables", guest["table_id"],
                                      "table")
                if self._table_load(guest["table_id"]) > table["capacity"]:
                    raise ConflictError(
                        f"table {table['name']} would overflow",
                        "CAPACITY")
        return self.get_guest(guest_id)

    def set_rsvp(self, guest_id, status, meal=None, plus_one=None):
        changes = {"rsvp_status": status}
        if meal is not None:
            changes["meal"] = meal
        if plus_one is not None:
            changes["plus_one"] = plus_one
        return self.update_guest(guest_id, **changes)

    def delete_guest(self, guest_id):
        self.get_guest(guest_id)
        with self.store.transaction():
            self.store.delete("guests", guest_id)
        return {"deleted_guest_id": guest_id}

    def check_in_guest(self, guest_id, checked=True):
        guest = self.get_guest(guest_id)
        if checked and guest["rsvp_status"] != "confirmed":
            raise ConflictError(
                "only a confirmed guest can check in "
                f"(this guest is {guest['rsvp_status']})", "RSVP")
        if checked:
            wedding = self.get_wedding(guest["wedding_id"])
            if wedding["status"] == "cancelled":
                raise ConflictError(
                    "cannot check in guests of a cancelled wedding",
                    "STATE")
        with self.store.transaction():
            self.store.update("guests", guest_id,
                              {"checked_in": 1 if checked else 0})
        return self.get_guest(guest_id)

    def list_guests(self, wedding_id, rsvp_status=None):
        self.get_wedding(wedding_id)
        rows = self.store.all("guests", "wedding_id = ?", (wedding_id,),
                              order="household, name, id")
        if rsvp_status:
            d.require_choice(rsvp_status, "rsvp_status", d.RSVP_STATUSES)
            rows = [r for r in rows if r["rsvp_status"] == rsvp_status]
        return rows

    def confirmed_guest_count(self, wedding_id):
        return sum(1 + (1 if g["plus_one"] else 0)
                   for g in self.list_guests(wedding_id)
                   if g["rsvp_status"] == "confirmed")

    def rsvp_summary(self, wedding_id):
        guests = self.list_guests(wedding_id)
        counts = {status: 0 for status in d.RSVP_STATUSES}
        heads = {status: 0 for status in d.RSVP_STATUSES}
        meals = {}
        meal_heads = {}
        households = set()
        dietary_flags = 0
        dietary_heads = 0
        for guest in guests:
            counts[guest["rsvp_status"]] += 1
            heads[guest["rsvp_status"]] += 1 + (1 if guest["plus_one"]
                                                else 0)
            if guest["household"]:
                households.add(guest["household"])
            if guest["rsvp_status"] == "confirmed":
                # "meals"/"dietary_flags" count parties (legacy);
                # caterers cook for heads, so meal_heads and
                # dietary_heads count the plus-one too.
                party_heads = 1 + (1 if guest["plus_one"] else 0)
                if guest["meal"]:
                    meals[guest["meal"]] = meals.get(
                        guest["meal"], 0) + 1
                    meal_heads[guest["meal"]] = meal_heads.get(
                        guest["meal"], 0) + party_heads
                if guest["dietary"] or guest["allergies"]:
                    dietary_flags += 1
                    dietary_heads += party_heads
        invited = len(guests)
        responded = counts["confirmed"] + counts["declined"] \
            + counts["maybe"]
        wedding = self.get_wedding(wedding_id)
        capacity = wedding["venue_capacity"]
        over_capacity = capacity is not None \
            and heads["confirmed"] > capacity
        return {
            "wedding_id": wedding_id, "invited_parties": invited,
            "households": len(households),
            "counts": counts, "headcounts": heads,
            "confirmed_heads": heads["confirmed"],
            "checked_in": sum(1 for g in guests if g["checked_in"]),
            "meals": meals, "meal_heads": meal_heads,
            "dietary_flags": dietary_flags,
            "dietary_heads": dietary_heads,
            "response_rate_percent": (
                d.div_round_half_up(responded * 100, invited)
                if invited else None),
            "venue_capacity": capacity,
            "confirmed_over_capacity": over_capacity,
            "capacity_warning": (
                f"confirmed guests ({heads['confirmed']} heads) "
                f"exceed venue capacity {capacity}"
                if over_capacity else None),
            "unseated_confirmed": sum(
                1 for g in guests if g["rsvp_status"] == "confirmed"
                and not g["table_id"]),
        }

    def seating_chart(self, wedding_id):
        chart = []
        for table in self.list_tables(wedding_id):
            seated = [g for g in self.list_guests(wedding_id)
                      if g["table_id"] == table["id"]
                      and g["rsvp_status"] != "declined"]
            chart.append({**table, "guests": [
                {"id": g["id"], "name": g["name"],
                 "plus_one_name": g["plus_one_name"] if g["plus_one"]
                 else "", "meal": g["meal"], "dietary": g["dietary"],
                 "allergies": g["allergies"]} for g in seated]})
        return chart

    # -- tasks & timeline -------------------------------------------------
    def add_task(self, wedding_id, title, owner="", due_on="",
                 status="open", notes="", template_key=""):
        self._require_live(self.get_wedding(wedding_id),
                           "add a task")
        values = {"wedding_id": wedding_id,
                  "title": d.require_text(title, "title", 300),
                  "owner": d.optional_text(owner, "owner", 200),
                  "due_on": d.date_str(due_on, "due_on", required=False),
                  "status": d.require_choice(status, "status",
                                             d.TASK_STATUSES),
                  "template_key": template_key,
                  "notes": d.optional_text(notes, "notes"),
                  "created_at": self._stamp()}
        with self.store.transaction():
            row_id = self.store.insert("tasks", values)
        return self._require("tasks", row_id, "task")

    def apply_checklist(self, wedding_id):
        """Seed the months-before checklist; idempotent per template.

        Re-applying after the wedding date moved re-anchors the due
        dates of still-open template tasks instead of leaving them
        pinned to the old date (M15).
        """
        with self.store.transaction():
            wedding = self._require_live(
                self.get_wedding(wedding_id), "apply a checklist")
            if not wedding["wedding_date"]:
                raise ValidationError(
                    "set a wedding date before applying the checklist",
                    "REQUIRED")
            wedding_day = d.parse_date(wedding["wedding_date"])
            self._reanchor_checklist(wedding_id,
                                     wedding["wedding_date"])
            existing = {t["template_key"]
                        for t in self.list_tasks(wedding_id)
                        if t["template_key"]}
            created = []
            for months, title, role in d.CHECKLIST_TEMPLATE:
                key = f"{months}:{title}"
                if key in existing:
                    continue
                due = d.months_before(wedding_day, months)
                created.append(self.add_task(
                    wedding_id, title, owner=role,
                    due_on=due.isoformat(), template_key=key))
        return created

    def update_task(self, task_id, **changes):
        self._require("tasks", task_id, "task")
        allowed = {"title", "owner", "due_on", "status", "notes"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update task fields: "
                f"{', '.join(sorted(unknown))}", "FIELD")
        cleaned = {}
        for key, value in changes.items():
            if key == "title":
                cleaned[key] = d.require_text(value, key, 300)
            elif key == "due_on":
                cleaned[key] = d.date_str(value, key, required=False)
            elif key == "status":
                cleaned[key] = d.require_choice(value, key, d.TASK_STATUSES)
            else:
                cleaned[key] = d.optional_text(value, key, 300)
        with self.store.transaction():
            self.store.update("tasks", task_id, cleaned)
        return self._require("tasks", task_id, "task")

    def delete_task(self, task_id):
        self._require("tasks", task_id, "task")
        with self.store.transaction():
            self.store.delete("tasks", task_id)
        return {"deleted_task_id": task_id}

    def list_tasks(self, wedding_id=None, status=None):
        rows = self.store.all("tasks", order="due_on, id")
        if wedding_id is not None:
            rows = [r for r in rows if r["wedding_id"] == wedding_id]
        if status:
            d.require_choice(status, "status", d.TASK_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        return rows

    def overdue_tasks(self, today=None, wedding_id=None):
        today = today or self.today()
        result = []
        for task in self.list_tasks(wedding_id):
            if task["status"] in ("open", "in-progress") \
                    and task["due_on"] \
                    and d.parse_date(task["due_on"]) < today:
                wedding = self.store.get("weddings", task["wedding_id"])
                if wedding and wedding["status"] in ("cancelled",
                                                     "completed"):
                    continue
                result.append({**task, "days_overdue": (
                    today - d.parse_date(task["due_on"])).days})
        return result

    def add_timeline_event(self, wedding_id, title, starts_at,
                           ends_at="", kind="other",
                           vendor_booking_id=None, location="",
                           notes="", allow_off_date=False):
        wedding = self._require_live(self.get_wedding(wedding_id),
                                     "add a timeline event")
        # Naive timestamps are studio-local wall time (M14).
        start = self._timestamp(starts_at, "starts_at")
        end = self._timestamp(ends_at, "ends_at") if ends_at else None
        if end and end <= start:
            raise ValidationError("ends_at must be after starts_at",
                                  "RANGE")
        if wedding["wedding_date"] and not allow_off_date:
            wedding_day = d.parse_date(wedding["wedding_date"])
            local_day = start.astimezone(self._tz()).date()
            if not (wedding_day - timedelta(days=7) <= local_day
                    <= wedding_day + timedelta(days=2)):
                raise ValidationError(
                    f"timeline event on {local_day} is far from the "
                    f"wedding date {wedding['wedding_date']}; pass "
                    f"allow_off_date to record it anyway", "DATE")
        if vendor_booking_id is not None:
            booking = self._require("vendor_bookings",
                                    vendor_booking_id,
                                    "vendor booking")
            if booking["wedding_id"] != wedding_id:
                raise ValidationError(
                    "vendor booking belongs to another wedding",
                    "REFERENCE")
        values = {"wedding_id": wedding_id,
                  "title": d.require_text(title, "title", 300),
                  "kind": d.require_choice(kind, "kind",
                                           d.TIMELINE_KINDS),
                  "starts_at": start.isoformat(),
                  "ends_at": end.isoformat() if end else "",
                  "vendor_booking_id": vendor_booking_id,
                  "location": d.optional_text(location, "location",
                                              300),
                  "notes": d.optional_text(notes, "notes"),
                  "created_at": self._stamp()}
        with self.store.transaction():
            row_id = self.store.insert("timeline_events", values)
        return self._require("timeline_events", row_id,
                             "timeline event")

    def delete_timeline_event(self, event_id):
        self._require("timeline_events", event_id, "timeline event")
        with self.store.transaction():
            self.store.delete("timeline_events", event_id)
        return {"deleted_timeline_event_id": event_id}

    def run_sheet(self, wedding_id):
        """Day-of timeline with overlap warnings."""
        self.get_wedding(wedding_id)
        events = self.store.all("timeline_events", "wedding_id = ?",
                                (wedding_id,), order="starts_at, id")
        warnings = []
        enriched = []
        for event in events:
            start = d.parse_timestamp(event["starts_at"])
            end = d.parse_timestamp(event["ends_at"]) \
                if event["ends_at"] else start + timedelta(minutes=30)
            vendor_name = ""
            if event["vendor_booking_id"]:
                booking = self.store.get("vendor_bookings",
                                         event["vendor_booking_id"])
                if booking:
                    vendor = self.store.get("vendors",
                                            booking["vendor_id"])
                    vendor_name = vendor["name"] if vendor else ""
            enriched.append({**event, "vendor_name": vendor_name,
                             "duration_minutes": int(
                                 (end - start).total_seconds() // 60)})
        for i, first in enumerate(enriched):
            f_start = d.parse_timestamp(first["starts_at"])
            f_end = f_start + timedelta(minutes=first["duration_minutes"])
            for second in enriched[i + 1:]:
                s_start = d.parse_timestamp(second["starts_at"])
                if s_start >= f_end:
                    break
                logistics = ("setup", "vendor-arrival", "teardown")
                if first["kind"] in logistics \
                        and second["kind"] in logistics:
                    continue  # parallel vendor logistics are normal
                warnings.append(
                    f"'{first['title']}' overlaps '{second['title']}'")
        return {"wedding_id": wedding_id, "events": enriched,
                "warnings": warnings}

    # -- payments, invoices, refunds --------------------------------------
    def _insert_payment(self, wedding_id, vendor_booking_id, kind, label,
                        amount_cents, due_on, method="bank-transfer",
                        notes=""):
        return self.store.insert("payments", {
            "wedding_id": wedding_id,
            "vendor_booking_id": vendor_booking_id, "kind": kind,
            "label": label, "amount_cents": amount_cents,
            "due_on": due_on or "", "method": method, "notes": notes,
            "created_at": self._stamp()})

    def add_payment(self, wedding_id, kind="client",
                    label="installment", amount_cents=0, due_on="",
                    vendor_booking_id=None, method="bank-transfer",
                    notes=""):
        d.require_choice(kind, "kind", d.PAYMENT_KINDS)
        d.require_choice(label, "label", d.PAYMENT_LABELS)
        d.require_choice(method, "method", d.PAYMENT_METHODS)
        if label == "refund":
            # A refund-labelled "payment" would count as money
            # collected; refunds live in the refunds table (M12).
            raise ValidationError(
                "record refunds with add_refund / refund-add, not "
                "as a payment", "LABEL")
        amount = d.require_money(amount_cents, "amount_cents",
                                 minimum=1)
        due = d.date_str(due_on, "due_on", required=False)
        with self.store.transaction():
            self._require_live(self.get_wedding(wedding_id),
                               "add a payment")
            if kind == "vendor":
                if vendor_booking_id is None:
                    raise ValidationError(
                        "vendor payments need a vendor_booking_id",
                        "REQUIRED")
                booking = self._require("vendor_bookings",
                                        vendor_booking_id,
                                        "vendor booking")
                if booking["wedding_id"] != wedding_id:
                    raise ValidationError(
                        "vendor booking belongs to another wedding",
                        "REFERENCE")
                if booking["contract_status"] == "cancelled":
                    raise ConflictError(
                        "cannot add a payment to a cancelled vendor "
                        "booking", "STATE")
            elif vendor_booking_id is not None:
                raise ValidationError(
                    "client payments cannot reference a vendor "
                    "booking", "REFERENCE")
            row_id = self._insert_payment(
                wedding_id, vendor_booking_id, kind, label, amount,
                due, method, d.optional_text(notes, "notes"))
        return self._require("payments", row_id, "payment")

    def update_payment(self, payment_id, **changes):
        allowed = {"amount_cents", "due_on", "method", "notes",
                   "label"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update payment fields: "
                f"{', '.join(sorted(unknown))}", "FIELD")
        cleaned = {}
        for key, value in changes.items():
            if key == "amount_cents":
                cleaned[key] = d.require_money(value, key, minimum=1)
            elif key == "due_on":
                cleaned[key] = d.date_str(value, key, required=False)
            elif key == "method":
                cleaned[key] = d.require_choice(value, key,
                                                d.PAYMENT_METHODS)
            elif key == "label":
                cleaned[key] = d.require_choice(value, key,
                                                d.PAYMENT_LABELS)
                if cleaned[key] == "refund":
                    raise ValidationError(
                        "record refunds with add_refund / "
                        "refund-add, not as a payment", "LABEL")
            else:
                cleaned[key] = d.optional_text(value, key)
        with self.store.transaction():
            payment = self._require("payments", payment_id, "payment")
            if payment["paid_on"]:
                raise ConflictError(
                    "a paid payment is history and cannot be "
                    "edited; record a correction instead", "STATE")
            self.store.update("payments", payment_id, cleaned)
        return self._require("payments", payment_id, "payment")

    def delete_payment(self, payment_id):
        with self.store.transaction():
            payment = self._require("payments", payment_id, "payment")
            if payment["paid_on"]:
                raise ConflictError(
                    "a paid payment cannot be deleted", "STATE")
            self.store.delete("payments", payment_id)
        return {"deleted_payment_id": payment_id}

    def client_payment_schedule(self, wedding_id,
                                deposit_percent=None, installments=2,
                                deposit_due_on="",
                                final_due_days_before=14,
                                replace_unpaid=False):
        """Split the package price: deposit + installments + final.

        Exact cent math: the final payment absorbs rounding
        remainder. Due dates are monotonic: deposit first, then
        installments spread toward the final due date, final last
        (clamped so a near wedding never makes the final due
        before the deposit). Refuses when client payments already
        exist, unless ``replace_unpaid`` deletes the unpaid ones
        first (a stray manual payment no longer blocks scheduling
        forever, M12); paid payments always block.
        """
        d.require_int(installments, "installments", 0, 24)
        d.require_int(final_due_days_before, "final_due_days_before",
                      0, 365)
        deposit_due = d.date_str(deposit_due_on, "deposit_due_on",
                                 required=False)
        with self.store.transaction():
            wedding = self._require_live(
                self.get_wedding(wedding_id), "schedule payments")
            total = wedding["package_price_cents"]
            if total <= 0:
                raise ValidationError(
                    "set package_price_cents before scheduling "
                    "payments", "REQUIRED")
            percent = (self._setting_int("deposit_percent")
                       if deposit_percent is None else d.require_int(
                           deposit_percent, "deposit_percent", 0, 100))
            existing = self.list_payments(wedding_id, "client")
            if existing:
                if replace_unpaid and not any(
                        p["paid_on"] for p in existing):
                    for payment in existing:
                        self.store.delete("payments", payment["id"])
                else:
                    raise ConflictError(
                        "a client payment schedule already exists"
                        + (" (paid payments block replacement)"
                           if any(p["paid_on"] for p in existing)
                           else "; pass replace_unpaid to discard "
                                "the unpaid rows"), "DUPLICATE")
            deposit = d.percent_of(total, percent)
            rest = total - deposit
            parts = installments + 1  # installments + final
            share = rest // parts
            amounts = [("deposit", deposit)]
            amounts += [("installment", share)] * installments
            amounts.append(("final", rest - share * installments))
            wedding_day = d.parse_date(wedding["wedding_date"],
                                       required=False)
            start = d.parse_date(deposit_due, required=False) \
                or self.today()
            if wedding_day:
                end = wedding_day - timedelta(
                    days=final_due_days_before)
                if end < start:
                    end = start
            else:
                end = None
            created = []
            installment_index = 0
            for label, amount in amounts:
                if amount <= 0:
                    if label == "installment":
                        installment_index += 1
                    continue
                if label == "deposit":
                    due = start.isoformat()
                elif label == "final":
                    due = end.isoformat() if end else ""
                else:
                    installment_index += 1
                    if end:
                        span = (end - start).days
                        due = (start + timedelta(
                            days=span * installment_index
                            // (installments + 1))).isoformat()
                    else:
                        due = ""
                row_id = self._insert_payment(
                    wedding_id, None, "client", label, amount, due)
                created.append(self._require("payments", row_id,
                                             "payment"))
        return created

    def record_payment(self, payment_id, paid_on=None, method=None):
        changes = {"paid_on": d.date_str(paid_on or self.today(),
                                         "paid_on")}
        if method is not None:
            changes["method"] = d.require_choice(method, "method",
                                                 d.PAYMENT_METHODS)
        with self.store.transaction():
            payment = self._require("payments", payment_id, "payment")
            if payment["paid_on"]:
                raise ConflictError(
                    "payment is already recorded as paid", "STATE")
            if payment["vendor_booking_id"]:
                booking = self.store.get(
                    "vendor_bookings", payment["vendor_booking_id"])
                if booking and booking["contract_status"] \
                        == "cancelled":
                    raise ConflictError(
                        "cannot pay a cancelled vendor booking",
                        "STATE")
            self.store.update("payments", payment_id, changes)
        return self._require("payments", payment_id, "payment")

    def list_payments(self, wedding_id=None, kind=None, unpaid_only=False):
        rows = self.store.all("payments", order="due_on, id")
        if wedding_id is not None:
            rows = [r for r in rows if r["wedding_id"] == wedding_id]
        if kind:
            d.require_choice(kind, "kind", d.PAYMENT_KINDS)
            rows = [r for r in rows if r["kind"] == kind]
        if unpaid_only:
            rows = [r for r in rows if not r["paid_on"]]
        return rows

    def overdue_payments(self, today=None, kind=None):
        today = today or self.today()
        result = []
        for payment in self.list_payments(kind=kind, unpaid_only=True):
            if payment["due_on"] \
                    and d.parse_date(payment["due_on"]) < today:
                wedding = self.store.get("weddings",
                                         payment["wedding_id"])
                if wedding and wedding["status"] == "cancelled":
                    continue
                if payment["vendor_booking_id"]:
                    booking = self.store.get(
                        "vendor_bookings",
                        payment["vendor_booking_id"])
                    if booking and booking["contract_status"] \
                            == "cancelled":
                        continue
                result.append({**payment, "days_overdue": (
                    today - d.parse_date(payment["due_on"])).days})
        return result

    def payment_totals(self, wedding_id):
        self.get_wedding(wedding_id)
        totals = {}
        legacy_refunds = 0
        for kind in d.PAYMENT_KINDS:
            rows = [r for r in self.list_payments(wedding_id, kind)
                    if r["label"] != "refund"]
            legacy_refunds += sum(
                r["amount_cents"]
                for r in self.list_payments(wedding_id, kind)
                if r["label"] == "refund" and r["paid_on"])
            totals[kind] = {
                "scheduled_cents": sum(r["amount_cents"] for r in rows),
                "paid_cents": sum(r["amount_cents"] for r in rows
                                  if r["paid_on"]),
                "outstanding_cents": sum(r["amount_cents"] for r in rows
                                         if not r["paid_on"]),
            }
        totals["refunded_cents"] = legacy_refunds + sum(
            r["amount_cents"] for r in self.store.all(
                "refunds", "wedding_id = ?", (wedding_id,)))
        totals["client_net_cents"] = totals["client"]["paid_cents"] \
            - totals["refunded_cents"]
        return totals

    def create_invoice(self, wedding_id, lines, issued_on=None,
                       due_on=None, notes=""):
        """lines: [{description, quantity, unit_cents, vat_bps?}]."""
        wedding = self._require_live(self.get_wedding(wedding_id),
                                     "create an invoice")
        if not isinstance(lines, (list, tuple)) or not lines:
            raise ValidationError("an invoice needs at least one line",
                                  "REQUIRED")
        issued = d.parse_date(issued_on or self.today(), "issued_on")
        due = d.parse_date(due_on, "due_on", required=False) or (
            issued + timedelta(days=self._setting_int("invoice_due_days")))
        if due < issued:
            raise ValidationError(
                "invoice due date cannot be before its issue date",
                "RANGE")
        prepared = []
        subtotal = vat_total = 0
        for line in lines:
            if not isinstance(line, dict):
                raise ValidationError("invoice lines must be objects",
                                      "TYPE")
            quantity = d.require_int(line.get("quantity", 1), "quantity",
                                     1, 10000)
            unit = d.require_money(line.get("unit_cents", 0), "unit_cents")
            vat_bps = d.require_int(
                line.get("vat_bps", self._setting_int("vat_bps")),
                "vat_bps", 0, 10000)
            net = quantity * unit
            # The money cap applies to the line product too, not
            # just the unit price (M13).
            d.require_money(net, "invoice line total")
            gross, vat = d.add_vat(net, vat_bps)
            d.require_money(gross, "invoice line total")
            prepared.append({
                "description": d.require_text(
                    line.get("description", ""), "description", 300),
                "quantity": quantity, "unit_cents": unit,
                "vat_bps": vat_bps, "line_total_cents": gross,
                "line_vat_cents": vat, "created_at": self._stamp()})
            subtotal += net
            vat_total += vat
        if subtotal + vat_total <= 0:
            raise ValidationError(
                "an invoice total must be more than zero", "RANGE")
        d.require_money(subtotal, "invoice subtotal")
        d.require_money(subtotal + vat_total, "invoice total")
        with self.store.transaction():
            count = self.store.query(
                "SELECT COUNT(*) AS n FROM invoices")[0]["n"]
            number = f"INV-{count + 1:04d}"
            while self.store.find("invoices", "number", number):
                count += 1
                number = f"INV-{count + 1:04d}"
            invoice_id = self.store.insert("invoices", {
                "number": number, "wedding_id": wedding_id,
                "issued_on": issued.isoformat(),
                "due_on": due.isoformat(), "status": "open",
                "currency": wedding["currency"],
                "subtotal_cents": subtotal, "vat_cents": vat_total,
                "total_cents": subtotal + vat_total,
                "notes": d.optional_text(notes, "notes"),
                "created_at": self._stamp()})
            for line in prepared:
                self.store.insert("invoice_lines",
                                  {**line, "invoice_id": invoice_id})
        return self.get_invoice(invoice_id)

    def get_invoice(self, invoice_id):
        invoice = self._require("invoices", invoice_id, "invoice")
        invoice["lines"] = self.store.all(
            "invoice_lines", "invoice_id = ?", (invoice_id,))
        return invoice

    def list_invoices(self, wedding_id=None, status=None):
        rows = self.store.all("invoices", order="issued_on, id")
        if wedding_id is not None:
            rows = [r for r in rows if r["wedding_id"] == wedding_id]
        if status:
            d.require_choice(status, "status", d.INVOICE_STATUSES)
            rows = [r for r in rows if r["status"] == status]
        return rows

    def set_invoice_status(self, invoice_id, status,
                           record_payment=True, paid_on=None):
        """open -> paid/void, paid -> void. Paid never reopens.

        Marking paid records a linked client payment (invoice_id
        set) so invoice state and payment totals cannot drift
        apart, unless ``record_payment=False`` (the client already
        paid through the payment schedule). Voiding a paid invoice
        removes that auto-recorded payment again.
        """
        d.require_choice(status, "status", d.INVOICE_STATUSES)
        with self.store.transaction():
            invoice = self._require("invoices", invoice_id, "invoice")
            current = invoice["status"]
            if current == status:
                return self.get_invoice(invoice_id)
            allowed = {"open": ("paid", "void"),
                       "paid": ("void",), "void": ()}
            if status not in allowed[current]:
                raise ConflictError(
                    f"a {current} invoice cannot become {status}",
                    "STATE")
            self.store.update("invoices", invoice_id,
                              {"status": status})
            if status == "paid" and record_payment:
                payment_id = self._insert_payment(
                    invoice["wedding_id"], None, "client", "other",
                    invoice["total_cents"], invoice["due_on"],
                    notes=f"Invoice {invoice['number']} paid")
                self.store.update("payments", payment_id, {
                    "invoice_id": invoice_id,
                    "paid_on": d.date_str(paid_on or self.today(),
                                          "paid_on")})
            if status == "void" and current == "paid":
                for payment in self.store.all(
                        "payments", "invoice_id = ?", (invoice_id,)):
                    self.store.delete("payments", payment["id"])
        return self.get_invoice(invoice_id)

    def cancel_wedding(self, wedding_id, cancelled_on=None,
                       method="bank-transfer"):
        """Cancel and compute the policy refund of client money paid.

        The policy percent applies to everything the client paid;
        refunds already given count toward it, so manual refunds
        cannot stack past the tier (M2). A dateless wedding (a lead
        that never booked a date) refunds 100% and reports
        ``days_before`` as None. Vendor bookings are cancelled and
        their unpaid payments voided, open invoices voided, and
        inventory reservations released, all atomically.
        """
        d.require_choice(method, "method", d.PAYMENT_METHODS)
        when = d.parse_date(cancelled_on or self.today(),
                            "cancelled_on")
        with self.store.transaction():
            wedding = self.get_wedding(wedding_id)
            if wedding["status"] in ("completed", "cancelled"):
                raise ConflictError(
                    f"a {wedding['status']} wedding cannot be "
                    f"cancelled", "STATE")
            wedding_day = d.parse_date(wedding["wedding_date"],
                                       required=False)
            if wedding_day:
                days_before = (wedding_day - when).days
                percent = d.refund_percent(days_before)
            else:
                days_before = None
                percent = 100
            totals = self.payment_totals(wedding_id)
            paid = totals["client"]["paid_cents"]
            already = totals["refunded_cents"]
            amount = max(d.percent_of(paid, percent) - already, 0)
            amount = min(amount, max(paid - already, 0))
            self.store.update("weddings", wedding_id,
                              {"status": "cancelled"})
            for booking in self.store.all(
                    "vendor_bookings", "wedding_id = ?", (wedding_id,)):
                if booking["contract_status"] != "cancelled":
                    self.store.update(
                        "vendor_bookings", booking["id"],
                        {"contract_status": "cancelled"})
                self._sync_vendor_payments(
                    {**booking, "contract_status": "cancelled"})
            for invoice in self.store.all(
                    "invoices", "wedding_id = ?", (wedding_id,)):
                if invoice["status"] == "open":
                    self.store.update("invoices", invoice["id"],
                                      {"status": "void"})
            for res in self.store.all(
                    "reservations", "wedding_id = ?", (wedding_id,)):
                # Fully-outstanding reservations are released;
                # partially-returned ones stay open so the items
                # still out can be accounted for.
                if res["status"] == "reserved":
                    self.store.update("reservations", res["id"],
                                      {"status": "cancelled"})
            refund = None
            if amount > 0:
                refund_id = self.store.insert("refunds", {
                    "wedding_id": wedding_id, "amount_cents": amount,
                    "reason": "cancellation policy refund",
                    "days_before": (days_before
                                    if days_before is not None
                                    else 0),
                    "percent": percent,
                    "paid_on": when.isoformat(), "method": method,
                    "created_at": self._stamp()})
                refund = self._require("refunds", refund_id, "refund")
        return {"wedding": self.get_wedding(wedding_id),
                "days_before": days_before, "refund_percent": percent,
                "client_paid_cents": paid,
                "already_refunded_cents": already, "refund": refund}

    def add_refund(self, wedding_id, amount_cents, reason="",
                   method="bank-transfer", paid_on=None,
                   allow_after_cancellation=False):
        amount = d.require_money(amount_cents, "amount_cents",
                                 minimum=1)
        d.require_choice(method, "method", d.PAYMENT_METHODS)
        paid_date = d.date_str(paid_on or self.today(), "paid_on")
        with self.store.transaction():
            wedding = self.get_wedding(wedding_id)
            if wedding["status"] in ("cancelled", "completed") \
                    and not allow_after_cancellation:
                raise ConflictError(
                    f"cannot add a refund to a {wedding['status']} "
                    f"wedding without an explicit override "
                    f"(allow_after_cancellation)", "STATE")
            totals = self.payment_totals(wedding_id)
            if amount > totals["client_net_cents"]:
                raise ValidationError(
                    "refund exceeds client money held", "RANGE")
            row_id = self.store.insert("refunds", {
                "wedding_id": wedding_id, "amount_cents": amount,
                "reason": d.optional_text(reason, "reason", 300),
                "days_before": 0, "percent": 0,
                "paid_on": paid_date, "method": method,
                "created_at": self._stamp()})
        return self._require("refunds", row_id, "refund")

    # -- staff & assignments -----------------------------------------------
    def add_staff(self, name, role="coordinator", email="", phone="",
                  hourly_rate_cents=0, commission_bps=0, notes=""):
        values = {"name": d.require_text(name, "name", 200),
                  "role": d.require_choice(role, "role", d.STAFF_ROLES),
                  "email": d.optional_email(email),
                  "phone": d.optional_phone(phone),
                  "hourly_rate_cents": d.require_money(
                      hourly_rate_cents, "hourly_rate_cents"),
                  "commission_bps": d.require_int(
                      commission_bps, "commission_bps", 0, 10000),
                  "notes": d.optional_text(notes, "notes"),
                  "created_at": self._stamp()}
        with self.store.transaction():
            row_id = self.store.insert("staff", values)
        return self.get_staff(row_id)

    def update_staff(self, staff_id, **changes):
        self.get_staff(staff_id)
        allowed = {"name", "role", "email", "phone",
                   "hourly_rate_cents", "commission_bps", "notes",
                   "active"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update staff fields: "
                f"{', '.join(sorted(unknown))}", "FIELD")
        cleaned = {}
        for key, value in changes.items():
            if key == "name":
                cleaned[key] = d.require_text(value, key, 200)
            elif key == "role":
                cleaned[key] = d.require_choice(value, key,
                                                d.STAFF_ROLES)
            elif key == "email":
                cleaned[key] = d.optional_email(value)
            elif key == "phone":
                cleaned[key] = d.optional_phone(value)
            elif key == "hourly_rate_cents":
                cleaned[key] = d.require_money(value, key)
            elif key == "commission_bps":
                cleaned[key] = d.require_int(value, key, 0, 10000)
            elif key == "active":
                cleaned[key] = 1 if value else 0
            else:
                cleaned[key] = d.optional_text(value, key)
        with self.store.transaction():
            self.store.update("staff", staff_id, cleaned)
        return self.get_staff(staff_id)

    def delete_staff(self, staff_id):
        self.get_staff(staff_id)
        if self.store.all("assignments", "staff_id = ?", (staff_id,)):
            raise ConflictError(
                "staff member has assignments; deactivate instead "
                "of deleting", "STATE")
        with self.store.transaction():
            self.store.delete("staff", staff_id)
        return {"deleted_staff_id": staff_id}

    def list_staff(self, include_inactive=False):
        rows = self.store.all("staff", order="name, id")
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        return rows

    def assign_staff(self, wedding_id, staff_id, role=None,
                     shift_starts_at="", shift_ends_at="",
                     hours_x100=0, notes=""):
        # Naive shift times are studio-local wall time (M14). A
        # shift needs both ends or neither: a start-only shift
        # used to skip overlap checking entirely (M11).
        if bool(shift_starts_at) != bool(shift_ends_at):
            raise ValidationError(
                "a shift needs both a start and an end time",
                "REQUIRED")
        start = self._timestamp(shift_starts_at, "shift_starts_at") \
            if shift_starts_at else None
        end = self._timestamp(shift_ends_at, "shift_ends_at") \
            if shift_ends_at else None
        if start and end and end <= start:
            raise ValidationError("shift must end after it starts",
                                  "RANGE")
        hours = d.require_int(hours_x100, "hours_x100", 0, 10000)
        if start and end and hours == 0:
            hours = int((end - start).total_seconds() // 36)
        with self.store.transaction():
            wedding = self._require_live(
                self.get_wedding(wedding_id), "assign staff")
            member = self.get_staff(staff_id)
            if not member["active"]:
                raise ConflictError("staff member is inactive",
                                    "INACTIVE")
            existing = self.store.all(
                "assignments",
                "wedding_id = ? AND staff_id = ?",
                (wedding_id, staff_id))
            if existing and not (start and end and all(
                    a["shift_starts_at"] and a["shift_ends_at"]
                    for a in existing)):
                # A second, timed, non-overlapping shift (setup +
                # teardown) is allowed; a duplicate untimed
                # assignment is not (M11).
                raise ValidationError(
                    "staff member is already assigned to this "
                    "wedding; a second shift needs start and end "
                    "times", "DUPLICATE")
            if start and end:
                for other in self.store.all(
                        "assignments", "staff_id = ?", (staff_id,)):
                    if not other["shift_starts_at"] \
                            or not other["shift_ends_at"]:
                        continue
                    other_wedding = self.store.get(
                        "weddings", other["wedding_id"])
                    if other_wedding and \
                            other_wedding["status"] == "cancelled":
                        continue
                    o_start = d.parse_timestamp(
                        other["shift_starts_at"])
                    o_end = d.parse_timestamp(other["shift_ends_at"])
                    if start < o_end and o_start < end:
                        raise ConflictError(
                            "staff member already has an overlapping "
                            "shift", "DOUBLE_BOOKED")
            # Commission is earned once per wedding, not per shift.
            commission = 0 if existing else d.bps_of(
                wedding["package_price_cents"],
                member["commission_bps"])
            values = {"wedding_id": wedding_id, "staff_id": staff_id,
                      "role": d.require_choice(
                          role or member["role"], "role",
                          d.STAFF_ROLES),
                      "shift_starts_at": start.isoformat()
                      if start else "",
                      "shift_ends_at": end.isoformat() if end else "",
                      "hours_x100": hours,
                      "commission_cents": commission,
                      "notes": d.optional_text(notes, "notes"),
                      "created_at": self._stamp()}
            row_id = self.store.insert("assignments", values)
        return self._require("assignments", row_id, "assignment")

    def delete_assignment(self, assignment_id):
        self._require("assignments", assignment_id, "assignment")
        with self.store.transaction():
            self.store.delete("assignments", assignment_id)
        return {"deleted_assignment_id": assignment_id}

    def list_assignments(self, wedding_id=None, staff_id=None):
        rows = self.store.all("assignments", order="id")
        if wedding_id is not None:
            rows = [r for r in rows if r["wedding_id"] == wedding_id]
        if staff_id is not None:
            rows = [r for r in rows if r["staff_id"] == staff_id]
        for row in rows:
            member = self.store.get("staff", row["staff_id"])
            row["staff_name"] = member["name"] if member else ""
            rate = member["hourly_rate_cents"] if member else 0
            row["pay_cents"] = (rate * row["hours_x100"] + 50) // 100 \
                + row["commission_cents"]
            wedding = self.store.get("weddings", row["wedding_id"])
            row["wedding_status"] = wedding["status"] if wedding \
                else ""
        return rows

    def payroll(self, staff_id=None):
        """Per-staff hours, hourly pay and commission across weddings."""
        result = {}
        for row in self.list_assignments(staff_id=staff_id):
            if row["wedding_status"] == "cancelled":
                continue  # cancelled work is not payroll (M5)
            bucket = result.setdefault(row["staff_id"], {
                "staff_id": row["staff_id"], "staff_name": row["staff_name"],
                "assignments": 0, "hours_x100": 0, "pay_cents": 0,
                "commission_cents": 0})
            bucket["assignments"] += 1
            bucket["hours_x100"] += row["hours_x100"]
            bucket["pay_cents"] += row["pay_cents"]
            bucket["commission_cents"] += row["commission_cents"]
        return sorted(result.values(), key=lambda b: b["staff_name"])

    # -- inventory / rentals -------------------------------------------------
    def add_item(self, sku, name, category="decor", quantity=0,
                 replacement_cents=0, notes=""):
        values = {"sku": d.require_text(sku, "sku", 60),
                  "name": d.require_text(name, "name", 300),
                  "category": d.require_choice(
                      category, "category", d.INVENTORY_CATEGORIES),
                  "quantity": d.require_int(quantity, "quantity", 0, 100000),
                  "replacement_cents": d.require_money(
                      replacement_cents, "replacement_cents"),
                  "notes": d.optional_text(notes, "notes"),
                  "created_at": self._stamp()}
        with self.store.transaction():
            row_id = self.store.insert("inventory_items", values)
        return self.get_item(row_id)

    def update_item(self, item_id, **changes):
        self.get_item(item_id)
        allowed = {"sku", "name", "category", "quantity",
                   "replacement_cents", "notes", "active"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValidationError(
                f"cannot update item fields: "
                f"{', '.join(sorted(unknown))}", "FIELD")
        cleaned = {}
        for key, value in changes.items():
            if key == "sku":
                cleaned[key] = d.require_text(value, key, 60)
            elif key == "name":
                cleaned[key] = d.require_text(value, key, 300)
            elif key == "category":
                cleaned[key] = d.require_choice(
                    value, key, d.INVENTORY_CATEGORIES)
            elif key == "quantity":
                cleaned[key] = d.require_int(value, key, 0, 100000)
            elif key == "replacement_cents":
                cleaned[key] = d.require_money(value, key)
            elif key == "active":
                cleaned[key] = 1 if value else 0
            else:
                cleaned[key] = d.optional_text(value, key)
        with self.store.transaction():
            self.store.update("inventory_items", item_id, cleaned)
        return self.get_item(item_id)

    def delete_item(self, item_id):
        self.get_item(item_id)
        if self.store.all("reservations", "item_id = ?", (item_id,)):
            raise ConflictError(
                "item has reservations; deactivate instead of "
                "deleting", "STATE")
        with self.store.transaction():
            self.store.delete("inventory_items", item_id)
        return {"deleted_item_id": item_id}

    def list_items(self, include_inactive=False):
        rows = self.store.all("inventory_items", order="name, id")
        if not include_inactive:
            rows = [r for r in rows if r["active"]]
        return rows

    def _stock_taken(self, item_id, when, exclude_wedding=None):
        """Units promised to other live weddings for a date.

        A dateless reservation (``reserved_on == ''``) promises the
        stock on every date, and a dateless request conflicts with
        every dated promise too (M11).
        """
        taken = 0
        for res in self.store.all("reservations", "item_id = ?",
                                  (item_id,)):
            if res["status"] not in ("reserved",
                                     "partially-returned"):
                continue
            if exclude_wedding is not None \
                    and res["wedding_id"] == exclude_wedding:
                continue
            wedding = self.store.get("weddings", res["wedding_id"])
            if wedding and wedding["status"] == "cancelled":
                continue
            if when and res["reserved_on"] \
                    and res["reserved_on"] != when:
                continue
            taken += res["quantity"] - res["returned_qty"] \
                - res["damaged_qty"] - res["lost_qty"]
        return taken

    def reserve_item(self, wedding_id, item_id, quantity=1,
                     reserved_on="", notes=""):
        qty = d.require_int(quantity, "quantity", 1, 100000)
        with self.store.transaction():
            wedding = self._require_live(
                self.get_wedding(wedding_id), "reserve inventory")
            item = self.get_item(item_id)
            if not item["active"]:
                raise ConflictError("inventory item is inactive",
                                    "INACTIVE")
            when = d.date_str(reserved_on or wedding["wedding_date"],
                              "reserved_on", required=False)
            # Top up an existing open reservation for the same
            # wedding/item/date instead of failing on a unique key;
            # after a return, a fresh reservation is created (M11).
            existing = None
            for res in self.store.all(
                    "reservations",
                    "wedding_id = ? AND item_id = ?",
                    (wedding_id, item_id)):
                if res["status"] in ("reserved",
                                     "partially-returned") \
                        and res["reserved_on"] == when:
                    existing = res
                    break
            own = 0
            if existing:
                own = existing["quantity"] \
                    - existing["returned_qty"] \
                    - existing["damaged_qty"] - existing["lost_qty"]
            taken = self._stock_taken(item_id, when,
                                      exclude_wedding=wedding_id)
            if taken + own + qty > item["quantity"]:
                raise ConflictError(
                    f"only {item['quantity'] - taken - own} of "
                    f"{item['name']} left on {when or 'any date'}",
                    "STOCK")
            if existing:
                self.store.update("reservations", existing["id"], {
                    "quantity": existing["quantity"] + qty})
                return self._require("reservations", existing["id"],
                                     "reservation")
            values = {"wedding_id": wedding_id, "item_id": item_id,
                      "quantity": qty, "reserved_on": when,
                      "notes": d.optional_text(notes, "notes"),
                      "created_at": self._stamp()}
            row_id = self.store.insert("reservations", values)
        return self._require("reservations", row_id, "reservation")

    def return_item(self, reservation_id, returned_qty=None,
                    damaged_qty=0, lost_qty=0):
        """Record a (possibly partial) return.

        Quantities accumulate across calls; the reservation closes
        only when returned + damaged + lost accounts for every
        unit, so a partial return leaves the rest accountable
        (M11). ``returned_qty=None`` returns everything still
        outstanding apart from this call's damaged/lost.
        """
        with self.store.transaction():
            res = self._require("reservations", reservation_id,
                                "reservation")
            if res["status"] == "returned":
                raise ConflictError("reservation already returned",
                                    "STATE")
            if res["status"] == "cancelled":
                raise ConflictError(
                    "reservation was cancelled with its wedding",
                    "STATE")
            accounted = res["returned_qty"] + res["damaged_qty"] \
                + res["lost_qty"]
            outstanding = res["quantity"] - accounted
            damaged = d.require_int(damaged_qty, "damaged_qty", 0,
                                    outstanding)
            lost = d.require_int(lost_qty, "lost_qty", 0, outstanding)
            returned = (outstanding - damaged - lost
                        if returned_qty is None else d.require_int(
                            returned_qty, "returned_qty", 0,
                            outstanding))
            if returned + damaged + lost > outstanding:
                raise ValidationError(
                    "returned + damaged + lost exceeds the quantity "
                    "still outstanding", "RANGE")
            item = self.get_item(res["item_id"])
            new_returned = res["returned_qty"] + returned
            new_damaged = res["damaged_qty"] + damaged
            new_lost = res["lost_qty"] + lost
            fee = (new_damaged + new_lost) \
                * item["replacement_cents"]
            complete = (new_returned + new_damaged + new_lost
                        >= res["quantity"])
            self.store.update("reservations", reservation_id, {
                "returned_qty": new_returned,
                "damaged_qty": new_damaged, "lost_qty": new_lost,
                "damage_fee_cents": fee,
                "status": "returned" if complete
                else "partially-returned"})
            if lost:
                self.store.update("inventory_items", item["id"], {
                    "quantity": max(item["quantity"] - lost, 0)})
        return self._require("reservations", reservation_id,
                             "reservation")

    def cancel_reservation(self, reservation_id):
        with self.store.transaction():
            res = self._require("reservations", reservation_id,
                                "reservation")
            if res["status"] == "returned":
                raise ConflictError(
                    "a returned reservation cannot be cancelled",
                    "STATE")
            self.store.update("reservations", reservation_id,
                              {"status": "cancelled"})
        return self._require("reservations", reservation_id,
                             "reservation")

    def delete_reservation(self, reservation_id):
        self._require("reservations", reservation_id, "reservation")
        with self.store.transaction():
            self.store.delete("reservations", reservation_id)
        return {"deleted_reservation_id": reservation_id}

    def list_reservations(self, wedding_id=None, item_id=None):
        rows = self.store.all("reservations", order="reserved_on, id")
        if wedding_id is not None:
            rows = [r for r in rows if r["wedding_id"] == wedding_id]
        if item_id is not None:
            rows = [r for r in rows if r["item_id"] == item_id]
        for row in rows:
            item = self.store.get("inventory_items", row["item_id"])
            row["item_name"] = item["name"] if item else ""
        return rows
